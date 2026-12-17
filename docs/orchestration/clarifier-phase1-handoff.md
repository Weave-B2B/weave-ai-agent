# Clarifier 1차 모델 비교 중간 상태 및 중단 보고서

작성일: 2026-12-16  
상태: **외부 계정 크레딧 소진으로 중단 (`credit_balance_exhausted` / `insufficient_quota`)**  
평가 환경 버전: `v0.1.3-calc-bridge` (보완 전 `v0.1.2-snapshot-only`)  
운영 코드(`app/`, `schema/`)·프롬프트·DB 변경: **없음**

---

## 1. 확인된 중단 원인 및 예산 장부 상태

### 1.1 정확한 429 원인 확인 (`CL-DEV-004.retry-1` 및 충전 후 프로브 `supervisor/luna/CL-DEV-002`)
- 개선된 `GuardedPost` 진단 로깅으로 [CL-DEV-004.retry-1.attempts.jsonl](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-phase1-20261216/agent3/terra/CL-DEV-004.retry-1.attempts.jsonl) 및 충전 확인용 소규모 프로브([supervisor/luna/CL-DEV-002.attempts.jsonl](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-phase1-20261216/supervisor/luna/CL-DEV-002.attempts.jsonl)) 모두에서 동일한 OpenAI 오류 응답이 기록됨:
  - `status_code`: `429`
  - `error.code`: **`credit_balance_exhausted`**
  - `error.type`: **`insufficient_quota`**
  - `error.message`: `"You have no credits remaining. Add credits to continue using the API at https://platform.openai.com/settings/organization/billing/."`
  - `request_id`: `req_fedd3d6ac5e742c2b7eb6cadb11e91e1` (`CL-DEV-004.retry-1`), `req_841e4115df524fa9a11c1aa4e7d43b7f` (`supervisor/luna/CL-DEV-002`)
  - `.env`의 `LLM_API_KEY`가 `GET /v1/models` 호출 시 반환한 `openai-organization` 헤더: **`user-ccvucrpyx41pcf9miqoflrhu`**
- 분류 결과: 일시적 RPM/TPM 속도 제한(`TRANSIENT_RATE_LIMIT`)이 아닌 **계정 잔액 소진(`QUOTA_EXHAUSTED`)**으로 즉시 분류되어 불필요한 backoff 재시도를 실행하지 않았음. 두 실패 시도는 모두 미과금(`has_usage: false`)이 확인되어 `0`원 정산(`actual=0`)하고 장부를 `stopped=True`로 안전 잠금함.

### 1.2 공유 Budget Ledger 상태 ([budget-ledger.sqlite3](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-eval-stage2-20261216/budget-ledger.sqlite3))
| 항목 | 값 | 비고 |
|---|---:|---|
| 전체 상한(`cap_micro_krw`) | `50,000.000000`원 | `50,000,000,000` micro-KRW |
| 확정 사용액(`spent_micro_krw`) | `178.250213`원 | Pilot 24건 `38.104828`원 + Phase 1 `settled` 21건 `140.145385`원 (`retry-1`과 `002` 프로브는 `0`원 정산) |
| 보존된 미정산 예약(`preserved_unknown_micro_krw`) | `3,829.500000`원 | 최초 `CL-DEV-004` attempt `3a0607ce541b4f0b8791afcbcf890a20` (임의 0원 정산 없이 보존) |
| 총 예약 차감(`reserved_micro_krw`) | `3,829.500000`원 | `recovery_events`: `b6475a29b06b458dbd9836e679ca3dc0` |
| 잔여 가능액(`remaining_micro_krw`) | `45,992.249787`원 | 보존 예약 차감 기준 잔여 한도 |
| 총 시도 수(`attempts`) | 46건 | `settled` 45건, `preserved_unknown` 1건 |
| `case_retries` / `recovery-history` | `f6bfa688a6d94b1ebf3bb824f706b422` (`retry_no=1`) | 기존 `CL-DEV-004.result.json`, `.attempts.jsonl`, `case_claims` 삭제 없이 보존 |
| 장부 잠금(`stopped`) | **`True`** | `QUOTA_EXHAUSTED`에 의해 잠금됨 |

---

## 2. 이번 작업에서 완료된 평가 인프라 보완

1. **API 429 대응 (`eval/clarifier/clients.py`)**
   - `_extract_http_diagnostics`: 오류 시 `status_code`, `request_id`, `retry_after`, `x-ratelimit-*`, `error.code`, `error.type`, `error.message`를 트레이스에 기록하며 요청 인증 헤더/API Key는 기록하지 않음.
   - `QUOTA_EXHAUSTED` vs `TRANSIENT_RATE_LIMIT` / `TRANSIENT_SERVER_ERROR` 구분.
   - `RatePacer` + header 기반 선제 대기 + 제한된 exponential backoff(`max_rate_limit_retries=4`) 적용. 매 실제 재시도마다 `Ledger.reserve()`로 별도 비용을 예약함.
2. **안전 복구 & 감사 이력 보존 (`eval/clarifier/budget.py`, `eval/clarifier/phase1.py`)**
   - `approve_preserved_recovery`: 미과금 증빙이 없는 `unknown` 예약을 임의 0원 정산하지 않고 `preserved_unknown`으로 보존(`_used` 합계 및 한도 차감 유지)한 채 `recovery_events`를 기록하고 재개 가능하도록 구현.
   - `claim_case_retry`: 기존 `case_claims`와 오류 `.result.json`/`.attempts.jsonl`을 삭제하지 않고 `.retry-{N}.*` 및 [recovery-history.jsonl](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-phase1-20261216/recovery-history.jsonl)에 이력을 분리 기록함.
3. **Weave Backend Java 계산 엔진 연동 & 무과금 재처리 (`eval/clarifier/dependencies.py`, `eval/clarifier/phase1.py`)**
   - `BackendBridgeCalculator`: `weave-backend`의 컴파일된 Java `com.weave.estimate.calc.CalculationFixtureBridge`(`PricingCalculator` + `EstimateCalculationService.laborTotals` + `BusinessDayCalculator`)를 stdin/stdout 브리지로 호출하고 결과를 [backend-calc-cache.json](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-phase1-20261216/backend-calc-cache.json)에 캐시함.
   - `Calculator._request`: `grade_rates`(`role_rate_id`) 및 `billable`을 `EstimateCalculationService.snapshotRateCard`와 동일 규칙으로 매핑해 등급제 단가표(`RC-WV-EVAL-v1`, `RC-TB-EVAL-v1`, `RC-EVAL-SYNTH-WBS`, `RC-EVAL-SYNTH-GRADED`)를 정상 계산함.
   - **기존 정상 LLM 응답 무과금 재처리 (`reprocess_agent3_saved_results`)**: `SavedResponseTransport`를 사용해 이미 정상 완료된 `agent3` **23건**(`agent3/luna` 20건 + `agent3/terra` 3건, 유료 API 호출 **0회**)을 `v0.1.3-calc-bridge`로 재후처리함. 기존 파일은 `.pre-v0.1.2-snapshot-only.result.json`으로 백업하고 [reprocessing-history.jsonl](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-phase1-20261216/reprocessing-history.jsonl)에 23건을 모두 기록함.
4. **오프라인 검증 완료**
   - `python -m eval.clarifier.dataset` -> `v0.1.2`, `cases: 20`, `blind_count: 0`, `paid_calls: 0`
   - `pytest` (Clarifier/Agent3/Supervisor/Eval 11개 테스트 파일) -> **367 passed, 1 warning**

---

## 3. `v0.1.3-calc-bridge` 재처리 후 중간 결과 비교 (`agent3/luna` 20건, `agent3/terra` 3건, `supervisor` 3건)

### 3.1 `evaluation_calculation_snapshot` 허위 질문 완전 해소 확인
- `agent3/luna` 산정 완료(`draft`) **10/10건**(`002, 004, 010, 012, 013, 015, 016, 018, 019, CR02`)과 `agent3/terra` 완료(`draft`) **2/2건**(`002, CR02`) 모두 **`totals_source = ['calc_cost']`** 및 실제 Backend 계산 금액(`supply_amount`, `total_with_vat`)이 산출되었으며, **`evaluation_calculation_snapshot` 질문은 재처리된 23건 모두에서 0건으로 제거됨**.

| 케이스 | `Luna` 상태 / MD / 공급가액(VAT별도) | `Luna` 남은 질문(`field`) | `Terra` 상태 / MD / 공급가액(VAT별도) | `Terra` 남은 질문(`field`) |
|---|---|---|---|---|
| `CL-DEV-002` | `draft` / `10.0 MD` / `6,425,000`원 | `['사진 첨부 포함 여부']` (non-blocking) | `draft` / `10.0 MD` / `6,425,000`원 | `['photo_scope']` (non-blocking) |
| `CL-DEV-004` | `draft` / `8.0 MD` / `5,200,000`원 | `['영문 원고 제공 주체']` (non-blocking) | `error` (`004`에서 `credit_balance_exhausted`) | - |
| `CL-DEV-010` | `draft` / `6.5 MD` / `4,300,000`원 | `[]` | 미실행 | - |
| `CL-DEV-012` | `draft` / `0.5 MD` / `165,000`원 | `[]` | 미실행 | - |
| `CL-DEV-013` | `draft` / `2.75 MD` / `1,320,000`원 | `['webhook_retry_policy', 'effort_condition_webhook_retry_policy']` | 미실행 | - |
| `CL-DEV-014` | `not_estimable` / `0 MD` | `['grade', 'rate_grade_be']` | 미실행 | - |
| `CL-DEV-015` | `draft` / `8.5 MD` / `5,475,000`원 | `[None]` (non-blocking) | 미실행 | - |
| `CL-DEV-016` | `draft` / `2.75 MD` / `1,320,000`원 | `['외부 검수일']` (non-blocking) | 미실행 | - |
| `CL-DEV-017` | `not_estimable` / `0 MD` | `['비회원 결제 허용 여부']` (blocking) | 미실행 | - |
| `CL-DEV-018` | `draft` / `2.25 MD` / `1,080,000`원 | `[]` | 미실행 | - |
| `CL-DEV-019` | `draft` / `3.75 MD` / `1,800,000`원 | `['sharing_audience_policy', 'effort_condition_sharing_audience_policy']` | 미실행 | - |
| `CL-DEV-020` | `not_estimable` / `0 MD` | `['grade', 'rate_grade_be']` | 미실행 | - |
| `CL-DEV-CR02` | `draft` / `5.25 MD` / `1,812,500`원 | `[None, 'effort_condition_pr_confirmation']` | `draft` / `13.0 MD` / `4,410,000`원 | `['interaction_channel', 'shared_access']` |

*(비호출 7건 `003, 005, 006, 007, 008, 009, 011`은 0회 호출로 동일 스킵됨. `supervisor/CL-DEV-003` 3개 모델은 `luna 0.4240원 / terra 3.9468원 / sol 8.8113원`으로 모두 `draft_documents(scope_response)` 선택.)*

### 3.2 잔여 미완료 실행 단위 (총 160단위 중 26단위 완료, 134단위 대기)
- `agent3 / luna`: 20 / 20 완료
- `agent3 / terra`: 3 / 20 완료 (`004`~`020` 중 17건 미완료)
- `supervisor`: `luna` 1 / 20, `terra` 1 / 20, `sol` 1 / 20 (`CL-DEV-003`만 완료, 각 19건 = 57건 미완료)
- `writer`: `luna` 0 / 20, `terra` 0 / 20 (40건 미완료)
- `partial_replay`: `luna` 0 / 20 (20건 미완료)

*(유료 API 호출 없이 `v0.1.3-calc-bridge`로 재처리된 `agent3` 23건 모두 `evaluation_calculation_snapshot` 질문이 0건으로 제거되었음.)*

---

## 4. OpenAI 크레딧 충전 후 재개 방법

1. OpenAI Platform에서 `.env`의 `LLM_API_KEY`가 속한 Organization(`user-ccvucrpyx41pcf9miqoflrhu`)과 크레딧이 충전된 Organization이 일치하는지 확인하고(불일치 시 해당 Org의 프로젝트 키를 `.env`에 반영), 반영을 완료함.
2. 장부의 `stopped=True`만 안전하게 해제(`approve_preserved_recovery`, 기존 `preserved_unknown` 3,829.5원 보존)한 뒤 `execute_phase1(..., retry_error_cases=True)` 재실행:
   - 완료된 26건(`agent3/luna` 20건, `agent3/terra` 3건, `supervisor` 3건)은 자동 스킵되고, 기존 오류 상태인 `agent3/terra/CL-DEV-004`(`.retry-2.*`)와 `supervisor/luna/CL-DEV-002`(`.retry-1.*`)를 포함해 나머지 134건만 이어서 실행됨.

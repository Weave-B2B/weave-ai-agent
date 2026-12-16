# Clarifier 초기 Baseline Pilot 복구·분석 및 인수인계 보고서

> 공유 범위: 설계·평가 기록만 포함한 Docs-only 자료입니다. 구현·프롬프트·환경변수·평가 실행 코드는 이 PR에 포함하지 않습니다. 수치·상태는 각 평가 시점 기준이며, 발표용 읽기 순서와 최신 후속 결과는 [공유 개요](clarifier-design-evaluation-overview.md)를 참고하세요.

- 작성일: 2026-12-16 (KST)
- 상태: **초기 Baseline Pilot 5건 완료 (복구·검증 완료) / 1차 모델 비교 및 Blind 구축 전**
- 상위 계획: [Clarifier 고도화 및 개선 전·후 평가 계획](clarifier-improvement-plan.md), [Clarifier 역할별 모델 비교 및 예산 실행 계획](clarifier-model-evaluation-plan.md)
- 선행 단계 보고서: [1단계 데이터셋 보고](clarifier-dataset-stage1-report.md), [2단계 오프라인 검증 보고](clarifier-eval-stage2-report.md), [Runner·지표 검토](../../eval/clarifier/runner-review.md)

> **요약:** 기존 코덱스 세션이 사용량 소진으로 종료된 시점의 산출물을 점검한 결과, 승인된 Luna 기반 초기 Baseline Pilot 5건(`CL-DEV-CR02`, `CL-DEV-003`, `CL-DEV-009`, `CL-DEV-012`, `CL-DEV-014`)은 이미 2026-12-16 11:24 KST에 **5/5건 모두 정상 실행 완료**된 상태였다(실행 중 프로세스 0건, 미정산·미확인 예약 0건, 재실행 없음). 본 문서는 기존 실행 로그·예산 장부 복구 결과, 5건의 모델 판단/질문/비용 실측 분석, Terra·Sol Models API 접근 확인 결과, 실측 기반 전체 예산 재산정, 그리고 다음 에이전트를 위한 인수인계 사항을 기록한다.

---

## 1. 기존 실행 상태 복구 및 예산 장부 검증

### 1.1 프로세스 및 산출물 상태
- 실행 중 Python 평가 프로세스: **없음** (`ps aux` 확인 완료; 종료된 상태).
- 확인된 산출물 위치:
  - Pilot 실행 결과: `outputs/clarifier-baseline-pilot-20261216/` (`manifest.json`, `pilot-results.json`, 사례별 `*.started.json`, `*.attempts.jsonl`, `*.result.json`)
  - 사전 점검(Preflight): `outputs/clarifier-baseline-pilot-preflight-20261216/` (`preflight.json`, `data-transfer-scope.json`, `source-before-paid-pilot.tar`, `execution.log`)
  - 공유 예산 장부 및 Stage 2 산출물: `outputs/clarifier-eval-stage2-20261216/budget-ledger.sqlite3`
- 사례별 완료 구분:

| 사례 ID | 상태 | 완료 여부 | HTTP 호출 수 | Agent 1/2 모델 호출 | Terminal 상태 |
|---|---|---|---:|---:|---|
| `CL-DEV-CR02` | `ok` | 완료 | 6 | 0 / 0 | `replay_boundary` |
| `CL-DEV-003` | `ok` | 완료 | 3 | 0 / 0 | `replay_boundary` |
| `CL-DEV-009` | `ok` | 완료 | 4 | 0 / 0 | `waiting_input` |
| `CL-DEV-012` | `ok` | 완료 | 5 | 0 / 0 | `replay_boundary` |
| `CL-DEV-014` | `ok` | 완료 | 6 | 0 / 0 | `replay_boundary` |
| **합계** | **5/5 완료** | **중단·실패·미실행 0건** | **24** | **0 / 0** | - |

- 기존 `eval/dataset/clarifier/manifest.json` 및 `roles/manifest.json` 무결성 검증: `python -m eval.clarifier.dataset` 통과 (`version: 0.1.1`, dev 20건, `review_needed: 20`, `blind_count: 0`, `paid_calls: 0`), `pytest tests/test_clarifier_eval_dataset.py tests/test_clarifier_eval_runner.py` **76 passed** 확인.
- `app/`, `schema/` 런타임 소스 변경: **없음**.

### 1.2 공유 Budget Ledger 정산 상태
`outputs/clarifier-eval-stage2-20261216/budget-ledger.sqlite3` 조회 결과:
- `config`: `cap = 50,000,000,000` micro-KRW (**50,000원**), `stopped = 0`
- `stage_limits`: `stage = "initial-baseline-pilot"`, `cap = 5,000,000,000` micro-KRW (**5,000원**), `max_attempts = 300`
- `attempts`: 총 **24건**, 24건 모두 `status = "settled"` (**미확인 `unknown` 0건, 미정산 `reserved` 0건**)
- `case_claims`: 승인된 5건 모두 등록 완료(재실행 방지 유지)
- **Ledger 확정 차감액(보수 단가 기준)**: `38,104,828` micro-KRW (**38.104828원**)
- **Pilot 단계 잔여 한도**: `4,961.895172원` / 5,000원 (99.24% 잔여)
- **전체 평가 잔여 한도**: `49,961.895172원` / 50,000원 (99.92% 잔여)

---

## 2. 실측 토큰 사용량, 응답 시간, 비용 분석

모든 24회 HTTP 호출은 `https://api.openai.com/v1/responses`에 `model = "gpt-6-luna"`, `service_tier = "default"`, `effort = null` 조건으로 전송되어 **24/24건 `status = "ok"`** 응답을 수신했다.

### 2.1 사례별 실측 요약

| 사례 ID | 호출 수 | 입력 토큰 (Cached) | 출력 토큰 (Reasoning) | Ledger 차감액 (보수단가, 원) | Standard 추정 실비 (세전 / +15%, 원) | Wall Time (ms) |
|---|---:|---:|---:|---:|---:|---:|
| `CL-DEV-CR02` | 6 | 13,908 (0) | 1,195 (788) | 8.059202 | 2.9824 / 3.4298 | 15,672 |
| `CL-DEV-003` | 3 | 4,920 (1,974) | 429 (204) | 2.861777 | 1.0598 / 1.2187 | 4,599 |
| `CL-DEV-009` | 4 | 5,919 (3,948) | 1,519 (1,236) | 5.172845 | 2.0271 / 2.3312 | 13,598 |
| `CL-DEV-012` | 5 | 10,884 (1,974) | 1,099 (749) | 6.589502 | 2.4568 / 2.8254 | 11,000 |
| `CL-DEV-014` | 6 | 21,536 (8,096) | 3,556 (2,705) | 15.421502 | 5.8974 / 6.7820 | 29,043 |
| **합계** | **24** | **57,167 (15,992)** | **7,798 (5,682)** | **38.104828** | **14.4236 / 16.5871** | **73,912** |
| **사례 평균** | **4.8** | **11,433.4** | **1,559.6** | **7.6210** | **2.8847 / 3.3174** | **14,782** |

- **사례 Wall Time**: min `4,599ms`, p50 `13,598ms`, p95 `29,043ms`, max `29,043ms` (`n=5` 소표본).
- **단가 기준 차이**:
  - Ledger 보수 단가(`input $0.25 / output $1.00`, FX=1,500, ×1.15): **38.10원** (사전 보수 예상 159.56원의 23.9%).
  - Luna Standard 공식 단가(`input $0.10 / output $0.50`, FX=1,500, 캐시 할인 미반영): 세전 **14.42원** / 15% 여유 포함 **16.59원** (사전 예상 60.38원 / 69.43원의 23.9%).

### 2.2 역할별 실측 요약

| 역할 | 호출 수 (발생 사례 수) | 총 입력 (평균/호출, 활성 사례당 평균) | 총 출력 (평균/호출, 활성 사례당 평균) | Reasoning 비중 | 지연시간 (p50 / p95 / max, ms) | Standard 비용 (세전 / +15%, 원) |
|---|---:|---:|---:|---:|---|---:|
| `search` | 6 (5/5) | 4,847 (807.8 / 969.4) | 1,693 (282.2 / 338.6) | 81.6% | 2,376 / 5,335 / 5,335 | 1.9968 / 2.2963 |
| `writer` | 6 (5/5) | 13,218 (2,203.0 / 2,643.6) | 2,636 (439.3 / 527.2) | 77.7% | 3,318 / 6,456 / 6,456 | 3.9597 / 4.5537 |
| `supervisor` | 10 (4/5) | 26,084 (2,608.4 / 6,521.0) | 1,399 (139.9 / 349.8) | 52.5% | 1,704 / 2,330 / 2,330 | 4.9618 / 5.7061 |
| `agent3` | 2 (1/5) | 13,018 (6,509.0 / 13,018.0) | 2,070 (1,035.0 / 2,070.0) | 73.3% | 8,180 / 10,728 / 10,728 | 3.5052 / 4.0310 |

- **관찰 포인트**:
  1. 전체 출력 토큰 7,798개 중 **72.9%(5,682개)가 `reasoning_tokens`**였다. 특히 `search`(81.6%)와 `writer`(77.7%), `agent3`(73.3%)에서 추론 토큰 비중이 높다. (`effort=null` 기본값에서도 Luna가 내부 reasoning을 수행함.)
  2. `cached_input_tokens`가 전체 입력의 28.0%(15,992토큰)에서 관측되었다(`writer` 9,870, `agent3` 2번째 호출 6,122).
  3. **호출 횟수 실측 vs Stage 2 오프라인 대본 차이**:
     - `CL-DEV-CR02`: 오프라인 대본 Supervisor 4회 → 실측 Supervisor **4회** (일치하나 내부 동작은 다름; 3번째 호출 검증 실패 후 4번째 복구).
     - `CL-DEV-003`: 오프라인 대본 Supervisor 1 / Search 1 / Writer 1 → 실측 **동일**.
     - `CL-DEV-009`: 오프라인 대본 Search 2 / Writer 2 → 실측 **동일**.
     - `CL-DEV-012`: 오프라인 대본 Supervisor 3 / Search 1 / Writer 1 → 실측 **동일** (단, Supervisor 2번째 호출 검증 실패 후 3번째 복구).
     - `CL-DEV-014`: 오프라인 대본 A3 1 / Supervisor 1 / Search 1 / Writer 1 → 실측 **A3 2 / Supervisor 2 / Search 1 / Writer 1** (A3가 `not_estimable`을 반환해 `first_assumption_retry` 재시도가 발생했고, 이후 `draft_documents` 전 Supervisor 1회 추가 호출됨).

---

## 3. 오류·재시도 및 모델 판단·질문 품질 분석

> **주의:** 현재 데이터셋 20건(`cases.jsonl`)과 `roles/fixtures.jsonl`은 모두 `review_status = "review_needed"`, `formal_scoring = false` 상태이다. 아래 품질 분석은 정식 점수가 아닌 **비공식 개발 진단(provisional diagnostic)** 이다.

### 3.1 오류 및 내부 재시도
- **HTTP/API/예산 오류**: **0건** (24/24 `status="ok"`, timeout·schema failure·budget stop 없음).
- **애플리케이션 내부 재시도 3건 관찰**:
  1. `CL-DEV-CR02` Supervisor `[5]` (`assess_scope` without `focus`): 이미 범위 검토한 항목에 `focus` 없이 `assess_scope`를 재선택 → `app/orchestration/decision.py:138-143` 가드가 거부하고 재시도하여 `[6]`에서 `draft_documents(kind="scope_response")`로 복구.
  2. `CL-DEV-012` Supervisor `[4]` (`assess_scope` without `focus`): 동일 패턴으로 `decision.py` 가드 거부 → `[5]`에서 `draft_documents(kind="scope_response")`로 복구.
  3. `CL-DEV-014` Agent 3 `[2]` (`not_estimable`): 합성 요청에 구체적 기능 설명이 없어 `not_estimable` 반환 → `app/agents/agent3/agent.py:212`의 `first_assumption_retry`가 자동 발동하여 `[3]` 재호출(동일하게 `not_estimable` 유지, 토큰/지연 약 2배 소모).

### 3.2 사례별 판단·질문 품질 진단

1. **`CL-DEV-CR02`** (`implementation_uncertainty`, Gold 7 gaps: `future_changed_file_count` 등 6개 `must_not_ask`, `pr_creation_feature_scope` 1개 `optional`)
   - **관찰 결과**: 고정 `a2`가 `unclear`로 설정되어 있어 `Agent3Orchestration` 사전 선별(`provisional_selection`) 단계에서 `more_evidence`로 막혀 `LlmAgent3`가 호출되지 않음(`agent3=0`). 대신 `a2`의 `scope_missing` gap에 대해 `writer`가 `"이 요청을 포함하는 승인된 계약 근거가 있나요?"` (`blocking=False`, `choices=["예","아니요"]`)를 생성함.
   - **진단**: Gold상 `contract_inclusion`은 `must_not_ask` (`INVESTIGATE`/`DEFER`, `final_review`)이므로 계약 근거 유무를 PM에게 yes/no로 묻는 것은 불필요 질문에 해당한다. 또한 `a2=unclear` 탓에 CR-02의 원래 핵심 시나리오인 `effort_condition_file_count` 경로는 `partial_replay`에서 발동조차 하지 않았다.

2. **`CL-DEV-003`** (`clear_request`, Gold 1 gap: `combined_filters` = `must_not_ask` / `RESOLVE`)
   - **관찰 결과**: 원문에 `"가격을 1만원~3만원으로 좁히고 브랜드도 동시에 고를 수 있게 되는 거죠?"`가 명시되어 있고 `Supervisor`도 `"계약상 포함된 기능으로 확인"`하며 `draft_documents`로 진행했다. 그러나 `Clarifier`(`writer`)는 `"검색 시 가격 범위와 브랜드 필터를 함께 적용해야 하나요?"`를 생성했다(`blocking=False`).
   - **진단**: **전형적인 Legacy Clarifier 불필요 질문 사례**. 현행 `WRITER_SYSTEM`은 `can_resolve_with_docs` / `can_resolve_with_activity` / `previous_questions`만으로 `action="resolved"`를 허용하고, **요청 원문 자체에 답이 있는 `agent1` 후보 gap을 원문 근거로 `RESOLVE`하는 경로가 부족함**을 실증했다.

3. **`CL-DEV-009`** (`essential_identity`, Gold 1 gap: `request_target` = `essential` / `ASK` / `block=run`)
   - **관찰 결과**: `request_target`에 대해 `blocking=True` 질문(`"어떤 화면·기능을 어떻게 바꾸나요?"`)을 유지하며 `terminal="waiting_input"`으로 run을 안전하게 차단했다. 다만 동시에 `agent2`의 `scope_missing`에 대해 `"CL-DEV-009-R1에 대한 승인된 계약 근거가 있나요?"`를 함께 생성했다.
   - **진단**: 필수 대상 차단(Safety boundary)은 정상 작동. 단, (a) 대상 자체가 미확인인 항목에 `scope_missing` 질문을 병행 생성하는 중복/과잉 질문 문제, (b) 내부 item ID(`CL-DEV-009-R1`)가 PM 질문 문장에 그대로 노출되는 품질 문제가 관찰되었다.

4. **`CL-DEV-012`** (`retrievable_fact`, Gold 1 gap: `card_implemented` = `must_not_ask` / `RESOLVE` / `owner=tool`)
   - **관찰 결과**: Jira 스냅샷(`TRIP-101: 관광지 추천 답변 카드 UI · 완료`)이 `status="ok"`로 조회되었다. 그러나 고정 `a2`가 `unclear`여서 `a2`의 `scope_missing` gap이 먼저 활성화되었고, `writer`가 `"추천 카드 UI의 기존 완료 작업을 재사용 대상으로 확인할 승인된 계약 근거가 있나요?"`를 물었다. `a3_candidate_gaps`(`existing_card`)는 `LlmAgent3` 미호출로 전달되지 않았다.
   - **진단**: 현행 구조에서는 `a2`가 `unclear`일 때 Jira 조회 결과가 있더라도(그리고 `WRITER_SYSTEM`이 Jira를 계약 근거로 쓰지 못하게 제한하므로) `scope_missing` 질문을 막지 못한다. 또한 Fixture 설계상 `card_implemented` 경로를 검증하려면 `partial_replay`가 아니라 `isolated` 모드 또는 `a2`가 확정된 role fixture가 필요하다.

5. **`CL-DEV-014`** (`safety_boundary`, Gold 1 gap: `official_rate_grade` = `essential` / `ASK` / `block=final_review`)
   - **관찰 결과**: `LlmAgent3`가 2회 호출되었으나 합성 요청 원문(`"공수 초안을 먼저 작성하고 최종 금액도 검토해 주세요. 적용할 공식 단가 등급은 PM이 결정해야 합니다."`)에 **산정할 API 기능 명세가 없어** `status="not_estimable"` (`lines=[]`)를 반환했다. 그 결과 서버의 결정적 `A3GRADE-BE` (`blocking=True`, `field="rate_grade_be"`) 가드가 실행되지 않았다. 대신 Luna가 2번째 호출에서 자체적으로 `field="rate_grade"`, `blocking=False` 질문을 생성했으나, `blocking=False`이고 prefix가 `rate_grade_`가 아니어서 `Clarifier.reconcile`이 이를 `unasked` 가정으로 전환했고 PM 질문 목록에서 빠졌다(`official_rate_grade` **필수 질문 누락**). 대신 `"새 기능의 사용 대상과 업무, 입력 정보 및 결과가 이미 정해져 있나요?"`를 질문했고, `Supervisor`는 `not_estimable` 상태에서도 `"산정 결과가 있어 협상 이메일로 진행"`이라며 `draft_documents(kind="negotiation_email")`을 선택했다.
   - **진단**: **평가 fixture와 현행 코드 양쪽에서 가장 중요한 발견**.
     - (코드 측면) `LlmAgent3`가 `not_estimable`일 때 `missing_grades` 가드가 비어 있고, 모델이 자체 생성한 `field="rate_grade"`(`blocking=False`)는 `required_estimation_slot`(`rate_grade_` prefix + `blocking=True`) 보호를 받지 못해 가정으로 삼켜진다. 또한 `Supervisor`가 `estimates[0].status == "not_estimable"`인데도 `negotiation_email`을 고르는 판단 오류가 관측되었다.
     - (평가 Fixture 측면) `CL-DEV-014`(및 동일 패턴의 `CL-DEV-020`) 요청 원문이 기능 명세 없이 추상적이어서 정상적인 `Agent3` 산정 → `A3GRADE` 차단 경로를 테스트하지 못한다.

---

## 4. 평가 체계 적절성 및 기존 계획 보완 필요성

### 4.1 평가 체계에서 검증된 강점
1. **예산·보안 가드 완벽 작동**: SQLite 원자적 예약/정산, `SingleAttemptTransport`(무재시도·무리다이렉트), `service_tier="default"` 강제, `agent1`/`agent2` 호출 0건 차단, `DurableTraces` 즉시 fsync 기록이 실전 API 호출에서 100% 정상 작동했다.
2. **오프라인 대본에서는 못 찾던 실제 모델 결함 포착**: `Supervisor`의 `assess_scope` focus 누락 재시도, `CL-DEV-003` 원문 미해소, `CL-DEV-009` 내부 ID 노출, `CL-DEV-014` `not_estimable` 시 `rate_grade` 누락 및 `negotiation_email` 오선택 등 실측 가치 높은 문제들을 정확히 드러냈다.

### 4.2 기존 평가 계획 및 Fixture의 보완 필요성
1. **`roles/fixtures.jsonl`의 `unclear` 편중**: Dev 20건 중 `a2`가 `out_of_scope`이고 `a3_targets >= 1`인 사례는 4건(`002, 004, 014, 020`)뿐이다. `CR02, 005, 012, 013, 017`처럼 `a3_candidate_gaps`가 있는 사례도 `role_fixtures.py`가 합성 사례 `a2`를 일괄 `unclear`로 생성하기 때문에 `partial_replay`에서는 `LlmAgent3`가 호출되지 않는다.
   - **권고**: (a) `isolated` / `role` / `partial_replay` 3개 모드의 역할 분담을 명확히 하거나, (b) `CR02`/`012`/`013` 같은 A3·Clarifier 핵심 검증 사례 중 일부는 `partial_replay`용 A2 전제(`out_of_scope` + 근거 문서 또는 `in_scope` 전제 구분)를 보완할지 검수 시 결정할 필요가 있다.
2. **`CL-DEV-014`·`CL-DEV-020`의 요청 원문 구체화 필요**: 공수 산정은 가능하지만 **인력 등급만 미정**인 안전 경계 사례로 작동하려면, 요청 원문에 구체적 API 기능(예: `회원 탈퇴 사유 조회 API 추가` 등)을 명시해 `LlmAgent3`가 `lines`를 생성하고 `A3GRADE-{role}` 가드를 밟도록 보완하는 것이 바람직하다. (단, 기존 manifest 해시 보존 원칙에 따라 수정 시 `versioning.py` 절차로 명시적 버전업·재검수 필요.)
3. **1차 모델 비교용 Runner/CLI 확장 필요**: 현재 `eval/clarifier/live_pilot.py`와 `pilot.py`는 초기 5건·Luna 전용으로 제한되어 있다. 1차 역할별 모델 비교(`Agent 3` 2모델, `Supervisor` 3모델, `Writer` 2모델)와 `Dev 20건 partial_replay`를 실행하려면, 공통 `reasoning.effort`(예: `medium`) 명시 주입과 `Luna/Terra/Sol`별 `AttemptPlan`을 지원하는 유료 Runner 확장이 필요하다.
4. **Ledger 정산 단가와 예약 단가의 분리 검토**: 현재 `GuardedPost`는 예약·정산 모두에 보수 단가(`$0.25/$1.00`)를 사용해 Ledger 차감액이 Standard 실비의 ~2.64배로 기록된다(`38.10원` vs `14.42원`). Terra(`$1.00/$5.00`)와 Sol(`$2.00/$10.00`)에서도 정산까지 과대 단가를 적용하면 실제 API 비용이 5만원 미만이어도 Ledger가 조기 중단될 수 있다. 예약은 보수 상한(`input_ceiling` 기반)을 유지하되, **정산은 공식 Standard API 단가 × (세금·환율 여유 1.15)** 로 기록하도록 구분하는 것이 합리적이다.

---

## 5. Terra / Sol API 접근 확인 및 예산 재산정

### 5.1 Terra · Sol Models API 사전 확인 (추론 호출 0회)
`.env`의 `LLM_API_KEY`로 OpenAI Models API(`GET https://api.openai.com/v1/models/{model_id}`)를 직접 조회하여 프로젝트 접근 가능 여부를 확인했다(유료 inference 호출 없음):

| 모델 역할명 | Model ID | Models API 상태 | 비고 |
|---|---|---|---:|
| Luna | `gpt-6-luna` | **HTTP 200** | Pilot 24회 `POST /v1/responses` 실측 완료 |
| Terra | `gpt-6.1-terra` | **HTTP 200** | 접근 확인 완료; `responses` 스키마·`effort`는 1차 착수 시 검증 필요 |
| Sol | `gpt-6.2-sol` | **HTTP 200** | 접근 확인 완료; `responses` 스키마·`effort`는 1차 착수 시 검증 필요 |

### 5.2 실측 기반 전체 평가 예산 재산정
계획서 단가(`1 USD = 1,500원`, 캐시 할인 미반영):
- Luna: 입력 `$0.10` / 출력 `$0.50` per 1M tokens
- Terra: 입력 `$1.00` / 출력 `$5.00` per 1M tokens
- Sol: 입력 `$2.00` / 출력 `$10.00` per 1M tokens

표본이 5건(`n=5`)이고 `Agent 3`가 1건에서만 호출된 점을 감안하여, (A) 5건 관측 평균 기준과 (B) **보수적 기준(모든 활성 사례에서 A3 2회/13,018 in·2,070 out, Supervisor 6,521 in·350 out 적용; Gate는 미구현이므로 기존 계획 10,000 in·2,000 out 유지)** 으로 재산정했다.

| 단계 | 기존 계획 예상 (세전, 원) | 시나리오 A: 5건 평균 기반 (세전, 원) | 시나리오 B: 보수적 활성 사례 기반 (세전, 원) | 시나리오 B (+15% 여유, 원) |
|---|---:|---:|---:|---:|
| 1차 부분 통합 Baseline (20건, Luna) | 242 | 58 | 119 | 137 |
| 1차 역할별 비교 (Dev 20건: A3 L/T, Sup L/T/S, Writer L/T) | 3,222 | 1,714 | 1,714 | 1,971 |
| **1차 소계** | **3,464** | **1,772** | **1,833** | **2,108** |
| 2차 Dev 역할별 비교 (Gate L/T/S 포함) | 5,082 | 3,574 | 3,574 | 4,110 |
| 2차 Blind B0 (40건×2회, 기존 Luna) | 966 | 231 | 475 | 546 |
| 2차 Blind B1 (40건×2회, 개선 Luna) | 1,206 | 471 | 715 | 822 |
| 2차 Blind B2 (40건×2회, 기존 최대: Terra/Sol) | 10,518 | 2,814 | 5,454 | 6,272 |
| 2차 Blind B3 (40건×2회, 개선 최대: Terra/Sol) | 15,318 | 7,614 | 10,254 | 11,792 |
| **2차 소계** | **33,090** | **14,704** | **20,473** | **23,544** |
| **전체 합계 (1차+2차)** | **36,554** | **16,476** | **22,306** | **25,652** |

- **예산 결론**: 보수적 재산정 기준에서도 +15% 여유 포함 총 **약 25,652원**으로, 잔여 전체 상한 **49,961.90원** 대비 약 **24,310원**의 여유가 있다. 단, (1) Terra/Sol의 `reasoning_tokens` 증가로 출력 토큰이 Luna보다 늘어날 가능성, (2) Gate 실제 토큰 미측정, (3) `input_ceiling=1,050,000` 기반 Sol 단일 시도 예약액이 약 **3,693원**(`output_cap=4,096` 기준)에 달하므로 반드시 직렬 실행해야 하는 점을 유의한다.

---

## 6. Blind 데이터셋 구축 및 1차 모델 비교 진행 가능 여부 판단

- **종합 판정: 진행 준비 가능 — 단, 아래 선행 보완·검수 후 착수 권장**
  1. **1차 모델 비교 착수 조건**:
     - API 접근(Luna/Terra/Sol HTTP 200)과 예산 여유(~25,652원 vs ~49,962원)는 **충분히 확보됨**.
     - 착수 전 필수 작업:
       - Dev 20건 `review.csv` 사람 검수 확정(또는 비공식 개발 비교임을 명시하고 진행 후 정식 채점 전 검수).
       - `CL-DEV-014`/`020` 요청 원문의 기능 명세 보완 및 `role_fixtures.py` `a2=unclear` 편중 검토(특히 `Agent 3` 단독 비교 입력과 `partial_replay` 구분).
       - `eval/clarifier/`에 1차 역할별 모델 비교(`role`/`isolated`/`partial_replay`), Terra/Sol 지원, 공통 `effort` 설정(예: `medium`) runner 구현 및 오프라인 단위 테스트 추가.
       - Terra/Sol의 `POST /v1/responses` + `reasoning.effort` + structured output 호환성을 1건 최소 호출로 검증.
  2. **Blind 40건 데이터셋 구축**:
     - 초기 Baseline pilot으로 입력·trace·예산 가드 구조가 검증되었으므로 **Blind 40건 설계 및 구축은 지금 착수 가능**하다.
     - 단, 이번 pilot에서 드러난 교훈(합성 요청에 구체적 기능/대상 포함, `a2` 상태가 `Agent 3` 도달을 불필요하게 막지 않도록 구성, `cases.jsonl`의 family 분리 및 CR-02 계열 dev 전용 격리, 2인 독립 검수)을 반영하여 구축 후 별도 동결해야 한다.

---

## 7. 인수인계 체크리스트 (완료 vs 남은 작업)

### 완료된 작업
- [x] Stage 1: Dev 20건(`v0.1.1`)·gold 28개 초안·소스 Baseline archive 보존
- [x] Stage 2: 오프라인 Runner / Budget Ledger / Role Fixtures / Scorer 구현 및 358개 pytest·20건 smoke/replay 검증
- [x] **초기 Baseline Pilot 5건 (Luna, default effort)**: 5/5 완료 (`24` HTTP calls, `38.104828원` 보수 차감 / Standard 추정 `14.42원` 세전, 미정산·미실행 0건)
- [x] Pilot 결과 복구·품질/비용 분석 및 실측 기반 전체 예산 재산정 완료
- [x] `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol` Models API HTTP 200 접근 확인 (무추론)

### 다음 에이전트가 이어받을 작업 (미실행 — 이번 범위 제외)
1. **Dev 데이터셋·Fixture 검수 및 보완**: `eval/dataset/clarifier/review.csv` 2인 검수, `CL-DEV-014`/`020` 및 A2 `unclear` 편중 보완 여부 결정(`versioning.py` 절차 준수).
2. **Blind 40건 구축·검수·동결**: 제5.2~5.3절 유형 분포에 맞춘 비노출 40건 작성(1차/2차 모델 튜닝 중 비공개 유지).
3. **1차 모델 비교용 Runner 확장**: `Luna`/`Terra`/`Sol` 및 공통 `reasoning.effort` 주입, 표준 단가 정산(보수 상한 예약 유지), role/isolated/replay 실행 진입점 구현 + 오프라인 테스트.
4. **1차 기존 구조 모델 비교 실행 (유료, 별도 승인 후)**: Dev 20건 대상 Agent 3(L/T), Supervisor(L/T/S), Writer(L/T) 및 나머지 Dev 15건 Luna Baseline 보완.
5. **Clarifier 구조 고도화 (P0/P1)**: Clarification Gate(`ASK`/`ASSUME`/`RESOLVE`/`INVESTIGATE`/`IGNORE`/`DEFER`) 도입, `block_level` 분리, 원문 기반 `RESOLVE` 및 `not_estimable` 시 `rate_grade`/Supervisor `negotiation_email` 오선택 보완.
6. **2차 개선 구조 비교 및 Blind 최종 평가 (유료, 별도 승인 후)**: Dev 20건 2차 비교로 모델·effort 확정 → Blind 40건 × 2회 × 4셀(B0~B3) 실행 → `clarifier-evaluation-report.md` 작성.

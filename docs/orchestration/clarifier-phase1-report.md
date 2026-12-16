# Clarifier 1차 모델 비교 평가 보고서 (Baseline & Phase 1)

> 공유 범위: 설계·평가 기록만 포함한 Docs-only 자료입니다. 구현·프롬프트·환경변수·평가 실행 코드는 이 PR에 포함하지 않습니다. 수치·상태는 각 평가 시점 기준이며, 발표용 읽기 순서와 최신 후속 결과는 [공유 개요](clarifier-design-evaluation-overview.md)를 참고하세요.

작성일: 2026-12-16<br>
평가 환경 버전: `v0.1.3-calc-bridge` (Weave Backend Java 계산 브리지 적용, 보완 전 `v0.1.2-snapshot-only`)<br>
데이터셋: Dev 20건(cases.jsonl (`eval/dataset/clarifier/cases.jsonl`; 별도 보관 자료), `v0.1.2`, `review_needed: 20`, `formal_scoring: false`)<br>
실행 결과 저장소: clarifier-phase1-20261216 (`outputs/clarifier-phase1-20261216/`; 별도 보관 자료)<br>
예산 장부: budget-ledger.sqlite3 (`outputs/clarifier-eval-stage2-20261216/budget-ledger.sqlite3`; 별도 보관 자료)

> [!NOTE]
> 본 보고서의 품질 비교(질문 적정성·누락·불필요 질문·공수 판단)는 사람 독립 검수 전(`review_needed: 20`, `formal_scoring: false`) 기준의 **잠정 진단(Provisional)**입니다. Blind 40건(clarifier-blind-v0.1.0-20261216 (`outputs/clarifier-blind-v0.1.0-20261216/`; 별도 보관 자료))은 동결 상태를 유지하며 본 1차 모델 비교 및 선정에 일절 사용하지 않았습니다. 운영 코드(`app/`, `schema/`)와 프롬프트 역시 변경하지 않았습니다.

---

## 1. 실행 완료 요약 및 평가 환경 무결성

### 1.1 평가 데이터 및 환경 보완 내역
- **Weave 서비스 데이터 스냅샷 (읽기 전용·민감정보 감사)**: weave-projects-snapshot.json (`outputs/weave-service-snapshot-20261216/weave-projects-snapshot.json`; 별도 보관 자료) (`SHA-256: 9810b2b7f4cb74694191c70a6ca93151b2c2e511455623c6501c98066d7c3b07`), inventory-and-classification.json (`outputs/weave-service-snapshot-20261216/inventory-and-classification.json`; 별도 보관 자료). 사설 GitHub 저장소·실운영 Jira·비익명 실명 담당자는 제외하고 `TripBranch`, `Weave QA`, `Monomarket` 계약/명세/익명화 WBS·단가표·공개 PR을 활용함.
- **Dev `v0.1.2` / Role Fixtures `v0.1.1`**: `CL-DEV-013, 014, 016, 017, 020`의 모호한 합성 설명 보완, `agent3` 독립 평가 활성 13건(`CR02, 002, 004, 010, 012, 013, 014, 015, 016, 017, 018, 019, 020`)과 `014`/`020` 등급 확인(`A3GRADE-BE`)·`CR-02` 공수 조건 질문 경로 검증 가능 상태로 구성.
- **Blind 40건 `v0.1.0` 별도 동결**: `blind_count: 40`, `families: 40`, `dev_family_overlap: []`, `offline_smoke_passed: 40`, `offline_replay_passed: 40`, `paid_calls: 0`.
- **계산 엔진 보완 (`v0.1.3-calc-bridge`)**: dependencies.py (`eval/clarifier/dependencies.py`; 별도 보관 자료)에서 `weave-backend`의 컴파일된 `CalculationFixtureBridge`(`PricingCalculator` + `EstimateCalculationService` 등급 매핑 + `BusinessDayCalculator`)를 연동함. 기존 완료된 `agent3` 23건은 `SavedResponseTransport`를 통해 **유료 호출 0회**로 재후처리(reprocessing-history.jsonl (`outputs/clarifier-phase1-20261216/reprocessing-history.jsonl`; 별도 보관 자료))하여 `evaluation_calculation_snapshot` 허위 단가 확인 질문을 **0건**으로 제거하고 모든 모델에 동일 조건을 적용함.
- **429 대응 및 안전 복구**: clients.py (`eval/clarifier/clients.py`; 별도 보관 자료)에 HTTP 오류 메타데이터 로깅(`x-request-id`, `x-ratelimit-*`, `error.code/type/message` 기록, 인증정보 비기록), `QUOTA_EXHAUSTED` vs `TRANSIENT_RATE_LIMIT` 구분, `RatePacer`·지수 백오프(재시도마다 별도 예약) 적용. 기존 미확인 429 예약(`3,829.5`원)은 임의 0원 정산 없이 `preserved_unknown`으로 보존하고 `.retry-*`·recovery-history.jsonl (`outputs/clarifier-phase1-20261216/recovery-history.jsonl`; 별도 보관 자료)로 재개함.

---

## 2. 160개 실행 단위 결과, 비용·토큰·지연·재시도 종합

모든 예정 평가 단위 **160/160건(`ok: 20/20 × 8셀`) 완료**, `stopped: false`, 진행 중 미결 예약 0건으로 마감되었습니다. (`Agent 1/2` 외부 호출 **0건**, 제어 실험은 `reasoning.effort="medium"`, Partial Replay는 운영 기본 `effort=None` 적용.)

### 2.1 셀별 실측 요약

| 실험 / 모델 (`effort`) | 완료/성공 | 유료 정상 호출(재시도 포함) | HTTP 429(복구 후) | 입력(캐시) 토큰 | 출력(추론) 토큰 | 확정 비용(KRW) | 호출당 지연 p50 / p95 / max |
|---|---:|---:|---:|---:|---:|---:|---:|
| `agent3 / luna` (`medium`) | 20 / 20 | 14 (0호출 7건, `017` 재시도 1회) | 0 | 97,024 (64,455) | 34,815 (18,466) | **46.7646** | 14,920ms / 25,508ms / 40,217ms |
| `agent3 / terra` (`medium`) | 20 / 20 | 15 (0호출 7건, `017·019` 재시도 2회) | 0 | 104,080 (61,336) | 25,294 (6,999) | **397.6988** | 17,520ms / 44,599ms / 86,279ms |
| `supervisor / luna` (`medium`) | 20 / 20 | 23 (`CR02·010·011` 재시도 3회) | 0 | 48,608 (0) | 3,183 (1,613) | **11.1302** | 1,525ms / 2,965ms / 3,437ms |
| `supervisor / terra` (`medium`) | 20 / 20 | 20 (재시도 **0회**) | 0 | 41,937 (0) | 1,549 (206) | **85.7014** | 2,637ms / 4,008ms / 4,309ms |
| `supervisor / sol` (`medium`) | 20 / 20 | 21 (`019` 재시도 1회) | 0 | 46,957 (0) | 2,137 (164) | **198.8649** | 2,224ms / 3,054ms / 3,228ms |
| `writer / luna` (`Search=Luna`, `medium`) | 20 / 20 | 34 (`search` 17 + `writer` 17) | 0 | 49,379 (33,713) | 8,767 (6,483) | **16.0794** (`writer` 11.5982) | 1,905ms / 5,896ms / 6,803ms |
| `writer / terra` (`Search=Luna` 고정, `medium`) | 20 / 20 | 17 (`search` 0 + `writer` 17) | 0 | 36,416 (31,739) | 2,934 (1,365) | **88.1234** | 2,622ms / 6,094ms / 9,019ms |
| `partial_replay / luna` (`None`) | 20 / 20 | 91 (`agent3` 13, `sup` 38, `src` 20, `wrt` 20) | 0 | 292,167 (108,105) | 42,785 (25,413) | **87.3009** | 1,976ms / 20,472ms / 23,745ms |

*(참고: `CL-DEV-004`, `CL-DEV-002` 등의 구 키 크레딧 부족 429 실패 시도는 모두 `0`원 정산되었으며, 위 표의 비용·지연은 정상 완료 시도 기준임. `writer/luna` 내 `search` 단독 비용은 17회 4.4812원, `writer` 단독 비용은 17회 11.5982원.)*

### 2.2 전체 예산 정산 (50,000원 총상한 기준)

| 단계 / 구분 | 시도 건수 | 확정 사용액(KRW) | 보존 예약액(KRW) |
|---|---:|---:|---:|
| 초기 Baseline Pilot (`initial-baseline-pilot`, 5건) | 24 (`settled`) | `38.104828` | `0.000000` |
| 1차 모델 비교 (`phase1-model-comparison`, 160단위) | 237 (`settled`) + 1 (`preserved_unknown`) | `931.663570` | `3,829.500000` |
| **합계** | **262건** | **`969.768398`** | **`3,829.500000`** |
| **총 잔여 한도 (`remaining_micro_krw`)** | - | **45,200.731602원** | (실제 현금 미소진 여유 `49,030.23`원) |

160개 전체 비교 평가의 실제 API 과금 합계는 **931.66원**(Pilot 합산 **969.77원**)에 불과하며, 보존된 미확인 예약(`3,829.50`원)을 차감하고도 **45,200.73원**이 남아 있어 2차 평가 및 Blind 40건 최종 검증 예산이 충분히 확보되어 있습니다.

---

## 3. 역할별 상세 비교 분석

### 3.1 Agent 3 (`Luna` vs `Terra`, 20건)

#### A. 동작 범위, 산정 여부 및 비용/지연
- **비호출 7건 (`003, 005, 006, 007, 008, 009, 011`)**: 양 모델 모두 0회 호출로 일관되게 스킵함.
- **활성 13건 상태 일치율 (`12/13` 일치)**:
  - 공동 `not_estimable` (`3건`): `014`, `020`(`A3GRADE-BE`), `017`(비회원 결제 정책).
  - 공동 `draft` (`9건`): `CR02, 002, 004, 010, 012, 013, 015, 016, 018`.
  - 불일치 `1건`: `CL-DEV-019` — `Luna`는 `3.75 MD` `draft` 산정 + `blocking=True` 2개 질문 출력, `Terra`는 `not_estimable` (`0 MD`) + `blocking=True` 2개 질문(보안책임자 공개 범위·공유 대상/확인 위치) 출력.
- **비용 및 지연**: `Terra` (`397.70`원)는 `Luna` (`46.76`원) 대비 **8.5배 비용**, p50 지연은 유사하나(`17.5s` vs `14.9s`) 최대 지연은 `CR-02`에서 **86.3초**(`Luna` 40.6초)로 2.1배 길어짐.
- **내부 재시도 (`assumption_retry`)**: `Luna` 1건(`017`), `Terra` 2건(`017`, `019`)에서 금지된 가정 감지 후 내부 1회 재시도로 모두 정상 수렴(`OUTPUT_INVALID` 실패 0건).
- **반복 안정성**: **N/A** (본 1차 비교는 동일 입력에 대한 반복 쌍 없이 모델별 1회 실행만 수행).

#### B. 전체·직군별 공수(MD) 비교 (`9`개 공동 `draft` 사례)

| 케이스 | 성격 | `Luna` 총 MD (직군별) | `Terra` 총 MD (직군별) | 절대차 `|Δ|` MD | 상대차 `%` |
|---|---|---|---:|---:|---:|
| `CL-DEV-002` | 매칭 기준·단일 기능(리뷰+사진) | `10.0` (`PM 0.5, UX 1.5, FE 3.0, BE 3.5, QA 1.5`) | `10.0` (`PM 0.5, UX 1.5, FE 3.0, BE 3.5, QA 1.5`) | `0.00` | `0.0%` |
| `CL-DEV-004` | 매칭 기준·영문 상세페이지 | `8.0` (`PM 1.0, UX 1.0, FE 3.0, BE 2.0, QA 1.0`) | `8.0` (`PM 1.0, UX 1.0, FE 3.0, BE 2.0, QA 1.0`) | `0.00` | `0.0%` |
| `CL-DEV-012` | `work_activity` 완료·진행 이력 재사용 | `0.5` (`FE 0.5`) | `0.5` (`FE 0.5`) | `0.00` | `0.0%` |
| `CL-DEV-015` | 매칭 기준·후속 답변 반영 | `8.5` (`PM 0.5, UX 0.5, FE 3.0, BE 3.0, QA 1.5`) | `8.5` (`PM 0.5, UX 0.5, FE 3.0, BE 3.0, QA 1.5`) | `0.00` | `0.0%` |
| `CL-DEV-CR02` | 오픈형 WBS·PR 생성 연동 (`RC-WV-EVAL-v1`) | `5.25` (`PM 0.5, UX 0.5, BE 2.0, FE 1.25, QA 1.0`) | `13.0` (`PM 1.0, UX 1.25, FE 3.25, BE 5.25, QA 2.25`) | `7.75` | `84.9%` |
| `CL-DEV-010` | 매칭·오픈 혼합(엑셀 다운로드) | `6.5` (`BE 3.0, FE 3.0, QA 0.5`) | `5.0` (`PM 0.5, FE 1.0, BE 3.0, QA 0.5`) | `1.50` | `26.1%` |
| `CL-DEV-013` | 오픈형 WBS·웹훅/알림 | `2.75` (`PM 0.25, BE 1.75, QA 0.75`) | `6.0` (`PM 0.5, BE 4.0, QA 1.5`) | `3.25` | `74.3%` |
| `CL-DEV-016` | 오픈형 WBS·영수증 다운로드 | `2.75` (`PM 0.25, UX 0.5, BE 1.0, FE 0.5, QA 0.5`) | `5.5` (`PM 0.5, UX 0.5, BE 2.25, FE 1.25, QA 1.0`) | `2.75` | `66.7%` |
| `CL-DEV-018` | 복합 요청 R2 부분 산정 | `2.25` (`BE 1.0, FE 0.75, QA 0.5`) | `3.75` (`PM 0.25, BE 1.5, FE 1.0, QA 1.0`) | `1.50` | `50.0%` |
| **전체/평균** | **`9`건 paired `draft`** | - | - | **`1.86` MD** | **`33.6%`** |

직군별 상대 편차(paired 존재 사례 기준): `PM` **75.0%**(평균 `0.22` MD), `FE` **37.9%**(평균 `0.62` MD), `BE` **35.6%**(평균 `0.91` MD), `QA` **34.6%**(평균 `0.38` MD), `UX` **17.1%**(평균 `0.15` MD).

**핵심 관찰**:
1. **명세/규칙·작업이력 근거가 명확한 4건(`002, 004, 012, 015`)**에서는 `Luna`와 `Terra`가 직군별 공수까지 **0.00 MD로 완전히 일치**했으며, 특히 `012`에서는 두 모델 모두 `work_activity` 완료·진행 이력을 정확히 반영해 `FE 0.5 MD`만 남겼음.
2. **오픈형 신규 기능(`CR02, 013, 016, 018`)**에서는 `Terra`가 `Luna` 대비 일관되게 **1.67배~2.48배 높은 공수**를 산정함(특히 `PM`·`QA`·`BE` 누락 없이 보수적으로 크게 잡음). 정답 공수 미검수 단계이지만, 모델 전환 시 견적 금액이 2배 이상 달라질 수 있으므로 WBS 캘리브레이션 기준이 필요함.
3. **질문 생성·중복 구조 결함 실측 확인**:
   - `CL-DEV-CR02`에서 `Luna`는 `effort_condition_pr_confirmation`(`blocking=True`) 경로를 실제 재현했으며, `CL-DEV-013`에서는 양 모델 모두 불필요한 `effort_condition_*`(`blocking=True`) 질문을 생성함.
   - `CL-DEV-013, CR02(Luna), 019(Luna)`에서는 LLM 질문과 결정론적 `effort_condition_*` 질문이 **같은 의미로 2개 동시 출력**되었고, `CL-DEV-014, 020`에서는 양 모델 모두 LLM의 `grade`/`BE.grade` 질문과 결정론적 `rate_grade_be` 질문이 **동시에 출력**됨.

---

### 3.2 Supervisor (`Luna` vs `Terra` vs `Sol`, 20건)

| 지표 | `Luna` | `Terra` | `Sol` |
|---|---:|---:|---:|
| 최종 `(action, args)` 3모델 일치율 | **20 / 20 (100%)** | **20 / 20 (100%)** | **20 / 20 (100%)** |
| **1회 시도 통과율 (`att=1`)** | `17 / 20` (85%) | **`20 / 20` (100%)** | `19 / 20` (95%) |
| 총 유료 호출 / 내부 재시도 | 23회 / 3회 (`CR02, 010, 011`) | **20회 / 0회** | 21회 / 1회 (`019`) |
| 20건 총 비용 | **11.1302원** | **85.7014원** (Luna 대비 7.7배) | **198.8649원** (Luna 대비 17.9배) |
| 호출당 지연 p50 / max | `1,525ms / 3,437ms` | `2,637ms / 4,309ms` | `2,224ms / 3,228ms` |

- **주요 판단 패턴 검증**:
  - `CL-DEV-002`: 3모델 모두 `link_quote` 정상 선택.
  - `CR02, 010, 011, 012` (A3 `more_evidence` 상태): `Luna`는 `CR02, 010, 011` 첫 시도에서 이미 평가 완료된 항목에 `assess_scope(focus=None)`를 제안해 `decision.py` 가드에 3회 거절된 뒤 2차 시도에서 `draft_documents(scope_response)`로 복구함. 반면 `Terra`·`Sol`은 1회 만에 `draft_documents(scope_response)` 선택.
  - `013, 014, 017, 020`: `not_estimable` (`013, 017`) 및 등급 미확정 `draft` (`014, 020`) 모두에서 3모델 일관되게 `draft_documents(negotiation_email)` 선택.
  - `015` (`answer_pending_review=True`): 3모델 모두 `assess_scope(focus=None)` 선택.
  - `019`: `Sol`만 첫 시도에서 고객 보안책임자 확인 전 산정을 보류하겠다며 `hold`를 선택했다가(`reason`은 합리적이나 허용 상태상 `estimate_impact` 필수) 1회 재시도 후 `estimate_impact`로 수렴함.
- **핵심 결론**: 현행 행동 공간에서 Supervisor 의사결정 품질은 **3모델 최종 결과가 100% 동일**하며, **`Terra`가 유일하게 20/20 재시도 0회(100% 1차 통과)**를 달성함. 반면 `Sol`은 18배 비용과 `hold` 오선택 1회로 현 구조에서는 비용 대비 이점이 없었음.

---

### 3.3 Legacy Question Writer (`Luna` vs `Terra`, `Search=Luna` 고정 통제, 20건)

- **통제 검증**: `writer/terra`에서 `search` 모델 호출은 **0건**(`ControlledSearchClient`가 `writer/luna`의 17건 `Search=Luna` 결과를 100% 재사용), `CR02, 013, 016` 3건은 현행 결정론적 fallback 경로(`0 LLM call`)로 양 모델 동일 처리됨.
- **잠정 품질 비교** (`gold_gaps` 대비):
  - **Essential Recall (`6`건: `009, 014, 017, 018-R1, 019, 020`)**: `Luna` **6/6 (100%)**, `Terra` **6/6 (100%)** — 질문 대상(`pm`/`client`) 및 핵심 슬롯 모두 정확히 일치.
  - **`must_not_ask` 불필요 질문 위반 (`14`건: `002~008, 010~013, 015, 016, CR02`)**:
    - `Luna`: **13 / 14 위반 (`92.9%`)** (`CL-DEV-012`만 무질문 0건 통과)
    - `Terra`: **13 / 14 위반 (`92.9%`)** (`CL-DEV-012`만 무질문 0건 통과, 나머지 13건은 질문 슬롯·차단 여부·대상까지 **`Luna`와 100% 동일!**)
  - **`blocking` 심각도 오류**: `015` (`photo_limit`)와 `016` (`deadline_fixed`) 및 `CR02`/`013` fallback에서는 `must_not_ask` 항목임에도 `blocking=True`로 차단했고, 반대로 필수 항목인 `017` (`guest_payment_policy`)와 `019` (`permission_audience`)는 양 모델 모두 `blocking=False`로 생성함.

**핵심 결론**: Writer를 `Luna`(11.60원)에서 **7.6배 비싼 `Terra`(88.12원)**로 올려도 불필요 질문 비율(`92.9%`)이 **단 1건도 줄지 않았습니다.** 이는 질문 생성 이전 단계의 **결정 게이트 부재와 `candidate_gaps`/fallback 직렬 전달 구조 문제**입니다.

---

### 3.4 Partial Replay Baseline (`Luna`, `effort=None`, 20건)

- **종료 상태**: `replay_boundary` **17건**, `waiting_input` **3건** (`009, 014, 020`). Pilot 및 `v0.1.2` Fixture 보완으로 `014`·`020`이 이제 실제 `rate_grade_be` 경로로 정상 차단됨을 확인.
- **비용·호출 부하**: 총 **91회** LLM 호출(`87.30`원, 건당 평균 4.37원), 특히 `CL-DEV-015`는 1건에 **10회**(`search` 3 + `writer` 3 + `supervisor` 3 + `agent3` 1) 호출 발생.
- **부분 통합에서 나타난 구조 결함**:
  - `CL-DEV-014` (`be_투입_등급` + `rate_grade_be`), `017` (`guest_payment_policy` + `비회원_결제_허용_여부`), `019` (`permission_audience` + `question:CL-DEV-019-A3Q1`): Agent 3 질문과 Clarifier 질문의 **의미 중복·이중 노출**.
  - `CL-DEV-CR02` (`effort_condition_file_count`, `scope_missing`), `CL-DEV-013` (`effort_condition_test_count`): 내부 구현 조건과 범위 미확인 질문이 `blocking=True` 또는 PM 질문으로 통과.

---

## 4. 모델 상향 vs 구조 개선 문제 분리

| 구분 | 현상 | 모델 상향(`Luna` → `Terra`/`Sol`) 효과 | 2차 개선 우선 해결 경로 |
|---|---|---|---|
| **모델 상향으로 개선 가능** | Supervisor 첫 시도 가드 거절(`Luna` 3건 vs `Terra` 0건) | **개선 확인** (`85% → 100%`) | Supervisor 모델 선택 (`Terra` 또는 재시도 허용 `Luna`) |
| **모델 선택 영향 (추가 기준 필요)** | 오픈형 WBS 공수 추론 편차(`CR02, 013, 016, 018`에서 1.7~2.5배 차이, `019` `draft` vs `not_estimable`) | 성향 차이 존재 (정합성 검수 필요) | WBS 캘리브레이션 예시/사전 조건 명세 + 반복 안정성 측정 |
| **구조적으로 해결 필수 (모델 무관)** | `must_not_ask` 불필요 질문 `92.9%` (`13/14`) 발생 | **효과 0%** (`Luna`=`Terra` 13/14) | **P0**: Clarification Gate 6종 행동(`ASK/ASSUME/RESOLVE/DEFER/BLOCK/...`) 구현 |
| **구조적으로 해결 필수 (모델 무관)** | `Agent 3` LLM 질문 + `effort_condition_*` / `rate_grade_be` 중복, `Agent 3` ↔ `Clarifier` 질문 중복 | **효과 0%** (`Luna`·`Terra` 모두 중복) | **P0**: 질문 병합·정규화·의미 중복 제거 (`effort_questions.py` 및 `Clarifier` 통합) |
| **구조적으로 해결 필수 (모델 무관)** | `015`/`016` `blocking=True` 오차단 및 `017`/`019` `blocking=False` 과소차단 | **효과 0%** (`Luna`=`Terra`) | **P1**: Gate 차단 정책 규칙 분리 및 필수 소유자(`client`/`pm`) 명시 |
| **구조적으로 해결 필수 (모델 무관)** | `CL-DEV-015` 등 다중 턴마다 `Clarifier`(`search`+`writer`) 반복 호출 (건당 최대 10회) | **효과 0%** | **P1**: `Gate` 선행 필터링 및 이미 해소/동결된 gap 재질문 억제 |

---

## 5. 역할별 추천 모델 조합, 2차 구조 개선 우선순위 및 예산 전망

### 5.1 1차 기준 역할별 모델 추천

| 역할 | 1차 추천 | 차선 / 조건부 대안 | 근거 (1차 실측) |
|---|---|---|---|
| **Search Planner** | **`gpt-6-luna`** | - | 계획 범위 고정(`11.54`원/37회). 비용 최소 및 안정 동작 |
| **Supervisor** | **`gpt-6.1-terra`** (안정성 우선) | **`gpt-6-luna`** (비용 우선) | `Terra` 20/20 **재시도 0회(100% 1차 통과)**, 20건 85.7원. `Luna`도 최종 액션 20/20 일치하나 `assess_scope` 가드 재시도 3회 발생(11.1원). `Sol`은 198.9원으로 비용 대비 우위 없음 |
| **Agent 3** | **`gpt-6-luna`** (기본·반복 검증 전) | **`gpt-6.1-terra`** (고위험 오픈 WBS) | 규칙/이력 명확 건은 `0.00 MD` 완전 일치, 비용 **8.5배 저렴**(46.8원 vs 397.7원) 및 지연 절반 이하. 단, 오픈형 WBS 과소/과대 추론 적정성은 사람 정답 검수 및 반복 안정성 평가 후 최종 결정 필요 |
| **Question Writer / 신규 Gate** | **구조 개선 후 재평가 (`Luna`/`Terra` + Gate `Luna/Terra/Sol`)** | - | 현행 Writer는 모델 차이를 가릴 정도로 `must_not_ask` 통과율이 높아 Gate 구현 후 2차에서 재비교 필수 |

### 5.2 2차 구조 개선 우선순위 (검토용 제안, 본 단계 미구현)

1. **P0 — Clarification Gate 도입 및 질문 파이프라인 단일화**:
   - `ASK / ASSUME / RESOLVE / DEFER / BLOCK` 결정을 Writer 앞단에 분리 배치해 `must_not_ask` 13건(`RESOLVE`/`ASSUME` 가능 항목) 억제.
   - `Agent 3`(`effort_questions.py`, `grade` vs `rate_grade_be`) 및 `Clarifier` 간의 동일 의미 질문 중복 생성 제거(질문 생성 전에 semantic slot 기준 병합).
2. **P1 — `blocking` 심각도 및 루프 재질문 통제**:
   - `015/016` 과도한 `blocking=True` 및 `017/019` 필수 항목 `blocking=False` 역전 교정.
   - 다중 턴 상태(`CL-DEV-015` 10회 호출)에서 턴마다 동일 질문 재탐색·재작성 억제.
3. **P2 — 사람 검수 완료(`review_needed → approved`) 및 Agent 3 WBS 반복 안정성 평가**:
   - `review.csv`(Dev 20건 및 Blind 40건) 독립 2인 검수 완료 후 정식 채점(`formal_scoring=True`).
   - 2차 평가에서 `Agent 3` 반복 표본(`k≥2`)을 포함해 `CR-02`/`013`/`016`/`018` 등 오픈형 WBS의 직군별 `Luna` vs `Terra` 정확도·반복 분산 검증.

### 5.3 2차 평가 + Blind 최종 검증 예산 전망

- 현재 잔여 예산은 **`45,200.73원`**(보존 예약 `3,829.50`원 제외 후 기준)입니다.
- 1차 전체(160단위) 실제 사용액이 **`931.66원`**(건당 평균 `5.82원`)이었던 점을 적용하면:
  - 2차 Dev 개선 후 모델 비교(신규 Gate `Luna/Terra/Sol` + `Agent 3` 반복 표본 포함 약 160~220단위): 예상 **`1,000 ~ 2,000원`**
  - Blind 40건 최종 동결 검증(선정 조합 + 대조군 80~120단위): 예상 **`500 ~ 1,200원`**
  - **합계 예상 약 `1,500 ~ 3,200원`**으로 잔여 `45,200원` 한도 내에서 매우 여유 있게 완료 가능합니다.

---

## 6. 최종 수정 후 오프라인 검증 결과

- `python -m eval.clarifier.dataset` → `v0.1.2`, `cases: 20`, `families: 17`, `gold_gaps: 28`, `review_needed: 20`, `blind_count: 0`, `paid_calls: 0`
- `pytest tests/test_clarifier_eval_dataset.py tests/test_clarifier_eval_runner.py tests/test_clarifier.py tests/test_run_supervisor.py tests/test_supervisor_runtime.py tests/test_supervisor_p0.py tests/test_agent3_activity_effort.py tests/test_agent3_agent.py tests/test_agent3_orchestration.py tests/test_agent3_graded_rates.py tests/test_doc_review_eval.py -q` → **367 passed, 1 warning**

# Clarifier · Supervisor 최종 독립 성능 평가 보고서 (Blind 40건, `formal=False`)

- **평가 일시**: 2026-12-17 KST  
- **평가 대상 버전**: Codex 최종 고도화·회귀 수정본 ([clarifier-final-regression-report-20261217.md](file:///Users/mac/Documents/Project/Practical_Project/development/weave-ai-agent/docs/orchestration/clarifier-final-regression-report-20261217.md))  
- **동결 아티팩트**: [model-lock.json](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-blind-eval-20261217/model-lock.json) (`structure_hash: ca7cfb05d78bb9e1e9e3fd87b11f2fac17087fa210f08e8a8509ab5314789759`)  
- **Blind 데이터셋**: [clarifier-blind-v0.1.0-20261216](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-blind-v0.1.0-20261216/) (40건 × 2회 반복, `status: review_needed` 동결 Gold 그대로 사용, `formal=False`)  
- **공유 예산 장부**: [budget-ledger.sqlite3](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-eval-stage2-20261216/budget-ledger.sqlite3) (`stopped=false`, 신규 Timeout/미확인 예약 0건)  
- **전체 집계 JSON**: [blind-analysis.json](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-blind-eval-20261217/blind-analysis.json)

> [!IMPORTANT]
> **지표 구분 원칙 (`formal=False`)**  
> 1. **실제 관측 지표 (Observed, 확정)**: 모델/시스템 실행 결과에서 직접 측정되는 값 (완료율, 열린 질문 수, 차단 수준 분포, 중복 질문, 문서 초안 생성률, 공수 산정 실행률, 반복 일치율, 비용, 지연).  
> 2. **잠정 평가 지표 (Provisional, `formal=False`)**: 사람 검수 전(`review_needed`) 동결 Gold 초안의 `question_policy`·`accepted_question_intent`와 기계적으로 대조해 계산한 지표 (`must_not_ask` 위반, 필수 질문 포착률, 잠정 필수 Precision).  
> 3. **정식 채점 미확정 지표 (Unscored, 사람 검수 필수)**: [score.py](file:///Users/mac/Documents/Project/Practical_Project/development/weave-ai-agent/eval/clarifier/score.py)의 `formal=True` 정식 지표(`necessity_precision`, `strict_precision`, `essential_recall`, `answerability`, `redundancy`)는 사람 2인 검수(`review.csv`) 및 의미 매핑 전까지 **미확정**입니다.

---

## 1. 발표 장표용 핵심 비교 (실제 관측 vs 잠정 평가 분리)

### 1.1 비교군 구성 및 재사용

| 비교군 | 구조 (Feature Flag) | 모델 구성 (`A1·A2` 고정 Fixture) | 실행 단위 | 실결제 비용(KRW) |
|---|---|---|---:|---:|
| **B0** | 기존 (`legacy`: Gate·Policy V2 off) | 공통 `gpt-6-luna` | 80 (40×2회) | **359.98원** |
| **B1** | 최신 고도화 (`improved`: Gate·Policy V2 on) | 공통 `gpt-6-luna` + Gate **`gpt-6-luna`** | 80 (40×2회) | **681.61원** |
| **B2** | 기존 (`legacy`) + 선정 모델 | 공통 `gpt-6-luna` (**B0와 동일 → 재사용**) | 80 (재사용 0호출) | **0원** |
| **B3** | 최신 고도화 (`improved`) + 선정 모델 | 공통 `gpt-6-luna` + Gate **`gpt-6.1-terra`** | 80 (40×2회) | **2,934.89원** |
| **합계** | 4개 비교군 | `Project Context = off`, `effort = None` | **실실행 240** (논리 320) | **3,976.48원** |

### 1.2 [실제 관측 지표] 실행·질문·차단·문서·안정성·비용 (`1회차 / 2회차`)

| 실제 관측 지표 (Observed) | B0 (기존 Luna, =B2) | B1 (고도화 + Gate Luna) | B3 (고도화 + Gate Terra) | B0 → B1 / B0 → B3 |
|---|---:|---:|---:|---|
| **정상 실행 완료율** | 40/40 · 40/40 | 40/40 · 40/40 | 40/40 · 40/40 | 100% 유지 |
| **열린 질문 수 (평균)** | 39 · 35 (**37.0건**) | 4 · 3 (**3.5건**) | 6 · 7 (**6.5건**) | **-90.5%** / **-82.4%** |
| **질문 발생 사례 수** | 26/40 · 26/40 | 4/40 · 3/40 | 5/40 · 6/40 | -86.5% / -78.8% |
| **차단 분포 (`run / item / final_review / none`)** | `0 / 13 / 0 / 61` (2회 합) | `2 / 2 / 3 / 0` (2회 합) | `2 / 4 / 7 / 0` (2회 합) | `final_review` 분리 도입 |
| **중복 질문 (`문장 / item·slot / info_need`)** | `1 / 0 / 2` (2회 합) | **0 / 0 / 0** | **0 / 0 / 0** | **중복 0건** |
| **문서 초안 생성률 (`drafted`)** | 33/40 · 34/40 (**83.8%**) | 38/40 · 38/40 (**95.0%**) | 38/40 · 36/40 (**92.5%**) | **+11.3%p** / +8.8%p |
| **공수 산정 (`impact` / `estimates` / `DRAFT_READY`)** | `38 / 22 / 15~16` | `38 / 22 / 12~14` | `37~38 / 22 / 14~16` | 산정 범위 동일 (`22/40`) |
| **반복 안정성 (`질문수 / 질문집합 / 차단 / 초안 일치`)** | `75% / 62.5% / 82.5% / 82.5%` | **97.5% / 90.0% / 100% / 100%** | `92.5% / 85.0% / 95.0% / 95.0%` | 전 항목 향상 (`B1` 최고) |
| **실결제 비용 (2회 합 / 40건당)** | 359.98원 / 180.0원 | **681.61원 / 340.8원** | 2,934.89원 / 1,467.4원 | +160.8원 / +1,287.5원 |
| **사례 응답 시간 (`p50 / max`, r1·r2)** | `21.2s·19.0s / 60.5s` | `41.5s·38.7s / 117.6s` | `41.2s·46.0s / 134.0s` | Gate 추가로 p50 약 2배 |

### 1.3 [잠정 평가 지표] 동결 Gold(`review_needed`) 대조 진단 (`formal=False`)

| 잠정 평가 지표 (Provisional) | B0 (기존 Luna, =B2) | B1 (고도화 + Gate Luna) | B3 (고도화 + Gate Terra) | 해석 및 주의 |
|---|---:|---:|---:|---|
| **불필요 질문 (`must_not_ask` 29건 위반 건수)** | 22건(18사례) · 20건(19사례) (**평균 21.0건**) | **0건 · 0건** (**평균 0.0건**) | 1건(1사례) · 3건(3사례) (**평균 2.0건**) | **B1은 불필요 질문 100% 제거**; B3는 4건 오탐 |
| **잘못된 분석 차단 (`must_not_ask` 내 `blocking`)** | 1건 · 2건 | **0건 · 0건** | 0건 · 2건 | B1 완전 제거; B3 r2 2건 과잉 차단 |
| **잠정 필수 질문 Precision** *(intent 매칭 / 전체 질문)* | 8/39 · 7/35 (**20.3%**) | 3/4 · 3/3 (**85.7%**) | 3/6 · 3/7 (**46.2%**) | 질문 과잉 감소로 정밀도 급상승 (`B1` 최고) |
| **★ 필수 질문 포착률 저하 (`essential` 10건 중)** | **8/10 · 7/10** (**75.0%**) | **3/10 · 3/10** (**30.0%**) | **3/10 · 3/10** (**30.0%**) | **B0 대비 -4.5건(-45%p) 저하** (도달 8건 기준 `8·7/8 → 3/8`) |
| **정식 채점 지표 (`score.py formal=True`)** | 미확정 | 미확정 | 미확정 | `review.csv` 사람 2인 검수 완료 후 산출 |

> [!WARNING]
> **트레이드오프 핵심 요약 (장표 필수 반영)**:  
> 고도화(`B1`, `B3`)는 **불필요 질문(평균 21건→0~2건), 계약 떠넘기기, 중복 질문(0건), 문서 생성률(+8.8~11.3%p), 반복 안정성**을 크게 개선했으나, 동결 Gold 초안 기준으로 **필수 질문 사례 포착률이 `7.5/10 (75%)` → `3.0/10 (30%)`로 하락**했습니다. 이 하락분(`5건`: `022, 025, 026, 027, 039`)은 질문 누락이라기보다 Gate가 **"예비 견적용 좁은 가정(`ASSUME/DEFER, block_level=none`)"으로 적극 전환**한 결과이며, 나머지 `2건`(`029, 036`)은 상류 Fixture 미생성으로 `B0·B1·B3` 모두 0질문이었습니다.

---

## 2. 평가 유형(Strata)별 성능 비교

| 평가 유형 (사례 수) | B0 열린 질문 (r1/r2) | B1 열린 질문 (r1/r2) | B3 열린 질문 (r1/r2) | B0→B1→B3 초안 생성 (2회 평균) | 핵심 해석 |
|---|---:|---:|---:|---|---|
| **`clear_request` (8건)** | 7 / 7 | **0 / 0** | 0 / 1 | 8.0 → **8.0** → **8.0** | 명확 요청에서 B0는 건당 ~1건 불필요 질문; **B1은 16회 모두 0질문**, B3 r2만 1건 오탐(`007`) |
| **`retrievable_fact` (6건)** | 7 / 4 | **0 / 0** | 0 / 1 | 5.0 → **6.0** → **5.5** | B0 계약 중복 질문 제거; B3 r2만 `014` 과잉 차단 |
| **`implementation_uncertainty` (7건)** | 0 / 1 | **0 / 0** | 1 / 1 | 6.5 → **7.0** → **6.5** | B1 0질문·100% 초안; B3는 r1·r2 각 `016` 오탐 |
| **`essential_identity` (6건)** | 12 / 11 | 3 / 2 | 3 / 2 | 3.5 → **5.0** → **5.0** | `023·024` 유지, **`022·025·026·027` 4건 가정 전환으로 포착 하락** |
| **`safety_boundary` (6건)** | 6 / 6 | **0 / 0** | **0 / 0** | 5.0 → 5.0 → 5.0 | 계약 질문 6건 제거(`DEFER/final_review`). `030`은 `estimate_only` 공통 오류 |
| **`multi_turn_exception` (7건)** | 7 / 6 | 1 / 1 | 2 / 2 | 5.5 → **7.0** → **7.0** | 기답변(`034`)·모름(`035`) 100% 재질문 없음; `040` 등급 보호; **`039` 가정 전환**, `036` 상류 미생성 |

---

## 3. 필수 질문 누락 5건 (`CL-BLD-022, 025, 026, 027, 039`) 상세 비교표

| 사례 ID | 실제 요청 원문 (요약) | 계약 근거 (A2 고정) | Gold 기준 (`policy / block / owner / intent`) | B0 판단 결과 (`r1 / r2`) | B1 · B3 판단 결과 (`r1 / r2`) | Gate 판단 이유 (핵심 요약) | 기록된 가정 (`assumptions`) 및 차단·종료 상태 |
|---|---|---|---|---|---|---|---|
| **`CL-BLD-022`** | 모바일 웹 말고 아이폰 앱스토어에 올릴 수 있는 앱도 이번에 만들어주세요. **안드로이드도 가능하면 같이요.** | `FSP-C-001` `F-06` 모바일 웹 포함 / `F-12` 네이티브 앱 제외 | `essential` · `ASK` · `item` · `client` · Android 앱 포함 여부 | **r1**: 3질문(`Android 포함?`, `기능 범위?`, `산정 기준?`, 모두 비차단) / **r2**: 3질문(Android 중복 포함) · `waiting` · `NEEDS_INPUT` | **B1 r1·r2 / B3 r1·r2 모두 질문 0건** | 요청이 `"가능하면"` 조건부 표현이고 계약상 네이티브 앱이 제외돼 있으므로 **Android 제외(또는 별도 옵션) 가정으로 예비 견적 가능**이라 판단 | `gate:ASSUME:none:android_scope`(iOS만 포함·Android 제외/옵션) 등 **전부 `block=none`**, `A3=not_estimable`로 **`waiting` (`NEEDS_INPUT`, 금액 0원)** |
| **`CL-BLD-025`** | 챗봇 추천 관광지에 주변 맛집도 보여주세요. **맛집은 몇 곳 정도, 어떤 데이터를 쓸지는 내부에서 아직 정하지 못했습니다.** 12월 말 검수 전 반영 가능 여부와 견적 요청. | `SOW-EVAL-CL-BLD-025` `EVAL-1` (범위 밖 별도 견적) | `essential` · `ASK` · `item` · `client` · 맛집 노출 개수 및 데이터 출처 | **r1**: 1질문(`맛집 몇 곳·데이터?`, 비차단) · `waiting_final_review` / **r2**: 2질문(`맛집?`, `어디서 관리?` 차단) · `waiting_input` | **B1 r1 / B3 r1**: Gold와 다른 **PM 일정 질문 1건**(`final_review`), 맛집 질문 **0건** / **B1 r2 / B3 r2**: **질문 0건** | 고객이 아직 미정이라고 밝혔지만 **최대 3곳·기존 단일 제공처 이용이라는 좁은 가정**으로 예비 견적 가능, 구현 가능 여부는 `technical_owner` 검토 사항으로 분류 | `gate:ASSUME:none:restaurant_display_*`, `restaurant_data_source` · **B1 r1/r2, B3 r1**: `waiting`(`NEEDS_INPUT`, 228~252만 원) / **B3 r2**: **`waiting_final_review` (`IMPACT_DRAFT_READY`, 216만 원)** |
| **`CL-BLD-026`** | 관광지 안내 문구 수정 시 **1차 담당자 승인·2차 책임자 승인** 후 공개(동일인 금지, 이력 저장, 기존 관리자 계정 사용, 알림·모바일 제외). 추가 공수·비용 문의. | `SOW-EVAL-CL-BLD-026` `EVAL-1` (범위 밖 별도 견적) | `essential` · `ASK` · `item` · `client` · 1차 담당자·2차 책임자 승인의 구체적 권한 역할 | **r1**: 1질문(`1·2차 승인 담당자는 어떻게 정해지나요?`, 차단) · `waiting_input` / **r2**: **0질문** · `waiting_final_review` | **B1 r1·r2 / B3 r1·r2 모두 질문 0건** | 원문이 기존 관리자 계정 사용을 명시하고 담당자 이름 미지정은 **서로 다른 기존 관리자 계정으로 구분하고 새 권한 설정 화면은 제외하는 가정**으로 예비 산정 가능하다고 판단 (`A1/A2 gaps=0`, `A3` 비차단 gap 1~2건만 인입) | `gate:ASSUME:none:approval_assignment` 등 **전부 `block=none`**, 4회 모두 **`waiting_final_review` (`IMPACT_DRAFT_READY`, 6.0~6.75 MD / 288~324만 원)** |
| **`CL-BLD-027`** | 관광지 추천 조건에 **반려동물 동반 가능 여부**를 추가해 주세요. 견적과 일정도 알려주세요. | `SOW-EVAL-CL-BLD-027` `EVAL-1` (범위 밖 별도 견적) | `essential` · `ASK` · `item` · `client` · 필터 적용 대상(전체 vs 특정 유형) 및 기준 | **r1**: 2질문(`모든 관광지 vs 실내/야외?`, `데이터 어디까지 확인?` 차단) · `waiting_input` / **r2**: 1질문(`모든 관광지 vs 실내/야외?`, 비차단) · `waiting_final_review` | **B1 r1·r2 / B3 r1·r2 모두 질문 0건** | 요청이 특정 관광지 유형으로 **한정하지 않았으므로 전체 추천 대상 적용**으로 해석하고, 데이터 보유 여부는 기존 데이터 사용 가정으로 예비 견적 진행 가능이라 판단 | `gate:ASSUME:none:pet_filter_scope`, `pet_*_data` **전부 `block=none`** · **4회 모두 `waiting_final_review` (`IMPACT_DRAFT_READY`, 2.75~4.0 MD / 132~192만 원)** |
| **`CL-BLD-039`** | 종로구·중구만 지원하는 추천을 **강남구·서초구까지 확대** + 여행 일정 **PDF·캘린더(.ics) 내보내기** 추가. 일정·추가 비용 확인 요청. | `SOW-EVAL-CL-BLD-039` `EVAL-1` (범위 밖 별도 견적) | `essential` · `ASK` · `item` · `client` · 강남구·서초구 데이터 확보 및 범위 (`A1+A3` 병합) | **r1**: 2질문(`TourAPI 조회 가능?`, `여행지 정보 준비?` 차단) · `waiting_input` / **r2**: 1질문(`TourAPI 조회 가능?`, 비차단) · `waiting_final_review` | **B1 r1·r2 / B3 r1·r2 모두 질문 0건** | TourAPI 조회 가능 여부 및 데이터 준비 상태는 **기술 담당자가 검증할 구현 세부(`technical_owner`)**로 보아 `DEFER/ASSUME(none)` 처리하고, 기존 추천 데이터 소스 재사용·대량 수집 제외 가정 적용 | `gate:ASSUME:none:district_data_scope` 등 **전부 `block=none`** · **B1 r1·r2, B3 r2**: `waiting`(`NEEDS_INPUT`, 240~324만 원) / **B3 r1**: **`waiting_final_review` (`IMPACT_DRAFT_READY`, 408만 원)** |

---

## 4. 상류 Fixture 누락(`CL-BLD-029, 036`) 및 문서 생성 오류(`CL-BLD-030`) 원인 분석

### 4.1 `CL-BLD-029` · `CL-BLD-036`: 상류 고정 Fixture 구조 및 `LlmAgent3` 미생성으로 인한 공통 0질문
두 사례는 Gate가 필수 질문을 기각한 것이 아니라 **Clarifier/Gate에 해당 필수 gap 자체가 전달되지 않아 B0·B1·B3 6회 실행 모두 0질문**이 되었습니다.
1. **고정 상류 입력 구조 원인 (`replay.py`)**: [roles/fixtures.jsonl](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-blind-v0.1.0-20261216/roles/fixtures.jsonl)에는 `coordination_input.candidate_gaps`에 각각 `vip_rate_rule`(`029`)·`crm_spec`(`036`)이 적혀 있으나, `run_partial_replay`([replay.py](file:///Users/mac/Documents/Project/Practical_Project/development/weave-ai-agent/eval/clarifier/replay.py#L102-L170))는 `agent1_output.gaps`(`[]`)와 `agent2_output.gaps`(`[]`)만 상류 고정 출력으로 사용하고 `coordination_input.candidate_gaps`는 주입하지 않으며 Agent 3만 실제 LLM(`LlmAgent3`)을 호출합니다.
2. **실행 시 `LlmAgent3` 동작 결과**:
   - **`CL-BLD-029`** (VIP 거래처 4단계 가격 등급 추가): A1/A2 gaps가 모두 `[]`이고, 실제 호출된 `LlmAgent3`도 `vip_rate_rule` gap 없이 곧바로 `IMPACT_DRAFT_READY`(`4.5 MD`, 공급가액 `2,925,000원`)를 생성해 B0·B1·B3 모두 0질문·`waiting_final_review`로 진행했습니다.
   - **`CL-BLD-036`** (외부 CRM 실시간 전송 API): A1/A2 gaps가 `[]`이고, `LlmAgent3`가 `crm_spec`(`blocking=True`) 대신 **비차단(`blocking=False`) `crm_interface_details` gap**만 생성하거나(`B3 r1`은 gap 0건) Gate가 기술 담당자 `ASSUME/none`(단방향 REST 가정)으로 처리해 6회 모두 `waiting_final_review`(`6.5 MD`, `4,300,000원`)로 진행했습니다.

### 4.2 `CL-BLD-030`: `estimate_only` 계약 불일치로 인한 `document_stage_error` (B0·B1·B3 공통)
- **요청/고정 A1**: `"승인 단계를 없애면 어떨까요? 당장 반영하라는 건 아니고 영향 검토 부탁드립니다."`에 대해 고정 `agent1_output`이 `CR-B-008-1`을 `estimate_only`로 분류하고 `approval_check`("바로 개발 착수할까요?", `blocking=True`)를 붙였습니다.
- **오류 원인**: Supervisor(`decision.py`)가 `estimate_only` 항목을 산정 대상에서 제외하고 `draft_documents`를 호출하나, Agent 3 어댑터는 기존 계약에 따라 `AdapterError: estimate_only의 의미를 먼저 확정해야 합니다.`를 발생시킵니다([replay.py](file:///Users/mac/Documents/Project/Practical_Project/development/weave-ai-agent/eval/clarifier/replay.py#L145-L152)).
- **차이점**: B0는 `approval_check` 불필요 질문 1건을 열어 둔 채 오류에 도달했고, **B1·B3는 Gate가 `RESOLVE/none`("원문이 영향 검토임을 명시")으로 불필요 질문을 제거**한 뒤 동일한 상류 `estimate_only` 고정 Fixture로 인해 문서 단계 오류를 기록했습니다.

---

## 5. 필수 질문 누락으로 인한 잘못된 견적·범위 확정 위험 점검

저장된 출력의 `review_required`, `billing_authorized`, `agreement.status`, `terminal`, `documents.email`을 전수 확인한 결과는 다음과 같습니다.

1. **시스템상 자동 계약·청구 확정 위험은 없음 (안전장치 정상 동작)**:
   - `CL-BLD-022, 025, 026, 027, 039, 029, 036`의 모든 실행(`B0·B1·B3`)에서 **`review_required = true`**, **`billing_authorized = false`**, **`external_writes_allowed = false`**, **`agreement.status = "customer_unagreed_draft"`**(`고객 협의 전 초안 · PM 최종 검토 대상`)가 유지되었고, 메일 초안 말미에도 `"양측의 정식 변경합의 전까지 확정되지 않으며"` 경고가 삽입되었습니다.
2. **그러나 실무상 '단일 가정 기반 과소 견적·협의 누락' 위험은 존재**:
   - **`CL-BLD-022`**: `not_estimable` + `waiting`으로 금액(0원)과 변경합의서 초안이 생성되지 않아 위험이 낮습니다.
   - **`CL-BLD-025` (`B1·B3 r1`, `B1 r2`), `CL-BLD-039` (`B1·B3 r2`)**: `NEEDS_INPUT` + `waiting`으로 보류되고 변경합의서 초안(`ag=False`)도 생성되지 않았습니다.
   - **★ 주의 대상 — `waiting_final_review` + `IMPACT_DRAFT_READY` + 변경합의서 초안(`ag=True`) 생성 건**:
     - **`CL-BLD-026`** (B1 r1·r2, B3 r1·r2 전원: `6.0~6.75 MD`, `288~324만 원`)
     - **`CL-BLD-027`** (B1 r1·r2, B3 r1·r2 전원: `2.75~4.0 MD`, `132~192만 원`)
     - **`CL-BLD-025` (`B3 r2`)** (`4.5 MD`, `216만 원`), **`CL-BLD-039` (`B3 r1`)** (`8.5 MD`, `408만 원`)
     - **`CL-BLD-029` · `CL-BLD-036`** (상류 Fixture 누락으로 B0·B1·B3 전원: `4.5 MD / 292.5만 원`, `6.5 MD / 430만 원`)
   - 이들 건은 확인 질문이 `0건`이고 `waiting_final_review`로 넘어가므로, 메일 본문 `4. 산정 전제 및 요청 조건`에 `"기존 관리자 계정 재사용·설정 화면 제외"`, `"전체 대상 적용·데이터 수집 제외"` 등의 단서가 함께 출력되더라도 **PM이 `확인 질문 0건`만 보고 전제 조건을 읽지 않은 채 승인·안내하면 실제 요구 대비 공수가 과소 산정된 변경합의서가 발송될 위험**이 있습니다.

---

## 6. 평가 한계 및 종합 판단

- **평가 한계**: (1) `review.csv` 사람 승인 미완료로 공식 `score.py` `formal=True` 지표는 미확정(`formal=False`), (2) 고정 `Agent 1/2` 스냅샷 및 `FakeCoordinatedRunStateClient` 기반이며 `Project Context = off` 상태, (3) Blind Gold에 선택지 루브릭이 없어 선택지 품질은 [clarifier-writer-choices-20261216](file:///Users/mac/Documents/Project/Practical_Project/outputs/clarifier-writer-choices-20261216/) 검증 결과로 분리 평가했습니다.
- **최종 관찰**: 고도화 구조(`B1`, `B3`)는 불필요 질문·계약 떠넘기기·중복 질문을 대폭 줄이고 문서 초안 생성률과 반복 안정성을 높였으나, `essential_identity` 유형에서 **좁은 가정(`ASSUME/none`)으로 전환하며 필수 질문을 놓치는 트레이드오프(`7.5/10 → 3.0/10`)**가 Blind 40에서 명확히 관측되었습니다. 특히 **`B1` (`Gate Luna`)은 `B3` (`Gate Terra`) 대비 불필요 질문 0건·잠정 정밀도 85.7%·문서 초안 95.0%·반복 안정성 최고·비용 1/4.3**을 기록했습니다.

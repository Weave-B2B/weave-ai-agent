# Clarifier 2차 개선·Dev 평가 진행 및 결과 보고서

> 공유 범위: 설계·평가 기록만 포함한 Docs-only 자료입니다. 구현·프롬프트·환경변수·평가 실행 코드는 이 PR에 포함하지 않습니다. 수치·상태는 각 평가 시점 기준이며, 발표용 읽기 순서와 최신 후속 결과는 [공유 개요](clarifier-design-evaluation-overview.md)를 참고하세요.

> 읽기 안내: 본문 §1~17은 v5 시점 기록입니다. 최신 동일 조건 구조 비교는 **§18.2(v7)**, 역할별 잠정 모델 근거는 §18.7입니다. 선택지 0개 문제의 후속 수정은 [Writer 보완 보고서](clarifier-writer-choice-regression-report.md)를 보세요.

작성일: 2026-12-16 · 대상 소스: **source-v5** (`structure_hash 9564755656c3…`, 이전 v1~v4 보존) · 운영 배포·운영 모델 전환·commit/push/PR 없음.
사람 독립 정답 검수는 **완료되지 않았다.** 아래 품질 수치는 모두 잠정 진단(`formal_scoring=false`)이며 정식 성능 인증이 아니다.

## 1. 인수 시점의 실제 구현 상태

문서가 아니라 현재 코드와 실행 기록을 대조해 확인했다.

| 영역 | 확인 결과 |
|---|---|
| Gate 6행동·차단 분리 | `clarification_gate.py`에 RESOLVE/INVESTIGATE/ASSUME/IGNORE/DEFER/ASK, `block_level` none/item/final_review/run, 서버 안전 정책 `apply_policy`, 우선순위·상한 4개, 무질문 허용이 구현돼 있음 |
| Agent 3 후보 구조화 | `information_needs.py`: 정책 v2에서 완성 질문 대신 부족 정보·유형·불확실성·영향·답변 주체·조회 가능성·가정·시나리오를 전달. 공수 민감도(`effort_details`)는 `sensitivity_only` |
| 근거 조회·재판정 | INVESTIGATE 1회 후 재판정, 조회 error/empty 구분, 진행 자료(Jira/GitHub)는 계약 근거로 승격하지 않음 |
| Writer·Validator | 확정 ASK만 작성, `validated_question`로 의도·내부 ID·근거 없는 선택지·겹치는 수치 구간 제한 |
| 반복 억제 | 동일 근거·답변 fingerprint 캐시, 동일 행동 입력 재호출 Guard, hold만 허용 시 모델 비호출. 40/80회 한도 유지 |
| 저장·재분석·FE | MSA `clarification-policy-v1` 협상, stale 범위 제한, 질문 카드 정책 표시(필수/선택/최종 확정 전, 확인 주체, 사유, 선택지 근거, 가정, 모름·나중에 답변, 미확정 항목, 답변 보완) — 코드 확인 |
| Supervisor 미산정 정책 | **미완성.** Guard와 Agent 3 문서 경로에만 반영돼 있었고 자동 선택·재개 경로·최종 검토는 `not_estimable` 단순 검사 또는 `estimates` 존재 여부로 문서 종류를 정했음(§3.1) |
| Project Context | 별도 브랜치·worktree·모듈 없음. `load_backend_project_context()`는 로컬 실행을 Backend DB로 동기화하고 단가표를 생성할 수 있어 읽기 전용 용도로 부적합 |

## 2. 중단 지점과 원인

- 중단 원인: 이전 에이전트(Codex)의 **사용 한도 도달**. OpenAI 잔액 부족(1차 `credit_balance_exhausted`)이나 Weave 40/80회 호출 한도와 무관하다.
- 중단 시점 결과(`outputs/clarifier-phase2-20261216/paid-v3/`, source-v3):
  - Agent 3 Luna 20/20 ok(v2 응답의 요청 해시 검증 재사용), Terra 20/20 ok(CR02는 50초 Timeout 1회 → 180초로 재시도 ok, 사용량 미확인 3,829.5원 보존 예약).
  - Supervisor Luna 20/20 ok, Terra 13/20 + CR02 진행 중 `CL-DEV-013`에서 `InvalidDecision`으로 Runner 전체 중단. Sol 0/20.
  - Gate·Writer·개선 Replay: 미실행.
- 직접 원인: 기존 프롬프트는 "`estimates`가 있으면 협상 문서"를 지시했고 신규 Guard는 `not_estimable`이면 거부해 같은 입력에서 정책이 충돌했다. 이전 에이전트가 프롬프트·Guard를 수정(17:15)했으나 v3 Supervisor 결과는 **수정 전 프롬프트**로 실행된 것이다.

## 3. 추가 수정 및 누락 보완

### 3.1 Supervisor 견적 준비 상태 공통 정책 (`app/orchestration/decision.py`)

`quote_readiness(impact)` 하나로 상태를 분류한다: `none / estimated / partial / not_estimable / rate_pending / evidence_pending`. `estimates` 배열 존재 여부만으로 정상 견적을 판단하지 않는다.

| 경로 | 이전 | 보완 |
|---|---|---|
| Supervisor 프롬프트 | `not_estimable`만 언급 | `quote_readiness`를 입력 payload로 제공, `quote_ready=true`일 때만 협상·변경계약 문서 |
| Guard | `requires_scope_reply`(산정 없음=통과) | `quote_ready=false`면 scope_response 외 거부(산정 없음 포함) |
| 자동 선택(fallback) `run_supervisor.py` | `not_estimable` 단순 검사, Agent 3에 없는 `scope_response` 값 주입 | `agent3_document_kind()` 공통 함수 |
| 재개 경로 `_execute` | `estimates` 존재 여부만으로 `bundle` | `agent3_document_kind()` 공통 함수 |
| Agent 3 문서 | scope_reply로 바꿔도 금액 줄 출력 | 미확정이면 금액·협상가를 숨기고, 산정된 독립 항목 공수는 유지, 산정 보류 항목과 사유(공식 등급 미확정, 산정 기준·계약 근거 필요)를 명시 |
| 최종 검토 | `not_estimable` 단순 검사 | `partial/not_estimable` 차단(공식 등급·정책 미확정은 기존 grade hold·`calc_require_confirmed_policy` 유지) |

공식 단가 정책 미확정(`provisional_pricing`)은 예비 금액 표시 자체를 막지 않고 최종 검토에서만 막는다(기존 설계 유지).

### 3.2 Gate의 기술 불확실성 과잉 차단 수정 (`clarification_gate.py`)

기존 `apply_policy`는 기술 세부(`implementation_detail`)가 조사 후에도 미해결이면 `DEFER/item`으로 만들었다. `item` 차단은 `blocked_items()`를 통해 **해당 항목을 Agent 1 결과에서 제거**하므로, 계획(R01: "비차단 기술 가정, 예비 분석 계속")과 반대로 항목 분석이 빠졌다. IGNORE→DEFER, RESOLVE 근거 실패, ASK 강등 경로도 같은 문제였다.

`defer_block()`로 유형별 차단을 서버가 정한다: 계약 근거·공식 단가 → final_review, 기술 세부·공수 불확실성·기존 시스템 상태·일정 → none(미확정으로 기록·표시), 중요 업무 의도 → item, 대상 식별 불명 → item/run. 모델이 제안한 DEFER의 차단 수준도 같은 규칙으로 정규화하며, run 차단은 요청 전체의 대상 식별 불명으로 제한했다.

### 3.3 평가 Runner 보완

- Replay가 문서 단계에서 운영 Agent 3 어댑터 거부(`estimate_only의 의미를 먼저 확정해야 합니다`, CL-DEV-006)를 만나면 Runner 전체가 중단되던 문제 → `document_stage_error`로 기록(질문 checkpoint는 그 전에 고정). **이 거부는 운영 코드의 기존 결함**이며 legacy/policy_only/improved 모두 동일하게 발생한다(§15).
- Gate가 gap을 빠뜨리거나 Writer가 확정 ASK 범위를 바꾸면 Runner 전체가 중단되던 문제 → Supervisor `InvalidDecision`과 동일하게 `model_output_invalid`로 기록(재시도로 결과를 바꾸지 않음). Gate=Luna가 무효면 해당 Writer는 N/A·0호출.
- Ledger의 기존 v3 case claim과 충돌하지 않도록 `experiment_namespace='v4:'`로 실행. 첫 시작 시 namespace 미지정으로 claim이 거부된 기록은 유료 호출 0건이며 `paid-v4/execution-manifest.namespace-conflict-noop.json`, `dev-v4-namespace-conflict-noop.log`로 보존했다.

### 3.4 Gate 입력 밖 gap 처리 결함 수정 (source-v5)

v4 Dev에서 Gate 무효가 Luna 5·Terra 9·Sol 1건 나왔다. 원인은 gap 누락이 아니라 **모델이 제시되지 않은 gap_id를 스스로 추가**한 것(예: Terra CR02에서 9개 추가)이었다. 기존 `ClarificationGate.decide`는 이 경우 예외를 던져 **운영 경로에서도 Gate 전체가 보수적 fallback으로 떨어지는 결함**이었다.

- 제시된 gap_id만 채택하고, 추가된 gap은 판정·질문하지 않고 `ignored_gap_ids`와 `clarification_gate_extra_gaps` 이벤트로 기록. 누락·중복은 계속 무효.
- 프롬프트에 "입력 gaps의 gap_id만 정확히 한 번씩, 새 gap 금지" 추가.
- 첫 판정의 INVESTIGATE는 조사 전이므로 차단 none(조사 후 재판정에서 차단 결정).
- 확정 일정(`schedule`) DEFER는 none → **final_review**. v4의 `defer_block`이 일정 미확정을 비차단으로 두어 확정 일정 조건(CL-DEV-016 유형)을 최종 확정에서 보호하지 못했다. 특정 사례 정답에 맞춘 것이 아니라 "확정 납기는 최종 견적·계약 조건"이라는 일반 정책으로 바로잡은 것이며, Dev 결과를 보고 고친 정책이므로 Blind에서 다시 확인해야 한다.
- 평가 결과에 `ignored_extra_gap_ids` 기록. 회귀 2건 추가(추가 gap 무시·누락 시 실패, 첫 INVESTIGATE 비차단) + 일정 final_review 파라미터.

Gate 정책이 바뀌었으므로 Gate 60·Writer 40·Replay를 **모든 모델에 대해 같은 기준으로 재실행**했다(실패 사례만 재실행하지 않음). Agent 3·Supervisor 요청은 v4와 동일해 재사용했다(§5).

### 3.5 Project Context 경량 MVP (기본 off)

§11 참조. `PROJECT_CONTEXT_ENABLED=false` 기본값이므로 이번 Dev 평가 입력에는 포함되지 않는다.

## 4. 변경 파일 및 구조

| 저장소 | 파일 | 변경 |
|---|---|---|
| weave-ai-agent | `app/orchestration/decision.py` | `quote_readiness`, `requires_scope_reply`, `agent3_document_kind`, 프롬프트·payload·Guard |
| | `app/orchestration/run_supervisor.py` | 자동 선택·재개·최종 검토를 공통 함수로, Project Context opt-in 주입 |
| | `app/agents/agent3/orchestration.py` | 미확정 견적 회신에서 금액 비노출·산정 보류 사유 표시 |
| | `app/orchestration/clarification_gate.py` | `defer_block`, 모델 제안 차단 수준 정규화, 입력 밖 gap 무시·기록, 첫 INVESTIGATE 비차단, 일정 final_review |
| | `app/orchestration/project_context.py` (신규), `app/core/config.py`, `.env.example` | 읽기 전용 Project Context Snapshot, 플래그 |
| | `eval/clarifier/replay.py`, `eval/clarifier/phase2.py` | 문서 단계 오류 기록, 모델 출력 무효 기록 |
| | `tests/test_quote_readiness_policy.py`, `tests/test_project_context.py` (신규), `tests/test_clarification_gate.py`, `tests/test_clarifier_eval_runner.py` | 회귀 추가·기대값 갱신 |

MSA·FE는 이번에 수정하지 않았다(이전 변경분을 최신 소스로 재검증).

## 5. Dev 평가 범위와 재사용 근거

| 역할 | 모델 | 실행 방식 (source-v5, `paid-v5/`, namespace `v5:`) |
|---|---|---|
| Agent 3 | Luna·Terra 각 20 | v3 유료 응답을 **요청 해시 일치 검증 후 재처리**(신규 호출 0). v4 때와 동일 요청 |
| Supervisor | Luna·Terra·Sol 각 20 | v4 유료 응답을 요청 해시 일치 검증 후 재처리(신규 호출 0, 출력 변경 0). Gate 수정은 Supervisor 프롬프트를 바꾸지 않음 |
| Gate | Luna·Terra·Sol 각 20 | 전부 신규 실행 (effort=medium) |
| Writer | Luna·Terra 각 20 | 전부 신규 실행. 입력은 Gate=Luna의 확정 ASK 고정. ASK 없는 사례는 N/A·0호출(각 14건) |
| 개선 Replay | Luna Dev20 | 신규 실행 (effort=None, A1/A2 고정 Fixture, 실제 A1/A2 호출 0) |

재사용 증빙: `reuse-v5-reprocessing.json` — 100 단위, 요청 해시 88건 일치(Agent 3 Luna 15·Terra 15, Supervisor Luna 20·Terra 19·Sol 19; 일부 Supervisor 사례는 모델 호출 없이 결정되어 0건), 핵심 출력 변경 0.
v3(수정 전 프롬프트)·v4(Gate 결함 포함) 결과는 삭제하지 않고 보존했으며 v5와 합산하지 않는다.

## 6. 최신 회귀 테스트 결과 (source-v4 → v5, 2026-12-16)

| 대상 | 명령 | 결과 |
|---|---|---|
| AI 전체 (v5) | `python3 -m pytest -q` | **1,678 passed**, 29 skipped, 2 deselected (인수 시점 1,634 → 신규 44건) |
| MSA (v4) | `./gradlew :change-service:test --tests 'com.weave.run.*' --rerun --no-build-cache` | 194건: **134 passed, 0 failed**, 60 skipped(DB opt-in). `ClarificationPolicyContractTest` 포함 |
| FE (v4) | `npm test`, `npm run build` | **225/225 pass**, 빌드 통과 |
| Offline 구조 재생 | `phase2.offline` legacy/policy_only/improved | 각 20/20, 외부 호출 0 (연결 검사, 품질 아님) |

원본 로그: `outputs/clarifier-phase2-20261216/v4-validation/`. 처음 MSA 실행은 Gradle 캐시(`FROM-CACHE`)로 실제 재실행되지 않아 `--rerun --no-build-cache`로 다시 실행했다.
격리 로컬 MSA 화면 검증(`local-msa-e2e/`)은 이번 변경이 MSA·FE 계약을 바꾸지 않아 재실행하지 않았다.

R01~R12: R01·R02·R03·R04·R06·R07·R09·R12는 이름이 붙은 회귀로, R05(등급 최종 확정 차단)·R08(답변/모름)·R10(stale·재승인)·R11(중복 병합)은 기존 회귀 묶음으로 확인된다. 이번에 추가: 미해결 기술 세부 비차단, 계약 근거 미확정 시 최종 검토 보호 유지, 모델 제안 차단 수준 정규화, run 차단은 대상 식별 불명만, 부분 산정·공식 등급 미확정 시 금액 비노출 및 독립 항목 공수 유지.

v5 변경은 AI 저장소의 Gate·평가 코드에 한정되어 MSA·FE를 다시 실행하지 않았다(v4 결과 유지). 이 점을 검증 범위의 한계로 둔다.

## 7. 역할별 Dev 결과 (source-v5, 잠정)

비용은 장부에 정산된 실제 금액. 품질 진단은 고정 후보에 대한 기계적 매핑이며 **사람 검수 전**이다(분모 0은 N/A).

| 역할/모델 | 완료 | 정상 | 성공 HTTP | 비용(원) | 호출 지연 p50/최대(ms) | 비고 |
|---|---|---|---|---|---|---|
| Agent 3 Luna | 20 | 20 | 재사용 | 53.16 | — | 정답 공수 없음 → MAPE·정확도 산출 안 함 |
| Agent 3 Terra | 20 | 20 | 재사용 | 471.82 | — | 〃 |
| Supervisor Luna | 20 | 20 | 재사용 | 10.46 | — | 첫 시도 통과 18/20 |
| Supervisor Terra | 20 | 20 | 재사용 | 88.13 | — | 첫 시도 통과 19/20 |
| Supervisor Sol | 20 | 20 | 재사용 | 199.57 | — | |
| Gate Luna | 20 | 20 | 20 | 26.66 | 3,845 / 7,482 | v4: 15/20 |
| Gate Terra | 20 | 20 | 20 | 227.24 | 7,021 / 13,259 | v4: 11/20 |
| Gate Sol | 20 | 20 | 20 | 457.64 | 4,110 / 5,511 | v4: 19/20 |
| Writer Luna | 20 | 20 | 6 | 1.78 | 1,600 / 3,326 | N/A 14, 질문 6, 검증기 보정 2 |
| Writer Terra | 20 | 20 | 6 | 12.38 | 3,373 / 5,319 | N/A 14, 질문 6, 검증기 보정 2 |

Supervisor: 문서 작성 단계 사례는 세 모델 모두 `scope_response`를 선택했다. Dev Fixture에 `quote_ready=true`인 작성 사례가 없어 **과잉 보수(정상 견적인데 회신으로 낮추는 경우)는 측정할 수 없다.**

Gate 진단(n/N):

| 지표 | Luna | Terra | Sol |
|---|---|---|---|
| 허용 행동 | 16/20 | 18/20 | 19/20 |
| ASK 정밀도 | 5/6 | 6/6 | 6/6 |
| 필수 ASK 회수 | 5/6 | 6/6 | 6/6 |
| 차단 수준 일치(전체) | 14/20 | 17/20 | 17/20 |
| 차단 수준 일치(첫 INVESTIGATE 제외) | 14/16 | 16/18 | 16/17 |
| 불필요 ASK | CL-DEV-007 | 없음 | 없음 |
| 필수 ASK 누락 | CL-DEV-019 | 없음 | 없음 |

"전체" 기준의 차단 불일치 중 CL-DEV-004·005는 첫 판정 INVESTIGATE(정책상 none)이고 정답 차단은 조사 후 상태를 뜻하므로, 첫 INVESTIGATE 제외 값을 함께 둔다. **CL-DEV-008은 세 모델 모두** 승인 기준문서(F-13 영어 페이지 제외, 확정본 우선)로 RESOLVE했으나 정답은 INVESTIGATE/DEFER·final_review다. 모델 판단과 정답 중 어느 쪽이 맞는지는 사람 검수 대상이며, 정답에 맞추는 조정은 하지 않았다.

## 8. 대표 실패 사례 (전→후)

| 사례 | 이전 | 이후 |
|---|---|---|
| Gate 입력 밖 gap 추가 (v4 Terra 9건 등) | 판정 전체 무효 → 운영에서는 모든 gap이 fallback | 추가 gap만 무시·기록, 나머지 판정 유지 (v5 무효 0/60) |
| CL-DEV-016 외부 검수일 '모름' | v4: 일정 DEFER를 none으로 낮춰 최종 확정 보호 없음 | Terra·Sol DEFER/final_review, 재질문 없음. Luna는 INVESTIGATE(첫 판정 비차단) |
| CL-DEV-013 미산정 | v3: Supervisor가 협상 문서 선택 → Guard 거부로 Runner 중단 | `quote_readiness=not_estimable` → scope_response, 금액 비노출 |
| 기술 세부 미해결 (R01) | DEFER/item → 항목이 Agent 1 결과에서 제거 | none으로 기록·표시, 예비 분석 계속 |
| CL-DEV-007 진행 상태 | Luna: 진행 자료 부재를 ASK/item | 남은 문제(Luna 한정). Terra·Sol은 INVESTIGATE/none |

## 9. 개선 구조 Replay vs Phase1 기존 구조 Replay (Luna Dev20)

같은 Dev20, A1/A2 고정, effort=None. 질문 수는 최종 coordination의 **이번 실행에서 열린 질문**(고정 입력에서 이미 답변된 질문 제외) 기준이다. 이전 보고에서 쓴 22건·차단 7건은 고정 입력의 기답변 질문을 포함한 값이며, 같은 기준으로 다시 세면 18건·차단 3건이다.

| 지표 | Phase1 legacy | Phase2 improved (v5) |
|---|---|---|
| 정상 완료 | 20/20 | 20/20 (CL-DEV-006 문서 단계 거부 1건 기록) |
| 열린 질문 | 18 (14개 사례) | **7 (6개 사례)** |
| 차단 질문 | 3 | 4 |
| 같은 문장 중복 | 0 | 0 |
| 같은 의미 중복 | 017·019 각 2건 | 014 등급 질문 2건 |
| 사례당 최대 질문 | 2 | 2 (상한 4 이내) |
| 성공 HTTP | 91 | 104 |
| 비용 | 87.30원 | 145.47원 |
| 호출 지연 p50/최대 | 1,976 / 23,745ms | 3,124 / 38,980ms |
| 사례 지연 p50/최대 | 11.9 / 35.5s | 21.1 / 78.5s |
| 종료 상태 | replay_boundary 17, waiting_input 3 | waiting 9, waiting_final_review 6, waiting_input 4, document_stage_error 1 |

줄어든 질문: 계약 포함 여부(004·008·009·010·011·018·CR02)는 DEFER/final_review로 최종 확정에서 보호되고 질문으로 나가지 않았다. 기술 세부(002 사진 장수, 003 필터 조합, 006)는 질문하지 않았다. 017·019의 의미 중복 2건은 1건으로 합쳐졌다.
남은 문제: 014에서 공식 단가 등급 질문 2건이 같은 의미로 중복된다(Gate 병합 키가 다름). 018 화면 식별 질문이 새로 생겼다(사람 검수 필요). 호출 수·비용·지연은 Gate·조사·재판정 단계가 늘어 **증가**했다(사례 p50 약 1.8배).

## 10. CR-02 전후

| | Phase1 legacy | Phase2 improved (v5) |
|---|---|---|
| 기술 질문 "수정 파일 수는 몇 개인가요?" | 고정 입력에 이미 '모름' 답변된 질문(새 질문 아님) | 동일 기답변. Gate(단위 평가): Luna·Sol IGNORE/none, Terra ASSUME/none — 모두 질문·차단 없음 |
| 계약 문서 확인 질문 | "GitHub 연동과 PR 생성을 포함하는 승인된 계약 문서가 있나요?" (PM, 비차단) | 질문 없음. 계약 근거 DEFER/final_review로 최종 확정만 보류 |
| 종료 | replay_boundary | waiting (문서 초안 진행, 최종 확정 보류) |

## 11. Project Context 상태

- 병행 작업(브랜치·worktree·모듈) 없음을 확인 후 경량 MVP 작성: `app/orchestration/project_context.py`, 플래그 `PROJECT_CONTEXT_ENABLED=false`(기본).
- 기준선 문서 목록·검색(읽기 전용, 프로젝트·기준선 범위)으로 목적·기능·업무흐름·역할·연동·제약을 요약. 버전 `project-context/1`, 문서 버전 포함 캐시 키, error와 empty 구분, Gate·Writer에만 주입, 계약 기준선/구현 현황/이번 요청을 분리. 특정 프로젝트 하드코딩 없음, `load_backend_project_context()`(부작용 있음) 미사용.
- 이번 Dev 평가는 플래그 off로 수행했다. 켜면 Gate 입력이 바뀌므로 별도 소스 버전과 재검증이 필요하다. Dev/Blind Fixture에는 기준선 문서 저장소가 없어 켜도 `status=error`로만 들어간다(offline 20/20 연결 확인만).

## 12. 추천 모델 조합 (잠정 후보, 확정 아님)

`model-lock.json`은 작성하지 않았다. 후보를 유지하며, 근거는 §18.7에 정리했다.

| 역할 | 잠정 후보 | 요약 근거 |
|---|---|---|
| Agent 3 | Luna | 두 모델 20/20. 정답 공수가 없어 품질 차이 판단 불가 → 비용(53 vs 472원) |
| Supervisor | Luna | §18.7 참조. 세 모델 20/20, 행동 선택 19/20 일치, 비용 1/8~1/19 |
| Gate | Terra (대안 Sol) | Dev: Terra·Sol 필수 ASK 6/6, Luna 5/6. 회귀 Gate는 세 모델 차이가 작음(§18.5) |
| Writer | Luna | §18.7 참조. 같은 6개 ASK에서 의미 동일, 검증기 보정 2건씩, 비용 1/7 |
| Search Planner | Luna (고정) | 계획대로 |

## 13. 비용·장부 상태 (공유 장부, 새 장부 생성·상한 변경 없음)

| 항목 | 값 |
|---|---|
| 전체 상한 | 50,000원 |
| 정산 사용 | 4,611.39원 (이번 후속 작업 전 3,572.52원) |
| 사용량 미확인 보존 | 8,118.88원 (Phase1 Timeout 3,829.5 + Phase2 Timeout 3,829.5 + v4 Replay 중단 459.88, 0원 정산 안 함) |
| 남은 금액 | 37,269.73원 |
| 시도 수 | 1,159 |
| Phase2 Dev 단계 | 정산 3,641.62 + 보존 4,289.38 = 7,931.00 / 15,000원 (남은 7,069.00원) |
| 후속 작업 신규 | v6 674.73원(회귀 Gate 12건 476.13, 회귀 Replay 6건 34.04, Dev Replay 37건 164.57), v7 364.15원(회귀 Replay 6건, Dev Replay 57건) |

v6 Dev Replay 37건은 운영 결함(§18.1)으로 중단된 실행이다. Replay 요청에는 실행마다 새로 만들어지는 결과 ID가 들어가 v7에서 요청 해시로 재현할 수 없다. 그래서 같은 소스 비교를 위해 v7에서 다시 실행했다. v6 결과는 `paid-v6/`에 그대로 보존했다.

## 14. Blind 준비 상태

Blind는 실행하지 않았다. 남은 조건은 다음과 같다.
- 사람 독립 검수: Dev·Blind 모두 0건 승인, `review.csv` 비어 있음
- 모델 조합 확정과 `model-lock.json` 작성
- Project Context 통합 여부 결정
- `estimate_only` 정책 결정(§18.3)
- Slack 가져오기 방식 질문 정책 결정(§18.5)
- Blind 직전 소스 tar와 해시 재고정. 현재 저장소는 v7.1(일정 계산 수정, 미평가) 상태다.

상세는 [인수인계](clarifier-phase2-handoff.md) §2.

## 15. 한계와 알려진 결함

- 모든 품질 수치는 Dev 20건과 회귀 2건, 잠정 gold, 사람 검수 전 결과다. 구조당 1회 실행이라 모델 응답 변동을 반영하지 못한다. Blind로 일반화할 수 없다.
- `schedule`→final_review, 첫 INVESTIGATE 비차단, 등급 질문 병합은 Dev 결과를 보고 고친 규칙이라 Dev 점수에 낙관 편향이 있을 수 있다.
- **CL-DEV-006**: v7 평가에서는 세 구조 공통 `document_stage_error`였다. 사용자가 A안을 선택해 v7.2에서 Agent1 분류를 바꿨다(§18.8). Dev 픽스처의 A1 출력은 동결 상태라 유료 Replay에는 아직 반영되지 않았다.
- **일정 계산 결함(v7.1에서 수정, 미평가)**: WBS 인력 목록에는 있고 월별 투입률 표에는 없는 사람이 있으면 KeyError가 났다. v7 policy_only CL-DEV-012 1건이 이 결함으로 실패했다. 수정은 단위 테스트로만 검증했다.
- 개선 구조는 질문이 크게 줄었지만 호출·비용·지연이 늘었다(§18.2).
- 회귀 Slack 사례에서 개선 구조 전체 흐름은 가져오기 방식을 질문하지 않고 가정으로 처리했다(§18.5). 판단을 사람이 검토해야 한다.
- Project Context는 lexical 검색만 쓰며 계약서 서명란 인명을 일반적으로 가리지 못한다(평가 복사본에서만 가림). features 주제에 인수시험 행이 섞인다.
- Writer는 선택지를 만들지 않았다(Dev 12개 질문 모두 선택지 0개). 검증기 접미사 목록에 "가 무엇인가요?"가 없어 정상 문장을 보정한 사례가 있다(018).
- Dev에 `quote_ready=true` 작성 사례가 없어 Supervisor 과잉 보수는 측정하지 못했다.
- Sol은 시도당 예약 약 7,528원이라 Timeout 1건이 단계 한도를 크게 묶는다.
- MSA·FE는 v4에서 검증했고, v5 이후 다시 실행하지 않았다.

## 16. 원본 경로 (`outputs/clarifier-phase2-20261216/`)

| 내용 | 경로 |
|---|---|
| 소스 고정 | `source-v7.json` + `improved-source-v7.tar` (평가 기준), `source-v7.1-unevaluated.json`(일정 수정), `source-v7.2-unevaluated.json`(A안), v1~v6 보존, 폐기 초안 `*-v6-draft-rejected*` |
| v7 재사용 증빙 | `reuse-v7-role-units.json`(역할 200건), `reuse-v7-replays.json`(회귀 Gate 12건과 009 2건 재현, 나머지 불가 사유) |
| v7 Dev Replay 3구조 | `paid-v7/dev-replay/{legacy,policy_only,improved}-luna/repeat-1/` |
| v7 회귀 | `paid-v7-regression/{reg-gate,reg-gate-pc}/{luna,terra,sol}/`, `paid-v7-regression/dev-replay/…`, 입력 `paid-v7-regression/fixed-inputs/` |
| 비교 | `v7-comparison.json` (`compare-v7.py`) |
| 실행 로그 | `execute-v6.py`/`.log`(중단), `execute-v7.py`/`.log`(012에서 중단), `execute-v7b.py`/`.log`/`execute-v7b-units.json`(이어서 실행) |
| v5 | `paid-v5/`, `dev-v5-analysis.json`, `writer-v5-human-review.csv`, `replay-v5-comparison.json` |
| Phase1 기준 | `outputs/clarifier-phase1-20261216/partial_replay/luna/` |
| 회귀 데이터셋 | 저장소 `eval/dataset/clarifier_regression/` (`python -m eval.clarifier.regression`) |
| 외부 기술문서 검색 설계 | 저장소 `docs/orchestration/external-tech-doc-search-design.md` |

## 17. 다음 단계 (사용자 검토 후)

1. 사람 독립 검수: Dev 의미 매핑, CL-DEV-008 차단 수준, Writer 문장, 회귀 gold(특히 `shared_admin_connection`, `slack_import_mode` 차단 수준), Blind 43 gap
2. A안 반영 후속: gold 재라벨과 Dev 데이터 새 버전 여부(§18.8). 운영 설정은 v5로 변경했고 배포 전이다. Slack 가져오기 방식 질문 정책 결정
3. 모델 조합 확정과 `model-lock.json` 작성(사용자 확인 후)
4. Project Context 통합 여부 결정. 통합하면 플래그 on 소스로 Dev 재검증
5. 위 조건 충족 후 v7.1 이후 소스를 재고정하고 Blind B0~B3 실행(상한 25,000원 내)

## 18. 후속 검토 결과 (source-v6·v7, 2026-12-16)

사용자 요청 7개 항목의 결과다. 모두 잠정이며 사람 검수 전이다. 질문 수는 이번 실행에서 열린 질문만 센다(고정 입력에서 이미 답변된 질문 제외).

### 18.1 소스 변경과 평가 기준 소스

| 버전 | 변경 | 평가 |
|---|---|---|
| v6 | 등급 질문 별칭 병합(CL-DEV-014), Project Context v2, 회귀 데이터셋 | 초안 규칙이 CL-DEV-020(Terra)의 `member_grade_history_storage`(회원 등급 이력)까지 단가 등급으로 합쳐 유료 호출 0건 상태에서 폐기. 단가 단어(rate·official 등)가 있을 때만 합치도록 좁혀 다시 고정 |
| v7 | `RunSupervisorRuntime._clarify`: 질문 정리 중 모델 호출만 기록되고 내용이 그대로면 호출 전 상태(낡은 revision)를 돌려줘 다음 저장이 `StateRevisionConflict`로 실패하던 **운영 결함** 수정 | **평가 기준 소스** (structure_hash `01933182…`) |
| v7.1 | 일정 계산: 투입률 표에 없는 인력이 있으면 KeyError 대신 일정 미계산 사유를 남긴다 | 단위 테스트만, 유료 결과 없음 |

- v7 결함은 v6 policy_only CL-DEV-017에서 발견했다. 저장된 유료 응답만으로 결정적으로 재현했고, 수정 후에는 같은 응답으로 끝까지 진행했다.
- 회귀 테스트는 수정 전 코드에서 실패하고 수정 후 통과하는 것을 확인했다.
- 전체 테스트: 1,686 passed, 29 skipped.
- 역할 단위 200건과 회귀 Gate 12건은 v7 코드로 저장 응답을 다시 처리했다. 요청 해시가 모두 일치했고 출력 변화는 0건이어서 비용 없이 재사용했다.
- Replay는 요청에 실행마다 새로 만들어지는 결과 ID가 있어 재현할 수 없으므로 v7에서 다시 실행했다. 모델 호출이 없는 009 2건만 재현됐다.

### 18.2 세 구조 비교 (v7, Luna, Dev20, 동일 조건)

조건: A1/A2 고정, effort=None, 같은 소스와 같은 Fixture, 구조당 1회. 필수 gap 6개(009·014·017·018·019·020)는 잠정 gold 기준으로 판정했다.

| 지표 | legacy | policy_only | improved |
|---|---|---|---|
| 실행 정상 종료 | 20/20 | 19/20 (012 일정 계산 결함, §18.1 v7.1) | 20/20 |
| 분석 완료 (정상 + 문서 단계 오류 아님) | 19/20 | 18/20 | 19/20 |
| 문서 초안 생성 | 14/20 | 15/20 | 16/20 |
| 열린 질문 (질문 있는 사례) | 20 (15) | 18 (14) | **6 (6)** |
| 필수 질문 유지 (의도 일치) | 5/6 (018은 다른 것을 물음) | 6/6 | 6/6 |
| 불필요 질문 | 15/20 | 12/18 | **0/6** |
| 필수 gap 차단 수준 적절 | 1/6 | 2/6 | **6/6** |
| 잘못된 차단 | 4 (013·014·018·020) | 2 (014·020) | 0 |
| 차단 누락 (gold item인데 비차단) | 2 (017·019) | 2 (017·019) | 0 |
| 성공 HTTP | 95 | 101 | 101 |
| 비용 | 88.78원 | 107.19원 | 139.37원 |
| 호출 지연 p50/최대 | 2,112 / 36,412ms | 2,292 / 41,809ms | 3,299 / 39,586ms |
| 사례 지연 p50/최대 | 15.3 / 48.1s | 18.3 / 76.3s | 20.9 / 71.5s |
| CL-DEV-006 | document_stage_error | document_stage_error | document_stage_error |

**Gate 기여 분석**
- legacy → policy_only(정책 V2, Gate 없음)
  - 017 의미 중복과 013 불필요 차단이 사라졌다.
  - 계약 포함 질문은 7개 사례(004·008·009·010·011·018·CR02)에 그대로 남았다. 014 등급 질문 중복과 019 "예상 사용자 수" 같은 새 불필요 질문도 생겼다.
  - 질문 20→18, 비용 +21%.
- policy_only → improved(Gate 추가)
  - 계약·원문 해결·기술 세부 질문 12개를 모두 없앴다. 계약 판단은 DEFER/final_review로 최종 확정만 보호한다.
  - 필수 gap 차단 수준이 2/6에서 6/6으로 올랐다.
  - 대가: 비용 +30%, 사례 지연 p50 +2.5초.
- 결론: 질문 감소와 차단 수준 개선의 대부분은 Gate에서 나온다. 정책 V2만으로는 효과가 작다.

### 18.3 질문 검토

**improved v7 질문 6개**

| 사례 | 질문 | 필요한가 | 답할 수 있는가 | 차단 수준 |
|---|---|---|---|---|
| 009 | 요청한 변경사항은 무엇인가요? (PM, 차단) | 필요. 원문에 대상이 없어 분석 불가 | PM 가능. 다만 "어떤 화면·기능을 어떻게"보다 막연함(v5 "변경 대상과 요청한 변경 내용"은 두 사실을 한 번에 물음) | 실행 차단 적절 |
| 014 | 공식 단가를 적용할 BE 인력 등급은 무엇인가요? (PM, 비차단) | 필요. 단가표에 기본 등급 없음 | PM 가능 | 비차단 + 최종 확정 보류 적절. v5 중복은 v6에서 해결 |
| 017 | 비회원 결제를 허용할지 여부에 대해 알려주시겠어요? (고객, 차단) | 필요. 고객 결정 | 가능. 예/아니요 선택지 없음 | 항목 차단 적절 |
| 018 | 변경 대상 화면은 무엇인가요? (PM, 차단) | 필요. 대상 불명 | 가능 | 항목 차단 의도에 맞음. 저장 계약상 차단 질문은 실행 전체를 멈춘다 |
| 019 | 공유 연동을 허용할 대상에 대해 알려주시겠어요? (고객, 차단) | 필요. 안전한 기본값 사용 금지 명시 | 가능. 문장이 검증기 보정형이라 어색함 | 항목 차단 적절 |
| 020 | BE 투입 등급은 무엇인가요? (PM, 비차단) | 필요 | 가능. 014와 표현이 다름("투입 등급" vs "단가 등급") | 비차단 + 최종 보류 적절 |

v5의 7개(§9)는 위 6개에 014 중복 1개가 더해진 것이다. 문장은 실행마다 조금씩 다르다.

**legacy에서 사라진 질문이 실제로 필요했는가 (v7 legacy 20개 기준)**

| 사라진 질문 | 판단 |
|---|---|
| 002 사진 장수, 003 동시 선택, 006 사진 포함 | 원문에 명시. 불필요, 제거가 맞음 |
| 004 계약 오픈일, 010·011 엑셀 계약 포함, CR02 계약 문서, 009·018 계약 근거 | PM이 답을 만들어야 하는 계약 판단. improved는 DEFER/final_review로 최종 확정을 막았다(004 종료 상태 waiting, 보류 사유 기록). 제거가 맞음 |
| 008 영어 페이지 계약 포함 | 질문 제거는 맞음. 다만 improved는 승인 문서 [A-F13][OUT]로 RESOLVE했고 gold는 DEFER/final_review다. v5와 같은 쟁점으로 사람 검수 필요 |
| 014·017 의미 중복, 019 "예상 사용자 수" | 중복이거나 불필요 |
| 018 "엑셀 파일에는 어떤 주문을 담아야 하나요?" | 원문으로 해결(gold RESOLVE). 불필요 |
| **013 알림 방향**(우리 서비스→외부인지, 외부→우리인지, 고객 차단) | Dev gold에는 없는 gap이다. improved는 "기존 비동기 처리 재사용"만 가정하고 방향은 다루지 않았다. 방향에 따라 범위가 달라질 수 있어 **사람 검수 필요**(잘못 제거했을 가능성) |
| **019 "열람 기능만 제공하나요?", "보안책임자가 정한 공유 범위"** | gold에는 대상(audience)만 있다. 열람 범위는 선택 확인 후보로 **사람 검수 필요** |

결론: 필수 gold 질문 중 잘못 제거된 것은 없다. gold 밖의 잠재 필요 질문 2건(013·019)은 검수가 필요하다.

**CL-DEV-006 `estimate_only` 문서 단계 오류 (수정하지 않음, 정책 선택 필요)**

- 원인: Supervisor는 estimate_only 항목을 산정 대상에서 빼고 `draft_documents`를 바로 허용한다.
- Agent 3 어댑터(`orchestrator_adapter.py`)는 "estimate_only의 의미를 먼저 확정해야 합니다"로 거부한다. 두 층의 규칙이 맞지 않아 운영에서는 실행 오류가 난다.
- 계약 문서(`docs/agent1/orchestration-integration-contract-v1.md`, `docs/agent3/orchestration-tools.md`) 기준:
  - estimate_only는 변경 없이 기존 범위의 가격을 묻는 것이다.
  - estimate_request로 자동 변환하지 않는다.
  - 의미가 불명확하면 NEEDS_INPUT으로 보낸다.
- CR-A-008 원문 "사진은 빼고 별점만 넣으면 얼마나 더 드나요? 아직 개발 승인 아님, 비용 검토만"은 새 기능 가격 문의라서 기존 범위 가격이라는 계약 정의와 어긋난다.

| 선택지 | 내용 | 영향 |
|---|---|---|
| A | Agent1: 가상의 신규 기능 가격 문의는 change_request + "견적 검토만/승인 아님" 제약으로 분류. estimate_only는 기존 범위 가격에만 사용 | 분류 기준 변경, Agent1 프롬프트·평가 필요 |
| B | Agent3: estimate_only를 산정 가능으로 받아 "견적 검토용" 문서 생성 | Agent3 계약 변경 |
| C | 런타임: PM에게 의미 확인 질문, NEEDS_INPUT으로 전환 | 질문 1개 추가 |
| D | 최소 보호: estimate_only 항목이 있으면 Supervisor가 `draft_documents`를 제시하지 않고 사유와 함께 대기(오류 대신 안내). A·B·C와 함께 쓸 수 있음 | 정책 중립, 실행 오류만 제거 |

### 18.4 Project Context 실제 문서 검증

평가용 동결 사본 `eval/dataset/clarifier_regression/weave_qa_baseline.json`을 썼다.
- Weave QA 프로젝트 실제 기준선 문서(CTR·SOW·FSP·CO)에서 견적서는 뺐다.
- 159개 조각을 쓰고, 인력·담당 조각 24개를 제외했다.
- 서명자 이름은 가렸다.

**생성 확인 (오프라인)**
- 주제별 요약: 계약 요약, SOW 포함 과업, FSP 제외 기능(WV-F17 Slack/Teams, WV-F18), CO 변경 내용
- 요청 관련 조항 조회
  - GitHub 항목 → FSP WV-F16("관리자 공용 GitHub … 별도 승인 대상"), CO-01("GitHub 공유는 최종 승인하지 않는다")
  - Slack 항목 → FSP WV-F17(별도 변경 대상)
- 실제 문서에서 처음 발견한 문제를 고쳤다(인명 노출, 판매 단가표 혼입, 인수시험 행이 기능 목록으로 들어감). 수정 내용: 문서 유형별 주제, 견적서 제외, 인력 표 제외, 요청 관련 조회 추가.

**사용 확인 (유료 Gate, 회귀 2건 × 3개 모델 × Context 미적용·적용)**
- Terra: Slack 계약 포함 여부가 미적용 시 DEFER/final_review("가져오기 방식 미확정이라 확정 불가")였고, 적용 시 RESOLVE(WV-F17 근거)로 바뀌었다. gold와 일치한다.
- Luna: 적용 시 질문이 3개에서 2개로 줄었다(메시지 보관을 ASK에서 ASSUME으로). 기술 gap 2개는 ASSUME에서 INVESTIGATE로 바뀌었다(조사 대상으로 인식).
- Sol: `slack_api_method`가 DEFER에서 ASSUME으로 바뀌었다.
- 허용 행동 비율: 미적용 Luna 13/14·Terra 12/14·Sol 12/14 → 적용 시 세 모델 모두 13/14
- 판단 사유에 WV-F16·WV-F17·CO 조항이 인용됐다.
- 비용: 적용 시 Gate 입력이 늘어 Luna 10.16→10.56원, Terra 66.79→74.27원, Sol 144.05→170.30원(2건 합계)

**한계**
- 검색은 lexical만 쓴다.
- features 주제에 인수시험 행(AT-02-3)이 여전히 섞인다.
- 서명란 인명은 평가 사본에서만 가렸다. 운영 기준선에는 일반 마스킹 규칙이 없다.
- 플래그는 계속 off다. Dev20 Fixture에는 기준선 문서 저장소가 없어 Dev Replay에서는 검증하지 못했다.

### 18.5 실제 요청 회귀 (Slack, GitHub)

데이터셋: `eval/dataset/clarifier_regression/` (`dev_regression`, Dev·Blind와 분리, 검수 필요 표시)
- GH01: DB `weave`의 실제 CR-01 원문과 실제로 기록된 A1/A2 출력
- SL01: 사용자가 준 원문. A1/A2는 합성 전제조건(B1-00084 근거)

gold는 gap마다 결정 주체를 둔다. AI가 정할 것(`decider=ai`, 묻지 않음)과 고객이 정할 것(`decider=client`)으로 나뉜다.

**Gate 단위 (gap 7개씩 = 14개 판단)**

| 조건 | 허용 행동 | AI 조사 항목을 묻지 않음 | 고객 결정 항목을 고객에게(ASK·ASSUME) | 차단 일치(INVESTIGATE 제외) | ASK 수 | 비용(2건) |
|---|---|---|---|---|---|---|
| Luna | 13/14 | 9/10 | 4/4 | 9/12 | 3 | 10.16원 |
| Terra | 12/14 | 9/10 | 4/4 | 6/11 | 4 | 66.79원 |
| Sol | 12/14 | 9/10 | 4/4 | 6/11 | 5 | 144.05원 |
| Luna + Context | 13/14 | 9/10 | 4/4 | 6/8 | 2 | 10.56원 |
| Terra + Context | 13/14 | 9/10 | 4/4 | 6/10 | 4 | 74.27원 |
| Sol + Context | 13/14 | 9/10 | 4/4 | 6/11 | 5 | 170.30원 |

- **AI와 고객 구분은 대체로 지켜졌다.** 기술 gap은 6개 조건 모두 ASK가 없었다: GitHub 인증 방식, Slack API·OAuth 범위, 기존 관리자 연동 재사용, 수정 파일 수. INVESTIGATE·ASSUME·IGNORE로 처리했다.
- **공통 불일치 1건은 `shared_admin_connection`**("관리자 한 번 연결로 팀 전체가 쓰나요?")이다.
  - 6개 조건 모두 ASK했다. 잠정 gold는 RESOLVE(요청의 "관리자 연동" = 기존 관리자 공용 연결 방식)다.
  - 모델은 "팀원도 그 연결을 쓰는지는 권한 결정"이라는 이유로 일관되게 물었다.
  - gold가 틀렸을 수 있어 사람 검수 대상으로 올렸다(튜닝하지 않음).
- `slack_import_mode`: 모든 조건이 ASK, 차단 item이었다(gold·제품은 final_review).
- `message_retention`: 선택 확인 대상인데 ASK가 item 차단으로 나온 경우가 있다(과잉 차단).

**전체 흐름 Replay (Luna, 구조별)**

| 구조 | GH01 질문 | SL01 질문 | 비용(2건) | 사례 지연 최대 |
|---|---|---|---|---|
| legacy | 3, 비차단: 납기 확정, PR 범위, 저장소 공유 | 3, 비차단: 가져오기 방식, 팀 공유, 메시지 저장 | 7.20원 | 24.5s |
| policy_only | 3, 같은 의미 | 3, 같은 의미 | 7.42원 | 21.8s |
| improved | **0** (PR 범위·저장소 범위는 좁은 가정, 계약은 WV-F16·CO로 RESOLVE) | **0** (세 항목 모두 ASSUME, 계약은 WV-F17로 RESOLVE) | 18.64원 | 49.7s |

- legacy·policy_only의 GH01 "12월 18일이 확정 납기인가요?"는 원문이 요청 기한이라 불필요하다(gold RESOLVE).
- 두 구조의 SL01 질문 3개에는 필수 1개, 쟁점 1개, 선택 1개가 섞여 있다.
- **improved의 SL01 문제**: 전체 흐름에서 Gate 입력은 gap 4개(Agent1 고객 확인 3개 + 계약 1개)였다. Luna는 3회 판단 모두 가져오기 방식을 ASSUME(사용자 선택 방식으로 한정, 자동 수집 제외)으로 처리했다.
  - 단위 평가(기술 gap 포함 7개 입력)에서는 같은 모델이 ASK했다. 입력 구성에 따라 판단이 갈린다.
  - 제품 화면은 이 질문을 "필수 확인 · 최종 검토"로 물었다. 좁은 가정으로 견적을 내고 최종 검토에서 확인하는 처리가 허용되는지는 **제품 정책 결정**이 필요하다.
  - 지금 상태는 고객 결정 사항을 고객에게 묻지 않은 결과일 수 있어 결함 후보로 기록한다.

**제품의 실제 Slack 질문 평가** ("Slack 메시지는 어떻게 변경요청으로 가져오면 될까요?")
- 필요성: 가져오기 방식(수동 선택 vs 채널 자동 수집)에 따라 범위와 공수가 크게 달라지는 고객 결정이다. 필요하다.
- 답변 가능성: 선택지 2개(사용자가 골라 가져오기 / 선택한 채널 자동 가져오기)와 직접 입력이 있어 고객이 답할 수 있다.
- 차단 수준: 참고 가정(수동 선택)으로 분석은 진행하고 최종 검토 전에 확인한다. 잠정 gold(final_review)와 맞다.
- 근거: FSP B1-00084(WV-F17, 신규 메신저 자동 수집은 별도 변경)는 계약 판단 근거다. 질문 자체의 근거로는 간접적이다.
- 이 사례에서 AI가 직접 조사해야 할 것과 고객이 정할 것
  - AI 조사: Slack API 방식, OAuth 범위, 기존 관리자 연동 재사용, 계약 포함 여부(WV-F17)
  - 고객 결정: 가져오기 방식, 메시지 원문과 작성자 정보 저장(선택)
  - 쟁점: 팀 공유 범위

### 18.6 공식 기술문서 검색 연결 (설계만, 미구현)

[external-tech-doc-search-design.md](external-tech-doc-search-design.md)
- 연결 지점: 기존 `_SearchPlan.sources`(docs·jira)에 `tech_docs`를 추가하고, `Clarifier._candidates`의 세 번째 조회로 붙인다. Agent3는 구현 방식 후보에 한해 캐시를 읽기 전용으로 참조한다.
- 외부로 나가는 것은 벤더 열거값과 벤더별 영문 기술 용어 사전 항목으로 만든 질의 문자열뿐이다.
  - 요청 원문, 고객 문서, 프로젝트명, 인명, 이메일, 전화번호, 숫자, 한글 자유 문장은 보낼 수 없다.
  - 서버 검증기가 사전 밖 토큰을 발견하면 호출하지 않는다.
  - 공식 문서 도메인 허용 목록만 조회한다.
- 기술 gap(`implementation_detail`, 기술적 `existing_system_state`)에서만 조회한다. 계약·단가·업무 의도 gap에서는 호출 자체를 막는다.
- `external_doc`은 계약 근거가 될 수 없다. 외부 문서로 해결한 기술 사실도 출처와 조회일이 붙은 ASSUME으로 남긴다.
- 운영의 40/80회 호출 한도와는 별도로 실행당 최대 3회다. 평가는 스냅샷으로 고정한다. 기본 off.

### 18.7 모델 선택 근거

**Supervisor = Luna (잠정)** — v5 역할 단위 Dev20, 같은 입력, effort=medium

| 지표 | Luna | Terra | Sol |
|---|---|---|---|
| 정상 출력 | 20/20 | 20/20 | 20/20 |
| 행동 선택이 다른 두 모델과 일치 | 19/20 | 20/20 | 20/20 |
| 첫 시도 통과 | 18/20 | 19/20 | 기록 없음 |
| 비용 20건 | 10.46원 | 88.13원 | 199.57원 |
| 호출 최대 지연 | 4,076ms | 4,014ms | 8,675ms |

- 불일치 1건은 CL-DEV-012다. Terra·Sol은 `draft_documents`를 골랐고, Luna는 "계약서의 업무 범위·제외 조항에서 추천 카드 확인"을 이유로 `assess_scope`(범위 재확인)를 골랐다. 보수적인 쪽의 차이이고 금액이나 문서를 잘못 만들지는 않는다.
- 세 모델 모두 draft 단계에서 `scope_response`를 골랐고 009는 `hold`(질문 대기)였다.
- 첫 시도 실패 2건은 같은 실행 안의 재시도로 회복됐다(예: 010 2회 호출).
- 측정하지 못한 것: Dev에 `quote_ready=true` 사례가 없어 견적 가능 상황에서 Luna가 과잉 보수적인지는 확인하지 못했다. Blind 전에 이 유형을 넣은 Dev 사례를 추가하는 것을 권장한다.

**Writer v5 결과 (Gate Luna의 같은 6개 ASK 입력)**

| 사례 | Luna 최종 질문 (원 출력) | Terra 최종 질문 (원 출력) |
|---|---|---|
| 007 | 배송사 조회 링크 개발의 현재 실제 진행 상태에 대해 알려주시겠어요? (원: "…어느 단계까지 진행됐나요?" → 보정) | 같은 최종 문장 (원: "…진행 상태는 어떤가요?" → 보정) |
| 009 | 적용할 변경 요청은 무엇인가요? | 동일 |
| 014 | 적용할 공식 인력 등급은 무엇인가요? | 동일 |
| 017 | 비회원 결제 허용 여부를 알려주시겠어요? | 비회원 결제 허용 여부에 대해 알려주시겠어요? (원: "비회원 결제를 허용하나요?" → 보정) |
| 018 | 변경할 화면의 이름 또는 위치에 대해 알려주시겠어요? (원: "…위치가 무엇인가요?" → 보정) | 변경할 화면의 이름 또는 위치는 무엇인가요? |
| 020 | 적용할 BE 인력 등급은 무엇인가요? | 동일 |

| 지표 | Luna | Terra |
|---|---|---|
| 정상 출력 | 20/20 (질문 대상 6, N/A 14) | 20/20 (6, N/A 14) |
| 검증기 보정 | 2/6 (007, 018) | 2/6 (007, 017) |
| 확정 의도 위반 | 0 | 0 |
| 선택지 생성 | 0/6 | 0/6 |
| 비용 20건 | 1.78원 | 12.38원 |

- 해석: 두 모델의 최종 질문 의미는 6개 모두 같다. 차이는 보정 대상 표현뿐이다.
- 보정 4건 중 2건(Luna 018 "…가 무엇인가요?", Terra 017 "…허용하나요?")은 자연스러운 문장인데 검증기 접미사 목록에 없어 오히려 "~에 대해 알려주시겠어요?"로 바뀌었다. 검증기 개선 후보다.
- 007 질문 자체는 Gate Luna의 불필요 ASK다(gold INVESTIGATE). Writer 품질과는 별개다.
- 두 모델 모두 선택지를 만들지 않았다. 제품 화면처럼 선택지가 있는 질문을 만들려면 Writer 입력에 선택지 후보 근거를 넘기는 경로를 확인해야 한다.
- 문장 자연스러움과 답변 가능성은 사람 검수 대상이다(`writer-v5-human-review.csv`).

### 18.8 CL-DEV-006 A안 반영 (사용자 결정, source-v7.2, 미평가)

결정: 기능을 새로 넣거나 바꾸거나 없애면 드는 가격·영향을 묻는 문의는 승인 전이어도 `change_request`로 분류한다. "개발 승인 아님·비용 검토만"은 별도 `constraint`로 보존한다. `estimate_only`는 변경 없이 기존 범위·계약된 기능의 가격을 묻는 `question` 항목에만 쓴다.

**변경 내용**

| 위치 | 내용 |
|---|---|
| `app/agents/agent1/prompts/a1-draft-v5.txt` (신규, 기본값) | v4의 12-2를 개정하고 CR-A-008 원문을 예시로 넣었다. "견적서 보내주세요"처럼 견적 자체를 요청할 때만 `estimate_request`를 만든다. v4는 그대로 보존 |
| `app/agents/agent1/prompts.py`, `.env.example` | 기본 버전 `a1-draft-v5` |
| `app/agents/agent1/assemble.py` | 모델이 `function` 항목에 `estimate_only`를 내면 `change_request`로 바꾸고 경고를 남긴다(결정적 보호). `function`은 정의상 변경 대상이라 기존 범위 가격 문의일 수 없다 |
| 문서 | `docs/agent1/orchestration-integration-contract-v1.md`, `docs/agent1/agent1-current-status.md`(기본값 표기 v3→v5 정정 포함), `docs/agent3/orchestration-tools.md` |
| 테스트 | 기능 항목 정규화와 question 유지, v5 프롬프트 규칙과 v4 불변, 정답 왕복 테스트의 예외 2건 명시. 전체 1,688 passed |

**검증 범위**
- 오프라인 연결 확인(스크립트 응답, 모델 호출 0, 품질 점수 아님): CL-DEV-006 입력의 해당 항목만 메모리에서 `change_request`로 바꿔 돌렸다.
  - legacy·improved 모두 `document_stage_error`가 `estimate_impact → draft_documents → waiting_final_review`로 바뀌었다.
  - 원본 라벨은 그대로 오류가 났다.
- 실제 모델 검증은 하지 않았다. A안 효과는 Agent1 분류에서 나타나는데, Agent1 실제 호출은 이번 평가 범위에서 금지돼 있고 Dev Replay는 A1 출력을 고정해 쓴다.

**데이터를 바꾸지 않은 이유와 남은 결정**
- Agent1 정답의 CR-A-008-1(train)과 CR-B-008-1(validation, "승인 단계 없애면 어떨까요? 영향 검토만")은 A안 기준으로 `change_request`가 맞다. 두 사례 모두 기존 범위가 아닌 가상 변경에 대한 문의다.
- 그런데 이 체인 데이터는 Clarifier Dev 동결 데이터의 출처라서, 바꾸면 Dev 해시 검증("role source drift")이 실패한다. 실제로 확인한 뒤 원래대로 되돌렸다.
- 재라벨은 새 데이터 버전 발급과 Dev 재고정이 필요한 별도 결정이다. 그 전까지 정답 왕복 테스트에 두 건을 "재라벨 대기"로 명시했다.
- Agent3 정답은 이미 CR-A-008을 산정 대상(IMPACT_DRAFT_READY)으로 다루므로 A안과 일치한다.

**운영 설정 (사용자 승인 후 v5로 변경, 배포는 안 함)**
- 다음 설정의 `AGENT1_PROMPT_VERSION`을 `a1-draft-v4`에서 `a1-draft-v5`로 바꿨다. 커밋·배포·재시작은 하지 않았으므로 실행 중인 환경에는 다음 배포 때 반영된다.
  - 로컬 `.env`
  - `weave-infra/compose.local.yaml`
  - `weave-infra/compose.local-msa.yaml`
  - `weave-infra/k8s/overlays/dev/ai-agent/config.env`
- 반면 `assemble.py` 정규화는 프롬프트 버전과 관계없이 바로 적용된다.

**남은 위험**: 기존 범위 가격 문의(`question`/`estimate_only`)가 문서 단계까지 가면 Agent3 어댑터가 여전히 거부한다. A안으로 발생 빈도는 줄지만 경로는 남는다. 필요하면 D안(Supervisor가 문서 작성 대신 사유를 남기고 대기)을 함께 적용할 수 있다.

**18.8 정정 (원격 dev 반영)**: 원격 dev에는 같은 날 #183(item_type·intent 분리)의 `a1-draft-v5`가 이미 있었다. 사용자 결정에 따라 버전 번호는 v5로 유지하고, 로컬 v5를 원격 v5에 A안 12-2와 의도 정의 한 줄만 바꾼 내용으로 교체했다. 원격 어휘로 쓴 A안은 다음과 같다: 변경 대상은 function/change_request, 비용 문의는 function/estimate_request, 승인 아님은 constraint/inform. 원격에서 estimate_only는 function 타입이라 로컬 `assemble.py` 정규화와 관련 테스트·문서 수정은 되돌렸다. 로컬 브랜치는 원격 dev보다 15커밋 뒤라 합친 v5 프롬프트는 원격 코드(#183 스키마)를 받은 뒤 실행해야 한다. 아직 pull하지 않았다.

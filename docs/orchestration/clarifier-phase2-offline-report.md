# Clarifier 2차 구조 개선 및 오프라인 검증

> 공유 범위: 설계·평가 기록만 포함한 Docs-only 자료입니다. 구현·프롬프트·환경변수·평가 실행 코드는 이 PR에 포함하지 않습니다. 수치·상태는 각 평가 시점 기준이며, 발표용 읽기 순서와 최신 후속 결과는 [공유 개요](clarifier-design-evaluation-overview.md)를 참고하세요.

2026-12-16. 실제 모델 비교 전 검증 기록. 운영 배포·운영 모델 전환 없음.

## 구현 범위

When → What → How 전체 흐름을 구현했다. Gate만 추가한 변경이 아니다.

| 단계 | 구현 |
|---|---|
| 후보 생성 | `agent3/information_needs.py`: 새 모델 제안은 완성 질문 대신 부족 정보·유형·불확실성·영향 결과·답변 주체·조회 가능성·가정·시나리오를 전달한다. 기존 A1·2 및 외부 결과 인터페이스는 유지한다. |
| 공수 민감도 | `effort_questions.py`: 민감도 신호와 필수 질문 여부를 분리한다. 구조가 같은 조건·등급 후보를 병합하고 서로 다른 직군/조건을 보존한다. |
| 필요성·가치 | `clarification_gate.py`: 6행동 판정, 중요도·답변 가능성·의사결정 영향·조회/가정 가능성에 따른 ordinal 우선순위. 안전 경계 우선, 최대 4개, 무질문 허용. 통계적 정보 이득을 계산했다고 주장하지 않는다. |
| Context·조회 | 원문·목적·제목·PM 메모·스레드·기존 답변·계약 판단·검증 인용·WBS·산정 시나리오·Jira/GitHub 자료를 사용한다. 사용 가능한 현재 결과/Snapshot을 우선 재사용한다. INVESTIGATE 후 재판정하며 error/empty/not_queried/ok를 구분한다. 진행 자료는 계약 근거로 승격하지 않는다. |
| 질문 작성 | Writer는 확정된 ASK만 받는다. 확인할 단일 정보는 Gate가 고정하고 Writer가 문장·선택지를 제안한다. |
| 최종 검증 | 새 질문/누락 ID·다중 질문·내부 ID·의도 변경을 제한하고, 잘못된 문장은 고정된 정보로 재구성한다. 사실 선택지는 실제 인용 내용의 지지가 필요하다. 중복·수치 구간이 겹치는 선택지는 제거한다. 모든 의미 동등성을 자동 증명하는 검수기는 아니며 독립 의미 검수가 남는다. |
| 차단 | none/item/final_review/run을 기존 `blocking`과 별도 정책 metadata로 전달한다. final_review는 예비 분석을 멈추지 않으며 BE 최종 검토에서 보호한다. 독립 항목을 먼저 처리하고 산정 불가/미확정 금액은 확정하지 않는다. |
| 반복 제어 | 확인 답변 재사용, 모름 후 가정/진짜 필수 보류 구분, 동일 근거·상태의 Gate/검색/Writer 억제, 동일 행동 입력의 재호출 Guard, hold만 허용되면 모델 비호출. 기존 40/80회 한도 유지. |
| 저장·재분석 | `QuestionPolicy`는 선택 필드다. `clarification-policy-v1` 능력 협상 없이 새 metadata를 저장하지 않는다. 이전 AI 읽기에는 metadata를 숨기되 저장본은 보존한다. 답변 보완은 영향받는 단계만 stale로 만들고 기존 결과·답변 이력을 유지한다. |
| 질문창 | 실제 `WorkspaceQuestionCard.tsx`에 항목 필수/최종 확정 필수/선택 확인, PM·고객·기술 확인 주체, 선택지 근거, 가정, 미확정 항목, 모름·나중에 답변·보완을 표시한다. |

기능 플래그는 `SUPERVISOR_CLARIFICATION_GATE_ENABLED=false`, `CLARIFICATION_POLICY_V2_ENABLED=false`가 기본값이다. legacy / policy_only / improved 변형을 구분한다. 운영 `.env`와 모델 설정을 변경하지 않았다.

## 검증 근거

- 기존 전체 pytest: **1,597 passed**, 29 skipped, 2 deselected.
- 구현 후 전체 pytest: **1,633 passed**, 29 skipped, 2 deselected. 기존 LangChain 경고 1건.
- FE 기존+신규 질문 정책 테스트: **225 passed**, 실패 0. 프론트엔드 빌드 통과.
- MSA `com.weave.run.*` 회귀 및 신규 혼합 버전/정책 답변 테스트 통과. DB opt-in 단위는 일반 회귀 실행에서 건너뛰며 실제 Postgres 검증은 아래 격리 서버에서 별도로 수행했다.
- Dev20 오프라인 Smoke/부분 Replay: legacy, policy_only, improved 각각 **20/20**, 외부 호출 0. 고정 합성 응답의 연결 검사이므로 품질 성능으로 계산하지 않는다.
- 기존 Phase1 Luna 20건의 저장 응답을 재사용한 legacy 후처리 호환성: **20/20**. 질문·가정·공수·종료 상태·역할별 호출 수·프롬프트/스키마가 일치했다. 유료 호출 0. 새로운 모델 반복 안정성 결과로 계산하지 않는다.
- 기존 Phase1·Blind·Weave Snapshot **506개 파일**의 사전 해시 보존 확인. Dev20 및 역할 Fixture도 재작성하지 않았다.

## R01~R12 추적

| ID | 실제 검증 |
|---|---|
| R01 | `test_R01_unknown_technical_condition_can_continue_with_an_explicit_range`, 기술 추정/모름 → 가정, 재질문 없음 |
| R02 | `test_R02_explicit_request_fact_is_resolved_without_asking`, 충분한 답변 무호출 재사용 |
| R03 | `test_R03_verified_github_fact_resolves_system_state_but_is_not_a_contract`, 계약 출처 검증 parameterized 회귀 |
| R04 | `test_R04_unknown_target_defers_only_that_item_and_does_not_draft_hidden_questions`, 기존 target guard/부분 처리 회귀 |
| R05 | grade 질문은 예비 분석 비차단 + 최종 확정 차단, Backend 최종 검토 거부/보완 흐름 |
| R06 | `test_R06_effort_spread_does_not_promote_a_mandatory_question` |
| R07 | `test_R07_important_business_decision_stays_an_essential_question` |
| R08 | 기존 답변/모름/충분 답변 구분, 격리 MSA 보완·저장·재조회 |
| R09 | `test_R09_failed_search_is_not_reported_as_information_absence`, 기존 모델 실패·Budget Guard 회귀 |
| R10 | 기존 Agent3 orchestration의 승인 후 공수·단가 변경, stale·출처·재승인 및 PM 편집 보호 회귀 전체 실행 |
| R11 | 같은 typed 조건/등급·후방 same_as 병합, 독립 조건/직군 보존, 기존 공유 작업 공수 중복 회귀 |
| R12 | `test_R12_policy_answer_is_idempotent_and_preserves_fixed_upstream`, 실제 카드 더블 클릭·재조회·답변 이력 검증 |

## 로컬 MSA 화면/저장 검증의 범위

기존 `ContractServerLauncherTest`를 재사용해 **별도 테스트 DB**, localhost:18089에서 실제 Spring HTTP/Jackson/필터/JPA/Postgres를 실행했다. 기존 개발 MSA·AI worker·DB를 교체하지 않았다. 외부 권한·요청·견적 모듈 경계와 상류/재분석 결과는 고정 Fixture다. 실제 모델·메일·승인 호출은 0이다. 운영 서비스 토큰/API Key를 브라우저에 노출하지 않았으며 계약 서버 전용 합성 토큰만 사용했다.

기존 Vite의 실제 질문 컴포넌트를 테스트 페이지에서 실제 MSA 내부 API에 연결했다. 내부 서비스 API의 브라우저 CORS는 확장하지 않고 테스트 프록시를 사용했다. 따라서 **전체 Workspace 공개 API·실사용자 권한·실제 모델을 포함한 운영 E2E**로 보고하지 않는다.

검증한 흐름:

1. 선택 확인 질문 → 나중에 답변 → unknown 저장 → 페이지 재조회 → 가정으로 분석 진행 표시.
2. 답변 보완 더블 클릭 → 답변 1회 추가 → 답변 이력 보존 → Agent1·2 결과 유지, Agent3만 stale.
3. 고정 응답으로 산정 단계 재생 → 최신 결과/문서 provenance → 최종 검토 요청.
4. 최종 확정 필수 질문 → 모름 → 예비 분석 RUNNING 유지 → 최종 검토 거부.
5. 답변 보완 → 해당 산정만 재분석 → 최종 검토 요청 허용. **승인은 하지 않음**.

화면·원시 기록: `outputs/clarifier-phase2-20261216/local-msa-e2e/`의 `result.json`, `optional-unknown.png`, `final-confirmation-blocked.png`, `final-review-ready.png`. 실패했던 내부 CORS 직접 연결 시도도 `failure.json`과 로그에 보존했다.

## 평가 전 고정 상태

기존 원본 소스는 `baseline-source-before-phase2.tar`, 개선 소스는 `improved-source-v1.tar`에 보존한다. 소스/통합 계약 해시는 `source-v1.json`에 기록했다. 개선 전후 실제 모델 비교는 별도 원시 결과와 Budget Ledger로 진행하며 사람 독립 정답 검수 전 점수는 잠정으로 표시한다.

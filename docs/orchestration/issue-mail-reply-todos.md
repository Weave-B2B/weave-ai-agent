## 기능 추가/수정

### 설명

변경요청 메일에 섞인 **확인문의·일정 안내까지 한 통의 답장으로 처리**하고, 답장 전까지 남은 일을 **할일 목록(todos)** 으로 보여준다.

- 현재
  - 메일 분류(`mail_intent`)가 변경요청이 아니면 `DISMISSED` → 문의만 있는 메일은 처리 안 됨
  - 메일 버튼은 Agent3 완료 시에만 열리고, 초안은 Agent3 견적 사실만 사용 (Agent2 `confirmation_answer` 미사용)
  - `status_check`·`inform`·일정 항목은 Agent2·Agent3 대상이 아니어서 처리되는 곳이 없음
- 변경 흐름
  ```
  메일 수집 → 메일 분류(걸러내는 역할만)
    → 처리 대상(CHANGE_REQUEST·INQUIRY·SCHEDULE) : Agent1 분해 → 오케스트레이션
      처리 불필요(ACKNOWLEDGEMENT·OTHER)          : DISMISSED
      확신 낮음                                    : 검토 필요 (현재와 같음)
  오케스트레이션: 항목 intent로 경로 결정
    → confirmation        : Agent2 (confirmation_answer)
      change_request 등   : Agent2 → Agent3 (견적)
      status_check·schedule : PM 답변
  → todos 모두 완료(또는 PM이 제외) → 하나로 합친 답장 초안 → 발송
  ```
- 원칙
  - 메일 단계는 "처리할 메일인가"만, "무슨 일인가"는 Agent1 항목 intent가 판단
  - todos는 저장하지 않고 상태에서 계산 (LLM 생성 X, 별도 테이블 X) → 재분석 시 어긋나지 않음
  - supervisor의 `allowed` 행동 계산과 todos가 같은 함수를 사용 → 판단 기준 한 곳
  - 답장은 스레드당 하나. 항목별 반영 여부를 초안에서 검증

### todos 규칙표

| 항목 intent | 할 일 | 완료 조건 |
|---|---|---|
| confirmation | 00항목 확인문의 답변 | Agent2 `confirmation_answer` 있음 + 초안에 반영 |
| change_request · defect | 00항목 범위 판정 → 견적 산정 | Agent2 판정 + Agent3 견적 포함 |
| (견적 대상 있음) | 견적서 작성 · 첨부 | agreement 문서 있음 + 발송 첨부 포함 |
| estimate_request | 견적문의 대상 항목 연결 | `quote_links` 있음 |
| status_check · schedule | 00항목 답변 (PM 입력) | PM 답변 있음 + 초안에 반영 |
| inform | 없음 | — |
| PM 질문 대기 | 00 질문 답변 | answered |

### 🗒 체크리스트

**전제**
- [x] 항목 intent `request_item` 저장 — msa에서 이미 완료 (`RequestItem.intent`, `ScopeAnalysisInputBuilder`가 저장 값 사용)

**ai-agent**
- [x] 🔥 `mail_intent`: `SCHEDULE` 추가(OTHER에서 회의·일정 안내 분리), 프롬프트 기준을 "답장·처리가 필요한가"로 변경
- [x] 🔥 Agent1: `schedule` intent 추가 (`schema/schemas.py` Intent·DraftIntent, 프롬프트 `a1-draft-v6` 기본값)
- [x] 🔥 schedule 항목을 Agent2·Agent3 constraints에서 제외
- [x] 🔥 `build_todos` 작성 (`app/orchestration/todos.py`, 견적 대상 규칙 `estimate_target_ids`)
- [ ] supervisor `_step()`의 대상 계산을 `estimate_target_ids`로 교체 (PM 답변 요청 작업 때)
- [x] 🔥 실행 상태 조회 응답에 `todos` 포함 (`run-supervisor-integration-contract.md` 갱신)
- [x] 🔥 status_check·schedule·estimate_only·비범위 확인문의 → PM 회신 질문(`reply-{item_id}`) 게시, 질문 한도·분석 입력에서 제외
- [x] 🔥 function 항목이 없어도(일정·현황만) 오케스트레이션 시작 (msa `replyItemCount`)
- [x] 🔥 회신 항목만 있는 Run: 범위 분석·산정 생략 보류 + 회신 사항만으로 답장 합성
- [x] 재분석으로 항목이 바뀌면 이전 `reply-` 열린 질문이 남음 → 조회 응답(`current_questions`)에서 현재 회신 항목이 아닌 것은 뺌 (비차단이라 진행·한도 영향 없음)
- [x] 🔥 답장 초안: Agent3 메일에 확인문의 답(`confirmation_answer`) 추가, PM 회신은 조회 시 '회신 사항'으로 합성(`reply_draft.py`), 회신 없는 항목은 `reply_missing_item_ids`로 표시 → `draft_reply` 미완료
- [x] 견적 대상 없는 메일(문의만)도 Agent2 후 답장 초안까지 가는지 테스트 (`test_inquiry_only_request_goes_through_agent2_to_reply_draft`)

**msa (change-service, feat/#147)**
- [x] 🔥 `applyIntake`: INQUIRY·SCHEDULE은 DISMISSED 하지 않음
- [x] 🔥 `ItemIntents.PATTERN`에 `schedule` 추가
- [x] 🔥 supervisor 응답 `todos`를 `OrchestrationView`로 전달
- [x] 🔥 CR 목록·통계의 "변경요청" 집계는 항목 intent로 나눠 표시 (변경·결함·문제 제보·견적 요청 항목이 있으면 변경요청, 없으면 문의·일정. 항목 전이면 수집 분류)
- [x] 발송 전 todos 미완료 시 거부 (`MAIL_TODOS_PENDING` 409). PM이 뺀 할 일은 `SendRequest.skippedTodoIds`로 제외, todos 조회 실패 시 막지 않음

**frontend (feat/#160)**
- [x] 🔥 할일 목록 표시: AI 작업 화면 원문 카드 아래 할 일 카드(Figma 시안 구성, 미확정), 메일 화면에서 남은 할 일 + 이번 답장에서 제외
- [x] 🔥 메일 버튼 조건: 할 일 카드의 '고객 회신 메일 작성'은 답장 초안이 있으면 활성, 발송 버튼은 todos 완료 또는 PM 제외 시 활성
- [x] `INTAKE_NOUN`에 SCHEDULE 라벨, 항목 intent 라벨에 schedule 추가

**infra**
- [x] `AGENT1_PROMPT_VERSION` 고정 제거 (infra fix/#161): 이미지 기본값을 따라 #208 머지 시 v6 적용

### 결정 사항
- 답장은 하나로 합침
- 확인문의는 Agent2를 거쳐 답변 생성

### 미결
- PM이 할 일을 "이번 답장에서 제외"한 경우 남은 항목을 후속 답장으로 이어갈지
- 기존 DISMISSED된 INQUIRY 메일 재분류 여부

# Clarifier 최종 회귀 수정 보고서 — 2026-12-17

## 결론

실제 비회원 간편결제 중복 질문의 원인을 추적하고, AI 상태 병합·Writer 이진 질문 보존·Backend 답변 저장/재개를 수정했다. 로컬 소스 검증은 통과했다. **AI와 Backend의 `question-bindings-v1` 계약을 함께 반영하는 조건으로 병합 준비 완료**다. 이번 작업에서 commit, push, PR 생성, merge, 배포, 운영 서비스 교체는 하지 않았다. 다른 세션의 기존 미커밋 변경을 초기화하거나 덮어쓰지 않았다.

유료 API 호출 0회, 추가 비용 0원이다. Agent 1·2는 저장 Fixture만 사용했다. 전체 유료 평가, Blind40, 모델 선정 재평가는 실행하지 않았다. 기존 평가 데이터·예산 장부·과거 보고서는 수정하지 않았다. 따라서 아래 결과는 결정적 회귀 및 연결 검증이며 새 모델 품질 점수가 아니다.

## 실제 중복 Run과 원인

- Run: `40dd7dbb-e1d9-4226-b873-3f0f221e5d09`
- 요청: `435eaf64-f2e1-4dc9-bd10-2654ac2d0a7d`
- 관측 상태: revision 36, WAITING_INPUT, 2026-12-16 14:35 UTC
- 저장 결과 ID: Agent1 `7f043ae449394fad8412615fb1cdea03`, Agent2 `20f6221d93cf429c925398e05e791c7d`, Agent3 `a02a9c579a6548c2b273ecb7a8afdc7b`

이하 표의 `CR`은 위 요청 UUID다.

| 구분 | Agent1 질문 | Agent3 질문 |
| --- | --- | --- |
| question_id | `CR-A1Q1` | `CR-A3Q-fab97c46152702419e17f605` |
| gap_id | `gap-8a0b6f973ff25707` | `gap-c342d4e6cf3e0d19` |
| item_id | `CR-2` | `CR-1` |
| slot | `비회원_이용_허용_여부` | `effort_condition_guest_easy_payment` |
| 단계 | agent1 | agent3 |
| 기존 선택지 | 예 / 아니요 | 없음 |
| 답변 주체 / 차단 | client / item | client / item |
| 영향 단계 | agent1, agent2, agent3 | agent3 |

Agent1은 같은 기능을 `간편 결제 기능 추가 — 결제 수단`과 `간편 결제 기능 — 비회원 이용 허용 여부 확인`으로 분리했다. 하나는 기능 항목이고 다른 하나는 그 기능의 정책 확인 항목이다. 서로 다른 영향 항목 ID가 서로 다른 확인 대상을 뜻하는 것은 아니었다.

Gate trace는 동일 정책임을 인식하면서도 “다른 항목의 gap이므로 중복으로 묶지 않습니다.”라고 판단해 두 `same_as`를 비웠다. 기존 서버의 병합 조건도 item 집합 일치를 요구했다. Writer 이후 두 질문은 완전히 같은 문장이 됐으나 최종 중복 검사가 없어 둘 다 저장됐다. Agent3 질문은 자유 입력으로 남아 화면에 선택형/직접 입력형 두 카드가 나타났다.

원본 Run은 읽기만 했다. 복구 저장과 답변 테스트는 새 테스트 DB의 별도 Run에서 수행했다.

## 수정 내용

### 동일 사실 식별과 최종 병합

`app/orchestration/question_identity.py`에 모델 호출 없는 동일성 검사를 추가했다. 확인 사실(`information_need`), 답변 주체, 실제 대상이 모두 일치해야 병합한다. 대상 관계는 명시된 대상 ID 또는 유일하게 연결되는 확인 항목/기능 제목으로 제한한다. 단순히 문장이 같거나 공통 단어가 있다는 이유로 합치지 않는다. 다른 기능, 다른 확인 사실, 다른 담당자, 모호한 대상 관계는 별도 유지한다. 서로 다른 기존 답변이나 모름 이력도 덮어쓰지 않는다.

`clarification_gate.py`는 기존 저장 질문 복구, 기존 Gate 판단 이후 재사용, Writer/Validator 이후 최종 검사를 수행한다. 최대 4개 예산을 소비하기 전에 확정된 동일 후보도 합친다. Gate의 `same_as` 의미와 서버 판단 기준을 실제 대상 기준으로 맞췄다. 별도 중복 판별 LLM은 추가하지 않았다.

`clarifier.py`의 기존 `merge_gaps`는 동일 문장이라도 항목과 답변 주체가 다르면 무조건 합치지 않도록 보완했다.

### 선택지 및 이진 질문

안전하게 질문 의도가 일치하는 Writer의 예/아니요 질문은 Validator 보정 과정에서 이진 의미를 잃지 않도록 했다. 띄어쓰기 차이로 같은 의도를 거부하지 않으며, 기존 `suggested_options`가 없어도 예/아니요를 보완한다. 원래 하위 질문의 검증 가능한 이진 의미도 복구할 수 있다. 일반 질문에 `answer_type=yes_no`만 붙었다고 강제로 이진화하지 않는다. 부정 의미·다른 의도·근거 없는 선택지 방어는 유지한다.

병합 시 이미 유효한 선택지가 있으면 자유 입력형보다 우선 사용한다. 기존 정책 결정 선택지, 근거 있는 사실 선택지, 일반 답변 형식의 구분 및 직접 입력 fallback은 유지한다.

### 범위 및 답변 저장

`run_coordination.py`에 선택적 `bindings`를 추가했다. 각 원본 질문의 question_id, gap_ids, item_ids, slot, stage, block_level, 필수 여부, 답변 주체, 영향 단계/결과를 보존한다. 부모 질문의 집계 차단 수준이 선택 확인 항목까지 차단하지 않도록, 실제 항목 차단은 원본 binding별로 계산한다. 근거·출처는 합집합으로 보존한다.

`run_supervisor.py`는 저장된 답변 하나를 각 원본 질문 ID로 전달하고 원래 영향 단계에 맞게 분배한다. 동일 Gap의 생성 질문 ID가 다음 실행에서 바뀌어도 새 alias를 연결한다. 이미 제공한 답변은 재질문하지 않는다. 모름/충돌 이력을 임의로 정상 답변으로 바꾸지 않는다.

Backend change-service의 `QuestionBindings.java`, `RunCoordinationService`, `RunCoordinationContract`, `InternalRunCoordinationController`는 손실 없는 병합만 허용한다. 기존 답변·필수 조건·범위·근거를 삭제하거나 AI가 답변을 만들어 해결 처리하는 저장은 거부한다. 이전에 표시한 질문 ID로 들어온 답변도 canonical 질문으로 원자 저장한다. DB 스키마나 공개 답변 API는 추가하지 않았다.

AI HTTP 클라이언트는 `question-bindings-v1`을 협상한다. 지원하지 않는 Backend에 bindings 저장을 시도하면 쓰기 전에 실패한다. 기존 클라이언트의 읽기/저장에서는 확장 메타데이터가 보존되도록 했다. FE에서 중복을 숨기는 코드는 추가하지 않았다.

## CL-REG-SL01 문서 미생성

기존 `paid-v7-regression/dev-replay`의 legacy/policy_only/improved 결과와 저장 Gate 응답 3개를 대조했다.

1. 개선 구조에서 보존 기간 판단이 DEFER:item이었다가 마지막 `_clarify`에서 ASSUME:none으로 바뀌었다.
2. `wait_for_targets`는 변경 전 차단 집합을 계속 사용해, 질문도 차단 항목도 없는데 waiting을 반환했다.
3. 따라서 문서 단계에 도달하지 못했다. **고도화 흐름의 회귀**다. 최종 판단 후 현재 차단 상태를 다시 확인해 진행하도록 수정했다. 호출 제한은 올리지 않았다.

저장 Gate 응답과 고정 상위 결과를 재사용한 결정적 Replay에서 이제 scope_response 이메일 초안이 생성된다. 새로 도달하는 문서 단계의 마지막 확인에는 저장된 최종 판단을 다시 사용했다. 실제 모델 재평가로 간주하지 않는다. 미확정 범위 때문에 pricing은 None, NEEDS_INPUT 및 waiting은 유지하며 정상 견적이나 최종 승인을 만들지 않는다.

별도로 고정 Agent2 Fixture의 계약 근거 `doc_version`이 문서 버전 `FSP-WV-001-v1.0` 대신 문서 UUID `cd625...`로 저장돼 있었다. 기존 preflight는 이를 유효한 기준선 근거로 인정하지 않아 unclear로 내린다. 이 문제는 legacy에도 존재하며 정상 견적 미생성의 별도 원인이다. 고정 Snapshot을 임의 수정하거나 계약 판단을 승인하지 않았다. 후속 평가 시 Fixture 무결성 검토가 필요하다.

## 검증 결과

| 검증 | 결과 | 범위 |
| --- | --- | --- |
| AI 전체 pytest | 1,822 passed / 29 skipped / 2 deselected | 기존 설정의 실행 범위, 외부 의존성 deprecation 경고 1개 |
| Backend change-service 전체 | 880 통과 / 121 skipped / 실패·오류 0 | JUnit 전체 1,001건; 다른 MSA 서비스 전체 테스트는 아님 |
| FE 전체 기존 테스트 | 235 통과 | FE 운영 코드 변경 없음 |
| git diff --check | AI / MSA 통과 | 기존 dirty tree 포함 |
| 실제 HTTP/JPA/Postgres | 통과 | 질문 저장 → 병합 → alias 답변 → stale 표시 → 고정 결과로 재개 |
| 실제 Backend 질문 FE 렌더 | 통과 | 카드 1개, 예/아니요와 기타 radio 3개, 초기 textarea 없음 |
| Slack 결정적 Replay | 통과 | 안전한 응답 초안 생성, 금액/승인 미확정 유지 |

주요 신규 회귀: 실제 중복 사례, Agent/단계 간 재사용, Writer 후 수렴, 선택지 우선, 이진 보정/선택지 없음, 일반 직접 입력, 서로 다른 대상/사실/담당자 분리, 모호한 대상, 혼합 필수/선택 및 항목별 차단, 근거/범위 손실 거부, 기존 답변 재사용, 모름·충돌 이력 보존, 생성 ID 변경, 단일 답변 fan-out, Runtime 분석 재개, 구버전 Backend 계약 방어.

실제 연결 검증은 `18093` 별도 포트와 새 DB `weave_clarifier_e2e_490efb6e`를 사용했다. 테스트 Run은 `54ccb956-1b52-4217-8c04-91a72d9d8794`다. 실제 원본 질문 2개를 저장한 후 하나로 병합했고, 제거된 A3 질문 ID로 예를 답변했다. 답변 저장 1건, 두 원본 ID와 재생성 alias 1개의 답변 전달, agent1/2/3 stale 처리 및 고정 Agent1 결과 커밋까지 확인했다. 외부 인증/요청/견적 연계 경계는 테스트 mock이다. 운영 Run 수정, 실제 Agent1·2 호출, 브라우저 클릭 테스트는 하지 않았다. 테스트 서버는 종료했으며 기존 서비스는 교체하지 않았다.

## 로컬과 dev 설정 차이

설정을 변경하지 않고 실제 Docker 환경, 로컬 dev manifest, 실제 dev Pod와 ConfigMap을 각각 확인했다.

| 항목 | 실행 중 로컬 API/worker | 실제 dev API/worker ConfigMap |
| --- | --- | --- |
| 이미지 | sha256:ea4085871aee… | dev-0a98391 |
| 기존 Clarifier | true | true |
| Gate / Policy v2 / Project context | true / true / true | 모두 명시값 없음 |
| 공통 모델 | gpt-6-luna | gpt-6-luna |
| Agent1·2 | 빈 값, 공통 모델 fallback | override 없음 |
| Agent3 / Supervisor / Writer / Search | gpt-6-luna | override 없음 |
| Gate 모델 | gpt-6.1-terra | override 없음 |

실제 dev ConfigMap은 `weave-ai-agent-config-267b2k2dt8`다. 로컬의 dev manifest에는 Gate/Policy=true, Context=false가 있으나 이 파일이 실제 배포 상태와 같지는 않았다. 현재 소스는 미지정 Flag 기본값 false, 역할 모델은 공통 모델 fallback이지만, 실행 중 dev는 다른 이미지다. 또한 Secret 환경 소스가 존재하고 Pod exec가 RBAC 권한으로 거부돼 **최종 프로세스 환경/Secret override는 확인하지 못했다**. Secret 값을 읽거나 권한·설정·배포를 바꾸지 않았다. 실제 dev가 개선 구조로 실행 중이라고 단정할 수 없다.

## 병합 전 조건과 잔여 리스크

- 이번 코드/결정적 회귀는 통과했다. AI 단독 반영은 권장하지 않는다. Backend capability 지원을 먼저 확보하고 AI와 함께 검토해야 한다. 구버전 Backend는 손실 저장 대신 실패한다.
- 실행 중 로컬/dev 서비스는 이번 수정본으로 교체하지 않았다. dev 최종 유효 Flag·모델 및 API/worker 버전 일치 확인이 남아 있다.
- 대상 관계가 모호하거나 확인 사실 표현이 서로 다른 경우는 보수적으로 병합하지 않는다. 추가 모델 호출 없이 의미가 가까운 모든 문장을 판별한다고 주장하지 않는다.
- Slack의 고정 계약 버전 불일치는 원본을 보존한 채 별도 검토 대상으로 남겼다.
- 전체 유료/Blind 품질 점수, 실제 모델을 이용한 신규 다중 턴 성능, 브라우저 수동 E2E 결과는 이번 검증 범위에 없다.
- 기존 광범위한 미커밋 개선과 이번 수정이 같은 작업 트리에 있다. 게시 시 이번 변경 및 기존 개선 범위를 별도로 선별해야 한다. commit/push/PR/merge/deploy는 별도 승인 전 실행하지 않는다.

## 소스 및 증거

AI 소스: `app/orchestration/{question_identity,clarification_gate,clarifier,run_coordination,run_supervisor,fake_run_coordination,http_run_coordination}.py`.

AI 신규 회귀: `tests/test_question_identity.py`, `tests/test_slack_reconcile_resume.py`, `tests/test_run_coordination_capabilities.py`, `tests/fixtures/clarifier_{duplicate_guest_payment,slack_reconcile_resume}.json`.

Backend 소스/회귀: `change-service/src/main/java/com/weave/run/service/QuestionBindings.java`와 기존 coordination service/contract/controller, `QuestionBindingsTest.java`, `clarifier-question-bindings.json`, 격리 포트/종료 파일을 지원하는 기존 테스트 서버 launcher.

작업 증거 디렉터리: `/Users/mac/Documents/Project/Practical_Project/outputs/clarifier-question-dedup-20261216/`.

- `observed-runs.json`, `observed-results.json`, `run-events.json`: 원본 상태·결과·trace의 읽기 Snapshot
- `runtime-changes.diff`, `source-before/`, `verified-source-hashes.json`: 기존 9개 runtime 파일의 작업 전후 비교 및 검증 시점 hash
- `pytest-final-all.log`, `backend-final.log`, `backend-test-counts.json`, `frontend-all.log`: 테스트 결과
- `backend-roundtrip.json`, `backend-merged-question.json`: 실제 Backend 저장/답변/재개 결과
- `frontend-roundtrip.json`, `merged-question-render.html`: Backend → FE 선택지 렌더 확인
- `environment-settings.json`, `dev-pod-configmaps.json`, `dev-live-settings.json`: 설정 비교 및 접근 한계

증거 원본은 로컬 보관용이며 별도로 게시하지 않았다.

# 오케스트레이션 · 실행 상태와 질문·재개

Agent 1·2·3의 입력·실행·결과를 연결하고 사람이 검토할 지점에서 기다립니다. 답변이나 검토 내용이 바뀌면 영향을 받는 단계부터 다시 실행하며, 업무 Run은 백엔드의 상태와 결과를 기준으로 진행합니다.

[루트 README](../../README.md) · [문서 안내](../../docs/README.md)

## 처리 구조

```text
Backend Run 입력·최신 상태 조회
  → Supervisor: 다음 행동 선택
  → 서버: 전이·리비전·실행 권한 검사
  → Agent 1 / Agent 2 / Agent 3 / 근거 재조사
  → Clarifier: 정보 부족을 질문·가정·보류로 정리
  → 결과·조율 상태 저장
  → 질문·PM 검토·최종 검토에서 대기 또는 다음 단계
```

모델의 행동 제안에 서버가 전이 규칙·검증을 적용합니다. 백엔드 계산·PM 승인·고객 합의가 필요한 상태를 모델 판단만으로 완료 처리하지 않습니다.

## 핵심 코드

| 위치 | 책임 |
| --- | --- |
| [run_supervisor.py](run_supervisor.py) | 백엔드 Run 기반 총괄 진행·단계별 결과 복원 |
| [decision.py](decision.py) · [workflow_rules.py](workflow_rules.py) | 행동 선택 계약과 진행 규칙 |
| [runtime.py](runtime.py) · [coordinated_execution.py](coordinated_execution.py) | 에이전트 실행·결과 커밋 연결 |
| [services.py](services.py) | 행위자별 백엔드 클라이언트와 역할 모델 구성 |
| [run_state.py](run_state.py) · [run_coordination.py](run_coordination.py) | Run·실행·질문·답변·검토 데이터 계약 |
| [http_run_state.py](http_run_state.py) · [http_run_coordination.py](http_run_coordination.py) | 백엔드 상태·조율 API 클라이언트 |
| [clarifier.py](clarifier.py) · [clarification_gate.py](clarification_gate.py) | 질문 필요성·우선순위·통합·문구·재조사 연결 |
| [question_identity.py](question_identity.py) · [project_context.py](project_context.py) | 동일 질문·답변 재사용, 읽기 전용 프로젝트 맥락 |
| [continuation.py](continuation.py) · [worker_lease.py](worker_lease.py) | 비동기 이어 실행, 중복 실행 제어·삭제된 Run 종료 |
| [progress.py](progress.py) · [failure_diagnostics.py](failure_diagnostics.py) | 진행 이벤트·오류 진단 |

## 실행 경로와 저장 경계

| 경로 | 용도 | 상태 기준 |
| --- | --- | --- |
| `/api/v2/runs/*` | 백엔드 Run과 단계 실행·PM 검토 연결 | 백엔드 Run API |
| `/api/v2/runs/{run_id}/supervisor/*` | 총괄 실행·질문 답변·최종 검토 | 백엔드 Run·coordination 계약 |
| `/internal/v1/orchestrations` / SQS `ORCHESTRATION` | 화면 요청과 분리된 이어 실행 | 매 단계 백엔드 상태 조회·저장 |
| `/prototype/supervisor/*` | 로컬 Supervisor 확인 | 프로세스 세션, 설정 시 SQLite 체크포인트 |
| `/prototype/runs/cases/*` | 로컬 공통 Run 확인 (`PROTOTYPE_LAB=1`, loopback 전용) | 기본 로컬 SQLite. 백엔드 주소·토큰·조율 플래그·행위자·프로젝트가 설정되면 백엔드 Run과 로컬 메타데이터 연결 |
| `/cases/*` | 초기 순차 Engine·Fixture 확인 | 메모리 `InMemoryStore` |
| `/agent3/impacts/*` | 독립 산정·검토 Workflow | 메모리 세션 |

서비스 전체를 “메모리 저장” 또는 “Postgres 체크포인터 구현”으로 일괄 설명하지 않습니다. 업무용 영속 상태는 MSA 계약에 저장하며, 프로토타입 저장소와 초기 Engine은 별도로 유지합니다. `DATABASE_URL` 하나만 지정해 모든 실행 경로가 영속화되는 구조가 아닙니다.

초기 `/cases` Engine은 PM 범위 검토 후 Agent 3을 호출하지만 Run Supervisor는 PM 확정 전 예비 산정도 허용합니다. 로컬 Supervisor·Run API는 GPT/Ollama 선택을 따르므로 `AGENT_MODE=fixture`로 일괄 가상 실행되지 않습니다.

## 질문·답변·재실행 원칙

- 에이전트의 부족 정보와 산정 필요 정보를 모아 질문·가정·재조사 대상으로 나눕니다.
- Gate는 질문 필요성과 차단 여부를 판단하고 Writer는 답변 가능한 문구·선택지를 정리합니다. 서버는 질문 정합성과 원본 항목·gap 연결을 검사합니다.
- 동일 사실에 대한 질문을 통합하고 원본 연결·답변 이력을 보존해 후속 단계에 반영합니다.
- `state_revision`, 단계 실행 lease·token과 입력 참조를 검사합니다. 비동기 이어 실행의 Run 작업 점유는 백엔드가 지원할 때 획득·연장하며, 미지원 저장소·이전 백엔드는 점유 없이 진행합니다. 오래된 결과나 화면의 입력으로 최신 상태를 덮어쓰지 않도록 합니다.
- 항목·범위·산정 조건이 바뀌면 영향을 받은 결과를 stale 처리하고 필요한 단계부터 다시 실행합니다.
- 총괄 실행은 단계별 상태를 백엔드에 저장합니다. 일반 분석·색인 결과 큐와 전달 방식이 다릅니다.
- 삭제·취소된 Run과 업무상 대기는 기술적 일시 실패와 구분합니다. lease 구현의 존재가 모든 장시간 실행·장애 조건의 검증을 뜻하지는 않습니다.

## 설정과 검증

업무 Supervisor에는 호환되는 백엔드와 `BACKEND_COORDINATION_ENABLED=true`가 필요합니다. `SUPERVISOR_CLARIFIER_ENABLED`, `SUPERVISOR_CLARIFICATION_GATE_ENABLED`, `CLARIFICATION_POLICY_V2_ENABLED`, `PROJECT_CONTEXT_ENABLED`는 별도 플래그입니다. 코드 기본값은 `false`이며 `.env.example`·실제 환경은 다를 수 있습니다.

역할별 모델은 [LLM factory](../llm/factory.py)에서 구성합니다. Agent 1·2·3, Supervisor, Gate·Writer·Search의 설정을 구분합니다. LangGraph는 [챗봇 Workflow](../agents/chat/workflow.py)에 사용하며 이 Run 상태 관리와 별개입니다.

```bash
# 저장소 루트에서 실행
python -m pytest tests/test_run_*.py tests/test_supervisor_*.py -q
```

- [Run 백엔드 계약](../../docs/orchestration/backend-api-contract.md) · [Supervisor 연동 계약](../../docs/orchestration/run-supervisor-integration-contract.md)
- [Clarifier 설계·평가 개요](../../docs/orchestration/clarifier-design-evaluation-overview.md)
- [Phase 2 보고서](../../docs/orchestration/clarifier-phase2-report.md) · [최종 회귀 보고서](../../docs/orchestration/clarifier-final-regression-report-20261217.md)
- [워커 동시성·재시도](../../docs/worker-concurrency.md) · [오류 진단](../../docs/error-diagnostics.md)

평가 보고서는 해당 실행의 모델·데이터·플래그·제외 범위를 기준으로 읽습니다. Fixture Replay·실제 모델 평가·백엔드 연결·배포 환경 확인을 구분합니다.

기준: **2026-12-21 dev**.

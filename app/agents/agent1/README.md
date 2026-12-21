# Agent 1 · 요청 구조화

고객 메일·요청 원문을 후속 분석이 사용할 항목과 확인 질문으로 정리합니다. LLM이 만든 초안에 애플리케이션이 식별자·원문 위치·공통 스키마를 적용합니다.

[루트 README](../../../README.md) · [문서 안내](../../../docs/README.md) · [오케스트레이션](../../orchestration/README.md)

## 입력에서 출력까지

```text
Agent1Input: 요청 원문·맥락
  → 설정에 따른 전송 보호
  → 구조화 LLM 초안(Agent1Draft)
  → Assembly: ID·원문 span·유형·의도 정규화
  → Agent1Output: 항목·질문·실행 메타데이터
```

| 처리 | 구현 |
| --- | --- |
| LLM 실행·최종 출력 연결 | [agent.py](agent.py) |
| 모델 초안 스키마 | [draft.py](draft.py) |
| 항목 ID·원문 근거·유형·의도 조립 | [assemble.py](assemble.py) |
| 프롬프트 선택·입력 구성 | [prompts.py](prompts.py) · [prompts/](prompts/) |
| 보호 입력·원문 인용 복원 지원 | [protection.py](protection.py) |
| 공통 입출력·범위 분석 대상 규칙 | [schema/schemas.py](../../../schema/schemas.py) |

## 설계와 제약

- `item_type`은 기능·일정·조건·선행 사항 등 대상 유형, `intent`는 변경·확인·견적·알림·일정 조율 등 의도입니다. 두 축을 구분합니다.
- 범위 분석 대상 여부는 공통 `is_scope_target` 규칙과 호출 경로를 확인합니다. 모든 문의를 추가 개발 요청으로 취급하지 않습니다.
- LLM 초안과 최종 공통 출력을 분리하고, 서버가 ID와 원문 span을 조립·검사합니다.
- 원문에서 추론한 항목은 `inferred`로 구분합니다. 구조화 결과 자체가 계약 범위 확정을 의미하지 않습니다.
- `AGENT1_LEGACY_ITEM_TYPES`는 기존 소비자의 출력 호환을 위한 옵션입니다. 현재 코드 기본은 `true`입니다.
- 코드 기본 프롬프트는 `a1-draft-v6`입니다. `AGENT1_PROMPT_VERSION`과 실행 환경에 따라 달라질 수 있습니다.
- Agent 1 보호 경로는 `DLP_AGENT1_ENABLED`와 프로젝트 정책을 따릅니다. 활성화에는 보호 서비스와 승인 설정이 필요합니다.

## 실행과 연결

[개별 API](../../api/agent1_routes.py)는 `POST /agent1/items`를 제공합니다. 업무 흐름에서는 [Run Supervisor](../../orchestration/run_supervisor.py)가 공통 Agent 1 구현을 호출하고 결과를 백엔드에 연결합니다. 개별 API의 결과와 PM 확정 항목은 별도입니다.

메일 분류는 별도 [mail_intent.py](../mail_intent.py)와 [내부 메일 API](../../api/internal_mail_routes.py)가 담당합니다. 이후 회신 사항과 초안은 [reply_draft.py](../../orchestration/reply_draft.py) 및 Agent 3 문서 흐름과 연결합니다.

## 검증·참고 자료

```bash
# 저장소 루트에서 실행
python -m pytest tests/test_agent1_*.py -q
```

- [프롬프트 v2/v3 비교](../../../docs/agent1/prompt-experiment-v2-v3.md): 당시 버전의 비교 기록이며 현재 v6 품질 점수가 아닙니다.
- [오케스트레이션 연동 계약](../../../docs/agent1/orchestration-integration-contract-v1.md)
- [기존 구현 현황](../../../docs/agent1/agent1-current-status.md): 초기 설명과 후속 추가가 함께 있어 현재 기본값은 소스를 우선 확인합니다.
- [평가 데이터 사용 원칙](../../../eval/dataset/EVALUATION.md): Fixture 재생과 실제 모델 평가는 구분합니다.

기준: **2026-12-21 dev**. 이 문서의 실행 명령은 검증 방법이며 최신 테스트 결과를 대신하지 않습니다.

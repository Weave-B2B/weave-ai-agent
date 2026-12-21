# Agent 3 · 영향 산정과 협의 초안

범위 검토 결과와 프로젝트 자료를 바탕으로 작업·활동별 공수를 제안하고, 백엔드 계산 도구로 금액·일정 검토를 연결합니다. 근거·가정·추가 정보 필요 상태를 보존하며 PM 수정·재산정·최종 검토와 협의 문서 생성을 지원합니다.

[루트 README](../../../README.md) · [문서 안내](../../../docs/README.md) · [오케스트레이션](../../orchestration/README.md)

## 처리 흐름

```text
요청 항목·범위 검토·단가표·WBS
  → 설정에 따라 Jira·GitHub 근거 조사
  → 작업·직군·등급·활동 시간 제안
  → 근거·공유 작업·공수 검증 및 계산 도구 호출
  → 잠정 산정 / 추가 정보 필요 / 산정 대상 없음
  → PM 수정·재산정·검토
  → 고객 협의 문서·메일 초안
```

## 핵심 코드

| 위치 | 내용 |
| --- | --- |
| [agent.py](agent.py) · [draft.py](draft.py) | LLM 산정 초안과 검증·재요청 |
| [activity_probe.py](activity_probe.py) | Jira·GitHub 조사 도구 선택·조회·근거 수집 |
| [activity_effort.py](activity_effort.py) | 활동 시간 합산·MD 변환·근거 분류·중복 활동 검사 |
| [wbs_evidence.py](wbs_evidence.py) · [effort_questions.py](effort_questions.py) | WBS 근거 구성, 미확정 직군·등급·공수 질문 |
| [guards.py](guards.py) · [contracts.py](contracts.py) | 공통 출력 검사, 잠정 산정·정보 필요 계약 |
| [orchestration.py](orchestration.py) | 잠정 산정·부분 재산정·재계산·문서·최종 검토 |
| [workflow.py](workflow.py) | 개별 Agent 3 메모리 세션, 수정·승인·초안 |
| [prompts.py](prompts.py) · [prompts/](prompts/) | 단가표·산정 방식에 따른 프롬프트 선택 |
| [backend_calc.py](../../tools/backend_calc.py) · [calc_cost.py](../../tools/calc_cost.py) · [calc_pricing.py](../../tools/calc_pricing.py) | 백엔드 공식 계산 연결 |

## 산정과 확정을 구분하는 규칙

- **공수는 모델의 추정, 금액은 서버 계산 결과**입니다. LLM이 만든 금액을 공식 견적으로 채택하지 않습니다.
- 백엔드의 등급·확장 직군 단가표는 활동별 시간 산정 `a3-wbs-v4` 경로를 사용합니다. 기본 직군의 다른 단가표는 설정된 프롬프트를 따르므로 모든 실행이 v4인 것은 아닙니다.
- 활동별 낙관·기준·비관 시간과 수량·근거를 제안하고 서버가 합산·MD 변환을 수행합니다. 실제 투입시간 대비 정확도는 별도 검증 대상입니다.
- Jira 투입시간은 필요한 이슈 상세를 조회해야 확인됩니다. GitHub PR은 변경 파일까지 읽은 자료를 코드 근거로 사용합니다. 기록이 없으면 가정·누락으로 구분합니다.
- 공유 작업의 중복·불일치와 제공되지 않은 근거 참조를 검사합니다. 근거가 부족하면 질문이나 `NEEDS_INPUT` 상태를 남깁니다.
- 공수 수정·정책·자료 변경은 재계산이나 재산정으로 연결합니다. 이전 결과와 승인 사실을 새 결과의 승인으로 재사용하지 않습니다.
- 고객 문서에는 검토한 사실·가격을 코드 템플릿으로 반영하고, 모델 문구의 숫자·확정 표현·내부 원가 노출을 검사합니다. 초안 생성은 실제 메일 발송이나 고객 합의가 아닙니다.

## 실행과 상태 경계

[개별 API](../../api/agent3_routes.py)의 `/agent3/impacts`는 메모리 기반 독립 Workflow입니다. `/agent3/orchestration/*`는 산정·문서 도구를 제공합니다. 서비스 Run의 영속 상태·질문·최종 결과는 [Run Supervisor](../../orchestration/run_supervisor.py)와 백엔드 계약으로 연결합니다.

개별 Agent 3 API는 `AGENT_MODE`와 관계없이 `LLM_PROVIDER`로 모델 클라이언트를 구성합니다. `AGENT_MODE=fixture`만으로 가상 실행되지 않으며, 오프라인 확인에는 `LLM_PROVIDER=fake`와 필요한 합성 응답·계산 설정을 준비해야 합니다. 백엔드 Run Supervisor는 PM 확정 전 예비 산정도 지원합니다.

`CALCULATION_MODE=fixture`는 합성 ID의 저장된 계산 예시 전용입니다. 실제 UUID 단가표는 백엔드 계산을 사용하며 정책·경비 확정 조건을 확인합니다. 실행 준비는 [공식 계산 명세](../../../docs/agent3/calc-v1-spec.md)를 따릅니다.

## 검증·상세 자료

```bash
# 저장소 루트에서 실행
python -m pytest tests/test_agent3_*.py -q
```

- [활동별 시간 산정과 조사](../../../docs/agent3/activity-effort.md)
- [공식 계산·확정 조건](../../../docs/agent3/calc-v1-spec.md) · [일정 계산](../../../docs/agent3/schedule-calculator.md)
- [워크북 업로드](../../../docs/agent3/impact-workbook-upload.md) · [공수 예시](../../../docs/agent3/effort-examples.md)
- [오케스트레이션 도구](../../../docs/agent3/orchestration-tools.md) · [연동 계약](../../../docs/agent3/orchestration-integration-contract-v1.md)
- [로컬 프로토타입](../../../docs/prototype/run.md) · [평가 원칙](../../../eval/dataset/EVALUATION.md)

상세 문서의 제안·초기 MVP·합성 예시와 현재 서비스 연결을 구분해 읽습니다. 단위·회귀 검사 통과를 공수 예측 정확도나 실제 견적 검증으로 해석하지 않습니다.

기준: **2026-12-21 dev**.

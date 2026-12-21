# Agent 2 · 계약 범위 판단

요청 항목에 대해 계약 기준선 안의 문서를 조사하고, 범위 판단과 원문 인용을 제안합니다. 모델이 조사 도구를 선택하고 서버가 근거 사용 범위와 인용 유효성을 검사합니다.

[루트 README](../../../README.md) · [문서 안내](../../../docs/README.md) · [오케스트레이션](../../orchestration/README.md)

## 처리 흐름

```text
Agent2Input: 요청 항목·기준선·맥락
  → 허용 문서 확인·변경합의서 문맥 사전 조회
  → 검색 / 절 읽기 / 동일 항목 조사 / 값 비교 반복
  → 범위 판단 초안
  → 기준선·읽은 근거·인용·판단 정합성 검사
  → Agent2Output: 항목별 판단·근거·질문
```

## 핵심 코드

| 위치 | 내용 |
| --- | --- |
| [tool_agent.py](tool_agent.py) | 다음 도구·최종 판단 선택, 단계 상한·묶음 읽기·복수 행동 |
| [agent.py](agent.py) | 공통 판단 실행·결과 조립, 비교용 고정 Workflow |
| [guards.py](guards.py) | 인용·범위 판단 검사 |
| [prompts.py](prompts.py) · [prompts/](prompts/) | 버전별 조사·판단 프롬프트 |
| [doc_tools.py](../../tools/doc_tools.py) | 기준선 문서 조회, 어휘·벡터 RRF 검색, 원문·인용 검증 |
| [doc_review.py](../../tools/doc_review.py) | 동일 항목 탐색과 값 비교 도구 |
| [financial_context.py](financial_context.py) · [payment_schedule.py](payment_schedule.py) | 금융정보와 지급 일정의 문맥 판별 |
| [outbound_text.py](../outbound_text.py) · [dlp_errors.py](dlp_errors.py) | 전송용 사본 보호와 전송 보류 진단 |
| [orchestrator_adapter.py](orchestrator_adapter.py) | 상위 오케스트레이터의 조회·재조사 연결 |

## 판단을 제어하는 규칙

- 도구는 해당 실행의 기준선 문서를 대상으로 동작합니다. LLM이 임의 기준선으로 검색 범위를 바꾸지 않습니다.
- 근거는 실제 읽은 절과 연결하고 인용문을 원문과 대조합니다. 유효한 근거가 없으면 `unclear`로 낮춥니다.
- 변경합의서가 기존 계약을 대체하는 조건과 범위 제외 조항을 함께 검토합니다.
- 현재 코드 기본은 `AGENT2_STYLE=agent`, 프롬프트 `a2-v7`, 묶음 읽기 상한 3, 복수 행동 활성입니다. `workflow` 경로는 비교용으로 유지합니다.
- 금융정보 보호는 계약 금액·지급 조건과 보호할 내부 보수 정보를 구분하는 검사를 포함합니다. 보호 기능 지원과 실제 환경에서의 활성화 여부는 별도입니다.
- Agent 2 제안과 PM 판단은 별도 데이터입니다. 분석 완료가 PM 승인이나 계약 확정을 뜻하지 않습니다.

## 실행·평가 자료

[개별 API](../../api/agent2_routes.py)는 `POST /agent2/assessments`를 제공합니다. 업무 Run에서는 입력 버전과 기준선에 맞춘 결과를 백엔드에 저장합니다.

```bash
# 저장소 루트에서 실행
python -m pytest tests/test_agent2_*.py tests/test_tools.py -q
```

| 자료 | 확인할 내용 |
| --- | --- |
| [Agent 2 프롬프트 비교](../../../eval/prompt_ab/a2/README.md) | 버전별 조건·판정·근거 평가 |
| [파서·청킹 채택 과정](../../../docs/indexing/parser-chunking-adoption.md) | 파싱 품질이 검색·판정·조항 인용에 미치는 영향 |
| [임베딩·검색 비교](../../../eval/embedding_compare/README.md) | 검색 순위와 최종 Agent 2 판단 지표의 차이·한계 |
| [문서 검토 평가](../../../eval/prompt_ab/doc_review/README.md) | 별도 문서 검토 에이전트의 실험 기록 |
| [연동 계약](../../../docs/agent2/orchestration-integration-contract-v1.md) | 상위 오케스트레이션과의 계약 |

기존 평가의 데이터·모델·프롬프트·실행일을 함께 확인합니다. 이 문서는 최신 모델 재평가나 서비스 리허설 결과를 추가하지 않습니다.

기준: **2026-12-21 dev**.

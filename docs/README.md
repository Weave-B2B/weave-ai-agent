# AI 문서 안내

현재 구현의 시작점은 [루트 README](../README.md)입니다. 이 문서는 기능별 코드 설명과 기존 설계·평가 기록을 연결합니다. 과거 제안·MVP·실험 문서의 완료 상태나 기본값을 현재 배포 상태로 해석하지 않습니다.

## 기능별 구현

| 영역 | 현재 구현 안내 | 상세 계약·설계 |
| --- | --- | --- |
| 요청 구조화 | [Agent 1](../app/agents/agent1/README.md) | [연동 계약](agent1/orchestration-integration-contract-v1.md) |
| 계약 범위 판단 | [Agent 2](../app/agents/agent2/README.md) | [연동 계약](agent2/orchestration-integration-contract-v1.md) |
| 공수·영향·협의 초안 | [Agent 3](../app/agents/agent3/README.md) | [활동별 시간 산정](agent3/activity-effort.md) · [공식 계산 명세](agent3/calc-v1-spec.md) |
| 질문·상태·재개 | [오케스트레이션](../app/orchestration/README.md) | [Run 계약](orchestration/backend-api-contract.md) · [Supervisor 계약](orchestration/run-supervisor-integration-contract.md) |
| PDF·청킹·RAG | [파서·청킹 채택 과정](indexing/parser-chunking-adoption.md) | [검색 코드](../app/tools/doc_tools.py) · [벡터 저장소](../app/kb/vector_store.py) |
| 수집 메일 | [의도 분류](mail-intent.md) | [회신 사항·초안 설계](orchestration/issue-mail-reply-todos.md) |
| 읽기 전용 질의응답 | [변경 요청 챗봇](change-request-chatbot.md) | [Chat Workflow](../app/agents/chat/workflow.py) |
| 공통 스키마 | [스키마 안내](../schema/README.md) | [데이터 딕셔너리](data_dictionary/README.md) |

## 기존 평가·회귀 자료

새 요약 수치를 만들지 않고 기존 기록으로 연결합니다. 원본의 조건·실행일·제한 사항을 함께 확인합니다.

| 자료 | 목적·읽을 때의 주의점 |
| --- | --- |
| [데이터셋 안내](../eval/dataset/README.md) · [평가 원칙](../eval/dataset/EVALUATION.md) | Fixture·합성 정답·실제 모델 평가의 구분 |
| [Agent 1 v2/v3 비교](agent1/prompt-experiment-v2-v3.md) | 당시 프롬프트 비교. 현재 v6 평가로 대체하지 않음 |
| [Agent 2 프롬프트 비교](../eval/prompt_ab/a2/README.md) | 버전별 데이터·판정·근거 지표 |
| [문서 검토 프롬프트 비교](../eval/prompt_ab/doc_review/README.md) | 별도 문서 검토 에이전트의 정확도·비용 조건 |
| [파서·청킹 채택 과정](indexing/parser-chunking-adoption.md) | 원문·구조·쪽·조항 보존과 후보 선정, 회귀·일반화 한계 |
| [임베딩·검색 비교](../eval/embedding_compare/README.md) | 검색 지표와 최종 Agent 2 판정의 차이. 세트·청크 버전·실행일 확인 |
| [Clarifier 설계·평가 개요](orchestration/clarifier-design-evaluation-overview.md) | 질문 정책과 단계별 평가의 전체 맥락 |
| [Clarifier Phase 1](orchestration/clarifier-phase1-report.md) · [Phase 2](orchestration/clarifier-phase2-report.md) | 각 단계의 범위·결과·미검증 항목 |
| [Blind 평가](orchestration/clarifier-blind-evaluation-report-20261217.md) | `formal=False`인 잠정 진단. 사람 정답 검수·정식 채점 미완료, 고정 상류 입력 사용 조건 확인 |
| [최종 회귀 보고서](orchestration/clarifier-final-regression-report-20261217.md) | 저장 응답·Fixture 회귀 및 백엔드 연결 검증. 신규 모델 품질 점수와 구분 |
| [Writer 파일럿](orchestration/clarifier-writer-pilot-report-20261218.md) | 질문 문구 개선·잔여 한계와 파일럿 범위 |
| [호출 한도·모델 선정 평가](orchestration/model-and-limit-selection-20261226.md) | 역할별 모델과 호출 한도 비교 결과. 소표본이며 배포 설정에는 반영하지 않음 |

Blind 평가 보고서는 저장소 내부 코드·문서만 상대 링크로 연결합니다. 저장소 외부의 검증 산출물은 파일명만 표시하며, 개인 로컬 경로는 포함하지 않습니다.

## 산정·연동 세부 자료

- [공식 계산 명세](agent3/calc-v1-spec.md), [일정 계산](agent3/schedule-calculator.md), [일정 샘플](agent3/schedule-sample.md)
- [공수 예시](agent3/effort-examples.md), [워크북 업로드](agent3/impact-workbook-upload.md), [오케스트레이션 도구](agent3/orchestration-tools.md)
- [Agent 3 연동 계약](agent3/orchestration-integration-contract-v1.md), [데이터 필드·런타임 매핑](data_dictionary/agent3/README.md)
- [DTO 통합 설계](orchestration/dto-integrated-design.md), [통합 요청 분석 계획](orchestration/integrated-request-analysis-plan.md)

시간·공수는 추정이며 금액은 백엔드 계산으로 처리합니다. 산정 예시·템플릿과 실제 고객 견적을 구분합니다. 설계·계획 문서는 채택 여부를 현재 코드와 대조합니다.

## 실행·관측·개발

| 자료 | 내용 |
| --- | --- |
| [설정 예시](../.env.example) · [설정 정의](../app/core/config.py) | 모델·백엔드·큐·벡터·보호 플래그 |
| [Infra README](https://github.com/Weave-B2B/weave-infra/blob/dev/README.md) | MSA 로컬 환경·배포 설정의 시작점 |
| [워커 동시성](worker-concurrency.md) | 전용 슬롯·재시도·종료·반영 시 주의점 |
| [실행 이벤트](observability-event-log.md) · [오류 진단](error-diagnostics.md) | 실행 ID별 진행·실패 추적 |
| [프로토타입 실행](prototype/run.md) · [준비 상태](prototype/readiness.md) | 로컬 화면·가상 응답·실제 모델·연결 모드의 차이 |
| [공유 개발 워크플로](dev-workflow/README.md) | 역할별 개발·QA 도구 사용 안내 |

비밀값·원문을 문서나 로그에 붙이지 않습니다. 외부 전송 보호 경로의 지원과 실제 활성화 상태는 [설정](../app/core/config.py), [전송 검사](../app/agents/outbound_text.py), 인프라 구성에서 확인합니다.

기준: **2026-12-21 dev**. 문서 링크는 구현·기존 기록을 찾기 위한 안내이며 새로운 평가나 배포 검증을 의미하지 않습니다.

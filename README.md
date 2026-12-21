# weave-ai-agent

**Ziper의 변경 요청을 구조화하고, 계약 근거와 추가 작업의 영향을 정리하는 AI 서버입니다.**

SI 프로젝트에서 메일로 들어온 요청이 계약에 포함되는지 확인하고, 추가 작업의 공수·비용을 설명할 수 있도록 돕습니다. 요청 원문, 계약 인용, 산정 근거와 확인할 질문을 연결하며, PM은 AI 제안을 검토해 범위와 후속 진행을 결정합니다.

[프로젝트 소개](https://github.com/Weave-B2B) · [서비스](https://zipercent.cloud) · [Frontend](https://github.com/Weave-B2B/weave-frontend) · [Backend MSA](https://github.com/Weave-B2B/weave-msa) · [Infra](https://github.com/Weave-B2B/weave-infra) · [문서 안내](docs/README.md)

## 문제와 처리 흐름

| 문제 | AI 서버의 처리 | 검토할 결과 |
| --- | --- | --- |
| 요청·문의·일정이 한 메일에 섞임 | Agent 1이 항목과 의도를 구조화 | 원문에 연결된 요청 항목 |
| 계약 포함 여부를 설명하기 어려움 | Agent 2가 기준선 문서를 검색하고 인용 검증 | 항목별 범위 제안과 근거 |
| 추가 공수와 견적의 근거가 부족함 | Agent 3가 작업·활동을 나누고 계산 도구 연결 | 공수 내역·가정·계산 결과·협의 초안 |
| 정보 부족이나 수정 후 흐름이 끊김 | Supervisor·Clarifier가 질문과 재실행 조정 | 질문·답변 이력·대기 및 재개 상태 |

```mermaid
flowchart LR
    INPUT[고객 요청·계약 기준선] --> A1[Agent 1: 요청 구조화]
    A1 --> A2[Agent 2: 계약 근거·범위 제안]
    A2 --> A3[Agent 3: 예비 공수·비용·협의 초안]
    A2 -. 범위 검토·수정 .-> PM[PM 검토]
    PM --> A3
    A3 --> REVIEW[최종 검토]
    A1 -. 정보 부족 .-> Q[Clarifier: 질문·답변]
    A2 -. 정보 부족 .-> Q
    A3 -. 정보 부족 .-> Q
    Q --> RESUME[영향 단계부터 재개]
    RESUME --> A1
    RESUME --> A2
    RESUME --> A3
```

위 그림은 백엔드 Run 기반 Supervisor의 주요 흐름입니다. PM 확정 전에도 예비 산정할 수 있으며, 입력·범위 판단·산정 가능 여부에 따라 질문, 보류, 재조사로 분기합니다. 초기 `/cases` Engine은 Agent 2 이후 PM 검토를 거쳐 Agent 3으로 진행합니다. **AI 결과, PM 판단, 최종 승인과 고객 합의는 각각 구분합니다.**

## 주요 구성

| 구성 | 구현 내용 | 상세 |
| --- | --- | --- |
| Agent 1 | 구조화 LLM 초안, 유형·의도 분류, 원문 span·ID 조립 | [요청 구조화](app/agents/agent1/README.md) |
| Agent 2 | 도구 선택형 계약 조사, 범위 제안, 기준선·인용 검증 | [계약 범위 판단](app/agents/agent2/README.md) |
| Agent 3 | 활동 기반 공수 추정, 단가·계산 API 연결, 재산정·협의 문서 | [영향 산정](app/agents/agent3/README.md) |
| 오케스트레이션 | Run 상태·개정 번호·실행 lease, 질문 통합·답변·재개 | [상태와 실행 조정](app/orchestration/README.md) |
| 문서 처리·RAG | PDF 구조 추출·청킹, 임베딩·pgvector, 어휘·벡터 RRF 검색 | [파서·청킹 채택 과정](docs/indexing/parser-chunking-adoption.md) |
| 문서 검토·등록 지원 | 문서 간 값 비교, 등록 판단, 기준선 추천 | [문서 검토 평가](eval/prompt_ab/doc_review/README.md) · [등록 API](app/api/internal_registration_routes.py) |
| 메일·챗봇 | 메일 의도 분류·회신 지원, 변경 요청별 읽기 전용 질의응답 | [메일 분류](docs/mail-intent.md) · [챗봇](docs/change-request-chatbot.md) |
| 비동기 작업·관측 | SQS worker, 색인·분석 전용 슬롯, 진행·오류 이벤트 | [워커](docs/worker-concurrency.md) · [실행 이벤트](docs/observability-event-log.md) |

## 문서를 근거로 사용하는 RAG

```text
PDF 원본 → Docling 구조 추출·품질 검사 → 필요한 페이지 보완 → 구조 청킹
        → 임베딩·pgvector 저장 → 기준선 내 어휘·벡터 검색 → RRF 순위 결합
        → 원문 문맥 조회 → 범위 제안 → 인용 검증
```

- [PDF 파서](app/indexing/pdf_r2.py)와 [구조 청커](app/indexing/b1_v3.py)는 문서·쪽·조항의 출처를 보존합니다.
- PDF 또는 임베딩 보호가 적용된 R2 색인은 보완할 페이지를 [로컬 OCR](app/indexing/local_ocr.py)로 읽습니다. 이 경로에는 Tesseract의 `kor+eng` 언어 데이터가 필요하며, 실패 시 외부 이미지 전사로 대체하지 않고 처리를 보류합니다.
- [검색 도구](app/tools/doc_tools.py)는 `RETRIEVAL_MODE`로 어휘·벡터·하이브리드를 선택합니다. 하이브리드는 RRF로 순위를 결합하며, 임베딩이 꺼져 있으면 어휘 검색을 사용합니다.
- [벡터 저장소](app/kb/vector_store.py)는 로컬 JSON과 pgvector를 지원합니다. 로컬 JSON은 모델·차원을 검사하고, pgvector는 모델·차원·정규화·입력 형식이 포함된 프로필을 검사합니다.
- Agent 2는 허용된 기준선과 실제로 읽은 절을 바탕으로 판단합니다. 유효한 인용 근거가 없으면 `unclear`로 낮춥니다.

## 시스템 연결과 책임

```mermaid
flowchart TB
    FE[Frontend] --> MSA[Backend MSA]
    MSA -->|분석·색인 요청| Q[SQS]
    Q --> W[AI worker]
    MSA -->|내부 API| API[AI API]
    API --> LOGIC[에이전트·오케스트레이션]
    W --> LOGIC
    LOGIC --> LLM[LLM·임베딩 공급자]
    LOGIC --> KB[문서·벡터 검색]
    LOGIC -->|Run 상태·결과·질문·공식 계산| MSA
    W -->|일반 분석·색인 결과| RQ[SQS 결과 큐]
    RQ --> MSA
```

업무 데이터·접근 권한·최종 승인·공식 금액 계산은 백엔드가 관리합니다. AI는 분석과 공수 제안, 도구 실행을 담당합니다. 일반 분석·색인은 결과 큐 또는 HTTP로 결과를 전달하고, 총괄 오케스트레이션은 진행 중 단계별 상태를 백엔드 Run에 저장합니다.

외부 전송 보호는 메일 분류와 Agent 1·2·3, PDF·임베딩 경로별 스위치로 제어합니다. 활성 경로에서는 승인·사전·NER·마스킹 사본 검사를 수행하며 실패 시 전송을 보류합니다. **코드 지원 범위와 실행 환경의 활성화 상태는 다릅니다.** 실제 값과 준비 조건은 [설정 원본](app/core/config.py), [외부 전송 검사](app/agents/outbound_text.py), [Infra 안내](https://github.com/Weave-B2B/weave-infra/blob/dev/k8s/overlays/dev/ai-agent/README.md)를 확인합니다.

## 팀 역할·기여

| 담당자 | 역할·기여 |
| --- | --- |
| **고수연** | Agent 1 요청 구조화, 메일 의도 분류·회신 초안, 오케스트레이션 초기 설계·DTO/Run 연결 |
| **선승규** | Agent 2 계약 범위 판단, 문서 검토·PDF 파서·청킹 개선, 임베딩·검색 방식 비교 평가 |
| **임기민** | Agent 3 공수 산정, Supervisor·Clarifier 고도화, AI 챗봇·개발 활동 연동·실행 상태 관리 |
| **최은기** | 외부 AI 전송 보호, 메일·분석·문서·임베딩 마스킹, Agent 2 금융정보 검사·인용 검증 보강 |

<details>
<summary>관련 코드·PR 근거</summary>

| 담당자 | 관련 코드 | 병합 PR |
| --- | --- | --- |
| 고수연 | [요청 구조화](app/agents/agent1/agent.py) · [메일 분류](app/agents/mail_intent.py) · [회신 초안](app/agents/agent3/orchestration.py) · [Run API](app/api/run_routes.py) | [#4](https://github.com/Weave-B2B/weave-ai-agent/pull/4) · [#41](https://github.com/Weave-B2B/weave-ai-agent/pull/41) · [#139](https://github.com/Weave-B2B/weave-ai-agent/pull/139) · [#234](https://github.com/Weave-B2B/weave-ai-agent/pull/234) |
| 선승규 | [범위 판단](app/agents/agent2/tool_agent.py) · [문서 검토](app/agents/doc_review/) · [PDF 파서](app/indexing/pdf_r2.py) · [검색 비교](eval/embedding_compare/) | [#143](https://github.com/Weave-B2B/weave-ai-agent/pull/143) · [#151](https://github.com/Weave-B2B/weave-ai-agent/pull/151) · [#161](https://github.com/Weave-B2B/weave-ai-agent/pull/161) · [#169](https://github.com/Weave-B2B/weave-ai-agent/pull/169) · [#175](https://github.com/Weave-B2B/weave-ai-agent/pull/175) |
| 임기민 | [활동별 공수 산정](app/agents/agent3/activity_effort.py) · [Clarifier](app/orchestration/clarification_gate.py) · [챗봇](app/agents/chat/workflow.py) · [개발 활동 조사](app/agents/agent3/activity_probe.py) · [진행 이벤트](app/orchestration/progress.py) | [#160](https://github.com/Weave-B2B/weave-ai-agent/pull/160) · [#171](https://github.com/Weave-B2B/weave-ai-agent/pull/171) · [#177](https://github.com/Weave-B2B/weave-ai-agent/pull/177) · [#199](https://github.com/Weave-B2B/weave-ai-agent/pull/199) · [#224](https://github.com/Weave-B2B/weave-ai-agent/pull/224) |
| 최은기 | [전송 검사](app/agents/outbound_text.py) · [메일 보호](app/agents/mail_dlp.py) · [금융정보 문맥 검사](app/agents/agent2/financial_context.py) · [인용 검증](app/agents/agent2/agent.py) | [#210](https://github.com/Weave-B2B/weave-ai-agent/pull/210) · [#222](https://github.com/Weave-B2B/weave-ai-agent/pull/222) · [#226](https://github.com/Weave-B2B/weave-ai-agent/pull/226) · [#246](https://github.com/Weave-B2B/weave-ai-agent/pull/246) |

</details>

## 기술 스택과 코드 위치

Python **3.11.9**, FastAPI, Pydantic v2, HTTPX, Docling, PostgreSQL·pgvector, S3·SQS를 사용합니다. LLM은 OpenAI·Bedrock·OpenAI 호환 서버·Ollama·Fake를 지원합니다. **LangGraph는 별도 챗봇 워크플로에 적용**하며, 변경 요청 Run은 자체 상태·실행 조정 로직을 사용합니다.

| 위치 | 내용 |
| --- | --- |
| [`app/api/`](app/api/) | 내부 분석·색인·메일·챗봇 API, Run·개별 에이전트 API |
| [`app/agents/`](app/agents/) | Agent 1·2·3, 문서 검토·메일·챗봇 |
| [`app/orchestration/`](app/orchestration/README.md) | Supervisor, Clarifier, 상태·답변·재실행 |
| [`app/indexing/`](app/indexing/) · [`app/kb/`](app/kb/) | PDF 처리, 기준선 문서·벡터 저장소 |
| [`app/tools/`](app/tools/) · [`app/integrations/`](app/integrations/) | 검색·계산·Jira·GitHub 조사 도구 |
| [`app/llm/`](app/llm/) · [`app/worker/`](app/worker/) | 모델 클라이언트, 비동기 작업 처리 |
| [`schema/`](schema/README.md) | 공통 입출력 계약 |
| [`docs/`](docs/README.md) · [`eval/`](eval/) · [`tests/`](tests/) | 설계·평가 기록, 평가 도구·데이터, 자동 검증 |
| [`prototype/`](prototype/) · [`data/`](data/) | 로컬 확인 화면과 합성 예시·산정 템플릿 |

## 설치와 실행

### API 단독 확인

저장소 루트에서 Python 환경을 준비합니다. 의존성은 [requirements.txt](requirements.txt), 컨테이너 구성은 [Dockerfile](Dockerfile)을 참고합니다.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

# 초기 /cases API의 Fixture 흐름 확인용 설정
AGENT_MODE=fixture LLM_PROVIDER=fake EMBED_PROVIDER=none KB_SOURCE=local \
  RESULT_TRANSPORT=http CALCULATION_MODE=fixture uvicorn app.main:app --reload
```

- [헬스 체크](http://127.0.0.1:8000/health) · [API 문서](http://127.0.0.1:8000/docs) · [OpenAPI](http://127.0.0.1:8000/openapi.json)
- Fixture는 저장된 예시 출력을 사용합니다. 위 명령은 실제 모델 품질, 백엔드 Run 연동이나 실제 견적을 검증하지 않습니다.
- `AGENT_MODE`는 공통 에이전트 구성과 개별 Agent 1·2 API에 적용됩니다. 개별 Agent 3 API는 `LLM_PROVIDER`를 따르고, 로컬 Supervisor·Run 화면은 선택한 GPT/Ollama 공급자를 사용합니다. `AGENT_MODE=fixture`만으로 모든 API가 가상 실행되는 것은 아닙니다.
- `.env`를 만들 때는 기존 파일을 보존하고 [예시](.env.example)에서 필요한 설정을 옮깁니다. 예시는 실제 LLM·SQS·백엔드 연결용이므로 키·서비스 주소를 준비해야 합니다. 프로세스 환경 변수가 `.env`보다 우선합니다.

### MSA와 함께 실행

팀 공통 로컬 환경은 [Infra README](https://github.com/Weave-B2B/weave-infra/blob/dev/README.md)와 [MSA 실행 안내](https://github.com/Weave-B2B/weave-infra/blob/dev/docs/msa-local-migration.md)를 따릅니다. 기존 MSA 환경의 시작 명령은 **weave-infra에서** `bash scripts/msa-local.sh start`입니다.

호스트에서 AI를 별도로 개발할 때는 연결된 DB·문서 저장소·큐·백엔드와 환경 변수를 준비한 뒤 API와 worker를 각각 실행합니다.

```bash
uvicorn app.main:app --reload
# 별도 터미널, 동일 소스·환경 설정
python -m app.worker
```

MSA 로컬 문서 저장소는 MinIO, 큐는 LocalStack을 사용합니다. 호스트와 Compose 내부의 주소가 다르므로 [.env.example](.env.example)의 초기 LocalStack S3 예시를 그대로 적용하지 말고 실행 환경에 맞춥니다. 프로토타입 화면은 [별도 실행 안내](docs/prototype/run.md)를 참고합니다.

### 주요 설정

| 설정 | 용도·확인 사항 |
| --- | --- |
| `AGENT_MODE` · `LLM_PROVIDER` · `LLM_MODEL` | 공통 에이전트 구성의 Fixture/LLM 실행과 공급자 선택. 코드 기본은 `fixture`/`fake`, `.env.example`은 실제 모델 실행 설정. 개별 Agent 3·로컬 프로토타입의 선택 방식은 위 안내 참조 |
| `AGENT1_MODEL` · `AGENT2_MODEL` · `AGENT3_MODEL` · `SUPERVISOR_MODEL` | 역할별 모델. 미지정 시 공통 모델 사용 |
| `CLARIFIER_GATE_MODEL` · `CLARIFIER_WRITER_MODEL` · `CLARIFIER_SEARCH_MODEL` | 질문 필요성 판단·문구·조사 역할 모델 |
| `BACKEND_PROJECT_BASE_URL` · `BACKEND_CHANGE_BASE_URL` · `BACKEND_INTERNAL_TOKEN` | 서비스별 내부 연결. 주소 미지정 시 `BACKEND_BASE_URL` 사용 |
| `BACKEND_COORDINATION_ENABLED` · `KB_SOURCE` | 백엔드 조율 계약 활성화, 샘플/백엔드 문서 선택 |
| `EMBED_PROVIDER` · `EMBED_MODEL` · `EMBED_DIM` · `VECTOR_STORE` · `VECTOR_DB_URL` | 임베딩 프로필과 벡터 저장소 |
| `RESULT_TRANSPORT` · `SQS_*` | HTTP/SQS 결과 전달과 큐 주소 |
| `WORKER_CONCURRENCY` · `WORKER_INDEX_CONCURRENCY` · `WORKER_ANALYSIS_CONCURRENCY` | 코드 기본 전체 4·색인 1·분석 3의 전용 슬롯 |
| `SUPERVISOR_CLARIFIER_ENABLED` · `SUPERVISOR_CLARIFICATION_GATE_ENABLED` · `CLARIFICATION_POLICY_V2_ENABLED` · `PROJECT_CONTEXT_ENABLED` | 질문 통합·정책·맥락 기능. 코드 기본은 비활성, 예시와 배포 설정은 별도 확인 |
| `WORK_ACTIVITY_SOURCE` · `GITHUB_ACTIVITY_SOURCE` | Jira·GitHub 근거 조회. 소스·권한·프로젝트 매핑 필요 |
| `CALCULATION_MODE` · `CALC_REQUIRE_CONFIRMED_POLICY` | 백엔드 공식 계산과 정책 확정 검사. Fixture는 합성 예시 전용 |
| `DLP_ENABLED` · `DLP_*_ENABLED` · `DLP_*_PROJECTS` | 메일 및 후속 경로별 보호 정책·승인 범위 |

전체 정의는 [Settings](app/core/config.py)와 [.env.example](.env.example)을 확인합니다. 키·토큰·실제 원문은 저장소에 넣지 않습니다.

## API 구분

| 용도 | 주요 경로 | 계약·구현 |
| --- | --- | --- |
| 백엔드 요청 수신 | `/internal/v1/analyses`, `/internal/v1/document-ingests`, `/internal/v1/orchestrations` | [분석](app/api/internal_analysis_routes.py) · [색인](app/api/internal_ingest_routes.py) |
| 업무 Run·총괄 실행 | `/api/v2/runs`, `/api/v2/runs/{run_id}/supervisor` | [Run 계약](docs/orchestration/backend-api-contract.md) · [Supervisor 계약](docs/orchestration/run-supervisor-integration-contract.md) |
| 메일·문서 등록·챗봇 | `/internal/v1/mail-intents`, `/internal/v1/document-registration-judgments`, `/internal/v1/baseline-recommendations`, `/internal/v1/chat/answer` | [API 소스](app/api/) |
| 개별 에이전트·로컬 확인 | `/agent1/items`, `/agent2/assessments`, `/agent3/impacts`, `/prototype/*`, `/cases/*` | [실행·저장 경계](app/orchestration/README.md#실행-경로와-저장-경계) |

내부 API는 백엔드 연동용입니다. 사용자 인증·프로젝트 권한을 처리하는 MSA를 통해 연결하며, 개별 에이전트·프로토타입 API를 사용자용 승인 API로 사용하지 않습니다. 정확한 요청·응답은 실행 중 `/docs`와 각 API 소스에서 확인합니다.

## 검증과 평가 자료

| 확인 대상 | 기존 자료 |
| --- | --- |
| 데이터셋·Fixture·채점 기준 | [평가 원칙](eval/dataset/EVALUATION.md) · [데이터셋](eval/dataset/README.md) |
| Agent 1 프롬프트 | [v2/v3 비교](docs/agent1/prompt-experiment-v2-v3.md) |
| Agent 2·문서 검토 프롬프트 | [Agent 2 비교](eval/prompt_ab/a2/README.md) · [문서 검토 비교](eval/prompt_ab/doc_review/README.md) |
| PDF·청킹·임베딩·검색 | [채택 과정과 한계](docs/indexing/parser-chunking-adoption.md) · [임베딩·검색 비교](eval/embedding_compare/README.md) |
| Clarifier 설계·평가·회귀 | [설계·평가 개요](docs/orchestration/clarifier-design-evaluation-overview.md) · [Phase 2 보고서](docs/orchestration/clarifier-phase2-report.md) · [최종 회귀 보고서](docs/orchestration/clarifier-final-regression-report-20261217.md) |

기능별 코드 검증은 변경 영역에 맞춰 실행합니다. 아래 명령은 실행 예시이며, 이 README에 최신 전체 테스트 통과를 보증하는 수치는 싣지 않습니다.

```bash
python -m pytest tests/test_agent1_*.py -q
python -m pytest tests/test_agent2_*.py tests/test_tools.py -q
python -m pytest tests/test_agent3_*.py -q
python -m pytest tests/test_run_*.py tests/test_supervisor_*.py -q
```

**Fixture·결정적 회귀, 실제 모델 평가, 백엔드 연결 시험과 배포 환경 검증은 서로 다릅니다.** 각 보고서의 데이터·모델·실행일·제외 범위를 함께 확인합니다. Agent 3 활동 시간은 모델 추정이며 실제 투입시간 대비 정확도는 별도 검증 대상입니다.

---

문서 기준: **2026-12-21 dev, `ff69763`**. 구현과 설정 파일을 기준으로 정리했으며, 실행 중인 서비스의 이미지·모델·유효 설정은 별도 확인이 필요합니다. 제품명은 Ziper, 저장소·코드의 기존 이름은 Weave를 사용합니다.

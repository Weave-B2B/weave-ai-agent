# Weave 변경 요청 전용 AI 챗봇 아키텍처 및 고도화 설계

## 1. 개요 및 설계 원칙

- **대상 범위**: Weave AI 작업 및 판단 화면(`subview=chat`)의 변경 요청별 읽기 전용(Read-only) AI 챗봇.
- **기존 파이프라인 독립성**: 기존 AI 분석 오케스트레이션(Supervisor 및 Agent 1·2·3, `analysis_run`, SQS 워커)은 수정하지 않으며, 신규 Chat Workflow에만 LangGraph(`StateGraph` + Conditional Edge)를 적용했다.
- **공통 모듈 재사용**:
  - `weave-ai-agent`: `app.llm.factory.build_llm`, `LlmClient.complete_structured`, `app.tools.doc_tools` (`search_docs`, `verify_quote`), `app.kb.loader` (`baselines`, `documents`, `sections`, `refresh_remote`), `app.api.internal_analysis_routes._require_token`
  - `weave-msa/change-service`: `ChangeRequestFacade`, `ScopeFacade`, `AiAnalysisFacade`, `EstimateFacade`, `OrchestrationFacade`, `ChangeProjectGateway`, `ChangeIdentityGateway`
  - `weave-frontend`: `AiChatView` 3단 레이아웃, `EvidencePreviewOverlay`, `api()` / `jsonBody()`

---

## 2. 최종 구현 아키텍처

```text
FE (AiChatView / useRequestChat)
  │  GET/POST /api/v1/projects/{projectId}/change-requests/{requestId}/chat/messages
  ▼
Gateway (nginx :8080, /internal/** 외부 차단)
  │
  ▼
change-service (ChatController → ChatService → ChatContextBuilder)
  │  - 프로젝트 접근 권한 및 CR 소속 검증
  │  - 비승인자 내부 원가/마진 마스킹
  │  - Flyway V16 (chat_thread, chat_message) 영속화 (SSOT)
  │  - 트랜잭션 밖에서 동기 HTTP 호출 (X-Internal-Token)
  ▼
weave-ai-agent (POST /internal/v1/chat/answer)
  │
  ▼
LangGraph Chat Workflow (app/agents/chat/workflow.py)
  ├─ prepare_context: 대화 이력 트리밍 + 분석/판단/견적 컨텍스트 포맷
  ├─ route_and_resolve: 질문 맥락 해석 + 라우팅(1회 구조화 LLM 호출)
  │    ├─ OUT_OF_SCOPE → handle_out_of_scope → END
  │    ├─ ANALYSIS_QA → generate_answer (RAG 미실행)
  │    └─ DOCUMENT_QA / COMBINED_QA → retrieve_documents (기존 Hybrid RAG + 프로젝트/기준선 격리) → generate_answer
  └─ verify_citations: verify_quote() 및 컨텍스트 ID 대조 검증 → END
```

---

## 3. DB 스키마 변경 (`V16__change_request_chat.sql`)

- `change.chat_thread`: 변경 요청별·사용자별 스레드 분리 (`UNIQUE (change_request_id, created_by)`).
- `change.chat_message`: 메시지 이력 및 인용(`JSONB`), 메타데이터(`JSONB`), `client_message_id` 기반 중복 전송 방지 (`UNIQUE (thread_id, client_message_id)`).

---

## 4. 후속 고도화 로드맵 (Phase 2 ~ 4 — 미구현 설계)

### Phase 2. Conversational Advanced RAG 고도화
- **Query Rewriting & Decomposition**: `route_and_resolve` 노드를 확장해 복합 질문을 하위 검색 질의로 분해하고, 검색 결과 충분성 평가 노드를 Conditional Edge로 추가한다.
- **Cross-Encoder Reranking & Context Compression**: Hybrid RRF 상위 후보(예: top 20)에 대해 Reranker를 적용한 뒤 답변 생성 노드에 압축 전달한다.
- **정량 평가 및 LLMOps**: Ragas 기반 Retrieval/Answer 평가셋 및 LLM-as-a-Judge 파이프라인, 프롬프트 버전 관리, SSE 스트리밍 응답(`text/event-stream`)을 도입한다.

### Phase 3. Knowledge Graph 및 GraphRAG
- `ChangeRequest → RequestItem → ScopeJudgment → ContractClause/DocumentChunk`, `RequestItem → WorkTask → EstimateLine` 도메인 관계를 모델링한다.
- 단순 SQL JOIN으로 해결 가능한 단일 CR 질의와 다중 홉 관계 추론이 필요한 질의를 구분하여, 실익이 검증된 영역에 한해 Neo4j / GraphRAG 연동을 검토한다.

### Phase 4. 실행형 AI 챗봇 확장
- Jira/GitHub 실시간 조사, 다중 CR/프로젝트 단위 검색, 공수 재산정 및 Agent/Supervisor 재실행 등 쓰기 작업은 별도 Tool Calling 및 Human-in-the-loop 승인 흐름 설계 후 도입한다.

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

## 4. 전체 개발 로드맵 (Phase 1 ~ Phase 5)

- **Phase 1**: Basic Conversational RAG 및 Zipper AI 답변 UX *(완료)*
- **Phase 2-1**: Jira Tool Integration 및 Multi-source Agentic Workflow *(완료)*
- **Phase 2-2**: GitHub Integration 및 공용 개발 활동 분석 Tool *(완료)*
- **Phase 3**: Conversational Advanced RAG (Reranking, Ragas 평가) 및 통합 성능 평가 *(예정)*
- **Phase 4**: Knowledge Graph / GraphRAG *(예정)*
- **Phase 5**: Historical Effort Estimation 및 Agent 3 공수 산정 고도화 *(예정)*

### Phase 2-1: Jira Tool Integration 및 Multi-source Agentic Workflow
- 기존 `WorkActivityTools` 4종(`search_jira_issues`, `get_jira_issue`, `get_epic_progress`, `list_project_components`)과 신규 Jira 조회 4종(`get_jira_worklogs`, `get_jira_changelog`, `get_related_issues`, `list_jira_issues`) 및 결정론적 계산 3종(`calculate_issue_effort`, `calculate_issue_progress`, `calculate_cycle_time`)을 연결한다.
- 고정 Route 대신 `required_sources`(`analysis`, `document`, `jira`) 기반 Multi-source Planner 및 Dynamic Tool Calling 루프(호출 예산·반복 상한 제어)를 적용한다.

### Phase 2-2: GitHub Integration 및 공용 개발 활동 분석 Tool
- `weave-msa`: GitHub App User-to-Server OAuth(`GithubIntegrationController`), 복수 저장소 매핑(`project_github_repository_mapping`), AI 내부 조회 API(`InternalGithubIntegrationController`), `ChatService` GitHub 권한 마스킹.
- `weave-ai-agent`: `BackendGithubSource`, `CompositeWorkActivitySource`, `activity_matching`, `effort_quality`, 공용 분석 Tool 8종(`activity_analytics`), Agent 3 `ActivityProbe`/Clarifier/Zipper AI `github` 소스 및 7종 시각화 연동.
- `weave-frontend`: 설정 화면 GitHub 연결 및 복수 저장소 매핑 UI, `ChatEvidenceCard` GitHub 출처 카드, `ChatPresentationCards` 7종 시각화.

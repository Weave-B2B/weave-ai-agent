"""Tests for LangGraph Multi-source Zipper AI Chat workflow and internal chat API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.agents.chat.schemas import ChatAnswerRequest, ChatAnalysisContext, ChatContextItem, ChatHistoryMessage
from app.agents.chat.workflow import run_chat_workflow
from app.kb import loader
from app.llm.fake import FakeLlm
from app.main import app


def _sample_context() -> ChatAnalysisContext:
    return ChatAnalysisContext(
        cr_number="CR-001",
        title="결제 수단 추가",
        original_text="기존 카드 결제 외에 간편결제 연동을 추가 요청합니다.",
        progress_status="IN_REVIEW",
        review_version_no=1,
        review_status="DRAFT",
        baseline_version_no=1,
        analysis_run_status="WAITING_PM_REVIEW",
        scope_analysis_status="COMPLETED",
        impact_analysis_status="COMPLETED",
        items=[
            ChatContextItem(
                request_item_id="11111111-1111-1111-1111-111111111111",
                item_type="FUNCTION",
                content="간편결제 API 연동",
                ai_scope_label="OUT_OF_SCOPE",
                ai_rationale="계약서에 없는 신규 결제 수단입니다.",
                ai_evidence_level="strong",
                pm_scope_status="OUT_OF_SCOPE",
                pm_judgment_reason="PM 확정: 추가 과업으로 진행",
            )
        ],
    )


def _register_test_kb(project_id: str, baseline_id: str) -> None:
    loader.clear_remote()
    loader.register_remote(
        {
            "baselines": {
                baseline_id: {
                    "project_id": project_id,
                    "as_of": "2026-01-01",
                    "document_ids": ["doc-ver-1"],
                    "failed_document_ids": [],
                }
            },
            "documents": [
                {
                    "doc_id": "doc-ver-1",
                    "project_id": project_id,
                    "doc_type": "contract",
                    "version": "doc-ver-1",
                    "version_no": 1,
                    "title": "표준 개발 계약서",
                }
            ],
            "sections": [
                {
                    "doc_id": "doc-ver-1",
                    "section_id": "sec-12",
                    "project_id": project_id,
                    "doc_type": "contract",
                    "doc_version": "doc-ver-1",
                    "heading": "제12조 예외 및 추가 변경",
                    "text": "결제 수단 추가 및 외부 PG 연동은 별도 변경 합의를 통해 유상 처리한다.",
                    "page": 4,
                    "line_start": 10,
                    "line_end": 12,
                    "chunk_id": "chunk-12",
                    "extraction_version": "r2",
                }
            ],
        },
        overwrite=True,
    )


def test_analysis_qa_skips_rag_and_jira(monkeypatch):
    called_search = False

    def fail_if_called(*args, **kwargs):
        nonlocal called_search
        called_search = True
        return []

    monkeypatch.setattr("app.agents.chat.nodes.retrieve_baseline_documents", fail_if_called)

    llm = FakeLlm(
        responses=[
            {
                "resolved_question": "간편결제 API 연동이 계약 범위 외로 판단된 이유는 무엇인가요?",
                "required_sources": ["analysis"],
                "intent": "scope_reason",
                "out_of_scope": False,
                "doc_queries": [],
                "doc_types": [],
                "initial_jira_tools": [],
            },
            {
                "answer": "항목 1(간편결제 API 연동)은 계약서에 없는 신규 결제 수단으로 AI가 범위 외로 판단했어요.",
                "has_sufficient_evidence": True,
                "document_citations": [],
                "context_citations": [
                    {
                        "source_type": "ANALYSIS",
                        "reference_id": "11111111-1111-1111-1111-111111111111",
                        "label": "항목 1 AI 범위판단",
                    }
                ],
                "jira_issue_keys": [],
                "requested_visualizations": [],
            },
        ]
    )
    req = ChatAnswerRequest(
        project_id="proj-1",
        change_request_id="cr-1",
        baseline_id="bl-1",
        question="왜 범위 외로 판단됐어?",
        analysis_context=_sample_context(),
    )
    res = run_chat_workflow(req, llm)
    assert res.route == "ANALYSIS_QA"
    assert res.used_analysis is True
    assert res.used_document_search is False
    assert res.used_jira is False
    assert called_search is False
    assert res.grounding_status == "GROUNDED"
    assert len(res.citations) == 1
    assert res.citations[0].source_type == "ANALYSIS"


def test_document_qa_runs_hybrid_rag_and_verifies_quote():
    _register_test_kb("proj-1", "bl-1")
    try:
        llm = FakeLlm(
            responses=[
                {
                    "resolved_question": "계약서에 결제 수단 추가 예외 조항이 있나요?",
                    "required_sources": ["document"],
                    "intent": "contract_clause",
                    "out_of_scope": False,
                    "doc_queries": ["결제 수단 추가", "변경 합의"],
                    "doc_types": ["contract"],
                    "initial_jira_tools": [],
                },
                {
                    "answer": "표준 개발 계약서 제12조에 따르면 결제 수단 추가 및 외부 PG 연동은 별도 변경 합의를 통해 유상 처리해요.",
                    "has_sufficient_evidence": True,
                    "document_citations": [
                        {
                            "doc_id": "doc-ver-1",
                            "section_id": "sec-12",
                            "quote": "결제 수단 추가 및 외부 PG 연동은 별도 변경 합의를 통해 유상 처리한다.",
                            "explanation": "새 결제 수단을 붙일 때는 별도 합의가 필요하다는 뜻이에요.",
                        },
                        {
                            "doc_id": "fake-doc",
                            "section_id": "sec-999",
                            "quote": "존재하지 않는 허위 조항",
                        },
                    ],
                    "context_citations": [],
                    "jira_issue_keys": [],
                    "requested_visualizations": [],
                },
            ]
        )
        req = ChatAnswerRequest(
            project_id="proj-1",
            change_request_id="cr-1",
            baseline_id="bl-1",
            question="그럼 예외 조항은 없어?",
            conversation_history=[
                ChatHistoryMessage(role="user", content="간편결제 항목은 범위 외인가요?"),
                ChatHistoryMessage(role="assistant", content="네, 범위 외로 판단되었습니다."),
            ],
            analysis_context=_sample_context(),
        )
        res = run_chat_workflow(req, llm)
        assert res.route == "DOCUMENT_QA"
        assert res.used_document_search is True
        assert res.grounding_status == "GROUNDED"
        assert len(res.citations) == 1
        assert res.citations[0].document_id == "doc-ver-1"
        assert res.citations[0].page_number == 4
        assert res.citations[0].verified is True
        assert res.citations[0].explanation == "새 결제 수단을 붙일 때는 별도 합의가 필요하다는 뜻이에요."
    finally:
        loader.clear_remote()


def test_blocks_cross_project_baseline_search():
    _register_test_kb("proj-other", "bl-other")
    try:
        llm = FakeLlm(
            responses=[
                {
                    "resolved_question": "계약서 내용을 찾아줘",
                    "required_sources": ["document"],
                    "intent": "contract_clause",
                    "out_of_scope": False,
                    "doc_queries": ["결제 수단"],
                    "doc_types": [],
                    "initial_jira_tools": [],
                },
                {
                    "answer": "현재 프로젝트에 속한 기준선 문서를 찾을 수 없어 확인할 수 없어요.",
                    "has_sufficient_evidence": False,
                    "document_citations": [
                        {
                            "doc_id": "doc-ver-1",
                            "section_id": "sec-12",
                            "quote": "결제 수단 추가 및 외부 PG 연동은 별도 변경 합의를 통해 유상 처리한다.",
                        }
                    ],
                    "context_citations": [],
                    "jira_issue_keys": [],
                    "requested_visualizations": [],
                },
            ]
        )
        req = ChatAnswerRequest(
            project_id="proj-1",
            change_request_id="cr-1",
            baseline_id="bl-other",
            question="계약서 찾아줘",
            analysis_context=_sample_context(),
        )
        res = run_chat_workflow(req, llm)
        assert res.citations == []
        assert res.grounding_status == "INSUFFICIENT_EVIDENCE"
    finally:
        loader.clear_remote()


def test_out_of_scope_skips_second_llm_call():
    llm = FakeLlm(
        responses=[
            {
                "resolved_question": "오늘 서울 날씨 알려줘",
                "required_sources": [],
                "intent": "out_of_scope",
                "out_of_scope": True,
                "doc_queries": [],
                "doc_types": [],
                "initial_jira_tools": [],
            }
        ]
    )
    req = ChatAnswerRequest(
        project_id="proj-1",
        change_request_id="cr-1",
        question="오늘 서울 날씨 알려줘",
        analysis_context=_sample_context(),
    )
    res = run_chat_workflow(req, llm)
    assert res.route == "OUT_OF_SCOPE"
    assert res.grounding_status == "OUT_OF_SCOPE"
    assert res.citations == []
    assert res.used_analysis is False
    assert res.used_document_search is False
    assert res.used_jira is False


def test_internal_chat_endpoint_requires_token_and_returns_response(monkeypatch):
    from app.api import internal_chat_routes
    from app.core.config import settings

    monkeypatch.setattr(settings, "backend_internal_token", "secret-token")
    internal_chat_routes.get_chat_llm.cache_clear()

    fake_llm = FakeLlm(
        responses=[
            {
                "resolved_question": "분석 상태가 어떻게 되나요?",
                "required_sources": ["analysis"],
                "intent": "status",
                "out_of_scope": False,
                "doc_queries": [],
                "doc_types": [],
                "initial_jira_tools": [],
            },
            {
                "answer": "현재 범위 분석은 아직 완료되지 않았어요.",
                "has_sufficient_evidence": True,
                "document_citations": [],
                "context_citations": [],
                "jira_issue_keys": [],
                "requested_visualizations": [],
            },
        ]
    )
    monkeypatch.setattr(internal_chat_routes, "get_chat_llm", lambda: fake_llm)

    client = TestClient(app)
    payload = {
        "projectId": "proj-1",
        "changeRequestId": "cr-1",
        "actorMemberId": "member-1",
        "question": "분석 상태 알려줘",
        "analysisContext": {"crNumber": "CR-001", "scopeAnalysisStatus": "RUNNING"},
    }

    unauth = client.post("/internal/v1/chat/answer", json=payload)
    assert unauth.status_code == 401

    ok = client.post(
        "/internal/v1/chat/answer",
        json=payload,
        headers={"X-Internal-Token": "secret-token"},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["route"] == "ANALYSIS_QA"
    assert "완료되지 않았어요" in body["answer"]


def test_document_qa_rejects_unverified_claim_even_if_llm_claims_sufficient():
    _register_test_kb("proj-1", "bl-1")
    try:
        llm = FakeLlm(
            responses=[
                {
                    "resolved_question": "계약서에 환불 규정이 있어?",
                    "required_sources": ["document"],
                    "intent": "contract_clause",
                    "out_of_scope": False,
                    "doc_queries": ["환불 규정"],
                    "doc_types": ["contract"],
                    "initial_jira_tools": [],
                },
                {
                    "answer": "계약서 제99조에 따라 전액 환불됩니다.",
                    "has_sufficient_evidence": True,
                    "document_citations": [
                        {
                            "doc_id": "doc-ver-1",
                            "section_id": "sec-12",
                            "quote": "계약서에 존재하지 않는 허위 환불 문구",
                        }
                    ],
                    "context_citations": [],
                    "jira_issue_keys": [],
                    "requested_visualizations": [],
                },
            ]
        )
        req = ChatAnswerRequest(
            project_id="proj-1",
            change_request_id="cr-1",
            baseline_id="bl-1",
            question="환불 규정 있어?",
            analysis_context=_sample_context(),
        )
        res = run_chat_workflow(req, llm)
        assert res.grounding_status == "INSUFFICIENT_EVIDENCE"
        assert res.citations == []
        assert "찾지 못했어요" in res.answer
        assert "제99조" not in res.answer
    finally:
        loader.clear_remote()


def test_combined_qa_blocks_unverified_contract_claim_when_no_doc_verified():
    _register_test_kb("proj-1", "bl-1")
    try:
        llm = FakeLlm(
            responses=[
                {
                    "resolved_question": "기존 판단과 계약서 예외 조항을 같이 알려줘",
                    "required_sources": ["analysis", "document"],
                    "intent": "scope_and_contract",
                    "out_of_scope": False,
                    "doc_queries": ["예외 조항"],
                    "doc_types": ["contract"],
                    "initial_jira_tools": [],
                },
                {
                    "answer": "기존 판단은 범위 외이고, 계약서 제50조에 무조건 무료 개발 예외가 있습니다.",
                    "has_sufficient_evidence": True,
                    "document_citations": [
                        {
                            "doc_id": "doc-ver-1",
                            "section_id": "sec-12",
                            "quote": "무조건 무료 개발한다.",
                        }
                    ],
                    "context_citations": [
                        {
                            "source_type": "ANALYSIS",
                            "reference_id": "11111111-1111-1111-1111-111111111111",
                            "label": "항목 1 AI 범위판단",
                        }
                    ],
                    "jira_issue_keys": [],
                    "requested_visualizations": [],
                },
            ]
        )
        req = ChatAnswerRequest(
            project_id="proj-1",
            change_request_id="cr-1",
            baseline_id="bl-1",
            question="기존 판단과 계약서 예외 조항 같이 알려줘",
            analysis_context=_sample_context(),
        )
        res = run_chat_workflow(req, llm)
        assert res.grounding_status == "INSUFFICIENT_EVIDENCE"
        assert "제50조" not in res.answer
        assert "원문으로 검증된 조항을 찾지 못했어요" in res.answer
        assert len(res.citations) == 1
        assert res.citations[0].source_type == "ANALYSIS"
    finally:
        loader.clear_remote()


def test_retriever_does_not_use_stale_cache_when_backend_refresh_fails(monkeypatch):
    from app.agents.chat.retriever import retrieve_baseline_documents
    from app.core.config import settings

    bl_uuid = "22222222-2222-2222-2222-222222222222"
    _register_test_kb("proj-1", bl_uuid)
    try:
        monkeypatch.setattr(settings, "kb_source", "backend")
        monkeypatch.setattr("app.agents.chat.retriever.refresh_remote", lambda _: False)
        docs, warning = retrieve_baseline_documents(
            project_id="proj-1",
            baseline_id=bl_uuid,
            queries=["결제"],
        )
        assert docs == []
        assert warning is not None
        assert "중단" in warning
    finally:
        loader.clear_remote()

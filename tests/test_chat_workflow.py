"""Tests for LangGraph Change Request Chat workflow and internal chat API."""

from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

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


def test_analysis_qa_skips_rag_and_cites_context(monkeypatch):
    called_search = False

    def fail_if_called(*args, **kwargs):
        nonlocal called_search
        called_search = True
        return []

    monkeypatch.setattr("app.agents.chat.retriever.search_docs", fail_if_called)

    llm = FakeLlm(
        responses=[
            {
                "resolved_question": "간편결제 API 연동이 계약 범위 외로 판단된 이유는 무엇인가요?",
                "route": "ANALYSIS_QA",
                "search_queries": [],
                "doc_types": [],
            },
            {
                "answer": "항목 1(간편결제 API 연동)은 계약서에 없는 신규 결제 수단으로 AI가 OUT_OF_SCOPE로 판단했고 PM도 동일하게 확정했습니다.",
                "has_sufficient_evidence": True,
                "document_citations": [],
                "context_citations": [
                    {
                        "source_type": "ANALYSIS",
                        "reference_id": "11111111-1111-1111-1111-111111111111",
                        "label": "항목 1 AI 범위판단",
                    }
                ],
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
                    "route": "DOCUMENT_QA",
                    "search_queries": ["결제 수단 추가", "변경 합의"],
                    "doc_types": ["contract"],
                },
                {
                    "answer": "표준 개발 계약서 제12조에 따르면 결제 수단 추가 및 외부 PG 연동은 별도 변경 합의를 통해 유상 처리합니다.",
                    "has_sufficient_evidence": True,
                    "document_citations": [
                        {
                            "doc_id": "doc-ver-1",
                            "section_id": "sec-12",
                            "quote": "결제 수단 추가 및 외부 PG 연동은 별도 변경 합의를 통해 유상 처리한다.",
                        },
                        {
                            "doc_id": "fake-doc",
                            "section_id": "sec-999",
                            "quote": "존재하지 않는 허위 조항",
                        },
                    ],
                    "context_citations": [],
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
    finally:
        loader.clear_remote()


def test_blocks_cross_project_baseline_search():
    _register_test_kb("proj-other", "bl-other")
    try:
        llm = FakeLlm(
            responses=[
                {
                    "resolved_question": "계약서 내용을 찾아줘",
                    "route": "DOCUMENT_QA",
                    "search_queries": ["결제 수단"],
                    "doc_types": [],
                },
                {
                    "answer": "현재 프로젝트에 속한 기준선 문서를 찾을 수 없어 확인할 수 없습니다.",
                    "has_sufficient_evidence": False,
                    "document_citations": [
                        {
                            "doc_id": "doc-ver-1",
                            "section_id": "sec-12",
                            "quote": "결제 수단 추가 및 외부 PG 연동은 별도 변경 합의를 통해 유상 처리한다.",
                        }
                    ],
                    "context_citations": [],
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
                "route": "OUT_OF_SCOPE",
                "search_queries": [],
                "doc_types": [],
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


def test_internal_chat_endpoint_requires_token_and_returns_response(monkeypatch):
    from app.api import internal_chat_routes
    from app.core.config import settings

    monkeypatch.setattr(settings, "backend_internal_token", "secret-token")
    internal_chat_routes.get_chat_llm.cache_clear()

    fake_llm = FakeLlm(
        responses=[
            {
                "resolved_question": "분석 상태가 어떻게 되나요?",
                "route": "ANALYSIS_QA",
                "search_queries": [],
                "doc_types": [],
            },
            {
                "answer": "현재 범위 분석은 아직 완료되지 않았습니다.",
                "has_sufficient_evidence": True,
                "document_citations": [],
                "context_citations": [],
            },
        ]
    )
    monkeypatch.setattr(internal_chat_routes, "get_chat_llm", lambda: fake_llm)

    client = TestClient(app)
    payload = {
        "projectId": "proj-1",
        "changeRequestId": "cr-1",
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
    assert "완료되지 않았습니다" in body["answer"]


def test_document_qa_rejects_unverified_claim_even_if_llm_claims_sufficient():
    _register_test_kb("proj-1", "bl-1")
    try:
        llm = FakeLlm(
            responses=[
                {
                    "resolved_question": "계약서에 환불 규정이 있어?",
                    "route": "DOCUMENT_QA",
                    "search_queries": ["환불 규정"],
                    "doc_types": ["contract"],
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


def test_backend_kb_separates_document_id_and_document_version_id():
    from app.kb.backend_kb import to_kb

    kb = to_kb(
        {
            "baselineId": "bl-uuid-1",
            "projectId": "proj-1",
            "baselineVersionNo": 5,
            "baselineEffectiveDate": "2026-01-01",
            "documents": [
                {
                    "documentId": "doc-master-uuid-1",
                    "documentVersionId": "doc-ver-uuid-2",
                    "documentTitle": "표준 계약서",
                    "documentType": "CONTRACT",
                    "documentVersionNo": 2,
                    "approvalStatus": "APPROVED",
                    "judgmentRole": "BASELINE",
                    "extractionStatus": "COMPLETED",
                    "extractionVersion": "r2",
                }
            ],
            "chunks": [
                {
                    "documentChunkId": "chunk-uuid-1",
                    "documentVersionId": "doc-ver-uuid-2",
                    "sectionId": "C-08",
                    "heading": "제8조",
                    "chunkText": "신규 요구는 변경 절차로 접수한다.",
                    "pageStart": 3,
                    "lineStart": 1,
                    "lineEnd": 2,
                    "extractionVersion": "r2",
                }
            ],
        }
    )
    loader.clear_remote()
    loader.register_remote(kb, overwrite=True)
    try:
        llm = FakeLlm(
            responses=[
                {
                    "resolved_question": "변경 절차가 어떻게 되나요?",
                    "route": "DOCUMENT_QA",
                    "search_queries": ["변경 절차"],
                    "doc_types": [],
                },
                {
                    "answer": "제8조에 따라 변경 절차로 접수합니다.",
                    "has_sufficient_evidence": True,
                    "document_citations": [
                        {
                            "doc_id": "doc-ver-uuid-2",
                            "section_id": "C-08",
                            "quote": "신규 요구는 변경 절차로 접수한다.",
                            "explanation": "새로운 기능 요청은 정식 변경 절차를 거쳐야 한다는 뜻이에요.",
                        }
                    ],
                    "context_citations": [],
                },
            ]
        )
        req = ChatAnswerRequest(
            project_id="proj-1",
            change_request_id="cr-1",
            baseline_id="bl-uuid-1",
            question="변경 절차 알려줘",
            analysis_context=_sample_context(),
        )
        res = run_chat_workflow(req, llm)
        assert res.grounding_status == "GROUNDED"
        assert len(res.citations) == 1
        assert res.citations[0].document_id == "doc-master-uuid-1"
        assert res.citations[0].document_version_id == "doc-ver-uuid-2"
        assert res.citations[0].baseline_version_no == 5
        assert res.citations[0].explanation == "새로운 기능 요청은 정식 변경 절차를 거쳐야 한다는 뜻이에요."
    finally:
        loader.clear_remote()

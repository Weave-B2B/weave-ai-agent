"""LangGraph state definition for the Change Request Chat workflow."""

from __future__ import annotations

from typing import Any, Optional, TypedDict

from app.agents.chat.schemas import (
    ChatAnalysisContext,
    ChatCitation,
    ChatRoute,
    DocumentCitationDraft,
    ContextCitationDraft,
    GroundingStatus,
)


class ChatState(TypedDict, total=False):
    # Verified server-side identifiers (never mutated by LLM)
    project_id: str
    change_request_id: str
    review_version_id: Optional[str]
    baseline_id: Optional[str]

    # Inputs
    question: str
    conversation_history: list[dict[str, str]]
    analysis_context: ChatAnalysisContext

    # Prepared context
    history_text: str
    context_text: str

    # Routing & query resolution
    resolved_question: str
    route: ChatRoute
    search_queries: list[str]
    doc_types: list[str]

    # Retrieval
    retrieved_documents: list[dict[str, Any]]
    retrieval_warning: Optional[str]

    # Generation & verification
    answer: str
    has_sufficient_evidence: bool
    draft_document_citations: list[DocumentCitationDraft]
    draft_context_citations: list[ContextCitationDraft]
    citations: list[ChatCitation]
    used_analysis: bool
    used_document_search: bool
    grounding_status: GroundingStatus

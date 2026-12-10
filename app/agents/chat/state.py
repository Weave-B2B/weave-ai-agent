"""LangGraph state definition for the Multi-source Zipper AI Chatbot."""

from __future__ import annotations

from typing import Any, Optional, TypedDict

from app.agents.chat.schemas import (
    ChatAnalysisContext,
    ChatCitation,
    ChatPresentation,
    ChatRoute,
    ContextCitationDraft,
    DataSourceKind,
    DocumentCitationDraft,
    GroundingStatus,
    JiraToolCall,
    PresentationType,
)


class ChatState(TypedDict, total=False):
    # Verified server-side identifiers (never mutated by LLM)
    project_id: str
    change_request_id: str
    review_version_id: Optional[str]
    baseline_id: Optional[str]
    actor_member_id: Optional[str]

    # Inputs
    question: str
    conversation_history: list[dict[str, str]]
    analysis_context: ChatAnalysisContext

    # Prepared context
    history_text: str
    context_text: str

    # Multi-source query planning
    resolved_question: str
    required_sources: list[DataSourceKind]
    intent: str
    out_of_scope: bool
    route: ChatRoute
    search_queries: list[str]
    doc_types: list[str]
    initial_jira_tools: list[JiraToolCall]

    # Document retrieval
    retrieved_documents: list[dict[str, Any]]
    retrieval_warning: Optional[str]

    # Jira execution & deterministic calculations
    jira_issues: list[dict[str, Any]]
    jira_worklogs: list[dict[str, Any]]
    jira_changelogs: list[dict[str, Any]]
    jira_related: list[dict[str, Any]]
    jira_calc_results: dict[str, Any]
    jira_tool_logs: list[dict[str, Any]]
    jira_unavailable_reason: Optional[str]
    jira_status: str
    jira_partial_failures: list[dict[str, Any]]
    jira_truncated: bool

    # Generation & verification
    answer: str
    has_sufficient_evidence: bool
    draft_document_citations: list[DocumentCitationDraft]
    draft_context_citations: list[ContextCitationDraft]
    draft_jira_issue_keys: list[str]
    requested_visualizations: list[PresentationType]
    citations: list[ChatCitation]
    presentation: list[ChatPresentation]
    used_analysis: bool
    used_document_search: bool
    used_jira: bool
    grounding_status: GroundingStatus

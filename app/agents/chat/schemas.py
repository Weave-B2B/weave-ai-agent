"""Pydantic request, response, and strict LLM structured output schemas for Chat."""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class _CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


class _StrictLlmOut(BaseModel):
    """Strict structured output model (additionalProperties=false) for LLM providers."""
    model_config = ConfigDict(extra="forbid")


class ChatHistoryMessage(_CamelModel):
    role: Literal["user", "assistant"]
    content: str


class ChatContextEvidence(_CamelModel):
    doc_id: Optional[str] = None
    document_title: Optional[str] = None
    document_version_no: Optional[int] = None
    page: Optional[int] = None
    section_id: Optional[str] = None
    chunk_id: Optional[str] = None
    quote: Optional[str] = None
    verified: Optional[bool] = None


class ChatContextItem(_CamelModel):
    request_item_id: str
    item_type: Optional[str] = None
    content: str
    change_kind: Optional[str] = None
    ai_scope_label: Optional[str] = None
    ai_rationale: Optional[str] = None
    ai_evidence_level: Optional[str] = None
    ai_missing_info: list[str] = Field(default_factory=list)
    ai_uncertainties: list[str] = Field(default_factory=list)
    ai_approved_change_ref: Optional[str] = None
    ai_evidences: list[ChatContextEvidence] = Field(default_factory=list)
    pm_scope_status: Optional[str] = None
    pm_judgment_reason: Optional[str] = None


class ChatContextEstimateLine(_CamelModel):
    estimate_line_id: Optional[str] = None
    request_item_id: Optional[str] = None
    job_role_code: Optional[str] = None
    task: Optional[str] = None
    estimated_md: Optional[float] = None
    billable: Optional[bool] = None
    assumptions: Optional[str] = None
    estimate_status: Optional[str] = None


class ChatContextEstimate(_CamelModel):
    total_md: Optional[float] = None
    md_by_role: dict[str, float] = Field(default_factory=dict)
    currency: Optional[str] = None
    total_cost: Optional[float] = None
    total_price: Optional[float] = None
    margin: Optional[float] = None
    supply_amount: Optional[float] = None
    vat_amount: Optional[float] = None
    total_with_vat: Optional[float] = None
    estimation_basis_notes: Optional[str] = None
    lines: list[ChatContextEstimateLine] = Field(default_factory=list)


class ChatAnalysisContext(_CamelModel):
    cr_number: Optional[str] = None
    title: Optional[str] = None
    original_text: Optional[str] = None
    progress_status: Optional[str] = None
    review_version_no: Optional[int] = None
    review_status: Optional[str] = None
    baseline_version_no: Optional[int] = None
    analysis_run_status: Optional[str] = None
    decomposition_status: Optional[str] = None
    scope_analysis_status: Optional[str] = None
    impact_analysis_status: Optional[str] = None
    items: list[ChatContextItem] = Field(default_factory=list)
    estimate: Optional[ChatContextEstimate] = None


class ChatAnswerRequest(_CamelModel):
    project_id: str
    change_request_id: str
    review_version_id: Optional[str] = None
    baseline_id: Optional[str] = None
    actor_member_id: Optional[str] = None
    question: str = Field(min_length=1, max_length=4000)
    conversation_history: list[ChatHistoryMessage] = Field(default_factory=list)
    analysis_context: ChatAnalysisContext = Field(default_factory=ChatAnalysisContext)


CitationSourceType = Literal[
    "DOCUMENT",
    "ANALYSIS",
    "ESTIMATE",
    "JUDGMENT",
    "JIRA_ISSUE",
    "JIRA_WORKLOG",
    "JIRA_CHANGELOG",
    "GITHUB_PR",
    "GITHUB_COMMIT",
    "GITHUB_REVIEW",
    "GITHUB_FILE",
    "CALCULATION",
]


class ChatCitation(_CamelModel):
    source_type: CitationSourceType
    document_id: Optional[str] = None
    document_title: Optional[str] = None
    document_version_id: Optional[str] = None
    document_version_no: Optional[int] = None
    baseline_version_no: Optional[int] = None
    page_number: Optional[int] = None
    section_id: Optional[str] = None
    document_chunk_id: Optional[str] = None
    quote: Optional[str] = None
    explanation: Optional[str] = None
    verified: Optional[bool] = None
    reference_id: Optional[str] = None
    label: Optional[str] = None
    url: Optional[str] = None
    status: Optional[str] = None
    assignee: Optional[str] = None
    updated_at: Optional[str] = None
    issue_type: Optional[str] = None
    repo: Optional[str] = None
    repository_id: Optional[int] = None
    merged_at: Optional[str] = None
    issue_keys: list[str] = Field(default_factory=list)


PresentationType = Literal[
    "issue_progress",
    "issue_table",
    "effort_summary",
    "effort_breakdown",
    "issue_timeline",
    "github_activity_summary",
    "github_pr_table",
    "github_pr_progress",
    "github_commit_timeline",
    "github_change_footprint",
    "github_contributor_activity",
    "combined_feature_activity",
]


class ChatPresentation(_CamelModel):
    type: PresentationType
    data: dict[str, Any] = Field(default_factory=dict)


ChatRoute = Literal["ANALYSIS_QA", "DOCUMENT_QA", "COMBINED_QA", "JIRA_QA", "GITHUB_QA", "OUT_OF_SCOPE"]
GroundingStatus = Literal["GROUNDED", "INSUFFICIENT_EVIDENCE", "OUT_OF_SCOPE"]
DataSourceKind = Literal["analysis", "document", "jira", "github"]


class ChatAnswerResponse(_CamelModel):
    answer: str
    route: ChatRoute
    resolved_question: str
    citations: list[ChatCitation] = Field(default_factory=list)
    presentation: list[ChatPresentation] = Field(default_factory=list)
    required_sources: list[str] = Field(default_factory=list)
    used_analysis: bool = False
    used_document_search: bool = False
    used_jira: bool = False
    used_github: bool = False
    grounding_status: GroundingStatus = "GROUNDED"


# ---- Internal LLM Structured Outputs ----

JiraToolName = Literal[
    "search_jira_issues",
    "get_jira_issue",
    "get_epic_progress",
    "list_project_components",
    "get_jira_worklogs",
    "get_jira_changelog",
    "get_related_issues",
    "list_jira_issues",
    "calculate_issue_effort",
    "calculate_issue_progress",
    "calculate_cycle_time",
]


class JiraToolArgs(_StrictLlmOut):
    query: Optional[str] = None
    key: Optional[str] = None
    epic_key: Optional[str] = None
    status_category: Optional[Literal["todo", "in_progress", "done"]] = None
    assignee: Optional[str] = None
    component: Optional[str] = None
    issue_type: Optional[str] = None
    updated_since: Optional[str] = None
    created_since: Optional[str] = None
    since: Optional[str] = None
    until: Optional[str] = None
    limit: Optional[int] = None


class JiraToolCall(_StrictLlmOut):
    tool: JiraToolName
    arguments: JiraToolArgs = Field(default_factory=JiraToolArgs)


GithubToolName = Literal[
    "list_github_repositories",
    "search_pull_requests",
    "get_pull_request",
    "list_pr_commits",
    "list_pr_files",
    "list_pr_reviews",
    "list_repository_commits",
    "get_commit",
    "find_github_activity_by_issue",
    "find_related_feature_activity",
    "get_feature_activity_summary",
    "analyze_change_footprint",
    "calculate_pr_cycle_time",
    "calculate_development_activity",
]


class GithubToolArgs(_StrictLlmOut):
    query: Optional[str] = None
    issue_key: Optional[str] = None
    repo: Optional[str] = None
    repository_id: Optional[int] = None
    pull_number: Optional[int] = None
    sha: Optional[str] = None
    state: Optional[Literal["open", "closed", "merged", "draft", "all"]] = None
    author: Optional[str] = None
    branch: Optional[str] = None
    since: Optional[str] = None
    until: Optional[str] = None
    page: Optional[int] = None
    per_page: Optional[int] = None


class GithubToolCall(_StrictLlmOut):
    tool: GithubToolName
    arguments: GithubToolArgs = Field(default_factory=GithubToolArgs)


class QueryPlan(_StrictLlmOut):
    resolved_question: str = Field(description="대화 맥락을 반영해 대명사/생략을 보완한 명확한 단일 질문")
    required_sources: list[DataSourceKind] = Field(
        default_factory=list,
        description="질문 답변에 필요한 데이터 소스 목록(analysis, document, jira, github). 지원 범위 외면 빈 리스트",
    )
    intent: str = Field(description="질문 의도 요약 (예: cr_summary, scope_reason, contract_clause, development_progress, effort_actual, delay_history, scope_vs_jira, github_activity)")
    out_of_scope: bool = Field(default=False, description="변경 요청과 무관한 잡담이나 쓰기/수정 요청이면 true")
    doc_queries: list[str] = Field(
        default_factory=list,
        max_length=3,
        description="document 소스가 필요할 때 사용할 검색어 1~3개",
    )
    doc_types: list[Literal["contract", "sow", "functional_spec", "quote", "change_order"]] = Field(
        default_factory=list,
        description="특정 문서 유형으로 좁힐 때만 지정",
    )
    initial_jira_tools: list[JiraToolCall] = Field(
        default_factory=list,
        max_length=3,
        description="jira 소스가 필요할 때 우선 호출할 도구 1~3개",
    )
    initial_github_tools: list[GithubToolCall] = Field(
        default_factory=list,
        max_length=3,
        description="github 소스가 필요할 때 우선 호출할 도구 1~3개",
    )


class GithubToolStepDecision(_StrictLlmOut):
    done: bool = Field(description="현재까지 조회된 GitHub 데이터로 충분하면 true, 추가 조회/분석이 필요하면 false")
    next_tools: list[GithubToolCall] = Field(
        default_factory=list,
        max_length=2,
        description="done=false일 때 추가로 실행할 GitHub 조회 또는 분석 도구 1~2개",
    )


class ToolStepDecision(_StrictLlmOut):
    done: bool = Field(description="현재까지 조회된 Jira 데이터로 충분하면 true, 추가 조회/계산이 필요하면 false")
    next_tools: list[JiraToolCall] = Field(
        default_factory=list,
        max_length=2,
        description="done=false일 때 추가로 실행할 Jira 조회 또는 계산 도구 1~2개",
    )


class DocumentCitationDraft(_StrictLlmOut):
    doc_id: str = Field(description="검색 결과에 포함된 doc_id")
    section_id: str = Field(description="검색 결과에 포함된 section_id")
    quote: str = Field(description="답변 근거로 사용한 문서 원문의 정확한 발췌 문구")
    explanation: Optional[str] = Field(
        default=None,
        description="해당 계약·요구사항 원문이 무슨 뜻인지 실무자에게 쉽게 풀어 설명하는 1~2문장",
    )


class ContextCitationDraft(_StrictLlmOut):
    source_type: Literal["ANALYSIS", "ESTIMATE", "JUDGMENT"]
    reference_id: str = Field(description="컨텍스트에 포함된 request_item_id 또는 estimate_line_id")
    label: str = Field(description="사용자에게 표시할 짧은 근거 라벨 (예: 항목 1 AI 범위판단)")


class AnswerDraft(_StrictLlmOut):
    answer: str = Field(description="사용자에게 전달할 친절한 해요체 Markdown 답변. 근거가 부족하면 확인할 수 없는 이유를 명확히 서술")
    has_sufficient_evidence: bool = Field(description="질문에 답할 충분한 근거가 컨텍스트/검색 문서/Jira 조회 결과에 있는지 여부")
    document_citations: list[DocumentCitationDraft] = Field(default_factory=list)
    context_citations: list[ContextCitationDraft] = Field(default_factory=list)
    jira_issue_keys: list[str] = Field(
        default_factory=list,
        description="답변에 근거로 인용할 실제 조회된 Jira 이슈 키 목록",
    )
    github_pr_refs: list[str] = Field(
        default_factory=list,
        description="답변에 근거로 인용할 실제 조회된 GitHub PR ref(owner/repo#number) 목록",
    )
    github_commit_refs: list[str] = Field(
        default_factory=list,
        description="답변에 근거로 인용할 실제 조회된 GitHub Commit ref(owner/repo@sha) 목록",
    )
    requested_visualizations: list[PresentationType] = Field(
        default_factory=list,
        description="답변과 함께 표시할 시각화 카드 유형(실제 수치가 있는 경우에만 선택)",
    )

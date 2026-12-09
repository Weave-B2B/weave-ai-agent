"""Pydantic request, response, and strict LLM structured output schemas for Chat."""

from __future__ import annotations

from typing import Literal, Optional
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
    explanation: Optional[str] = None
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
    question: str = Field(min_length=1, max_length=4000)
    conversation_history: list[ChatHistoryMessage] = Field(default_factory=list)
    analysis_context: ChatAnalysisContext = Field(default_factory=ChatAnalysisContext)


class ChatCitation(_CamelModel):
    source_type: Literal["DOCUMENT", "ANALYSIS", "ESTIMATE", "JUDGMENT"]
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


ChatRoute = Literal["ANALYSIS_QA", "DOCUMENT_QA", "COMBINED_QA", "OUT_OF_SCOPE"]
GroundingStatus = Literal["GROUNDED", "INSUFFICIENT_EVIDENCE", "OUT_OF_SCOPE"]


class ChatAnswerResponse(_CamelModel):
    answer: str
    route: ChatRoute
    resolved_question: str
    citations: list[ChatCitation] = Field(default_factory=list)
    used_analysis: bool = False
    used_document_search: bool = False
    grounding_status: GroundingStatus = "GROUNDED"


# ---- Internal LLM Structured Outputs ----

class RouteDecision(_StrictLlmOut):
    resolved_question: str = Field(description="대화 맥락을 반영해 대명사/생략을 보완한 명확한 단일 질문")
    route: ChatRoute = Field(
        description=(
            "ANALYSIS_QA: 제공된 분석/판단/견적/원문 컨텍스트만으로 충분히 답변 가능; "
            "DOCUMENT_QA: 계약서·요구사항 문서 추가 검색이 중심; "
            "COMBINED_QA: 기존 분석 결과와 계약서 추가 검색이 모두 필요; "
            "OUT_OF_SCOPE: 현재 변경 요청과 무관하거나 데이터 수정/외부 작업 요청"
        )
    )
    search_queries: list[str] = Field(
        default_factory=list,
        max_length=3,
        description="DOCUMENT_QA 또는 COMBINED_QA일 때 사용할 한국어/영문 검색어 1~3개. ANALYSIS_QA/OUT_OF_SCOPE면 빈 리스트",
    )
    doc_types: list[Literal["contract", "sow", "functional_spec", "quote", "change_order"]] = Field(
        default_factory=list,
        description="특정 문서 유형으로 좁힐 때만 지정. 전체 검색 시 빈 리스트",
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
    answer: str = Field(description="사용자에게 전달할 한국어 답변. 근거가 부족하면 확인할 수 없는 이유를 명확히 서술")
    has_sufficient_evidence: bool = Field(description="질문에 답할 충분한 근거가 컨텍스트 또는 검색 문서에 있는지 여부")
    document_citations: list[DocumentCitationDraft] = Field(default_factory=list)
    context_citations: list[ContextCitationDraft] = Field(default_factory=list)

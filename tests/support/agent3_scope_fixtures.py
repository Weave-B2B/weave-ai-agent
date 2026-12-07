"""Coherent synthetic confirmation input for Agent 3 success-path tests."""
from app.kb.loader import sections
from schema.schemas import Evidence


def in_scope_confirmation(source):
    """Replace the review exclusion scenario with the included product-page clause.

    Changing only out_of_scope -> in_scope leaves F-11's exclusion evidence in
    place. The production guard correctly rejects that contradictory fixture.
    Keep the requested feature, rationale, and verified source consistent.
    """
    snapshot = source.model_copy(deep=True)
    item = snapshot.items[0]
    section = sections()[("FSP-A-001-v1.0", "F-02")]
    item.intent = "confirmation"
    item.text = "상품 목록·상세의 이미지·옵션·상세 설명 노출이 기존 계약 범위에 포함되는지 확인해 주세요."
    item.spans = []
    item.change_kind = None
    item.conditional_followup = None
    item.feature_candidates = [section["ref"]]
    if hasattr(snapshot, "request_text"):
        snapshot.request_text = item.text
    if hasattr(snapshot, "a1_input"):
        snapshot.a1_input.message_text = item.text
    assessment = next(a for a in snapshot.a2_result.assessments if a.item_id == item.item_id)
    assessment.label = "in_scope"
    assessment.evidence = [Evidence(
        doc_id=section["doc_id"], doc_version=section["doc_version"], section_id=section["section_id"],
        page=section.get("page"), line_start=section.get("line_start"), line_end=section.get("line_end"),
        quote=section["text"], role="basis", match_type="direct", verified=False,
    )]
    assessment.rationale = "기능명세서 F-02는 상품 목록·상세의 이미지·옵션·상세 설명 노출을 포함합니다."
    assessment.confirmation_answer = "문의한 상품 목록·상세 기능은 기존 범위에 포함됩니다."
    assessment.evidence_level = "strong"
    assessment.missing_info = []
    assessment.uncertainties = []
    assessment.approved_change_ref = None
    assessment.gold_ref = None
    return snapshot

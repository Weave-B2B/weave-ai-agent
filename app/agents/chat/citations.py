"""Citation verification reusing existing verify_quote and context allowlists."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.agents.chat.schemas import (
    ChatAnalysisContext,
    ChatCitation,
    ContextCitationDraft,
    DocumentCitationDraft,
)
from app.tools.doc_tools import verify_quote


@dataclass
class CitationVerificationResult:
    citations: list[ChatCitation]
    verified_doc_count: int
    rejected_doc_count: int
    verified_context_count: int


def verify_and_build_citations(
    *,
    doc_drafts: list[DocumentCitationDraft],
    ctx_drafts: list[ContextCitationDraft],
    retrieved_documents: list[dict[str, Any]],
    analysis_context: ChatAnalysisContext,
) -> CitationVerificationResult:
    """Validate document quotes via verify_quote separately from context ID allowlist checks."""
    citations: list[ChatCitation] = []
    seen_keys: set[tuple[str, str, str]] = set()
    verified_doc_count = 0
    rejected_doc_count = 0
    verified_context_count = 0

    retrieved_map = {
        (str(doc["doc_id"]), str(doc["section_id"])): doc
        for doc in retrieved_documents
    }

    for draft in doc_drafts:
        key = (draft.doc_id, draft.section_id)
        doc = retrieved_map.get(key)
        if doc is None:
            rejected_doc_count += 1
            continue
        vq = verify_quote(draft.quote, draft.doc_id, draft.section_id)
        if not vq.get("verified"):
            rejected_doc_count += 1
            continue
        matched_quote = vq.get("matched_text") or draft.quote.strip()
        dedupe = ("DOCUMENT", draft.doc_id, draft.section_id)
        if dedupe in seen_keys:
            continue
        seen_keys.add(dedupe)
        verified_doc_count += 1
        page_num = doc.get("page")
        doc_title = doc.get("document_title") or draft.doc_id
        ver_no = doc.get("document_version_no")
        ver_suffix = f" v{ver_no}" if ver_no is not None else ""
        page_suffix = f" · {page_num}쪽" if page_num is not None else ""
        citations.append(
            ChatCitation(
                source_type="DOCUMENT",
                document_id=doc.get("backend_document_id") or draft.doc_id,
                document_title=doc_title,
                document_version_id=doc.get("document_version_id") or draft.doc_id,
                document_version_no=ver_no,
                baseline_version_no=doc.get("baseline_version_no"),
                page_number=page_num,
                section_id=draft.section_id,
                document_chunk_id=doc.get("chunk_id"),
                quote=matched_quote,
                explanation=draft.explanation.strip() if draft.explanation else None,
                verified=True,
                reference_id=draft.section_id,
                label=f"{doc_title}{ver_suffix}{page_suffix}",
            )
        )

    valid_item_ids = {item.request_item_id for item in analysis_context.items}
    valid_line_ids = {
        line.estimate_line_id
        for line in (analysis_context.estimate.lines if analysis_context.estimate else [])
        if line.estimate_line_id
    }

    for draft in ctx_drafts:
        if draft.source_type in ("ANALYSIS", "JUDGMENT") and draft.reference_id not in valid_item_ids:
            continue
        if draft.source_type == "ESTIMATE" and (
            draft.reference_id not in valid_line_ids and draft.reference_id not in valid_item_ids
        ):
            continue
        dedupe = (draft.source_type, draft.reference_id, "")
        if dedupe in seen_keys:
            continue
        seen_keys.add(dedupe)
        verified_context_count += 1
        citations.append(
            ChatCitation(
                source_type=draft.source_type,
                reference_id=draft.reference_id,
                label=draft.label,
                verified=True,
            )
        )

    return CitationVerificationResult(
        citations=citations,
        verified_doc_count=verified_doc_count,
        rejected_doc_count=rejected_doc_count,
        verified_context_count=verified_context_count,
    )

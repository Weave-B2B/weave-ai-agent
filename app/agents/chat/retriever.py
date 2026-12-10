"""Baseline-scoped Hybrid RAG retriever reusing existing doc_tools and kb.loader."""

from __future__ import annotations

import logging
from typing import Any, Optional

from app.core.config import settings
from app.kb import backend_kb
from app.kb.loader import baselines, documents, refresh_remote, sections
from app.tools.doc_tools import search_docs
from app.tools.errors import ToolInputError

log = logging.getLogger(__name__)


def retrieve_baseline_documents(
    *,
    project_id: str,
    baseline_id: Optional[str],
    queries: list[str],
    doc_types: Optional[list[str]] = None,
    top_k_per_query: int = 5,
    max_total: int = 8,
) -> tuple[list[dict[str, Any]], Optional[str]]:
    """Search approved baseline documents scoped strictly to project_id and baseline_id."""
    if not baseline_id:
        return [], "연결된 기준선(Baseline)이 없어 계약 문서를 검색할 수 없습니다."

    # Refresh remote baseline snapshot when using backend KB; never fall back to stale cached docs on refresh failure.
    if settings.kb_source == "backend" and backend_kb.is_backend_id(baseline_id):
        try:
            refreshed = refresh_remote(baseline_id)
        except Exception as exc:
            log.warning("refresh_remote failed for baseline=%s: %s", baseline_id, exc)
            return [], "최신 기준선 문서 정보를 불러오지 못해 오래된 캐시 대신 검색을 중단했어요. 잠시 후 다시 시도해 주세요."
        if not refreshed:
            return [], "최신 기준선 문서 정보를 확인하지 못해 검색을 중단했어요. 기준선 색인 상태를 확인해 주세요."

    baseline = baselines().get(baseline_id)
    if baseline is None:
        return [], "기준선 문서를 찾을 수 없거나 색인이 완료되지 않았습니다."

    bl_project_id = baseline.get("project_id")
    if bl_project_id and str(bl_project_id) != str(project_id):
        log.warning("Blocked cross-project baseline search: req=%s baseline_project=%s", project_id, bl_project_id)
        return [], "현재 프로젝트에 속한 기준선만 검색할 수 있습니다."

    if not baseline.get("document_ids"):
        failed = baseline.get("failed_document_ids") or []
        if failed:
            return [], "기준선 문서의 색인이 실패하여 검색 가능한 승인 문서가 없습니다."
        return [], "현재 기준선에 검색 가능한 승인 문서가 없습니다."

    filters = {"doc_types": doc_types} if doc_types else None
    all_docs = documents()
    all_secs = sections()
    baseline_version_no = baseline.get("baseline_version_no")

    seen: dict[tuple[str, str], dict[str, Any]] = {}
    clean_queries = [q.strip() for q in queries if q and q.strip()][:3]
    for query in clean_queries:
        try:
            hits = search_docs(query, baseline_id, top_k=top_k_per_query, filters=filters)
        except ToolInputError as exc:
            log.warning("search_docs failed for baseline=%s: %s", baseline_id, exc)
            continue

        for hit in hits:
            doc_id = hit["doc_id"]
            section_id = hit["section_id"]
            doc_meta = all_docs.get(doc_id, {})
            if doc_meta.get("project_id") and str(doc_meta["project_id"]) != str(project_id):
                continue
            sec_meta = all_secs.get((doc_id, section_id), {})
            key = (doc_id, section_id)
            existing = seen.get(key)
            if existing is None or hit["score"] > existing["score"]:
                seen[key] = {
                    "doc_id": doc_id,
                    "backend_document_id": doc_meta.get("backend_document_id") or doc_id,
                    "section_id": section_id,
                    "document_title": doc_meta.get("title") or doc_id,
                    "document_version_id": doc_meta.get("version") or doc_id,
                    "document_version_no": doc_meta.get("version_no"),
                    "baseline_version_no": baseline_version_no,
                    "doc_type": doc_meta.get("doc_type"),
                    "heading": sec_meta.get("heading") or "",
                    "page": hit.get("page"),
                    "line_start": hit.get("line_start"),
                    "line_end": hit.get("line_end"),
                    "chunk_id": sec_meta.get("chunk_id"),
                    "text": hit["text"],
                    "score": hit["score"],
                    "via": hit.get("via"),
                }

    ranked = sorted(seen.values(), key=lambda x: -x["score"])[:max_total]
    if not ranked:
        return [], "검색 조건과 일치하는 계약·요구사항 문서 조항을 찾지 못했습니다."
    return ranked, None

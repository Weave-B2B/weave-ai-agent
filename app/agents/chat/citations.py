"""Citation verification reusing existing verify_quote, context allowlists, and retrieved Jira issues."""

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
    verified_jira_count: int
    rejected_jira_count: int
    verified_github_count: int = 0
    rejected_github_count: int = 0


def verify_and_build_citations(
    *,
    doc_drafts: list[DocumentCitationDraft],
    ctx_drafts: list[ContextCitationDraft],
    jira_issue_keys: list[str] | None = None,
    github_pr_refs: list[str] | None = None,
    github_commit_refs: list[str] | None = None,
    retrieved_documents: list[dict[str, Any]],
    retrieved_jira_issues: list[dict[str, Any]] | None = None,
    retrieved_worklogs: list[dict[str, Any]] | None = None,
    retrieved_changelogs: list[dict[str, Any]] | None = None,
    retrieved_github_prs: list[dict[str, Any]] | None = None,
    retrieved_github_commits: list[dict[str, Any]] | None = None,
    retrieved_github_reviews: dict[str, list[dict[str, Any]]] | None = None,
    analysis_context: ChatAnalysisContext,
) -> CitationVerificationResult:
    """Validate document quotes, analysis IDs, and Jira issue keys against retrieved data."""
    citations: list[ChatCitation] = []
    seen_keys: set[tuple[str, str, str]] = set()
    verified_doc_count = 0
    rejected_doc_count = 0
    verified_context_count = 0
    verified_jira_count = 0
    rejected_jira_count = 0
    verified_github_count = 0
    rejected_github_count = 0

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

    # Verify Jira citations strictly against retrieved issues
    jira_by_key = {str(i["key"]): i for i in (retrieved_jira_issues or []) if i.get("key")}
    worklog_keys = {str(w["issue_key"]) for w in (retrieved_worklogs or []) if w.get("issue_key")}
    changelog_keys = {str(c["issue_key"]) for c in (retrieved_changelogs or []) if c.get("issue_key")}

    requested_keys = list(jira_issue_keys or [])
    for ikey in requested_keys:
        issue = jira_by_key.get(ikey)
        if issue is None:
            rejected_jira_count += 1
            continue
        dedupe = ("JIRA_ISSUE", ikey, "")
        if dedupe in seen_keys:
            continue
        seen_keys.add(dedupe)
        verified_jira_count += 1
        citations.append(
            ChatCitation(
                source_type="JIRA_ISSUE",
                reference_id=ikey,
                label=f"{ikey} · {issue.get('title') or ''}".strip(" ·"),
                url=issue.get("url"),
                status=issue.get("status"),
                assignee=issue.get("assignee"),
                updated_at=issue.get("updated_at"),
                issue_type=issue.get("issue_type"),
                verified=True,
            )
        )
        if ikey in worklog_keys and ("JIRA_WORKLOG", ikey, "") not in seen_keys:
            seen_keys.add(("JIRA_WORKLOG", ikey, ""))
            citations.append(
                ChatCitation(
                    source_type="JIRA_WORKLOG",
                    reference_id=ikey,
                    label=f"{ikey} Worklog 기록",
                    url=issue.get("url"),
                    verified=True,
                )
            )
        if ikey in changelog_keys and ("JIRA_CHANGELOG", ikey, "") not in seen_keys:
            seen_keys.add(("JIRA_CHANGELOG", ikey, ""))
            citations.append(
                ChatCitation(
                    source_type="JIRA_CHANGELOG",
                    reference_id=ikey,
                    label=f"{ikey} 상태 변경 이력",
                    url=issue.get("url"),
                    verified=True,
                )
            )

    # Verify GitHub PR/Commit citations strictly against retrieved data
    pr_by_ref = {
        f"{p['repo']}#{p['number']}": p
        for p in (retrieved_github_prs or [])
        if p.get("repo") and p.get("number")
    }
    reviews_map = retrieved_github_reviews or {}
    for raw_ref in (github_pr_refs or []):
        pr = pr_by_ref.get(raw_ref)
        if pr is None:
            rejected_github_count += 1
            continue
        dedupe = ("GITHUB_PR", raw_ref, "")
        if dedupe in seen_keys:
            continue
        seen_keys.add(dedupe)
        verified_github_count += 1
        citations.append(
            ChatCitation(
                source_type="GITHUB_PR",
                reference_id=raw_ref,
                label=f"{raw_ref} · {pr.get('title') or ''}".strip(" ·"),
                url=pr.get("url"),
                status=pr.get("state"),
                assignee=pr.get("author"),
                updated_at=pr.get("updated_at") or pr.get("merged_at") or pr.get("created_at"),
                repo=pr.get("repo"),
                repository_id=pr.get("repository_id"),
                merged_at=pr.get("merged_at"),
                issue_keys=list(pr.get("issue_keys") or []),
                verified=True,
            )
        )
        pr_reviews = reviews_map.get(raw_ref) or []
        if pr_reviews and ("GITHUB_REVIEW", raw_ref, "") not in seen_keys:
            seen_keys.add(("GITHUB_REVIEW", raw_ref, ""))
            citations.append(
                ChatCitation(
                    source_type="GITHUB_REVIEW",
                    reference_id=raw_ref,
                    label=f"{raw_ref} 리뷰 {len(pr_reviews)}건",
                    url=pr.get("url"),
                    repo=pr.get("repo"),
                    repository_id=pr.get("repository_id"),
                    verified=True,
                )
            )

    commit_by_ref = {}
    for c in (retrieved_github_commits or []):
        if c.get("repo") and c.get("sha"):
            short_ref = f"{c['repo']}@{str(c['sha'])[:12]}"
            full_ref = f"{c['repo']}@{c['sha']}"
            commit_by_ref[short_ref] = c
            commit_by_ref[full_ref] = c

    for raw_cref in (github_commit_refs or []):
        cm = commit_by_ref.get(raw_cref)
        if cm is None:
            rejected_github_count += 1
            continue
        short_ref = f"{cm['repo']}@{str(cm['sha'])[:12]}"
        dedupe = ("GITHUB_COMMIT", short_ref, "")
        if dedupe in seen_keys:
            continue
        seen_keys.add(dedupe)
        verified_github_count += 1
        citations.append(
            ChatCitation(
                source_type="GITHUB_COMMIT",
                reference_id=short_ref,
                label=f"{short_ref} · {cm.get('message') or ''}".strip(" ·"),
                url=cm.get("url"),
                assignee=cm.get("author_login") or cm.get("author"),
                updated_at=cm.get("authored_at") or cm.get("committed_at"),
                repo=cm.get("repo"),
                repository_id=cm.get("repository_id"),
                issue_keys=list(cm.get("issue_keys") or []),
                verified=True,
            )
        )

    return CitationVerificationResult(
        citations=citations,
        verified_doc_count=verified_doc_count,
        rejected_doc_count=rejected_doc_count,
        verified_context_count=verified_context_count,
        verified_jira_count=verified_jira_count,
        rejected_jira_count=rejected_jira_count,
        verified_github_count=verified_github_count,
        rejected_github_count=rejected_github_count,
    )

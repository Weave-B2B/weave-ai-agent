"""Jira 이슈와 GitHub PR/Commit 연결 및 중복 제거 모듈."""
import re
from typing import Literal

from app.integrations.work_activity.models import (
    Commit, JiraIssue, PullRequest, extract_issue_keys,
)

LinkType = Literal["explicit_reference", "inferred_candidate", "unlinked"]

_STOP_WORDS = {
    "기능", "변경", "요청", "추가", "수정", "개발", "구현", "연동", "화면", "조회",
    "처리", "관리", "지원", "관련", "작업", "이슈", "확인", "검토", "기존", "신규",
}


def deduplicate_pull_requests(prs: list[PullRequest]) -> list[PullRequest]:
    """(repo, number) 기준으로 PR 중복을 제거한다. 필드가 더 풍부한 쪽을 우선 유지한다."""
    kept: dict[tuple[str, int], PullRequest] = {}
    for pr in prs:
        key = (pr.repo.casefold(), pr.number)
        if key not in kept or len(pr.model_dump(exclude_defaults=True)) > len(kept[key].model_dump(exclude_defaults=True)):
            kept[key] = pr
    return list(kept.values())


def deduplicate_commits(commits: list[Commit]) -> list[Commit]:
    """(repo, sha) 기준으로 Commit 중복을 제거한다."""
    kept: dict[tuple[str, str], Commit] = {}
    for c in commits:
        key = (c.repo.casefold(), c.sha.lower())
        if key not in kept or len(c.model_dump(exclude_defaults=True)) > len(kept[key].model_dump(exclude_defaults=True)):
            kept[key] = c
    return list(kept.values())


def extract_pr_issue_keys(pr: PullRequest, *, allowed_projects: set[str] | None = None) -> list[str]:
    """PR 제목, 브랜치명, 본문, 라벨에서 허용된 Jira 이슈 키를 추출한다."""
    combined = list(pr.issue_keys)
    extracted = extract_issue_keys(pr.title, pr.head_branch, pr.body, projects=allowed_projects)
    for k in extracted:
        if k not in combined:
            combined.append(k)
    if allowed_projects is not None:
        combined = [k for k in combined if k.split("-", 1)[0] in allowed_projects]
    return combined


def extract_commit_issue_keys(commit: Commit, *, allowed_projects: set[str] | None = None) -> list[str]:
    combined = list(commit.issue_keys)
    for k in extract_issue_keys(commit.message, projects=allowed_projects):
        if k not in combined:
            combined.append(k)
    if allowed_projects is not None:
        combined = [k for k in combined if k.split("-", 1)[0] in allowed_projects]
    return combined


def _keywords(text: str) -> set[str]:
    tokens = re.findall(r"[0-9A-Za-z가-힣]{2,}", (text or "").casefold())
    return {t for t in tokens if t not in _STOP_WORDS and not t.isdigit()}


def classify_pr_link(
    pr: PullRequest,
    *,
    target_issue_keys: set[str] | None = None,
    feature_query: str = "",
    issues: list[JiraIssue] | None = None,
    allowed_projects: set[str] | None = None,
) -> tuple[LinkType, list[str], str]:
    """PR과 Jira 이슈/기능 간의 연결 유형(explicit_reference / inferred_candidate / unlinked)을 판별한다."""
    pr_keys = extract_pr_issue_keys(pr, allowed_projects=allowed_projects)
    upper_targets = {k.upper() for k in (target_issue_keys or set())}

    matched_explicit = [k for k in pr_keys if not upper_targets or k.upper() in upper_targets]
    if upper_targets and matched_explicit:
        return "explicit_reference", matched_explicit, f"이슈 키 명시({', '.join(matched_explicit)})"
    if not upper_targets and pr_keys:
        return "explicit_reference", pr_keys, f"이슈 키 명시({', '.join(pr_keys)})"

    query_kw = _keywords(feature_query)
    for iss in issues or []:
        query_kw |= _keywords(iss.title)
    if not query_kw:
        return "unlinked", [], "연결 근거 미확인"

    pr_text = f"{pr.title} {pr.head_branch or ''} {pr.body or ''} {' '.join(pr.changed_files[:30])}"
    pr_kw = _keywords(pr_text)
    overlap = sorted(query_kw & pr_kw)
    if len(overlap) >= 2 or (len(overlap) == 1 and any(len(w) >= 4 for w in overlap)):
        return "inferred_candidate", [], f"제목·경로 유사({', '.join(overlap[:4])})"
    return "unlinked", [], "연결 근거 미확인"

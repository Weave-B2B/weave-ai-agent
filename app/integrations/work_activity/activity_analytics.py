"""Jira·GitHub 공용 개발 활동 분석 Tool 8종 (WorkActivityTools 기반 결정론적 분석)."""
from datetime import datetime, timezone

from app.integrations.work_activity.activity_matching import (
    classify_pr_link, deduplicate_commits, deduplicate_pull_requests, extract_pr_issue_keys,
)
from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools
from app.integrations.work_activity.effort_quality import (
    DEFAULT_DELAY_WARN_DAYS, DEFAULT_STALE_WARN_DAYS,
    assess_activity_recency, filter_valid_worklogs, latest_meaningful_activity_at,
    select_historical_effort_samples,
)
from app.integrations.work_activity.models import (
    ChangedFile, Commit, JiraChangelogEntry, JiraIssue, JiraWorklog, PullRequest, PullRequestReview,
)

HOURS_PER_MD = 8.0


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _classify_work_area(repo: str, file_path: str) -> str:
    r = (repo or "").casefold()
    p = (file_path or "").casefold()
    if "frontend" in r or p.startswith(("src/features/", "src/components/", "src/app/", "src/shared/")) or p.endswith((".tsx", ".jsx", ".css", ".scss")):
        return "FE"
    if "ai-agent" in r or p.startswith(("app/agents/", "app/orchestration/", "app/integrations/", "app/rag/", "schema/")):
        return "AI"
    if "infra" in r or p.startswith(("k8s/", "terraform/", "eks/", "helm/", ".github/")) or "dockerfile" in p:
        return "Infra"
    if "msa" in r or "backend" in r or p.endswith((".java", ".kt", ".sql")) or "src/main/java/" in p:
        return "BE"
    return "Other"


def _top_module(file_path: str) -> str:
    parts = [seg for seg in (file_path or "").split("/") if seg]
    if len(parts) >= 3:
        return "/".join(parts[:3])
    if len(parts) >= 2:
        return "/".join(parts[:2])
    return parts[0] if parts else "(root)"


# 1. find_github_activity_by_issue
def find_github_activity_by_issue(
    tools: WorkActivityTools,
    issue_key: str,
    *,
    include_commits: bool = True,
) -> dict:
    """Jira 이슈 키와 명시적으로 연관된 GitHub PR 및 Commit을 탐색한다."""
    allowed_projects = set(tools.source.jira_projects) if tools.source.jira_projects else None
    prs: list[PullRequest] = []
    commits: list[Commit] = []
    warnings: list[str] = []
    truncated = False

    try:
        found_prs = tools.search_pull_requests(issue_key=issue_key, state="all", per_page=20)
        prs = deduplicate_pull_requests(found_prs)
        if tools.last_meta and (tools.last_meta.truncated or tools.last_meta.has_next_page):
            truncated = True
    except WorkActivityError as exc:
        warnings.append(f"PR 검색 제한: {exc.message}")

    if include_commits and prs:
        for pr in prs[:3]:
            try:
                pr_commits = tools.list_pr_commits(pr.repo, pr.number, per_page=20)
                commits.extend(pr_commits)
            except WorkActivityError as exc:
                warnings.append(f"{pr.ref} 커밋 조회 제한: {exc.message}")
    commits = deduplicate_commits(commits)

    links = []
    for pr in prs:
        link_type, keys, basis = classify_pr_link(
            pr, target_issue_keys={issue_key}, allowed_projects=allowed_projects
        )
        links.append({
            "ref": pr.ref,
            "repo": pr.repo,
            "number": pr.number,
            "title": pr.title,
            "state": pr.state,
            "link_type": link_type,
            "matched_keys": keys,
            "basis": basis,
            "url": pr.url,
        })

    return {
        "issue_key": issue_key,
        "repositories": sorted({p.repo for p in prs} | {c.repo for c in commits}),
        "pull_requests": [p.model_dump(mode="json") for p in prs],
        "commits": [c.model_dump(mode="json") for c in commits],
        "links": links,
        "complete": not truncated and not warnings,
        "truncated": truncated,
        "warnings": warnings,
    }


# 2. find_related_feature_activity
def find_related_feature_activity(
    tools: WorkActivityTools,
    query: str,
    *,
    issue_keys: list[str] | None = None,
) -> dict:
    """기능명/변경 요청과 유사한 기존 작업을 Jira 및 GitHub에서 탐색하고 명시적 연결과 후보를 분리한다."""
    allowed_projects = set(tools.source.jira_projects) if tools.source.jira_projects else None
    issues: list[JiraIssue] = []
    prs: list[PullRequest] = []
    warnings: list[str] = []

    if tools.source.jira_projects:
        try:
            issues = tools.search_jira_issues(query, limit=10)
        except WorkActivityError as exc:
            warnings.append(f"Jira 검색 제한: {exc.message}")

    target_keys = {k.upper() for k in (issue_keys or [])} | {i.key.upper() for i in issues}
    if tools.source.github_repos:
        for k in list(target_keys)[:3]:
            try:
                prs.extend(tools.search_pull_requests(issue_key=k, state="all", per_page=10))
            except WorkActivityError as exc:
                warnings.append(f"GitHub 이슈 검색({k}) 제한: {exc.message}")
        if query.strip():
            try:
                prs.extend(tools.search_pull_requests(query=query, state="all", per_page=15))
            except WorkActivityError as exc:
                warnings.append(f"GitHub 키워드 검색 제한: {exc.message}")

    prs = deduplicate_pull_requests(prs)
    explicit_prs: list[dict] = []
    candidate_prs: list[dict] = []
    for pr in prs:
        link_type, keys, basis = classify_pr_link(
            pr, target_issue_keys=target_keys, feature_query=query, issues=issues, allowed_projects=allowed_projects
        )
        entry = {
            "ref": pr.ref,
            "repo": pr.repo,
            "number": pr.number,
            "title": pr.title,
            "state": pr.state,
            "author": pr.author,
            "merged_at": pr.merged_at,
            "link_type": link_type,
            "matched_keys": keys,
            "basis": basis,
            "url": pr.url,
        }
        if link_type == "explicit_reference":
            explicit_prs.append(entry)
        elif link_type == "inferred_candidate":
            candidate_prs.append(entry)

    return {
        "query": query,
        "jira_issues": [i.model_dump(mode="json") for i in issues],
        "explicit_pull_requests": explicit_prs,
        "inferred_candidate_pull_requests": candidate_prs,
        "warnings": warnings,
    }


# 3. get_feature_activity_summary
def get_feature_activity_summary(
    *,
    issues: list[JiraIssue],
    pull_requests: list[PullRequest],
    commits: list[Commit] | None = None,
    worklogs: list[JiraWorklog] | None = None,
    changed_files: list[str] | None = None,
    warnings: list[str] | None = None,
    truncated: bool = False,
) -> dict:
    """이미 조회된 Jira 및 GitHub 데이터를 통합해 기능 단위 활동 요약을 생성한다(중복 API 호출 없음)."""
    prs = deduplicate_pull_requests(pull_requests)
    dedup_commits = deduplicate_commits(commits or [])

    merged_count = sum(1 for p in prs if p.state == "merged")
    open_count = sum(1 for p in prs if p.state in ("open", "draft"))
    closed_unmerged_count = sum(1 for p in prs if p.state == "closed")

    participants = sorted({
        *(i.assignee for i in issues if i.assignee),
        *(p.author for p in prs if p.author),
        *((c.author_login or c.author) for c in dedup_commits if (c.author_login or c.author)),
    })
    repos = sorted({p.repo for p in prs} | {c.repo for c in dedup_commits})

    files = list(dict.fromkeys([
        *(changed_files or []),
        *(f for p in prs for f in p.changed_files),
    ]))

    timestamps = [
        ts for ts in (
            *(i.updated_at for i in issues),
            *(p.merged_at or p.updated_at or p.created_at for p in prs),
            *(c.authored_at or c.committed_at for c in dedup_commits),
        ) if ts
    ]
    latest_at = max(timestamps) if timestamps else None

    valid_wl, _ = filter_valid_worklogs(
        worklogs or [], allowed_issue_keys={i.key for i in issues}
    )
    recorded_hours = round(sum(
        (w.time_spent_hours if w.time_spent_hours > 0 else w.time_spent_seconds / 3600.0)
        for w in valid_wl
    ), 2)

    return {
        "jira_issue_count": len(issues),
        "jira_by_status": {
            "done": sum(1 for i in issues if i.status_category == "done"),
            "in_progress": sum(1 for i in issues if i.status_category == "in_progress"),
            "todo": sum(1 for i in issues if i.status_category == "todo"),
            "unknown": sum(1 for i in issues if i.status_category == "unknown"),
        },
        "pull_request_count": len(prs),
        "merged_pr_count": merged_count,
        "open_pr_count": open_count,
        "closed_unmerged_pr_count": closed_unmerged_count,
        "commit_count": len(dedup_commits),
        "latest_activity_at": latest_at,
        "participants": participants,
        "repositories": repos,
        "changed_file_count": len(files),
        "changed_files": files[:50],
        "recorded_effort_hours": recorded_hours if valid_wl else None,
        "recorded_effort_md": round(recorded_hours / HOURS_PER_MD, 2) if valid_wl else None,
        "complete": not truncated and not (warnings or []),
        "truncated": truncated,
        "warnings": list(warnings or []),
    }


# 4. analyze_change_footprint
def analyze_change_footprint(
    pull_requests: list[PullRequest],
    *,
    files_by_pr: dict[str, list[ChangedFile]] | None = None,
) -> dict:
    """PR 및 변경 파일을 기반으로 개발 영향 범위(모듈, 작업 영역, 변경량)를 분석한다."""
    prs = deduplicate_pull_requests(pull_requests)
    repos: set[str] = set()
    areas: dict[str, int] = {}
    modules: dict[str, int] = {}
    by_change_type: dict[str, int] = {"added": 0, "modified": 0, "removed": 0, "renamed": 0}
    total_additions = 0
    total_deletions = 0
    seen_files: set[tuple[str, str]] = set()

    for pr in prs:
        repos.add(pr.repo)
        file_list = (files_by_pr or {}).get(pr.ref) or pr.changed_file_details
        if file_list:
            for f in file_list:
                seen_files.add((pr.repo, f.file_path))
                area = _classify_work_area(pr.repo, f.file_path)
                areas[area] = areas.get(area, 0) + 1
                mod = f"{pr.repo}:{_top_module(f.file_path)}"
                modules[mod] = modules.get(mod, 0) + 1
                ct = f.change_type if f.change_type in by_change_type else "modified"
                by_change_type[ct] += 1
                total_additions += f.additions
                total_deletions += f.deletions
        else:
            for path in pr.changed_files:
                seen_files.add((pr.repo, path))
                area = _classify_work_area(pr.repo, path)
                areas[area] = areas.get(area, 0) + 1
                mod = f"{pr.repo}:{_top_module(path)}"
                modules[mod] = modules.get(mod, 0) + 1
            total_additions += pr.additions or 0
            total_deletions += pr.deletions or 0

    return {
        "repositories": sorted(repos),
        "changed_file_count": len(seen_files),
        "changed_files": sorted({p for _, p in seen_files})[:100],
        "additions": total_additions,
        "deletions": total_deletions,
        "work_areas": dict(sorted(areas.items(), key=lambda x: -x[1])),
        "modules": dict(sorted(modules.items(), key=lambda x: -x[1])[:20]),
        "change_types": by_change_type,
        "note": "파일 경로 기반 영향 범위 참고 자료이며 실제 코드 동작이나 재사용 가능성을 검증한 결과가 아닙니다.",
    }


# 5. calculate_pr_cycle_time
def calculate_pr_cycle_time(
    pull_requests: list[PullRequest],
    *,
    reviews_by_pr: dict[str, list[PullRequestReview]] | None = None,
    now: datetime | None = None,
) -> dict:
    """PR 생성·리뷰·병합 일시 기반 Cycle Time을 계산한다. 실제 개발 공수로 환산하지 않는다."""
    prs = deduplicate_pull_requests(pull_requests)
    ref_now = now or datetime.now(timezone.utc)
    items: list[dict] = []
    merge_hours_list: list[float] = []
    first_review_hours_list: list[float] = []

    for pr in prs:
        created_dt = _parse_iso(pr.created_at)
        merged_dt = _parse_iso(pr.merged_at)
        reviews = (reviews_by_pr or {}).get(pr.ref) or pr.reviews

        merge_hours = None
        if created_dt and merged_dt and merged_dt >= created_dt:
            merge_hours = round((merged_dt - created_dt).total_seconds() / 3600.0, 2)
            merge_hours_list.append(merge_hours)

        elapsed_open_hours = None
        if pr.state in ("open", "draft") and created_dt and ref_now >= created_dt:
            elapsed_open_hours = round((ref_now - created_dt).total_seconds() / 3600.0, 2)

        review_dts = sorted([d for d in (_parse_iso(r.submitted_at) for r in reviews) if d is not None])
        first_review_hours = None
        if created_dt and review_dts and review_dts[0] >= created_dt:
            first_review_hours = round((review_dts[0] - created_dt).total_seconds() / 3600.0, 2)
            first_review_hours_list.append(first_review_hours)

        changes_requested_count = sum(1 for r in reviews if (r.review_state or "").upper() == "CHANGES_REQUESTED")
        approved_count = sum(1 for r in reviews if (r.review_state or "").upper() == "APPROVED")

        items.append({
            "ref": pr.ref,
            "state": pr.state,
            "hours_to_merge": merge_hours,
            "hours_to_first_review": first_review_hours,
            "elapsed_open_hours": elapsed_open_hours,
            "review_count": len(reviews),
            "approved_count": approved_count,
            "changes_requested_count": changes_requested_count,
            "calculable": merge_hours is not None or elapsed_open_hours is not None,
        })

    return {
        "items": items,
        "avg_hours_to_merge": round(sum(merge_hours_list) / len(merge_hours_list), 2) if merge_hours_list else None,
        "avg_hours_to_first_review": round(sum(first_review_hours_list) / len(first_review_hours_list), 2) if first_review_hours_list else None,
        "note": "PR 생성~병합 소요 시간은 리드타임 지표이며 실제 투입 공수(MD)가 아닙니다.",
    }


# 6. calculate_development_activity
def calculate_development_activity(
    *,
    pull_requests: list[PullRequest] | None = None,
    commits: list[Commit] | None = None,
) -> dict:
    """GitHub PR·Commit 활동 지표를 집계한다. 활동 일수·라인 수는 실제 공수(MD) 및 생산성 지표가 아니다."""
    prs = deduplicate_pull_requests(pull_requests or [])
    dedup_commits = deduplicate_commits(commits or [])

    active_dates: set[str] = set()
    by_author: dict[str, dict] = {}
    by_repo: dict[str, dict] = {}
    all_timestamps: list[str] = []

    def ensure_author(name: str):
        return by_author.setdefault(name, {"author": name, "commits": 0, "pull_requests": 0, "merged_prs": 0})

    def ensure_repo(repo: str):
        return by_repo.setdefault(repo, {"repo": repo, "commits": 0, "pull_requests": 0, "merged_prs": 0, "additions": 0, "deletions": 0})

    for pr in prs:
        r_entry = ensure_repo(pr.repo)
        r_entry["pull_requests"] += 1
        if pr.state == "merged":
            r_entry["merged_prs"] += 1
        r_entry["additions"] += pr.additions or 0
        r_entry["deletions"] += pr.deletions or 0
        if pr.author:
            a_entry = ensure_author(pr.author)
            a_entry["pull_requests"] += 1
            if pr.state == "merged":
                a_entry["merged_prs"] += 1
        for ts in (pr.created_at, pr.merged_at):
            if ts:
                active_dates.add(ts[:10])
                all_timestamps.append(ts)

    for c in dedup_commits:
        r_entry = ensure_repo(c.repo)
        r_entry["commits"] += 1
        who = c.author_login or c.author
        if who:
            ensure_author(who)["commits"] += 1
        ts = c.authored_at or c.committed_at
        if ts:
            active_dates.add(ts[:10])
            all_timestamps.append(ts)

    changed_files = {f for p in prs for f in p.changed_files}
    return {
        "commit_count": len(dedup_commits),
        "pull_request_count": len(prs),
        "merged_pr_count": sum(1 for p in prs if p.state == "merged"),
        "active_days_count": len(active_dates),
        "contributor_count": len(by_author),
        "by_author": sorted(by_author.values(), key=lambda x: -(x["commits"] + x["pull_requests"])),
        "by_repository": sorted(by_repo.values(), key=lambda x: -(x["pull_requests"] + x["commits"])),
        "changed_file_count": len(changed_files),
        "additions": sum(p.additions or 0 for p in prs),
        "deletions": sum(p.deletions or 0 for p in prs),
        "first_activity_at": min(all_timestamps) if all_timestamps else None,
        "last_activity_at": max(all_timestamps) if all_timestamps else None,
        "note": "활동 일수와 변경량은 실제 투입 인일(MD)이나 개인 생산성 지표가 아닙니다.",
    }


# 7. compare_jira_github_status
def compare_jira_github_status(
    issues: list[JiraIssue],
    pull_requests: list[PullRequest],
) -> dict:
    """Jira 이슈 상태와 연결된 GitHub PR 상태를 비교한다(단정하지 않고 불일치 유형만 정리)."""
    prs = deduplicate_pull_requests(pull_requests)
    prs_by_issue: dict[str, list[PullRequest]] = {}
    for pr in prs:
        for k in extract_pr_issue_keys(pr):
            prs_by_issue.setdefault(k, []).append(pr)

    comparisons: list[dict] = []
    for issue in issues:
        linked = prs_by_issue.get(issue.key, [])
        merged = [p for p in linked if p.state == "merged"]
        unmerged = [p for p in linked if p.state in ("open", "draft")]

        if issue.status_category == "done" and not linked:
            category = "jira_done_no_github"
            summary = "Jira 완료 / 연결된 GitHub PR 미확인"
        elif issue.status_category == "done" and unmerged and not merged:
            category = "jira_done_pr_unmerged"
            summary = "Jira 완료 / 관련 PR 미병합"
        elif issue.status_category != "done" and merged and not unmerged:
            category = "jira_open_pr_merged"
            summary = f"Jira {issue.status} / 관련 PR 병합 완료"
        elif issue.status_category != "done" and linked:
            category = "jira_open_with_github"
            summary = f"Jira {issue.status} / 관련 GitHub 활동 확인"
        else:
            category = "aligned_or_no_pr"
            summary = f"Jira {issue.status}"

        comparisons.append({
            "issue_key": issue.key,
            "jira_status": issue.status,
            "jira_status_category": issue.status_category,
            "linked_pr_count": len(linked),
            "merged_pr_count": len(merged),
            "unmerged_pr_count": len(unmerged),
            "category": category,
            "summary": summary,
        })

    return {
        "comparisons": comparisons,
        "note": "Jira 상태와 PR 병합 상태의 차이는 일부 저장소 미연결 또는 다대다 매핑 때문일 수 있어 업데이트 누락이나 미완료로 단정하지 않습니다.",
    }


# 8. calculate_feature_effort
def calculate_feature_effort(
    issues: list[JiraIssue],
    worklogs: list[JiraWorklog],
    *,
    pull_requests: list[PullRequest] | None = None,
    commits: list[Commit] | None = None,
    changelogs: list[JiraChangelogEntry] | None = None,
    query_complete: bool = True,
    delay_warn_days: int = DEFAULT_DELAY_WARN_DAYS,
    stale_warn_days: int = DEFAULT_STALE_WARN_DAYS,
) -> dict:
    """Jira Worklog 기준 실제 기록 공수를 집계하고, GitHub 개발 활동은 보완 참고 자료로 함께 반환한다."""
    issue_keys = {i.key for i in issues}
    valid_wl, wl_warnings = filter_valid_worklogs(worklogs, allowed_issue_keys=issue_keys)

    completed_hours = 0.0
    in_progress_hours = 0.0
    issue_cat = {i.key: i.status_category for i in issues}
    hours_by_author: dict[str, float] = {}

    for w in valid_wl:
        hrs = w.time_spent_hours if w.time_spent_hours > 0 else w.time_spent_seconds / 3600.0
        if issue_cat.get(w.issue_key) == "done":
            completed_hours += hrs
        else:
            in_progress_hours += hrs
        who = w.author or "미지정"
        hours_by_author[who] = round(hours_by_author.get(who, 0.0) + hrs, 2)

    total_hours = round(completed_hours + in_progress_hours, 2)
    prs = deduplicate_pull_requests(pull_requests or [])
    dedup_commits = deduplicate_commits(commits or [])

    recency_checks = []
    for issue in issues:
        last_at = latest_meaningful_activity_at(
            issue, worklogs=valid_wl, changelogs=changelogs, pull_requests=prs, commits=dedup_commits
        )
        recency = assess_activity_recency(
            issue,
            last_activity_at=last_at,
            query_complete=query_complete,
            delay_warn_days=delay_warn_days,
            stale_warn_days=stale_warn_days,
        )
        if recency["classification"] in ("delay_suspected", "stale_suspected"):
            recency_checks.append({"issue_key": issue.key, "last_activity_at": last_at, **recency})

    linked_keys = {k for p in prs for k in p.issue_keys} | {i.key for i in issues}
    quality_samples = select_historical_effort_samples(
        issues, valid_wl, query_complete=query_complete, linked_issue_keys=linked_keys
    )

    dev_activity = calculate_development_activity(pull_requests=prs, commits=dedup_commits)
    footprint = analyze_change_footprint(prs)

    return {
        "has_worklogs": bool(valid_wl),
        "recorded_hours": total_hours if valid_wl else None,
        "recorded_md": round(total_hours / HOURS_PER_MD, 2) if valid_wl else None,
        "completed_hours": round(completed_hours, 2),
        "in_progress_hours": round(in_progress_hours, 2),
        "hours_by_author": hours_by_author,
        "github_context": {
            "repositories": footprint["repositories"],
            "work_areas": footprint["work_areas"],
            "pull_request_count": dev_activity["pull_request_count"],
            "merged_pr_count": dev_activity["merged_pr_count"],
            "commit_count": dev_activity["commit_count"],
            "active_days_count": dev_activity["active_days_count"],
            "participants": [a["author"] for a in dev_activity["by_author"]],
        },
        "quality_samples": quality_samples,
        "recency_warnings": recency_checks,
        "warnings": wl_warnings,
        "note": "실제 기록 공수는 Jira Worklog 기준이며, GitHub 활동(PR 경과 시간·커밋 수·변경량)은 공수에 합산하지 않았습니다.",
    }

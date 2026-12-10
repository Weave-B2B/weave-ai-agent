"""GitHub Backend 어댑터, Composite 팩토리, 매칭, 공수 품질, 공용 분석 Tool 8종 테스트."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.integrations.work_activity.activity_analytics import (
    analyze_change_footprint,
    calculate_development_activity,
    calculate_feature_effort,
    calculate_pr_cycle_time,
    compare_jira_github_status,
    find_github_activity_by_issue,
    find_related_feature_activity,
    get_feature_activity_summary,
)
from app.integrations.work_activity.activity_matching import (
    classify_pr_link,
    deduplicate_commits,
    deduplicate_pull_requests,
)
from app.integrations.work_activity.backend_github import BackendGithubSource, build_backend_github_source
from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools
from app.integrations.work_activity.composite import CompositeWorkActivitySource
from app.integrations.work_activity.effort_quality import (
    assess_activity_recency,
    select_historical_effort_samples,
)
from app.integrations.work_activity.factory import build_work_activity_source
from app.integrations.work_activity.fake import FakeWorkActivitySource
from app.integrations.work_activity.models import (
    ChangedFile, Commit, JiraIssue, JiraWorklog, PullRequest, PullRequestReview,
)


def _mock_transport(handlers):
    def handler(request: httpx.Request) -> httpx.Response:
        for pred, status, body in handlers:
            if pred(request):
                return httpx.Response(status, json=body)
        return httpx.Response(404, json={"message": "not found"})

    return httpx.MockTransport(handler)


def test_backend_github_source_reads_prs_commits_files_reviews_and_blocks_outside_repo():
    transport = _mock_transport([
        (lambda r: r.url.path.endswith("/scope"), 200, {
            "connected": True,
            "repositories": [
                {"repositoryId": 101, "owner": "Weave-B2B", "name": "weave-msa",
                 "fullName": "Weave-B2B/weave-msa", "defaultBranch": "dev",
                 "url": "https://github.com/Weave-B2B/weave-msa", "isPrivate": True},
            ],
        }),
        (lambda r: r.url.path.endswith("/pulls/search"), 200, {
            "items": [{
                "repositoryId": 101, "repo": "Weave-B2B/weave-msa", "number": 104,
                "title": "feat(WEAVE-10): GitHub 연동", "body": "본문", "author": "dev1",
                "state": "merged", "isDraft": False, "createdAt": "2026-12-01T10:00:00Z",
                "mergedAt": "2026-12-02T10:00:00Z", "headBranch": "feat/WEAVE-10",
                "baseBranch": "dev", "url": "https://github.com/Weave-B2B/weave-msa/pull/104",
            }],
            "searchedRepos": ["Weave-B2B/weave-msa"],
            "totalCount": 1, "returnedCount": 1, "hasNextPage": False, "incompleteResults": False, "truncated": False,
        }),
        (lambda r: r.url.path.endswith("/pulls/104/files"), 200, {
            "items": [{"filePath": "change-service/src/main/java/com/weave/A.java", "changeType": "added", "additions": 50, "deletions": 0}],
            "repo": "Weave-B2B/weave-msa", "pullNumber": 104, "returnedCount": 1, "hasNextPage": False,
        }),
        (lambda r: r.url.path.endswith("/pulls/104/reviews"), 200, {
            "items": [{"reviewId": 1, "reviewer": "rev1", "submittedAt": "2026-12-01T15:00:00Z", "reviewState": "APPROVED", "prReference": "Weave-B2B/weave-msa#104"}],
            "repo": "Weave-B2B/weave-msa", "pullNumber": 104, "returnedCount": 1, "hasNextPage": False,
        }),
        (lambda r: r.url.path.endswith("/pulls/104/commits"), 200, {
            "items": [{"repositoryId": 101, "repo": "Weave-B2B/weave-msa", "sha": "abcdef123456",
                       "message": "WEAVE-10 implement", "author": "dev1", "authoredAt": "2026-12-01T11:00:00Z"}],
            "repo": "Weave-B2B/weave-msa", "returnedCount": 1, "hasNextPage": False, "truncated": False,
        }),
    ])
    src = build_backend_github_source(
        base_url="http://change:8080",
        service_token="tok",
        actor_member_id="actor-1",
        project_id="proj-1",
        transport=transport,
    )
    assert src is not None
    assert src.github_repos == ("Weave-B2B/weave-msa",)

    tools = WorkActivityTools(src, budget=10)
    prs = tools.search_pull_requests(issue_key="WEAVE-10")
    assert len(prs) == 1
    assert prs[0].issue_keys == ["WEAVE-10"]

    files = tools.list_pr_files("Weave-B2B/weave-msa", 104)
    assert files[0].file_path.endswith("A.java")
    reviews = tools.list_pr_reviews("Weave-B2B/weave-msa", 104)
    assert reviews[0].review_state == "APPROVED"
    commits = tools.list_pr_commits("Weave-B2B/weave-msa", 104)
    assert commits[0].sha == "abcdef123456"

    with pytest.raises(WorkActivityError) as exc:
        tools.get_pull_request("Other/secret-repo", 1)
    assert exc.value.code == "not_allowed"


def test_factory_combinations_and_partial_failure(monkeypatch):
    fake_jira = FakeWorkActivitySource({
        "jira_projects": ["TRIP"],
        "github_repos": [],
        "issues": [{"key": "TRIP-1", "title": "로그인", "status": "Done", "status_category": "done"}],
    })
    fake_gh = FakeWorkActivitySource({
        "jira_projects": [],
        "github_repos": ["Weave-B2B/weave-msa"],
        "pull_requests": [{"repo": "Weave-B2B/weave-msa", "number": 1, "title": "TRIP-1 PR", "state": "merged"}],
    })

    # 1) Both connected -> CompositeWorkActivitySource
    monkeypatch.setattr("app.integrations.work_activity.factory._build_jira_source", lambda *a, **kw: fake_jira)
    monkeypatch.setattr("app.integrations.work_activity.factory._build_github_source", lambda *a, **kw: fake_gh)
    src = build_work_activity_source(SimpleNamespace(work_activity_source="backend"), project_id="p1", actor_member_id="a1")
    assert isinstance(src, CompositeWorkActivitySource)
    assert src.jira_projects == ("TRIP",)
    assert src.github_repos == ("Weave-B2B/weave-msa",)

    # 2) Jira only
    monkeypatch.setattr("app.integrations.work_activity.factory._build_github_source", lambda *a, **kw: None)
    assert build_work_activity_source(SimpleNamespace(work_activity_source="backend"), project_id="p1", actor_member_id="a1") is fake_jira

    # 3) GitHub only (even if Jira fails)
    def fail_jira(*a, **kw):
        raise WorkActivityError("unavailable", "jira down")
    monkeypatch.setattr("app.integrations.work_activity.factory._build_jira_source", fail_jira)
    monkeypatch.setattr("app.integrations.work_activity.factory._build_github_source", lambda *a, **kw: fake_gh)
    assert build_work_activity_source(SimpleNamespace(work_activity_source="backend"), project_id="p1", actor_member_id="a1") is fake_gh

    # 4) Neither connected
    monkeypatch.setattr("app.integrations.work_activity.factory._build_jira_source", lambda *a, **kw: None)
    monkeypatch.setattr("app.integrations.work_activity.factory._build_github_source", lambda *a, **kw: None)
    assert build_work_activity_source(SimpleNamespace(work_activity_source="backend"), project_id="p1", actor_member_id="a1") is None


def test_matching_deduplication_and_analytics_tools():
    src = FakeWorkActivitySource({
        "jira_projects": ["TRIP"],
        "github_repos": ["Weave-B2B/weave-msa", "Weave-B2B/weave-frontend"],
        "issues": [
            {"key": "TRIP-10", "title": "접근성 필터 구현", "status": "In Progress", "status_category": "in_progress", "assignee": "김개발", "updated_at": "2026-12-05T10:00:00Z"},
            {"key": "TRIP-11", "title": "기존 인증 개선", "status": "Done", "status_category": "done", "assignee": "이백엔", "updated_at": "2026-10-01T10:00:00Z"},
        ],
        "pull_requests": [
            {
                "repo": "Weave-B2B/weave-msa", "number": 104, "title": "feat(TRIP-10): 접근성 필터 API",
                "state": "merged", "author": "dev1", "created_at": "2026-12-01T10:00:00Z",
                "merged_at": "2026-12-02T10:00:00Z", "issue_keys": ["TRIP-10"],
                "changed_files": ["change-service/src/main/java/Filter.java"], "additions": 100, "deletions": 10,
                "commit_messages": ["TRIP-10 add filter API"],
            },
            {
                "repo": "Weave-B2B/weave-frontend", "number": 52, "title": "feat: 접근성 필터 화면",
                "state": "open", "author": "dev2", "created_at": "2026-12-03T10:00:00Z",
                "changed_files": ["src/features/FilterView.tsx"], "additions": 80, "deletions": 5,
            },
        ],
        "commits": [
            {"repo": "Weave-B2B/weave-msa", "sha": "1111aaaa", "message": "TRIP-10 add filter API", "author": "dev1", "authored_at": "2026-12-01T11:00:00Z"},
        ],
        "worklogs": [
            {"issue_key": "TRIP-10", "worklog_id": "w1", "author": "김개발", "time_spent_seconds": 28800, "time_spent_hours": 8.0, "started_at": "2026-12-02T09:00:00Z"},
            {"issue_key": "TRIP-11", "worklog_id": "w2", "author": "이백엔", "time_spent_seconds": 14400, "time_spent_hours": 4.0, "started_at": "2026-09-25T09:00:00Z"},
        ],
        "reviews": [
            {"review_id": 1, "reviewer": "rev1", "submitted_at": "2026-12-01T14:00:00Z", "review_state": "APPROVED", "pr_reference": "Weave-B2B/weave-msa#104"},
        ],
    })
    tools = WorkActivityTools(src, budget=20)

    by_issue = find_github_activity_by_issue(tools, "TRIP-10")
    assert len(by_issue["pull_requests"]) == 1
    assert by_issue["links"][0]["link_type"] == "explicit_reference"

    related = find_related_feature_activity(tools, "접근성 필터", issue_keys=["TRIP-10"])
    assert len(related["explicit_pull_requests"]) == 1
    assert len(related["inferred_candidate_pull_requests"]) == 1

    # Deduplication
    assert len(deduplicate_pull_requests([src.pull_requests[0], src.pull_requests[0]])) == 1
    assert len(deduplicate_commits([src.commits[0], src.commits[0]])) == 1

    summary = get_feature_activity_summary(
        issues=list(src.issues.values()),
        pull_requests=src.pull_requests,
        commits=src.commits,
        worklogs=src.worklogs,
    )
    assert summary["pull_request_count"] == 2
    assert summary["merged_pr_count"] == 1
    assert summary["open_pr_count"] == 1
    assert summary["recorded_effort_hours"] == 12.0

    footprint = analyze_change_footprint(src.pull_requests)
    assert footprint["work_areas"]["BE"] == 1
    assert footprint["work_areas"]["FE"] == 1
    assert footprint["additions"] == 180

    cycle = calculate_pr_cycle_time(
        src.pull_requests,
        reviews_by_pr={"Weave-B2B/weave-msa#104": src.reviews},
        now=datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc),
    )
    assert cycle["avg_hours_to_merge"] == 24.0
    assert cycle["avg_hours_to_first_review"] == 4.0

    dev_act = calculate_development_activity(pull_requests=src.pull_requests, commits=src.commits)
    assert dev_act["commit_count"] == 1
    assert dev_act["active_days_count"] == 3

    cmp_res = compare_jira_github_status(list(src.issues.values()), src.pull_requests)
    cats = {c["issue_key"]: c["category"] for c in cmp_res["comparisons"]}
    assert cats["TRIP-10"] == "jira_open_pr_merged"
    assert cats["TRIP-11"] == "jira_done_no_github"

    effort = calculate_feature_effort(list(src.issues.values()), src.worklogs, pull_requests=src.pull_requests, commits=src.commits)
    assert effort["recorded_hours"] == 12.0
    assert effort["quality_samples"]["valid_count"] == 1  # TRIP-11만 done+worklog
    assert effort["quality_samples"]["excluded_count"] == 1  # TRIP-10은 미완료


def test_effort_quality_recency_and_historical_selection():
    stale_issue = JiraIssue(key="TRIP-99", title="오래된 미완료", status="In Progress", status_category="in_progress", updated_at="2026-09-01T00:00:00Z")
    now = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
    rec = assess_activity_recency(stale_issue, last_activity_at=stale_issue.updated_at, query_complete=True, now=now)
    assert rec["classification"] == "stale_suspected"

    indeterminate = assess_activity_recency(stale_issue, last_activity_at=stale_issue.updated_at, query_complete=False, now=now)
    assert indeterminate["classification"] == "indeterminate"

    cancelled = JiraIssue(key="TRIP-100", title="취소됨", status="Cancelled", status_category="done")
    wl = [JiraWorklog(issue_key="TRIP-100", worklog_id="w9", time_spent_seconds=3600, time_spent_hours=1.0)]
    samples = select_historical_effort_samples([stale_issue, cancelled], wl, query_complete=True)
    assert samples["valid_count"] == 0
    assert samples["excluded_count"] == 2

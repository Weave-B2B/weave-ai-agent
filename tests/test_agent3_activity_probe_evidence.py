"""조사 단계가 공수 비교 근거(비슷한 완료 작업의 투입시간·변경 규모)를 산정까지 넘기는지 확인한다."""
import json
from types import SimpleNamespace

from app.agents.agent3.activity_effort import activity_evidence
from app.agents.agent3.activity_probe import PROBE_SYSTEM, ActivityProbe, ProbeStep
from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools
from app.integrations.work_activity.fake import FakeWorkActivitySource

REPO, OTHER = "example/api", "example/web"


class BackendLikeSource(FakeWorkActivitySource):
    """Backend처럼 검색 결과에는 투입시간이 없고, PR 검색·상세에는 변경 파일이 없다."""

    def _bare(self, pr):
        return pr.model_copy(update={"changed_files": [], "changed_file_details": []})

    def search_jira_issues(self, query, **kw):
        return [i.model_copy(update={"time_spent_hours": None}) for i in super().search_jira_issues(query, **kw)]

    def search_pull_requests(self, query="", **kw):
        return [self._bare(p) for p in super().search_pull_requests(query, **kw)]

    def get_pull_request(self, repo, pull_number, **kw):
        return self._bare(super().get_pull_request(repo, pull_number, **kw))


def source():
    files = [{"file_path": "src/Approval.java", "change_type": "modified", "additions": 40, "deletions": 5},
             {"file_path": "db/V2.sql", "change_type": "added", "additions": 12, "deletions": 0}]
    return BackendLikeSource({
        "jira_projects": ["TRIP"], "github_repos": [REPO, OTHER],
        "issues": [{"key": "TRIP-1", "title": "정산 승인 API", "status": "완료", "status_category": "done", "time_spent_hours": 14},
                   {"key": "TRIP-2", "title": "환불 승인 API", "status": "완료", "status_category": "done"}],
        "pull_requests": [{"repo": REPO, "number": 7, "title": "정산 승인 API", "state": "merged"},
                          {"repo": OTHER, "number": 7, "title": "정산 승인 화면", "state": "merged"}],
        "pr_files": {f"{REPO}#7": files, f"{OTHER}#7": files[:1]},
    })


def probe(*steps):
    calls, steps = [], list(steps)

    def complete(**kw):
        calls.append(json.loads(kw["user"]))
        return SimpleNamespace(parsed=ProbeStep(thought="조사", **steps.pop(0)))
    snap = ActivityProbe(SimpleNamespace(complete_structured=complete), WorkActivityTools(source())).run([{"text": "승인 변경"}])
    return snap, [h["result"] for h in calls[-1]["history"]]


def test_done_issue_hours_reach_estimation_after_detail_lookup():
    snap, results = probe({"action": "search_jira_issues", "query": "승인", "status_category": "done"},
                          {"action": "get_jira_issue", "key": "TRIP-1"}, {"action": "get_jira_issue", "key": "TRIP-2"},
                          {"action": "finish", "relevant_keys": ["TRIP-1", "TRIP-2"]})
    assert results[1]["spent_hours"] == 14 and results[2]["spent_hours"] == "기록 없음"
    assert [(r["id"], r["spent_hours"]) for r in activity_evidence(snap)["actual_records"]] == [("jira-TRIP-1", 14)]


def test_files_opened_from_search_result_become_code_evidence():
    snap, _ = probe({"action": "search_pull_requests", "query": "승인"},
                    {"action": "list_pr_files", "repo": REPO, "pull_number": 7},
                    {"action": "search_pull_requests", "query": "정산"},   # 다시 검색해도 파일 목록을 잃지 않는다
                    {"action": "finish", "relevant_prs": [f"{REPO}#7", f"{OTHER}#7"]})
    row, other = activity_evidence(snap)["code_evidence"]                # 고르기만 한 PR(example/web)은 서버가 파일을 연다
    assert other["id"] == f"pr-{OTHER}#7" and other["changed_files"] == ["src/Approval.java"]
    assert row["id"] == f"pr-{REPO}#7" and row["changed_files"] == ["src/Approval.java", "db/V2.sql"]
    assert (row["changed_file_count"], row["additions"], row["deletions"]) == (2, 52, 5)


def test_auto_open_failure_keeps_the_investigation(monkeypatch):
    def down(*a, **k):
        raise WorkActivityError("unavailable", "조회 실패")
    monkeypatch.setattr(BackendLikeSource, "list_pr_files", down)
    snap, _ = probe({"action": "search_pull_requests", "query": "승인"}, {"action": "finish", "relevant_prs": [f"{REPO}#7"]})
    assert [p.ref for p in snap.pull_requests] == [f"{REPO}#7"] and activity_evidence(snap)["code_evidence"] == []


def test_files_survive_later_detail_lookup():
    snap, _ = probe({"action": "search_pull_requests", "query": "승인"},
                    {"action": "list_pr_files", "repo": REPO, "pull_number": 7},
                    {"action": "get_pull_request", "repo": REPO, "pull_number": 7}, {"action": "finish"})
    assert activity_evidence(snap)["code_evidence"][0]["changed_file_count"] == 2


def test_opened_pr_survives_when_steps_run_out(monkeypatch):
    monkeypatch.setattr(ActivityProbe, "max_steps", 2)
    snap, _ = probe({"action": "search_pull_requests", "query": "승인"}, {"action": "list_pr_files", "repo": REPO, "pull_number": 7})
    assert [r["id"] for r in activity_evidence(snap)["code_evidence"]] == [f"pr-{REPO}#7"]


def test_partial_file_page_does_not_claim_total_lines():
    tools = WorkActivityTools(source())
    tools.search_pull_requests("승인")
    tools.list_pr_files(REPO, 7, per_page=1)
    assert tools._seen_prs[(REPO, 7)].additions is None


def test_related_search_shows_issue_keys_and_prompt_asks_for_similar_done_work():
    _, results = probe({"action": "find_related_feature_activity", "query": "승인"}, {"action": "finish"})
    assert {i["key"] for i in results[0]["jira_issues"]} == {"TRIP-1", "TRIP-2"}
    assert "비슷한 완료 작업" in PROBE_SYSTEM and "get_jira_issue로 열어 spent_hours" in PROBE_SYSTEM

"""조사 단계의 여러 조회 방식: 모델 왕복은 줄이고, 조회 실행·상한·실패 처리는 기존과 같은 경로를 쓴다."""
import json
from types import SimpleNamespace

from app.agents.agent3.activity_effort import activity_evidence
from app.agents.agent3.activity_probe import (
    PROBE_BATCH_SYSTEM, PROBE_SYSTEM, ActivityProbe, ProbeBatch, ProbeStep,
)
from app.core.config import Settings
from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools
from app.integrations.work_activity.fake import FakeWorkActivitySource

REPO = "example/api"
TARGETS = [{"number": 1, "text": "정산 승인 변경"}]


def source(**overrides):
    files = [{"file_path": "src/Approval.java", "change_type": "modified", "additions": 40, "deletions": 5}]
    data = {
        "jira_projects": ["TRIP"], "github_repos": [REPO],
        "issues": [{"key": "TRIP-1", "title": "정산 승인 API", "status": "완료", "status_category": "done", "time_spent_hours": 14},
                   {"key": "TRIP-2", "title": "환불 승인 API", "status": "완료", "status_category": "done"}],
        "pull_requests": [{"repo": REPO, "number": 7, "title": "정산 승인 API", "state": "merged"}],
        "pr_files": {f"{REPO}#7": files},
    }
    data.update(overrides)
    return FakeWorkActivitySource(data)


class ScriptedLlm:
    def __init__(self, steps):
        self.steps, self.calls = list(steps), []

    def complete_structured(self, **kw):
        self.calls.append({"user": json.loads(kw["user"]), "schema": kw["schema"], "tool_name": kw["tool_name"],
                           "system": kw["system"]})
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return SimpleNamespace(parsed=kw["schema"](thought="조사", **step))


def run(steps, *, batch_size=3, tools=None):
    llm = ScriptedLlm(steps)
    tools = tools or WorkActivityTools(source())
    snap = ActivityProbe(llm, tools, batch_size=batch_size).run(TARGETS)
    return snap, llm, tools


def test_independent_lookups_share_one_model_call_and_keep_evidence():
    snap, llm, tools = run([
        {"lookups": [{"action": "search_jira_issues", "query": "승인", "status_category": "done"},
                     {"action": "search_pull_requests", "query": "승인"}]},
        {"lookups": [{"action": "get_jira_issue", "key": "TRIP-1"},
                     {"action": "list_pr_files", "repo": REPO, "pull_number": 7}]},
        {"finish": True, "relevant_keys": ["TRIP-1"], "relevant_prs": [f"{REPO}#7"]},
    ])
    assert len(llm.calls) == 3 and tools.calls == 4                       # 기존 방식이면 모델 호출 5회
    assert {c["tool_name"] for c in llm.calls} == {"choose_activity_lookups"}
    assert all(c["schema"] is ProbeBatch and c["system"] == PROBE_BATCH_SYSTEM for c in llm.calls)
    history = llm.calls[-1]["user"]["history"]
    assert [h["action"] for h in history] == ["search_jira_issues", "search_pull_requests", "get_jira_issue", "list_pr_files"]
    evidence = activity_evidence(snap)
    assert [(r["id"], r["spent_hours"]) for r in evidence["actual_records"]] == [("jira-TRIP-1", 14)]
    assert [r["id"] for r in evidence["code_evidence"]] == [f"pr-{REPO}#7"]
    assert llm.calls[0]["user"]["max_lookups"] == 3 and llm.calls[0]["user"]["steps_left"] == ActivityProbe.batch_max_steps


def test_solo_tool_mixed_with_others_is_skipped_without_spending_budget():
    _, llm, tools = run([
        {"lookups": [{"action": "search_jira_issues", "query": "승인"},
                     {"action": "find_related_feature_activity", "query": "승인"}]},
        {"lookups": [{"action": "find_related_feature_activity", "query": "승인"}]},   # 단독이면 실행한다
        {"finish": True},
    ])
    first, skipped, alone = llm.calls[-1]["user"]["history"]
    assert "results" in first["result"] and "skipped" in skipped["result"]
    assert "jira_issues" in alone["result"]
    assert tools.calls > 1


def test_lookups_beyond_batch_size_are_skipped():
    _, llm, tools = run([
        {"lookups": [{"action": "search_jira_issues", "query": "승인"},
                     {"action": "search_jira_issues", "query": "정산"},
                     {"action": "search_pull_requests", "query": "승인"}]},
        {"finish": True},
    ], batch_size=2)
    history = llm.calls[-1]["user"]["history"]
    assert tools.calls == 2 and "skipped" in history[2]["result"]
    assert llm.calls[0]["user"]["max_lookups"] == 2


def test_last_step_finishes_with_chosen_evidence_instead_of_looking_up(monkeypatch):
    monkeypatch.setattr(ActivityProbe, "batch_max_steps", 2)
    snap, llm, tools = run([
        {"lookups": [{"action": "search_jira_issues", "query": "승인"}]},
        {"lookups": [{"action": "search_pull_requests", "query": "승인"}], "relevant_keys": ["TRIP-2"]},
    ])
    assert len(llm.calls) == 2 and llm.calls[1]["user"]["steps_left"] == 1
    assert tools.calls == 1                                               # 마지막 단계의 조회는 실행하지 않는다
    assert [i.key for i in snap.issues] == ["TRIP-2"]


def test_budget_exhaustion_makes_next_step_the_last_one():
    tools = WorkActivityTools(source(), budget=2)
    snap, llm, _ = run([
        {"lookups": [{"action": "search_jira_issues", "query": "승인"},
                     {"action": "search_pull_requests", "query": "승인"},
                     {"action": "search_jira_issues", "query": "정산"}]},
        {"lookups": [{"action": "get_jira_issue", "key": "TRIP-1"}], "relevant_keys": ["TRIP-1"]},
    ], tools=tools)
    assert len(llm.calls) == 2 and llm.calls[1]["user"]["steps_left"] == 1
    assert "error" in llm.calls[1]["user"]["history"][-1]["result"]
    assert [i.key for i in snap.issues] == ["TRIP-1"]                     # 상한에 걸려도 고른 근거는 남는다


def test_single_source_outage_stops_with_reason_like_before(monkeypatch):
    def down(*a, **k):
        raise WorkActivityError("unavailable", "연결 실패")
    jira_only = source(github_repos=[], pull_requests=[], pr_files={})
    monkeypatch.setattr(type(jira_only), "search_jira_issues", down)
    snap, llm, _ = run([{"lookups": [{"action": "search_jira_issues", "query": "승인"},
                                     {"action": "get_jira_issue", "key": "TRIP-1"}]}],
                       tools=WorkActivityTools(jira_only))
    assert snap.empty and "연결 실패" in snap.unavailable_reason and len(llm.calls) == 1


def test_partial_outage_is_recorded_not_treated_as_empty(monkeypatch):
    def down(*a, **k):
        raise WorkActivityError("unavailable", "GitHub 연결 실패")
    both = source()
    monkeypatch.setattr(type(both), "search_pull_requests", down)
    snap, llm, _ = run([
        {"lookups": [{"action": "search_pull_requests", "query": "승인"},
                     {"action": "get_jira_issue", "key": "TRIP-1"}]},
        {"finish": True},
    ], tools=WorkActivityTools(both))
    history = llm.calls[-1]["user"]["history"]
    assert history[0]["result"] == {"unavailable": "GitHub 연결 실패"} and "spent_hours" in history[1]["result"]
    assert "일부 진행 자료 조회 제한" in snap.unavailable_reason and [i.key for i in snap.issues] == ["TRIP-1"]


def test_model_failure_keeps_what_was_read():
    snap, _, _ = run([{"lookups": [{"action": "get_jira_issue", "key": "TRIP-1"}]}, RuntimeError("timeout")])
    assert [i.key for i in snap.issues] == ["TRIP-1"] and snap.unavailable_reason is None


def test_batch_size_one_keeps_the_original_single_lookup_contract():
    calls = []

    def complete(**kw):
        calls.append(kw)
        return SimpleNamespace(parsed=ProbeStep(thought="조사", action="finish"))
    ActivityProbe(SimpleNamespace(complete_structured=complete), WorkActivityTools(source())).run(TARGETS)
    assert calls[0]["schema"] is ProbeStep and calls[0]["system"] == PROBE_SYSTEM
    assert calls[0]["tool_name"] == "choose_activity_lookup" and "max_lookups" not in json.loads(calls[0]["user"])


def test_setting_defaults_to_original_behavior():
    assert Settings.model_fields["agent3_probe_batch_size"].default == 1
    assert "한 번에 도구 하나만" not in PROBE_BATCH_SYSTEM and "max_lookups" in PROBE_BATCH_SYSTEM

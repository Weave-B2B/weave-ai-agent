"""Unit & integration tests for non-blocking AI orchestration real-time progress reporting."""
from __future__ import annotations

import concurrent.futures as cf
import contextvars
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from app.agents.agent3.activity_probe import ActivityProbe, ProbeStep
from app.integrations.work_activity.base import WorkActivityTools
from app.integrations.work_activity.fake import FakeWorkActivitySource
from app.llm.fake import FakeLlm
from app.orchestration.http_run_coordination import HttpCoordinatedRunStateClient
from app.orchestration.progress import (
    RunProgressReporter,
    emit_progress,
    format_doc_display_name,
    progress_scope,
    progress_tool_call,
    use_progress_reporter,
)


def test_format_doc_display_name_prefers_korean_doc_type_for_codes():
    assert format_doc_display_name({"doc_type": "functional_spec", "title": "FSP-WV-001-v1.0"}) == (
        "기능명세서",
        "기능명세서 (FSP-WV-001-v1.0)",
    )
    assert format_doc_display_name({"doc_type": "contract", "title": "CTR-WV-001-v1.0"}) == (
        "계약서",
        "계약서 (CTR-WV-001-v1.0)",
    )
    assert format_doc_display_name({"doc_type": "sow", "title": "Weave 과업범위기술서"}) == (
        "Weave 과업범위기술서",
        "과업지시서(SOW) · Weave 과업범위기술서",
    )


def test_reporter_batches_non_blocking_and_isolates_sender_errors():
    sent_batches: list[list[dict]] = []

    def flaky_sender(batch: list[dict]):
        sent_batches.append(batch)
        if len(sent_batches) == 1:
            raise RuntimeError("transient network failure")

    reporter = RunProgressReporter(flaky_sender, run_id="run-123", flush_interval=0.05, max_batch=2)
    with use_progress_reporter(reporter):
        with progress_scope(stage_id="assess_scope", agent_id="agent2", agent_execution_id="exec-1", attempt=1):
            emit_progress("tool_start", "검색 시작", icon_type="search", tool_name="search_docs")
            emit_progress("tool_done", "검색 완료", icon_type="search", tool_name="search_docs", status="completed")
            time.sleep(0.08)
            emit_progress("llm_start", "판단 중", icon_type="analysis")

    assert len(sent_batches) >= 2
    flat = [ev for b in sent_batches for ev in b]
    assert [ev["sequence"] for ev in flat] == [1, 2, 3]
    assert all(ev["run_id"] == "run-123" and ev["stage_id"] == "assess_scope" for ev in flat)


def test_progress_context_propagates_to_threadpool_workers_and_sanitizes_payload():
    batches: list[list[dict]] = []
    reporter = RunProgressReporter(lambda b: batches.append(b), run_id="run-pool", flush_interval=0.05)

    def worker(idx: int):
        with progress_scope(item_label=f"R{idx} · 기능 {idx}"):
            with progress_tool_call(
                "search_docs",
                f"계약 문서에서 '검색어-{idx}'를 검색하고 있어요.",
                icon_type="search",
                args_summary={
                    "query": f"검색어-{idx}",
                    "raw_prompt": "SHOULD_BE_STRIPPED",
                    "thought": "SHOULD_BE_STRIPPED",
                },
                done_message=lambda r: f"관련 계약 조항 {r.get('count', 0)}건을 발견했어요.",
            ) as tr:
                tr["result_summary"] = {"count": idx + 1, "secret_body": "SHOULD_BE_STRIPPED"}

    with use_progress_reporter(reporter):
        with progress_scope(stage_id="assess_scope", agent_id="agent2", agent_execution_id="exec-p"):
            with cf.ThreadPoolExecutor(max_workers=2) as ex:
                futs = [ex.submit(contextvars.copy_context().run, worker, i) for i in (1, 2)]
                for f in futs:
                    f.result()

    events = [ev for b in batches for ev in b]
    assert len(events) == 4
    for ev in events:
        assert "raw_prompt" not in json.dumps(ev, ensure_ascii=False)
        assert "secret_body" not in json.dumps(ev, ensure_ascii=False)
        assert "thought" not in json.dumps(ev, ensure_ascii=False)
        assert ev["args_summary"]["item_label"].startswith("R")
    pair_ids = {ev["tool_call_id"] for ev in events}
    assert len(pair_ids) == 2 and None not in pair_ids


def test_activity_probe_emits_jira_and_github_events():
    batches: list[list[dict]] = []
    reporter = RunProgressReporter(lambda b: batches.append(b), run_id="run-probe", flush_interval=0.05)
    llm = FakeLlm([
        ProbeStep(thought="Search Jira", action="search_jira_issues", query="로그인").model_dump(),
        ProbeStep(thought="Search PR", action="search_pull_requests", query="login").model_dump(),
        ProbeStep(thought="Done", action="finish", relevant_keys=[], relevant_prs=[]).model_dump(),
    ])
    source = FakeWorkActivitySource({
        "jira_projects": ["TRIP"],
        "github_repos": ["org/repo"],
        "issues": [{"key": "TRIP-1", "title": "로그인 개선", "status": "Done", "status_category": "done"}],
        "pull_requests": [{"repo": "org/repo", "number": 12, "title": "login fix", "state": "merged"}],
    })
    probe = ActivityProbe(llm, WorkActivityTools(source), batch_size=1)

    with use_progress_reporter(reporter):
        with progress_scope(stage_id="estimate_impact", agent_id="agent3", agent_execution_id="exec-3"):
            probe.run([{"number": 1, "text": "로그인 기능 개선"}])

    events = [ev for b in batches for ev in b]
    icons = [ev["icon_type"] for ev in events]
    assert "jira" in icons
    assert "github" in icons
    assert any("Jira에서 '로그인'" in ev["message"] for ev in events)
    assert any("GitHub에서 'login'" in ev["message"] for ev in events)


def test_http_client_append_progress_posts_to_internal_endpoint():
    recorded: list[tuple[str, str, dict, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append((
            request.method,
            request.url.path,
            dict(request.headers),
            json.loads(request.content.decode("utf-8")),
        ))
        return httpx.Response(200, json={"accepted": 1})

    http = httpx.Client(base_url="http://backend.local", transport=httpx.MockTransport(handler))
    client = HttpCoordinatedRunStateClient(
        "http://backend.local", "secret-tok", "member-1", coordination_enabled=True, http=http
    )
    client.append_progress("run-abc", [{"event_id": "e1", "message": "테스트"}])
    assert len(recorded) == 1
    method, path, headers, body = recorded[0]
    assert method == "POST"
    assert path == "/internal/v1/runs/run-abc/progress"
    assert headers["x-internal-token"] == "secret-tok"
    assert headers["x-actor-member-id"] == "member-1"
    assert body == {"events": [{"event_id": "e1", "message": "테스트"}]}


def test_supervisor_run_emits_structured_progress_events_end_to_end():
    import copy
    from test_agent2_orchestrator_adapter import CountingAgent
    from test_agent3_agent import a3_payload as _  # noqa: F401
    from app.agents.agent3.agent import LlmAgent3
    from app.agents.agent3.workflow import FAKE_EMAIL
    from app.agents.base import AgentSet
    from app.agents.fixture import FixtureAgent1, load_chain
    from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
    from app.orchestration.run_state import RunInputs
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    from schema.schemas import Agent1Input

    chain = load_chain()
    inp = Agent1Input.model_validate(chain["CR-A-001"]["agent1_input"])
    state = FakeCoordinatedRunStateClient()
    state.create_run("run-e2e", RunInputs(agent1_input=inp, rate_card_id="RC-SYNTH-2026H2-v1"))
    workers = AgentSet(FixtureAgent1(chain), CountingAgent("CR-A-001"), LlmAgent3(FakeLlm([])))
    decisions = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "범위 확인"},
    ])
    runtime = RunSupervisorRuntime(state, workers, decisions, FakeLlm([copy.deepcopy(FAKE_EMAIL)]))
    runtime.step("run-e2e")
    runtime.step("run-e2e")

    events = state.get_progress("run-e2e")
    assert events
    stage_ids = {ev["stage_id"] for ev in events}
    assert "analyze_request" in stage_ids
    assert "supervisor_decision" in stage_ids
    assert "assess_scope" in stage_ids
    assert any("Zipper 에이전트가" in ev["message"] for ev in events)

    # decision_start / decision_done 및 agent1_target_guard는 동일한 tool_call_id로 닫혀야 한다
    decisions = [ev for ev in events if ev["stage_id"] == "supervisor_decision"]
    assert len(decisions) >= 2
    assert decisions[0]["tool_call_id"] and decisions[0]["tool_call_id"] == decisions[-1]["tool_call_id"]
    assert decisions[-1]["status"] == "completed"

    guards = [ev for ev in events if ev["event_type"] == "agent1_target_guard"]
    assert len(guards) == 2
    assert guards[0]["tool_call_id"] and guards[0]["tool_call_id"] == guards[1]["tool_call_id"]
    assert guards[1]["status"] == "completed"



def test_progress_tool_call_uses_specific_error_message_and_preserves_exception():
    batches: list[list[dict]] = []
    reporter = RunProgressReporter(lambda b: batches.append(b), run_id="run-schedule", flush_interval=0.05)
    with use_progress_reporter(reporter):
        with progress_scope(stage_id="estimate_impact", agent_id="agent3"):
            with pytest.raises(ValueError, match="lookup failed"):
                with progress_tool_call(
                    "get_schedule", "계약 일정 확인 중", error_message="계약 일정을 확인하지 못했어요.",
                ):
                    raise ValueError("lookup failed")
    events = [ev for batch in batches for ev in batch]
    assert [event["status"] for event in events] == ["running", "failed"]
    assert events[-1]["message"] == "계약 일정을 확인하지 못했어요."
    assert events[0]["tool_call_id"] == events[-1]["tool_call_id"]

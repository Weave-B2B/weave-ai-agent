"""Tests for Phase 2-1 Jira calculation tools, dynamic tool loop, and multi-source workflow."""

from __future__ import annotations

from datetime import datetime, timezone

from app.agents.chat.jira_calc import (
    calculate_cycle_time,
    calculate_issue_effort,
    calculate_issue_progress,
)
from app.agents.chat.schemas import ChatAnswerRequest, ChatAnalysisContext
from app.agents.chat.workflow import run_chat_workflow
from app.integrations.work_activity.fake import FakeWorkActivitySource
from app.integrations.work_activity.models import JiraChangelogEntry, JiraIssue, JiraWorklog
from app.kb import loader
from app.llm.fake import FakeLlm


def _fake_jira_source() -> FakeWorkActivitySource:
    return FakeWorkActivitySource(
        {
            "jira_projects": ["WEAVE"],
            "components": ["Backend", "Frontend"],
            "issues": [
                {
                    "key": "WEAVE-30",
                    "title": "접근성 필터 에픽",
                    "issue_type": "Epic",
                    "status": "In Progress",
                    "status_category": "in_progress",
                    "assignee": "PM",
                    "components": ["Backend", "Frontend"],
                    "updated_at": "2026-12-05T10:00:00Z",
                    "url": "https://example.atlassian.net/browse/WEAVE-30",
                    "original_estimate_hours": 40.0,
                },
                {
                    "key": "WEAVE-31",
                    "title": "접근성 데이터 수집",
                    "issue_type": "Task",
                    "status": "Done",
                    "status_category": "done",
                    "assignee": "담당자 A",
                    "parent_key": "WEAVE-30",
                    "components": ["Backend"],
                    "updated_at": "2026-12-04T15:00:00Z",
                    "url": "https://example.atlassian.net/browse/WEAVE-31",
                    "original_estimate_hours": 16.0,
                    "remaining_estimate_hours": 0.0,
                    "time_spent_hours": 12.0,
                },
                {
                    "key": "WEAVE-32",
                    "title": "접근성 필터 UI 구현",
                    "issue_type": "Task",
                    "status": "In Progress",
                    "status_category": "in_progress",
                    "assignee": "담당자 B",
                    "parent_key": "WEAVE-30",
                    "components": ["Frontend"],
                    "updated_at": "2026-12-05T09:00:00Z",
                    "url": "https://example.atlassian.net/browse/WEAVE-32",
                    "original_estimate_hours": 16.0,
                    "remaining_estimate_hours": 10.0,
                    "time_spent_hours": 4.0,
                },
            ],
            "worklogs": [
                {
                    "issue_key": "WEAVE-31",
                    "worklog_id": "wl-1",
                    "author": "담당자 A",
                    "started_at": "2026-12-02T09:00:00+0900",
                    "time_spent_seconds": 43200,
                    "time_spent_hours": 12.0,
                },
                {
                    "issue_key": "WEAVE-31",
                    "worklog_id": "wl-1",  # duplicate worklog id
                    "author": "담당자 A",
                    "started_at": "2026-12-02T09:00:00+0900",
                    "time_spent_seconds": 43200,
                    "time_spent_hours": 12.0,
                },
                {
                    "issue_key": "WEAVE-32",
                    "worklog_id": "wl-2",
                    "author": "담당자 B",
                    "started_at": "2026-12-05T10:00:00+0900",
                    "time_spent_seconds": 14400,
                    "time_spent_hours": 4.0,
                },
            ],
            "changelogs": [
                {
                    "issue_key": "WEAVE-31",
                    "history_id": "h-1",
                    "author": "담당자 A",
                    "created_at": "2026-12-01T09:00:00+0900",
                    "field": "status",
                    "from_value": "To Do",
                    "to_value": "In Progress",
                },
                {
                    "issue_key": "WEAVE-31",
                    "history_id": "h-2",
                    "author": "담당자 A",
                    "created_at": "2026-12-02T09:00:00+0900",
                    "field": "status",
                    "from_value": "In Progress",
                    "to_value": "In Review",
                },
                {
                    "issue_key": "WEAVE-31",
                    "history_id": "h-3",
                    "author": "담당자 A",
                    "created_at": "2026-12-03T09:00:00+0900",
                    "field": "status",
                    "from_value": "In Review",
                    "to_value": "Done",
                },
            ],
        }
    )


def test_effort_calculator_deduplicates_worklogs_and_parent_child():
    src = _fake_jira_source()
    issues = list(src.issues.values())
    calc = calculate_issue_effort(issues, src.worklogs)
    # Parent WEAVE-30 (40h) excluded because children WEAVE-31, WEAVE-32 are present
    assert calc["original_estimate_hours"] == 32.0
    assert calc["worklog_count"] == 2
    assert calc["has_worklogs"] is True
    assert calc["recorded_hours"] == 16.0
    assert calc["recorded_md"] == 2.0
    assert calc["by_assignee"] == {"담당자 A": 12.0, "담당자 B": 4.0}


def test_effort_calculator_distinguishes_no_worklog_from_zero_hours():
    issue = JiraIssue(key="WEAVE-99", title="새 작업", status="To Do", status_category="todo")
    calc = calculate_issue_effort([issue], [])
    assert calc["has_worklogs"] is False
    assert calc["recorded_hours"] is None
    assert "Worklog가 없어" in calc["note"]


def test_progress_and_cycle_time_calculators():
    src = _fake_jira_source()
    prog = calculate_issue_progress([src.issues["WEAVE-31"], src.issues["WEAVE-32"]], total_truncated=True)
    assert prog["total"] == 2
    assert prog["completed"] == 1
    assert prog["inProgress"] == 1
    assert prog["completionRate"] == 50.0
    assert prog["truncated"] is True

    ct = calculate_cycle_time(
        "WEAVE-31",
        src.changelogs,
        now=datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc),
    )
    assert ct["hasChangelog"] is True
    assert ct["inProgressHours"] == 24.0
    assert ct["reviewHours"] == 24.0
    assert ct["cycleTimeHours"] == 48.0
    assert ct["reopened"] is False


def test_jira_qa_workflow_executes_tools_builds_presentation_and_filters_fake_keys():
    src = _fake_jira_source()
    llm = FakeLlm(
        responses=[
            {
                "resolved_question": "접근성 기능의 Jira 개발 진행 현황을 확인해 줘.",
                "required_sources": ["jira"],
                "intent": "development_progress",
                "out_of_scope": False,
                "doc_queries": [],
                "doc_types": [],
                "initial_jira_tools": [
                    {"tool": "search_jira_issues", "arguments": {"query": "접근성"}},
                ],
            },
            {
                "done": False,
                "next_tools": [
                    {"tool": "calculate_issue_progress", "arguments": {}},
                ],
            },
            {
                "done": True,
                "next_tools": [],
            },
            {
                "answer": "Jira에서 관련 작업 3건을 확인했어요! 1건이 완료됐고 2건이 진행 중이에요.",
                "has_sufficient_evidence": True,
                "document_citations": [],
                "context_citations": [],
                "jira_issue_keys": ["WEAVE-31", "WEAVE-32", "WEAVE-9999"],  # WEAVE-9999 is hallucinated
                "requested_visualizations": ["issue_progress", "issue_table"],
            },
        ]
    )
    req = ChatAnswerRequest(
        project_id="proj-1",
        change_request_id="cr-1",
        actor_member_id="member-1",
        question="접근성 개발 어디까지 됐어?",
        analysis_context=ChatAnalysisContext(cr_number="CR-60", title="접근성 필터"),
    )
    res = run_chat_workflow(req, llm, jira_source_override=src)
    assert res.used_jira is True
    assert res.route == "JIRA_QA"
    assert res.grounding_status == "GROUNDED"
    cited_keys = [c.reference_id for c in res.citations if c.source_type == "JIRA_ISSUE"]
    assert cited_keys == ["WEAVE-31", "WEAVE-32"]
    assert "WEAVE-9999" not in cited_keys
    assert [p.type for p in res.presentation] == ["issue_progress", "issue_table"]
    assert res.presentation[0].data["total"] == 3


def test_combined_contract_and_jira_parallel_execution():
    src = _fake_jira_source()
    loader.clear_remote()
    loader.register_remote(
        {
            "baselines": {
                "bl-1": {"project_id": "proj-1", "as_of": "2026-01-01", "document_ids": ["doc-1"], "failed_document_ids": []}
            },
            "documents": [
                {"doc_id": "doc-1", "project_id": "proj-1", "doc_type": "contract", "version": "doc-1", "version_no": 1, "title": "계약서"}
            ],
            "sections": [
                {
                    "doc_id": "doc-1",
                    "section_id": "sec-1",
                    "project_id": "proj-1",
                    "doc_type": "contract",
                    "doc_version": "doc-1",
                    "heading": "제1조",
                    "text": "접근성 기능은 별도 협의 대상이다.",
                    "page": 1,
                    "line_start": 1,
                    "line_end": 1,
                    "chunk_id": "chunk-1",
                    "extraction_version": "r2",
                }
            ],
        },
        overwrite=True,
    )
    try:
        llm = FakeLlm(
            responses=[
                {
                    "resolved_question": "계약서 범위와 Jira 개발 현황을 비교해 줘.",
                    "required_sources": ["document", "jira"],
                    "intent": "scope_vs_jira",
                    "out_of_scope": False,
                    "doc_queries": ["접근성"],
                    "doc_types": [],
                    "initial_jira_tools": [
                        {"tool": "get_jira_issue", "arguments": {"key": "WEAVE-31"}},
                    ],
                },
                {
                    "answer": "계약서 제1조상 별도 협의 대상이지만, Jira에서는 WEAVE-31 작업이 완료된 것으로 확인돼요.",
                    "has_sufficient_evidence": True,
                    "document_citations": [
                        {"doc_id": "doc-1", "section_id": "sec-1", "quote": "접근성 기능은 별도 협의 대상이다.", "explanation": "별도 합의가 필요한 항목이에요."}
                    ],
                    "context_citations": [],
                    "jira_issue_keys": ["WEAVE-31"],
                    "requested_visualizations": [],
                },
            ]
        )
        req = ChatAnswerRequest(
            project_id="proj-1",
            change_request_id="cr-1",
            baseline_id="bl-1",
            actor_member_id="member-1",
            question="계약서 범위와 Jira 개발 현황 비교해 줘",
            analysis_context=ChatAnalysisContext(cr_number="CR-60"),
        )
        res = run_chat_workflow(req, llm, jira_source_override=src)
        assert res.used_document_search is True
        assert res.used_jira is True
        assert res.grounding_status == "GROUNDED"
        source_types = {c.source_type for c in res.citations}
        assert "DOCUMENT" in source_types
        assert "JIRA_ISSUE" in source_types
    finally:
        loader.clear_remote()


def test_effort_filters_out_other_issue_worklogs_and_supports_period():
    issues = [
        JiraIssue(key="WEAVE-31", title="API", status="완료", status_category="done", components=["BE", "AI"]),
    ]
    worklogs = [
        JiraWorklog(issue_key="WEAVE-31", worklog_id="w1", author="김개발", started_at="2026-12-01T09:00:00+0900", time_spent_seconds=3600 * 4),
        JiraWorklog(issue_key="WEAVE-31", worklog_id="w2", author="김개발", started_at="2026-12-08T09:00:00+0900", time_spent_seconds=3600 * 8),
        # Different issue worklog must never be included
        JiraWorklog(issue_key="WEAVE-99", worklog_id="w99", author="박타인", started_at="2026-12-08T10:00:00+0900", time_spent_seconds=3600 * 10),
    ]
    res_all = calculate_issue_effort(issues, worklogs)
    assert res_all["recorded_hours"] == 12.0
    assert res_all["worklog_count"] == 2
    assert res_all["hasMultiComponentIssues"] is True
    assert res_all["by_component"]["BE"] == 12.0
    assert res_all["by_component"]["AI"] == 12.0

    res_period = calculate_issue_effort(issues, worklogs, since="2026-12-05", until="2026-12-10")
    assert res_period["recorded_hours"] == 8.0
    assert res_period["worklog_count"] == 1
    assert res_period["period"] == {"since": "2026-12-05", "until": "2026-12-10"}


def test_select_issues_does_not_fallback_to_all_when_key_missing():
    from app.agents.chat.jira_executor import JiraExecutionSession
    from app.agents.chat.schemas import JiraToolArgs, JiraToolCall
    from app.integrations.work_activity.base import WorkActivityTools

    src = _fake_jira_source()
    session = JiraExecutionSession(WorkActivityTools(src, budget=10))
    session.execute_call(JiraToolCall(tool="get_jira_issue", arguments=JiraToolArgs(key="WEAVE-31")))
    assert session._select_issues("WEAVE-999") == []

    res = session.execute_call(JiraToolCall(tool="calculate_issue_effort", arguments=JiraToolArgs(key="WEAVE-999")))
    assert res["status"] == "error"
    assert res["error_code"] == "not_found"
    assert "effort" not in session.calc_results


def test_partial_worklog_failure_and_pagination_cap():
    from app.agents.chat.jira_executor import JiraExecutionSession, WORKLOG_PAGE_CAP
    from app.agents.chat.schemas import JiraToolArgs, JiraToolCall
    from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools

    class _PartialFailSource(FakeWorkActivitySource):
        def get_jira_worklogs(self, key: str):
            if key == "WEAVE-32":
                raise WorkActivityError("unavailable", "Worklog API 오류")
            if key == "WEAVE-31":
                return [
                    JiraWorklog(issue_key="WEAVE-31", worklog_id=f"w-{i}", author="김개발", started_at="2026-12-01T09:00:00+0900", time_spent_seconds=3600)
                    for i in range(WORKLOG_PAGE_CAP)
                ]
            return []

    src = _PartialFailSource(
        {
            "jira_projects": ["WEAVE"],
            "issues": [
                {"key": "WEAVE-31", "title": "A", "status": "진행 중", "status_category": "in_progress"},
                {"key": "WEAVE-32", "title": "B", "status": "할 일", "status_category": "todo"},
            ],
        }
    )
    session = JiraExecutionSession(WorkActivityTools(src, budget=12))
    session.execute_call(JiraToolCall(tool="get_jira_issue", arguments=JiraToolArgs(key="WEAVE-31")))
    session.execute_call(JiraToolCall(tool="get_jira_issue", arguments=JiraToolArgs(key="WEAVE-32")))
    session.execute_call(JiraToolCall(tool="calculate_issue_effort", arguments=JiraToolArgs()))

    eff = session.calc_results["effort"]
    assert eff["worklogStatus"] == "partial_failure"
    assert eff["isPartial"] is True
    assert eff["failedIssueKeys"] == ["WEAVE-32"]
    assert eff["truncatedIssueKeys"] == ["WEAVE-31"]
    assert session.truncated is True


def test_cycle_time_computes_elapsed_current_stage_for_in_progress():
    from datetime import datetime, timezone, timedelta

    kst = timezone(timedelta(hours=9))
    entries = [
        JiraChangelogEntry(issue_key="WEAVE-33", created_at="2026-12-01T09:00:00+0900", field="status", from_value="할 일", to_value="진행 중"),
    ]
    now = datetime(2026, 12, 2, 9, 0, 0, tzinfo=kst)
    ct = calculate_cycle_time("WEAVE-33", entries, now=now)
    assert ct["completedAt"] is None
    assert ct["currentStage"] == "in_progress"
    assert ct["elapsedCurrentStageHours"] == 24.0
    assert ct["inProgressHours"] == 24.0


def test_progress_tracks_unknown_separately_and_partial_flag():
    issues = [
        JiraIssue(key="WEAVE-1", title="1", status="완료", status_category="done"),
        JiraIssue(key="WEAVE-2", title="2", status="미분류", status_category="unknown"),
    ]
    prog = calculate_issue_progress(issues, total_truncated=True, failed_count=1)
    assert prog["completed"] == 1
    assert prog["todo"] == 0
    assert prog["unknown"] == 1
    assert prog["partial"] is True
    assert "상한 도달" in prog["scopeLabel"]
    assert "상태 미확인 1건" in prog["scopeLabel"]


def test_jira_failure_grounding_and_related_issues_context():
    from app.integrations.work_activity.base import WorkActivityError

    class _FailingSource(FakeWorkActivitySource):
        def get_jira_issue(self, key: str):
            raise WorkActivityError("unavailable", "Jira 서버 오류")

    # 1. Jira-only failure must yield INSUFFICIENT_EVIDENCE and no presentations
    llm_fail = FakeLlm(
        responses=[
            {
                "resolved_question": "WEAVE-31 상태 알려줘",
                "required_sources": ["jira"],
                "intent": "issue_status",
                "out_of_scope": False,
                "doc_queries": [],
                "doc_types": [],
                "initial_jira_tools": [{"tool": "get_jira_issue", "arguments": {"key": "WEAVE-31"}}],
            },
            {
                "answer": "잘못 추측한 상태",
                "has_sufficient_evidence": True,
                "document_citations": [],
                "context_citations": [],
                "jira_issue_keys": ["WEAVE-31"],
                "requested_visualizations": ["issue_progress"],
            },
        ]
    )
    req = ChatAnswerRequest(
        project_id="proj-1",
        change_request_id="cr-1",
        actor_member_id="member-1",
        question="WEAVE-31 상태 알려줘",
        analysis_context=ChatAnalysisContext(cr_number="CR-60"),
    )
    res_fail = run_chat_workflow(
        req, llm_fail, jira_source_override=_FailingSource({"jira_projects": ["WEAVE"]})
    )
    assert res_fail.grounding_status == "INSUFFICIENT_EVIDENCE"
    assert res_fail.presentation == []
    assert "확인할 수 없" in res_fail.answer or "문제가 생겨" in res_fail.answer

    # 2. Related issues (blocks / parent / subtask) are passed into answer prompt context
    src = _fake_jira_source()
    llm_rel = FakeLlm(
        responses=[
            {
                "resolved_question": "WEAVE-31 연관/차단 작업 알려줘",
                "required_sources": ["jira"],
                "intent": "related_issues",
                "out_of_scope": False,
                "doc_queries": [],
                "doc_types": [],
                "initial_jira_tools": [{"tool": "get_related_issues", "arguments": {"key": "WEAVE-31"}}],
            },
            {
                "answer": "WEAVE-31은 WEAVE-32를 차단(blocks)하고 있어요.",
                "has_sufficient_evidence": True,
                "document_citations": [],
                "context_citations": [],
                "jira_issue_keys": ["WEAVE-31", "WEAVE-32"],
                "requested_visualizations": [],
            },
        ]
    )
    res_rel = run_chat_workflow(req, llm_rel, jira_source_override=src)
    assert res_rel.grounding_status == "GROUNDED"
    assert "WEAVE-32" in res_rel.answer
    # Verify related block was included in the answer LLM user prompt
    answer_call = llm_rel.calls[-1]
    assert "연관·선행·후행·차단 관계" in answer_call["user"]
    assert "상위(parent): WEAVE-30" in answer_call["user"]

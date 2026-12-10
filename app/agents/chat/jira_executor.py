"""Bounded dynamic Jira tool executor with strict allowlist, deduplication, and observability."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

from app.agents.chat.jira_calc import (
    calculate_cycle_time,
    calculate_issue_effort,
    calculate_issue_progress,
)
from app.agents.chat.prompts import TOOL_LOOP_SYSTEM
from app.agents.chat.schemas import JiraToolCall, ToolStepDecision
from app.core.config import settings
from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools
from app.integrations.work_activity.factory import build_work_activity_source
from app.integrations.work_activity.models import JiraChangelogEntry, JiraIssue, JiraWorklog
from app.llm.base import LlmClient

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 2
JIRA_CALL_BUDGET = 12


def _args_signature(tool_name: str, args: dict[str, Any]) -> str:
    clean = {k: v for k, v in args.items() if v is not None}
    return f"{tool_name}:{json.dumps(clean, sort_keys=True, ensure_ascii=False)}"


class JiraExecutionSession:
    """Tracks retrieved Jira entities, calculation outputs, and telemetry for one chat turn."""

    def __init__(self, tools: WorkActivityTools):
        self.tools = tools
        self.issues_by_key: dict[str, JiraIssue] = {}
        self.worklogs: list[JiraWorklog] = []
        self.changelogs: list[JiraChangelogEntry] = []
        self.related: list[dict[str, Any]] = []
        self.calc_results: dict[str, Any] = {}
        self.tool_logs: list[dict[str, Any]] = []
        self.seen_calls: set[str] = set()
        self.truncated = False

    def _record_issue(self, issue: JiraIssue) -> None:
        existing = self.issues_by_key.get(issue.key)
        # Prefer detailed issue over summary-only
        if existing is None or (existing.description is None and issue.description is not None):
            self.issues_by_key[issue.key] = issue

    def execute_call(self, call: JiraToolCall) -> dict[str, Any]:
        args = call.arguments.model_dump(exclude_none=True)
        sig = _args_signature(call.tool, args)
        if sig in self.seen_calls:
            return {"tool": call.tool, "status": "skipped_duplicate"}
        self.seen_calls.add(sig)

        t0 = time.monotonic()
        try:
            res_summary = self._dispatch(call.tool, args)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            entry = {"tool": call.tool, "status": "ok", "elapsed_ms": elapsed_ms, **res_summary}
            self.tool_logs.append(entry)
            return entry
        except WorkActivityError as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            entry = {"tool": call.tool, "status": "error", "error_code": exc.code, "message": exc.message, "elapsed_ms": elapsed_ms}
            self.tool_logs.append(entry)
            return entry

    def _dispatch(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "search_jira_issues":
            query = args.get("query") or ""
            limit = int(args.get("limit") or 10)
            rows = self.tools.search_jira_issues(
                query,
                status_category=args.get("status_category"),
                updated_since=args.get("updated_since"),
                limit=limit,
            )
            for r in rows:
                self._record_issue(r)
            if len(rows) >= limit:
                self.truncated = True
            return {"count": len(rows), "keys": [r.key for r in rows]}

        if tool_name == "get_jira_issue":
            key = args.get("key") or ""
            issue = self.tools.get_jira_issue(key)
            self._record_issue(issue)
            return {"key": issue.key, "status": issue.status}

        if tool_name == "get_epic_progress":
            epic_key = args.get("epic_key") or args.get("key") or ""
            prog = self.tools.get_epic_progress(epic_key)
            for ck in prog.child_keys[:10]:
                if ck not in self.issues_by_key:
                    try:
                        self._record_issue(self.tools.get_jira_issue(ck))
                    except WorkActivityError:
                        break
            self.calc_results["epic_progress"] = prog.model_dump()
            return {"epic_key": prog.epic_key, "child_count": len(prog.child_keys)}

        if tool_name == "list_project_components":
            cat = self.tools.list_project_components()
            for ep in cat.epics:
                self._record_issue(ep)
            self.calc_results["catalog"] = {"components": cat.components, "epic_keys": [e.key for e in cat.epics]}
            return {"components": len(cat.components), "epics": len(cat.epics)}

        if tool_name == "get_jira_worklogs":
            key = args.get("key") or ""
            rows = self.tools.get_jira_worklogs(key)
            self.worklogs.extend(rows)
            if key not in self.issues_by_key:
                try:
                    self._record_issue(self.tools.get_jira_issue(key))
                except WorkActivityError:
                    pass
            return {"key": key, "worklog_count": len(rows)}

        if tool_name == "get_jira_changelog":
            key = args.get("key") or ""
            rows = self.tools.get_jira_changelog(key)
            self.changelogs.extend(rows)
            if key not in self.issues_by_key:
                try:
                    self._record_issue(self.tools.get_jira_issue(key))
                except WorkActivityError:
                    pass
            return {"key": key, "changelog_count": len(rows)}

        if tool_name == "get_related_issues":
            key = args.get("key") or ""
            rel = self.tools.get_related_issues(key)
            if rel.parent:
                self._record_issue(rel.parent)
            for s in rel.subtasks:
                self._record_issue(s)
            for l in rel.links:
                self._record_issue(l.issue)
            self.related.append(rel.model_dump())
            return {"key": key, "subtasks": len(rel.subtasks), "links": len(rel.links)}

        if tool_name == "list_jira_issues":
            limit = int(args.get("limit") or 10)
            rows = self.tools.list_jira_issues(
                assignee=args.get("assignee"),
                status_category=args.get("status_category"),
                epic_key=args.get("epic_key"),
                component=args.get("component"),
                issue_type=args.get("issue_type"),
                updated_since=args.get("updated_since"),
                created_since=args.get("created_since"),
                limit=limit,
            )
            for r in rows:
                self._record_issue(r)
            if len(rows) >= limit:
                self.truncated = True
            return {"count": len(rows), "keys": [r.key for r in rows]}

        if tool_name == "calculate_issue_effort":
            target_issues = self._select_issues(args.get("key"))
            for i in target_issues:
                if not any(w.issue_key == i.key for w in self.worklogs):
                    try:
                        self.worklogs.extend(self.tools.get_jira_worklogs(i.key))
                    except WorkActivityError:
                        pass
            calc = calculate_issue_effort(target_issues, self.worklogs)
            self.calc_results["effort"] = calc
            return {"worklog_count": calc["worklog_count"], "recorded_hours": calc["recorded_hours"]}

        if tool_name == "calculate_issue_progress":
            target_issues = self._select_issues(args.get("key"))
            calc = calculate_issue_progress(target_issues, total_truncated=self.truncated)
            self.calc_results["progress"] = calc
            return {"total": calc["total"], "completed": calc["completed"]}

        if tool_name == "calculate_cycle_time":
            key = args.get("key") or (next(iter(self.issues_by_key.keys()), ""))
            if not key:
                raise WorkActivityError("invalid", "Cycle Time을 계산할 이슈 키가 없습니다.")
            if not any(c.issue_key == key for c in self.changelogs):
                try:
                    self.changelogs.extend(self.tools.get_jira_changelog(key))
                except WorkActivityError:
                    pass
            calc = calculate_cycle_time(key, self.changelogs)
            self.calc_results["cycle_time"] = calc
            return {"key": key, "has_changelog": calc["hasChangelog"]}

        raise WorkActivityError("invalid", f"허용되지 않은 도구입니다: {tool_name}")

    def _select_issues(self, key: Optional[str]) -> list[JiraIssue]:
        if key and key in self.issues_by_key:
            return [self.issues_by_key[key]]
        return list(self.issues_by_key.values())


def run_jira_investigation(
    *,
    project_id: str,
    actor_member_id: Optional[str],
    resolved_question: str,
    initial_tools: list[JiraToolCall],
    llm: LlmClient,
    source_override=None,
) -> dict[str, Any]:
    """Execute bounded dynamic Jira tool loop and return retrieved data + deterministic metrics."""
    try:
        source = source_override or build_work_activity_source(
            settings, project_id=project_id, actor_member_id=actor_member_id
        )
    except WorkActivityError as exc:
        log.info("[chat-jira] Jira source unavailable: code=%s", exc.code)
        return {"unavailable_reason": exc.message, "issues": [], "worklogs": [], "changelogs": [], "related": [], "calc_results": {}, "tool_logs": []}

    if source is None:
        return {
            "unavailable_reason": "현재 프로젝트에 연결된 Jira 연동 정보가 없습니다. 설정에서 Jira를 연결하면 작업 현황을 함께 조회할 수 있어요.",
            "issues": [],
            "worklogs": [],
            "changelogs": [],
            "related": [],
            "calc_results": {},
            "tool_logs": [],
        }

    tools = WorkActivityTools(source, budget=JIRA_CALL_BUDGET)
    session = JiraExecutionSession(tools)

    for call in initial_tools[:3]:
        session.execute_call(call)

    # Dynamic follow-up rounds (bounded)
    for _ in range(MAX_TOOL_ROUNDS):
        if tools.calls >= tools.budget:
            break
        summary_for_loop = {
            "issues": [{"key": i.key, "title": i.title, "status": i.status, "status_category": i.status_category, "parent_key": i.parent_key}
                       for i in session.issues_by_key.values()],
            "worklog_count": len(session.worklogs),
            "changelog_count": len(session.changelogs),
            "calc_keys": list(session.calc_results.keys()),
            "tool_logs": session.tool_logs,
        }
        decision = llm.complete_structured(
            system=TOOL_LOOP_SYSTEM,
            user=(
                f"[질문]\n{resolved_question}\n\n"
                f"[현재까지 Jira 조회 요약]\n{json.dumps(summary_for_loop, ensure_ascii=False)}"
            ),
            schema=ToolStepDecision,
            tool_name="decide_next_jira_tools",
            max_tokens=384,
        ).parsed
        if decision.done or not decision.next_tools:
            break
        progressed = False
        for call in decision.next_tools[:2]:
            res = session.execute_call(call)
            if res.get("status") != "skipped_duplicate":
                progressed = True
        if not progressed:
            break

    # Always compute progress/effort deterministically when issues/worklogs were fetched
    issues_list = list(session.issues_by_key.values())
    if issues_list and "progress" not in session.calc_results:
        session.calc_results["progress"] = calculate_issue_progress(issues_list, total_truncated=session.truncated)
    if session.worklogs and "effort" not in session.calc_results:
        session.calc_results["effort"] = calculate_issue_effort(issues_list, session.worklogs)

    log.info(
        "[chat-jira] project=%s calls=%d issues=%d worklogs=%d changelogs=%d",
        project_id, tools.calls, len(issues_list), len(session.worklogs), len(session.changelogs),
    )
    return {
        "unavailable_reason": None,
        "issues": [i.model_dump() for i in issues_list],
        "worklogs": [w.model_dump() for w in session.worklogs],
        "changelogs": [c.model_dump() for c in session.changelogs],
        "related": session.related,
        "calc_results": session.calc_results,
        "tool_logs": session.tool_logs,
    }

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
JIRA_INVESTIGATION_TIMEOUT_SECONDS = 20.0
WORKLOG_PAGE_CAP = 200
CHANGELOG_PAGE_CAP = 200
RELATED_CAP = 20

_DIRECT_LOOKUP_TOOLS = frozenset({
    "get_jira_issue",
    "get_jira_worklogs",
    "get_jira_changelog",
    "get_related_issues",
    "get_epic_progress",
    "list_project_components",
})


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
        self.failed_tools: list[dict[str, Any]] = []
        self.worklog_failed_keys: list[str] = []
        self.worklog_truncated_keys: list[str] = []
        self.filters_applied: dict[str, Any] = {}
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
            entry = {**res_summary, "tool": call.tool, "status": "ok", "elapsed_ms": elapsed_ms}
            self.tool_logs.append(entry)
            return entry
        except WorkActivityError as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            entry = {"tool": call.tool, "status": "error", "error_code": exc.code, "message": exc.message, "elapsed_ms": elapsed_ms}
            self.tool_logs.append(entry)
            self.failed_tools.append(entry)
            if call.tool == "get_jira_worklogs" and args.get("key"):
                self.worklog_failed_keys.append(str(args["key"]))
            return entry

    def _dispatch(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "search_jira_issues":
            query = args.get("query") or ""
            limit = int(args.get("limit") or 10)
            for fk in ("status_category", "updated_since"):
                if args.get(fk):
                    self.filters_applied[fk] = args[fk]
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
            return {"key": issue.key, "issue_status": issue.status}

        if tool_name == "get_epic_progress":
            epic_key = args.get("epic_key") or args.get("key") or ""
            prog = self.tools.get_epic_progress(epic_key)
            total_children = sum((prog.children_by_status or {}).values())
            if len(prog.child_keys) > 10 or total_children > len(prog.child_keys):
                self.truncated = True
            for ck in prog.child_keys[:10]:
                if ck not in self.issues_by_key:
                    try:
                        self._record_issue(self.tools.get_jira_issue(ck))
                    except WorkActivityError as exc:
                        self.failed_tools.append({"tool": "get_jira_issue", "key": ck, "error_code": exc.code, "message": exc.message})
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
            if len(rows) >= WORKLOG_PAGE_CAP:
                self.truncated = True
                self.worklog_truncated_keys.append(key)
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
            if len(rows) >= CHANGELOG_PAGE_CAP:
                self.truncated = True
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
            if len(rel.subtasks) + len(rel.links) >= RELATED_CAP:
                self.truncated = True
            self.related.append(rel.model_dump())
            return {"key": key, "subtasks": len(rel.subtasks), "links": len(rel.links)}

        if tool_name == "list_jira_issues":
            limit = int(args.get("limit") or 10)
            for fk in ("assignee", "status_category", "epic_key", "component", "issue_type", "updated_since", "created_since"):
                if args.get(fk):
                    self.filters_applied[fk] = args[fk]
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
            explicit_key = args.get("key")
            target_issues = self._select_issues(explicit_key)
            if explicit_key and not target_issues:
                raise WorkActivityError("not_found", f"요청한 이슈({explicit_key})를 조회된 목록에서 찾지 못했습니다.")
            target_keys = {i.key for i in target_issues}
            for i in target_issues:
                if not any(w.issue_key == i.key for w in self.worklogs) and i.key not in self.worklog_failed_keys:
                    try:
                        wl = self.tools.get_jira_worklogs(i.key)
                        self.worklogs.extend(wl)
                        if len(wl) >= WORKLOG_PAGE_CAP:
                            self.truncated = True
                            self.worklog_truncated_keys.append(i.key)
                    except WorkActivityError as exc:
                        self.worklog_failed_keys.append(i.key)
                        self.failed_tools.append({"tool": "get_jira_worklogs", "key": i.key, "error_code": exc.code, "message": exc.message})
            since_val = args.get("since") or args.get("updated_since")
            until_val = args.get("until")
            if since_val:
                self.filters_applied["since"] = since_val
            if until_val:
                self.filters_applied["until"] = until_val
            calc = calculate_issue_effort(
                target_issues,
                self.worklogs,
                since=since_val,
                until=until_val,
                failed_issue_keys=[k for k in self.worklog_failed_keys if k in target_keys],
                truncated_issue_keys=[k for k in self.worklog_truncated_keys if k in target_keys],
            )
            self.calc_results["effort"] = calc
            return {"worklog_count": calc["worklog_count"], "recorded_hours": calc["recorded_hours"], "worklog_status": calc["worklogStatus"]}

        if tool_name == "calculate_issue_progress":
            explicit_key = args.get("key")
            target_issues = self._select_issues(explicit_key)
            if explicit_key and not target_issues:
                raise WorkActivityError("not_found", f"요청한 이슈({explicit_key})를 조회된 목록에서 찾지 못했습니다.")
            calc = calculate_issue_progress(
                target_issues,
                total_truncated=self.truncated,
                failed_count=len(self.failed_tools),
            )
            self.calc_results["progress"] = calc
            return {"total": calc["total"], "completed": calc["completed"]}

        if tool_name == "calculate_cycle_time":
            key = args.get("key") or (next(iter(self.issues_by_key.keys()), ""))
            if not key:
                raise WorkActivityError("invalid", "Cycle Time을 계산할 이슈 키가 없습니다.")
            if key not in self.issues_by_key:
                try:
                    self._record_issue(self.tools.get_jira_issue(key))
                except WorkActivityError:
                    pass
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
        if key:
            return [self.issues_by_key[key]] if key in self.issues_by_key else []
        return list(self.issues_by_key.values())


def _is_simple_sufficient_result(initial_tools: list[JiraToolCall], session: JiraExecutionSession) -> bool:
    """Skip follow-up LLM tool-loop call when direct lookups already succeeded with data or Jira is unavailable."""
    if not initial_tools or not session.tool_logs:
        return False
    if all(t.get("error_code") == "unavailable" for t in session.tool_logs):
        return True
    if any(t.get("status") != "ok" for t in session.tool_logs):
        return False
    if not all(call.tool in _DIRECT_LOOKUP_TOOLS for call in initial_tools):
        return False
    return bool(session.issues_by_key or session.worklogs or session.changelogs or session.related or session.calc_results)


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
        return {
            "status": "unavailable",
            "unavailable_reason": exc.message,
            "issues": [],
            "worklogs": [],
            "changelogs": [],
            "related": [],
            "calc_results": {},
            "tool_logs": [],
            "partial_failures": [],
            "truncated": False,
            "filters_applied": {},
        }

    if source is None:
        return {
            "status": "unavailable",
            "unavailable_reason": "현재 프로젝트에 연결된 Jira 연동 정보가 없습니다. 설정에서 Jira를 연결하면 작업 현황을 함께 조회할 수 있어요.",
            "issues": [],
            "worklogs": [],
            "changelogs": [],
            "related": [],
            "calc_results": {},
            "tool_logs": [],
            "partial_failures": [],
            "truncated": False,
            "filters_applied": {},
        }

    tools = WorkActivityTools(source, budget=JIRA_CALL_BUDGET)
    session = JiraExecutionSession(tools)
    deadline = time.monotonic() + JIRA_INVESTIGATION_TIMEOUT_SECONDS

    for call in initial_tools[:3]:
        if time.monotonic() >= deadline:
            session.truncated = True
            break
        session.execute_call(call)

    # Dynamic follow-up rounds (bounded by rounds, call budget, and wall-clock deadline)
    if not _is_simple_sufficient_result(initial_tools, session):
        for _ in range(MAX_TOOL_ROUNDS):
            if tools.calls >= tools.budget or time.monotonic() >= deadline:
                if time.monotonic() >= deadline:
                    session.truncated = True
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
        session.calc_results["progress"] = calculate_issue_progress(
            issues_list,
            total_truncated=session.truncated,
            failed_count=len(session.failed_tools),
        )
    if (session.worklogs or session.worklog_failed_keys) and "effort" not in session.calc_results and issues_list:
        session.calc_results["effort"] = calculate_issue_effort(
            issues_list,
            session.worklogs,
            since=session.filters_applied.get("since"),
            until=session.filters_applied.get("until"),
            failed_issue_keys=session.worklog_failed_keys,
            truncated_issue_keys=session.worklog_truncated_keys,
        )

    all_failed = bool(session.tool_logs) and all(t.get("status") == "error" for t in session.tool_logs) and not issues_list
    has_any_data = bool(issues_list or session.worklogs or session.changelogs or session.related or session.calc_results)
    if all_failed:
        jira_status = "error"
    elif session.failed_tools or session.truncated:
        jira_status = "partial"
    elif not has_any_data:
        jira_status = "empty"
    else:
        jira_status = "ok"

    log.info(
        "[chat-jira] project=%s status=%s calls=%d issues=%d worklogs=%d changelogs=%d failed=%d",
        project_id, jira_status, tools.calls, len(issues_list), len(session.worklogs), len(session.changelogs), len(session.failed_tools),
    )
    return {
        "status": jira_status,
        "unavailable_reason": "Jira 작업 조회 중 오류가 발생했습니다." if jira_status == "error" else None,
        "issues": [i.model_dump() for i in issues_list],
        "worklogs": [w.model_dump() for w in session.worklogs],
        "changelogs": [c.model_dump() for c in session.changelogs],
        "related": session.related,
        "calc_results": session.calc_results,
        "tool_logs": session.tool_logs,
        "partial_failures": session.failed_tools,
        "truncated": session.truncated,
        "filters_applied": session.filters_applied,
    }

"""Deterministic Jira effort, progress, and cycle-time calculators."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from app.integrations.work_activity.models import JiraChangelogEntry, JiraIssue, JiraWorklog

DEFAULT_HOURS_PER_MD = 8.0

_IN_PROGRESS_TOKENS = ("진행", "in progress", "doing", "wip", "개발")
_REVIEW_TOKENS = ("검토", "리뷰", "review", "qa", "test", "테스트")
_DONE_TOKENS = ("완료", "done", "closed", "resolved", "종료")


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    # Jira timestamps often look like 2026-12-01T09:00:00.000+0900
    if len(raw) >= 5 and (raw[-5] in ("+", "-")) and raw[-3] != ":":
        raw = raw[:-2] + ":" + raw[-2:]
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _round2(val: float) -> float:
    return round(val, 2)


def calculate_issue_effort(
    issues: list[JiraIssue],
    worklogs: list[JiraWorklog],
    *,
    hours_per_md: float = DEFAULT_HOURS_PER_MD,
) -> dict[str, Any]:
    """Aggregate original, recorded (worklog), and remaining effort without parent/child double counting."""
    unique_issues: dict[str, JiraIssue] = {i.key: i for i in issues}
    parent_keys_with_children = {
        i.parent_key for i in unique_issues.values() if i.parent_key and i.parent_key in unique_issues
    }
    leaf_issues = [i for k, i in unique_issues.items() if k not in parent_keys_with_children]

    # Deduplicate worklogs by (issue_key, worklog_id or started_at+author+seconds)
    seen_wl: set[tuple[str, str]] = set()
    deduped_wl: list[JiraWorklog] = []
    for w in worklogs:
        wid = w.worklog_id or f"{w.started_at}:{w.author}:{w.time_spent_seconds}"
        token = (w.issue_key, wid)
        if token in seen_wl:
            continue
        seen_wl.add(token)
        deduped_wl.append(w)

    orig_vals = [i.original_estimate_hours for i in leaf_issues if i.original_estimate_hours is not None]
    rem_vals = [i.remaining_estimate_hours for i in leaf_issues if i.remaining_estimate_hours is not None]
    original_hours = _round2(sum(orig_vals)) if orig_vals else None
    remaining_hours = _round2(sum(rem_vals)) if rem_vals else None

    has_worklogs = len(deduped_wl) > 0
    recorded_hours: Optional[float] = None
    by_assignee: dict[str, float] = {}
    by_component: dict[str, float] = {}

    if has_worklogs:
        total_sec = sum(w.time_spent_seconds for w in deduped_wl)
        recorded_hours = _round2(total_sec / 3600.0)
        for w in deduped_wl:
            hrs = w.time_spent_seconds / 3600.0
            author = w.author or "미지정"
            by_assignee[author] = _round2(by_assignee.get(author, 0.0) + hrs)
            issue = unique_issues.get(w.issue_key)
            comps = issue.components if issue and issue.components else ["기타"]
            for c in comps:
                by_component[c] = _round2(by_component.get(c, 0.0) + hrs)
    else:
        # Check if issue-level time_spent_hours exists (still distinguish from worklog records)
        spent_vals = [i.time_spent_hours for i in leaf_issues if i.time_spent_hours is not None and i.time_spent_hours > 0]
        if spent_vals:
            recorded_hours = _round2(sum(spent_vals))

    recorded_md = _round2(recorded_hours / hours_per_md) if recorded_hours is not None else None
    variance_hours = (
        _round2(recorded_hours - original_hours)
        if recorded_hours is not None and original_hours is not None
        else None
    )

    return {
        "issue_keys": sorted(unique_issues.keys()),
        "worklog_count": len(deduped_wl),
        "has_worklogs": has_worklogs,
        "hours_per_md": hours_per_md,
        "original_estimate_hours": original_hours,
        "recorded_hours": recorded_hours,
        "recorded_md": recorded_md,
        "remaining_estimate_hours": remaining_hours,
        "variance_hours": variance_hours,
        "by_assignee": by_assignee,
        "by_component": by_component,
        "note": (
            f"1MD = {int(hours_per_md)}시간 기준, Worklog {len(deduped_wl)}건 집계"
            if has_worklogs
            else "직접 기록된 Worklog가 없어 실제 작업시간을 확정할 수 없습니다."
        ),
    }


def calculate_issue_progress(
    issues: list[JiraIssue],
    *,
    total_truncated: bool = False,
) -> dict[str, Any]:
    """Calculate status counts and completion rate over retrieved issues."""
    unique = list({i.key: i for i in issues}.values())
    total = len(unique)
    completed = sum(1 for i in unique if i.status_category == "done")
    in_progress = sum(1 for i in unique if i.status_category == "in_progress")
    todo = sum(1 for i in unique if i.status_category == "todo")
    unknown = total - completed - in_progress - todo
    rate = round((completed / total) * 100.0, 1) if total > 0 else 0.0

    by_assignee: dict[str, dict[str, int]] = {}
    by_component: dict[str, dict[str, int]] = {}
    for i in unique:
        a = i.assignee or "미배정"
        bucket = by_assignee.setdefault(a, {"total": 0, "done": 0, "in_progress": 0, "todo": 0})
        bucket["total"] += 1
        if i.status_category in ("done", "in_progress", "todo"):
            bucket[i.status_category] += 1
        for c in (i.components or ["기타"]):
            cb = by_component.setdefault(c, {"total": 0, "done": 0, "in_progress": 0, "todo": 0})
            cb["total"] += 1
            if i.status_category in ("done", "in_progress", "todo"):
                cb[i.status_category] += 1

    return {
        "total": total,
        "completed": completed,
        "inProgress": in_progress,
        "todo": todo,
        "unknown": unknown,
        "completionRate": rate,
        "truncated": total_truncated,
        "scopeLabel": f"조회된 관련 이슈 {total}건 기준" + (" (상한 도달로 일부만 포함)" if total_truncated else ""),
        "byAssignee": by_assignee,
        "byComponent": by_component,
        "issueKeys": [i.key for i in unique],
    }


def _classify_status_name(name: Optional[str]) -> str:
    low = (name or "").strip().casefold()
    if any(t in low for t in _DONE_TOKENS):
        return "done"
    if any(t in low for t in _REVIEW_TOKENS):
        return "review"
    if any(t in low for t in _IN_PROGRESS_TOKENS):
        return "in_progress"
    return "todo"


def calculate_cycle_time(
    issue_key: str,
    changelogs: list[JiraChangelogEntry],
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Calculate start/completion timestamps, stage durations, and reopen flag from actual status changelog."""
    status_events = [
        c for c in changelogs
        if c.issue_key == issue_key and c.field.casefold() == "status"
    ]
    status_events.sort(key=lambda c: c.created_at or "")

    if not status_events:
        return {
            "issueKey": issue_key,
            "hasChangelog": False,
            "startedAt": None,
            "completedAt": None,
            "inProgressHours": None,
            "reviewHours": None,
            "cycleTimeHours": None,
            "reopened": False,
            "events": [],
            "note": "상태 변경 이력이 없어 소요 기간을 계산할 수 없습니다.",
        }

    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    reopened = False
    was_done = False

    in_progress_hours = 0.0
    review_hours = 0.0

    parsed_timeline: list[tuple[datetime, str, str, JiraChangelogEntry]] = []
    for ev in status_events:
        dt = _parse_iso(ev.created_at)
        if dt is None:
            continue
        to_cat = _classify_status_name(ev.to_value)
        from_cat = _classify_status_name(ev.from_value)
        if to_cat in ("in_progress", "review") and started_at is None:
            started_at = dt
        if to_cat == "done":
            completed_at = dt
            was_done = True
        elif was_done and to_cat != "done":
            reopened = True
            completed_at = None
        parsed_timeline.append((dt, from_cat, to_cat, ev))

    for idx, (dt, _, to_cat, _) in enumerate(parsed_timeline):
        next_dt = parsed_timeline[idx + 1][0] if idx + 1 < len(parsed_timeline) else (now or dt)
        if next_dt < dt:
            continue
        delta_h = (next_dt - dt).total_seconds() / 3600.0
        if to_cat == "in_progress":
            in_progress_hours += delta_h
        elif to_cat == "review":
            review_hours += delta_h

    cycle_hours = (
        _round2((completed_at - started_at).total_seconds() / 3600.0)
        if started_at and completed_at and completed_at >= started_at
        else None
    )

    events_out = [
        {
            "createdAt": ev.created_at,
            "author": ev.author,
            "field": ev.field,
            "fromValue": ev.from_value,
            "toValue": ev.to_value,
        }
        for ev in changelogs
        if ev.issue_key == issue_key
    ]
    events_out.sort(key=lambda e: e.get("createdAt") or "")

    return {
        "issueKey": issue_key,
        "hasChangelog": True,
        "startedAt": started_at.isoformat() if started_at else None,
        "completedAt": completed_at.isoformat() if completed_at else None,
        "inProgressHours": _round2(in_progress_hours),
        "reviewHours": _round2(review_hours),
        "cycleTimeHours": cycle_hours,
        "reopened": reopened,
        "events": events_out[-20:],
        "note": "상태 변경 이력 기준 소요 시간이며 실제 투입 공수(MD)와는 다릅니다.",
    }

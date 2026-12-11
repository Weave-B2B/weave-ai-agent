"""공수 분석(실제 기록 공수 집계, 과거 공수 비교 표본 선별) 전용 데이터 품질 검증.

주의: 일반 Jira/GitHub 조회(진행 현황, 이슈 상세, 담당자 확인, PR 상태 조회)에는 적용하지 않는다.
"""
from datetime import datetime, timezone
from typing import Literal

from app.integrations.work_activity.models import (
    Commit, JiraChangelogEntry, JiraIssue, JiraWorklog, PullRequest,
)

DEFAULT_DELAY_WARN_DAYS = 30
DEFAULT_STALE_WARN_DAYS = 60

_CANCELLED_STATUSES = {
    "won't do", "wont do", "cancelled", "canceled", "rejected", "duplicate", "중단", "취소", "반려",
}

ActivityRecencyStatus = Literal["active", "delay_suspected", "stale_suspected", "indeterminate"]


def _parse_dt(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    raw = ts.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        try:
            return datetime.strptime(raw[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None


def latest_meaningful_activity_at(
    issue: JiraIssue,
    *,
    worklogs: list[JiraWorklog] | None = None,
    changelogs: list[JiraChangelogEntry] | None = None,
    pull_requests: list[PullRequest] | None = None,
    commits: list[Commit] | None = None,
) -> str | None:
    """Jira 상태 변경·Worklog·업무 코멘트·이슈 갱신과 명시적으로 연결된 GitHub PR/Commit 중 가장 최근 일시를 찾는다."""
    candidates: list[tuple[datetime, str]] = []

    def add(ts: str | None):
        dt = _parse_dt(ts)
        if dt is not None and ts:
            candidates.append((dt, ts))

    add(issue.updated_at)
    for w in worklogs or []:
        if w.issue_key == issue.key:
            add(w.started_at or w.updated_at or w.created_at)
    for ch in changelogs or []:
        if ch.issue_key == issue.key:
            add(ch.created_at)
    for pr in pull_requests or []:
        if issue.key in pr.issue_keys:
            add(pr.merged_at or pr.updated_at or pr.created_at)
    for c in commits or []:
        if issue.key in c.issue_keys:
            add(c.authored_at or c.committed_at)

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def assess_activity_recency(
    issue: JiraIssue,
    *,
    last_activity_at: str | None,
    query_complete: bool = True,
    delay_warn_days: int = DEFAULT_DELAY_WARN_DAYS,
    stale_warn_days: int = DEFAULT_STALE_WARN_DAYS,
    now: datetime | None = None,
) -> dict:
    """미완료 이슈의 공수 분석용 활동 최신성 내부 분류. 조회 범위 불완전 시 미활동을 확정하지 않는다."""
    if issue.status_category == "done":
        return {"classification": "active", "days_since_activity": 0, "reason": "완료 이슈"}
    if not query_complete or not last_activity_at:
        return {"classification": "indeterminate", "days_since_activity": None, "reason": "조회 범위 불완전 또는 일시 미확인"}
    dt = _parse_dt(last_activity_at)
    if dt is None:
        return {"classification": "indeterminate", "days_since_activity": None, "reason": "활동 일시 파싱 불가"}
    ref_now = now or datetime.now(timezone.utc)
    days = max(0, int((ref_now - dt).total_seconds() // 86400))
    if days >= stale_warn_days:
        return {
            "classification": "stale_suspected",
            "days_since_activity": days,
            "reason": f"{stale_warn_days}일 이상 유의미한 활동 미확인(장기 미활동 의심)",
        }
    if days >= delay_warn_days:
        return {
            "classification": "delay_suspected",
            "days_since_activity": days,
            "reason": f"{delay_warn_days}일 이상 유의미한 활동 미확인(업데이트 지연 의심)",
        }
    return {"classification": "active", "days_since_activity": days, "reason": "최근 활동 확인"}


def filter_valid_worklogs(
    worklogs: list[JiraWorklog],
    *,
    allowed_issue_keys: set[str],
    since: str | None = None,
    until: str | None = None,
) -> tuple[list[JiraWorklog], list[str]]:
    """유효한 Worklog만 선별하고 중복 및 허용 범위 외 Worklog를 제외한다."""
    seen: set[tuple[str, str]] = set()
    valid: list[JiraWorklog] = []
    warnings: list[str] = []

    for w in worklogs:
        if w.issue_key not in allowed_issue_keys:
            continue
        if w.worklog_id:
            dedup_key = (w.issue_key, w.worklog_id)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
        if w.time_spent_seconds <= 0 and w.time_spent_hours <= 0:
            continue
        ts = (w.started_at or w.created_at or "")[:10]
        if since and ts and ts < since:
            continue
        if until and ts and ts > until:
            continue
        valid.append(w)

    if not valid and worklogs:
        warnings.append("필터 조건에 해당하는 유효 Worklog가 없습니다.")
    return valid, warnings


def is_cancelled_issue(issue: JiraIssue) -> bool:
    status_norm = (issue.status or "").strip().casefold()
    return status_norm in _CANCELLED_STATUSES


def select_historical_effort_samples(
    issues: list[JiraIssue],
    worklogs: list[JiraWorklog],
    *,
    query_complete: bool = True,
    linked_issue_keys: set[str] | None = None,
) -> dict:
    """과거 공수 비교 표본 선별 정책 적용: 정상 완료 + 유효 Worklog + 조회 완전 + 비취소 + 연결 근거 확인."""
    hours_by_issue: dict[str, float] = {}
    for w in worklogs:
        if w.time_spent_hours > 0 or w.time_spent_seconds > 0:
            hrs = w.time_spent_hours if w.time_spent_hours > 0 else round(w.time_spent_seconds / 3600.0, 2)
            hours_by_issue[w.issue_key] = round(hours_by_issue.get(w.issue_key, 0.0) + hrs, 2)

    valid_samples: list[dict] = []
    excluded: list[dict] = []

    for issue in issues:
        reasons: list[str] = []
        if is_cancelled_issue(issue):
            reasons.append("취소·중단된 작업")
        elif issue.status_category != "done":
            reasons.append(f"미완료 작업({issue.status})")
        recorded_hours = hours_by_issue.get(issue.key, 0.0)
        if recorded_hours <= 0:
            reasons.append("유효한 Jira Worklog 미기록")
        if not query_complete:
            reasons.append("조회 완전성 부족")
        if linked_issue_keys is not None and issue.key not in linked_issue_keys:
            reasons.append("관련 기능 연결 근거 미확인")

        if reasons:
            excluded.append({
                "issue_key": issue.key,
                "title": issue.title,
                "status": issue.status,
                "recorded_hours": recorded_hours,
                "reasons": reasons,
            })
        else:
            valid_samples.append({
                "issue_key": issue.key,
                "title": issue.title,
                "recorded_hours": recorded_hours,
                "recorded_md": round(recorded_hours / 8.0, 2),
                "updated_at": issue.updated_at,
            })

    return {
        "valid_samples": valid_samples,
        "excluded_samples": excluded,
        "valid_count": len(valid_samples),
        "excluded_count": len(excluded),
    }

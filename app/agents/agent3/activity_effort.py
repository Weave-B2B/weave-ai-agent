"""활동별 시간 추정을 서버가 검증·합산한다 (a3-wbs-v4).

모델은 활동별 시간과 근거 id만 제안한다. 합계, 0.25 MD 변환, 근거 id 확인, 중복 활동 확인은 여기서 한다.
"""
import math
import re

from app.agents.agent3.draft import ActivityEffortPrediction, EffortActivity, ProposedActivityLine
from app.integrations.work_activity.effort_quality import is_cancelled_issue

MAX_ACTIVITY_HOURS = 16
DEFAULT_HOURS_PER_MD = 8.0
# 활동 12개·직군 11개 규모의 응답이 5~6천 토큰이라 공통 한도(4096)로는 잘린다.
MIN_OUTPUT_TOKENS = 12000
BREAKDOWN_MARK = "[공수 내역]"
_BASIS_LABELS = {"actual": "실적", "code": "코드", "wbs": "WBS", "assumption": "가정"}


def activity_evidence(snapshot) -> dict:
    """진행 자료 중 공수 근거로 쓸 수 있는 것만 고른다.

    실적은 완료된 이슈에 기록된 투입시간만 인정한다. 이슈 기간·커밋 수는 시간이 아니므로 쓰지 않는다.
    """
    issues = snapshot.issues if snapshot else []
    pulls = snapshot.pull_requests if snapshot else []
    return {
        "actual_records": [
            {"id": f"jira-{i.key}", "title": i.title, "type": i.issue_type, "spent_hours": i.time_spent_hours}
            for i in issues if i.status_category == "done" and (i.time_spent_hours or 0) > 0 and not is_cancelled_issue(i)],
        "code_evidence": [
            {"id": f"pr-{p.ref}", "title": p.title, "state": p.state,
             "changed_file_count": p.changed_file_count or len(p.changed_files), "changed_files": p.changed_files[:20],
             "additions": p.additions, "deletions": p.deletions}
            for p in pulls if p.state != "closed" and p.changed_files],
    }


def evidence_kinds(evidence: dict) -> dict[str, str]:
    return {**{row["id"]: "actual" for row in evidence["actual_records"]},
            **{row["id"]: "code" for row in evidence["code_evidence"]}}


def hours_per_md(card: dict) -> float:
    return float(card.get("hours_per_md") or DEFAULT_HOURS_PER_MD)


def _allowed_refs(line, kinds, wbs_evidence) -> set[str]:
    return set(kinds) | {ref for n in line.item_numbers for ref in wbs_evidence["candidates"].get(str(n), [])}


def _normalized(text: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", text.casefold())


def duplicate_activities(proposal) -> list[tuple[str, list[int]]]:
    """같은 대상·직군에서 이름이 같은 활동이 두 번 잡힌 경우. 공유 작업 키가 같으면 서버가 이미 한 번만 합산한다."""
    seen, found = [], []
    for estimate in proposal.estimates:
        for line in estimate.lines:
            for activity in line.activities:
                name, numbers = _normalized(activity.name), set(line.item_numbers)
                for other_name, role, other_numbers, key, other_line in seen:
                    shared = line.shared_work_key and line.shared_work_key == key and line is not other_line
                    if name == other_name and role == line.role and numbers & other_numbers and not shared:
                        found.append((activity.name, sorted(numbers | other_numbers)))
                        break
                seen.append((name, line.role, numbers, line.shared_work_key, line))
    return found


def review_activities(proposal, kinds, wbs_evidence) -> list[str]:
    """한 번 다시 요청할 만한 문제. 값은 고치지 않고 이유만 돌려준다."""
    problems = []
    for estimate in proposal.estimates:
        for line in estimate.lines:
            allowed = _allowed_refs(line, kinds, wbs_evidence)
            for activity in line.activities:
                if activity.base_hours > MAX_ACTIVITY_HOURS:
                    problems.append(f"활동 '{activity.name}'이 {MAX_ACTIVITY_HOURS}시간을 넘습니다. 산출물 단위로 더 나누세요.")
                if set(activity.evidence_refs) - allowed:
                    problems.append(f"활동 '{activity.name}'의 evidence_refs에 제공되지 않은 근거 id가 있습니다. "
                                    "actual_records·code_evidence의 id나 해당 대상의 wbs_evidence.candidates만 쓰고, 없으면 빈 배열로 두세요.")
    problems += [f"활동 '{name}'이 두 번 잡혔습니다. 한 번만 남기고 overlaps_removed에 적으세요."
                 for name, _ in duplicate_activities(proposal)]
    return problems


def _quarters(hours: float, per_md: float) -> int:
    if hours <= 0:
        return 0
    return max(1, math.floor(hours / per_md * 4 + 0.5))


def _hours(value: float) -> str:
    return f"{value:g}"


def _basis(activity: EffortActivity, kinds) -> str:
    found = {kinds.get(ref, "wbs") for ref in activity.evidence_refs}
    return next((kind for kind in ("actual", "code", "wbs") if kind in found), "assumption")


def build_prediction(line: ProposedActivityLine, kinds, wbs_evidence, per_md: float) -> tuple[ActivityEffortPrediction, list[str]]:
    """활동을 합산해 기존 예측 형식으로 바꾼다. 확인되지 않은 근거 id는 빼고 따로 돌려준다."""
    allowed = _allowed_refs(line, kinds, wbs_evidence)
    activities, dropped = [], []
    for activity in line.activities:
        refs = list(dict.fromkeys(activity.evidence_refs))
        dropped += [ref for ref in refs if ref not in allowed]
        activities.append(activity.model_copy(update={"evidence_refs": [ref for ref in refs if ref in allowed]}))
    largest = max(activities, key=lambda a: a.high_hours - a.low_hours)
    total = lambda field: sum(getattr(a, field) for a in activities)
    return ActivityEffortPrediction(
        low_quarters=_quarters(total("low_hours"), per_md),
        expected_quarters=_quarters(total("base_hours"), per_md),
        high_quarters=_quarters(total("high_hours"), per_md),
        rationale=line.rationale, low_assumption=largest.low_condition, high_assumption=largest.high_condition,
        evidence_refs=sorted({ref for a in activities for ref in a.evidence_refs if ref not in kinds}),
        condition=line.condition, activities=activities, overlaps_removed=line.overlaps_removed,
    ), dropped


def breakdown_text(prediction: ActivityEffortPrediction, kinds) -> str:
    """PM이 검토할 활동별 내역. 고객 문서에서는 customer_assumption이 뺀다."""
    rows = [f"{a.name} {_hours(a.base_hours)}h({_hours(a.low_hours)}~{_hours(a.high_hours)}h) · {a.quantity} · "
            f"{_BASIS_LABELS[_basis(a, kinds)]}: {a.hours_reason}" for a in prediction.activities]
    total = _hours(sum(a.base_hours for a in prediction.activities))
    text = f"{BREAKDOWN_MARK} AI 초안 · PM 검토 필요 · 합계 {total}h\n" + "\n".join(f"- {row}" for row in rows)
    if prediction.overlaps_removed:
        text += "\n- 중복 제외: " + " / ".join(prediction.overlaps_removed)
    return text


def customer_assumption(text: str) -> str:
    """고객 문서에 쓸 가정. 내부 공수 내역과 기준 표시를 뺀다."""
    text = text.split(BREAKDOWN_MARK, 1)[0]
    return re.sub(r"\s*\[(?:테스트 공수 기준|작업 유형별 임시 기준)[^\]]*\]", "", text).strip()

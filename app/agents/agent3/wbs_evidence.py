"""Relevant planning evidence for Agent 3. WBS time is never treated as actual effort."""

import re

_GENERIC_WORDS = {"기존", "작업", "추가", "변경", "수정", "기능", "검토", "요청", "구현", "진행"}
_MAX_CANDIDATES = 3


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+|[가-힣]+", text.casefold())
            if len(word) > 1 and word not in _GENERIC_WORDS}


def build_wbs_evidence(workbook: dict | None, target_texts: list[str]) -> dict:
    if not workbook:
        return {"status": "unavailable", "rows": {}, "candidates": {}}

    data = workbook["data"]
    source = workbook.get("source") or {}
    pending = {row["name"]: row for row in data.get("tasks", [])}
    people = {row["name"]: row.get("role") for row in data.get("people", [])}
    estimates = data.get("estimates")
    if estimates is None:
        estimates = [{"task": name, "basis": "direct", "remaining_hours": row["remaining_hours"]}
                     for name, row in pending.items()]

    rows, candidates = {}, {}
    for number, text in enumerate(target_texts, 1):
        target = text.casefold()
        words = _words(text)
        ranked = []
        for index, estimate in enumerate(estimates, 1):
            name = estimate["task"]
            matches = {word for word in _words(name) if word in words or word in target}
            if not matches:
                continue
            ranked.append((-len(matches), index, estimate))
        refs = []
        for _, index, estimate in sorted(ranked)[:_MAX_CANDIDATES]:
            ref = f"wbs-{index}"
            name = estimate["task"]
            pending_row = pending.get(name, {})
            completed = estimate["basis"] == "done"
            rows[ref] = {
                "task": name,
                "role": estimate.get("role") or people.get(pending_row.get("owner")),
                "row": estimate.get("row"),
                "status": "completed" if completed else "planned_or_in_progress",
                "basis": estimate["basis"],
                "progress": estimate.get("progress"),
                "remaining_hours": None if completed else estimate.get("remaining_hours"),
                "predecessors": pending_row.get("predecessors", []),
            }
            refs.append(ref)
        candidates[str(number)] = refs
    return {
        "status": "available" if rows else "no_match",
        "document_version_id": source.get("documentVersionId"),
        "as_of": (data.get("calendar") or {}).get("start_date"),
        "rows": rows,
        "candidates": candidates,
    }

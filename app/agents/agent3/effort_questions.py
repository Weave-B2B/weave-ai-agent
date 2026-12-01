"""Translate material, answerable effort uncertainty into existing Agent 3 questions."""

from app.agents.gaps import make_gap_id
from schema.schemas import Question

FIELD_PREFIX = "effort_condition_"
RATE_GRADE_PREFIX = "rate_grade_"


def effort_questions(case_id, candidates):
    """Each candidate carries item IDs, an optional shared-work key and a prediction."""
    by_slot = {}
    for item_ids, shared_key, prediction in candidates:
        if prediction is not None and prediction.condition is not None:
            by_slot.setdefault(prediction.condition.slot, []).append((item_ids, shared_key, prediction))

    questions = []
    for slot, group in by_slot.items():
        items, refs, seen = set(), set(), set()
        low = expected = high = 0
        for item_ids, shared_key, prediction in group:
            items.update(item_ids)
            refs.update(prediction.evidence_refs)
            if shared_key and shared_key in seen:
                continue
            if shared_key:
                seen.add(shared_key)
            low += prediction.low_quarters
            expected += prediction.expected_quarters
            high += prediction.high_quarters
        delta = high - low
        if delta < 8 and (delta < 4 or delta * 2 < expected):
            continue
        condition = group[0][2].condition
        field = FIELD_PREFIX + slot
        question_id = make_gap_id("agent3", items, field)
        questions.append(Question(
            question_id=f"{case_id}-{question_id}", case_id=case_id, stage="agent3",
            item_ids=sorted(items), field=field, text=condition.question,
            reason=f"이 조건에 따라 추가 공수 범위가 {low / 4:g}~{high / 4:g} MD로 달라집니다.",
            basis_refs=sorted(refs), target=condition.target, blocking=True,
        ))
    return questions


def has_unresolved_effort_questions(output, prefix=FIELD_PREFIX):
    return any((q.field or "").startswith(prefix) and q.blocking and q.status in ("open", "answered")
               for q in output.questions)

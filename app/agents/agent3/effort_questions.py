"""Translate material, answerable effort uncertainty into existing Agent 3 questions."""

from app.agents.gaps import make_gap_id
from schema.schemas import Question
from app.core.config import settings
import re

FIELD_PREFIX = "effort_condition_"
RATE_GRADE_PREFIX = "rate_grade_"
# A model-named slot is a pricing grade only with a rate word; "member_grade_history"
# (회원 등급) is a different fact even though it contains "grade".
RATE_WORDS = {"rate", "official", "pricing", "price", "billing", "staffing"}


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
            basis_refs=sorted(refs), target=condition.target, blocking=not settings.clarification_policy_v2_enabled,
            assumption_if_unknown=(f"조건 미확정: {low / 4:g}~{high / 4:g} MD 범위, 기준 {expected / 4:g} MD의 잠정 산정입니다."
                                   if settings.clarification_policy_v2_enabled else None),
        ))
    return questions


def merge_question_candidates(questions):
    """Prefer server calculation questions for identical typed information slots.

    Text similarity alone must never merge different facts. More semantic merges
    are proposed by Gate and constrained to the same items/answer owner.
    """
    merged = {}
    for q in sorted(questions, key=lambda q: not (q.field or "").startswith((FIELD_PREFIX, RATE_GRADE_PREFIX))):
        slot = (q.field or "").strip().casefold().removeprefix(FIELD_PREFIX)
        # Both generators use the grade name as the suffix; aliases remain scoped
        # to the same requested rate role, never all pricing questions together.
        rate_peers = [p for p in questions if (p.field or "").startswith(RATE_GRADE_PREFIX)
                      and set(p.item_ids) == set(q.item_ids) and p.target == q.target]
        grade_role = re.fullmatch(r"([a-z]+)[._]grade", slot)
        tokens = set(re.split(r"[._\-]+", slot))
        if grade_role:
            slot = RATE_GRADE_PREFIX + grade_role[1]
        elif slot.startswith("grade_"):
            slot = RATE_GRADE_PREFIX + slot.removeprefix("grade_")
        elif slot == "grade" and len({p.field for p in rate_peers}) == 1:
            slot = rate_peers[0].field
        elif "grade" in tokens and tokens & RATE_WORDS and not slot.startswith(RATE_GRADE_PREFIX):
            # Model-named grade slots (e.g. official_rate_grade) join the server
            # rate question for the same items/answer owner: by role token when
            # named, otherwise only when exactly one role grade is missing.
            peers = {p.field.removeprefix(RATE_GRADE_PREFIX): p.field for p in rate_peers}
            named = [field for role, field in peers.items() if role in tokens]
            if len(named) == 1:
                slot = named[0]
            elif not named and len(peers) == 1:
                slot = next(iter(peers.values()))
        key = (tuple(sorted(q.item_ids)), q.target, slot)
        if key in merged:
            prior = merged[key]
            prior.blocking |= q.blocking
            prior.basis_refs = list(dict.fromkeys(prior.basis_refs + q.basis_refs))
        else:
            merged[key] = q.model_copy(deep=True)
    return list(merged.values())


def has_unresolved_effort_questions(output, prefix=FIELD_PREFIX):
    return any((q.field or "").startswith(prefix) and q.blocking and q.status in ("open", "answered")
               for q in output.questions)

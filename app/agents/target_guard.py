"""Missing request identity is never an estimation assumption.

No new wire fields: canonical identity slots use the existing per-item contract.
Canonical identity slots also protect older outputs that marked them optional.
"""
import re

from schema.schemas import Question
from app.agents.gaps import gaps_from_output, normalize_slot, question_gap

IDENTITY_SLOTS = {"target_identity", "target_screen", "target_function", "target_feature",
                  "target_data", "request_target", "request_meaning", "ambiguous_request"}


def required_target(stage, slot):
    return stage == "agent1" and normalize_slot(slot, "").split(":recheck")[0] in IDENTITY_SLOTS


def target_gaps(a1):
    if a1 is None:
        return []
    # Some older results include gaps captured before questions were finalized.
    gaps = {g.gap_id: g for g in gaps_from_output("agent1", a1)}
    for q in a1.questions:
        if q.status in ("open", "answered") and required_target("agent1", q.field):
            gap = question_gap("agent1", q)
            gaps[gap.gap_id] = gap
    return [g.model_copy(update={"blocking": True, "assumption_if_unknown": None})
            for g in gaps.values() if required_target(g.stage, g.slot)]


def blocked_target_ids(a1):
    if a1 is None:
        return set()
    ids = {i.item_id for i in a1.items}
    blocked = set()
    for gap in target_gaps(a1):
        # Missing/invalid item mapping cannot authorize an arbitrary target.
        blocked.update(gap.item_ids if gap.item_ids and set(gap.item_ids) <= ids else ids)
    return blocked


def analyzable_output(a1):
    """Projection only; the committed Agent 1 output and blocked items remain intact."""
    blocked = blocked_target_ids(a1)
    if not blocked:
        return a1
    out = a1.model_copy(deep=True)
    # A general quote must not silently become a quote for just the known subset.
    out.items = [i for i in out.items if i.item_id not in blocked and i.intent != "estimate_request"]
    ids = {i.item_id for i in out.items}
    out.questions = [q for q in out.questions if not required_target("agent1", q.field)
                     and set(q.item_ids) <= ids]
    out.gaps = [g for g in out.gaps if not required_target(g.stage, g.slot)
                and set(g.item_ids) <= ids]
    return out


# Narrow safety net for explicit unnamed references, not a general language classifier.
# Named targets ("회의 때 말한 로그인 화면") deliberately do not match.
_UNNAMED_REFERENCE = re.compile(
    r"(?:그때|지난번|저번|이전|전에|회의\s*때|회의에서).{0,24}"
    r"(?:말씀(?:드린|하신|한)|말한|얘기한|논의한)\s*(?:그\s*)?(?:화면|기능|데이터)")
_UNINFORMATIVE = {"예", "네", "아니요", "모름", "모르겠어요", "확인 불가", "알아서 해주세요",
                  "기본값", "기본으로", "기존대로"}


def _target_answer(inp, item_id, question_ids):
    for answer in reversed(inp.answers):
        if answer.question_id not in question_ids and f"대상 확인 항목: {item_id}\n" not in answer.text:
            continue
        text = answer.text.split("\n답: ", 1)[-1].split("\n", 1)[0].strip()
        if "(답변자가 모른다고 답했습니다." in answer.text:
            return False
        return (len(text) >= 2 and text not in _UNINFORMATIVE and not _UNNAMED_REFERENCE.search(text)
                and not any(w in text for w in ("모르", "모름", "미정", "확인 후", "알아서", "미확정")))
    return False


def ensure_target_questions(inp, output):
    """Keep reported identity questions mandatory; catch explicit meeting-only references.

    Only source spans are inspected, so a model-invented normalized screen name
    cannot make an unnamed request safe. No semantic identity inference is made.
    """
    out = output.model_copy(deep=True)
    for q in out.questions:
        if required_target(q.stage, q.field):
            q.blocking, q.assumption_if_unknown = True, None
    for item in out.items:
        if item.item_type in ("constraint", "deadline", "dependency"):
            continue
        source = " ".join(s.text for s in item.spans if inp.message_text[s.start:s.end] == s.text)
        if not source and len(out.items) == 1:
            source = inp.message_text
        if not _UNNAMED_REFERENCE.search(source):
            continue
        qid = f"{inp.context.case_id}-target-{item.item_id}"
        existing = [q for q in out.questions if required_target(q.stage, q.field)
                    and (not q.item_ids or item.item_id in q.item_ids)]
        if _target_answer(inp, item.item_id, {qid} | {q.question_id for q in existing}):
            continue
        if existing:
            continue
        out.questions.append(Question(
            question_id=qid, case_id=inp.context.case_id, stage="agent1", item_ids=[item.item_id],
            field="target_identity", text="어떤 화면·기능인가요(이름 또는 캡처)?",
            reason="대상을 알아야 이 항목을 산정할 수 있어요. 다른 항목은 먼저 분석할게요.",
            target="pm", blocking=True))
    # If the model omitted the unnamed request or its source mapping, do not
    # silently accept the remaining normalized items as the complete request.
    # With no trustworthy item mapping, ask at request level rather than guessing.
    global_id = f"{inp.context.case_id}-target-request"
    mapped = any(_UNNAMED_REFERENCE.search(span.text) for item in out.items for span in item.spans
                 if inp.message_text[span.start:span.end] == span.text)
    answered = any(_target_answer(inp, item.item_id, {global_id}) for item in out.items)
    answered = answered or _target_answer(inp, "*", {global_id})
    if _UNNAMED_REFERENCE.search(inp.message_text) and not mapped and not target_gaps(out) and not answered:
        out.questions.append(Question(
            question_id=global_id, case_id=inp.context.case_id, stage="agent1", item_ids=[],
            field="target_identity", text="회의에서 말씀하신 화면·기능은 무엇인가요?",
            reason="어느 항목에 해당하는지 확인하기 전에는 대상을 임의로 정하지 않아요.",
            target="pm", blocking=True))
    for gap in target_gaps(out):
        if not any(required_target(q.stage, q.field) and set(q.item_ids) == set(gap.item_ids)
                   for q in out.questions):
            out.questions.append(Question(
                question_id=gap.question_id or gap.gap_id, case_id=inp.context.case_id,
                stage="agent1", item_ids=gap.item_ids, field=gap.slot, text=gap.missing,
                reason=gap.impact, basis_refs=gap.basis_refs, target=gap.target, blocking=True))
    if target_gaps(out):
        out.status = "NEEDS_INPUT"
    return out

"""Deterministic fact identity and lossless question coalescing; no provider calls.

Item IDs denote affected outputs, not necessarily the subject being confirmed.
Cross-item reuse requires an explicit target or an unambiguous confirmation-item
relationship. Equal wording alone never establishes a shared subject.
"""
import re

from app.orchestration.run_coordination import QuestionBinding


def text_key(text):
    return ''.join(c for c in (text or '').casefold() if c.isalnum())


def _subject_label(item):
    # Structured item titles may carry a subject before a subtitle separator.
    # Do not infer a relationship from a bag of common words.
    title = re.split(r'\s+[—–]\s+|\s+-\s+', item.get('text', ''), maxsplit=1)[0]
    title = re.sub(r'\s+(?:추가|변경|삭제|확인|도입)$', '', title).strip()
    return text_key(title)


def subject_map(context):
    items = context.get('agent1', {}).get('items', [])
    by_id = {i['item_id']: i for i in items}
    result = {i: i for i in by_id}
    for item_id, item in by_id.items():
        target = item.get('target_item_id')
        if target in by_id and target != item_id:
            result[item_id] = target
        elif item.get('intent') == 'confirmation':
            label = _subject_label(item)
            candidates = [other_id for other_id, other in by_id.items()
                if other_id != item_id and other.get('intent') in {'change_request', 'estimate_request'}
                and len(label) >= 4 and label == _subject_label(other)]
            if len(candidates) == 1:
                result[item_id] = candidates[0]
    return result


def subjects(item_ids, context):
    mapping = subject_map(context)
    return tuple(sorted({mapping.get(i, i) for i in item_ids}))


def same_fact(left, right, context):
    if not left.policy or not right.policy:
        return False
    if left.policy.answer_owner != right.policy.answer_owner or left.target != right.target:
        return False
    fact = text_key(left.policy.information_need)
    if not fact or fact != text_key(right.policy.information_need):
        return False
    if subjects(left.item_ids, context) != subjects(right.item_ids, context):
        return False
    # Generic anonymous questions are not enough to join unrelated slots.
    if len(fact) < 6 and (left.slot or left.field) != (right.slot or right.field):
        return False
    resolved = [q for q in (left, right) if q.status == 'resolved']
    # History is immutable. Unknown/conflicting historical responses require
    # their existing follow-up policy, never replacement by an open duplicate.
    if any(q.disposition != 'provided' for q in resolved):
        return False
    if len(resolved) == 2 and (left.answer, left.answer_history) != (right.answer, right.answer_history):
        return False
    return True


def binding(question):
    return QuestionBinding(question_id=question.question_id, gap_ids=list(question.gap_ids),
        item_ids=list(question.item_ids), slot=question.slot or question.field, stage=question.stage,
        blocking=question.blocking, policy=question.policy.model_copy(deep=True), required=question.policy.block_level != 'none')


def union(values):
    return list(dict.fromkeys(values))


def _evidence(values):
    found = {}
    for e in values:
        found.setdefault(e.model_dump_json(), e)
    return list(found.values())


def merge_question(keep, other):
    """Keep a stable ID/history, enrich destinations, prefer usable choices."""
    if keep.question_id == other.question_id and keep == other:
        return keep
    if other.status == 'resolved' and other.disposition == 'provided' and keep.status != 'resolved':
        keep, other = other, keep
    original = binding(keep)
    links = {}
    for link in [*(keep.bindings or [original]), *(other.bindings or [binding(other)])]:
        key = (link.question_id, link.stage, link.slot, tuple(sorted(link.item_ids)))
        if key in links:
            links[key].gap_ids = union([*links[key].gap_ids, *link.gap_ids])
        else:
            links[key] = link.model_copy(deep=True)
    # A binding describes the original scope, never the already-expanded parent.
    keep.bindings = list(links.values())
    keep.item_ids = union([*keep.item_ids, *other.item_ids])
    keep.gap_ids = union([*keep.gap_ids, *other.gap_ids])
    keep.basis_refs = union([*keep.basis_refs, *other.basis_refs])
    all_evidence = [*keep.evidence, *other.evidence,
        *(e for group in keep.choice_evidence.values() for e in group),
        *(e for group in other.choice_evidence.values() for e in group)]
    keep.evidence = _evidence(all_evidence)
    if len(other.choices) >= 2 and len(keep.choices) < 2:
        keep.choices = list(other.choices)
        keep.choice_evidence = dict(other.choice_evidence)
        keep.text = other.text
        keep.allow_other = keep.allow_other and other.allow_other
    else:
        for label, ev in other.choice_evidence.items():
            if label in keep.choices:
                keep.choice_evidence[label] = _evidence([*keep.choice_evidence.get(label, []), *ev])
    stages = {'agent1': 0, 'agent2': 1, 'agent3': 2}
    keep.stage = min((keep.stage, other.stage), key=stages.get)
    rank = {'none': 0, 'final_review': 1, 'item': 2, 'run': 3}
    policy = keep.policy
    policy.block_level = max((policy.block_level, other.policy.block_level), key=rank.get)
    policy.affected_stages = union([*policy.affected_stages, *other.policy.affected_stages])
    policy.affected_outputs = union([*policy.affected_outputs, *other.policy.affected_outputs])
    policy.priority = max(policy.priority, other.policy.priority)
    policy.assumption_allowed = policy.assumption_allowed and other.policy.assumption_allowed
    keep.blocking = policy.block_level in {'item', 'run'}
    return keep


def coalesce_questions(coord, context):
    from app.core.event_log import emit_event
    questions = []
    redirects = {}
    for candidate in coord.questions:
        prior = next((q for q in questions if same_fact(q, candidate, context)), None)
        if prior is None:
            questions.append(candidate)
            continue
        merged = merge_question(prior, candidate)
        redirects[prior.question_id] = merged.question_id
        redirects[candidate.question_id] = merged.question_id
        questions[questions.index(prior)] = merged
        emit_event('clarification_question_merge', {'question_id': merged.question_id,
            'source_question_ids': [b.question_id for b in merged.bindings], 'gap_ids': merged.gap_ids,
            'item_ids': merged.item_ids, 'slot': merged.slot, 'affected_stages': merged.policy.affected_stages,
            'subject_item_ids': subjects(merged.item_ids, context), 'reason': 'same confirmed fact, owner and verified item subject'})
    coord.questions = questions
    if coord.question_hold:
        coord.question_hold.question_ids = union(redirects.get(i, i) for i in coord.question_hold.question_ids)
    return coord


def prior_for_decision(coord, gap, decision, context, sources=()):
    from app.orchestration.run_coordination import PMQuestion
    from app.orchestration.clarification_gate import decision_policy, evidence_ref, validated_question
    probe = PMQuestion(question_id=gap.question_id, field=gap.slot, slot=gap.slot, item_ids=gap.item_ids,
        text=decision.information_need or gap.lead.missing, stage=gap.stage, gap_ids=gap.gap_ids,
        target=decision.answer_owner if decision.answer_owner in {'pm', 'client'} else gap.target,
        policy=decision_policy(decision, gap), blocking=decision.block_level in {'item', 'run'},
        basis_refs=union([*gap.basis_refs, *decision.evidence_refs]),
        evidence=[evidence_ref(s) for s in sources if s['ref'] in set(gap.basis_refs + decision.evidence_refs)])
    text, choices, evidence, _ = validated_question(None, gap, decision, sources)
    if text:
        probe.text, probe.choices, probe.choice_evidence = text, choices, evidence
    return next((q for q in coord.questions if same_fact(q, probe, context)), None), probe


def blocking_item_ids(question):
    if question.bindings:
        return {i for b in question.bindings if b.policy.block_level in {'item', 'run'} for i in b.item_ids}
    return set(question.item_ids) if question.blocking else set()


def enrich_matched_question(question, gap):
    """A stable gap/slot may acquire a new producer question ID after a rerun."""
    from app.orchestration.run_coordination import PMQuestion
    if not question.policy:
        return
    source = next((b for b in question.bindings if set(b.item_ids) == set(gap.item_ids)
        and (set(b.gap_ids) & set(gap.gap_ids) or b.slot == gap.slot)), None)
    policy = source.policy if source else question.policy
    probe = PMQuestion(question_id=gap.question_id, field=gap.slot, slot=gap.slot, stage=gap.stage,
        gap_ids=gap.gap_ids, item_ids=gap.item_ids, text=question.text, target=question.target,
        blocking=policy.block_level in {'item', 'run'}, policy=policy.model_copy(deep=True), basis_refs=gap.basis_refs)
    merge_question(question, probe)


def validate_preserved_questions(old, new):
    """Only lossless, explicit fact bindings can replace immutable saved questions."""
    rank = {'none': 0, 'final_review': 1, 'item': 2, 'run': 3}
    by_id = {q.question_id: q for q in new.questions}
    for previous in old.questions:
        current = by_id.get(previous.question_id)
        if current == previous:
            continue
        current = current or next((q for q in new.questions if any(b.question_id == previous.question_id for b in q.bindings)), None)
        if current is None or not previous.policy or not current.policy or not current.bindings:
            return False
        if (text_key(previous.policy.information_need) != text_key(current.policy.information_need)
                or previous.target != current.target or previous.policy.answer_owner != current.policy.answer_owner):
            return False
        if previous.status == 'resolved' and (current.status, current.answer, current.disposition, current.answer_history) != (
                previous.status, previous.answer, previous.disposition, previous.answer_history):
            return False
        if previous.status == 'open' and current.status != 'open':
            # Reuse only an actually stored provided answer, never an AI-written answer.
            original = next((q for q in old.questions if q.question_id == current.question_id), None)
            if not original or original.status != 'resolved' or original.disposition != 'provided' or original.answer != current.answer:
                return False
        origins = previous.bindings or [binding(previous)]
        def retained(origin):
            return any(origin.model_dump(exclude={'gap_ids'}) == b.model_dump(exclude={'gap_ids'})
                and set(origin.gap_ids) <= set(b.gap_ids) for b in current.bindings)
        if any(not retained(origin) for origin in origins):
            return False
        if (not set(previous.item_ids) <= set(current.item_ids) or not set(previous.gap_ids) <= set(current.gap_ids)
                or not set(previous.basis_refs) <= set(current.basis_refs)
                or rank[current.policy.block_level] < rank[previous.policy.block_level]
                or (not previous.policy.assumption_allowed and current.policy.assumption_allowed)
                or not set(previous.policy.affected_stages) <= set(current.policy.affected_stages)
                or not set(previous.policy.affected_outputs) <= set(current.policy.affected_outputs)):
            return False
    return True

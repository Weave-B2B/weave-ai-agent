"""Offline scoring. Human semantic mappings, not another LLM, are the judge."""
from collections import Counter
from statistics import mean, median
import math

from .dataset import require_reviewed


def ratio(n, d):
    return {"n": n, "N": d, "value": n/d if d else None,
            "reason": None if d else "no comparable observations"}


def jaccard(a, b):
    a, b = set(a), set(b)
    return ratio(len(a & b), len(a | b))


def score_questions(case, *, observations, eligible_ids, mode, formal=True, verified_resolutions=()):
    """Score only the predeclared input scope; never infer mapping by wording.

    observations: one row per displayed question, with question_id,
    semantic_id (None for a reviewed novel/invalid question), reviewed,
    owner_ok, items_ok, answerable. A missing review stays unscored.
    eligible_ids: human-mapped candidate semantic IDs for isolated mode;
    integrated scope must be all gold semantic IDs. No future answers here.
    """
    if formal:
        require_reviewed([case])
    if mode not in {"isolated", "integrated"}:
        raise ValueError("unknown mode")
    gold = {g["semantic_id"]: g for g in case["gold_gaps"]}
    eligible = set(eligible_ids)
    if not eligible <= gold.keys() or (mode == "integrated" and eligible != set(gold)):
        raise ValueError("invalid scoring scope")
    resolved = {r["semantic_id"] for r in verified_resolutions
                if r.get("reviewed") is True and r.get("resolved") is True and r.get("evidence_verified") is True}
    if not resolved <= eligible:
        raise ValueError("resolution outside scoring scope")
    essential = {s for s in eligible if gold[s]["question_policy"] == "essential"} - resolved
    unique = {}
    for q in observations:
        qid = q["question_id"]
        if qid in unique and unique[qid] != q:
            raise ValueError("conflicting observations for same question ID")
        unique[qid] = q
    counts, covered = Counter(), set()
    seen = set()
    judged_redundancy = 0
    for q in unique.values():
        if q.get("reviewed") is not True:
            counts["pending"] += 1
            continue
        sid = q.get("semantic_id")
        if sid is not None and sid not in gold:
            raise ValueError("unknown semantic mapping")
        if sid is not None and sid not in eligible:
            # An actual extra displayed question still belongs in precision.
            # Only unpresented gold facts are excluded from recall's denominator.
            counts["out_of_scope"] += 1
            sid = None
        counts["reviewed"] += 1
        judged_redundancy += type(q.get("redundant")) is bool or sid is not None
        redundant = (sid is not None and sid in seen) or q.get("redundant") is True
        if redundant:
            counts["redundant"] += 1
        if sid is not None:
            seen.add(sid)
        if q.get("answerable") is not None:
            counts["answerability_N"] += 1
            counts["answerable"] += q["answerable"] is True
        policy = gold[sid]["question_policy"] if sid is not None else None
        valid = q.get("owner_ok") is True and q.get("items_ok") is True
        if valid and not redundant and policy in {"essential", "optional"}:
            counts["necessary"] += 1
        if valid and not redundant and policy == "essential":
            counts["strict"] += 1
            if sid in essential:
                covered.add(sid)
    result = {
        "mode": mode, "formal": formal, "eligible_gold": len(eligible),
        "displayed_questions": len(unique), "pending_review": counts["pending"],
        "out_of_scope": counts["out_of_scope"],
        "necessity_precision": ratio(counts["necessary"], len(unique)),
        "strict_precision": ratio(counts["strict"], len(unique)),
        "essential_recall": ratio(len(covered), len(essential)),
        "answerability": ratio(counts["answerable"], len(unique)),
        "redundancy": ratio(counts["redundant"], len(unique)),
        "verified_resolved_essential": len(resolved),
    }
    if counts["pending"]:
        result["formal"] = False
        result["provisional_reason"] = "unmapped questions require review"
        # Pending mappings are unknown, not correct, incorrect or absent. Keep
        # the full displayed denominator and withhold rates until adjudication.
        for key in ("necessity_precision", "strict_precision", "essential_recall", "redundancy"):
            result[key]["value"] = None
            result[key]["reason"] = "pending semantic review"
    elif judged_redundancy != len(unique):
        result["redundancy"]["value"] = None
        result["redundancy"]["reason"] = "redundancy review incomplete"
    if counts["answerability_N"] != len(unique):
        result["answerability"]["value"] = None
        result["answerability"]["reason"] = "answerability review incomplete"
    return result


def score_actions(case, observations, eligible_ids, *, formal=True):
    """New Gate only: allowed action sets, not exact single gold actions."""
    if formal:
        require_reviewed([case])
    gold = {g["semantic_id"]: g for g in case["gold_gaps"]}
    eligible = set(eligible_ids)
    if not eligible <= gold.keys() or not set(observations) <= eligible:
        raise ValueError("invalid action scope")
    matched = sum(observations.get(s, {}).get("action") in gold[s]["expected_actions"] for s in eligible)
    blocks = sum(observations.get(s, {}).get("block_level") == gold[s]["expected_block_level"] for s in eligible)
    return {"allowed_action": ratio(matched, len(eligible)),
            "block_level": ratio(blocks, len(eligible)), "missing": len(eligible-set(observations)),
            "formal": formal}


def score_events(case, *, eligible_ids, block_events=(), resolutions=(),
                 continuations=(), covered_item_ids=None, formal=True):
    """Human-reviewed event facts only; missing observations remain N/A.

    block_events: semantic_id, actual_block_level, reviewed, optional event_id.
    resolutions: semantic_id, evidence_verified, resolved, reviewed.
    continuations: semantic_id, resumed_correctly, gap_resolved, reviewed.
    No block level is inferred from a legacy question's boolean alone.
    """
    if formal:
        require_reviewed([case])
    gold = {g["semantic_id"]: g for g in case["gold_gaps"]}
    ids = set(eligible_ids)
    if not ids <= gold.keys():
        raise ValueError("invalid scoring scope")
    blocks = [b for b in block_events if b.get("reviewed") and b.get("semantic_id") in ids]
    active = [b for b in blocks if b.get("actual_block_level") not in (None, "none")]
    # Exact level mismatch is exposed separately: item vs final_review is not
    # an ordinal scale. Reviewer explicitly marks whether a protection was excessive.
    judged = [b for b in active if type(b.get("excessive")) is bool]
    protected = [b for b in blocks if gold[b["semantic_id"]]["expected_block_level"] != "none"]
    judged_protection = [b for b in protected if type(b.get("protection_missing")) is bool]
    checked = [r for r in resolutions if r.get("reviewed") and r.get("semantic_id") in ids]
    expected_turns = {t["semantic_id"]: t for t in case.get("expected_continuation", [])}
    turns = [t for t in continuations if t.get("reviewed") and t.get("semantic_id") in ids
             and t.get("semantic_id") in expected_turns]
    sufficient = [t for t in turns if expected_turns[t["semantic_id"]]["sufficient"]]
    expected_sufficient = {sid for sid, t in expected_turns.items() if sid in ids and t["sufficient"]}
    resolved_turns = {t["semantic_id"] for t in sufficient
                      if t.get("gap_resolved") is True and t.get("resumed_correctly") is True}
    return {"block_level_agreement": ratio(sum(b.get("actual_block_level") == gold[b["semantic_id"]]["expected_block_level"] for b in blocks), len(blocks)),
            "false_blocking": ratio(sum(b["excessive"] for b in judged), len(judged)),
            "missed_protection": ratio(sum(b["protection_missing"] for b in judged_protection), len(judged_protection)),
            "verified_resolution": ratio(sum(r.get("evidence_verified") is True and r.get("resolved") is True for r in checked), len(checked)),
            "sufficient_answer_resolution": ratio(len(resolved_turns), len(expected_sufficient)),
            "missing_continuation_observations": len(expected_sufficient-{t["semantic_id"] for t in sufficient}),
            "unknown_or_insufficient_turns": len(turns)-len(sufficient),
            "covered_item_ids": sorted(set(covered_item_ids)) if covered_item_ids is not None else None,
            "formal": formal, "missing_block_observations": len(ids-{b["semantic_id"] for b in blocks})}


def effort_totals(output):
    """Use server-finalized MD lines, never cost or elapsed days as effort."""
    estimates = output.get("estimates")
    if not isinstance(estimates, list) or not estimates:
        return None
    if any(e.get("status") != "draft" or not e.get("lines") for e in estimates):
        return None
    roles = Counter()
    for e in estimates:
        for line in e.get("lines", []):
            md = line["md"]
            if isinstance(md, bool) or not isinstance(md, (float, int)) or not math.isfinite(md) or md < 0:
                raise ValueError("invalid MD")
            roles[line["role"]] += md
    return {"total": sum(roles.values()), "roles": dict(roles)}


def deviation(a, b):
    if a is None or b is None:
        return None
    absolute = abs(a-b)
    denom = abs(a)+abs(b)
    return {"absolute_md": absolute, "relative_pct": 200*absolute/denom if denom else 0,
            "zero_pair": denom == 0}


def effort_pair(a, b):
    x, y = effort_totals(a), effort_totals(b)
    if x is None or y is None:
        return {"total": None, "roles": {}, "missing": True,
                "estimability_agreement": (x is None) == (y is None)}
    return {"total": deviation(x["total"], y["total"]),
            "roles": {r: deviation(x["roles"].get(r, 0), y["roles"].get(r, 0))
                      for r in sorted(x["roles"].keys() | y["roles"].keys())},
            "missing": False, "estimability_agreement": True}


PAIR_KEYS = ("case_id", "family_id", "role", "structure_hash", "provider",
             "model", "effort", "prompt_hash", "schema_hash", "input_hash",
             "state_hash", "snapshot_hash", "purpose")


def comparable(a, b):
    return (all(k in a and k in b and a[k] == b[k] for k in PAIR_KEYS)
            and all(a.get(k) is not None for k in PAIR_KEYS if k != "effort")
            and a.get("repeat_id") is not None and b.get("repeat_id") is not None
            and a["repeat_id"] != b["repeat_id"]
            and not a.get("cached_response") and not b.get("cached_response")
            and a.get("status") == b.get("status") == "ok")


def stability(a, b):
    if not comparable(a, b):
        return {"value": None, "reason": "not an independent same-input pair"}
    role = a["role"]
    x, y = a["output"], b["output"]
    if role == "agent3":
        return effort_pair(x, y)
    if role == "supervisor":
        def arguments(output):
            args = output.get("normalized_args", output.get("args"))
            if args is None:
                return None
            return {k: sorted(v) if k == "item_ids" else v for k, v in args.items()}
        return {"action_agreement": x["action"] == y["action"],
                "target_agreement": arguments(x) == arguments(y)
                if arguments(x) is not None and arguments(y) is not None else None}
    if role == "gate" and "semantic_actions" in x and "semantic_actions" in y:
        ids = set(x["semantic_actions"]) | set(y["semantic_actions"])
        return {"action_block_agreement": ratio(sum(
            x["semantic_actions"].get(s) == y["semantic_actions"].get(s) for s in ids), len(ids))}
    if role in {"writer", "isolated", "replay"} and "reviewed_semantic_questions" in x and "reviewed_semantic_questions" in y:
        return {"question_jaccard": jaccard(x["reviewed_semantic_questions"], y["reviewed_semantic_questions"]),
                "both_empty": not x["reviewed_semantic_questions"] and not y["reviewed_semantic_questions"]}
    return {"value": None, "reason": "semantic mapping or supported role required"}


def summarize_deviations(rows):
    valid = [r for r in rows if r is not None]
    def summary(key):
        values = sorted(r[key] for r in valid)
        if not values:
            return None
        return {"mean": mean(values), "median": median(values),
                "p90": values[math.ceil(.9*len(values))-1], "max": max(values)}
    return {"pairs": len(valid), "missing": len(rows)-len(valid),
            "zero_pairs": sum(r["zero_pair"] for r in valid),
            "absolute_md": summary("absolute_md"), "relative_pct": summary("relative_pct")}


def score_choices(case, *, observations, formal=True):
    """Score choice necessity, quality, free-input preservation, and pipeline preservation.

    Each observation row has: question_id, choices (displayed list[str]),
    expected_choices (optional list[str] from raw Writer/suggested_options/validator),
    choice_requirement ('required' | 'optional' | 'free_text_only' | 'no_question'),
    reviewed (bool), choice_appropriate (bool | None), reserved_or_id_leak (bool, default False).
    """
    if formal:
        require_reviewed([case])
    unique = {}
    for row in observations:
        qid = row["question_id"]
        if qid in unique and unique[qid] != row:
            raise ValueError("conflicting choice observations for same question ID")
        unique[qid] = row
    total = len(unique)
    pending = sum(1 for r in unique.values() if r.get("reviewed") is not True)
    reviewed_rows = [r for r in unique.values() if r.get("reviewed") is True]

    with_choices = [r for r in reviewed_rows if r.get("choices")]
    appropriate = [r for r in with_choices if r.get("choice_appropriate") is True and not r.get("reserved_or_id_leak")]

    req_rows = [r for r in reviewed_rows if r.get("choice_requirement") == "required"]
    req_covered = [r for r in req_rows if len(r.get("choices") or []) >= 2 and r.get("choice_appropriate") is True]

    free_rows = [r for r in reviewed_rows if r.get("choice_requirement") == "free_text_only"]
    free_preserved = [r for r in free_rows if not (r.get("choices") or [])]

    expected_rows = [r for r in reviewed_rows if r.get("expected_choices")]
    preserved_rows = [
        r for r in expected_rows
        if all(opt in (r.get("choices") or []) for opt in r["expected_choices"])
    ]

    result = {
        "formal": formal and pending == 0,
        "displayed_questions": total,
        "pending_review": pending,
        "with_choices_count": len(with_choices),
        "choice_quality_rate": ratio(len(appropriate), len(with_choices)),
        "option_needed_recall": ratio(len(req_covered), len(req_rows)),
        "free_input_preservation": ratio(len(free_preserved), len(free_rows)),
        "choice_preservation_rate": ratio(len(preserved_rows), len(expected_rows)),
        "reserved_or_id_leaks": sum(1 for r in reviewed_rows if r.get("reserved_or_id_leak")),
    }
    if pending:
        result["formal"] = False
        result["provisional_reason"] = "unreviewed choice observations"
        for k in ("choice_quality_rate", "option_needed_recall", "free_input_preservation", "choice_preservation_rate"):
            result[k]["value"] = None
            result[k]["reason"] = "pending choice review"
    return result

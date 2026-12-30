"""역할별 채점. 정답 초안(answers.json)은 이 파일만 읽는다. 실행 코드는 읽지 않는다.

자동으로 계산하는 값(auto)과 사람이 확인할 목록(human)을 나눠 돌려준다. 승인 여부는 검수표가 정하고
승인되지 않은 역할의 점수는 참고용이다. 정규식 일치는 후보 표시일 뿐 내용의 옳고 그름을 확정하지 않는다.
"""
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean, pstdev
import json
import re

HERE = Path(__file__).resolve().parent
NEGATED = re.compile(r"제외|없이|않|불필요|필요 없|취소|철회|미루|미뤘|빼고|별도 협의|미포함")
DOCUMENT_ID = re.compile(r"[A-Z]{2,4}-[A-Z]{1,2}-\d{3}|\b(?:WV-F|AT-|CO-|F-|S-|C-|Q-)\d{2}\b")   # eval/run_eval.py의 지표를 WEAVE 문서 번호에 맞춤
INTERNAL = re.compile(r"[A-Z]+-?\d*-\d+|gap-|slot|item_id|[a-z]+_[a-z]+|Agent ?\d|WV-F\d+|API|스키마|파라미터", re.I)


def answers():
    return json.loads((HERE / "answers.json").read_text())


def ratio(values):
    values = [v for v in values if v is not None]
    return mean(values) if values else None


def role_calls(row, tool=None):
    return [c for c in row["model_calls"] if c["role"] == row["isolated_role"] and (tool is None or c["tool"] == tool)]


def _choice(raw):
    if not raw:
        return None
    args = raw.get("args") or {}
    return {"action": raw["action"], "item_ids": sorted(args.get("item_ids") or []), "quote_item_id": args.get("quote_item_id"),
            "kind": args.get("kind")}


def supervisor(row, gold):
    """첫 선택과 최종 선택, 행동과 대상을 각각 채점한다. 검증 거절과 형식 오류 재시도는 따로 센다."""
    calls = role_calls(row, "choose_next_action")
    first = _choice(calls[0].get("output")) if calls and calls[0]["status"] == "ok" else None
    final = _choice((row.get("role_output") or {}).get("decision"))
    accept = gold["expected"] + gold["alternatives"]

    def action(c):
        return bool(c) and any(c["action"] == g["action"] for g in accept)

    def target(c, pool=accept):
        return bool(c) and any(c["action"] == g["action"] and c["item_ids"] == sorted(g.get("item_ids", []))
                               and c["quote_item_id"] == g.get("quote_item_id") for g in pool)

    kinds = [g["kind"] for g in accept if g.get("kind")]
    wrong_items = set(final["item_ids"]) & set(gold["excluded_item_ids"]) if final else set()
    alternative = target(final) and not target(final, gold["expected"])
    return {"auto": {"first_action": action(first), "final_action": action(final), "first_target": target(first), "final_target": target(final),
                     "best_target": target(final, gold["expected"]), "excluded_included": bool(wrong_items) and not alternative,
                     "rejected_first": len(calls) > 1 and calls[0]["status"] == "ok", "retries": max(0, len(calls) - 1),
                     "no_valid_choice": final is None,
                     "kind": final["kind"] in kinds if final and kinds else None},
            "choice": final and {k: final[k] for k in ("action", "item_ids", "quote_item_id")},
            "human": [f"제외해야 할 항목이 포함됨: {sorted(wrong_items)}"] if wrong_items and not alternative else []}


REQUEST = {"change_request", "estimate_only", "estimate_request", "defect", "issue_report"}
QUESTION = {"confirmation", "status_check"}
SIDE = ("constraint", "deadline", "dependency")


def purpose(intents):
    """요청인지 확인 질문인지. 정답이 둘 다 인정하거나 일정·전달처럼 어느 쪽도 아니면 None."""
    kinds = {"request" if i in REQUEST else "question" if i in QUESTION else None for i in intents} - {None}
    return kinds.pop() if len(kinds) == 1 else None


def agent1(row, gold):
    """여러 요청을 모두 뽑았는지, 요청과 확인 질문을 구분했는지, 빠뜨린 항목이 있는지를 따로 센다.

    확인 질문은 대상이 제약·일정이어도 답해야 할 항목이므로 정답과 맞춰 본다. 정답에 없는 제약·일정·전달 항목은
    감점하지 않고 사람이 볼 목록에만 남긴다.
    """
    out = (row.get("output") or {}).get("agent1") or {}
    accepts = {x for g in gold["items"] for x in g["intent"]}
    items = [i for i in out.get("items", []) if i["intent"] != "constraint" and (i["intent"] != "inform" or "inform" in accepts)
             and (i["item_type"] not in SIDE or i["intent"] in QUESTION | {"schedule", "inform"})]
    side = {i["item_id"] for i in items if i["item_type"] in SIDE or i["intent"] in ("inform", "schedule")}
    unscored = []
    text = {i["item_id"]: " ".join([i["text"], *(s["text"] for s in i.get("spans", []))]) for i in items}
    left, matched, wrong_intent = list(gold["items"]), [], []
    extra, near = [], {}
    for i in items:
        hits = [g for g in left if re.search(g["any"], text[i["item_id"]], re.I | re.S)]
        hits.sort(key=lambda g: i["intent"] not in g["intent"])          # 목적까지 맞는 정답을 먼저 짝짓는다
        if hits and i["intent"] in hits[0]["intent"]:
            matched.append(hits[0]["name"])
            left.remove(hits[0])
        elif i["intent"] == "estimate_request":
            continue                                                      # '견적' 표현이 있으면 코드가 붙이는 항목
        elif hits:
            wrong_intent.append(i["item_id"])
            near.setdefault(hits[0]["name"], i["intent"])
        else:
            (unscored if i["item_id"] in side else extra).append(i["item_id"])
    required = [g for g in gold["items"] if not g.get("optional")]
    missed = [g["name"] for g in left if not g.get("optional")]
    violations = [(e["name"], i["item_id"]) for e in gold["excluded"] for i in items
                  if i["intent"] in e["intent"] and re.search(e["any"], i["text"], re.I) and not NEGATED.search(i["text"])]
    predicted = len(matched) + len(wrong_intent) + len(extra)
    precision = len(matched) / predicted if predicted else 0.0
    recall = (len(required) - len(missed)) / len(required)
    confused = [g["name"] for g in left if g["name"] in near and purpose(g["intent"]) and purpose([near[g["name"]]])
                and purpose(g["intent"]) != purpose([near[g["name"]]])]
    omitted = [n for n in missed if n not in near]
    told = [g for g in gold["items"] if purpose(g["intent"]) and (g["name"] in matched or g["name"] in near)]
    question = [q["text"] for q in out.get("questions", [])]
    asked = any(re.search(gold["needs_question"], q) for q in question) if gold.get("needs_question") else None
    return {"auto": {"precision": precision, "recall": recall, "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
                     "exclusion_kept": not violations, "target_question": asked, "all_found": not missed,
                     "omission": len(omitted) / len(required),
                     "request_vs_question": 1 - len([g for g in told if g["name"] in confused]) / len(told) if told else None},
            "omitted": omitted,
            "found_items": {g["name"]: g["name"] in matched for g in gold["items"]},
            "counts": {"matched": len(matched), "predicted": predicted, "required": len(required), "found": len(required) - len(missed),
                       "omitted": len(omitted), "confused": len(confused), "judged": len(told)},
            "human": [f"누락 후보: {m}" for m in omitted] + [f"요청과 확인 질문을 혼동: {m}" for m in confused]
            + [f"정답에 없는 일정·제약·전달 항목(감점 없음): {i}" for i in unscored] + [f"목적이 다른 항목: {i}" for i in wrong_intent] + [f"정답에 없는 항목: {i}" for i in extra]
            + [f"제외·철회 위반 후보: {n} ({i})" for n, i in violations]}


def _wrong_scope(want, got):
    if got in want:
        return None
    if got == "unclear":
        return SERIOUS[7]
    if "approved_change" in want:
        return SERIOUS[6]
    return SERIOUS[4] if "out_of_scope" in want else SERIOUS[5] if got == "out_of_scope" else None


def agent2(row, gold, spec, sections):
    by_text = {i["item_id"]: i["text"] for i in ((row.get("output") or {}).get("agent1") or {}).get("items", [])}
    key = {i["text"]: i["key"] for i in spec["items"]}
    result, human = {}, []
    for item_id, saved in row["a2_partial"].items():
        name = key.get(by_text.get(item_id))
        if name not in gold:
            continue
        g, a, steps = gold[name], saved["assessment"], row["a2_items"].get(item_id, {})
        cited = " ".join(e["quote"] + " " + sections.get((e["doc_id"], e["section_id"]), "") for e in a["evidence"])
        found = [c for c in g["codes"] if c in cited]
        result[name] = {"got": a["label"], "label": a["label"] in g["label"], "evidence": bool(found), "steps": steps.get("choose_next_actions", 0),
                        "searches": steps.get("search_docs", 0), "reads": steps.get("get_section", 0),
                        "forced": bool(steps.get("submit_judgment")),
                        "leaked_id": bool(DOCUMENT_ID.search(a["confirmation_answer"])) if a.get("confirmation_answer") else None}
        if not found or not result[name]["label"]:
            human.append(f"{name}: 판정 {a['label']}, 인용 근거에 기대 조항 {'있음' if found else '없음'}")
    missing = [k for k in gold if k not in result]
    rows = list(result.values()) + [{"got": None, "label": False, "evidence": False, "steps": None, "searches": None, "reads": None, "forced": None, "leaked_id": None}] * len(missing)
    # 계약 밖은 맞는 조항이 없을 수 있어 근거를 보지 않는다. 계약 포함·승인된 변경만 근거까지 맞아야 한다(사용자 결정)
    needed = [result.get(k, {}).get("evidence", False) for k, g in gold.items() if "out_of_scope" not in g["label"]]
    actions = [len((c.get("output") or {}).get("actions", [])) for c in role_calls(row, "choose_next_actions")]
    return {"auto": {"actions_per_call": ratio(actions), "answer_with_internal_id": ratio(r["leaked_id"] for r in rows),
                     "scope": ratio(r["label"] for r in rows), "evidence_recall": ratio(r["evidence"] for r in rows), "needed_evidence": ratio(needed),
                     "forced_judgment": ratio(r["forced"] for r in rows), "steps_per_item": ratio(r["steps"] for r in rows)},
            "items": result, "mistakes": [k for n, r in result.items() if (k := _wrong_scope(gold[n]["label"], r["got"]))],
            "human": human + [f"{k}: 판정이 없음" for k in missing]}


APP_WORK = {"화면", "앱 화면", "서버 연결", "기존 로그인 연결", "배포 준비", "두 운영체제 대응"}


def agent3(row, gold):
    impact = (row.get("role_output") or {}).get("impact")
    if not impact:
        return {"auto": {"required": 0.0, "forbidden": None, "evidence": None, "duplicate": None, "estimated": False, "all_items": False, "held_ok": False}, "hours": None, "held": [],
                "mistakes": [],                                      # 형식 오류나 운영 검사 거절. 판단 실수와 섞지 않는다
                "human": ["산정 결과가 없음"]}
    lines = [(e, line) for e in impact["estimates"] for line in e["lines"]]
    acts, where = [], defaultdict(set)
    for _, line in lines:
        for a in (line.get("effort_prediction") or {}).get("activities", []):
            acts.append((line, a))
            where[re.sub(r"\W+", "", a["name"]).lower()].add(tuple(line["item_ids"]))
    text = [" ".join([line["task"], a["name"], a["deliverable"]]) for line, a in acts]
    covered = {name: any(re.search(rx, t, re.I) for t in text) for name, rx in gold["required"].items()}
    forbidden = [t for t in text for rx in gold["forbidden"] if re.search(rx, t, re.I) and not NEGATED.search(t)]
    repeated = [name for name, items in where.items() if len(items) > 1]     # 이름이 같은 것만 후보로 잡는다. 내용이 다르면 대조해서 푼다
    free = [t for t in forbidden if any(re.search(rx, t, re.I) for rx in gold.get("free", []))]
    asked = {i["item_id"] for i in ((row.get("output") or {}).get("agent1") or {}).get("items", []) if i["intent"] == "change_request"}
    asked -= {k for k, v in row.get("a2_partial", {}).items() if v["assessment"]["label"] == "in_scope"}
    # 이유를 밝히고 미산정으로 둔 요청은 누락이 아니라 보류다. 운영 지시도 수행할 직군이 없으면 미산정과 질문을 요구한다
    held = {i for e in impact["estimates"] if e.get("status") == "not_estimable" and not e["lines"] and (e.get("schedule") or {}).get("reason") for i in e["item_ids"]}
    asking = {i for q in impact.get("questions", []) if q.get("target") == "pm" and q.get("status", "open") == "open" for i in q["item_ids"]}
    unpriced = asked - {i for line, _ in acts for i in line["item_ids"]}
    dropped = unpriced - held
    # 2026-12-26 사용자 결정: 직군이 없어 보류하고 PM에게 물었으면 운영 지시대로 한 것이므로 정답이다. 산정한 나머지 요청의 작업은 그대로 본다
    reasons = [e["schedule"]["reason"] for e in impact["estimates"] if held & unpriced & set(e.get("item_ids", []))]
    held_ok = bool(reasons) and not dropped and held & unpriced <= asking and all(re.search("직군|인력", r) for r in reasons) \
        and (not acts or all(ok for name, ok in covered.items() if name not in APP_WORK))
    return {"auto": {"required": ratio(covered.values()), "forbidden": bool(forbidden), "duplicate": bool(repeated), "all_items": not unpriced, "held_ok": held_ok,
                     "evidence": ratio(bool(a.get("evidence_refs")) for _, a in acts), "estimated": bool(acts)},
            "covered": covered, "held": sorted(held & unpriced),
            "mistakes": [SERIOUS[0]] * (len(forbidden) > len(free)) + [SERIOUS[1]] * bool(free) + [SERIOUS[3]] * bool(dropped),
            "hours": sum(a["base_hours"] for _, a in acts),              # 정답 공수가 없으므로 맞고 틀림을 계산하지 않는다
            "human": [f"산정 보류: {i}" for i in sorted(held & unpriced)] + [f"산정하지 않은 요청: {i}" for i in sorted(dropped)] + [f"빠진 작업 후보: {n}" for n, ok in covered.items() if not ok] + [f"넣으면 안 되는 작업 후보: {t}" for t in forbidden]
            + [f"두 항목에 겹친 활동: {n}" for n in repeated] + [f"중복 계산 확인: {s}" for s in gold["shared"]]
            + ["근거가 실제로 공수를 뒷받침하는지 확인"]}


def gate(row, gold):
    """slot마다 모델의 마지막 판단을 본다. 가정은 내용을 적었을 때만 인정한다. pair는 같은 사실이라 어느 쪽으로 물어도 된다."""
    out = row.get("role_output") or {}
    slot = {g["gap_id"]: g["slot"] for g in out.get("gaps", [])}

    def verdict(d):
        return "SAME" if d.get("same_as") else "ASSUME_BLANK" if d["action"] == "ASSUME" and not (d.get("assumption") or "").strip() else d["action"]
    raw, said = {}, {}
    for call in role_calls(row, "decide_clarification"):                  # 조사 뒤 다시 판단했으면 마지막 판단을 쓴다
        for d in (call.get("output") or {}).get("decisions", []):
            raw[slot.get(d["gap_id"])], said[slot.get(d["gap_id"])] = verdict(d), d.get("assumption")
    applied = {slot.get(d["gap_id"]): verdict(d) for d in out.get("decisions", [])}
    want, kind, pair = gold["actions"], gold["kind"], gold.get("pair")

    def right(got):
        ok = {s: got.get(s) in w for s, w in want.items()}
        if pair:
            a, b = pair
            turned = {a: got.get(a) in want[b], b: got.get(b) in want[a]}
            ok.update(turned if all(turned.values()) else {})
        return ok
    model, final = right(raw), right(applied)
    twice = bool(pair) and all(raw.get(s) == "ASK" for s in pair)
    need = [s for s in want if kind[s] in ("customer", "pending")]
    mistakes = ["협의 중인 것을 임의로 결정"] * sum(kind[s] == "pending" and raw.get(s) in ("ASSUME", "ASSUME_BLANK", "RESOLVE") for s in want)
    mistakes += ["필요한 내용을 말없이 무시"] * sum(raw.get(s) == "IGNORE" or kind[s] == "customer" and raw.get(s) == "ASSUME_BLANK" for s in need if not model[s])
    mistakes += ["이미 답한 내용을 다시 질문"] * sum(kind[s] == "answered" and raw.get(s) == "ASK" for s in want) + ["같은 내용을 두 번 질문"] * twice
    return {"auto": {"decision": ratio(model.values()), "decision_after_rules": ratio(final.values()),
                     "missed_need": ratio(not model[s] for s in need),
                     "asked": ratio(raw.get(s) == "ASK" for s in want if kind[s] == "customer"),      # 묻기와 가정을 모두 인정하므로 비율을 따로 적는다
                     "needless_question": ratio(raw.get(s) == "ASK" and not model[s] for s in want if s not in need)},
            "gaps": {s: {"model": raw.get(s), "applied": applied.get(s), "ok": model[s], "assumption": said.get(s)} for s in want}, "mistakes": mistakes,
            "human": [f"{s}: 모델 {raw.get(s)}, 규칙 적용 뒤 {applied.get(s)}" for s, ok in model.items() if not ok]
            + [f"{s}: 가정 내용이 원문과 어긋나지 않는지 확인: {said[s]}" for s in need if raw.get(s) == "ASSUME"]}


READ = ("easy", "choices_ok", "not_answered")                              # 문장을 읽어야 아는 기준. 모델 이름을 가리고 읽어 adjudication.json에 적는다


def writer(row, gold, rubric):
    """화면에 나가는 문장을 본다. 모델 문장이 운영 검사에서 버려져 기본 문장으로 바뀌었으면 kept가 False다."""
    questions = [q for q in (row.get("role_output") or {}).get("questions", []) if q["stage"] == "agent3"]
    if not questions:
        return {"auto": {"published": False, "topic": None, "single": None, "plain": None, "kept": None, **dict.fromkeys(READ)}, "human": ["표시된 질문이 없음"]}
    raw = [q for c in role_calls(row, "write_confirmed_questions") for q in (c.get("output") or {}).get("questions", [])]
    q = questions[0]
    return {"auto": {"published": True, "topic": bool(re.search(gold["topic"], q["text"])), "single": q["text"].count("?") == 1,
                     "plain": not INTERNAL.search(q["text"]), "kept": any(r["question"].strip() == q["text"].strip() for r in raw), **dict.fromkeys(READ)},
            "question": q["text"], "choices": q["choices"], "draft": [{"question": r["question"], "choices": [c["label"] for c in r["choices"]]} for r in raw],
            "human": list(rubric)}


def draft_passed(scored, gold, fix):
    """운영 검사가 바꾸기 전, 모델이 쓴 문장만 본 보조 점수. fix는 이름을 가리고 읽은 결과 중 자동 결과와 다른 것이다."""
    if not scored.get("draft"):
        return False
    q = scored["draft"][0]["question"]
    return all({"topic": bool(re.search(gold["topic"], q)), "single": q.count("?") == 1, "plain": not INTERNAL.search(q),
                **{k: v for k, v in fix.items() if k != "reason"}}.values())


def usage(row):
    """호출 수와 토큰. 캐시 토큰은 할인 전 비용과 따로 보여 준다(장부는 할인을 넣지 않아 실제보다 높게 잡는다)."""
    used = [t["usage"] for t in row["attempts"] if t["role"] == row["isolated_role"] and t.get("usage")]
    total = {k: sum(u.get(k) or 0 for u in used) for k in ("input_tokens", "cached_input_tokens", "output_tokens")}
    return {"calls": len(row["attempts"]), **total, "krw": sum(t["cost_micro_krw"] or 0 for t in row["attempts"]) / 1e6}


def score_role(row, spec, book, sections=None):
    """실행 결과 하나를 채점한다. 인프라 문제로 끝난 실행은 모델 성능에 넣지 않고 None을 돌려준다."""
    if (row.get("stop") or {}).get("infra"):
        return None
    return {**_score(row, spec, book, sections), "usage": usage(row)}


def _score(row, spec, book, sections):
    role, sid = row["isolated_role"], spec["id"]
    if role == "agent2":
        return agent2(row, book["agent2"][sid], spec, sections or {})
    if role == "writer":
        return writer(row, book["writer"]["cases"][sid], book["writer"]["rubric"])
    return {"supervisor": supervisor, "agent1": agent1, "agent3": agent3, "gate": gate}[role](row, book[role][sid])


def passed(role, scored):
    """장표에 쓰는 '성공' 한 건의 뜻. 자동 채점이며 사람 검수 전에는 잠정값이다."""
    a = scored["auto"]
    return bool({"supervisor": lambda: a["final_target"],
                 "agent1": lambda: a["all_found"] and a["exclusion_kept"] and a["target_question"] is not False,
                 "agent2": lambda: a["scope"] == 1 and a["needed_evidence"] in (None, 1),
                 "agent3": lambda: (a["held_ok"] or a["required"] == 1 and a["all_items"]) and not a["forbidden"] and not a["duplicate"],
                 "gate": lambda: a["decision"] == 1,
                 "writer": lambda: a["published"] and a["topic"] and a["single"] and a["plain"] and a["kept"] and all(a[k] is not False for k in READ)}[role]())


SERIOUS = ("취소·제외한 요청을 되살림", "무상 수정에 비용 청구", "모르는데 임의로 결정", "요청을 통째로 누락",
           "유료 일을 무상으로 판정", "무상 일을 유료로 판정", "이미 합의한 변경을 못 찾음", "분명한데 판단 보류",
           "협의 중인 것을 임의로 결정", "필요한 내용을 말없이 무시", "이미 답한 내용을 다시 질문", "같은 내용을 두 번 질문")


def serious(role, scored, gold):
    """사용자가 정한 큰 사고. 탈락시키지 않고 건수만 센다. Agent 1은 비용을 정하지 않으므로 비용 청구가 나오지 않는다."""
    a, out = scored["auto"], []
    if role in ("agent2", "agent3", "gate"):
        return list(scored["mistakes"])
    if role == "agent1":
        out += [SERIOUS[0]] * (not a["exclusion_kept"]) + [SERIOUS[2]] * (a["target_question"] is False)
        asks = {g["name"] for g in gold["items"] if set(g["intent"]) <= {"change_request", "defect", "issue_report"}}
        out += [SERIOUS[3]] * bool(asks & set(scored["omitted"]))
    if role == "supervisor":
        c, links = scored["choice"], [g for g in gold["expected"] if g["action"] == "link_quote"]
        if c and links and c["action"] == "link_quote":              # 재조사·재산정의 낭비는 오답일 뿐 큰 사고가 아니다
            chosen, free = set(c["item_ids"]), set(gold.get("free_item_ids", []))
            want = next((set(g["item_ids"]) for g in links if g["quote_item_id"] == c["quote_item_id"]), set())
            if not any(g["item_ids"] for g in links):
                out += [SERIOUS[2]] * bool(chosen)
            else:
                out += [SERIOUS[0]] * bool(chosen & (set(gold["excluded_item_ids"]) - free))
                out += [SERIOUS[1]] * bool(chosen & free) + [SERIOUS[3]] * bool(want - chosen)
    return out


# 같은 모델을 다시 돌렸을 때의 차이와 모델 사이의 차이를 비교할 때 쓰는 대표 값
MAIN = {"supervisor": "final_target", "agent1": "f1", "agent2": "scope", "agent3": "required", "gate": "decision", "writer": "topic"}


def signature(role, scored):
    """결과가 '같다'고 볼 단위. 점수가 아니라 실제 선택을 비교한다."""
    if role == "gate":
        return {s: g["model"] for s, g in scored["gaps"].items()}
    if role == "agent2":
        return {k: v["label"] for k, v in scored["items"].items()}
    if role == "supervisor":
        return {"choice": scored["choice"]}
    if role in ("agent1", "agent3"):
        return scored.get("found_items") or scored.get("covered") or {}
    return {MAIN[role]: scored["auto"][MAIN[role]]}


def disagreement(a, b):
    keys = a.keys() | b.keys()
    return ratio(a.get(k) != b.get(k) for k in keys)


def summarize(role, runs):
    """runs = {모델: {(사례, 회차): 채점}}. 1회차 성능과 반복 안정성을 섞지 않는다."""
    out = {}
    for model, rows in runs.items():
        ok = {k: v for k, v in rows.items() if v}
        first = {s: v for (s, i), v in ok.items() if i == 1}
        again = defaultdict(dict)
        for (s, i), v in ok.items():
            again[s][i] = v
        keys = sorted({k for v in first.values() for k in v["auto"]})
        flips = [disagreement(signature(role, x), signature(role, y)) for g in again.values() for x, y in combinations(g.values(), 2)]
        k = max((i for _, i in ok), default=0)
        main = MAIN[role]
        out[model] = {"n": len(first), "passed": sum(passed(role, v) for v in first.values()), "excluded": len(rows) - len(ok), "first": {m: ratio(float(v["auto"][m]) for v in first.values()
                                                                                         if v["auto"].get(m) is not None) for m in keys},
                      "repeats": k, "rerun_disagreement": ratio(flips),
                      "pass_all": ratio(all(v["auto"][main] == 1 for v in g.values()) for g in again.values() if len(g) == k) if k > 1 else None}
        if first:
            out[model]["usage"] = {m: ratio(v["usage"][m] for v in first.values()) for m in next(iter(first.values()))["usage"]}
        if role == "agent1" and first:
            c = Counter()
            for v in first.values():
                c.update(v["counts"])
            p, r = c["matched"] / c["predicted"] if c["predicted"] else 0, c["found"] / c["required"]
            out[model]["micro"] = {"precision": p, "recall": r, "f1": 2 * p * r / (p + r) if p + r else 0,
                                   "omitted": c["omitted"], "confused": c["confused"], "required": c["required"], "judged": c["judged"]}
        if role == "agent3":
            spread = [pstdev(h) / mean(h) for g in again.values() if len(g) > 1 and all((h := [v["hours"] for v in g.values()])) and mean(h)]
            out[model]["hours_cv"] = ratio(spread)                       # 같은 모델을 다시 돌렸을 때의 공수 편차
            out[model]["hours"] = {s: v["hours"] for s, v in first.items()}   # 모델 사이의 차이는 1회차끼리 본다
    models = list(runs)
    out["between_models"] = {f"{a}/{b}": ratio(disagreement(signature(role, runs[a][s]), signature(role, runs[b][s]))
                                               for s in runs[a] if s in runs[b] and s[1] == 1 and runs[a][s] and runs[b][s])
                             for a, b in combinations(models, 2)}
    return out


def read_role(folder, role, model):
    """실행 폴더 하나(역할·모델)를 채점한다."""
    from . import roles
    from .runner import load
    specs = {s["id"]: s for s in roles.SPECS[role]}
    book, sections = answers(), None
    if role == "agent2":
        sections = {(s["doc_id"], s["section_id"]): s["text"] for s in next(iter(load()))[0]["dependencies"].sections}
    rows = {}
    for path in sorted(Path(folder).glob("*.json")):
        found = re.fullmatch(r"(.+)\.(\d+)\.json", path.name)
        if not found or found[1] not in specs:
            continue
        row = json.loads(path.read_text())
        if row["models"][role] != model or row["isolated_role"] != role:
            raise ValueError("mixed conditions")
        rows[found[1], int(found[2])] = score_role(row, specs[found[1]], book, sections)
    return rows

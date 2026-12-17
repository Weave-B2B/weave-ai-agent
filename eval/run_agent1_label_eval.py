"""Agent1 item_type·intent 라벨별 F1 eval (개발용).

실행: python3 -m eval.run_agent1_label_eval [--runs 1] [--out 결과.json] [--check]
- --check: LLM 없이 데이터 무결성만 검사
- 예측은 새 라벨(legacy 변환 끔)로 비교한다.
- 항목 매칭: 정답 quotes 위치와 예측 span이 겹치는 쌍을 IoU 큰 순으로 1:1 매칭.
  매칭 안 된 정답은 FN, 매칭 안 된 예측은 FP로 해당 라벨에 반영한다.
"""
import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.core.config import settings

PATH = settings.eval_dir / "agent1_label" / "samples.jsonl"
ITEM_TYPES = ["function", "deadline", "constraint", "dependency"]
INTENTS = ["change_request", "confirmation", "defect", "issue_report", "status_check",
           "estimate_request", "estimate_only", "inform"]


def load() -> list[dict]:
    rows = [json.loads(line) for line in PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    for r in rows:
        for it in r["items"]:
            assert it["item_type"] in ITEM_TYPES and it["intent"] in INTENTS, (r["id"], it)
            for q in it["quotes"]:
                assert r["message_text"].count(q) == 1, (r["id"], q)
    return rows


def cover_quotes(text: str, quotes: list[str]) -> set[int]:
    out = set()
    for q in quotes:
        s = text.index(q)
        out |= set(range(s, s + len(q)))
    return out


def run_one(agent, row: dict) -> dict:
    from schema.schemas import Agent1Input
    inp = Agent1Input(context={"project_id": "P-EVAL", "case_id": row["id"]}, received_at="2026-12-16T10:00:00+09:00",
                      sender_role=row["sender_role"], subject=row["subject"], message_text=row["message_text"])
    out = agent.run(inp)
    preds = [{"item_type": it.item_type, "intent": it.intent, "text": it.text,
              "cover": {p for sp in it.spans for p in range(sp.start, sp.end)}} for it in out.items]
    golds = [dict(g, cover=cover_quotes(row["message_text"], g["quotes"])) for g in row["items"]]
    pairs = sorted(((len(g["cover"] & p["cover"]) / len(g["cover"] | p["cover"]), gi, pi)
                    for gi, g in enumerate(golds) for pi, p in enumerate(preds) if g["cover"] & p["cover"]), reverse=True)
    ug, up, matched = set(), set(), []
    for _, gi, pi in pairs:
        if gi in ug or pi in up:
            continue
        ug.add(gi)
        up.add(pi)
        matched.append((golds[gi], preds[pi]))
    strip = lambda x: {k: v for k, v in x.items() if k != "cover"}  # noqa: E731
    return {"id": row["id"], "model": out.meta.model,
            "matched": [{"gold": strip(g), "pred": strip(p)} for g, p in matched],
            "gold_unmatched": [strip(g) for i, g in enumerate(golds) if i not in ug],
            "pred_unmatched": [strip(p) for i, p in enumerate(preds) if i not in up]}


def f1_table(results: list[dict], key: str, labels: list[str]) -> dict:
    tp, fp, fn = Counter(), Counter(), Counter()
    for r in results:
        for m in r["matched"]:
            g, p = m["gold"][key], m["pred"][key]
            if g == p:
                tp[g] += 1
            else:
                fp[p] += 1
                fn[g] += 1
        for g in r["gold_unmatched"]:
            fn[g[key]] += 1
        for p in r["pred_unmatched"]:
            fp[p[key]] += 1
    table = {}
    for lab in labels:
        prec = tp[lab] / (tp[lab] + fp[lab]) if tp[lab] + fp[lab] else 0.0
        rec = tp[lab] / (tp[lab] + fn[lab]) if tp[lab] + fn[lab] else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        table[lab] = {"precision": round(prec, 3), "recall": round(rec, 3), "f1": round(f1, 3),
                      "support": tp[lab] + fn[lab]}
    table["macro_f1"] = round(sum(table[lab]["f1"] for lab in labels) / len(labels), 3)
    return table


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--out")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    rows = load()
    gold = [it for r in rows for it in r["items"]]
    print(f"메일 {len(rows)}건, 항목 {len(gold)}개")
    print("item_type", dict(Counter(it["item_type"] for it in gold)))
    print("intent", dict(Counter(it["intent"] for it in gold)))
    if args.check:
        return

    settings.agent1_legacy_item_types = False
    from app.agents.agent1.agent import LlmAgent1
    from app.llm.factory import build_llm
    agent = LlmAgent1(build_llm(settings))
    report = []
    for run in range(args.runs):
        with ThreadPoolExecutor(4) as ex:
            results = list(ex.map(lambda r: run_one(agent, r), rows))
        tables = {"item_type": f1_table(results, "item_type", ITEM_TYPES), "intent": f1_table(results, "intent", INTENTS)}
        report.append({"run": run, "tables": tables, "results": results})
        print(f"\n[run {run}] 모델 {results[0]['model']}")
        for key, labels in (("item_type", ITEM_TYPES), ("intent", INTENTS)):
            t = tables[key]
            print(f"  {key} macro F1 {t['macro_f1']}")
            for lab in labels:
                print(f"    {lab:17s} P {t[lab]['precision']:.2f} R {t[lab]['recall']:.2f} F1 {t[lab]['f1']:.2f} (n={t[lab]['support']})")
        print(f"  정답 미매칭 {sum(len(r['gold_unmatched']) for r in results)} · 예측 미매칭 {sum(len(r['pred_unmatched']) for r in results)}")
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

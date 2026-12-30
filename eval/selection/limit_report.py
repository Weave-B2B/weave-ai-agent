"""호출 한도 실험 표. python -m eval.selection.limit_report 산출물폴더 [승인된 3차 검수표.xlsx]. 유료 호출 없음.

과거 작업 조회의 점수는 검수표가 승인된 사례만 계산한다. 표를 주지 않으면 비워 둔다.
전체 호출 30회·20회는 다시 실행하지 않고 40회 실행에서 실제로 쓴 호출 수로 계산한다. 한도에 닿으면 그 자리에서 멈추기 때문이다.
"""
from pathlib import Path
import json
import sys

from . import probe, role_metrics as rm, roles
from .audit import save
from .report import CAUSE
from .runner import load

A2 = {8: "2-roles/agent2/luna", 6: "3-limits/agent2_steps/6", 4: "3-limits/agent2_steps/4"}
PROBE = {("현재", "조회 20회·6단계"): "2-activity", **{("도구별", f"조회 {n}회"): f"3-limits/activity_lookups/{n}" for n in (12, 6, 2)},
         **{("에이전트별", f"탐색 {n}단계"): f"3-limits/activity_steps/{n}" for n in (4, 8)}}


def rows(folder):
    return [json.loads(p.read_text()) for p in sorted(Path(folder).glob("*.1.json"))]


def use(xs):
    t = [a for r in xs for a in r["attempts"]]
    total = lambda k: sum((a["usage"] or {}).get(k) or 0 for a in t)
    return {"모델 호출": len(t), "입력 토큰": total("input_tokens"), "캐시 토큰": total("cached_input_tokens"), "출력 토큰": total("output_tokens"),
            "비용원": round(sum(a["cost_micro_krw"] or 0 for a in t) / 1e6, 1), "처리 시간 합 초": round(sum(r["ms"] for r in xs) / 1000)}


def approved(sheet):
    from openpyxl import load_workbook
    return {r[0] for r in load_workbook(sheet)["과거 작업 조회"].iter_rows(min_row=3, values_only=True) if r[4] == "승인"} if sheet else set()


def table(out, sheet=None):
    out, book, ok, lines = Path(out), rm.answers(), approved(sheet), []
    specs = {s["id"]: s for s in roles.AGENT2}
    sections = {(s["doc_id"], s["section_id"]): s["text"] for s in next(iter(load()))[0]["dependencies"].sections}
    for n, path in A2.items():
        xs = rows(out / path)
        steps = [v["choose_next_actions"] for r in xs for v in r["a2_items"].values()]
        lines.append({"구분": "에이전트별", "한도": f"Agent 2 항목당 {n}단계", "표본 수": len(xs),
                      "성공 수": sum(rm.passed("agent2", rm.score_role(r, specs[r["id"]], book, sections)) for r in xs),
                      "한도까지 쓴 수": f"항목 {sum(s >= n for s in steps)}/{len(steps)}", **use(xs)})
    for (kind, name), path in PROBE.items():
        xs = rows(out / path)
        scored = [(r["id"], probe.score_probe(r, book)) for r in xs]
        good = [(i, s) for i, s in scored if i in ok]
        lines.append({"구분": kind, "한도": f"과거 작업 {name}", "표본 수": len(xs),
                      "성공 수": f"모두 찾음 {sum(s['found'] == 1 for _, s in good)}/{len(good)}" if good else "정답 검수 전",
                      "한도까지 쓴 수": f"요청 {sum(r['used_lookups'] >= r['lookups'] or r['llm_steps'] >= r['steps'] for r in xs)}/{len(xs)}",
                      "자료 조회": sum(r["used_lookups"] for r in xs), **use(xs)})
    full = [r for p in sorted((out / "3-limits/total_calls/40").iterdir()) for r in rows(p)]
    called = [len(r["attempts"]) for r in full]
    hit = sum((r["stop"] or {}).get("kind") == "production_limit" for r in full)
    lines.append({"구분": "전체", "한도": "요청당 40회", "표본 수": len(full), "성공 수": f"끝까지 처리 {sum(not r['stop'] for r in full)}", "한도까지 쓴 수": f"요청 {hit}/{len(full)}", **use(full)})
    for n in (30, 20):
        lines.append({"구분": "전체(계산)", "한도": f"요청당 {n}회", "표본 수": len(full), "성공 수": f"끝까지 처리 {sum(not r['stop'] and c <= n for r, c in zip(full, called))}",
                      "한도까지 쓴 수": f"요청 {sum(c > n for c in called)}/{len(full)}"})
    cases = [{"요청": r["id"], "Agent 2 단계": r["a2_steps"], "전체 호출": len(r["attempts"]), "Agent 2 호출": r["counts"].get("agent2", 0),
              "끝난 상태": r["terminal"], "멈춘 이유": CAUSE.get((r["stop"] or {}).get("kind"), ""), "비용원": use([r])["비용원"]}
             for p in [*(out / "3-limits/total_calls/40").iterdir(), *(out / "3-limits/full_agent2_steps/4").iterdir()] if p.is_dir() for r in rows(p)]
    return lines, sorted(cases, key=lambda c: (c["요청"], -c["Agent 2 단계"]))


if __name__ == "__main__":
    lines, cases = table(*sys.argv[1:])
    head = list(dict.fromkeys(k for x in lines for k in x))
    save(Path(sys.argv[1]) / "3-limits/summary.csv", [{k: x.get(k, "") for k in head} for x in lines])
    save(Path(sys.argv[1]) / "3-limits/full-cases.csv", cases)
    for x in [*lines, *cases]:
        print(x)

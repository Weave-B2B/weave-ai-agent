"""실행 결과를 발표자료에 쓸 표로 모은다. python -m eval.selection.report 실행폴더 [검수표.xlsx ...]. 유료 호출 없음.

폴더 구조는 실행폴더/역할/모델/사례.회차.json 이다.
- records.csv: 실행 한 번이 한 줄. 결과, 실패 원인, 호출 수, 토큰, 비용, 응답 시간
- summary.csv: 역할·모델별. 성능과 비용 비교는 1회차만, 반복 안정성은 2회 이상 돌린 모델만 따로 적는다
정답을 쓰는 점수는 사람이 승인한 사례만 계산한다. 검수표가 없으면 점수 칸을 비운다.
"""
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import median
import json
import re
import sys

from .audit import save

CAUSE = {None: "", "output_truncated": "출력 토큰 초과", "format_error": "출력 형식 오류", "output_rejected": "운영 검사 거절", "experiment_cap": "실험용 호출 한도",
         "production_limit": "운영 호출 한도", "service_error": "운영 코드 오류", "step_limit": "운영 단계 한도", "unconfirmed_cost": "실행 환경: 청구 미확정",
         "budget": "실행 환경: 예산", "provider_stopped": "실행 환경: 제공자 거절", "provider_transient": "실행 환경: 일시 장애",
         "harness_error": "실행 환경: 평가 코드"}


def responses(row):
    """응답 단위 집계. 재시도로 살아난 응답도 여기서는 드러난다."""
    shapes = [s for s in row["response_shapes"] if s]
    said = lambda s, phase: any(i["type"] == "message" and i["chars"] and (i["phase"] == "commentary") == phase for i in s["items"])
    return {"응답": len(shapes), "잘린 응답": sum(s.get("incomplete") == "max_output_tokens" for s in shapes),
            "형식 오류 응답": sum(x["role"] == row["isolated_role"] and x["output"] not in ("null", "None", "") for x in row["invalid_outputs"]),
            "설명+답 응답": sum(said(s, True) and said(s, False) for s in shapes)}   # 고치기 전 방식이면 깨졌을 응답


def record(row):
    role, kind = row["isolated_role"], (row["stop"] or {}).get("kind")
    used = [t["usage"] for t in row["attempts"] if t.get("usage")]
    tokens = {name: sum(u.get(key) or 0 for u in used) for name, key in
              (("입력 토큰", "input_tokens"), ("캐시 토큰", "cached_input_tokens"), ("출력 토큰", "output_tokens"))}
    calls = [c for c in row["model_calls"] if c["role"] == role]
    decided = role != "supervisor" or bool((row.get("role_output") or {}).get("decision"))
    done = kind is None and decided
    return {"역할": role, "모델": row["models"][role], "사례": row["id"], "회차": row["repeat"], "완료": int(done),
            "실패 원인": CAUSE.get(kind, kind) if kind else "" if decided else "허용되지 않는 선택만 냄",
            "환경 문제": int(bool((row["stop"] or {}).get("infra"))), "호출": len(row["attempts"]), **tokens,
            "비용원": round(sum(t["cost_micro_krw"] or 0 for t in row["attempts"]) / 1e6, 3),
            "응답 시간ms": row["latency"]["provider_sum_ms"], **responses(row),
            "운영 검증 거절": max(0, sum(c["status"] == "ok" for c in calls) - 1) if role == "supervisor" else 0}


def final_choice(row):
    d = (row.get("role_output") or {}).get("decision")
    args = (d or {}).get("args") or {}
    return d and [d["action"], sorted(args.get("item_ids") or []), args.get("quote_item_id")]


def read(folder):
    out = defaultdict(dict)
    for path in sorted(Path(folder).glob("*/*/*.json")):
        if not (found := re.fullmatch(r"(.+)\.(\d+)\.json", path.name)):
            continue
        row = json.loads(path.read_text())
        if (row["isolated_role"], row["models"][row["isolated_role"]]) != (path.parts[-3], path.parts[-2]) or row["offline"]:
            raise ValueError(f"조건이 다른 결과: {path}")
        out[path.parts[-3], path.parts[-2]][found[1], int(found[2])] = row
    return out


def summary(rows, approved=None):
    """approved = 역할별 승인된 사례 ID. 점수는 그 사례만으로 낸다."""
    out, first_cost = [], {}
    order = {m: i for i, m in enumerate(("luna", "terra", "sol", "astra"))}
    for role, model in sorted(rows, key=lambda k: (k[0], order[k[1]])):
        recs = {k: record(r) for k, r in rows[role, model].items()}
        first = [r for (s, i), r in recs.items() if i == 1 and not r["환경 문제"]]
        n = len(first)
        total = {k: sum(r[k] for r in first) for k in ("완료", "호출", "입력 토큰", "캐시 토큰", "출력 토큰", "비용원", "잘린 응답", "형식 오류 응답", "설명+답 응답", "운영 검증 거절")}
        line = {"역할": role, "모델": model, "표본 수": n, "완료 수": total["완료"],
                "실패 원인": ", ".join(f"{k} {v}" for k, v in Counter(r["실패 원인"] for r in first if r["실패 원인"]).items()),
                "환경 문제로 제외": sum(r["환경 문제"] for (s, i), r in recs.items() if i == 1),
                **{k: total[k] for k in ("호출", "입력 토큰", "캐시 토큰", "출력 토큰")}, "비용원": round(total["비용원"], 2),
                "건당 비용원": round(total["비용원"] / n, 3) if n else "", "응답 시간 중앙값ms": round(median(r["응답 시간ms"] for r in first)) if n else "",
                **{k: total[k] for k in ("잘린 응답", "형식 오류 응답", "설명+답 응답", "운영 검증 거절")}}
        first_cost[role, model] = (frozenset(s for (s, i), r in recs.items() if i == 1 and not r["환경 문제"]), total["비용원"])
        line.update({f"{other} 대비 절감률": "" for other in ("terra", "sol", "astra")})
        repeats = max(i for _, i in recs)
        line["반복 횟수"], line["반복 불일치율"], line["반복 실행 비용원"] = repeats, "", round(sum(r["비용원"] for (s, i), r in recs.items() if i > 1), 2)
        if repeats > 1 and role == "supervisor":                    # 정답 없이 같은 모델의 선택이 바뀌는지만 본다
            groups = defaultdict(list)
            for (s, i), r in rows[role, model].items():
                if not (r["stop"] or {}).get("infra"):
                    groups[s].append(final_choice(r))
            pairs = [a != b for g in groups.values() for a, b in combinations(g, 2)]
            line["반복 불일치율"] = round(sum(pairs) / len(pairs), 3)
            line["3회 모두 같은 사례"] = sum(all(x == g[0] for x in g) for g in groups.values() if len(g) == repeats)
        line.setdefault("3회 모두 같은 사례", "")
        line.update(scores(role, rows[role, model], (approved or {}).get(role)))
        out.append(line)
    for line in out:
        mine = first_cost[line["역할"], line["모델"]]
        for other in ("terra", "sol", "astra"):                     # 같은 사례를 모두 돌린 모델끼리만 비교한다
            base = first_cost.get((line["역할"], other))
            if base and other != line["모델"] and base[0] == mine[0] and base[1]:
                line[f"{other} 대비 절감률"] = round(1 - mine[1] / base[1], 3)
    return out


def scores(role, rows, approved):
    blank = {"검수된 표본": "", "성공 수(자동 채점)": "", "성공 수(대조 후)": "", "필수 항목": "", "찾은 항목": "", "큰 사고": "", "문서 종류 맞음": "",
             "3회 모두 성공한 사례": "", "산정 보류": "", "보류를 뺀 성공": "", "근거 적절": "", "맞은 판단": "", "고객 결정 사항을 물은 비율": "", "기본 문장으로 바뀜": "", "모델 원문 통과(보조)": "", "점수 상태": "정답 검수 전"}
    if not approved:
        return blank
    from . import role_metrics as rm, roles
    from .runner import load
    specs, book = {s["id"]: s for s in roles.SPECS[role]}, rm.answers()
    sections = {(s["doc_id"], s["section_id"]): s["text"] for s in next(iter(load()))[0]["dependencies"].sections} if role == "agent2" else None
    every = {k: rm.score_role(r, specs[k[0]], book, sections) for k, r in rows.items() if k[0] in approved}
    model = next(iter(rows.values()))["models"][role]
    fixes = json.loads((Path(__file__).parent / "adjudication.json").read_text()).get(role, {})
    auto = sum(rm.passed(role, x) for (s, i), x in every.items() if i == 1 and x)
    for (s, i), x in every.items():                                  # 원문과 대조해 고친 판정. 고치기 전 수도 함께 남긴다
        if x and (fix := fixes.get(f"{model}/{s}/{i}") or i == 1 and fixes.get(f"{model}/{s}")):
            x["auto"].update({k: v for k, v in fix.items() if k != "reason"})
    scored = {s: x for (s, i), x in every.items() if i == 1 and x}
    out = {**blank, "검수된 표본": len(scored), "성공 수(자동 채점)": auto, "성공 수(대조 후)": sum(rm.passed(role, x) for x in scored.values()), "점수 상태": "정답 검수 후 자동 채점"}
    if role != "writer":
        bad = Counter(k for s, x in scored.items() for k in rm.serious(role, x, book[role][s]))
        out["큰 사고"] = ", ".join(f"{k} {bad[k]}" for k in rm.SERIOUS if bad[k]) or "없음"
    if role == "agent1":
        out["필수 항목"], out["찾은 항목"] = (sum(x["counts"][k] for x in scored.values()) for k in ("required", "found"))
    if role == "supervisor":
        kinds = [x["auto"]["kind"] for x in scored.values() if x["auto"]["kind"] is not None]
        out["문서 종류 맞음"] = f"{sum(kinds)}/{len(kinds)}" if kinds else ""
    if role == "agent3":
        held = {s for s, x in scored.items() if x["held"]}
        grade = [v for k, v in fixes.get("evidence", {}).items() if k.startswith(f"{model}/")]
        out["산정 보류"], out["보류를 뺀 성공"] = len(held), sum(rm.passed(role, x) and s not in held for s, x in scored.items())
        out["근거 적절"] = f"{grade.count('적절')}/{len(grade)}" if grade else ""
    if role == "gate":
        gaps = [g["ok"] for x in scored.values() for g in x["gaps"].values()]
        asked = [g["model"] == "ASK" for s, x in scored.items() for k, g in x["gaps"].items() if book[role][s]["kind"][k] == "customer"]
        out["맞은 판단"], out["고객 결정 사항을 물은 비율"] = f"{sum(gaps)}/{len(gaps)}", f"{sum(asked)}/{len(asked)}"
    if role == "writer":
        out["기본 문장으로 바뀜"] = sum(x["auto"]["kept"] is False for x in scored.values())
        out["모델 원문 통과(보조)"] = sum(rm.draft_passed(x, book[role]["cases"][s], fixes.get("draft", {}).get(f"{model}/{s}", {})) for s, x in scored.items())
        if any(x["auto"]["kept"] and x["auto"][k] is None for x in scored.values() for k in rm.READ):
            out["성공 수(대조 후)"], out["점수 상태"] = "", "문장 판독 전"
    last = max(i for _, i in rows)
    if last > 1:
        out["3회 모두 성공한 사례"] = sum(all((x := every.get((s, i))) and rm.passed(role, x) for i in range(1, last + 1)) for s in scored)
    return out


def hours(rows):
    """Agent 3 공수. 정답 공수가 없어 회차별 시간과 차이만 적는다."""
    from . import role_metrics as rm
    book, out = rm.answers()["agent3"], []
    for (role, model), group in rows.items():
        for s in sorted({s for s, _ in group}) if role == "agent3" else ():
            xs = [rm.agent3(group[k], book[s]) for k in sorted(group) if k[0] == s]
            got = [x["hours"] for x in xs if x["hours"] and not x["held"]]
            out.append({"모델": model, "사례": s, "회차별 시간": " / ".join("보류" if x["held"] else str(x["hours"] or "거절") for x in xs), "산정한 회차": len(got),
                        "최소": min(got, default=""), "최대": max(got, default=""), "최대-최소 비율": round((max(got) - min(got)) / (sum(got) / len(got)), 3) if len(got) > 1 else ""})
    return out


def write(folder, *reviews):
    from .review import approved_ids
    folder, approved = Path(folder), {k: v for r in reviews for k, v in approved_ids(r).items()}
    rows = read(folder)
    save(folder / "records.csv", [record(r) for group in rows.values() for r in group.values()])
    table = summary(rows, approved)
    save(folder / "summary.csv", table)
    if any(role == "agent3" for role, _ in rows):
        save(folder / "agent3-hours.csv", hours(rows))
    return table


if __name__ == "__main__":
    for line in write(*sys.argv[1:]):
        print({k: v for k, v in line.items() if v != ""})

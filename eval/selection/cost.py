"""단계별 비용 추정. python -m eval.selection.cost 로 sizes.json과 cost.csv를 다시 만든다. 유료 호출 없음.

입력 토큰: 가짜 제공자로 실제 요청 본문을 만들어 글자 수를 재고, 12월 16일 실행의 실제 토큰으로 맞춘 식으로 바꾼다.
출력 토큰: 12월 16일 역할별 실제 평균. 새 입력이 더 긴 역할은 올려 잡았다(OUTPUT의 주석).
단가: 장부(runner.RATES)와 같다. 캐시 할인은 반영하지 않으므로 실제 청구는 더 낮을 수 있다.
"""
from pathlib import Path
from statistics import mean
import json
import tempfile

from .audit import save
from .runner import RATES
from .safety import CAP_KRW

HERE = Path(__file__).resolve().parent
SAFETY = 1.05                                            # 토큰 식이 실측보다 약 4% 낮아서 더한 여유
KRW = 1500 * 1.15 / 1e6
KOREAN, OTHER = 0.62, 0.30                               # 글자당 토큰
OUTPUT = {"agent1": 1200, "agent2": 470, "agent3": 4500,  # agent3 실측 3,763(1건). 여러 항목을 감안해 올림
          "supervisor": 150, "gate": 550, "writer": 220, "activity": 350, "search": 200}
A2_CALLS = 5                                             # 항목당 탐색 호출. 실측 4~8회(6건 중 A2가 돈 3건, 항목 4개, 19회)
RETRY = {"supervisor": 1.15}                             # 과거 5개 상태에서 Luna 첫 시도 거절 3건을 반영
CAP, TARGET = CAP_KRW, 27000


def tokens(text):
    korean = sum("가" <= ch <= "힣" for ch in text)
    return korean * KOREAN + (len(text) - korean) * OTHER


def body(request):
    text = lambda x: x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
    return text(request["instructions"]) + text(request["input"]) + text(request["text"])


def won(model, input_tokens, output_tokens):
    return SAFETY * RATES[model] * (input_tokens + 5 * output_tokens) * KRW


def measure():
    """역할별 고정 입력의 호출당 입력 토큰. Agent 2는 탐색이 길어질수록 입력이 커지므로 처음 5단계 평균을 쓴다."""
    from app.core.config import settings
    from unittest.mock import patch
    from . import plan, roles
    from .offline import FakeProvider, offline_provider
    from .safety import ConcurrentLedger
    out, raw = {}, []
    with tempfile.TemporaryDirectory() as tmp, offline_provider(), patch.object(settings, "event_log_sink", "none"):
        tmp = Path(tmp)

        def go(name, fn, provider):
            fn(tmp / name, ("OFFLINE", ConcurrentLedger(tmp / f"{name}.db", total_krw=30000), provider, "none"))
            raw[:] = [len(json.dumps(r, ensure_ascii=False).encode()) for r in provider.requests]
            return [tokens(body(r)) for r in provider.requests]
        for role in roles.PLAN:
            sizes = go(role, lambda f, p, role=role: plan.execute_role(f, role, "luna", p, repeats=1), FakeProvider())
            out[role] = {"cases": len(roles.SPECS[role]), "input_tokens": round(mean(sizes)), "max_input_tokens": round(max(sizes)),
                         "max_body_bytes": max(raw)}
        lookup = lambda kw: {"thought": "점검", "lookups": [{"action": "search_jira_issues", "query": w} for w in ("알림", "화면", "연결")]}
        sizes = go("activity", lambda f, p: plan.execute_probe(f, "luna", p), FakeProvider(answers={"choose_activity_lookups": lookup}))
        out["activity"] = {"cases": len(roles.AGENT3), "input_tokens": round(mean(sizes)), "max_input_tokens": round(max(sizes))}
    out["agent2"]["items"] = sum(len(s["items"]) for s in roles.AGENT2)
    return out


def role_cost(sizes, role, model, runs=1, share=1.0):
    """역할 고정 입력 한 묶음을 runs회 실행하는 비용. share는 일부 사례만 돌릴 때의 비율."""
    s = sizes[role]
    calls = {"agent2": s.get("items", 0) * A2_CALLS, "activity": s["cases"] * 4}.get(role, s["cases"] * RETRY.get(role, 1))
    return calls * share * runs * won(model, s["input_tokens"], OUTPUT[role])


# 전체 흐름에서 사례가 어디까지 가는지에 대한 가정: (계약 검토 항목 수, 산정까지 가는지). 12월 실행과 정답 초안을 보고 정했다.
DEV_PATH = [(0, 0), (2, 1), (1, 0), (1, 1), (1, 0), (2, 1), (0, 0), (1, 0), (2, 1), (1, 1)]
FINAL_PATH = [(1, 0), (1, 0), (1, 0), (1, 1), (1, 0), (1, 1), (0, 0), (0, 0), (1, 0)]
LONG_PATH = [(2, 1), (2, 1), (2, 1), (4, 1), (5, 1)]
# 전체 흐름의 호출당 입력 토큰과 호출 수는 12월 16일 실측 평균을 쓴다(evidence/pilot.json).
FLOW_INPUT = {"agent1": 5600, "agent2": 11300, "agent3": 8900, "supervisor": 4900, "writer": 1300, "search": 920}
GATE_FLOW = {"none": (1, 2300), "scope": (2, 6000), "estimate": (2, 27300)}   # (호출 수, 호출당 입력). 산정 뒤 자료가 붙으면 입력이 크다


def full_case(models, path, *, a2_calls=A2_CALLS):
    """전체 흐름 한 건의 예상 비용."""
    items, estimated = path

    def use(role, n, size=None):
        return n * won(models[role], size or FLOW_INPUT[role], OUTPUT[role])
    cost = use("agent1", 1) + use("agent2", items * a2_calls) + use("writer", 1)
    cost += use("gate", *GATE_FLOW["estimate" if estimated else "scope" if items else "none"])
    if items:
        cost += use("supervisor", 4 if estimated else 3)
    if estimated:
        cost += use("agent3", 1) + use("search", 1)
    return cost


def many(models, paths, runs=1):
    return runs * sum(full_case(models, p) for p in paths)


LUNA = dict.fromkeys(["agent1", "agent2", "agent3", "gate", "search", "supervisor", "writer"], "luna")
SCENARIOS = {                                            # 최종 후보에 따라 3·5단계 비용이 달라진다. 결과 예측이 아니다
    "저렴": {**LUNA, "gate": "luna", "supervisor": "terra"},
    "중간": {**LUNA, "gate": "terra", "supervisor": "terra", "agent3": "terra"},
    "비쌈": {**LUNA, "gate": "terra", "supervisor": "terra", "agent3": "terra", "agent2": "terra", "writer": "terra"},
}


FINAL_RUNS = {"저렴": 3, "중간": 3, "비쌈": 3}                  # 기준과 후보를 같은 횟수로 돌린다


def stages(sizes, candidate, final_runs=3):
    """실행 순서대로 (번호, 단계, 내용, 예상 비용)."""
    from .plan import BASELINE
    from .roles import PLAN

    def role(name, **runs):
        return sum(role_cost(sizes, name, m, n) for m, n in runs.items())
    return [
        (1, "Supervisor 비교", "12건, Luna·Terra·Sol 3회, Astra 1회", role("supervisor", **PLAN["supervisor"])),
        (1, "Agent 1 비교", "10건, Luna·Terra·Sol 1회", role("agent1", **PLAN["agent1"])),
        (2, "Agent 2 비교", "10건(항목 15개), Luna·Terra·Sol 1회", role("agent2", **PLAN["agent2"])),
        (2, "Agent 3 산정 비교", "10건, Luna·Terra 3회(공수 편차), Sol 1회", role("agent3", **PLAN["agent3"])),
        (2, "Agent 3 자료 준비", "과거 작업 탐색 10건, 현재 한도 1회. 3단계 도구별 한도의 기준으로도 쓴다", role_cost(sizes, "activity", "luna", 1)),
        (3, "도구별 한도", "Agent 3 자료 조회 10건, 후보 최대 3개", role_cost(sizes, "activity", "luna", 3)),
        (3, "에이전트별 한도", "Agent 2 항목당 단계. 로그에서 걸린 사례 위주로 5건, 후보 최대 2개", role_cost(sizes, "agent2", candidate["agent2"], 2, .5)),
        (3, "전체 호출 한도", "긴 요청 5건은 현재 한도로 1회, 후보 한도 1개는 항목이 많은 2건만", many(BASELINE, LONG_PATH) + many(BASELINE, LONG_PATH[-2:])),
        (4, "Gate 비교", "12건, Luna·Terra 3회, Sol·Astra 1회", role("gate", **PLAN["gate"])),
        (4, "질문 작성 비교", "10건, 4개 모델 1회", role("writer", **PLAN["writer"])),
        (5, "블라인드 검증: 기준", f"미사용 원형 9건, {final_runs}회", many(BASELINE, FINAL_PATH, final_runs)),
        (5, "블라인드 검증: 후보", f"미사용 원형 9건, {final_runs}회", many(candidate, FINAL_PATH, final_runs)),
    ]


if __name__ == "__main__":
    sizes = measure()
    (HERE / "sizes.json").write_text(json.dumps(sizes, ensure_ascii=False, indent=1))
    tables = {name: stages(sizes, models, FINAL_RUNS[name]) for name, models in SCENARIOS.items()}
    rows = [{"순서": r[0], "단계": r[1], "내용": r[2], **{f"예상_{n}": round(t[i][3]) for n, t in tables.items()}}
            for i, r in enumerate(tables["중간"])]
    rows.append({"순서": "", "단계": "합계", "내용": "", **{f"예상_{n}": round(sum(r[3] for r in t)) for n, t in tables.items()}})
    save(HERE / "cost.csv", rows)
    for r in rows:
        print(*r.values(), sep=" | ")

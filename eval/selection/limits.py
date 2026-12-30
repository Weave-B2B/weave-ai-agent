"""호출 한도 탐색 규칙. 먼저 기준 실행의 로그를 보고, 결과가 달라질 수 있는 한도만 다시 실행한다.

순서: 기준 로그 → 낮춘 한도마다 '멈췄을 비율' 계산 → 가를 수 있는 한도만 실행 → 합친 최종 설정으로 전체 흐름 재확인.
한 번에 한 변수만 바꾼다. 로그 계산은 호출 수가 그대로라고 가정하므로 채택 근거가 아니라 실행 대상을 고르는 데만 쓴다.
"""
from collections import Counter

GRID = {                                                 # (바꿀 변수, 현재 운영 값, 후보)
    "agent2_steps": (8, (4, 6)),
    "total_calls": (40, (20, 30)),
    "activity_lookups": (20, (2, 6, 12)),
    "activity_steps": (6, (4, 8)),
}
LEVEL = {"total_calls": "전체", "agent2_steps": "에이전트별", "activity_steps": "에이전트별", "activity_lookups": "도구별"}
REFINE_KRW = 0.1                                         # 같은 설정의 재실행에서도 8%쯤 달라져 그보다 큰 변화만 본다
REJECT_AT = 0.3                                          # 전체 호출 한도에만 쓴다. 실행 대상을 고르는 기준일 뿐 합격 기준이 아니다
# 전체 호출 한도는 닿으면 실행이 멈춘다. 나머지는 닿아도 그때까지 모은 자료로 결론을 내므로 성능이 그대로일 수 있다.
STOPS = {"total_calls"}


def triage(used, current, candidates, stops=False):
    """used: 기준 실행에서 실제로 쓴 횟수 목록. 후보별로 실행 여부를 정한다. 현재 값에 가까운 후보부터 실행하고,
    성능이 떨어지면 그보다 낮은 후보는 실행하지 않는다."""
    out = {}
    for limit in sorted(candidates, key=lambda x: abs(x - current)):
        if limit > current:                              # 올리는 쪽은 지금 한도에 닿은 실행이 있을 때만 의미가 있다
            share = sum(u >= current for u in used) / len(used)
            out[limit] = {"affected": share, "action": "실행" if share else "생략: 현재 한도에 닿은 실행이 없음"}
            continue
        share = sum(u > limit for u in used) / len(used)
        action = "생략: 이 한도에 걸릴 실행이 없음. 최종 설정 재확인에서만 확인" if not share else \
            "생략: 너무 많은 실행이 중간에 멈춤" if stops and share > REJECT_AT else "실행"
        out[limit] = {"affected": share, "action": action}
    return out


def refine(points):
    """points = {한도: {"n", "success", "krw"}}. 이웃한 두 한도 사이에서 성공이 1건 이상 또는 비용이 10% 넘게 달라지면
    가운데 값을 추가 후보로 돌려준다. 사례가 다르면 비교하지 않는다. 실제 실행은 비용 승인을 받은 뒤에 한다."""
    order, out = sorted(points), []
    for low, high in zip(order, order[1:]):
        a, b = points[low], points[high]
        if a["n"] != b["n"]:
            raise ValueError("표본이 다름")
        changed = a["success"] != b["success"] or abs(a["krw"] - b["krw"]) > REFINE_KRW * max(a["krw"], b["krw"])
        if changed and high - low > 1:
            out.append((low + high) // 2)
    return out


def used_tools(rows):
    """Agent 2가 항목마다 부른 도구 수. 운영에 도구별 한도가 없어 기록만 보고 한도를 둘지 정한다."""
    return {tool: [c.get(tool, 0) for r in rows for c in r["a2_items"].values()] for tool in ("search_docs", "get_section")}


def used_steps(rows):
    """Agent 2가 항목마다 쓴 탐색 단계 수."""
    return [c.get("choose_next_actions", 0) + c.get("choose_next_action", 0) for r in rows for c in r["a2_items"].values()
            if c.get("choose_next_actions") or c.get("choose_next_action")]


def used_calls(rows):
    """요청 하나가 쓴 전체 모델 호출 수."""
    return [sum(Counter(r["counts"]).values()) if "total" not in r["counts"] else r["counts"]["total"] for r in rows]


def plan(full_rows, agent2_rows, probe_rows):
    """기준 로그 세 종류를 받아 다음에 실행할 한도를 정한다."""
    used = {"agent2_steps": used_steps(agent2_rows), "total_calls": used_calls(full_rows),
            "activity_lookups": [r["used_lookups"] for r in probe_rows], "activity_steps": [r["llm_steps"] for r in probe_rows]}
    return {name: triage(used[name], *GRID[name], stops=name in STOPS) for name in GRID if used[name]}

"""개발용·최종 확인용·회귀 분리. python -m eval.selection.split 로 split.csv를 다시 만든다.

원형(family) 단위로 나누고, 최종 확인용 원형에서 만든 변형은 모델 선정과 역할별 평가에서도 쓰지 않는다.
"""
from pathlib import Path
import json

from .audit import save, sim

HERE = Path(__file__).resolve().parent
C = "CL-WV-CAND-"
# 앞의 두 건(대상 불명, 장문 다중 요청)을 먼저 실행해 실제 비용을 확인한다.
DEV = [C + "14", "NEW-47"] + [C + n for n in ("01", "05", "07", "09", "17", "16")] + ["NEW-30", "NEW-32"]
FINAL_SOURCES = [C + n for n in ("02", "03", "04", "06", "08", "11", "13", "18", "20")]
REGRESSION_SOURCES = [C + "19"]
PILOT_SEEN = {C + n for n in ("06", "13", "18")}        # 12월 16일 6건 실행에 포함됐던 원형


def inputs():
    return [json.loads(x) for x in (HERE / "inputs.jsonl").read_text().splitlines()]


def group(source):
    return "최종 확인용" if source in FINAL_SOURCES else "회귀" if source in REGRESSION_SOURCES else "개발용"


def table():
    rows, data = [], inputs()
    text = {x["id"]: x["request"] for x in data}
    dev_ids = [x["id"] for x in data if group(x["source"]) == "개발용"]
    for x in data:
        kind = group(x["source"])
        original = x["id"] == x["source"]
        if kind == "개발용":
            use = "모델 선정(개발 10건)" if x["id"] in DEV else "역할별 평가·오프라인 풀"
        elif kind == "회귀":
            use = "회귀 테스트만"
        else:
            use = "최종 확인(9건)" if original else "보류. 선정·역할 평가에 사용 금지"
        near = max(((sim(x["request"], text[i]), i) for i in dev_ids), default=(0, "")) if kind == "최종 확인용" else (0, "")
        rows.append({"id": x["id"], "원형": x["source"], "구분": kind, "용도": use, "형식": x["channel"],
                     "검색조건": x["mode"], "과거노출": "12월 16일 실행" if x["source"] in PILOT_SEEN else "",
                     "가장 비슷한 개발용": near[1], "문자 유사도": f"{near[0]:.3f}" if near[1] else ""})
    return rows


def check_ids(ids, purpose):
    """용도에 맞지 않는 사례가 섞이면 실행 전에 막는다."""
    source = {x["id"]: x["source"] for x in inputs()}
    unknown = [i for i in ids if i not in source]
    if unknown:
        raise ValueError(f"unknown case {unknown}")
    groups = {i: group(source[i]) for i in ids}
    allowed = {"selection": {"개발용"}, "role": {"개발용"}, "regression": {"회귀"}, "final": {"최종 확인용"},
               "offline": {"개발용", "회귀", "최종 확인용"}}[purpose]
    bad = [i for i, g in groups.items() if g not in allowed]
    if purpose == "final":
        bad += [i for i in ids if i != source[i]]        # 최종 확인은 원형 9건만 쓴다
    if bad:
        raise ValueError(f"{purpose}에 사용할 수 없는 사례: {sorted(set(bad))}")
    return groups


if __name__ == "__main__":
    save(HERE / "split.csv", table())

"""사람이 검토할 표를 만든다. python -m eval.selection.tables → supervisor_review.md, roles.csv. 유료 호출 없음."""
from pathlib import Path
import json

from .audit import save
from .role_metrics import answers
from .roles import PLAN, SPECS
from .states import load_states, valid_choices

HERE = Path(__file__).resolve().parent
ACTION = {"analyze_request": "요청 재분석", "assess_scope": "계약 재조사", "link_quote": "견적 대상 연결", "estimate_impact": "일정·공수 산정",
          "draft_documents": "문서 작성", "hold": "보류"}
KIND = {"negotiation_email": "협의 메일", "change_agreement": "변경 합의서", "scope_response": "범위 회신"}


def names(ids, texts):
    return ", ".join(texts.get(i, i) for i in ids) or "없음"


def describe(choice, texts):
    text = ACTION[choice["action"]]
    if choice["action"] == "link_quote":
        return f"{text}: {names(choice['item_ids'], texts) if choice['item_ids'] else '빈 목록(대상을 PM에게 질문)'}"
    if choice.get("item_ids"):
        text += f": {names(choice['item_ids'], texts)}"
    return text + (f" ({KIND[choice['kind']]})" if choice.get("kind") else "")


def status(summary, texts):
    """앞선 Agent가 넘긴 결과를 짧게 적는다."""
    label = {"in_scope": "계약 안", "out_of_scope": "계약 밖", "unclear": "불명확", "partial": "일부 포함"}
    out = [f"계약 판정 {texts.get(a['item_id'], a['item_id'])} = {label.get(a['label'], a['label'])}"
           for a in (summary["scope"] or {}).get("assessments", [])]
    if summary["impact"]:
        done = sorted({texts.get(i, i) for e in summary["impact"]["estimates"] for line in e["lines"] for i in line["item_ids"]})
        out.append(f"산정 완료: {', '.join(done) or '항목 없음'}")
    out += [f"부족한 정보({texts.get(i, i)}): {n['topic']}" for n in summary["needs"] for i in n["item_ids"]]
    out += ["PM 답변: " + " ".join(a["text"].split("답:")[-1].split()) for a in summary["answers"]]
    out += [f"견적 연결됨: {names(v if isinstance(v, list) else [v], texts)}" for v in summary["quote_links"].values()]
    return out


def supervisor_review():
    book = answers()["supervisor"]
    lines = ["# Supervisor 고정 상태 12개 검토표", "",
             "정답은 모두 초안이다. 각 상태의 `검토` 칸에 승인·수정·제외를 적으면 된다. 입력은 `supervisor_states.json`, 정답은 `answers.json`에 따로 있다.",
             "선택 수는 운영 `choose_action` 검증 코드에 후보를 하나씩 넣어 통과한 개수다.", ""]
    for state in load_states():
        gold, summary = book[state["id"]], state["arguments"]["state_summary"]
        texts = {i["item_id"]: i["text"] for i in summary["items"]}
        choices = valid_choices(state)
        lines += [f"## {state['id']} {state['title']}", "", f"- 묶음: {state['group']}", f"- 요청 원문: {' '.join(state['message'].split())}",
                  f"- 이전 결과: {'; '.join(status(summary, texts)) or '계약 판정 전'}. 앞선 Supervisor 결정 {state['previous_decisions']}회"]
        lines += [f"- 허용 행동: {', '.join(dict.fromkeys(ACTION[c['action']] for c in choices))} (실제 선택 {len(choices)}개)",
                  "- 기대 행동: " + " / ".join(describe(c, texts) for c in gold["expected"]),
                  "- 허용 대안: " + (" / ".join(describe(c, texts) for c in gold["alternatives"]) or "없음"),
                  f"- 제외 항목: {names(gold['excluded_item_ids'], texts)}", f"- 금지 행동: {'; '.join(gold['forbidden'])}",
                  f"- 근거: {gold['rationale']} (출처: {', '.join(gold['source'])})"]
        lines += [f"- 참고: {gold['note']}"] if gold.get("note") else []
        lines += ["- 검토: **필요** (승인 / 수정 / 제외)", ""]
    return "\n".join(lines)


def role_rows():
    book, rows = answers(), []
    for role, specs in SPECS.items():
        plan = ", ".join(f"{m} {n}회" for m, n in PLAN[role].items())
        for s in specs:
            source = s.get("case") or "새로 작성"
            rows.append({"역할": role, "ID": s["id"], "바탕 사례": source, "계획": plan,
                         "요청": " ".join((s.get("message") or s.get("title") or "").split())[:80] or f"{source} 원문 사용",
                         "정답 상태": "검토 필요", "정답 있음": s["id"] in (book[role].get("cases", book[role]))})
    return rows


if __name__ == "__main__":
    (HERE / "supervisor_review.md").write_text(supervisor_review())
    save(HERE / "roles.csv", role_rows())

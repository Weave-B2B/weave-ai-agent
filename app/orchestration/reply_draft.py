"""하나로 합친 고객 답장 (#208). 저장된 Agent 3 초안에 PM 회신을 조회 시점에 덧붙인다.

PM 회신 질문(reply-)은 답해도 분석을 다시 돌리지 않는다. 그래서 초안을 다시 만들지 않고, 조회할 때마다
현재 답변으로 '회신 사항'을 서버가 만들어 넣는다. 회신 항목만 있는 요청(Agent 3 초안 없음)은 이 섹션만으로 답장을 만든다.
"""
import copy

from app.orchestration.run_coordination import REPLY_QUESTION_PREFIX
from app.orchestration.todos import reply_label
from schema.schemas import NON_SCOPE_ITEM_TYPES

REPLY_SECTION_TITLE = "회신 사항"
REPLY_PENDING = "[PM 회신 입력 필요]"
# Agent 3 메일의 고객 확인 섹션 제목 (orchestration._email_facts). 회신 사항은 이 앞에 넣는다
CUSTOMER_SECTION = "\n5. 고객 확인 및 협의 사항"
# 문의 답장(결함·범위 확인·일반 문의)의 고객 확인 섹션 (orchestration._inquiry_facts)
INQUIRY_CUSTOMER_SECTION = "\n2. 추가 확인 사항"


# 문의 답장의 확인 결과 섹션 제목 (추가 확인 사항이 없을 때 회신 사항을 이 섹션 뒤, 마무리 문장 앞에 넣는다)
INQUIRY_RESULT_TITLES = ("1. 문의 내용 및 확인 결과", "1. 접수 내용 및 확인 결과")


def _after_inquiry_result(body, section):
    for title in INQUIRY_RESULT_TITLES:
        start = body.find(title)
        if start >= 0:
            end = body.find("\n\n", start)
            if end < 0:
                return f"{body.rstrip()}\n\n{section}"
            return body[:end] + f"\n\n{section}" + body[end:]
    return None


def reply_section(a1, coordination) -> tuple[list[str], list[str]]:
    """회신 사항 줄과 아직 PM 회신이 없는 항목 ID. '모름' 답은 회신으로 보지 않는다."""
    answers = {q.question_id: q.answer for q in coordination.questions
               if q.status == "resolved" and q.disposition != "unknown" and (q.answer or "").strip()}
    lines, missing = [], []
    for item in a1.items if a1 else []:
        if not reply_label(item):
            continue
        answer = answers.get(f"{REPLY_QUESTION_PREFIX}{item.item_id}")
        lines.append(f"- {item.text}: {answer.strip() if answer else REPLY_PENDING}")
        if not answer:
            missing.append(item.item_id)
    return lines, missing


def reply_only(a1) -> bool:
    """범위 분석·산정 대상이 없고 PM 회신 항목만 있는 요청 (Agent 3 초안을 만들지 않는다)."""
    items = a1.items if a1 else []
    return (any(reply_label(i) for i in items)
            and all(i.item_type in NON_SCOPE_ITEM_TYPES for i in items))


def compose_documents(documents: dict, a1, coordination) -> dict:
    """documents의 email에 회신 사항을 넣은 사본. 회신 항목이 없으면 그대로 돌려준다.

    email에는 reply_missing_item_ids(아직 회신이 없는 항목)를 붙인다. 할 일(draft_reply) 완료 판단에 쓴다.
    """
    lines, missing = reply_section(a1, coordination)
    if not lines:
        return documents
    section = f"{REPLY_SECTION_TITLE}\n" + "\n".join(lines)
    result = copy.deepcopy(documents)
    email = result.get("email")
    if email:
        body = email["body"]
        anchor = next((a for a in (CUSTOMER_SECTION, INQUIRY_CUSTOMER_SECTION) if a in body), None)
        if anchor:
            email["body"] = body.replace(anchor, f"\n{section}\n{anchor}", 1)
        else:
            email["body"] = _after_inquiry_result(body, section) or f"{body.rstrip()}\n\n{section}"
    elif reply_only(a1):
        email = result["email"] = {
            "result_id": f"reply-draft-{a1.context.case_id}", "status": "customer_unagreed_draft",
            "model": "server-template",
            "subject": "미팅 일정 회신" if all(i.intent == "schedule" for i in a1.items if reply_label(i)) else "문의 사항 회신",
            "body": f"안녕하세요.\n\n문의하신 내용에 대해 아래와 같이 회신드립니다.\n\n{section}\n\n감사합니다."}
    else:
        return documents  # Agent 3 초안이 아직 없다: 분석이 끝나면 합친다
    email["reply_missing_item_ids"] = missing
    return result

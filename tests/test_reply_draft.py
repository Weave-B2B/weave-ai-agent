"""하나로 합친 고객 답장: PM 회신 사항 합성 (#208)."""
from types import SimpleNamespace as NS

from app.orchestration.reply_draft import REPLY_PENDING, compose_documents


def _item(no, intent, item_type="function"):
    return NS(item_id=f"C-{no}", display_no=f"R{no}", intent=intent, item_type=item_type,
              text=f"항목 {no}", conditional_followup=None)


def _a1(*items):
    return NS(items=list(items), context=NS(case_id="CASE"))


def _coord(**answers):
    questions = [NS(question_id=f"reply-{qid.replace('_', '-')}", status="resolved", disposition=disposition,
                    answer=text) for qid, (text, disposition) in answers.items()]
    return NS(questions=questions)


EMAIL = {"email": {"subject": "s", "body": "인사\n\n1. 요청 사항 및 범위 검토\n- x\n\n5. 고객 확인 및 협의 사항\n- y\n\n감사합니다."}}


def test_reply_section_goes_before_customer_section_and_marks_missing():
    a1 = _a1(_item(1, "change_request"), _item(2, "schedule", "deadline"), _item(3, "status_check"))
    out = compose_documents(EMAIL, a1, _coord(C_2=("수요일 참석 가능합니다", "provided")))
    body = out["email"]["body"]
    assert body.index("회신 사항\n- 항목 2: 수요일 참석 가능합니다") < body.index("5. 고객 확인 및 협의 사항")
    assert f"- 항목 3: {REPLY_PENDING}" in body
    assert out["email"]["reply_missing_item_ids"] == ["C-3"]
    assert "회신 사항" not in EMAIL["email"]["body"]  # 저장된 원본은 바꾸지 않는다


def test_unknown_answer_is_not_a_reply_and_no_reply_items_keep_documents():
    a1 = _a1(_item(1, "status_check"))
    out = compose_documents(EMAIL, a1, _coord(C_1=("모름", "unknown")))
    assert out["email"]["reply_missing_item_ids"] == ["C-1"]
    assert compose_documents(EMAIL, _a1(_item(1, "change_request")), _coord()) is EMAIL


def test_reply_only_request_gets_template_email_and_waits_for_agent3_otherwise():
    reply_only = _a1(_item(1, "schedule", "deadline"), _item(2, "inform", "constraint"))
    out = compose_documents({}, reply_only, _coord(C_1=("참석합니다", "provided")))
    assert out["email"]["subject"] == "문의 사항 회신" and "- 항목 1: 참석합니다" in out["email"]["body"]
    assert out["email"]["reply_missing_item_ids"] == []
    mixed = _a1(_item(1, "change_request"), _item(2, "schedule", "deadline"))
    assert compose_documents({}, mixed, _coord()) == {}  # Agent 3 초안을 기다린다

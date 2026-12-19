"""메일 분류별 초안 (#231): 변경·견적은 협의 메일, 결함·범위 확인·일반 문의는 공수·견적 없는 답장"""
from types import SimpleNamespace

from app.agents.agent3.orchestration import (CONFIRMATION, DEFECT, EMAIL_SUBJECTS, INQUIRY, NEGOTIATION,
                                             email_kind)
from test_agent3_agent import a3_input, a3_payload  # noqa: F401 (pytest fixtures)
from test_agent3_orchestration import documents, provisional, tools  # noqa: F401 (pytest fixtures)


def _kind(intents, lines=False):
    inp = SimpleNamespace(items=[SimpleNamespace(intent=i) for i in intents])
    out = SimpleNamespace(estimates=[SimpleNamespace(lines=[object()] if lines else [])])
    return email_kind(inp, out)


def test_email_kind_priority():
    assert _kind(["confirmation"], lines=True) == NEGOTIATION
    assert _kind(["change_request", "confirmation"]) == NEGOTIATION
    assert _kind(["estimate_only"]) == NEGOTIATION
    assert _kind(["defect", "confirmation"]) == DEFECT
    assert _kind(["issue_report"]) == DEFECT
    assert _kind(["confirmation", "status_check"]) == CONFIRMATION
    assert _kind(["status_check"]) == INQUIRY


def _as_unestimated(tools, view, intent, label):
    session = tools._sessions[view["session_id"]]
    for item in session["input"].items:
        item.intent = intent
    for assessment in session["input"].a2_result.assessments:
        assessment.label = label
        assessment.confirmation_answer = None
    for estimate in session["impact"].estimates:
        estimate.lines = []
    return tools.get(view["session_id"])


def test_in_scope_defect_reply_has_no_quote(tools, provisional):
    view = _as_unestimated(tools, tools.estimate_impact(provisional), "defect", "in_scope")
    email = documents(tools, view, kind="email")["documents"]["email"]
    assert email["subject"] == EMAIL_SUBJECTS[DEFECT]
    body = email["body"]
    assert "1. 접수 내용 및 확인 결과" in body and "별도 비용 없이 조치할 예정입니다" in body
    assert "2. 추가 확인 사항" in body
    assert "예상 견적" not in body and "예상 작업 및 공수" not in body and "지급 조건" not in body
    # AI 연결 문장 지시가 결함 접수 안내로 바뀐다
    assert "오류·문제를 접수" in tools.draft_llm.calls[-1]["system"]


def test_confirmation_reply_has_answer_section(tools, provisional):
    view = _as_unestimated(tools, tools.estimate_impact(provisional), "confirmation", "out_of_scope")
    email = documents(tools, view, kind="email")["documents"]["email"]
    assert email["subject"] == EMAIL_SUBJECTS[CONFIRMATION]
    assert "1. 문의 내용 및 확인 결과" in email["body"] and "기존 계약 범위에 포함되지 않습니다" in email["body"]
    assert "예상 견적" not in email["body"]

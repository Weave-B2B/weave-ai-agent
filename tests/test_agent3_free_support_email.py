"""대응 전략 '무상 지원': 산정 줄이 모두 비청구면 메일 제목·견적 섹션·맺음 문구와 AI 연결 문장 톤을 무상 지원으로 쓴다"""
from app.agents.agent3.orchestration import (DEFAULT_EMAIL_SUBJECT, FREE_SUPPORT_CLOSING, FREE_SUPPORT_INTRO,
                                             FREE_SUPPORT_SUBJECT, is_free_support)
from test_agent3_agent import a3_input, a3_payload  # noqa: F401 (pytest fixtures)
from test_agent3_orchestration import documents, provisional, tools  # noqa: F401 (pytest fixtures)


def _all_non_billable(tools, view):
    session = tools._sessions[view["session_id"]]
    for estimate in session["impact"].estimates:
        for line in estimate.lines:
            line.billable = False
    return tools.get(view["session_id"])


def test_free_support_email_uses_support_subject_and_no_price(tools, provisional):
    view = _all_non_billable(tools, tools.estimate_impact(provisional))
    drafted = documents(tools, view, kind="bundle")
    email = drafted["documents"]["email"]
    assert email["subject"] == FREE_SUPPORT_SUBJECT
    assert "추가 비용 없이 지원합니다" in email["body"]
    assert "인건비 견적" not in email["body"] and "공급가액" not in email["body"]
    assert "지급 조건" not in email["body"]
    assert "3. 예상 견적 및 일정" in email["body"]
    # AI 연결 문장 요청에 무상 지원임을 알린다
    # 무상 지원은 AI 연결 문장을 부르지 않고 고정 문구를 쓴다
    assert not tools.draft_llm.calls
    assert email["model"] == "server-template"
    assert email["body"].startswith(FREE_SUPPORT_INTRO) and email["body"].endswith(FREE_SUPPORT_CLOSING)


def test_billable_email_keeps_negotiation_subject_and_price(tools, provisional):
    drafted = documents(tools, tools.estimate_impact(provisional), kind="bundle")
    email = drafted["documents"]["email"]
    assert email["subject"] == DEFAULT_EMAIL_SUBJECT
    assert "추가 비용 없이" not in email["body"]
    assert "지급 조건" in email["body"]


def test_is_free_support_needs_lines_all_non_billable(tools, provisional):
    view = tools.estimate_impact(provisional)
    impact = tools._sessions[view["session_id"]]["impact"]
    assert not is_free_support(impact)
    lines = [line for estimate in impact.estimates for line in estimate.lines]
    lines[0].billable = False
    assert is_free_support(impact) == (len(lines) == 1)
    for line in lines:
        line.billable = False
    assert is_free_support(impact)

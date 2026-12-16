"""Contract wording quoted from the customer's baseline must not trip the internal-finance guard."""
from types import SimpleNamespace as NS

from test_agent3_agent import a3_input, a3_payload  # noqa: F401
from test_agent3_orchestration import documents, provisional, tools  # noqa: F401
from app.agents.agent3.orchestration import Agent3Orchestration

QUOTE = "외부 쓰기·내부 원가 등은 별도 허용 범위를 확인한다."
RATIONALE = "원계약 94,680,000원가 유지되고 이번 요청은 기존 범위 밖입니다."


def _state():
    evidence = [NS(quote=QUOTE, verified=True), NS(quote="미검증 원가 인용", verified=False)]
    return {"input": NS(a2_result=NS(assessments=[NS(evidence=evidence, rationale=RATIONALE)]))}


def test_verified_contract_quote_and_rationale_are_not_internal_finance():
    body = f"- 로그인 화면: 기존 범위 밖\n  검토 사유: {RATIONALE}\n  근거 FSP-WV-001 v1.0 F07: {QUOTE}\n- 판매 제안가: 1,000원"
    email = "1. 요청 사항\n  · 검토 요지: 원계약 94,680,000원가 유지되고\n  · 확인 근거: FSP-WV-001 F07"
    assert not Agent3Orchestration._leaks_internal_finance(_state(), body, email)


def test_server_built_cost_text_is_still_blocked():
    assert Agent3Orchestration._leaks_internal_finance(_state(), "- 내부 원가: 900,000원")
    assert Agent3Orchestration._leaks_internal_finance(_state(), "- 개발: 1 MD (가정: 마진 포함)")
    # An unverified quote is not trusted baseline wording.
    assert Agent3Orchestration._leaks_internal_finance(_state(), "근거없음 미검증 원가 인용")


def test_rationale_mentioning_internal_cost_still_produces_documents(tools, provisional):
    provisional.a2_result.assessments[0].rationale = "계약서는 내부 원가는 권한자만 조회한다고 정합니다. 요청은 기존 범위입니다."
    view = documents(tools, tools.estimate_impact(provisional))
    assert {"email", "agreement"} <= set(view["documents"])

"""Customer documents: contract wording is kept, internal-cost lines are dropped instead of failing the run."""
import copy
from types import SimpleNamespace as NS

from test_agent3_agent import a3_input, a3_payload  # noqa: F401
from test_agent3_orchestration import documents, provisional, tools  # noqa: F401
from app.agents.agent3.agent import LlmAgent3
from app.agents.agent3.orchestration import Agent3Orchestration
from app.agents.agent3.workflow import FAKE_EMAIL
from app.llm.fake import FakeLlm

QUOTE = "외부 쓰기·내부 원가 등은 별도 허용 범위를 확인한다."
RATIONALE = "원계약 94,680,000원가 유지되고 이번 요청은 기존 범위 밖입니다."


def _state(assumption="", question=""):
    evidence = [NS(quote=QUOTE, verified=True), NS(quote="미검증 원가 인용", verified=False)]
    line = NS(task="로그인 화면 구현", assumption=assumption)
    return {"input": NS(a2_result=NS(assessments=[NS(evidence=evidence, rationale=RATIONALE)]),
                        customer_questions=[question] if question else [], items=[], constraints=[]),
            "impact": NS(estimates=[NS(lines=[line])], questions=[], needs=[]), "deferred": []}


def test_verified_contract_quote_and_rationale_are_kept():
    body = f"- 로그인 화면: 기존 범위 밖\n  검토 사유: {RATIONALE}\n  근거 FSP-WV-001 v1.0 F07: {QUOTE}\n- 판매 제안가: 1,000원"
    email = "  · 검토 요지: 원계약 94,680,000원가 유지되고\n  · 확인 근거: FSP-WV-001 F07"
    for text in (body, email):
        cleaned, dropped = Agent3Orchestration._redact_internal_finance(_state(), text)
        assert cleaned == text and dropped == []


def test_internal_cost_lines_are_dropped_and_named_by_part():
    state = _state(assumption="내부 원가는 제외하고 산정", question="마진 기준을 알려 주실 수 있나요?")
    body = ("- 로그인 화면 구현: 1 MD (가정: 내부 원가는 제외하고 산정)\n- 판매 제안가: 1,000원\n"
            "- 마진 기준을 알려 주실 수 있나요?\n- 근거없음 미검증 원가 인용\n- RC-SYNTH 단가표")
    cleaned, dropped = Agent3Orchestration._redact_internal_finance(state, body)
    assert cleaned == "- 판매 제안가: 1,000원"
    assert dropped == ["assumption", "question", "other", "other"]


def test_internal_cost_assumption_no_longer_fails_document_generation(a3_payload, provisional):
    payload = copy.deepcopy(a3_payload)
    payload["estimates"][0]["lines"][0]["assumption"] = "내부 원가 기준 재사용"
    tools = Agent3Orchestration(LlmAgent3(FakeLlm([copy.deepcopy(payload) for _ in range(5)])),
                                draft_llm=FakeLlm([copy.deepcopy(FAKE_EMAIL) for _ in range(5)]))
    view = documents(tools, tools.estimate_impact(provisional))
    for kind in ("email", "agreement"):
        doc = view["documents"][kind]
        assert "원가" not in doc["body"]
        assert doc["internal_cost_lines_dropped"]["assumption"] >= 1
    assert "5,150,000원" in view["documents"]["email"]["body"]


def test_clean_documents_have_no_drop_record(tools, provisional):
    view = documents(tools, tools.estimate_impact(provisional))
    assert "internal_cost_lines_dropped" not in view["documents"]["email"]


def test_korean_compound_substrings_and_multiline_rationale_are_kept(tools, provisional):
    from app.agents.agent3.workflow import FACTS_MARKER, narrative_violation
    state = _state()
    state["input"].a2_result.assessments[0].rationale = "첫째 줄\n내부 원가 조건 있음. 둘째 문장. 셋째 문장."
    body = (
        "- 회원가입 화면 구현: 2 MD (가정: 기존 지원가능 모듈 활용, 직원관리 포함)\n"
        "- 1,000원가량 차이\n"
        "  · 검토 요지: 첫째 줄\n내부 원가 조건 있음. 둘째 문장."
    )
    cleaned, dropped = Agent3Orchestration._redact_internal_finance(state, body)
    assert cleaned == body and dropped == []
    assert narrative_violation(f"안녕하세요.\n\n{FACTS_MARKER}\n\n회원가입 및 지원가능 여부를 확인해 드리겠습니다.") is None

    provisional.items[0].text = "회원가입 화면에 소셜 로그인을 추가해 주세요."
    provisional.a2_result.assessments[0].rationale = "첫째 줄\n내부 원가 조건 있음. 둘째 문장. 셋째 문장."
    view = documents(tools, tools.estimate_impact(provisional))
    assert "회원가입 화면에 소셜 로그인을 추가해 주세요." in view["documents"]["email"]["body"]
    assert "internal_cost_lines_dropped" not in view["documents"]["email"]


def test_compound_internal_cost_and_margin_leaks_are_still_dropped():
    body = "- 내부원가: 900,000원\n- 총원가 산정 기준\n- 개발: 1 MD (가정: 마진율 20%)\n- 판매 제안가: 1,000원"
    cleaned, dropped = Agent3Orchestration._redact_internal_finance(_state(), body)
    assert cleaned == "- 판매 제안가: 1,000원"
    assert dropped == ["other", "other", "other"]


def test_edit_document_allows_negated_commitment_wording(tools, provisional):
    from app.agents.agent3.orchestration import EditDocument
    from app.agents.agent3.workflow import FACTS_MARKER
    view = documents(tools, tools.estimate_impact(provisional))
    edited = tools.edit_document(
        view["session_id"],
        EditDocument(
            state_revision=view["state_revision"],
            kind="email",
            narrative=f"안녕하세요.\n\n{FACTS_MARKER}\n\n추가 작업은 아직 확정되지 않았습니다.",
            editor_ref="pm-1",
            reason="문구 보완",
        ),
    )
    assert "아직 확정되지 않았습니다" in edited["documents"]["email"]["body"]

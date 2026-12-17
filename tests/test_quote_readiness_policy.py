"""One quote-readiness policy for Supervisor prompt, Guard, fallback, resume and Agent 3 documents."""
import json
from types import SimpleNamespace

import pytest

from test_agent3_agent import a3_input, a3_payload  # noqa: F401 - fixtures
from test_agent3_orchestration import provisional, tools, documents, _two_group_tools  # noqa: F401
from app.agents.agent3.orchestration import _customer_pricing_lines
from app.core.config import settings
from app.orchestration.decision import (InvalidDecision, agent3_document_kind, choose_action, quote_readiness,
                                        requires_scope_reply)
from schema.schemas import Question

EST = {"status": "draft", "item_ids": ["A"], "lines": [{"md": 1}], "totals": {"price": 1}}
UNEST = {"status": "not_estimable", "item_ids": ["B"], "lines": [], "schedule": {"reason": "외부 연동 범위 미정"}}
RATE_Q = {"field": "rate_grade_be", "status": "open"}


@pytest.mark.parametrize("impact,state", [
    (None, "none"),
    ({"estimates": [EST]}, "estimated"),
    ({"estimates": [EST, UNEST]}, "partial"),
    ({"estimates": [UNEST]}, "not_estimable"),
    ({"estimates": [EST], "questions": [RATE_Q]}, "rate_pending"),
    ({"estimates": [EST], "questions": [{**RATE_Q, "status": "resolved", "disposition": "unknown"}]}, "rate_pending"),
    ({"estimates": [EST], "questions": [{**RATE_Q, "status": "resolved", "disposition": "provided"}]}, "estimated"),
    ({"estimates": [EST], "needs": [{"kind": "more_evidence", "blocking": True, "topic": "계약 조항"}]}, "evidence_pending"),
    ({"estimates": [EST], "needs": [{"kind": "client_input", "blocking": False, "topic": "선택 확인"}]}, "estimated"),
])
def test_quote_readiness_states(impact, state):
    readiness = quote_readiness(impact)
    assert readiness["state"] == state
    assert readiness["quote_ready"] is (state == "estimated")
    assert requires_scope_reply(impact) is (state in {"partial", "not_estimable", "rate_pending", "evidence_pending"})


def test_partial_keeps_estimated_items_and_names_unestimated_reason():
    readiness = quote_readiness({"estimates": [EST, UNEST]})
    assert readiness["estimated_item_ids"] == ["A"] and readiness["unestimable_item_ids"] == ["B"]
    assert any("외부 연동 범위 미정" in r for r in readiness["reasons"])


@pytest.mark.parametrize("policy,impact,kind", [
    (True, {"estimates": [EST]}, "bundle"),
    (True, {"estimates": [EST, UNEST]}, "scope_reply"),
    (True, {"estimates": [EST], "questions": [RATE_Q]}, "scope_reply"),
    (True, {"estimates": []}, "scope_reply"),
    # Legacy structure is unchanged by the flag-off path.
    (False, {"estimates": [EST, UNEST]}, "bundle"),
])
def test_resume_and_fallback_document_kind_follow_the_guard(policy, impact, kind):
    assert agent3_document_kind(impact, policy=policy) == kind


class Chooser:
    def __init__(self, *kinds):
        self.kinds, self.payloads = list(kinds), []

    def complete_structured(self, **kw):
        self.payloads.append(json.loads(kw["user"]))
        return SimpleNamespace(parsed=kw["schema"].model_validate({"action": "draft_documents",
            "args": {"item_ids": ["A", "B"], "kind": self.kinds.pop(0)}, "reason": "문서 작성"}))


@pytest.mark.parametrize("impact", [{"estimates": [EST, UNEST]}, {"estimates": [EST], "questions": [RATE_Q]}, None])
def test_guard_rejects_offer_documents_whenever_quote_is_not_ready(monkeypatch, impact):
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    client = Chooser("negotiation_email", "change_agreement")
    with pytest.raises(InvalidDecision):
        choose_action(client, state_summary={"impact": impact}, allowed_actions={"draft_documents", "hold"}, item_ids={"A", "B"})
    assert client.payloads[1]["previous_error"] and "quote_ready" in client.payloads[1]["previous_error"]
    ok = choose_action(Chooser("scope_response"), state_summary={"impact": impact},
                       allowed_actions={"draft_documents", "hold"}, item_ids={"A", "B"})
    assert ok.args["kind"] == "scope_response"


def test_guard_allows_a_normal_offer_only_for_a_ready_quote(monkeypatch):
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    client = Chooser("negotiation_email")
    decision = choose_action(client, state_summary={"impact": {"estimates": [EST]}},
                             allowed_actions={"draft_documents", "hold"}, item_ids={"A", "B"})
    assert decision.args["kind"] == "negotiation_email"
    assert client.payloads[0]["quote_readiness"]["quote_ready"] is True


def _price_lines(view_impact):
    return [line for line in _customer_pricing_lines(view_impact) if line.strip()]


def test_partial_estimate_reply_keeps_independent_md_but_no_amount(provisional, monkeypatch):
    tools = _two_group_tools(provisional)
    view = tools.estimate_impact(provisional)
    session = tools._sessions[view["session_id"]]
    priced = _price_lines(session["impact"])
    assert priced  # the ordinary quote would show customer amounts
    second = session["impact"].estimates[1]
    second.status, second.lines, second.totals = "not_estimable", [], None
    second.schedule.reason = "외부 기관 연동 범위 미정"
    session["impact"].pricing = None
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    result = documents(tools, tools.get(view["session_id"]), kind="bundle")
    body = result["documents"]["email"]["body"]
    assert set(result["documents"]) == {"email"}
    assert "MD" in body and "산정 보류 (외부 기관 연동 범위 미정)" in body and "확정 견적 아님" in body
    assert not any(line in body for line in priced)
    with pytest.raises(ValueError):
        documents(tools, result, kind="agreement")


def test_pending_official_grade_reply_never_shows_calculated_amount(tools, provisional, monkeypatch):
    view = tools.estimate_impact(provisional)
    session = tools._sessions[view["session_id"]]
    priced = _price_lines(session["impact"])
    session["impact"].questions.append(Question(question_id="Q-RATE", case_id=provisional.context.case_id, stage="agent3",
        item_ids=[provisional.items[0].item_id], field="rate_grade_be", text="등급?", reason="공식 등급", target="pm", blocking=True))
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    result = documents(tools, tools.get(view["session_id"]), kind="bundle")
    body = result["documents"]["email"]["body"]
    assert set(result["documents"]) == {"email"} and "공식 투입 등급 미확정" in body
    assert priced and not any(line in body for line in priced)


def test_ready_quote_keeps_the_ordinary_bundle(tools, provisional, monkeypatch):
    view = tools.estimate_impact(provisional)
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    result = documents(tools, view, kind="bundle")
    assert set(result["documents"]) == {"email", "agreement"}

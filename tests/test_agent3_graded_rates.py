"""Graded estimates must bind the registered rate ID before invoking pricing."""

import json

import pytest

from app.agents.agent3 import agent
from app.kb.backend_rates import to_card
from app.llm.fake import FakeLlm
from app.tools import calc_cost as cost_module
from app.tools.calculation_snapshot import validate_output_pricing
from app.tools.errors import ToolInputError
from test_agent3_agent import a3_input
from test_agent3_wbs_effort import payload, propose


@pytest.fixture
def graded_card(a3_input, monkeypatch):
    rows = [
        {"roleRateId": f"be-{grade}", "jobRoleCode": "BE", "grade": grade,
         "internalRate": cost, "sellingRate": price}
        for grade, cost, price in [("JUNIOR", 260000, 330000), ("MID", 340000, 500000)]
    ]
    card = to_card({"hoursPerMd": 8, "roleRates": rows})
    monkeypatch.setattr(agent, "rate_cards", lambda: {a3_input.rate_card_id: card})
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: None)
    return card


def test_grade_aware_prompt_uses_card_options_and_binds_model_grade(a3_input, graded_card, monkeypatch):
    def price(lines, rate_card_id, **_kwargs):
        assert len(lines) == 1
        line = lines[0]
        assert line["role_rate_id"] == "be-MID"
        return {"md": line["md"], "md_by_role": {"BE": line["md"]}, "price": 625000, "cost": 425000,
                "margin": 0.32, "rate_card_id": rate_card_id}

    monkeypatch.setattr("app.agents.agent3.guards.calc_cost", price)
    model = FakeLlm([payload(propose(grade="MID"))])
    result = agent.LlmAgent3(model).run(a3_input)
    assert "BE" not in graded_card["rates"]  # There is no role-only winner.
    assert json.loads(model.calls[0]["user"])["rate_grade_options"] == {"BE": ["JUNIOR", "MID"]}
    assert "rate_grade_options" in model.calls[0]["system"]
    assert result.meta.debug["prompt_version"] == "a3-wbs-v2"
    assert result.estimates[0].lines[0].grade == "MID"
    assert result.estimates[0].totals.price == 625000


@pytest.mark.parametrize("grade", [None, "SENIOR"])
def test_missing_or_unregistered_grade_stops_before_pricing(a3_input, graded_card, grade):
    result = agent.LlmAgent3(FakeLlm([payload(propose(grade=grade))])).run(a3_input)
    assert result.status == "NEEDS_INPUT"
    assert not result.estimates[0].lines and result.estimates[0].totals is None
    questions = [q for q in result.questions if q.field == "rate_grade_be"]
    assert len(questions) == 1 and questions[0].choices == ["초급", "중급"]
    assert questions[0].blocking


def test_workbook_assignment_takes_precedence(a3_input, graded_card, monkeypatch):
    workbook = {"data": {"people": [{"name": "담당자", "role": "BE", "grade": "JUNIOR"}], "tasks": []}}
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: workbook)
    result = agent.LlmAgent3(FakeLlm([payload(propose(grade="MID", assignee="담당자"))])).run(a3_input)
    assert result.status == "NEEDS_INPUT"
    assert result.questions[0].field == "rate_grade_be"


def test_unspecified_rate_is_used_when_it_is_the_only_role_rate(a3_input, monkeypatch):
    card = to_card({"hoursPerMd": 8, "roleRates": [
        {"roleRateId": "be-unspecified", "jobRoleCode": "BE", "grade": "UNSPECIFIED", "internalRate": 260000, "sellingRate": 330000},
        {"roleRateId": "pm-mid", "jobRoleCode": "PM", "grade": "MID", "internalRate": 340000, "sellingRate": 500000},
    ]})
    monkeypatch.setattr(agent, "rate_cards", lambda: {a3_input.rate_card_id: card})
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: None)
    def price(lines, rate_card_id, **_kwargs):
        assert lines[0]["role_rate_id"] == "be-unspecified"
        return {"md": lines[0]["md"], "md_by_role": {"BE": lines[0]["md"]}, "price": 412500,
                "cost": 325000, "margin": 0.21, "rate_card_id": rate_card_id}
    monkeypatch.setattr("app.agents.agent3.guards.calc_cost", price)
    result = agent.LlmAgent3(FakeLlm([payload(propose(grade=None))])).run(a3_input)
    assert result.estimates[0].lines[0].grade == "UNSPECIFIED"
    assert result.estimates[0].totals.price == 412500


@pytest.mark.parametrize("role", ["AI", "INFRA", "SEC", "DEVOPS", "DBA", "SRE"])
def test_extended_role_selects_new_prompt_and_registered_rate(a3_input, monkeypatch, role):
    card = to_card({"hoursPerMd": 8, "roleRates": [
        {"roleRateId": "extended-mid", "jobRoleCode": role, "grade": "MID",
         "internalRate": 240000, "sellingRate": 360000},
    ]})
    monkeypatch.setattr(agent, "rate_cards", lambda: {a3_input.rate_card_id: card})
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: None)

    def price(lines, rate_card_id, **_kwargs):
        assert lines[0]["role"] == role
        assert lines[0]["role_rate_id"] == "extended-mid"
        assert lines[0]["md"] == 1.25
        return {"md": 1.25, "md_by_role": {role: 1.25}, "price": 450000,
                "cost": 300000, "margin": 1/3, "rate_card_id": rate_card_id}

    monkeypatch.setattr("app.agents.agent3.guards.calc_cost", price)
    model = FakeLlm([payload(propose(role=role, grade="MID"))])
    result = agent.LlmAgent3(model).run(a3_input)
    assert json.loads(model.calls[0]["user"])["available_roles"] == [role]
    assert result.meta.debug["prompt_version"] == "a3-wbs-v3"
    assert result.estimates[0].lines[0].role == role
    assert result.estimates[0].totals.price == 450000


def test_labor_totals_preserves_the_selected_rate_id(monkeypatch):
    class Client:
        def labor_totals(self, body):
            assert body["lines"] == [{"key": "L1", "role": "BE", "md": 1.25, "role_rate_id": "be-MID"}]
            return {"status": "OK"}

    monkeypatch.setattr(cost_module, "calculation_client", lambda _id: Client())
    assert cost_module.calc_cost([{"role": "BE", "md": 1.25, "role_rate_id": "be-MID"}], "card") == {"status": "OK"}


def test_final_review_rejects_a_price_snapshot_from_another_rate(monkeypatch):
    from types import SimpleNamespace

    class Pricing:
        def model_dump(self):
            return {"inputs": {"project_id": "project", "request": {"lines": [
                {"role": "BE", "md": 1.25, "role_rate_id": "be-JUNIOR"}
            ]}}}

    line = SimpleNamespace(role="BE", md=1.25, role_rate_id="be-MID")
    estimate = SimpleNamespace(lines=[line], rate_card_id="card")
    output = SimpleNamespace(estimates=[estimate], pricing=Pricing(), context=SimpleNamespace(project_id="project"))
    monkeypatch.setattr("app.tools.calculation_snapshot.validate_pricing", lambda *args, **kwargs: None)
    with pytest.raises(ToolInputError, match="산정 항목과 계산 입력"):
        validate_output_pricing(output, current=False)

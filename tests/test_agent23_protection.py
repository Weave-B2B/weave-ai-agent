import json
import re
from types import SimpleNamespace

import pytest

from app.agents import outbound_text
from app.agents.agent2.agent import LlmAgent2, _Usage, SearchPlan
from app.agents.agent2.tool_agent import AgentStep
from app.agents.agent3.agent import LlmAgent3
from app.agents.base import AgentFailure
from app.core.config import settings
from app.llm.fake import FakeLlm
from test_agent3_agent import a3_input, a3_payload

PROJECT = "00000000-0000-4000-8000-000000000079"


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    for purpose in ("agent2", "agent3"):
        monkeypatch.setattr(settings, f"dlp_{purpose}_enabled", True)
        monkeypatch.setattr(settings, f"dlp_{purpose}_projects", PROJECT)
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PROJECT: ["비밀표식"]}))
    monkeypatch.setattr(outbound_text, "detect", lambda text, **kw: [
        (*m.span(), "PERSON") for m in re.finditer("홍길동", text)])


def test_plan_and_tool_observation():
    model = FakeLlm([{"queries": ["검색"], "doc_types": []}])
    agent = LlmAgent2(model)
    usage = _Usage(PROJECT)
    data = {"doc_id": "secret-doc", "section_id": "secret-section", "text": "홍길동\n계약금액 300만원"}
    plan = agent._ask("계획", json.dumps(data), SearchPlan, "submit_search_plan", usage)
    assert plan.queries == ["검색"]
    safe = json.loads(model.calls[0]["user"])
    assert "secret" not in str(safe) and safe["text"] == "[PERSON]\n계약금액 [AMOUNT_1]"
    policy = outbound_text.guard(PROJECT, "agent2")
    observation = json.loads(policy.prompt(json.dumps([data])))[0]
    result = policy.restore(AgentStep(thought="확인", action="get_section",
                                     doc_id=observation["doc_id"], section_id=observation["section_id"]))
    assert (result.doc_id, result.section_id) == ("secret-doc", "secret-section")


def test_unapproved_before_baseline_read():
    model = FakeLlm([])
    with pytest.raises(AgentFailure):
        LlmAgent2(model).run(SimpleNamespace(context=SimpleNamespace(project_id="other", baseline_id="x")))
    assert not model.calls


def test_impact_keeps_internal_calculation(a3_input, a3_payload, monkeypatch):
    # The synthetic rate-card fixture has non-UUID project IDs.
    monkeypatch.setattr(outbound_text, "project_terms", lambda *args, **kw: ["비밀표식"])
    model = FakeLlm([a3_payload])
    from schema.schemas import Answer
    a3_input.answers.append(Answer(answer_id="a", question_id="q", text="홍길동 비밀표식",
                                   answered_by="pm", answered_at="2026-12-17"))
    output = LlmAgent3(model).run(a3_input)
    assert output.estimates[0].totals.price == 5150000
    assert output.estimates[0].totals.md == 8
    assert "[PERSON]" in model.calls[0]["user"]
    assert "비밀표식" not in str(model.calls) and "5150000" not in str(model.calls)


def test_monetary_data_is_not_zeroed():
    payload = {"unit_price": 500000, "md": 3.5, "note": "단가 50만원"}
    safe = json.loads(outbound_text.protect_json(PROJECT, json.dumps(payload)))
    assert safe == {"unit_price": "[PRIVATE]", "md": 3.5, "note": "단가 [UNIT_PRICE_1]"}


def test_ambiguous_price_only_withheld_in_evidence(monkeypatch):
    def ambiguous(*args, **kwargs):
        raise outbound_text.MailHold("PRICE_REVIEW")

    monkeypatch.setattr(outbound_text, "mask_mail", ambiguous)
    policy = outbound_text.Protection(PROJECT, "agent2")
    evidence = {"doc_id": "a", "section_id": "b", "text": "금액 확인"}
    assert policy.data(evidence)["text"] == "[PRIVATE]"
    with pytest.raises(outbound_text.MailHold):
        policy.data({"text": evidence["text"]})


@pytest.mark.parametrize("batch", [1, 3])
def test_activity_protects_single_and_batch(batch, monkeypatch):
    from app.agents.agent3.activity_probe import ActivityProbe
    from unittest.mock import Mock

    tools = Mock(budget=3, calls=0)
    tools.source = SimpleNamespace(jira_projects=["hidden-jira"], github_repos=["hidden/repo"])
    model = FakeLlm([{"thought": "완료", **({"finish": True} if batch > 1 else {"action": "finish"})}])
    probe = ActivityProbe(model, tools, batch_size=batch)
    monkeypatch.setattr(probe, "_open_kept_pr_files", lambda: None)
    probe.run([{"text": "홍길동 비밀표식"}], project_id=PROJECT)
    tools.keep.assert_called_once()
    assert len(model.calls) == 1
    prompt = model.calls[0]["user"]
    assert "[PERSON]" in prompt and "[PRIVATE]" in prompt
    assert all(x not in prompt for x in ("홍길동", "비밀표식", "hidden-jira", "hidden/repo"))
    with pytest.raises(AgentFailure):
        probe.run([], project_id="unknown")
    assert len(model.calls) == 1

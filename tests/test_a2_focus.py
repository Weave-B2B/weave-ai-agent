"""Offline integration checks against the Mac A+B+B1+B2+Citation checkout.
Place beside test_a2_contract_cases.py before running on a network-denied host.
"""
import json
import pytest

from app.agents.agent2 import agent
from app.agents.agent2.hold_counts import HoldCounts
from app.llm.fake import FakeLlm
from test_a2_hold_counts import ask, project  # noqa: F401
from test_a2_contract_cases import CitationModel, contract  # noqa: F401


@pytest.mark.parametrize("obj", [
    {"amount":{"value":"2000000"}}, {"amount":[{"value":"2000000"}]},
    {"amount":{"x":{"value":"2000000"}}}, {"unit_rate":{"original":"2000000"}},
    {"budget":[[{"value":"2000000"}]]}, {"단가":{"value":"2000000"}},
])
def test_object_never_sent(project, obj):  # noqa: F811
    model, counts = FakeLlm([]), HoldCounts()
    with pytest.raises(agent.Agent2Hold) as ex:
        ask(project, model, json.dumps(obj), counts)
    assert ex.value.diagnostic_code == "DLP_PRICE_REVIEW"
    assert not model.calls
    assert sum(counts.snapshot().values()) == 1
    assert "2000000" not in str(counts.snapshot())


@pytest.mark.parametrize("obj", [
    {"amount":{"value":"마진"}}, {"amount":[{"value":"인 건 비 200만원"}]},
])
def test_risk_priority(project, obj):  # noqa: F811
    model = FakeLlm([])
    with pytest.raises(agent.Agent2Hold) as ex:
        ask(project, model, json.dumps(obj))
    assert ex.value.diagnostic_code == "DLP_FINANCIAL_REVIEW"
    assert not model.calls


def test_plain_values_unchanged(project):  # noqa: F811
    model = FakeLlm([{"queries":["검색"],"doc_types":[]}])
    ask(project, model, json.dumps({"amount":["2000000",4000],"title":"검색"}))
    assert len(model.calls) == 1
    assert json.loads(model.calls[0]["user"]) == {"amount":["[PRIVATE]","[PRIVATE]"],"title":"검색"}


@pytest.mark.parametrize("text,query,correct", [
    ("내보내기는 포함하지 않는다.","내보내기 추가","out_of_scope"),
    ("내보내기는 포함한다.","내보내기 추가","in_scope"),
    ("조회 기능은 포함한다. 단, 대량 조회는 제외한다.","대량 조회 추가","out_of_scope"),
])
@pytest.mark.parametrize("opposite",[True,False])
def test_full_quote_label(contract, text, query, correct, opposite):  # noqa: F811
    inp, rows = contract
    inp.message_text = inp.items[0].text = query
    rows["base","sec"]["text"] = text
    rows["amend","sec"]["text"] = "고객센터 지원 채널 변경"
    label = correct
    if opposite:
        label = "in_scope" if correct == "out_of_scope" else "out_of_scope"
    model = CitationModel(text, label)
    result = agent.LlmAgent2(model).run(inp).assessments[0]
    if opposite:
        assert result.label in {"unclear","interpretation_needed"}
        assert not any(e.verified and e.quote==text for e in result.evidence)
    else:
        assert result.label == correct
        assert any(e.verified and e.quote==text for e in result.evidence)

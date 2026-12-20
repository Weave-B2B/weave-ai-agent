"""Synthetic, local-only evidence and denial cases for the demo."""
import json
from pathlib import Path

import pytest

from app.agents.agent2 import agent
from test_a2_contract_cases import CitationModel, contract, project  # noqa: F401


CASES = sorted((Path(__file__).parent / "fixtures" / "a2_demo").glob("*.json"))
assert CASES
OPPOSITE = {"in_scope": "out_of_scope", "out_of_scope": "in_scope"}


@pytest.mark.parametrize("path", CASES, ids=[f"case-{i}" for i in range(len(CASES))])
def test_synthetic_demo(contract, path):  # noqa: F811
    case = json.loads(path.read_text(encoding="utf-8"))
    assert set(case) == {"synthetic", "request", "section", "quote", "expected"}
    assert case["synthetic"] is True
    for key in ("request", "section", "quote"):
        assert isinstance(case[key], str)
    assert case["request"].strip() and case["section"].strip()
    inp, rows = contract
    inp.message_text = inp.items[0].text = case["request"]
    rows["base", "sec"]["text"] = case["section"]
    rows["amend", "sec"]["text"] = "검수 일정 변경"
    expected, quote = case["expected"], case["quote"]
    if expected == "hold":
        assert quote == ""
        model = CitationModel()
        with pytest.raises(agent.Agent2Hold) as error:
            agent.LlmAgent2(model).run(inp)
        assert error.value.diagnostic_code == "DLP_FINANCIAL_REVIEW"
        assert [call["tool_name"] for call in model.calls] == ["submit_search_plan"]
        return
    assert expected in OPPOSITE and quote.strip() and quote in case["section"]
    for label in (expected, OPPOSITE[expected]):
        model = CitationModel(quote, label)
        result = agent.LlmAgent2(model).run(inp).assessments[0]
        assert [call["tool_name"] for call in model.calls] == ["submit_search_plan", "submit_judgment"]
        if label == expected:
            assert result.label == expected
            assert any(e.verified and e.doc_id == "base" and e.section_id == "sec" and e.quote == quote
                       for e in result.evidence)
        else:
            assert result.label in {"unclear", "interpretation_needed"}
            assert not any(e.verified and e.quote == quote for e in result.evidence)

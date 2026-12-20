import pytest

from app.agents.agent2 import agent
from test_a2_contract_cases import contract, CitationModel, project  # noqa: F401


@pytest.mark.parametrize(("text", "quote"), [
    ("내보내기는 포함하지 않는다.", "내보내기는 포함"),
    ("조회 기능은 포함한다. 단, 대량 조회는 제외한다.", "조회 기능은 포함한다.")])
def test_original_counterexamples(contract, text, quote):
    inp, rows = contract
    inp.message_text = inp.items[0].text = "대량 조회 추가" if text.startswith("조회") else "내보내기 추가"
    rows["base", "sec"]["text"] = text
    out = agent.LlmAgent2(CitationModel(quote, "in_scope")).run(inp)
    assert out.assessments[0].label in {"unclear", "interpretation_needed"}
    assert not out.assessments[0].evidence


@pytest.mark.parametrize("field", ["doc_version", "extraction_version"])
def test_wrong_revision(contract, field, monkeypatch):
    inp, rows = contract
    original = agent.get_section

    def changed(*args):
        return {**original(*args), field: "other"}

    monkeypatch.setattr(agent, "get_section", changed)
    result = agent.LlmAgent2(CitationModel("검색", "in_scope")).run(inp).assessments[0]
    assert result.label == "unclear" and not result.evidence


def test_ambiguous_occurrence(contract):
    inp, rows = contract
    rows["base", "sec"]["text"] = "검색은 포함한다. 검색은 포함하지 않는다."
    result = agent.LlmAgent2(CitationModel("검색은 포함", "in_scope")).run(inp).assessments[0]
    assert result.label == "unclear" and not result.evidence


@pytest.mark.parametrize("quote", ["검색은", "검색은 지원하지"])
def test_predicate_cut(contract, quote):
    inp, rows = contract
    rows["base", "sec"]["text"] = "검색은 지원하지 않는다."
    result = agent.LlmAgent2(CitationModel(quote, "in_scope")).run(inp).assessments[0]
    assert result.label == "unclear" and not result.evidence

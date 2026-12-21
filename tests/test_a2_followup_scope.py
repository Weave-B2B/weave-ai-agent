import json

import pytest

from app.agents.agent2 import agent
from app.agents.agent2.hold_counts import HoldCounts
from app.agents.agent2.tool_agent import ToolAgent2
from app.llm.fake import FakeLlm
from test_a2_contract_cases import contract, CitationModel  # noqa: F401
from test_a2_hold_counts import ask, project  # noqa: F401


@pytest.mark.parametrize("payload", [
    {"text": "회원 가입 및 원 가"},
    {"text": "고객지원가이드"},
    {"cells": ["지원", "가능"]},
    {"body": "가 안내", "heading": "제조원"},
    {"doc_id": "base", "section_id": "sec", "text": "제7조 잔금 100만원"},
    {"cells": ["제7조 잔금 100만원"]},
])
def test_no_relaxation(project, payload):
    model = FakeLlm([])
    with pytest.raises(agent.Agent2Hold):
        ask(project, model, json.dumps(payload))
    assert not model.calls


@pytest.mark.parametrize("text", [
    "잔금 100만원, 지급일 2026-02-30", "제7조 잔금 1~30만원",
    "제7조 잔금 100만원 999999", "제7조 잔금 100만원 (30%) 마 진",
])
def test_even_approved_source_holds(contract, text):
    inp, rows = contract
    rows["base", "sec"]["text"] = text
    model = CitationModel()
    with pytest.raises(agent.Agent2Hold):
        agent.LlmAgent2(model).run(inp)
    assert [x["tool_name"] for x in model.calls] == ["submit_search_plan"]


def test_approved_with_observer(contract):
    inp, rows = contract
    rows["base", "sec"]["text"] = "제7조 잔금 100만원"
    model = CitationModel()
    agent.LlmAgent2(model).run(inp, diagnostics=HoldCounts())
    wire = model.calls[-1]["user"]
    assert "제7조 잔금 [AMOUNT_1]" in wire and "100만원" not in wire


def test_conservative_excerpt(contract, monkeypatch):
    inp, rows = contract
    from app.agents.agent2 import tool_agent
    monkeypatch.setattr(tool_agent, "sections", lambda: rows)
    prefix = "검색 기능은 포함한다."
    row = dict(doc_id="base", section_id="sec", snippet=prefix)
    rows["base", "sec"]["text"] = prefix + " 계약금 300만원."
    # Snapshot only the authorized row, after setting the complete synthetic text.
    usage = agent._Usage(inp.context.project_id)
    source = rows["base", "sec"]
    assert source["project_id"] == usage.project
    ref = ("base", "sec", source["text"])
    usage.approved_versions = {ref: source["doc_version"]}
    usage.approved_sections = frozenset(usage.approved_versions)
    ToolAgent2._check_excerpts({"results": [row]}, {"base"}, usage, "choose_next_action")
    assert row["snippet"] == "[PRIVATE]"

import json
from unicodedata import normalize

import pytest

from app.agents import masking_report, outbound_text
from app.agents.agent2 import agent, tool_agent
from app.agents.agent2.hold_counts import HoldCounts
from app.llm.fake import FakeLlm
from test_a2_hold_counts import project, ask  # noqa: F401


@pytest.mark.parametrize("text", [
    "잔금 2000000", "중도금 1234567", "착수금 7654321", "지급액 2400000", "잔금\n2000000",
    "잔금: 2,000,000", "지급액은 500",
])
def test_payment(project, text):
    model = FakeLlm([{"queries": ["검색"], "doc_types": []}])
    with masking_report.capture() as report:
        ask(project, model, json.dumps({"text": text}))
    safe = json.loads(model.calls[0]["user"])["text"]
    assert safe == text[:next(i for i, c in enumerate(text) if c.isdigit())] + "[AMOUNT_1]"
    assert len(model.calls) == 1
    start, end, kind = report.summary()["examples"][0]["marks"][0]
    assert kind == "AMOUNT" and text[start:end].replace(",", "").isdigit() and end == len(text)


@pytest.mark.parametrize("data", [
    "인 건 비 300만원", "마 진 15%", "원 가 80만원", "연 봉 900만원", "급 여 300만원",
    "카 드 번 호 별도 기재", "결 제\n정 보", "인\u200b건비", normalize("NFD", "인 건 비"),
    "잔금 ２００００００", "착수금 1 ~ 50만원", "지급액 50 USD 200 EUR", "잔금 오십만",
    ["잔금", "1234567"], [["잔금"], ["1234567"]], ["카", "드", "번", "호"], ["잔", "금", "12345"], {"score": [1, 0]},
    {"other": [3400000]}, {"잔금": "2000000"}, {"amount": "급 여 500"},
    {"kind": "amount", "raw": "마 진 50%", "context": "표"},
    {"kind": "amount", "before": "5원", "after": "인 건 비"},
    {"doc_id": "d", "section_id": "s", "text": "잔금 12,34"},
    {"doc_id": "d", "section_id": "s", "snippet": "지급액 1-2"},
    {"doc_id": "d", "section_id": "s", "text": "회원가입", "heading": "인 건 비"},
    [{"text": "회원가입"}, {"text": "인 건 비"}],
    "회원가입 인 건 비", "지원 가이드 카드 번호", "잔금 500\n12345",
])
def test_no_partial_release(project, data):
    model = FakeLlm([])
    with pytest.raises(agent.Agent2Hold):
        ask(project, model, json.dumps({"value": data}))
    assert not model.calls


@pytest.mark.parametrize("wire", ['{"x":"급여","x":"검색"}', '{"x":', '<history>\n{"text":"인 건 비"}'])
def test_invalid_input(project, wire):
    model = FakeLlm([])
    with pytest.raises(agent.Agent2Hold):
        ask(project, model, wire)
    assert not model.calls


def test_overlap_cannot_release(project, monkeypatch):
    monkeypatch.setattr(outbound_text, "detect", lambda *a, **kw: [(0, 6, "PERSON")])
    with pytest.raises(agent.Agent2Hold, match="."):
        ask(project, FakeLlm([]), json.dumps({"text": "잔금 1234567"}))


@pytest.mark.parametrize("full,cut,blocked", [
    ("계좌번호 123456789012", 8, True), ("급 여 123456", 1, True),
    ("잔금 1234567", 5, False), ("검색 기능", 3, False),
])
def test_full_source_before_excerpt(project, monkeypatch, full, cut, blocked):
    section = dict(project_id=project, doc_id="d", section_id="s", doc_version="v1", text=full)
    monkeypatch.setattr(tool_agent, "sections", lambda: {("d", "s"): section})
    row = dict(doc_id="d", section_id="s", snippet=full[:cut])
    counts = HoldCounts()
    # Bind the authorized full source even in financial negative controls.
    # A scope failure must not accidentally satisfy a financial rejection test.
    usage = agent._Usage(project, diagnostics=counts)
    ref = ("d", "s", full)
    usage.approved_versions = {ref: section["doc_version"]}
    usage.approved_sections = frozenset(usage.approved_versions)
    args = ({"results": [row]}, {"d"}, usage, "choose_next_action")
    if blocked:
        with pytest.raises(agent.Agent2Hold) as held:
            tool_agent.ToolAgent2._check_excerpts(*args)
        assert held.value.diagnostic_code in {"DLP_FINANCIAL_REVIEW", "DLP_ACCOUNT_REVIEW"}
        assert sum(counts.snapshot().values()) == 1
    else:
        tool_agent.ToolAgent2._check_excerpts(*args)
        assert row["snippet"] == ("[PRIVATE]" if full.startswith("잔금") else full[:cut])


def test_amount_array_and_comparison(project):
    p = outbound_text.guard(project, "agent2")
    data = {"amount": [123456, 432100], "kind": "amount", "before": "100만원", "after": "250만원"}
    safe = json.loads(p.prompt(json.dumps(data)))
    assert safe["amount"] == ["[PRIVATE]", "[PRIVATE]"]
    assert safe["before"] == safe["after"] == "[PRIVATE]"

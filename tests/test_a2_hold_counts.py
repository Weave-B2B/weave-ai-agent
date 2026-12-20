import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.agents import outbound_text
from app.agents.agent2 import agent, dlp_errors, financial_hint
from app.agents.agent2.hold_counts import HoldCounts
from app.agents.agent2.tool_agent import ToolAgent2
from app.core.config import settings
from app.llm.fake import FakeLlm


@pytest.fixture
def project(monkeypatch):
    key = str(uuid4())
    for role in ("agent2", "agent3"):
        monkeypatch.setattr(settings, f"dlp_{role}_enabled", True)
        monkeypatch.setattr(settings, f"dlp_{role}_projects", key)
    monkeypatch.setattr(settings, "dlp_pilot_sha256", "")
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({key: []}))
    monkeypatch.setattr(outbound_text, "detect", lambda *a, **kw: [])
    return key


def ask(project, model, prompt, counts=None, tool="submit_judgment"):
    usage = agent._Usage(project, diagnostics=counts)
    return agent.LlmAgent2(model)._ask("offline", prompt, agent.SearchPlan, tool, usage)


@pytest.mark.parametrize("tool,phase", [
    ("submit_search_plan", "PLAN"), ("choose_next_action", "TOOL"),
    ("choose_next_actions", "TOOL"), ("submit_judgment", "JUDGMENT"),
    ("input-marker", "OTHER"),
])
def test_same_hold_and_no_retry(project, monkeypatch, tool, phase, caplog, capsys):
    counter, model = HoldCounts(), FakeLlm([])
    called = Mock()
    monkeypatch.setattr(dlp_errors, "hold", called)
    payload = ToolAgent2._observation("", "{}", [
        {"doc_id": "d", "section_id": "s", "heading": "회원가입 input-marker"}
    ], {}, [], 1)
    errors = []
    for observer in (None, counter):
        with pytest.raises(agent.Agent2Hold) as exc:
            ask(project, model, payload, observer, tool)
        errors.append(str(exc.value))
    assert errors[0] == errors[1] and called.call_count == 2 and not model.calls
    assert counter.snapshot() == {("A2_DIAG_1", phase, "SECTION", "SECTION_HEADING",
                                   "JOIN_OVERLAP", "HOLD", "DLP_FINANCIAL_REVIEW"): 1}
    assert "input-marker" not in str((errors, caplog.text, capsys.readouterr(), counter.snapshot()))


@pytest.mark.parametrize("slot", ["title", "message", "constraints", "answers", "item", "history"])
def test_server_origin(project, slot):
    def val(k):
        return "급여" if slot == k else "검색"
    inp = NS(context=NS(project_id=project, baseline_id="b", baseline_as_of=None),
             message_text=val("message"), constraints=[NS(text=val("constraints"))],
             answers=[NS(question_id="q", answered_by="pm", text=val("answers"))])
    shared = agent.LlmAgent2._shared_context(inp, {"documents": [
        dict(title=val("title"), doc_id="d", doc_type="contract", priority_rank=1)]})
    prompt = ToolAgent2._observation(shared, json.dumps({"text": val("item")}),
                                     [], {}, [{"text": val("history")}], 1)
    counts = HoldCounts()
    with pytest.raises(agent.Agent2Hold):
        ask(project, FakeLlm([]), prompt, counts)
    expected = {"title": "BASELINE", "history": "HISTORY", "item": "ITEM"}
    assert next(iter(counts.snapshot()))[2] == expected.get(slot, "REQUEST")


def test_earlier_plan_and_failure_isolation(project, monkeypatch):
    model = FakeLlm([{"queries": ["검색"], "doc_types": []}])
    counts = HoldCounts()
    ask(project, model, "검색", counts, "submit_search_plan")
    broken = Mock()
    broken.record.side_effect = RuntimeError()
    monkeypatch.setattr(financial_hint, "describe", Mock(side_effect=ValueError()))
    for observer in (counts, broken):
        with pytest.raises(agent.Agent2Hold) as exc:
            ask(project, model, '<history>\n{"text":"급여"}\n</history>', observer)
        assert exc.value.diagnostic_code == "DLP_FINANCIAL_REVIEW"
    assert len(model.calls) == 1
    assert next(iter(counts.snapshot()))[2:5] == ("OTHER", "OTHER", "UNKNOWN")
    counts.record("bad", "DLP_FINANCIAL_REVIEW", "bad", ("bad", "bad"))
    assert sum(counts.snapshot().values()) == 1


def test_parallel_counts(project):
    counters = [HoldCounts(), HoldCounts()]

    def run(i):
        model = FakeLlm([{"queries": ["검색"], "doc_types": []}])
        if i % 3 == 2:
            ask(project, model, "검색", counters[0])
            return len(model.calls)
        with pytest.raises(agent.Agent2Hold):
            ask(project, model, ["급여", "마진"][i % 3], counters[i % 3])
        return len(model.calls)

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(run, range(24))) == [0, 0, 1] * 8
    for c, family in zip(counters, ["LABOR_PAY", "COST_MARGIN"]):
        assert [(k[4], n) for k, n in c.snapshot().items()] == [(family, 8)]


def test_other_role_and_cache(project):
    other = outbound_text.guard(project, "agent3")
    other.collect_financial_hint = True
    with pytest.raises(outbound_text.MailHold):
        other.text("급여")
    assert other.financial_hint is None
    for order in [(True, False), (False, True)]:
        p = outbound_text.guard(project, "agent2")
        for contract in order:
            clause = "제5조 계약금 8,765,432원 (30%) 검색 기능 포함"
            if contract:
                assert "[AMOUNT_" in p.text(clause, evidence=True)
            else:
                with pytest.raises(outbound_text.MailHold):
                    p.text(clause)

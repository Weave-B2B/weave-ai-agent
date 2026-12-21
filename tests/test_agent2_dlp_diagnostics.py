"""Offline reproduction of a pilot hold through the Run supervisor and diagnostic store."""
import json
import ssl
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.agents import outbound_text
from app.agents.agent2 import agent
from app.agents.base import AgentFailure
from app.core.config import settings
from app.integrations import mail_ner
from app.llm.fake import FakeLlm
from app.orchestration.failure_diagnostics import failure_diagnostic
from test_run_supervisor import runtime, setup
from test_agent3_agent import a3_payload

PROJECT = str(uuid4())
SECRET = "private-test@example.test"


@pytest.fixture(autouse=True)
def pilot(monkeypatch):
    monkeypatch.setattr(settings, "dlp_agent2_enabled", True)
    monkeypatch.setattr(settings, "dlp_pilot_sha256", "")
    monkeypatch.setattr(settings, "dlp_agent2_projects", PROJECT)
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PROJECT: []}))
    monkeypatch.setattr(settings, "retrieval_mode", "lexical")
    monkeypatch.setattr(outbound_text, "detect", lambda *a, **kw: [])


@pytest.mark.parametrize("case,code", [
    ("policy", "DLP_PROJECT_POLICY"), ("dict", "DLP_DICTIONARY"),
    ("tls", "DLP_NER_TLS"), ("timeout", "DLP_NER_TIMEOUT"),
    ("connect", "DLP_NER_CONNECTION"), ("response", "DLP_NER_RESPONSE"),
    ("input", "DLP_INPUT_LIMIT"), ("risk", "DLP_ACCOUNT_REVIEW"),
    ("price", "DLP_PRICE_REVIEW"), ("salary", "DLP_FINANCIAL_REVIEW"),
    ("unknown", "DLP_INSPECTION"), ("baseline", "DLP_BASELINE_SCOPE"),
    ("doc", "DLP_DOCUMENT_SCOPE"), ("section", "DLP_SECTION_SCOPE"),
    ("embed", "DLP_EMBEDDING_POLICY"),
])
def test_supervisor_records_safe_reason(setup, monkeypatch, case, code):
    state, workers, _, _ = setup
    assert runtime(setup).step("run-1")["action"] == "analyze_request"
    model = FakeLlm([])
    target = agent.LlmAgent2(model)
    if case == "policy":
        monkeypatch.setattr(settings, "dlp_agent2_projects", "")
    if case == "dict":
        monkeypatch.setattr(settings, "dlp_private_terms", "{")
    if case in {"tls", "timeout", "connect", "response"}:
        monkeypatch.setattr(outbound_text, "detect", mail_ner.detect)
        def fail(*a, **kw):
            raise {"tls": ssl.SSLError, "timeout": TimeoutError, "connect": OSError,
                   "response": ValueError}[case](SECRET)
        monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", fail if case == "tls" else lambda *a, **kw: None)
        monkeypatch.setattr(ssl.SSLContext, "load_cert_chain", lambda *a, **kw: None)
        monkeypatch.setattr(mail_ner.http.client, "HTTPSConnection", fail)
    if case == "unknown":
        def broken(*args, **kw):
            raise RuntimeError(SECRET)
        monkeypatch.setattr(outbound_text, "detect", broken)

    def run(inp, focus=None):
        if case in {"baseline", "doc", "section", "embed"}:
            ctx = SimpleNamespace(project_id=PROJECT, baseline_id="B")
            if case == "embed":
                monkeypatch.setattr(settings, "retrieval_mode", "hybrid")
                monkeypatch.setattr(settings, "dlp_embedding_enabled", False)
            monkeypatch.setattr(agent, "baselines", lambda: {"B": {
                "project_id": None if case == "baseline" else PROJECT, "document_ids": ["D"]}})
            monkeypatch.setattr(agent, "documents", lambda: {} if case == "doc" else {"D": {"project_id": PROJECT}})
            monkeypatch.setattr(agent, "sections", lambda: {("D", "S"): {"project_id": None}})
            return target.run(SimpleNamespace(context=ctx))
        text = {"input": "x"*6001, "risk": "계좌번호 123456789012",
                "price": "계약금 삼천만원", "salary": "급여 700만원"}.get(case, SECRET)
        return target._ask("test", json.dumps({"text": text}, ensure_ascii=False),
                           agent.SearchPlan, "plan_search", agent._Usage(PROJECT))

    monkeypatch.setattr(workers.agent2, "run", run)
    with pytest.raises(Exception) as caught:
        runtime(setup).step("run-1")
    result_id = [e["result_id"] for e in state.history("run-1") if e["event"] == "result_committed"][-1]
    payload = state.get_result("run-1", result_id).result_payload
    assert not model.calls and SECRET not in json.dumps(payload)
    assert payload["error"]["code"] == code
    assert code in payload["error"]["diagnostic"]["message"]
    assert payload["meta"]["debug"]["masking"]["status"] == "HELD"
    assert isinstance(caught.value, AgentFailure)
    assert not caught.value.error.retryable


def test_unknown_message_never_echoed():
    assert SECRET not in json.dumps(failure_diagnostic(ValueError(SECRET)))


@pytest.mark.parametrize("on", [False, True])
def test_only_agent2_switch_changes_outbound_copy(monkeypatch, on):
    monkeypatch.setattr(settings, "dlp_agent2_enabled", on)
    monkeypatch.setattr(settings, "dlp_enabled", not on)
    model = FakeLlm([{"queries": ["검색"], "doc_types": []}])
    agent.LlmAgent2(model)._ask("test", json.dumps({"text": SECRET}), agent.SearchPlan,
                                "submit_search_plan", agent._Usage(PROJECT))
    assert len(model.calls) == 1
    assert (SECRET not in model.calls[0]["user"]) == on
    assert ("[EMAIL]" in model.calls[0]["user"]) == on


def test_legacy_adapter_contract():
    from app.agents.agent2.dlp_errors import Agent2Hold
    from app.agents.agent2.orchestrator_adapter import Agent2OrchestratorAdapter

    hold = Agent2Hold("DLP_NER_TIMEOUT")
    legacy = Agent2OrchestratorAdapter._error("test", hold)
    assert legacy.error.code == "UPSTREAM_NOT_READY"
    assert "DLP_NER_TIMEOUT" not in legacy.error.message
    assert SECRET not in json.dumps(failure_diagnostic(Agent2Hold(SECRET)))


def _approved_usage(sources):
    usage = agent._Usage(PROJECT)
    versions = {}
    for row in sources:
        assert row["project_id"] == PROJECT and row["doc_id"] in {"doc", "D"}
        assert row["text"].strip() and row["doc_version"].strip()
        versions[row["doc_id"], row["section_id"], row["text"]] = row["doc_version"]
    usage.approved_versions = versions
    usage.approved_sections = frozenset(versions)
    return usage


def _contract_call(model, text, *, compare=False):
    from app.agents.agent2.tool_agent import ToolAgent2

    section = {"doc_id": "doc", "section_id": "s", "heading": "대금 지급"}
    sources = [dict(section, project_id=PROJECT, doc_version="v1", section_id=sec, text=body)
               for sec, body in (("s", text), ("t", "계약금 7,654,321원"))]
    usage = _approved_usage(sources)
    read = {(row["doc_id"], row["section_id"]): {k: row[k] for k in ("doc_id", "section_id", "heading", "text")}
            for row in sources}
    result = (ToolAgent2._compare(["doc:s", "doc:t"], read) if compare else
              {"results": [{**section, "snippet": sources[0]["text"]}]})
    history = [{"action": "compare_values" if compare else "search_docs", "result": result}]
    prompt = ToolAgent2._observation("", "{}", [section], read if compare else {}, history, 2)
    ToolAgent2(model)._ask("test", prompt, agent.SearchPlan, "submit_search_plan", usage)


@pytest.mark.parametrize("compare", [False, True])
def test_contract_tool_history_masks_price_without_stopping_analysis(compare):
    model = FakeLlm([{"queries": ["검색"], "doc_types": []}])
    _contract_call(model, "제5조 계약금 8,765,432원 (30%) 검색 기능 포함", compare=compare)
    assert len(model.calls) == 1
    safe = model.calls[0]["user"]
    assert "8,765" not in safe and "7,654" not in safe
    assert "검색 기능 포함" in safe and "[AMOUNT_" in safe
    if compare:
        assert '"kind": "amount"' in safe


@pytest.mark.parametrize("text", [
    "착수 시 8,765,4", "제4조 계약금 금 삼천만원정", "계약금 8,765,43", "계약금 8,765,432~9,000,000원",
])
def test_ambiguous_contract_snippet_omitted(text):
    model = FakeLlm([{"queries": ["검색"], "doc_types": []}])
    _contract_call(model, text)
    assert '"snippet": "[PRIVATE]"' in model.calls[0]["user"]


@pytest.mark.parametrize("text", [
    "계좌번호 123456789012", "카드번호 1234567890123456", "내부 원가 200만원",
    "세금계산서 공급가액 500만원", "대외비", "연봉 5000만원", "비밀번호: synthetic",
])
def test_contract_tool_high_risk_stays_held(text):
    model = FakeLlm([])
    with pytest.raises(AgentFailure):
        _contract_call(model, "제5조 계약금 8,765,432원 (30%) " + text)
    assert not model.calls


def test_contract_cache_does_not_exempt_request_text():
    policy = outbound_text.guard(PROJECT, "agent2")
    text = "제5조 계약금 8,765,432원 (30%)"
    assert "[AMOUNT_" in policy.text(text, evidence=True)
    with pytest.raises(outbound_text.MailHold, match="PRICE_REVIEW"):
        policy.text(text)


def test_clipped_comparison_context_is_never_sent():
    policy = outbound_text.guard(PROJECT, "agent2")
    row = {"kind": "count", "raw": "5개", "context": "765,432 공급 항목 5개"}
    assert policy.data(row) == {**row, "context": "[PRIVATE]"}
    with pytest.raises(outbound_text.MailHold, match="ACCOUNT"):
        policy.data({**row, "context": "계좌번호 123456789012"})


def test_contract_price_cannot_bypass_ner(monkeypatch):
    def timeout(*args, **kwargs):
        raise mail_ner.NerUnavailable()

    monkeypatch.setattr(outbound_text, "detect", timeout)
    model = FakeLlm([])
    with pytest.raises(AgentFailure) as exc:
        _contract_call(model, "제5조 계약금 8,765,432원 (30%)")
    assert exc.value.diagnostic_code == "DLP_NER_UNAVAILABLE"
    assert not model.calls


def test_contract_payment_reference_does_not_hide_requirement():
    policy = outbound_text.guard(PROJECT, "agent2")
    clause = "계약금액 60,000,000원, 착수금 30%, 중도금 40%, 잔금 30%, 견적서 Q-03과 검수기준에 따른다."
    source = dict(doc_id="D", section_id="S", text=clause, project_id=PROJECT, doc_version="v1")
    usage = _approved_usage([source])
    policy.approved_sections = usage.approved_sections
    policy.approved_versions = usage.approved_versions
    policy.line_origins = ("SECTION",)
    safe = json.loads(policy.prompt(json.dumps([source])))[0]["text"]
    assert "[AMOUNT_1]" in safe and "30%" in safe and "검수기준" in safe
    assert "60,000" not in safe and "Q-03" not in safe
    assert policy.alias("Q-03") in safe
    with pytest.raises(outbound_text.MailHold, match="PRICE_REVIEW"):
        policy.text(clause)
    with pytest.raises(outbound_text.MailHold, match="ACCOUNT"):
        policy.text(clause + " 계좌번호 123456789012", evidence=True)


def test_reference_quote_is_scoped_to_sent_section(monkeypatch):
    from app.tools import doc_tools

    policy = outbound_text.guard(PROJECT, "agent2")
    clause = "계약금액 60,000,000원, 견적서 Q-03과 검수기준에 따른다."
    source = dict(doc_id="D", section_id="S", text=clause, project_id=PROJECT, doc_version="v1")
    usage = _approved_usage([source])
    policy.approved_sections = usage.approved_sections
    policy.approved_versions = usage.approved_versions
    policy.line_origins = ("SECTION",)
    safe = json.loads(policy.prompt(json.dumps([source])))[0]
    quote = safe["text"].split(", ")[-1]
    assert "Q-03" not in quote and "검수기준" in quote
    cite = agent.Cite(doc_id=safe["doc_id"], section_id=safe["section_id"], quote=quote,
                      role="basis", match_type="direct")
    monkeypatch.setattr(doc_tools, "sections", lambda: {("D", "S"): {"text": clause}})
    restored = policy.restore(cite)
    assert doc_tools.verify_quote(restored.quote, restored.doc_id, restored.section_id)["verified"]
    assert "60,000" not in restored.quote
    partial = quote.split("과 검수기준")[0][:-1]
    assert (restored.doc_id, restored.section_id) == (source["doc_id"], source["section_id"])
    assert restored.quote == clause.split(", ")[-1]
    assert safe["text"].startswith("계약금액 [AMOUNT_1]")

    def assert_rejected(request_policy, invalid_cite):
        with pytest.raises(agent.Agent2Hold) as caught:
            request_policy.restore(invalid_cite)
        assert type(caught.value) is agent.Agent2Hold
        assert caught.value.diagnostic_code == "DLP_INSPECTION"

    # Only restore() may satisfy the negative assertion.
    assert_rejected(policy, cite.model_copy(update={"quote": partial}))
    for edit in ({"section_id": policy.alias("other")}, {"doc_id": policy.alias("other")},
                 {"quote": quote + "미확인"}, {"doc_id": "D", "section_id": "S"}):
        changed = cite.model_copy(update=edit)
        assert_rejected(policy, changed)
    assert_rejected(policy, cite.model_copy(update={"quote": safe["text"]}))

    # The same approved text in a new request must acquire new aliases.
    current = outbound_text.guard(PROJECT, "agent2")
    current.approved_sections = usage.approved_sections
    current.approved_versions = usage.approved_versions
    current.line_origins = ("SECTION",)
    row, = json.loads(current.prompt(json.dumps([source])))
    current_quote = row["text"].split(", ")[-1]
    assert current_quote != quote
    fresh = cite.model_copy(update={"doc_id": row["doc_id"], "section_id": row["section_id"],
                                    "quote": current_quote})
    assert current.restore(fresh) == restored
    assert_rejected(current, cite)
    assert_rejected(current, fresh.model_copy(update={"quote": quote}))

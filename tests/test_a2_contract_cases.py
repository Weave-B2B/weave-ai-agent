"""In-memory lexical retrieval and citation validation with per-request aliases."""
import json

import pytest

from app.agents.agent2 import agent, guards
from app.agents.agent2.hold_counts import HoldCounts
from app.core.config import settings
from app.llm.fake import FakeLlm
from app.tools import doc_tools
from schema.schemas import Agent2Input
from test_a2_hold_counts import project  # noqa: F401


class CitationModel(FakeLlm):
    def __init__(self, quote=None, label="unclear", index=0):
        super().__init__([{"queries": ["검색"], "doc_types": []}])
        self.quote, self.label, self.index = quote, label, index

    def _call(self, **kwargs):
        if kwargs["tool_name"] == "submit_judgment":
            candidates = json.loads(kwargs["user"].split("<candidates>\n")[1].split("\n")[0])
            assert len(candidates) == 2
            row = candidates[self.index]
            assert all(row[k].startswith("ref") for k in ("doc_id", "section_id"))
            quote = self.quote(row) if callable(self.quote) else self.quote
            change = self.label == "approved_change"
            self._responses.append(dict(
                sufficient=True, next_queries=[], label=self.label, rationale="합성 판단",
                evidence_level="strong" if quote else "none", missing_info=[], uncertainties=[],
                approved_change_ref=row["doc_id"] if change else None, question=None,
                evidence=[dict(doc_id=row["doc_id"], section_id=row["section_id"],
                               role="superseding" if change else "basis", match_type="direct",
                               quote=quote)] if quote else []))
        return super()._call(**kwargs)


@pytest.fixture
def contract(project, monkeypatch):
    monkeypatch.setattr(settings, "retrieval_mode", "lexical")
    docs, rows = {}, {}
    for i, doc in enumerate(("base", "amend", "foreign")):
        info = dict(project_id="outside" if i == 2 else project, doc_id=doc,
                    doc_type="change_order" if i == 1 else "contract", priority_rank=i+1)
        docs[doc] = dict(**info, title="공통 계약")
        rows[doc, "sec"] = dict(**info, section_id="sec", heading="범위", text="검색",
                                doc_version="1", page=1, page_end=1, line_start=1, line_end=1,
                                extraction_version="synthetic", locator="local", chunk_id=doc,
                                start_offset=0, end_offset=1)
    bl = {"bl": {"project_id": project, "document_ids": ["base", "amend"]}}
    for module in (agent, guards, doc_tools):
        monkeypatch.setattr(module, "documents", lambda: docs)
        monkeypatch.setattr(module, "baselines", lambda: bl)
    for module in (agent, doc_tools):
        monkeypatch.setattr(module, "sections", lambda: rows)
    monkeypatch.setattr(doc_tools, "superseded_by", lambda _: None)
    inp = Agent2Input.model_validate(dict(
        context=dict(project_id=project, baseline_id="bl", case_id="c"), message_text="검색 추가",
        items=[dict(item_id="i", case_id="c", display_no="R1", item_type="function",
                    intent="change_request", text="검색 추가", spans=[])]))
    return inp, rows


@pytest.mark.parametrize("text,quote,label,index,expected", [
    ("제5조 계약금 300만원. 검색 기능은 기본 범위에 포함한다.", "검색 기능은 기본 범위에 포함한다",
     "in_scope", 0, "in_scope"),
    ("내보내기는 포함하지 않는다.", "내보내기는 포함하지 않는다", "out_of_scope", 0, "out_of_scope"),
    ("조회 기능은 포함한다. 단, 대량 조회는 제외한다.", "대량 조회는 제외한다", "out_of_scope", 0, "out_of_scope"),
    ("추가 비용은 누적 이용료 500만원 초과 시 부과한다.", None, "unclear", 0, "unclear"),
    ("유지보수 단가 30만원. 무상 결함 수정은 포함한다.", "무상 결함 수정은 포함한다", "in_scope", 0, "in_scope"),
    ("견적서 Q-03 계약금 300만원. 검색은 포함한다.", lambda r: r["text"].split(" 계약금")[0],
     "in_scope", 0, "in_scope"),
    ("검색은 포함한다.", "검색은 포함한다", "in_scope", 1, "unclear"),
    ("검색 가능. 단가 30만원. 내보내기 불가.", "검색 가능. 내보내기 불가.", "in_scope", 0, "unclear"),
    ("내보내기 제외", "내보내기 추가", "approved_change", 1, "approved_change"),
    ("계약금 10만원", None, "unclear", 0, "unclear"),
])
def test_contract(contract, text, quote, label, index, expected):
    inp, rows = contract
    rows["base", "sec"]["text"] = text
    rows["amend", "sec"]["text"] = "잔금 90만원" if text == "계약금 10만원" else "내보내기 추가"
    rows["foreign", "sec"]["text"] = text
    assert all(r["doc_id"] != "foreign" for r in doc_tools.search_docs("검색", "bl"))
    model = CitationModel(quote, label, index)
    result = agent.LlmAgent2(model).run(inp).assessments[0]
    assert result.label == expected and len(model.calls) == 2
    if expected == "unclear":
        assert not result.evidence
    else:
        assert len(result.evidence) == 1 and result.evidence[0].verified
        assert result.evidence[0].quote in rows[("base", "amend")[index], "sec"]["text"]
    wire = model.calls[-1]["user"]
    assert "Q-03" not in wire and "만원" not in wire
    if text == "계약금 10만원":
        assert wire.count("[AMOUNT_1]") == 2


def test_after_plan_hold(contract):
    inp, rows = contract
    rows["base", "sec"]["heading"] = "회원가입"
    counts = HoldCounts()
    model = CitationModel()
    with pytest.raises(agent.Agent2Hold):
        agent.LlmAgent2(model).run(inp, diagnostics=counts)
    assert [c["tool_name"] for c in model.calls] == ["submit_search_plan"]
    assert counts.snapshot() == {("A2_DIAG_1", "JUDGMENT", "SECTION", "SECTION_HEADING",
                                  "JOIN_OVERLAP", "HOLD", "DLP_FINANCIAL_REVIEW"): 1}


@pytest.mark.parametrize("mixed", [True, False])
def test_risky_overlap(contract, mixed):
    inp, rows = contract
    rows["base", "sec"]["text"] = "회원가입" + (" 인건비" if mixed else "")
    rows["amend", "sec"]["text"] = "인건비"
    model = CitationModel()
    with pytest.raises(agent.Agent2Hold):
        agent.LlmAgent2(model).run(inp)
    assert len(model.calls) == 1


def test_worker_private_hold(contract, monkeypatch, caplog, capsys):
    from uuid import uuid4
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from app.api import agent2_routes
    from app.core import event_log
    from app.kb import loader
    from app.messaging import sqs
    from app.worker import jobs
    from test_worker import Q, FakeSqs, _msg, _worker

    marker = "synthetic-private-marker"
    inp, rows = contract
    rows["base", "sec"]["text"] = marker + " 인 건 비"
    client, model, counts = FakeSqs(), CitationModel(), HoldCounts()
    provider, sink = TracerProvider(), InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    monkeypatch.setattr(settings, "event_log_enabled", False)
    monkeypatch.setattr(settings, "result_transport", "sqs")
    monkeypatch.setattr(settings, "sqs_analysis_result_url", "http://sqs/result")
    monkeypatch.setattr(sqs, "shared_client", lambda _: client)
    monkeypatch.setattr(loader, "refresh_remote", lambda _: None)

    class Observed(agent.LlmAgent2):
        def run(self, data):
            return super().run(data, diagnostics=counts)

    monkeypatch.setattr(agent2_routes, "get_agent2", lambda: Observed(model))
    body = dict(aiAnalysisId=str(uuid4()), analysisType="SCOPE", input=inp.model_dump(mode="json"))
    with event_log.capture_events() as events:
        _worker(client, jobs.analysis_job).handle(Q, _msg(body))
    assert len(model.calls) == len(client.sent) == len(client.deleted) == 1
    assert not client.visibility and client.sent[0][1]["retryable"] is False
    assert client.sent[0][1]["errorCode"] == "UPSTREAM_NOT_READY"
    assert sum(counts.snapshot().values()) == 1
    spans = [s.to_json() for s in sink.get_finished_spans()]
    assert spans and events
    public = str((spans, client.sent, events, caplog.text, capsys.readouterr()))
    assert marker not in public and "A2_DIAG_1" not in public

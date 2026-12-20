"""Synthetic markers, never real provider credentials or user data."""
from uuid import uuid4

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.agents.mail_dlp import mask_mail
from app.api import internal_analysis_routes as routes
from app.core import event_log
from app.core.config import settings
from app.llm.base import _agent_failure
from app.worker import jobs
from test_worker import FakeSqs, _msg, _worker, Q

MARK = "SYNTHETIC-86@example.test"


@pytest.fixture(autouse=True)
def private_events(monkeypatch):
    monkeypatch.setattr(settings, "event_log_include_llm_payload", False)
    monkeypatch.setattr(settings, "event_log_enabled", False)


def test_no_event_marker():
    with event_log.capture_events() as events:
        event_log.emit_event("tool", event_log.error_payload(ValueError(MARK)))
    assert events and MARK not in str(events)


def test_provider_log(caplog):
    _agent_failure(RuntimeError(MARK))
    assert caplog.records and MARK not in caplog.text


def test_invalid_worker_message(caplog):
    sqs = FakeSqs()
    _worker(sqs, jobs.analysis_job).handle(Q, _msg({"input": {"message_text": MARK}}))
    assert sqs.deleted and MARK not in caplog.text


def test_span_failure(monkeypatch):
    provider = TracerProvider()
    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)

    def fail():
        raise RuntimeError(MARK)

    with pytest.raises(RuntimeError):
        jobs._wrap_job("analysis", "synthetic", fail)()
    spans = sink.get_finished_spans()
    assert len(spans) == 1
    assert MARK not in spans[0].to_json()
    assert spans[0].status.status_code.name == "ERROR"


def test_http_error():
    req = routes.AnalysisRequest(aiAnalysisId=uuid4(), analysisType="SCOPE", input={"message_text": MARK})
    with pytest.raises(routes.InvalidAnalysisRequest) as exc:
        routes.resolve(req)
    assert MARK not in str(exc.value)


@pytest.mark.parametrize("text,name", [
    ("협력사 영업팀에서 발주서 수정을 요청했습니다.", "영업팀"),
    ("공급사 개발팀이 시연 일정 변경을 요청했습니다.", "개발팀"),
])
def test_department_counterexample(text, name):
    for terms, spans in [([], [(4, 7, "ORGANIZATION")]), ([name], []),
                         ([name], [(4, 7, "ORGANIZATION")])]:
        safe = mask_mail("", text, terms, lambda _: spans, 6000)["body"]
        assert name not in safe


def test_invalid_outer_http_body(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setattr(settings, "backend_internal_token", "test-token")
    app = FastAPI()
    app.include_router(routes.router)
    result = TestClient(app).post("/internal/v1/analyses", json={"input": {"text": MARK}},
                                  headers={"X-Internal-Token": "test-token"})
    assert result.status_code == 422
    assert MARK not in result.text


def test_repeat_resolves_same_project_without_dispatch(monkeypatch):
    from app.agents.agent1.agent import LlmAgent1
    from app.agents.base import AgentFailure
    from app.llm.fake import FakeLlm
    project = str(uuid4())
    monkeypatch.setattr(settings, "dlp_agent1_enabled", True)
    monkeypatch.setattr(settings, "dlp_agent1_projects", "")
    req = routes.AnalysisRequest(aiAnalysisId=uuid4(), analysisType="DECOMPOSITION", input={
        "context": {"project_id": project, "case_id": "CR-86"},
        "sender_role": "고객", "received_at": "2026-12-19T00:00:00Z", "message_text": MARK})
    model = FakeLlm([])
    seen = []

    def execute(_, inp):
        seen.append(inp.context.project_id)
        LlmAgent1(model).run(inp)

    monkeypatch.setattr(routes, "run_decomposition", execute)
    task, inp = routes.resolve(req)
    with pytest.raises(AgentFailure):
        task(req.ai_analysis_id, inp)
    for _ in range(2):
        with pytest.raises(AgentFailure):
            jobs.analysis_job(req.model_dump(mode="json", by_alias=True)).run()
    assert seen == [project] * 3 and not model.calls


@pytest.mark.parametrize("case", ["owner", "review", "policy", "ner", "ok"])
def test_review_job_protects_source(monkeypatch, case):
    from app.services import doc_review_job as job
    from app.agents import outbound_text
    from app.integrations.mail_ner import NerUnavailable
    from app.llm import factory
    from app.llm.fake import FakeLlm
    from test_doc_review_job import SOURCE, _input
    from copy import deepcopy
    import json

    project = str(uuid4())
    review = str(uuid4())
    inp = _input(project_id=project, document_review_id=review,
                 source_path=f"/internal/v1/document-reviews/{review}/source")
    source = deepcopy(SOURCE)
    source.update(projectId=project if case != "owner" else str(uuid4()),
                  documentReviewId=review if case != "review" else str(uuid4()))
    source["chunks"][0].update(heading=MARK, chunkText="검수 " + MARK)
    source["priorJudgments"][0].update(itemContent=MARK, quote=MARK)
    monkeypatch.setattr(settings, "dlp_pdf_enabled", True)
    monkeypatch.setattr(settings, "dlp_pdf_projects", project if case != "policy" else "")
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({project: []}))
    monkeypatch.setattr(settings, "doc_review_multi_action", False)
    monkeypatch.setattr(job, "fetch_source", lambda _: source)
    model = FakeLlm([{"thought": "검토", "action": "read_items",
                      "keys": [source["documents"][0]["documentId"] + "@v1#c1"]}]
                    + [{"thought": "완료", "action": "finish", "keys": [], "codes": []}] * 3)
    monkeypatch.setattr(factory, "build_llm", lambda _: model)

    def detect(*args, **kwargs):
        if case == "ner":
            raise NerUnavailable()
        return []

    monkeypatch.setattr(outbound_text, "detect", detect)
    if case != "ok":
        with pytest.raises(job.DocReviewSourceError):
            job.run(inp)
        assert not model.calls
    else:
        job.run(inp)
        assert model.calls and MARK not in str(model.calls)
        assert "[EMAIL]" in str(model.calls)

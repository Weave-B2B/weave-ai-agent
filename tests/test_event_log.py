"""실행 이벤트 추적 로거(WEAVE-23) 단위 테스트."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import BaseModel

from app.agents.base import AgentError, AgentFailure
from app.core import event_log
from app.core.config import settings
from app.llm.base import RawResponse, StructuredLlm, Usage


class _SampleOut(BaseModel):
    answer: str


class _FailingLlm(StructuredLlm):
    def _call(self, *, system, user, schema, tool_name, max_tokens, temperature) -> RawResponse:
        raise RuntimeError("Model produced invalid sequence as part of ToolUse")


class _BadThenOkLlm(StructuredLlm):
    def __init__(self) -> None:
        super().__init__(provider="bedrock", model_id="nova-micro")
        self.calls = 0

    def _call(self, *, system, user, schema, tool_name, max_tokens, temperature) -> RawResponse:
        self.calls += 1
        if self.calls == 1:
            return RawResponse(payload={"wrong": 1}, usage=Usage(input_tokens=10, output_tokens=5))
        return RawResponse(payload={"answer": "ok"}, usage=Usage(input_tokens=12, output_tokens=6))


def test_file_sink_and_common_fields(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "event_log_enabled", True)
    monkeypatch.setattr(settings, "event_log_sink", "file")
    monkeypatch.setattr(settings, "event_log_dir", tmp_path)

    with event_log.event_context(run_id="run-123", operation_id="op-456", attempt=2):
        event_log.emit_event("decision", {"action": "estimate_impact"})
        event_log.emit_event("state", {"http_status": 200})

    log_file = tmp_path / "run-123.jsonl"
    assert log_file.exists()
    rows = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2
    assert rows[0]["schema_version"] == "1"
    assert rows[0]["type"] == "decision"
    assert rows[0]["run_id"] == "run-123"
    assert rows[0]["operation_id"] == "op-456"
    assert rows[0]["attempt"] == 2
    assert "trace_id" in rows[0]
    assert rows[1]["seq"] > rows[0]["seq"]


def test_stdout_sink(capsys, monkeypatch):
    monkeypatch.setattr(settings, "event_log_enabled", True)
    monkeypatch.setattr(settings, "event_log_sink", "stdout")

    with event_log.event_context(run_id="run-stdout", operation_id="op-1"):
        event_log.emit_event("job", {"phase": "start"})

    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1
    parsed = json.loads(out[0])
    assert parsed["type"] == "job"
    assert parsed["run_id"] == "run-stdout"


def test_emit_event_fail_safe_does_not_interrupt_execution(monkeypatch):
    monkeypatch.setattr(settings, "event_log_enabled", True)
    event_log.reset_failure_count()

    with patch.object(event_log, "_write_record", side_effect=OSError("disk full")):
        event_log.emit_event("step", {"phase": "start"})

    assert event_log.get_failure_count() == 1


def test_llm_event_preserves_raw_error_and_retry_and_truncates_payload(monkeypatch):
    monkeypatch.setattr(settings, "event_log_enabled", False)
    monkeypatch.setattr(settings, "event_log_include_llm_payload", True)
    monkeypatch.setattr(settings, "event_log_llm_payload_max_chars", 10)

    failing = _FailingLlm(provider="bedrock", model_id="nova-micro")
    with event_log.capture_events() as events:
        with patch("app.llm.attempts.before_attempt"):
            with pytest.raises(AgentFailure):
                failing.complete_structured(system="system-long-text", user="user-long-text", schema=_SampleOut)

    llm_events = [e for e in events if e["type"] == "llm"]
    assert len(llm_events) == 1
    data = llm_events[0]["data"]
    assert data["model_id"] == "nova-micro"
    assert data["schema_name"] == "_SampleOut"
    assert data["raw_error_type"] == "RuntimeError"
    assert "ToolUse" in data["raw_message"]
    assert "truncated" in data["system"]

    monkeypatch.setattr(settings, "event_log_include_llm_payload", False)
    retrying = _BadThenOkLlm()
    with event_log.capture_events() as events:
        with patch("app.llm.attempts.before_attempt"):
            res = retrying.complete_structured(system="sys", user="usr", schema=_SampleOut)

    assert res.parsed.answer == "ok"
    llm_events = [e for e in events if e["type"] == "llm"]
    assert [e["data"]["status"] for e in llm_events] == ["parse_error", "ok"]
    assert [e["data"]["retry_index"] for e in llm_events] == [0, 1]
    assert llm_events[1]["data"]["system"] is None

    monkeypatch.setattr(settings, "event_log_include_llm_payload", True)
    monkeypatch.setattr(settings, "event_log_llm_payload_max_chars", 0)
    retrying2 = _BadThenOkLlm()
    with event_log.capture_events() as events2:
        with patch("app.llm.attempts.before_attempt"):
            retrying2.complete_structured(system="sys-once", user="usr", schema=_SampleOut)
    llm_events2 = [e for e in events2 if e["type"] == "llm"]
    assert llm_events2[0]["data"]["system"] == "sys-once"
    assert llm_events2[1]["data"]["system"] is None


def test_continuation_logs_agent_failure_details(monkeypatch):
    monkeypatch.setattr(settings, "event_log_enabled", False)
    from app.orchestration.continuation import OrchestrationRequest, continue_run

    class _DummyRuntime:
        def run(self, run_id, expected_revision=None):
            raise AgentFailure(AgentError(code="OUTPUT_INVALID", message="bad schema", stage="agent3", retryable=True))

    class _DummyServices:
        runtime = _DummyRuntime()
        def close(self):
            pass

    def _gen_services(actor_member_id):
        yield _DummyServices()

    req = OrchestrationRequest(run_id="run-fail-1", actor_member_id="m1", operation_id="op-9")
    with event_log.capture_events() as events:
        with patch("app.orchestration.services.build_run_supervisor_services", side_effect=_gen_services):
            status = continue_run(req)

    assert status == "agent_failed"
    job_events = [e for e in events if e["type"] == "job"]
    assert len(job_events) == 1
    assert job_events[0]["run_id"] == "run-fail-1"
    assert job_events[0]["operation_id"] == "op-9"
    assert job_events[0]["data"]["stage"] == "agent3"
    assert job_events[0]["data"]["code"] == "OUTPUT_INVALID"
    assert "bad schema" in job_events[0]["data"]["raw_message"]

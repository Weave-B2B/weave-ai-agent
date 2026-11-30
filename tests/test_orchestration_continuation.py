"""오케스트레이션 이어 실행: 분석 요청 큐의 ORCHESTRATION 메시지와 HTTP 접수 입구."""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agents.base import AgentFailure
from app.core.config import settings
from app.orchestration import continuation, services
from app.orchestration.run_state import InvalidStateTransition, StateRevisionConflict
from app.worker import jobs
from app.worker.runner import Unprocessable, Worker

Q = "http://sqs/weave-dev-analysis-request"
BODY = {"analysisType": "ORCHESTRATION", "runId": "run-1", "actorMemberId": "member-1",
        "expectedStateRevision": 7, "operationId": "op-1"}


class FakeRuntime:
    def __init__(self, outcome=None, error=None):
        self.outcome, self.error, self.calls = outcome or {"status": "waiting_input"}, error, []

    def run(self, run_id, *, expected_revision=None):
        self.calls.append((run_id, expected_revision))
        if self.error:
            raise self.error
        return self.outcome


@pytest.fixture
def runtime(monkeypatch):
    holder = {"runtime": FakeRuntime(), "actors": [], "closed": 0}

    def build(actor):
        holder["actors"].append(actor)
        try:
            yield SimpleNamespace(runtime=holder["runtime"], backend=None)
        finally:
            holder["closed"] += 1
    monkeypatch.setattr(services, "build_run_supervisor_services", build)
    return holder


def test_continue_run_runs_until_wait_point_as_the_actor(runtime):
    req = continuation.OrchestrationRequest.model_validate(BODY)
    assert continuation.continue_run(req) == "waiting_input"
    assert runtime["runtime"].calls == [("run-1", 7)] and runtime["actors"] == ["member-1"] and runtime["closed"] == 1


@pytest.mark.parametrize("error,status", [
    (StateRevisionConflict("moved", run_id="run-1", expected_revision=7, actual_revision=8), "skipped"),
    (InvalidStateTransition("done", run_id="run-1"), "invalid_state"),
])
def test_repeat_safe_failures_end_without_retry(runtime, error, status):
    runtime["runtime"] = FakeRuntime(error=error)
    assert continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY)) == status
    assert runtime["closed"] == 1


def test_agent_failure_is_not_retried_by_the_queue(runtime):
    failure = AgentFailure.__new__(AgentFailure)
    failure.error = SimpleNamespace(code="MODEL_TIMEOUT")
    runtime["runtime"] = FakeRuntime(error=failure)
    assert continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY)) == "agent_failed"


def test_backend_errors_propagate_so_the_queue_retries(runtime):
    runtime["runtime"] = FakeRuntime(error=ConnectionError("backend down"))
    with pytest.raises(ConnectionError):
        continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY))
    assert runtime["closed"] == 1


def test_analysis_queue_routes_orchestration_messages(runtime):
    job = jobs.analysis_job(BODY)
    assert job.key == "orchestration:run-1:op-1"
    job.run()
    assert runtime["runtime"].calls == [("run-1", 7)]


def test_malformed_orchestration_message_is_unprocessable():
    with pytest.raises(Unprocessable):
        jobs.analysis_job({"analysisType": "ORCHESTRATION", "runId": "run-1"})


def test_worker_deletes_message_after_continuing(runtime):
    class Sqs:
        deleted = []
        def delete_message(self, QueueUrl, ReceiptHandle): self.deleted.append(ReceiptHandle)
        def change_message_visibility(self, **kw): pass
    client = Sqs()
    worker = Worker(client, {Q: jobs.analysis_job}, concurrency=1, visibility_sec=60, max_receive_count=3)
    worker.handle(Q, {"ReceiptHandle": "r1", "Body": json.dumps(BODY), "Attributes": {"ApproximateReceiveCount": "1"}})
    assert client.deleted == ["r1"] and runtime["runtime"].calls == [("run-1", 7)]


def test_http_entry_accepts_and_runs_in_background(runtime, monkeypatch):
    from app.main import app
    monkeypatch.setattr(settings, "backend_internal_token", "secret")
    client = TestClient(app)
    assert client.post("/internal/v1/orchestrations", json=BODY).status_code == 401
    res = client.post("/internal/v1/orchestrations", json=BODY, headers={"X-Internal-Token": "secret"})
    assert res.status_code == 202 and res.json() == {"runId": "run-1", "status": "ACCEPTED"}
    assert runtime["runtime"].calls == [("run-1", 7)]   # TestClient는 응답 뒤 백그라운드 작업까지 실행한다
    bad = client.post("/internal/v1/orchestrations", json={"runId": "x"}, headers={"X-Internal-Token": "secret"})
    assert bad.status_code == 422

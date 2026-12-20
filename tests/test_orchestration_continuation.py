"""오케스트레이션 이어 실행: 분석 요청 큐의 ORCHESTRATION 메시지와 HTTP 접수 입구."""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agents.base import AgentFailure
from schema.schemas import AgentError
from app.core import event_log
from app.core.config import settings
from app.orchestration import continuation, services
from app.orchestration.run_state import (
    InvalidStateTransition, ResultNotFound, RunCancelled, RunInputNotFound, RunNotFound, StatePersistenceError,
    StateRevisionConflict,
)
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
    (InvalidStateTransition("done", run_id="run-1"), "invalid_state"),
    (RunCancelled("deleted", run_id="run-1"), "cancelled"),
    (RunNotFound("run not found", run_id="run-1"), "cancelled"),
])
def test_repeat_safe_failures_end_without_retry(runtime, error, status):
    runtime["runtime"] = FakeRuntime(error=error)
    assert continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY)) == status
    assert runtime["runtime"].calls == [("run-1", 7)]
    assert runtime["closed"] == 1


def test_run_not_found_logs_reason_and_deletes_sqs_message_without_dlq(runtime, caplog, monkeypatch):
    monkeypatch.setattr(settings, "event_log_enabled", False)
    runtime["runtime"] = FakeRuntime(error=RunNotFound("Run을 찾을 수 없습니다: run-1", run_id="run-1"))

    class Sqs:
        def __init__(self):
            self.deleted = []
            self.visibility = []

        def delete_message(self, QueueUrl, ReceiptHandle):
            self.deleted.append(ReceiptHandle)

        def change_message_visibility(self, **kw):
            self.visibility.append(kw)

    client = Sqs()
    worker = Worker(client, {Q: jobs.analysis_job}, concurrency=1, visibility_sec=60, max_receive_count=3)
    with caplog.at_level("INFO", logger="app.orchestration.continuation"), event_log.capture_events() as events:
        worker.handle(Q, {"ReceiptHandle": "r-not-found", "Body": json.dumps(BODY),
                          "Attributes": {"ApproximateReceiveCount": "1"}})

    assert client.deleted == ["r-not-found"]
    assert client.visibility == []
    assert runtime["runtime"].calls == [("run-1", 7)]
    assert runtime["closed"] == 1
    assert any("삭제된 Run" in r.getMessage() and "run-1" in r.getMessage() for r in caplog.records)
    job_events = [e for e in events if e["type"] == "job" and e["data"].get("phase") == "continuation"]
    assert len(job_events) == 1
    assert job_events[0]["data"]["outcome"] == "cancelled"
    assert job_events[0]["data"]["code"] == "RUN_NOT_FOUND"
    assert job_events[0]["data"]["raw_error_type"] == "RunNotFound"


def test_run_not_found_after_revision_conflict_ends_quietly(runtime):
    class RevisionThenDeletedRuntime(FakeRuntime):
        def run(self, run_id, *, expected_revision=None):
            self.calls.append((run_id, expected_revision))
            if expected_revision is not None:
                raise StateRevisionConflict("moved", run_id=run_id, expected_revision=expected_revision, actual_revision=8)
            raise RunNotFound("deleted", run_id=run_id)

    runtime["runtime"] = RevisionThenDeletedRuntime()
    assert continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY)) == "cancelled"
    assert runtime["runtime"].calls == [("run-1", 7), ("run-1", None)]
    assert runtime["closed"] == 1


@pytest.mark.parametrize("error", [
    RunInputNotFound("Run 입력을 찾을 수 없습니다.", run_id="run-1"),
    ResultNotFound("결과를 찾을 수 없습니다.", run_id="run-1"),
    StatePersistenceError("Backend 오류 503", run_id="run-1"),
    TimeoutError("backend timeout"),
])
def test_data_not_found_subclasses_and_transient_errors_still_propagate_for_retry(runtime, error):
    runtime["runtime"] = FakeRuntime(error=error)
    with pytest.raises(type(error)):
        continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY))
    assert runtime["closed"] == 1


@pytest.mark.parametrize("error", [
    RunInputNotFound("Run 입력을 찾을 수 없습니다.", run_id="run-1"),
    ResultNotFound("결과를 찾을 수 없습니다.", run_id="run-1"),
])
def test_data_not_found_subclasses_are_not_deleted_by_worker(runtime, error):
    runtime["runtime"] = FakeRuntime(error=error)

    class Sqs:
        def __init__(self):
            self.deleted = []
            self.visibility = []

        def delete_message(self, QueueUrl, ReceiptHandle):
            self.deleted.append(ReceiptHandle)

        def change_message_visibility(self, **kw):
            self.visibility.append(kw)

    client = Sqs()
    worker = Worker(client, {Q: jobs.analysis_job}, concurrency=1, visibility_sec=60, max_receive_count=3)
    worker.handle(Q, {"ReceiptHandle": "r-data-err", "Body": json.dumps(BODY),
                      "Attributes": {"ApproximateReceiveCount": "1"}})
    assert client.deleted == []
    assert len(client.visibility) == 1
    assert client.visibility[0]["VisibilityTimeout"] == 30

    worker.handle(Q, {"ReceiptHandle": "r-data-err-3", "Body": json.dumps(BODY),
                      "Attributes": {"ApproximateReceiveCount": "3"}})
    assert client.deleted == []


def test_agent_failure_is_not_retried_by_the_queue(runtime):
    failure = AgentFailure(AgentError(code="MODEL_TIMEOUT", message="request timed out", stage=None, retryable=True))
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


class RevisionMovedRuntime(FakeRuntime):
    """요청 리비전 이후 상태가 바뀐 경우: 첫 호출만 충돌하고 최신 상태 호출은 진행한다."""
    def run(self, run_id, *, expected_revision=None):
        self.calls.append((run_id, expected_revision))
        if expected_revision is not None:
            raise StateRevisionConflict("moved", run_id=run_id, expected_revision=expected_revision, actual_revision=9)
        return {"status": "waiting_final_review"}


def test_retry_after_partial_progress_continues_from_latest_state(runtime):
    """재시도 메시지가 지난 리비전을 들고 와도 건너뛰지 않는다 (건너뛰면 run이 멈춘다)."""
    runtime["runtime"] = RevisionMovedRuntime()
    assert continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY)) == "waiting_final_review"
    assert runtime["runtime"].calls == [("run-1", 7), ("run-1", None)]


def test_conflict_even_from_latest_state_ends_quietly(runtime):
    runtime["runtime"] = FakeRuntime(error=StateRevisionConflict("moved", run_id="run-1", expected_revision=7, actual_revision=8))
    assert continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY)) == "skipped"


def test_agent_failure_log_keeps_code_and_stage_without_message(runtime, caplog):
    """#128: 원인 메시지가 저장되지 않으므로 로그에 code·stage·message를 남긴다."""
    failure = AgentFailure(AgentError(code="OUTPUT_INVALID", message="impact must cover each selected item exactly once",
                                      stage="agent3", retryable=False))
    runtime["runtime"] = FakeRuntime(error=failure)
    with caplog.at_level("WARNING", logger="app.orchestration.continuation"):
        continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY))
    record = next(r for r in caplog.records if "에이전트 실패로 멈춤" in r.getMessage())
    assert "agent3" in record.getMessage() and "OUTPUT_INVALID" in record.getMessage()
    assert "exactly once" not in caplog.text and not record.exc_info


class LeaseBackend:
    """Run 단위 작업 점유를 흉내 낸다. holder가 있으면 다른 토큰은 잡지 못한다."""
    def __init__(self, holder=None, error=None):
        self.holder, self.error, self.calls = holder, error, []

    def acquire_worker_lease(self, run_id, token, operation_id, ttl):
        self.calls.append(("acquire", operation_id))
        if self.error:
            raise self.error
        if self.holder and self.holder != token:
            return False
        self.holder = token
        return True

    def renew_worker_lease(self, run_id, token, ttl):
        self.calls.append(("renew", None))
        return self.holder == token

    def release_worker_lease(self, run_id, token):
        self.calls.append(("release", None))
        if self.holder == token:
            self.holder = None


def _with_backend(monkeypatch, runtime, backend):
    def build(actor):
        try:
            yield SimpleNamespace(runtime=runtime["runtime"], backend=backend)
        finally:
            runtime["closed"] += 1
    monkeypatch.setattr(services, "build_run_supervisor_services", build)


def test_job_holds_run_lease_and_releases_it(runtime, monkeypatch):
    backend = LeaseBackend()
    _with_backend(monkeypatch, runtime, backend)
    assert continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY)) == "waiting_input"
    assert backend.calls[0] == ("acquire", "op-1") and backend.calls[-1] == ("release", None)
    assert backend.holder is None and runtime["runtime"].calls == [("run-1", 7)]


def test_second_job_skips_while_another_job_runs_the_run(runtime, monkeypatch):
    """복구 재발행 등으로 같은 Run 요청이 겹치면 실행하지 않고, 워커는 잠시 뒤 다시 시도한다."""
    backend = LeaseBackend(holder="other-job")
    _with_backend(monkeypatch, runtime, backend)
    assert continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY)) == "skipped"
    assert runtime["runtime"].calls == [] and backend.holder == "other-job"
    job = jobs.orchestration_job(BODY)
    from app.worker.runner import RetryLater
    with pytest.raises(RetryLater):
        job.run()


def test_lease_is_renewed_while_the_job_runs(monkeypatch):
    import time
    from app.orchestration.worker_lease import hold_run
    backend = LeaseBackend()
    with hold_run(backend, "run-1", "op-1", ttl=120, renew_every=0.01) as held:
        assert held
        time.sleep(0.05)
    assert ("renew", None) in backend.calls and backend.holder is None


def test_backend_without_lease_api_runs_without_lease(runtime, monkeypatch):
    from app.orchestration.run_state import RunStateError
    backend = LeaseBackend(error=RunStateError("Backend 응답 오류 404"))
    _with_backend(monkeypatch, runtime, backend)
    assert continuation.continue_run(continuation.OrchestrationRequest.model_validate(BODY)) == "waiting_input"
    assert runtime["runtime"].calls == [("run-1", 7)]

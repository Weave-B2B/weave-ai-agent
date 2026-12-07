"""Synthetic transport/lease integration: no external provider or queue."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from test_run_supervisor import setup, a3_payload
from test_orchestration_continuation import runtime, BODY, Q, FakeRuntime
from app.orchestration import services
from app.orchestration.run_coordination import AcquireExecution
from app.orchestration.run_supervisor import RunSupervisorRuntime
from app.worker import jobs
from app.worker.runner import Worker


class Sqs:
    def __init__(self): self.deleted, self.visibility = [], []
    def delete_message(self, **kw): self.deleted.append(kw['ReceiptHandle'])
    def change_message_visibility(self, **kw): self.visibility.append(kw['VisibilityTimeout'])


def deliver(client, body=BODY, count=1):
    worker = Worker(client, {Q: jobs.analysis_job}, concurrency=1, visibility_sec=60, max_receive_count=3)
    try:
        worker.handle(Q, {'ReceiptHandle': 'receipt', 'Body': json.dumps(body),
                          'Attributes': {'ApproximateReceiveCount': str(count)}})
    finally: worker._pool.shutdown(wait=True)


def test_final_transient_failure_is_retained_for_dlq(runtime):
    runtime['runtime'] = FakeRuntime(error=ConnectionError('synthetic outage'))
    client = Sqs()
    deliver(client, count=3)
    assert not client.deleted


def test_lease_deferral_preserves_new_worker_events_without_reporting_failure(runtime, monkeypatch):
    from app.orchestration import continuation
    runtime['runtime'] = FakeRuntime(outcome={'status': 'running'})
    events = []
    def record(kind, payload, **kwargs): events.append((kind, payload))
    monkeypatch.setattr(jobs, 'emit_event', record)
    monkeypatch.setattr(continuation, 'emit_event', record)
    client = Sqs()
    deliver(client)
    assert not client.deleted
    assert client.visibility == [600]
    assert any(p.get('phase') == 'worker_start' for _, p in events)
    assert any(p.get('phase') == 'worker_deferred' for _, p in events)
    assert not any(p.get('phase') in ('worker_error', 'worker_done') for _, p in events)


def test_dead_workers_lease_retains_redelivery_then_recovers_after_expiry(setup, monkeypatch):
    state, workers, decisions, draft = setup
    state.acquire_execution(AcquireExecution(run_id='run-1', agent_type='agent1', expected_state_revision=0,
        operation_id='acquire-before-crash', lease_seconds=600))
    rt = RunSupervisorRuntime(state, workers, decisions, draft)
    def build(actor): yield SimpleNamespace(runtime=rt, backend=state)
    monkeypatch.setattr(services, 'build_run_supervisor_services', build)
    client = Sqs()
    body = {**BODY, 'expectedStateRevision': 0}
    deliver(client, body, count=2)
    assert not client.deleted
    assert 590 <= client.visibility[-1] <= 601
    assert not decisions.calls
    # Simulate elapsed wall time in the test port, not a second model run under the lease.
    state._runs['run-1'].executions['agent1'].expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    deliver(client, body, count=3)
    assert client.deleted == ['receipt']
    assert state.get_state('run-1').status == 'WAITING_PM_REVIEW'

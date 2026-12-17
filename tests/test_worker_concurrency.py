"""Queue isolation and transport/lease races; synthetic ports, no external APIs."""
import json
import queue
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.orchestration.coordinated_execution import CoordinatedAgentRunner
from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
from app.orchestration.run_state import InvalidStateTransition, StateRevisionConflict
from app.worker import jobs, runner
from app.worker.__main__ import queue_concurrency_from
from app.worker.runner import Job, Recent, RetryLater, Worker, _Heartbeat
from test_run_supervisor import setup, a3_payload  # shared synthetic runtime fixtures

INDEX, ANALYSIS = "http://sqs/index", "http://sqs/analysis"


def message(key="op", count=1, receipt="r"):
    return {"Body": json.dumps({"key": key}), "ReceiptHandle": receipt,
            "Attributes": {"ApproximateReceiveCount": str(count)}}


class Sqs:
    def __init__(self):
        self.deleted, self.sent, self.visibility, self.events = [], [], [], []
        self.fail_send = self.fail_delete = False

    def delete_message(self, **kw):
        if self.fail_delete:
            raise ConnectionError("delete unavailable")
        self.deleted.append(kw["ReceiptHandle"])
        self.events.append("delete")

    def send_message(self, **kw):
        if self.fail_send:
            raise ConnectionError("send unavailable")
        self.sent.append(kw)
        self.events.append("send")
        return {"MessageId": "new-message"}

    def change_message_visibility(self, **kw):
        self.visibility.append(kw)


def worker(client, parser, **kwargs):
    return Worker(client, {ANALYSIS: parser}, concurrency=3, visibility_sec=60,
                  max_receive_count=3, **kwargs)


def assert_slots_returned(w, limits):
    for url, limit in limits.items():
        slots = w._slots[url]
        for _ in range(limit):
            assert slots.acquire(blocking=False)
        assert not slots.acquire(blocking=False)
        for _ in range(limit):
            slots.release()


@pytest.mark.parametrize("index_backlog", [False, True])
def test_three_analysis_runs_keep_their_slots_during_index_poll_or_backlog(index_backlog):
    release = threading.Event()
    analysis_ready, index_ready, index_polling = (threading.Event() for _ in range(3))
    calls, active, peak = [], {INDEX: 0, ANALYSIS: 0}, {INDEX: 0, ANALYSIS: 0}
    lock = threading.Lock()

    class QueueSqs(Sqs):
        def __init__(self):
            super().__init__()
            self.queues = {url: queue.Queue() for url in (INDEX, ANALYSIS)}
            self.received = {INDEX: 0, ANALYSIS: 0}
            for i in range(4):
                self.queues[ANALYSIS].put(message(f"run-{i}", receipt=f"a-{i}"))
                if index_backlog:
                    self.queues[INDEX].put(message(f"doc-{i}", receipt=f"i-{i}"))

        def receive_message(self, **kw):
            url = kw["QueueUrl"]
            assert kw["MaxNumberOfMessages"] == 1
            try:
                msg = self.queues[url].get_nowait()
            except queue.Empty:
                if url == INDEX:
                    index_polling.set()
                release.wait(5)
                return {}
            self.received[url] += 1
            return {"Messages": [msg]}

    def parser(url):
        def parse(body):
            def run():
                with lock:
                    calls.append(body["key"])
                    active[url] += 1
                    peak[url] = max(peak[url], active[url])
                    if active[ANALYSIS] == 3:
                        analysis_ready.set()
                    if url == INDEX:
                        index_ready.set()
                try:
                    assert release.wait(5)
                finally:
                    with lock:
                        active[url] -= 1
            return Job(body["key"], run, lambda: pytest.fail("unexpected give_up"))
        return parse

    client = QueueSqs()
    limits = {INDEX: 1, ANALYSIS: 3}
    w = Worker(client, {INDEX: parser(INDEX), ANALYSIS: parser(ANALYSIS)},
               concurrency=4, queue_concurrency=limits, visibility_sec=60, max_receive_count=3)
    thread = threading.Thread(target=w.run_forever)
    thread.start()
    try:
        assert (index_ready if index_backlog else index_polling).wait(3)
        assert analysis_ready.wait(3)
        assert peak[ANALYSIS] == 3 and peak[INDEX] == int(index_backlog)
        assert len({key for key in calls if key.startswith("run-")}) == 3
        # No message is received while waiting for its reserved slot.
        assert client.received == {INDEX: int(index_backlog), ANALYSIS: 3}
        w.stop.set()
        assert not client.deleted  # shutdown drains active jobs before ACK
    finally:
        w.stop.set()
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert len(client.deleted) == 3 + int(index_backlog)
    assert_slots_returned(w, limits)


def test_same_key_overlap_runs_and_saves_only_once_then_skips_redelivery():
    client, recent = Sqs(), Recent()
    started, release = threading.Event(), threading.Event()
    calls, saved = [], []

    def run():
        calls.append("model")
        started.set()
        assert release.wait(3)
        saved.append("result")

    w = worker(client, lambda _: Job("same-operation", run, lambda: None), recent=recent)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(w.handle, ANALYSIS, message(receipt="owner"))
        try:
            assert started.wait(2)
            duplicate = pool.submit(w.handle, ANALYSIS, message(receipt="duplicate"))
            duplicate.result(timeout=2)
            assert calls == ["model"] and not saved and not client.deleted
            assert client.visibility[-1]["VisibilityTimeout"] == 60
        finally:
            release.set()
        first.result(timeout=2)
    w.handle(ANALYSIS, message(receipt="redelivery"))
    assert calls == ["model"] and saved == ["result"]
    assert client.deleted == ["owner", "redelivery"]
    assert recent.claim("same-operation") == "done"
    w._pool.shutdown()


@pytest.mark.parametrize("failure", [RuntimeError("transient"), RetryLater(600), SystemExit("crash")])
def test_failure_deferral_and_exception_return_slot_and_release_claim(failure):
    client, calls = Sqs(), []
    def run():
        calls.append(1)
        if len(calls) == 1:
            raise failure
    w = worker(client, lambda _: Job("op", run, lambda: None))
    assert w._slots[ANALYSIS].acquire(blocking=False)
    try:
        w._handle_and_release(ANALYSIS, message())
    except SystemExit:
        assert isinstance(failure, SystemExit)
    assert not client.deleted
    assert_slots_returned(w, {ANALYSIS: 3})
    w.handle(ANALYSIS, message(receipt="retry"))
    assert calls == [1, 1] and client.deleted == ["retry"]
    w._pool.shutdown()


def test_deferred_last_receive_requeues_before_ack_without_give_up_or_recent():
    client, calls = Sqs(), []
    def run():
        calls.append("run")
        raise RetryLater(600)
    w = worker(client, lambda _: Job("op", run, lambda: calls.append("give_up")))
    for count in (1, 2):
        w.handle(ANALYSIS, message(count=count))
    assert not client.sent and not client.deleted
    assert [v["VisibilityTimeout"] for v in client.visibility] == [600, 600]
    w.handle(ANALYSIS, message(count=3))
    assert client.events == ["send", "delete"]
    assert client.sent[0] == {"QueueUrl": ANALYSIS, "MessageBody": message()["Body"], "DelaySeconds": 600}
    assert calls == ["run"] * 3 and "op" not in w.recent
    w._pool.shutdown()


def test_failed_requeue_keeps_original_and_retry_interval():
    client = Sqs()
    client.fail_send = True
    def run():
        raise RetryLater(600)
    w = worker(client, lambda _: Job("op", run, lambda: pytest.fail("give_up")))
    w.handle(ANALYSIS, message(count=3))
    assert not client.deleted and not client.sent
    assert client.visibility[-1]["VisibilityTimeout"] == 600
    assert w.recent.claim("op") == "claimed"
    w._pool.shutdown()


def test_long_deferral_preserves_not_before_time_and_message_attributes(monkeypatch):
    monkeypatch.setattr(runner.time, "time", lambda: 1000)
    client, calls = Sqs(), []
    def run():
        calls.append(1)
        raise RetryLater(1800)
    w = worker(client, lambda _: Job("op", run, lambda: None))
    original = message(count=3)
    original["MessageAttributes"] = {"Trace": {"DataType": "String", "StringValue": "trace"}}
    w.handle(ANALYSIS, original)
    replacement = client.sent[-1]
    assert replacement["DelaySeconds"] == 900
    assert replacement["MessageAttributes"]["Trace"] == original["MessageAttributes"]["Trace"]
    assert float(replacement["MessageAttributes"][runner.DEFERRED_UNTIL_ATTRIBUTE]["StringValue"]) == 2800
    monkeypatch.setattr(runner.time, "time", lambda: 1900)
    redelivery = {**message(receipt="replacement"), "MessageAttributes": replacement["MessageAttributes"]}
    w.handle(ANALYSIS, redelivery)
    assert calls == [1]  # SQS's 900s delay cap must not advance model execution
    assert client.visibility[-1]["VisibilityTimeout"] == 900
    monkeypatch.setattr(runner.time, "time", lambda: 2800)
    w.handle(ANALYSIS, redelivery)
    assert calls == [1, 1]
    w._pool.shutdown()


def test_ack_failure_after_requeue_is_safe_to_redeliver():
    client = Sqs()
    client.fail_delete = True
    w = worker(client, lambda _: Job("op", lambda: (_ for _ in ()).throw(RetryLater(600)), lambda: None))
    w.handle(ANALYSIS, message(count=3))
    assert len(client.sent) == 1 and not client.deleted
    assert "op" not in w.recent
    w._pool.shutdown()


@pytest.mark.parametrize("where", ["receive", "submit", "parser"])
def test_poll_errors_return_slots_and_never_ack_unstarted_job(where, monkeypatch):
    client = Sqs()
    def parse(_):
        w.stop.set()
        raise RuntimeError("parser failed")
    w = worker(client, parse)
    def receive(_):
        if where == "receive":
            w.stop.set()
            raise ConnectionError("receive failed")
        return [message()]
    monkeypatch.setattr(w, "_receive", receive)
    if where == "submit":
        monkeypatch.setattr(w._pool, "submit", lambda *a: (_ for _ in ()).throw(RuntimeError("submit failed")))
    w.run_forever()
    assert not client.deleted
    assert_slots_returned(w, {ANALYSIS: 3})


def test_heartbeat_stop_waits_for_inflight_extension_before_final_visibility():
    entered, release = threading.Event(), threading.Event()
    stop_started, stop_finished = threading.Event(), threading.Event()
    client = Sqs()
    def extend(**kw):
        entered.set()
        assert release.wait(3)
        client.visibility.append(kw)
    client.change_message_visibility = extend
    hb = _Heartbeat(client, ANALYSIS, "r", .02)
    hb.start()
    def stop():
        stop_started.set()
        hb.stop()
        stop_finished.set()
    try:
        assert entered.wait(2)
        with ThreadPoolExecutor(1) as pool:
            stopping = pool.submit(stop)
            assert stop_started.wait(2)
            assert not stop_finished.wait(.05)
            release.set()
            stopping.result(timeout=2)
        assert not hb._thread.is_alive()
        assert len(client.visibility) == 1
    finally:
        release.set()
        hb.stop()


def test_worker_default_limits_and_selected_queue_validation(monkeypatch):
    for name in ("WORKER_CONCURRENCY", "WORKER_INDEX_CONCURRENCY", "WORKER_ANALYSIS_CONCURRENCY", "WORKER_QUEUES"):
        monkeypatch.delenv(name, raising=False)
    cfg = Settings(_env_file=None, sqs_index_request_url=INDEX, sqs_analysis_request_url=ANALYSIS)
    assert (cfg.worker_concurrency, cfg.worker_index_concurrency, cfg.worker_analysis_concurrency) == (4, 1, 3)
    assert queue_concurrency_from(cfg) == {INDEX: 1, ANALYSIS: 3}
    cfg.worker_concurrency = 3
    with pytest.raises(ValueError, match="WORKER_CONCURRENCY"):
        queue_concurrency_from(cfg)
    cfg.worker_queues = "analysis"
    assert queue_concurrency_from(cfg) == {ANALYSIS: 3}
    cfg.worker_queues = "index,analysis"
    cfg.sqs_index_request_url = ANALYSIS
    with pytest.raises(ValueError, match="URL"):
        queue_concurrency_from(cfg)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, worker_analysis_concurrency=0)


@pytest.mark.parametrize("limits", [{INDEX: 1, ANALYSIS: 4}, {INDEX: 0, ANALYSIS: 3}, {INDEX: 1}])
def test_worker_rejects_invalid_partition(limits):
    with pytest.raises(ValueError):
        Worker(Sqs(), {INDEX: lambda _: None, ANALYSIS: lambda _: None}, concurrency=4,
               queue_concurrency=limits, visibility_sec=60, max_receive_count=3)


def test_invalid_startup_configuration_stops_before_creating_sqs_client(monkeypatch):
    from app.worker import __main__ as entry
    cfg = Settings(_env_file=None, sqs_index_request_url=INDEX, sqs_analysis_request_url=ANALYSIS,
                   worker_concurrency=2, worker_index_concurrency=1, worker_analysis_concurrency=3)
    monkeypatch.setattr(entry, "settings", cfg)
    monkeypatch.setattr(entry, "build_sqs_client", lambda _: pytest.fail("invalid config must fail before polling"))
    assert entry.main() == 2


def test_same_run_different_operations_and_workers_use_existing_execution_fence(monkeypatch):
    """Independent workers bypass Recent: authoritative acquire still fences model/save."""
    from app.agents.fixture import load_chain
    from app.orchestration import continuation
    state = FakeCoordinatedRunStateClient()
    state.create_run("run")
    started, release = threading.Event(), threading.Event()
    saved, calls = [], []
    execute = CoordinatedAgentRunner(state)

    def model():
        calls.append(1)
        started.set()
        assert release.wait(3)
        from schema.schemas import Agent1Output
        return Agent1Output.model_validate(load_chain()["CR-A-001"]["agent1_gold"])

    def continue_fake(req, **kw):
        try:
            receipt = execute.execute(req.run_id, "agent1", model)
        except (InvalidStateTransition, StateRevisionConflict):
            raise RetryLater(600)
        saved.append(receipt.result_id)
        return "waiting_input"

    monkeypatch.setattr(continuation, "continue_run", continue_fake)
    clients = Sqs(), Sqs()
    workers = [worker(c, jobs.analysis_job) for c in clients]
    def body(op):
        return {**message(), "Body": json.dumps({"analysisType": "ORCHESTRATION", "runId": "run",
                "actorMemberId": "member", "operationId": op})}
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(workers[0].handle, ANALYSIS, body("op-1"))
        try:
            assert started.wait(2)
            pool.submit(workers[1].handle, ANALYSIS, body("op-2")).result(timeout=2)
            assert calls == [1] and not saved and not clients[1].deleted
        finally:
            release.set()
        first.result(timeout=2)
    assert len(saved) == 1
    assert len([event for event in state.history("run") if event["event"] == "result_committed"]) == 1
    for w in workers:
        w._pool.shutdown()


def test_actual_continuation_duplicate_at_receive_limit_preserves_owner_and_results(setup, monkeypatch):
    from types import SimpleNamespace
    from app.orchestration import services
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    state, agents, decisions, draft = setup
    started, release = threading.Event(), threading.Event()
    calls = []
    original = agents.agent1.run
    def model(inp):
        calls.append(1)
        started.set()
        assert release.wait(5)
        return original(inp)
    monkeypatch.setattr(agents.agent1, "run", model)
    def build(actor):
        yield SimpleNamespace(runtime=RunSupervisorRuntime(state, agents, decisions, draft))
    monkeypatch.setattr(services, "build_run_supervisor_services", build)
    clients = Sqs(), Sqs()
    workers = [worker(c, jobs.analysis_job) for c in clients]
    def msg(op, count=1):
        return {**message(count=count, receipt=op), "Body": json.dumps({
            "analysisType": "ORCHESTRATION", "runId": "run-1", "actorMemberId": "member",
            "expectedStateRevision": 0, "operationId": op})}
    with ThreadPoolExecutor(2) as pool:
        owner = pool.submit(workers[0].handle, ANALYSIS, msg("owner"))
        try:
            assert started.wait(2)
            for count in (1, 2, 3):
                pool.submit(workers[1].handle, ANALYSIS, msg("duplicate", count)).result(timeout=2)
            assert calls == [1] and not decisions.calls
            assert state.get_state("run-1").agents["agent1"].status == "RUNNING"
            assert clients[1].events == ["send", "delete"]
            assert 590 <= clients[1].sent[0]["DelaySeconds"] <= 601
        finally:
            release.set()
        owner.result(timeout=5)
    assert state.get_state("run-1").status == "WAITING_PM_REVIEW"
    before = state.history("run-1")
    workers[1].handle(ANALYSIS, msg("duplicate"))  # replacement after owner finished
    assert state.history("run-1") == before
    assert calls == [1] and len(decisions.calls) == 4
    for w in workers:
        w._pool.shutdown()


def test_three_run_ids_reach_real_supervisor_model_and_commit_concurrently(setup, monkeypatch):
    from types import SimpleNamespace
    from app.llm.fake import FakeLlm
    from app.orchestration import services
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    state, agents, decisions, draft = setup
    inputs = state.get_inputs("run-1")
    for rid in ("run-2", "run-3"):
        state.create_run(rid, inputs)
    # A shared cached AgentSet matches production; supervisor model clients are per request.
    runtimes = {}
    for rid in ("run-1", "run-2", "run-3"):
        # Only Agent 1 is necessary to prove simultaneous fenced model/commit execution.
        rt = RunSupervisorRuntime(state, agents, FakeLlm([]), draft)
        runtimes[rid] = SimpleNamespace(run=lambda run_id, expected_revision=None, rt=rt:
            rt.step(run_id, expected_revision=expected_revision))
    class Runtime:
        def run(self, run_id, **kw):
            return runtimes[run_id].run(run_id, **kw)
    def build(actor):
        yield SimpleNamespace(runtime=Runtime())
    monkeypatch.setattr(services, "build_run_supervisor_services", build)
    ready, release = threading.Event(), threading.Event()
    lock, calls = threading.Lock(), []
    original = agents.agent1.run
    def model(inp):
        with lock:
            calls.append(1)
            if len(calls) == 3:
                ready.set()
        assert release.wait(5)
        return original(inp)
    monkeypatch.setattr(agents.agent1, "run", model)
    class Queue(Sqs):
        def __init__(self):
            super().__init__()
            self.pending = queue.Queue()
            for rid in runtimes:
                self.pending.put({**message(receipt=rid), "Body": json.dumps({
                    "analysisType": "ORCHESTRATION", "runId": rid, "operationId": "op",
                    "actorMemberId": "member", "expectedStateRevision": 0})})
        def receive_message(self, **kw):
            try:
                return {"Messages": [self.pending.get_nowait()]}
            except queue.Empty:
                release.wait(5)
                return {}
    client = Queue()
    w = worker(client, jobs.analysis_job)
    thread = threading.Thread(target=w.run_forever)
    thread.start()
    try:
        assert ready.wait(3)
        assert all(state.get_state(rid).agents["agent1"].status == "RUNNING" for rid in runtimes)
        assert not client.deleted
    finally:
        w.stop.set()
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert set(client.deleted) == set(runtimes)
    for rid in runtimes:
        assert state.get_state(rid).agents["agent1"].status == "COMPLETED"
        assert len([e for e in state.history(rid) if e["event"] == "result_committed"]) == 1
    assert_slots_returned(w, {ANALYSIS: 3})


def test_lease_wait_can_outlive_multiple_redrive_cycles_without_dlq():
    client, calls = Sqs(), []
    def run():
        calls.append(1)
        raise RetryLater(600)
    w = worker(client, lambda _: Job("op", run, lambda: pytest.fail("healthy owner must not give up")))
    # Model Standard SQS redrive: the fourth receive of one message would reach DLQ.
    count, replacements = 0, 0
    for _ in range(12):
        count += 1
        assert count <= 3, "message would have reached DLQ"
        sent_before = len(client.sent)
        w.handle(ANALYSIS, message(count=count))
        if len(client.sent) > sent_before:
            replacements += 1
            count = 0  # confirmed replacement has a fresh receive count
    assert replacements == 4 and len(calls) == 12
    w._pool.shutdown()

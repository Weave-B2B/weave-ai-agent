"""전체 흐름 실행기. 저장소 루트에서 python -m eval.selection.runner (대본 응답, 유료 경로 없음).

한 사례의 문제가 실행 묶음 전체를 중단시키지 않게 하고, 어떤 이유로 멈췄든 중간 산출물과 멈춘 이유를 남긴다.
운영 코드는 고치지 않고 평가 중에만 아래 지점을 감싼다.
- w.ObservedE2EClient: 복구된 모델 오류를 기록만 하고 실행 실패로 바꾸지 않는다.
- RunSupervisorRuntime._llm_attempt_reserver / step: 실험용 제한을 운영 40회 한도와 같은 위치에서 적용한다.
- FakeCoordinatedRunStateClient: 예외로 끝나도 저장된 단계 결과를 꺼낼 수 있게 상태 객체를 붙잡아 둔다.
"""
from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from unittest.mock import patch
import json
import tempfile
import threading
import time

from app.agents.agent2.tool_agent import ToolAgent2
from app.agents.base import AgentFailure
from app.llm import base as llm_base
from app.orchestration import fake_run_coordination
from app.orchestration.run_state import InvalidStateTransition
from app.orchestration.run_supervisor import RunSupervisorRuntime
from eval.clarifier import clients as c, weave_candidate as w
from eval.clarifier.budget import BudgetStop, Ledger
from eval.clarifier.dependencies import FixtureUnavailable, configure_calc_cache
from schema.schemas import Agent1Input

from .safety import CAP_KRW, ConcurrentLedger, Limits as _Limits, Reached, TimedTransport, current_role, latency, prompt_versions

HERE = Path(__file__).resolve().parent
MODELS = {**c.MODELS, "astra": "gpt-6.3-astra"}
RATES = {"luna": .1, "terra": 1, "sol": 2, "astra": 8}      # 100만 입력 토큰당 USD. 출력은 5배
ROLES = sorted(c.E2E_CANDIDATES)
ASTRA_ROLES = ("supervisor", "gate", "writer")
INPUT_CEILING = {"tokens": 272000, "preflight_bytes": 200000, "transport_bytes": 210000}
# 고정 입력만 쓰는 역할은 본문 크기를 미리 안다. 상한을 실제 크기의 1.5배 정도로 낮춰 호출당 예약액을 줄인다(1토큰은 1바이트 이상).
ISOLATED_BYTES = {"supervisor": 60000, "gate": 140000, "writer": 60000}
OUTPUT_CEILING = {"agent3": 12000}
DEFAULT_OUTPUT_CEILING = 4096
# 실행 묶음을 멈춰야 하는 이유. 나머지는 그 사례만 끝내고 다음으로 넘어간다.
HALT = {"unconfirmed_cost", "budget", "provider_stopped", "harness_error"}
# 모델 품질과 무관한 중단. 성공률 분모에서 빼고 따로 센다.
INFRA = {"unconfirmed_cost", "budget", "provider_stopped", "provider_transient", "harness_error"}


class Limits(_Limits):
    def __init__(self, ledger, limits):
        super().__init__(ledger, limits, ROLES)


def validate_models(models):
    if set(models) != set(ROLES) or not set(models.values()) <= set(MODELS):
        raise ValueError("invalid role/model map")
    if any(m == "astra" and role not in ASTRA_ROLES for role, m in models.items()):
        raise ValueError("Astra restricted to supervisor decisions, gate and writer")
    return models


def load():
    pool = {e["case_id"]: e for e in w.load_e2e_inputs()}
    for line in (HERE / "inputs.jsonl").read_text().splitlines():
        x = json.loads(line)
        e = pool[x["source"]].copy()
        a = e["agent1_input"].copy()
        if x["id"] != x["source"]:
            a.update(subject="변경 요청 검토", message_text=x["request"], context=dict(a["context"], case_id=x["id"]))
        if x["channel"] == "email":
            a.update(subject=x["subject"], channel="email", channel_src="GMAIL", sender_role="client")
        assert a["message_text"] == x["request"] and x["mode"] in e["scenario_variants"]
        a = Agent1Input.model_validate(a).model_dump(mode="json")
        yield dict(e, case_id=x["id"], agent1_input=a, input_hash=c.digest(a)), x["mode"]


def make_client(role, model, *, transport, ledger, calls, key, isolated=False):
    """승인된 실행 전용. 가격 상한 예약과 사전 크기 검사를 모두 거치는 클라이언트를 만든다."""
    price, ceiling = RATES[model], INPUT_CEILING
    if isolated and role in ISOLATED_BYTES:
        size = ISOLATED_BYTES[role]
        ceiling = {"tokens": size, "preflight_bytes": size, "transport_bytes": size}
    owner = getattr(ledger, "ledger", ledger)            # Limits로 감싼 장부에서 승인된 단계 이름과 금액을 읽는다
    plan = c.AttemptPlan(getattr(owner, "stage", "selection"), role, model, str(getattr(owner, "stage_krw", CAP_KRW)), 3000, ceiling["tokens"],
                         OUTPUT_CEILING.get(role, DEFAULT_OUTPUT_CEILING), str(price), str(price * 5), "1500", "1.15",
                         allow_upstream=True)
    client, guard = c.build_client(transport=w.Utf8CeilingTransport(transport, ceiling["transport_bytes"]),
                                   ledger=ledger, plan=plan, traces=calls, api_key=key, approved=True,
                                   max_rate_limit_retries=0)
    return w.PreflightCeilingClient(client, ceiling["preflight_bytes"]), guard


@contextmanager
def model_allowlist():
    """평가 중에만 후보 모델 목록을 넓힌다. 공용 모듈의 값은 실행이 끝나면 되돌아간다."""
    with patch.dict(c.MODELS, MODELS), patch.dict(c.E2E_CANDIDATES, {r: set(MODELS) for r in ROLES}), \
            patch.dict(c.CANDIDATES, {r: set(MODELS) for r in c.CANDIDATES}):
        yield


class Capture:
    """실행 도중 남는 기록. 예외로 끝나도 그대로 결과 파일에 저장한다."""

    def __init__(self, budget=None, parallel=False):
        self.budget, self.parallel = budget, parallel
        self.events, self.calls, self.failures, self.states = [], [], [], []
        self.a2_items, self.counts = {}, Counter()
        self.invalid = []
        self.lock = threading.Lock()
        self.local = threading.local()

    @property
    def item(self):
        return getattr(self.local, "item", None)


def _recording_client(cap):
    base = w.ObservedE2EClient

    class RecordingClient(base):
        """모델 출력 오류는 운영처럼 흘려보내고 기록한다. 도구 오배정·정답 유출 같은 평가 환경 오류만 실패로 남긴다."""

        def __init__(self, role, client, traces, *, allow_upstream=True, lock=None):
            super().__init__(role, client, traces, allow_upstream=allow_upstream, lock=None if cap.parallel else lock)

        @property
        def failed(self):
            return getattr(self, "fatal", False)

        @failed.setter
        def failed(self, value):
            pass

        def complete_structured(self, **kw):
            row = {"role": self.role, "tool": kw.get("tool_name"), "item_id": cap.item, "status": "error"}
            with cap.lock:
                cap.calls.append(row)
                cap.counts[self.role] += 1
                cap.events.append({"role": self.role, "item_id": cap.item, "schema": kw.get("tool_name")})
            token = current_role.set(self.role)
            try:
                result = super().complete_structured(**kw)
                row.update(status="ok", retried=bool(getattr(result, "retried", False)),
                           output=result.parsed.model_dump(mode="json"))
                return result
            except BaseException as exc:
                self.fatal = self.failed or isinstance(exc, FixtureUnavailable)
                code = getattr(getattr(exc, "error", None), "code", None)
                row.update(error=type(exc).__name__, code=code)
                with cap.lock:
                    cap.failures.append({"role": self.role, "tool": row["tool"], "item_id": cap.item,
                                         "error": type(exc).__name__, "code": code})
                raise
            finally:
                current_role.reset(token)

    return RecordingClient


def _keep_invalid(cap):
    """형식이 틀린 답은 버려지므로 원문과 오류를 남긴다. 파싱 결과와 재시도 방식은 바꾸지 않는다."""
    parse = llm_base._parse_payload

    def recorded(payload, schema):
        try:
            return parse(payload, schema)
        except Exception as exc:
            text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, default=str)
            with cap.lock:
                cap.invalid.append({"role": current_role.get(), "item_id": cap.item, "schema": schema.__name__,
                                    "error": llm_base._validation_summary(exc)[:600], "length": len(text), "output": text[:6000]})
            raise
    return recorded


@contextmanager
def observe(cap):
    from app.agents.agent2 import agent, tool_agent
    assess, deps_original = tool_agent.ToolAgent2._assess, w.e2e_dependencies
    reserver, step = RunSupervisorRuntime._llm_attempt_reserver, RunSupervisorRuntime.step
    state_class = fake_run_coordination.FakeCoordinatedRunStateClient

    class CapturedState(state_class):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            cap.states.append(self)

    def scoped(self, item, *args, **kw):
        cap.local.item = item.item_id
        try:
            assessment, question, hints = assess(self, item, *args, **kw)
            with cap.lock:                               # 다른 항목에서 멈춰도 끝난 항목의 판정은 남긴다
                cap.a2_items[item.item_id] = {"assessment": assessment.model_dump(mode="json"),
                                              "question": question.model_dump(mode="json") if question else None}
            return assessment, question, hints
        finally:
            cap.local.item = None

    def limited(self, run_id):
        reserve = reserver(self, run_id)
        def admit():
            if cap.budget is not None:
                cap.budget.admit(current_role.get())
            return reserve()
        return admit

    def step_with_cap(self, run_id, **kw):
        try:
            return step(self, run_id, **kw)
        except (AgentFailure, InvalidStateTransition):
            if cap.budget is None or not cap.budget.blocked:
                raise
            run = self.state.get_coordinated_run(run_id)  # 운영 40회 한도와 똑같이 대기 상태로 저장한다
            coord = run.coordination.model_copy(deep=True)
            coord.hold_reason = f"실험용 호출 제한({cap.budget.blocked[0]})에 도달했습니다."
            return {"status": "waiting", "reason": coord.hold_reason, "run": self._save(run, coord)}

    def logged(fn, name):
        def invoke(*a, **kw):
            item = dict(tool=name, item_id=cap.item, args_hash=c.digest(str((a, kw))), status="error")
            cap.events.append(item)
            value = fn(*a, **kw)
            item.update(status="ok", result_hash=c.digest(str(value)))
            return value
        return invoke

    @contextmanager
    def deps(*args, **kw):
        with deps_original(*args, **kw), ExitStack() as stack:
            for module in (agent, tool_agent):
                for name in ("get_section", "search_docs", "list_baseline_docs"):
                    if hasattr(module, name):
                        stack.enter_context(patch.object(module, name, logged(getattr(module, name), name)))
            try:
                yield
            finally:
                cap.events.append(dict(dependency_events=list(args[2])))

    with ExitStack() as stack:
        for target, name, value in (
            (tool_agent.ToolAgent2, "_assess", scoped), (w, "e2e_dependencies", deps),
            (w, "ObservedE2EClient", _recording_client(cap)), (llm_base, "_parse_payload", _keep_invalid(cap)),
            (fake_run_coordination, "FakeCoordinatedRunStateClient", CapturedState),
            (RunSupervisorRuntime, "_llm_attempt_reserver", limited), (RunSupervisorRuntime, "step", step_with_cap),
        ):
            stack.enter_context(patch.object(target, name, value))
        yield


def partial_output(cap):
    """예외로 끝난 실행에서 이미 저장된 단계 결과와 총괄 상태를 꺼낸다."""
    out = {"agent1": None, "agent2": None, "impact": None, "coordination": None}
    for state in cap.states[-1:]:
        for run_id in list(state._runs):
            run = state.get_coordinated_run(run_id)
            out["coordination"] = run.coordination.model_dump(mode="json")
            for stage, name in (("agent1", "agent1"), ("agent2", "agent2"), ("agent3", "impact")):
                rid = run.state.agents[stage].current_result_id
                payload = state.get_result(run_id, rid).result_payload if rid else None
                out[name] = payload.model_dump(mode="json") if hasattr(payload, "model_dump") else payload
    return out


def item_counts(events):
    counts = {}
    for event in events:
        key = event.get("item_id")
        if key:
            counts.setdefault(key, Counter())[event.get("schema") or event.get("tool")] += 1
    return counts


def stop_reason(row, cap, attempts, budget, exc=None):
    """왜 멈췄는지 한 가지로 정한다. 병렬 실행에서는 예외 종류보다 장부와 호출 기록이 정확하다."""
    unconfirmed = [t for t in attempts if t["cost_micro_krw"] is None]
    if unconfirmed:
        return "unconfirmed_cost", f"청구 여부를 확인하지 못한 호출 {len(unconfirmed)}건"
    if any("budget exceeded" in r for r in budget.refused):
        return "budget", budget.refused[0]
    if any(t.get("error_classification") in ("QUOTA_EXHAUSTED", "NON_RETRYABLE_HTTP_ERROR") for t in attempts):
        return "provider_stopped", "제공자 한도 소진 또는 요청 거절"
    if budget.blocked:
        return "experiment_cap", budget.blocked[0]
    if row.get("native_limit"):
        return "production_limit", row["limit_reason"]
    if "연속 실행 12회 한도" in row.get("limit_reason", ""):
        return "step_limit", row["limit_reason"]
    if exc is None:
        return None, ""
    if any(t.get("error_classification") for t in attempts):
        return "provider_transient", "일시적인 제공자 오류. 비용은 0원으로 정산됨"
    if any(f["code"] == "OUTPUT_INVALID" for f in cap.failures):
        return "format_error", "형식 오류 재시도 후에도 올바른 출력을 받지 못함"
    if row.get("mode") == "controlled_search_failure":
        return "controlled_fault", "의도적으로 넣은 검색 장애"
    error = getattr(exc, "error", None)
    if type(exc).__name__ == "AgentFailure" and getattr(error, "code", None) == "OUTPUT_INVALID":
        return "output_rejected", getattr(exc, "diagnostic_code", None) or "OUTPUT_INVALID"   # 형식은 맞지만 운영 검사가 거절한 모델 출력
    return "harness_error", type(exc).__name__


def cut_off(shapes, roles):
    """실패한 역할의 마지막 응답이 출력 토큰 한도에서 끊겼는지."""
    last = {s["role"]: s for s in shapes if s}
    return any(last.get(r, {}).get("incomplete") == "max_output_tokens" for r in roles)


def run(env, mode, folder, models, limits, repeat=1, a2_steps=8, *, provider=None, parallel=True, isolate=None):
    """사례 하나를 실행해 결과 파일을 남기고 돌려준다. 모델 쪽 문제로는 예외를 올리지 않는다.

    provider = (승인 번호, 공용 장부, 단일 시도 전송, API 키). 승인받은 호출자만 넘긴다.
    isolate(states.Isolation)를 주면 그 역할만 실제 모델을 쓰고 나머지는 대본이 답하며, 역할이 끝나는 순간 멈춘다.
    결과의 stop.halt가 참이면 호출자는 남은 사례를 실행하지 말아야 한다.
    """
    validate_models(models)
    assert 1 <= a2_steps <= 12 and 1 <= limits["total"] <= 40
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{env['case_id']}.{repeat}.json"
    # 전체 40회는 운영 한도 그 자체다. 실험용 제한으로 겹쳐 걸지 않고 운영 코드가 멈추게 둔다.
    calls, budget = [], Limits(None, {k: v for k, v in limits.items() if (k, v) != ("total", 40)})
    timed = None
    with model_allowlist(), patch.object(ToolAgent2, "max_steps", a2_steps):
        if provider is None:
            clients = isolate.clients() if isolate else {r: w.E2EScriptedClient([]) for r in ROLES}
        else:
            ref, ledger, transport, key = provider
            if not ref or not isinstance(ledger, Ledger) or ledger.cap > CAP_KRW * 1_000_000:
                raise BudgetStop("approval or cap")
            parallel = parallel and isinstance(ledger, ConcurrentLedger)   # 기존 장부는 동시 예약을 받지 않는다
            budget.ledger, timed = ledger, TimedTransport(transport)
            if isolate:
                role = isolate.role
                clients = isolate.clients(make_client(role, models[role], transport=timed, ledger=budget, calls=calls, key=key,
                                                      isolated=True)[0])
            else:
                clients = {r: make_client(r, m, transport=timed, ledger=budget, calls=calls, key=key)[0]
                           for r, m in models.items()}
        cap = Capture(budget, parallel)
        row = dict(id=env["case_id"], repeat=repeat, models=models, limits=limits, a2_steps=a2_steps, mode=mode,
                   input_hash=env["input_hash"], prompt_versions=prompt_versions(), offline=provider is None, isolated_role=isolate.role if isolate else None)
        started, failure = time.monotonic(), None
        with path.open("x") as f, isolate.patches() if isolate else nullcontext(), observe(cap):
            try:
                z = w.run_candidate_e2e(env, clients, search_mode=mode, approved_provider=provider is not None)
                z["call_counts"] = dict(cap.counts)
                row.update(output={k: v for k, v in z.items() if k != "trace"}, terminal=z["terminal"])
            except Reached:
                row.update(output=partial_output(cap), terminal="role_done")
            except Exception as exc:
                failure = exc
                row.update(output=partial_output(cap), partial=True, terminal="stopped")
                row["detail"] = str(exc)[:360] if provider is None else type(exc).__name__
            finally:
                wall = round(1000 * (time.monotonic() - started))
                attempts = [{k: t.get(k) for k in ("attempt_id", "role", "model", "usage", "latency_ms", "status",
                                                   "cost_micro_krw", "reserved_micro_krw", "error_type",
                                                   "error_classification")} for t in calls]
                coord = (row.get("output") or {}).get("coordination") or {}
                reason = coord.get("hold_reason") or ""
                row.update(limit_reason=reason, native_limit="모델 호출" in reason and "한도" in reason,
                           partial_impact=bool((row.get("output") or {}).get("impact")))
                kind, detail = stop_reason(row, cap, attempts, budget, failure)
                if kind == "format_error" and cut_off(timed.shapes if timed else [], [f["role"] for f in cap.failures]):
                    kind, detail = "output_truncated", "출력 토큰 한도에서 답이 잘렸고 재시도도 실패함"
                row["stop"] = {"kind": kind, "detail": detail, "halt": kind in HALT, "infra": kind in INFRA} if kind else None
                if failure is not None and kind not in ("experiment_cap", "production_limit", "step_limit"):
                    row["error"] = type(failure).__name__
                row.update(invalid_outputs=cap.invalid, response_shapes=timed.shapes if timed else [], events=cap.events, model_calls=cap.calls, failures=cap.failures, a2_partial=cap.a2_items,
                           a2_items=item_counts(cap.events), sequence=[(x["role"], x["tool"]) for x in cap.calls],
                           ms=wall, latency=latency(timed.intervals if timed else [], wall, "parallel" if parallel else "serial"),
                           blocked=budget.blocked, counts=dict(budget.count), attempts=attempts,
                           unconfirmed_micro_krw=sum(t["reserved_micro_krw"] for t in attempts if t["cost_micro_krw"] is None))
                if isolate:
                    row["role_output"] = isolate.result or None
                json.dump(row, f, ensure_ascii=False, default=str)
        return row


def smoke():
    results, logs = Counter(), []
    with tempfile.TemporaryDirectory() as tmp:
        configure_calc_cache(Path(tmp) / "cache.json")
        for e, m in load():
            row = run(e, m, tmp, dict.fromkeys(ROLES, "luna"), {"total": 40})
            results[row["terminal"], (row["stop"] or {}).get("kind")] += 1
            logs.append(dict(id=e["case_id"], a2_items=row["a2_items"], terminal=row["terminal"],
                             stop=(row["stop"] or {}).get("kind"), error=row.get("detail", ""), sequence=row["sequence"],
                             tools=[v.get("tool") for v in row["events"] if "tool" in v],
                             fault=any(t.get("status") == "controlled_fault" for v in row["events"]
                                       for t in v.get("dependency_events", []))))
            assert not row["attempts"]
    return results, logs


if __name__ == "__main__":
    counted, logs = smoke()
    print(counted)
    (HERE / "smoke.json").write_text(json.dumps(logs, ensure_ascii=False, indent=2))

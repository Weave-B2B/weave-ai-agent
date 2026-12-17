"""Offline tests for evaluation runner, budget boundaries and score semantics."""
from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

from eval.clarifier.budget import BudgetStop, Ledger, micro_krw, token_cost
from eval.clarifier.clients import AttemptPlan, GuardedPost, RoleRouter, MODELS
from eval.clarifier.dataset import load_cases, materialize
from eval.clarifier.fixtures import inventory
from eval.clarifier.run import ScriptedClient, run_isolated, smoke, DATA
from eval.clarifier.score import score_questions, score_actions, effort_pair, comparable, PAIR_KEYS


def plan(**kwargs):
    return AttemptPlan(**({"stage": "pilot", "role": "writer", "model": "luna",
        "stage_krw": "1000", "max_attempts": 4, "input_ceiling": 100000,
        "output_ceiling": 4096, "input_usd": "0.1", "output_usd": "0.5",
        "fx": "1500", "multiplier": "1.1"} | kwargs))


def body():
    return {"model": MODELS["luna"], "input": "test", "store": False, "max_output_tokens": 100}


class Transport:
    single_attempt = True
    def __init__(self, data=None, error=False):
        self.data, self.error, self.calls = data, error, 0

    def post(self, url, **kw):
        self.calls += 1
        if self.error:
            raise TimeoutError("unknown provider consumption")
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: self.data)


def ok_data():
    return {"model": MODELS["luna"], "service_tier": "default", "usage": {"input_tokens": 100, "output_tokens": 20,
             "input_tokens_details": {"cached_tokens": 30}, "output_tokens_details": {"reasoning_tokens": 5}}}


def send(guard):
    return guard.post("https://api.openai.com/v1/responses", headers={"Authorization": "never-log-key"}, json=body())


def test_budget_reserves_and_settles_with_conservative_price(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db")
    p = plan()
    k = ledger.reserve(stage=p.stage, role=p.role, maximum=p.cost(100000, 100),
                       stage_krw=p.stage_krw, max_attempts=p.max_attempts)
    assert ledger.status()["reserved_micro_krw"] > 0
    ledger.settle(k, p.cost(100, 20))
    assert ledger.status()["reserved_micro_krw"] == 0
    assert ledger.status()["spent_micro_krw"] == p.cost(100, 20)
    assert token_cost(1000000, 0, input_usd=".1", output_usd=".5", fx=1500, multiplier="1.1") == micro_krw(165)


def test_budget_stage_and_upstream_exclusion(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db", total_krw=100)
    with pytest.raises(BudgetStop):
        ledger.reserve(stage="pilot", role="agent1", maximum=1, stage_krw=100, max_attempts=1)
    with pytest.raises(BudgetStop):
        ledger.reserve(stage="pilot", role="writer", maximum=micro_krw(101), stage_krw=100, max_attempts=1)
    key = ledger.reserve(stage="pilot", role="writer", maximum=micro_krw(80), stage_krw=100, max_attempts=1)
    ledger.settle(key, micro_krw(5))
    with pytest.raises(BudgetStop):
        ledger.reserve(stage="pilot", role="writer", maximum=1, stage_krw=100, max_attempts=2)


def test_budget_unknown_persists_across_restart(tmp_path):
    path = tmp_path / "ledger.db"
    ledger = Ledger(path)
    key = ledger.reserve(stage="pilot", role="writer", maximum=100, stage_krw=100, max_attempts=2)
    ledger.unknown(key)
    other = Ledger(path)
    assert other.status()["reserved_micro_krw"] == 100
    with pytest.raises(BudgetStop):
        other.reserve(stage="pilot", role="writer", maximum=1, stage_krw=100, max_attempts=2)


def test_guard_default_denies_and_no_secret_in_trace(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db")
    transport, trace = Transport(ok_data()), []
    with pytest.raises(BudgetStop):
        send(GuardedPost(transport, ledger, plan(), trace))
    assert transport.calls == 0
    guard = GuardedPost(transport, ledger, plan(), trace, approved=True)
    send(guard)
    assert transport.calls == 1 and ledger.status()["attempts"] == 1
    assert trace[0]["usage"]["cached_input_tokens"] == 30
    assert trace[0]["request"]["service_tier"] == "default"
    assert "never-log-key" not in json.dumps(trace)
    send(guard)
    assert ledger.status()["attempts"] == 2


@pytest.mark.parametrize("data,error", [({}, False), (None, True), ({"model": MODELS["luna"], "usage": {}}, False)])
def test_missing_usage_or_timeout_stops_all_attempts(tmp_path, data, error):
    ledger = Ledger(tmp_path / "ledger.db")
    transport = Transport(data, error)
    guard = GuardedPost(transport, ledger, plan(), [], approved=True)
    with pytest.raises(Exception):
        send(guard)
    assert ledger.status()["stopped"] and ledger.status()["reserved_micro_krw"] > 0
    with pytest.raises(BudgetStop):
        send(guard)
    assert transport.calls == 1


def test_role_router_no_upstream_or_fallback():
    search = SimpleNamespace(complete_structured=lambda **kw: "search")
    writer = SimpleNamespace(complete_structured=lambda **kw: "writer")
    router = RoleRouter({"search": search, "writer": writer})
    assert router.complete_structured(tool_name="plan_evidence_search") == "search"
    assert router.complete_structured(tool_name="write_pm_questions") == "writer"
    with pytest.raises(BudgetStop):
        router.complete_structured(tool_name="submit_agent1")
    with pytest.raises(ValueError):
        RoleRouter({"agent2": writer})


def case(suffix):
    return next(c for c in load_cases() if c["case_id"] == "CL-DEV-"+suffix)


def test_isolated_scope_excludes_unpresented_gold_and_review_gate():
    c = case("CR02")
    ids = ["future_changed_file_count"]
    out = score_questions(c, observations=[], eligible_ids=ids, mode="isolated", formal=False)
    assert out["eligible_gold"] == 1 and out["essential_recall"]["N"] == 0
    with pytest.raises(ValueError, match="human review"):
        score_questions(c, observations=[], eligible_ids=ids, mode="isolated")
    with pytest.raises(ValueError, match="scope"):
        score_questions(c, observations=[], eligible_ids=ids, mode="integrated", formal=False)


def test_question_semantics_and_gate_allowed_set():
    c = case("014")
    ids = ["official_rate_grade"]
    row = {"question_id": "q", "semantic_id": ids[0], "reviewed": True,
           "owner_ok": True, "items_ok": True, "answerable": True}
    out = score_questions(c, observations=[row, row], eligible_ids=ids, mode="isolated", formal=False)
    assert out["necessity_precision"]["value"] == out["essential_recall"]["value"] == 1
    assert out["displayed_questions"] == 1
    assert score_actions(c, {ids[0]: {"action": "ASK", "block_level": "final_review"}}, ids, formal=False)["allowed_action"]["value"] == 1


def test_effort_pair_no_mape_and_missing_not_zero():
    def est(md):
        return {"estimates": [{"status": "draft", "lines": [{"role": "BE", "md": md}]}]}
    row = effort_pair(est(4), est(6))
    assert row["total"] == {"absolute_md": 2, "relative_pct": 40, "zero_pair": False}
    assert effort_pair(est(0), est(0))["total"]["zero_pair"]
    assert effort_pair(est(0), {"estimates": [{"status": "not_estimable"}]})["missing"]


def test_pair_requires_same_actual_input_and_new_repeat():
    a = {k: "same" for k in PAIR_KEYS} | {"repeat_id": 1, "status": "ok"}
    b = a | {"repeat_id": 2}
    assert comparable(a, b)
    assert not comparable(a, b | {"input_hash": "different"})
    assert not comparable(a, b | {"cached_response": True})


def test_real_legacy_isolated_smoke_without_model():
    c = case("CR02")
    out = smoke(c, DATA)
    assert out["status"] == "ok" and out["paid_calls"] == 0
    assert out["origin"] == "scripted_not_model"
    assert out["output"]["coordination"]["hold_reason"]


def test_writer_failure_case_uses_actual_fallback():
    c = case("020")
    out = smoke(c, DATA)
    assert out["status"] == "ok"
    assert any(q["blocking"] for q in out["output"]["new_questions"])
    assert any(t["status"] == "fixture_error" for t in out["trace"])


def test_inventory_reports_offline_readiness_without_claiming_human_approval():
    rows = inventory()
    assert len(rows) == 20
    assert all(r["replay"] == "offline_ready_review_needed" for r in rows)


@pytest.fixture(scope="module")
def role_rows():
    from eval.clarifier.role_fixtures import load_fixtures
    return {r["case_id"]: r for r in load_fixtures()}


@pytest.mark.parametrize("suffix", ["CR02"] + [f"{i:03}" for i in range(2, 21)])
def test_partial_replay_20_cases_uses_real_runtime_with_no_upstream_or_network(suffix, role_rows, monkeypatch):
    from eval.clarifier.replay import offline_replay
    from app.llm import factory
    def deny(*a, **kw):
        pytest.fail("model factory must never be invoked")
    monkeypatch.setattr(factory, "build_llm", deny)
    before = deepcopy(role_rows["CL-DEV-"+suffix])
    out = offline_replay(before)
    assert out["status"] == "ok", out.get("error")
    assert out["upstream_model_calls"] == {"agent1": 0, "agent2": 0}
    assert out["paid_calls"] == 0 and not out["formal_scoring"]
    assert not any(t["role"] in {"agent1", "agent2", "gate"} for t in out["trace"])
    assert out["terminal"] in {"waiting", "waiting_input", "replay_boundary"}
    assert before == role_rows["CL-DEV-"+suffix]


def test_role_inputs_are_typed_and_gold_free(role_rows):
    from schema.schemas import Agent1Input, Agent1Output, Agent2Output
    from app.agents.agent3.contracts import ProvisionalAgent3Input
    from eval.clarifier.fixtures import run_agent3_effort
    from eval.clarifier.run import run_supervisor_role
    for env in role_rows.values():
        raw = env["input"]
        inp = Agent1Input.model_validate(raw["agent1_input"])
        assert Agent1Output.model_validate(raw["agent1_output"]).context == inp.context
        assert Agent2Output.model_validate(raw["agent2_output"]).context == inp.context
        assert ProvisionalAgent3Input.model_validate(raw["agent3"]["agent3_input"]).context == inp.context
        serialized = json.dumps(raw)
        assert "gold_gaps" not in serialized and "expected_state" not in serialized
        assert "expected_continuation" not in serialized
        assert env["review_status"] == "review_needed"
        script = ScriptedClient([])
        result = run_agent3_effort(raw["agent3"], script)
        assert result["output"]["review_required"] and not result["output"]["billing_authorized"]
        assert run_supervisor_role(raw["supervisor"], script)["action"] in raw["supervisor"]["allowed_actions"]


def test_noop_finalization_is_gone_and_missing_grade_remains_blocking(role_rows):
    from eval.clarifier.replay import offline_replay
    out = offline_replay(role_rows["CL-DEV-014"])
    assert out["call_counts"]["agent3"] > 0
    assert out["terminal"] == "waiting_input"
    assert any(q["blocking"] and q["slot"].startswith("rate_grade_") for q in out["coordination"]["questions"])
    assert all(e["totals"] is None for e in out["impact"]["estimates"])
    assert not out["impact"]["billing_authorized"]


def test_actual_calculator_replay_uses_frozen_responses_and_fences_stale_source(role_rows):
    from eval.clarifier.replay import offline_replay
    out = offline_replay(role_rows["CL-DEV-002"])
    assert out["call_counts"]["agent3"] > 0
    assert any(e["tool"] == "calculator_snapshot" for e in out["tool_events"])
    assert not out["impact"]["billing_authorized"]
    for e in out["impact"]["estimates"]:
        if e["totals"] is not None:
            assert e["totals_source"] == "calc_cost"


def test_dependency_scope_restores_settings_on_failure(role_rows):
    from eval.clarifier.dependencies import frozen_dependencies
    from app.core.config import settings
    before = settings.model_dump()
    with pytest.raises(RuntimeError):
        with frozen_dependencies(role_rows["CL-DEV-014"]["input"]["agent3"], []):
            raise RuntimeError("interrupted")
    assert settings.model_dump() == before


def test_offline_scope_blocks_socket_connections():
    import socket
    from eval.clarifier.dependencies import no_network
    from eval.clarifier.run import FixtureUnavailable
    with no_network(), socket.socket() as s, pytest.raises(FixtureUnavailable, match="network"):
        s.connect(("127.0.0.1", 9))


def test_role_bound_client_denies_agent1_before_transport(tmp_path):
    from eval.clarifier.clients import build_client
    transport = Transport(ok_data())
    client, _ = build_client(transport=transport, ledger=Ledger(tmp_path/"b.db"), plan=plan(),
                             traces=[], api_key="never-log-key", approved=True)
    with pytest.raises(BudgetStop, match="upstream"):
        client.complete_structured(tool_name="submit_agent1")
    assert transport.calls == 0


@pytest.mark.parametrize("fields", [{"service_tier": "priority"}, {"background": True}, {"tools": [{"type": "web_search"}]}])
def test_guard_rejects_unapproved_billing_tier_or_paid_tools(tmp_path, fields):
    ledger, transport = Ledger(tmp_path/"b.db"), Transport(ok_data())
    guard = GuardedPost(transport, ledger, plan(), [], approved=True)
    with pytest.raises(BudgetStop):
        guard.post("https://api.openai.com/v1/responses", headers={}, json=body() | fields)
    assert transport.calls == ledger.status()["attempts"] == 0


def test_shared_budget_rejects_concurrent_reservations(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    path = tmp_path / "shared.db"
    Ledger(path)
    def reserve():
        try:
            return Ledger(path).reserve(stage="same", role="writer", maximum=micro_krw(1), stage_krw=100, max_attempts=5)
        except BudgetStop:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        keys = list(pool.map(lambda _: reserve(), range(2)))
    assert len([k for k in keys if k]) == 1
    assert Ledger(path).status()["attempts"] == 1


def test_provider_excess_usage_records_actual_and_stops_other_roles(tmp_path):
    ledger = Ledger(tmp_path/"b.db")
    data = ok_data()
    data["usage"]["input_tokens"] = 200001
    guard = GuardedPost(Transport(data), ledger, plan(input_ceiling=100), [], approved=True)
    with pytest.raises(BudgetStop):
        send(guard)
    assert ledger.status()["spent_micro_krw"] > 0 and ledger.status()["stopped"]
    with pytest.raises(BudgetStop):
        ledger.reserve(stage="other", role="supervisor", maximum=1, stage_krw=100, max_attempts=2)


def test_pending_semantic_mapping_never_improves_precision_by_shrinking_denominator():
    c = case("014")
    row = {"question_id": "good", "semantic_id": "official_rate_grade", "reviewed": True, "owner_ok": True, "items_ok": True}
    out = score_questions(c, observations=[row, {"question_id": "unknown", "reviewed": False}],
                          eligible_ids=["official_rate_grade"], mode="isolated", formal=False)
    assert out["necessity_precision"]["N"] == 2
    assert out["necessity_precision"]["value"] is None
    assert out["essential_recall"]["value"] is None


def test_verified_resolution_and_missing_continuation_preserve_denominators():
    from eval.clarifier.score import score_events
    c = case("014")
    out = score_questions(c, observations=[], eligible_ids=["official_rate_grade"], mode="isolated", formal=False,
                          verified_resolutions=[{"semantic_id": "official_rate_grade", "reviewed": True, "resolved": True, "evidence_verified": True}])
    assert out["essential_recall"]["N"] == 0
    c = case("017")
    out = score_events(c, eligible_ids=["guest_payment_policy"], formal=False)
    assert out["sufficient_answer_resolution"]["N"] == 1
    assert out["missing_continuation_observations"] == 1


def test_unapproved_paid_pilot_never_reads_credentials_or_transport(tmp_path):
    from eval.clarifier.pilot import execute_injected
    transport = Transport(ok_data())
    with pytest.raises(BudgetStop, match="approval"):
        execute_injected(case=case("CR02"), data=DATA, mode="isolated", role=None, plans={}, transport=transport,
            ledger=Ledger(tmp_path/"b.db"), api_key="never-log-key", out=tmp_path/"run.jsonl", structure_hash="frozen")
    assert transport.calls == 0 and not (tmp_path/"run.jsonl").exists()


def test_pilot_reports_cost_ceiling_without_authorizing_calls():
    from eval.clarifier.pilot import readiness
    report = readiness()
    assert report["partial_replay_ready"] and not report["approved_for_paid"]
    assert report["paid_calls"] == 0 and report["maximum_cost_krw"] == 5000
    assert report["cost_plan"]["maximum_http_attempts"] == 300
    assert report["cost_plan"]["evaluation_cap_krw"] == 50000


def test_unverified_transport_cannot_hide_unaccounted_retries(tmp_path):
    transport = Transport(ok_data())
    transport.single_attempt = False
    ledger = Ledger(tmp_path/"b.db")
    with pytest.raises(BudgetStop, match="transport"):
        send(GuardedPost(transport, ledger, plan(), [], approved=True))
    assert transport.calls == ledger.status()["attempts"] == 0


def test_real_adapter_schema_retry_is_separately_reserved_and_accounted(tmp_path):
    from eval.clarifier.clients import build_client
    from app.orchestration.clarifier import ClarifierDraft
    class ScriptedHTTP(Transport):
        def post(self, url, **kw):
            self.calls += 1
            data = ok_data() | {"status": "completed", "output": [{"content": [
                {"type": "output_text", "text": json.dumps({"invalid": 1} if self.calls == 1 else {"questions": []})}]}]}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
    http, trace, ledger = ScriptedHTTP(), [], Ledger(tmp_path/"b.db")
    client, guard = build_client(transport=http, ledger=ledger, plan=plan(), traces=trace,
                                 api_key="never-log-key", approved=True)
    result = client.complete_structured(system="offline retry test", user="no real HTTP", schema=ClarifierDraft,
                                        tool_name="write_pm_questions")
    assert result.retried and http.calls == ledger.status()["attempts"] == len(trace) == 2
    assert not guard.failed and not ledger.status()["reserved_micro_krw"]
    assert "never-log-key" not in json.dumps(trace)


def test_different_ids_for_same_fact_are_redundant_not_both_necessary():
    row = {"question_id": "first", "semantic_id": "official_rate_grade", "reviewed": True,
           "owner_ok": True, "items_ok": True, "answerable": True}
    out = score_questions(case("014"), observations=[row, row | {"question_id": "duplicate"}],
                          eligible_ids=["official_rate_grade"], mode="isolated", formal=False)
    assert out["necessity_precision"]["value"] == out["redundancy"]["value"] == .5
    assert out["essential_recall"]["value"] == 1


def test_missing_answerability_is_na_not_a_smaller_success_denominator():
    row = {"question_id": "first", "semantic_id": "official_rate_grade", "reviewed": True,
           "owner_ok": True, "items_ok": True, "answerable": True}
    out = score_questions(case("014"), observations=[row, row | {"question_id": "missing", "answerable": None}],
                          eligible_ids=["official_rate_grade"], mode="isolated", formal=False)
    assert out["answerability"]["N"] == 2 and out["answerability"]["value"] is None


def test_supervisor_stability_uses_real_decision_args_not_only_pre_normalized_fields():
    from eval.clarifier.score import stability
    a = {k: "same" for k in PAIR_KEYS} | {"role": "supervisor", "repeat_id": 1, "status": "ok",
         "output": {"action": "estimate_impact", "args": {"item_ids": ["b", "a"]}}}
    b = a | {"repeat_id": 2, "output": {"action": "estimate_impact", "args": {"item_ids": ["a", "b"]}}}
    assert stability(a, b) == {"action_agreement": True, "target_agreement": True}


def test_real_provider_adapters_remain_role_separated_during_replay(role_rows, tmp_path):
    from collections import defaultdict, deque
    from eval.clarifier.clients import build_client, TOOL_ROLES
    from eval.clarifier.replay import offline_replay, run_partial_replay
    scripted = offline_replay(role_rows["CL-DEV-014"])
    outputs = defaultdict(deque)
    for row in scripted["trace"]:
        outputs[row["tool"]].append(row["output"])
    class MockProvider(Transport):
        def post(self, url, **kw):
            self.calls += 1
            body = kw["json"]
            tool = body["text"]["format"]["name"]
            assert outputs[tool], tool
            value = outputs[tool].popleft()
            if tool == "choose_next_action":
                value["args"] = {k: v for k, v in value["args"].items() if v is not None}
            data = ok_data() | {"model": body["model"], "status": "completed", "output": [{"content": [
                {"type": "output_text", "text": json.dumps(value)}]}]}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
    provider, http_trace, ledger = MockProvider(), [], Ledger(tmp_path/"b.db")
    choices = {"agent3": "terra", "supervisor": "sol", "search": "luna", "writer": "terra"}
    clients = {r: build_client(transport=provider, ledger=ledger,
        plan=plan(role=r, model=m, output_ceiling=12000 if r == "agent3" else 4096, max_attempts=50),
        traces=http_trace, api_key="never-log-key", approved=True)[0] for r, m in choices.items()}
    result = run_partial_replay(role_rows["CL-DEV-014"], clients)
    assert result["status"] == "ok" and result["terminal"] == "waiting_input"
    assert result["upstream_model_calls"] == {"agent1": 0, "agent2": 0}
    assert provider.calls == ledger.status()["attempts"] == len(http_trace)
    assert {r["role"]: r["model"] for r in http_trace} == {r: MODELS[m] for r, m in choices.items()}
    assert not ledger.status()["stopped"]


def test_initial_pilot_cannot_raise_its_stage_cap_even_with_approval_flag(tmp_path):
    from eval.clarifier.pilot import execute_injected
    transport, ledger = Transport(ok_data()), Ledger(tmp_path/"b.db")
    plans = {r: plan(role=r, stage_krw="5001", input_ceiling=1050000,
                     input_usd=".25", output_usd=".75", multiplier="1.15") for r in ["writer", "search"]}
    with pytest.raises(BudgetStop, match="pilot cost"):
        execute_injected(case=case("CR02"), data=DATA, mode="isolated", role=None,
            plans=plans, transport=transport, ledger=ledger, api_key="never-log-key", out=tmp_path/"run.jsonl",
            structure_hash="frozen", approved=True, approval_ref="unit-test-only")
    assert transport.calls == ledger.status()["attempts"] == 0


def test_provider_tier_mismatch_keeps_reservation_and_stops(tmp_path):
    ledger = Ledger(tmp_path/"b.db")
    guard = GuardedPost(Transport(ok_data() | {"service_tier": "priority"}), ledger, plan(), [], approved=True)
    with pytest.raises(BudgetStop, match="tier"):
        send(guard)
    assert ledger.status()["stopped"] and ledger.status()["reserved_micro_krw"] > 0


def test_frozen_workbook_keeps_existing_stale_reference_guard(role_rows):
    from eval.clarifier.dependencies import frozen_dependencies
    from app.agents.agent3.orchestration import assert_workbook_current
    from app.tools.impact_workbook import ImpactWorkbookChanged
    deps = role_rows["CL-DEV-014"]["input"]["agent3"]
    output = SimpleNamespace(context=SimpleNamespace(project_id=deps["agent3_input"]["context"]["project_id"]),
        status="IMPACT_DRAFT_READY", meta=SimpleNamespace(debug={"impact_workbook": {
            "source": {"documentVersionId": "stale", "sha256": "0"*64}}}))
    with frozen_dependencies(deps, []), pytest.raises(ImpactWorkbookChanged):
        assert_workbook_current(output)


def test_live_pilot_requires_approval_before_creating_any_output(tmp_path):
    from eval.clarifier.live_pilot import execute_pilot
    transport = Transport(ok_data())
    with pytest.raises(BudgetStop, match="approval"):
        execute_pilot(transport=transport, ledger=Ledger(tmp_path/"b.db"), api_key="test", out=tmp_path/"run")
    assert transport.calls == 0 and not (tmp_path/"run").exists()


def test_provider_scope_does_not_allow_unrelated_socket_connections():
    import socket
    from eval.clarifier.dependencies import provider_only_network
    from eval.clarifier.run import FixtureUnavailable
    with provider_only_network(), socket.socket() as s, pytest.raises(FixtureUnavailable, match="outside"):
        s.connect(("127.0.0.1", 9))


def test_five_case_pilot_with_real_adapters_mock_http_and_durable_case_claims(tmp_path):
    from eval.clarifier.live_pilot import execute_pilot
    from eval.clarifier.pilot import PILOT_IDS
    from app.orchestration.clarifier import ClarifierDraft, ClarifierSearchPlan
    from app.orchestration.decision import DecisionResponse
    from app.agents.agent3 import draft
    class MockProvider(Transport):
        def post(self, url, **kw):
            self.calls += 1
            body = kw["json"]
            tool = body["text"]["format"]["name"]
            title = body["text"]["format"]["schema"]["title"]
            schema = {"DecisionResponse": DecisionResponse, "ClarifierDraft": ClarifierDraft,
                      "ClarifierSearchPlan": ClarifierSearchPlan}.get(title) or getattr(draft, title)
            parsed = ScriptedClient([]).complete_structured(system=body["instructions"], user=body["input"],
                                                            schema=schema, tool_name=tool).parsed
            data = ok_data() | {"status": "completed", "output": [{"content": [{"type": "output_text",
                "text": json.dumps(parsed.model_dump(mode="json", exclude_unset=True))}]}]}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
    transport, ledger = MockProvider(), Ledger(tmp_path/"b.db")
    result = execute_pilot(transport=transport, ledger=ledger, api_key="never-log-key", out=tmp_path/"run",
                           approved=True, approval_ref="unit-test-only")
    assert result["status"] == "completed" and result["executed_cases"] == PILOT_IDS
    assert transport.calls == result["paid_attempts"] == ledger.status()["attempts"]
    assert not ledger.status()["stopped"]
    assert all(r["upstream_model_calls"] == {"agent1": 0, "agent2": 0} for r in result["runs"])
    journals = list((tmp_path/"run").glob("*.attempts.jsonl"))
    assert len(journals) == 5
    assert sum(json.loads(l)["phase"] == "finished" for p in journals for l in p.read_text().splitlines()) == transport.calls
    assert all("never-log-key" not in p.read_text() for p in (tmp_path/"run").glob("*.json*"))
    before = transport.calls
    with pytest.raises(BudgetStop, match="claimed"):
        execute_pilot(transport=transport, ledger=ledger, api_key="test", out=tmp_path/"rerun",
                       approved=True, approval_ref="unit-test-only")
    assert transport.calls == before


def test_reservation_and_settlement_rates_can_differ_safely(tmp_path):
    p = plan(input_usd="2.00", output_usd="10.00", settle_input_usd="1.00", settle_output_usd="5.00", multiplier="1.15")
    ledger = Ledger(tmp_path / "b.db")
    trace = []
    guard = GuardedPost(Transport(ok_data() | {"model": MODELS["luna"]}), ledger, p, trace, approved=True)
    send(guard)
    assert trace[0]["reserved_micro_krw"] == p.reserve_cost(100000, 100)
    assert trace[0]["cost_micro_krw"] == p.settle_cost(100, 20)
    assert trace[0]["cost_micro_krw"] < p.cost(100, 20)
    assert ledger.status()["spent_micro_krw"] == p.settle_cost(100, 20)
    with pytest.raises(ValueError, match="settlement rate"):
        plan(input_usd="0.50", output_usd="1.00", settle_input_usd="1.00", settle_output_usd="1.00")


def test_phase1_runner_controls_search_and_blocks_upstream(tmp_path):
    from eval.clarifier.phase1 import execute_phase1
    from app.orchestration.clarifier import ClarifierDraft, ClarifierSearchPlan
    from app.orchestration.decision import DecisionResponse
    from app.agents.agent3 import draft
    class MockProvider(Transport):
        def post(self, url, **kw):
            self.calls += 1
            body = kw["json"]
            tool = body["text"]["format"]["name"]
            title = body["text"]["format"]["schema"]["title"]
            schema = {"DecisionResponse": DecisionResponse, "ClarifierDraft": ClarifierDraft,
                      "ClarifierSearchPlan": ClarifierSearchPlan}.get(title) or getattr(draft, title)
            parsed = ScriptedClient([]).complete_structured(system=body["instructions"], user=body["input"],
                                                            schema=schema, tool_name=tool).parsed
            data = ok_data() | {"model": body["model"], "status": "completed", "output": [{"content": [{"type": "output_text",
                "text": json.dumps(parsed.model_dump(mode="json", exclude_unset=True))}]}]}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
    transport, ledger = MockProvider(), Ledger(tmp_path / "b.db")
    res = execute_phase1(
        transport=transport, ledger=ledger, api_key="never-log-key", out=tmp_path / "p1",
        approved=True, approval_ref="unit-test-only", effort="medium",
        experiments=("agent3", "supervisor", "writer", "partial_replay"),
        models_by_exp={"agent3": ["luna", "terra"], "supervisor": ["luna", "sol"], "writer": ["luna", "terra"], "partial_replay": ["luna"]},
        case_ids=["CL-DEV-014", "CL-DEV-012"],
    )
    assert res["status"] == "completed"
    # Writer Terra must replay Search=Luna output (0 live search calls on Terra writer)
    terra_attempts = (tmp_path / "p1/writer/terra/CL-DEV-014.attempts.jsonl").read_text()
    assert '"role": "search"' not in terra_attempts
    assert not ledger.status()["stopped"] and ledger.status()["reserved_micro_krw"] == 0


def test_transient_429_records_diagnostics_retries_with_separate_reservations(tmp_path):
    import httpx
    ledger, trace, sleeps = Ledger(tmp_path / "b.db"), [], []
    class RateLimitThenOkTransport:
        single_attempt = True
        def __init__(self):
            self.calls = 0
        def post(self, url, **kw):
            self.calls += 1
            if self.calls <= 2:
                req = httpx.Request("POST", url)
                return httpx.Response(
                    429,
                    request=req,
                    headers={
                        "x-request-id": f"req-429-{self.calls}",
                        "retry-after": "1",
                        "x-ratelimit-remaining-requests": "0",
                        "x-ratelimit-reset-requests": "1s",
                    },
                    json={"error": {
                        "code": "rate_limit_exceeded",
                        "type": "requests",
                        "message": "Rate limit reached for gpt-6.1-terra",
                    }},
                )
            return SimpleNamespace(
                status_code=200,
                headers={"x-request-id": "req-ok-3", "x-ratelimit-remaining-requests": "50"},
                raise_for_status=lambda: None,
                json=lambda: ok_data(),
            )
    t = RateLimitThenOkTransport()
    guard = GuardedPost(
        t, ledger, plan(max_attempts=6), trace, approved=True,
        max_rate_limit_retries=3, backoff_base_sec=0.5, sleeper=sleeps.append,
    )
    resp = send(guard)
    assert resp.status_code == 200
    assert t.calls == 3 and len(trace) == 3
    assert len({r["attempt_id"] for r in trace}) == 3  # each retry has separate ledger reservation
    assert trace[0]["status"] == "rate_limited" and trace[0]["error_classification"] == "TRANSIENT_RATE_LIMIT"
    assert trace[0]["http_error"]["request_id"] == "req-429-1"
    assert trace[0]["http_error"]["error_code"] == "rate_limit_exceeded"
    assert trace[0]["http_error"]["ratelimit"]["x-ratelimit-remaining-requests"] == "0"
    assert trace[2]["status"] == "ok" and not guard.failed
    assert sleeps == [1.0, 1.0]
    assert ledger.status()["attempts"] == 3 and not ledger.status()["stopped"]
    assert "never-log-key" not in json.dumps(trace)


def test_quota_exhausted_429_does_not_retry_and_stops_ledger(tmp_path):
    import httpx
    ledger, trace, sleeps = Ledger(tmp_path / "b.db"), [], []
    class QuotaTransport:
        single_attempt = True
        def __init__(self):
            self.calls = 0
        def post(self, url, **kw):
            self.calls += 1
            return httpx.Response(
                429,
                request=httpx.Request("POST", url),
                headers={"x-request-id": "req-quota-1"},
                json={"error": {
                    "code": "insufficient_quota",
                    "type": "insufficient_quota",
                    "message": "You exceeded your current quota, please check your plan and billing details.",
                }},
            )
    t = QuotaTransport()
    guard = GuardedPost(
        t, ledger, plan(max_attempts=5), trace, approved=True,
        max_rate_limit_retries=4, backoff_base_sec=1.0, sleeper=sleeps.append,
    )
    with pytest.raises(BudgetStop, match="quota"):
        send(guard)
    assert t.calls == 1 and sleeps == []
    assert trace[0]["error_classification"] == "QUOTA_EXHAUSTED"
    assert ledger.status()["stopped"] and ledger.status()["spent_micro_krw"] == 0


def test_preserved_unknown_recovery_and_retry_keeps_original_files(tmp_path):
    from eval.clarifier.phase1 import execute_phase1, PHASE1_STAGE, EVAL_ENV_VERSION
    ledger = Ledger(tmp_path / "b.db")
    p1_dir = tmp_path / "p1"
    bad_transport = Transport(data=None, error=True)
    res1 = execute_phase1(
        transport=bad_transport, ledger=ledger, api_key="never-log-key", out=p1_dir,
        approved=True, approval_ref="test-err", experiments=("supervisor",),
        models_by_exp={"supervisor": ["luna"]}, case_ids=["CL-DEV-003"], pacer=False,
    )
    assert res1["stopped"] and ledger.status()["stopped"]
    orig_res = p1_dir / "supervisor/luna/CL-DEV-003.result.json"
    orig_att = p1_dir / "supervisor/luna/CL-DEV-003.attempts.jsonl"
    assert json.loads(orig_res.read_text())["status"] == "error"
    reserved_before = ledger.status()["reserved_micro_krw"]
    assert reserved_before > 0

    rec = ledger.approve_preserved_recovery(
        stage=PHASE1_STAGE, approval_ref="user-recovery-approval",
        reason="preserve uncertain reservation and continue",
    )
    assert len(rec["recovered_attempts"]) == 1
    assert not ledger.status()["stopped"]
    assert ledger.status()["preserved_unknown_micro_krw"] == reserved_before
    assert ledger.status()["reserved_micro_krw"] == reserved_before

    class SupervisorOkTransport(Transport):
        def post(self, url, **kw):
            self.calls += 1
            data = ok_data() | {"model": MODELS["luna"], "status": "completed", "output": [{"content": [{"type": "output_text",
                "text": json.dumps({"action": "draft_documents", "args": {"item_ids": ["CR-A-002-1"], "kind": "scope_response"}, "reason": "ok"})}]}]}
            return SimpleNamespace(status_code=200, headers={}, raise_for_status=lambda: None, json=lambda: data)

    ok_t = SupervisorOkTransport()
    res2 = execute_phase1(
        transport=ok_t, ledger=ledger, api_key="never-log-key", out=p1_dir,
        approved=True, approval_ref="user-recovery-approval", experiments=("supervisor",),
        models_by_exp={"supervisor": ["luna"]}, case_ids=["CL-DEV-003"],
        pacer=False, retry_error_cases=True, retry_reason="retry after recovery",
    )
    assert res2["status"] == "completed"
    # Original error files remain intact while retry files & history exist separately.
    assert json.loads(orig_res.read_text())["status"] == "error"
    assert orig_att.exists()
    retry_res = p1_dir / "supervisor/luna/CL-DEV-003.retry-1.result.json"
    assert retry_res.exists() and json.loads(retry_res.read_text())["status"] == "ok"
    assert json.loads(retry_res.read_text())["eval_env_version"] == EVAL_ENV_VERSION
    assert (p1_dir / "recovery-history.jsonl").exists()
    assert ledger.status()["preserved_unknown_micro_krw"] == reserved_before


def test_backend_bridge_eliminates_missing_calc_snapshot_for_graded_cards(role_rows, tmp_path):
    from eval.clarifier.dependencies import frozen_dependencies, configure_calc_cache, _BACKEND_BRIDGE
    if not _BACKEND_BRIDGE.is_available():
        pytest.skip("weave-backend compiled calculation bridge not present")
    configure_calc_cache(tmp_path / "calc-cache.json")
    from app.tools.calc_cost import calc_cost
    deps = deepcopy(role_rows["CL-DEV-012"]["input"]["agent3"])  # RC-TB-EVAL-v1 graded card
    events = []
    with frozen_dependencies(deps, events):
        totals = calc_cost(
            [{"role": "FE", "md": 0.5, "role_rate_id": "tb-fe-junior"}],
            deps["agent3_input"]["rate_card_id"],
            project_id=deps["agent3_input"]["context"]["project_id"],
        )
    assert totals.get("status") != "NEEDS_INPUT"
    assert totals["md"] == 0.5 and totals["price"] > 0 and totals["cost"] > 0
    assert any(e["tool"] in {"calculator_backend_bridge", "calculator_snapshot"} and e["status"] == "ok" for e in events)
    assert (tmp_path / "calc-cache.json").exists()


@pytest.mark.parametrize("variant", ["legacy", "policy_only", "improved"])
def test_phase2_offline_structures_cover_all_dev_cases_without_network(variant, tmp_path):
    """Runtime Gate path incl. thread_context evidence and quote-readiness documents; scripted, never scored."""
    from eval.clarifier.phase2 import offline
    result = offline(tmp_path, variant)
    assert result == {"passed": 20, "paid_calls": 0}
    saved = json.loads((tmp_path / f"offline-{variant}-smoke.json").read_text())
    assert not saved["quality_baseline"] and all(r["status"] == "ok" for r in saved["results"])


def test_gate_contract_failure_is_a_measured_model_output_failure(role_rows):
    """Missing gap decisions are scored as invalid output, never retried until a model happens to pass."""
    from eval.clarifier.phase2 import ModelOutputInvalid, frozen_gate_input, run_gate, structure
    class Incomplete:
        def complete_structured(self, **kw):
            return SimpleNamespace(parsed=kw["schema"].model_validate({"decisions": []}))
    env = next(r for r in role_rows.values() if r["input"]["coordination_input"]["candidate_gaps"])
    with structure("improved"):
        payload = frozen_gate_input(env)
        with pytest.raises(ModelOutputInvalid):
            run_gate(payload, Incomplete())

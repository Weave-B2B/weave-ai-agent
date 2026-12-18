"""Opt-in structural comparison. Shared ledger, immutable inputs, no A1/A2 clients.

Role selection uses Dev only. Blind cannot be opened until a model-lock artifact
exists. Gold is never included in a model request; human approvals stay pending.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from .budget import BudgetStop
from .clients import MODELS, RatePacer, build_client, digest
from .dataset import DATA, ROOT, load_cases, materialize, validate, sha256
from .dependencies import configure_calc_cache, no_network, provider_only_network
from .fixtures import run_agent3_effort
from .live_pilot import DurableTraces
from .phase1 import make_plan, _source_manifest, DEFAULT_PACING_SEC, latest_result_path
from .replay import run_partial_replay
from .role_fixtures import load_fixtures
from .run import ScriptedClient, _coordination, run_supervisor_role

VERSION = "clarifier-phase2/1"


class ModelOutputInvalid(ValueError):
    """A model answered but its output failed the role contract: a measured failure, not a retry trigger."""
DEV_STAGE = "phase2-dev-structure"
BLIND_STAGE = "phase2-blind-comparison"
ROLE_MODELS = {"agent3": ("luna", "terra"), "supervisor": ("luna", "terra", "sol"),
               "gate": ("luna", "terra", "sol"), "writer": ("luna", "terra")}


def source_manifest(data=DATA):
    data = Path(data)
    manifest = _source_manifest(data)
    files = {"weave-frontend": ["src/features/ai-workspace/api/workflow.ts",
        "src/features/ai-workspace/ai-task/WorkspaceQuestionCard.tsx", "src/features/ai-workspace/ai-task/AiTaskJudgmentScreen.tsx",
        "src/features/ai-workspace/ai-task/AiOrchestrationView.tsx", "src/features/ai-workspace/ai-task/WorkspaceImpactSidebar.tsx"],
        "weave-msa": ["change-service/src/main/java/com/weave/run/service/RunCoordinationService.java",
            "change-service/src/main/java/com/weave/run/service/RunCoordinationContract.java",
            "change-service/src/main/java/com/weave/run/controller/InternalRunCoordinationController.java"]}
    integration = {f"{repo}/{name}": sha256(ROOT.parent / repo / name) for repo, names in files.items() for name in names}
    manifest["ai_structure_hash"] = manifest["structure_hash"]
    manifest["integration_sources_sha256"] = integration
    manifest["structure_hash"] = digest({"ai": manifest["ai_structure_hash"], "integration": integration})
    return manifest


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n")


@contextmanager
def structure(name):
    from app.core.config import settings
    if name not in {"legacy", "policy_only", "improved"}:
        raise ValueError("unknown structure")
    with patch.object(settings, "clarification_policy_v2_enabled", name != "legacy"), patch.object(
            settings, "supervisor_clarification_gate_enabled", name == "improved"):
        yield


def frozen_gate_input(envelope):
    """Identical gaps + upstream evidence for every Gate candidate, without gold."""
    from app.orchestration.clarifier import merge_gaps, question_history
    from app.orchestration.clarification_gate import gate_payload
    from schema.schemas import InfoGap
    fixture = envelope["input"]
    inp = fixture["coordination_input"]
    deps = fixture["agent3"]
    item_text = {i["item_id"]: i["text"] for i in inp["items"]}
    history = question_history(_coordination(inp), item_text)
    context = {"message_text": inp["request"]["message_text"], "analysis_goal": inp["analysis_goal"],
        "items": inp["items"],
        "baselines": deps["baselines"], "scope": fixture["agent2_output"],
        "wbs": deps["workbook"], "schedule": deps["schedule"], "work_activity": deps["work_activity"],
        "rate_card": deps["rate_card"], "tool_snapshots": inp["tool_snapshots"]}
    sources = [{"ref": "request:message_text", "source": "request", "text": context["message_text"], "verified": True}]
    sources.extend({"ref": h["answer_ref"], "source": "answer", "text": h["answer"], "verified": True}
                   for h in history if h.get("answer_ref") and h.get("answer"))
    for assessment in fixture["agent2_output"]["assessments"]:
        sources.extend({"ref": f"{e['doc_id']}:{e['section_id']}", "source": "contract", "text": e["quote"], "verified": True}
                       for e in assessment["evidence"] if e.get("verified") is True)
    for snap in inp["tool_snapshots"]:
        if snap["status"] != "ok":
            continue
        for value in snap.get("results", []):
            if snap["tool"] == "search_docs":
                sources.append({"ref": f"{value['doc_id']}:{value['section_id']}", "source": "contract", "text": value["text"], "verified": True})
            elif snap["tool"] == "get_jira_issue":
                sources.append({"ref": value["key"], "source": "activity", "system": "jira",
                    "text": value["title"] + " · " + value["status"], "verified": True})
    gaps = merge_gaps([InfoGap.model_validate(g) for g in inp["candidate_gaps"]])
    return gate_payload(gaps, context=context, history=history, sources=sources, item_text=item_text)


def run_gate(payload, client):
    from app.orchestration.clarifier import merge_gaps
    from app.orchestration.clarification_gate import ClarificationGate, apply_policy
    from schema.schemas import InfoGap
    # Use original typed gaps: protection must be identical to runtime policy.
    gaps = [InfoGap(gap_id=g["gap_id"], stage=g["stage"], item_ids=g["item_ids"], slot=g["slot"],
        missing=g["missing"], impact=g["impact"], target=g["target"], blocking=g["proposed_blocking"]) for g in payload["gaps"]]
    gate = ClarificationGate(client)
    try:
        decisions = gate.decide(payload)
    except ValueError as exc:
        raise ModelOutputInvalid(str(exc)) from exc
    prior = _coordination({"history": [], "candidate_gaps": []})
    # Prior unknown answers are passed explicitly; never treat them as evidence.
    from app.orchestration.run_coordination import PMQuestion
    for h in payload["previous_answers"]:
        prior.questions.append(PMQuestion(question_id=h["question_id"], field=h["slot"], slot=h["slot"],
            item_ids=h["item_ids"], text=h["question"], status=h["status"], answer=h["answer"], disposition=h["disposition"]))
    from app.orchestration.clarification_gate import matching_question
    merged = merge_gaps(gaps)
    applied = {g.key: apply_policy(decisions[g.key], g, sources=payload["sources"], prior=matching_question(prior, g),
        all_item_ids=[i["item_id"] for i in payload["context"]["items"]]) for g in merged}
    from app.orchestration.clarification_gate import order_merges
    ordered = order_merges(merged, applied)
    return {"decisions": [applied[g.key].model_dump(mode="json") for g in ordered],
            "ignored_extra_gap_ids": getattr(gate, "ignored_gap_ids", [])}


def fixed_writer_input(gate_input, gate_output):
    from app.orchestration.clarifier import merge_gaps
    from app.orchestration.clarification_gate import ClarificationDecision, writer_payload
    from schema.schemas import InfoGap
    decisions = {d["gap_id"]: ClarificationDecision.model_validate(d) for d in gate_output["decisions"]
                 if d["action"] == "ASK" and not d.get("same_as")}
    gaps = [InfoGap(gap_id=g["gap_id"], stage=g["stage"], item_ids=g["item_ids"], slot=g["slot"],
        missing=g["missing"], impact=g["impact"], target=g["target"], suggested_options=g["suggested_options"],
        blocking=g["proposed_blocking"]) for g in gate_input["gaps"] if g["gap_id"] in decisions]
    request = writer_payload(merge_gaps(gaps), decisions, gate_input["sources"],
                             {i["item_id"]: i["text"] for i in gate_input["context"]["items"]})
    return {"request": request, "decisions": [d.model_dump(mode="json") for d in decisions.values()],
            "typed_gaps": [g.model_dump(mode="json") for g in gaps]}


def run_writer(payload, client):
    from app.orchestration.clarification_gate import WRITER_SYSTEM, ConfirmedQuestions, ClarificationDecision, validated_question
    from app.orchestration.clarifier import merge_gaps
    from schema.schemas import InfoGap
    request = payload.get("request", payload)
    if not request["confirmed_ask"]:
        return {"questions": [], "not_applicable": "no fixed ASK candidates; no provider call"}
    result = client.complete_structured(system=WRITER_SYSTEM, user=json.dumps(request, ensure_ascii=False),
        schema=ConfirmedQuestions, tool_name="write_confirmed_questions")
    value = result.parsed.model_dump(mode="json")
    expected = {g["gap_id"] for g in request["confirmed_ask"]}
    actual = [g["gap_id"] for g in value["questions"]]
    if len(actual) != len(set(actual)) or set(actual) != expected:
        raise ModelOutputInvalid("Writer changed confirmed ASK scope")
    drafts = {d.gap_id: d for d in result.parsed.questions}
    decisions = {d["gap_id"]: ClarificationDecision.model_validate(d) for d in payload["decisions"]}
    final = []
    for gap in merge_gaps([InfoGap.model_validate(g) for g in payload["typed_gaps"]]):
        confirmed = next(g for g in request['confirmed_ask'] if g['gap_id'] == gap.key)
        item_text = dict(zip(gap.item_ids, confirmed['items']))
        text, choices, evidence, issue = validated_question(drafts[gap.key], gap, decisions[gap.key], request["sources"], item_text)
        final.append({"gap_id": gap.key, "question": text, "choices": choices,
            "choice_evidence": {k: [e.model_dump(mode="json") for e in v] for k, v in evidence.items()}, "validation": issue})
    return {"questions": final, "raw_questions": value["questions"]}


def offline(out, variant="improved", data=DATA):
    """Connectivity only; scripted responses are never reported as model quality."""
    out, data = Path(out), Path(data)
    if data == DATA:
        validate(DATA)
    configure_calc_cache(out / "backend-calc-cache.json")
    results = []
    for env in load_fixtures(data / "roles"):
        calls = []
        client = ScriptedClient(calls)
        with structure(variant), no_network():
            payload = frozen_gate_input(env)
            gate = run_gate(payload, client)
            run_writer(fixed_writer_input(payload, gate), client)
            roles = ("agent3", "supervisor", "search", "writer") + (("gate",) if variant == "improved" else ())
            replay = run_partial_replay(env, {r: client for r in roles}, complete_question_stage=True)
        results.append({"case_id": env["case_id"], "status": "ok", "input_hash": env["input_hash"],
            "gate_input_hash": digest(payload), "replay": replay, "scripted_calls": len(calls)})
    write_json(out / f"offline-{variant}{'' if data == DATA else '-' + data.name}-smoke.json", {"variant": variant, "passed": len(results), "paid_calls": 0, "quality_baseline": False, "results": results})
    return {"passed": len(results), "paid_calls": 0}


class Evaluation:
    def __init__(self, *, out, ledger, transport, api_key, approval_ref, data=DATA,
                 recovery_results=None, recovery_reason=None, experiment_namespace=""):
        if not api_key or not approval_ref or ledger.status()["stopped"]:
            raise BudgetStop("authorized healthy shared ledger and injected key required")
        if ledger.status()["cap_micro_krw"] != 50_000_000_000:
            raise BudgetStop("wrong total budget")
        self.out, self.ledger, self.transport, self.api_key = Path(out), ledger, transport, api_key
        self.approval_ref, self.data = approval_ref, Path(data)
        self.recovery_results, self.recovery_reason = recovery_results or {}, recovery_reason
        self.experiment_namespace = experiment_namespace
        self.pacer = RatePacer(DEFAULT_PACING_SEC)
        self.sources = source_manifest(self.data)
        self.out.mkdir(parents=True, exist_ok=True)
        manifest = self.out / "execution-manifest.json"
        if manifest.exists():
            if json.loads(manifest.read_text())["structure_hash"] != self.sources["structure_hash"]:
                raise BudgetStop("source drift: start a new versioned evaluation directory")
            if json.loads(manifest.read_text()).get("experiment_namespace", "") != experiment_namespace:
                raise BudgetStop("experiment namespace changed")
        else:
            write_json(manifest, {"version": VERSION, "created_at": datetime.now(timezone.utc).isoformat(),
                "approval_ref": approval_ref, **self.sources, "ledger": ledger.status(), "formal_scoring": False,
                "upstream_model_calls": {"agent1": 0, "agent2": 0}, "service_tier": "default", "experiment_namespace": experiment_namespace})
        configure_calc_cache(self.out / "backend-calc-cache.json")

    def unit(self, *, name, env, role_models, execute, input_value, structure_name="improved", effort="medium", stage=DEV_STAGE):
        path = self.out / name / f"{env['case_id']}.result.json"
        previous = None
        expected = {"input_hash": digest(input_value), "structure": structure_name, "effort": effort, "role_models": role_models}
        latest = latest_result_path(path.parent, env["case_id"])
        if latest:
            saved = json.loads(latest.read_text())
            if any(saved.get(k) != v for k, v in expected.items()):
                raise BudgetStop(f"saved unit is incompatible: {latest}")
            if saved["status"] in {"ok", "model_output_invalid"}:
                return saved
            previous = latest
        path.parent.mkdir(parents=True, exist_ok=True)
        key = f"{self.experiment_namespace}{name}:{env['case_id']}"
        previous = previous or self.recovery_results.get(key)
        if previous:
            previous = Path(previous)
            saved = json.loads(previous.read_text())
            if not self.recovery_reason or saved.get("status") != "error" or any(saved.get(k) != v for k, v in expected.items()):
                raise BudgetStop("retry requires compatible failed artifact and explicit recovery reason")
            retry = self.ledger.claim_case_retry(stage=stage, case_id=key, execution_id=str(self.out), approval_ref=self.approval_ref,
                previous_result_path=previous, reason=self.recovery_reason)
            path = path.parent / f"{env['case_id']}.retry-{retry}.result.json"
        else:
            self.ledger.claim_case(stage=stage, case_id=key, execution_id=str(self.out))
        row = {"case_id": env["case_id"], "name": name, **expected, "formal_scoring": False,
            "structure_hash": self.sources["structure_hash"], "upstream_model_calls": {"agent1": 0, "agent2": 0},
            "previous_failed_result": str(previous) if previous else None, "recovery_reason": self.recovery_reason if previous else None}
        write_json(path.with_suffix(".started.json"), row)
        trace = DurableTraces(path.with_suffix(".attempts.jsonl"))
        clients, guards = {}, []
        for role, model in role_models.items():
            plan = make_plan(role=role, model=model, effort=effort, stage=stage,
                             stage_krw="15000" if stage == DEV_STAGE else "25000", max_attempts=3000)
            clients[role], guard = build_client(transport=self.transport, ledger=self.ledger, plan=plan,
                api_key=self.api_key, approved=True, traces=trace, pacer=self.pacer,
                max_rate_limit_retries=2, backoff_base_sec=3, max_backoff_sec=15)
            guards.append(guard)
        started = perf_counter()
        try:
            with structure(structure_name), provider_only_network():
                row["output"] = execute(clients)
            if any(g.failed for g in guards) or self.ledger.status()["stopped"]:
                raise BudgetStop("failed provider attempt; fallback cannot be scored")
            row["status"] = "ok"
        except Exception as exc:
            from app.orchestration.decision import InvalidDecision
            if isinstance(exc, (InvalidDecision, ModelOutputInvalid)) and not any(g.failed for g in guards) and not self.ledger.status()["stopped"]:
                # A rejected model choice is a measured failure, not permission
                # to retry the whole dataset until the model happens to pass.
                row.update(status="model_output_invalid", error_type=type(exc).__name__, error=str(exc))
            else:
                row.update(status="error", error_type=type(exc).__name__, error=str(exc))
                raise
        finally:
            row.update(trace=list(trace), latency_ms=round((perf_counter()-started)*1000), ledger=self.ledger.status())
            write_json(path, row)
        return row

    def dev(self, experiments=None, *, data=DATA, expected_count=20):
        data = Path(data)
        if (data / "cases.jsonl").exists() and (data / "snapshots/inputs.jsonl").exists():
            validate(data)
        fixtures = load_fixtures(data / "roles")
        if expected_count is not None and len(fixtures) != expected_count:
            raise BudgetStop("Dev20 required")
        count = 0
        for role, models in ROLE_MODELS.items():
            if experiments and role not in experiments:
                continue
            for model in models:
                for env in fixtures:
                    if role == "agent3":
                        value = env["input"]["agent3"]
                        fn = lambda cs, v=value: run_agent3_effort(v, cs["agent3"], approved_provider=True)
                    elif role == "supervisor":
                        value = env["input"]["supervisor"]
                        fn = lambda cs, v=value: run_supervisor_role(v, cs["supervisor"])
                    elif role == "gate":
                        value = frozen_gate_input(env)
                        fn = lambda cs, v=value: run_gate(v, cs["gate"])
                    else:
                        gate_path = self.out / "gate/luna" / f"{env['case_id']}.result.json"
                        if not gate_path.exists():
                            raise BudgetStop("freeze Gate=Luna ASK inputs before comparing Writers")
                        gate_row = json.loads(gate_path.read_text())
                        if gate_row["status"] == "model_output_invalid":
                            # No fixed ASK set exists; record N/A with zero calls instead of inventing one.
                            value = {"not_applicable": "gate/luna output invalid", "gate_result": str(gate_path)}
                            fn = lambda cs: {"questions": [], "not_applicable": "gate/luna output invalid; no provider call"}
                            self.unit(name=f"{role}/{model}", env=env, role_models={role: model}, execute=fn, input_value=value)
                            count += 1
                            continue
                        if gate_row["status"] != "ok":
                            raise BudgetStop("failed Gate cannot provide writer fixtures")
                        value = fixed_writer_input(frozen_gate_input(env), gate_row["output"])
                        fn = lambda cs, v=value: run_writer(v, cs["writer"])
                    fixture_path = self.out / "fixed-inputs" / role / f"{env['case_id']}.json"
                    if fixture_path.exists() and json.loads(fixture_path.read_text()) != value:
                        raise BudgetStop("fixed role input changed")
                    write_json(fixture_path, value)
                    self.unit(name=f"{role}/{model}", env=env, role_models={role: model}, execute=fn, input_value=value)
                    count += 1
        summary = {"role_units": count, "ledger": self.ledger.status(), "formal_scoring": False}
        write_json(self.out / "dev-progress.json", summary)
        return summary

    def replay(self, *, data=DATA, cells, repeats=1, blind=False, effort=None):
        data = Path(data)
        if blind and not (self.out / "model-lock.json").exists():
            raise BudgetStop("model lock must precede blind exposure")
        fixtures = load_fixtures(data / "roles")
        cases = load_cases(data / "cases.jsonl")
        if blind and (len(fixtures) != 40 or any(c["split"] != "blind" for c in cases)):
            raise BudgetStop("frozen Blind40 required")
        reused = {}
        seen = {}
        for cell, config in cells.items():
            signature = digest(config)
            if signature in seen:
                reused[cell] = seen[signature]
                continue
            seen[signature] = cell
            roles = dict(config["models"])
            if config["structure"] != "improved":
                roles.pop("gate", None)
            for repeat in range(1, repeats+1):
                for env in fixtures:
                    self.unit(name=f"{'blind' if blind else 'dev-replay'}/{cell}/repeat-{repeat}", env=env,
                        role_models=roles, execute=lambda cs, e=env: run_partial_replay(e, cs, approved_provider=True, complete_question_stage=True),
                        input_value=env["input"], structure_name=config["structure"], effort=effort,
                        stage=BLIND_STAGE if blind else DEV_STAGE)
        write_json(self.out / ("blind-cells.json" if blind else "dev-replay-cells.json"),
                   {"cells": cells, "identical_cells_reused": reused, "repeats": repeats, "effort": effort, "formal_scoring": False})
        return {"cells": list(cells), "reused": reused, "ledger": self.ledger.status()}

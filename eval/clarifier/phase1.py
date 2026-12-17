"""Phase 1 model comparison & 20-case baseline runner (dev split only).

Supports:
- Agent 3 standalone (Luna vs Terra)
- Supervisor standalone (Luna vs Terra vs Sol)
- Legacy Question Writer isolated (Luna vs Terra, Search=Luna controlled)
- Partial replay baseline (Luna, default effort, dev 20 cases)

Enforces explicit approval, shared SQLite budget ledger, reservation vs
settlement rate separation, no-retry/no-redirect single-attempt transport,
provider-only network fence, and immutable durable JSONL/JSON trace records.
Never touches blind data or modifies production code/prompts.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from time import perf_counter

from .budget import BudgetStop
from .clients import (
    AttemptPlan,
    MODELS,
    RatePacer,
    SavedResponseTransport,
    SingleAttemptTransport,
    build_client,
    digest,
)
from .dataset import DATA, ROOT, load_cases, materialize, sha256, validate
from .dependencies import configure_calc_cache, provider_only_network
from .fixtures import run_agent3_effort
from .live_pilot import DurableTraces
from .replay import run_partial_replay
from .role_fixtures import load_fixtures
from .run import run_isolated, run_supervisor_role

EVAL_ENV_VERSION = "v0.1.3-calc-bridge"
PREVIOUS_EVAL_ENV_VERSION = "v0.1.2-snapshot-only"
DEFAULT_PACING_SEC = {"luna": 0.25, "terra": 2.5, "sol": 2.0}

# Verified Standard API rates (USD per 1M tokens, checked 2026-12-16) and
# conservative reservation rates (long-context/cache-write safety bound).
MODEL_RATES = {
    "luna": {
        "input_ceiling": 1_050_000,
        "reserve_input_usd": "0.25",
        "reserve_output_usd": "1.00",
        "settle_input_usd": "0.10",
        "settle_output_usd": "0.50",
    },
    "terra": {
        "input_ceiling": 1_050_000,
        "reserve_input_usd": "2.00",
        "reserve_output_usd": "10.00",
        "settle_input_usd": "1.00",
        "settle_output_usd": "5.00",
    },
    "sol": {
        "input_ceiling": 1_050_000,
        "reserve_input_usd": "4.00",
        "reserve_output_usd": "20.00",
        "settle_input_usd": "2.00",
        "settle_output_usd": "10.00",
    },
}

OUTPUT_CAPS = {"agent1": 4096, "agent2": 4096, "agent3": 12000, "supervisor": 4096, "search": 4096, "writer": 4096, "gate": 8192}
PHASE1_STAGE = "phase1-model-comparison"
PHASE1_STAGE_KRW = "15000"
PHASE1_MAX_ATTEMPTS = 400


def make_plan(*, role, model, effort, stage=PHASE1_STAGE, stage_krw=PHASE1_STAGE_KRW, max_attempts=PHASE1_MAX_ATTEMPTS, allow_upstream=False):
    r = MODEL_RATES[model]
    return AttemptPlan(
        stage=stage,
        role=role,
        model=model,
        stage_krw=stage_krw,
        max_attempts=max_attempts,
        input_ceiling=r["input_ceiling"],
        output_ceiling=OUTPUT_CAPS[role],
        input_usd=r["reserve_input_usd"],
        output_usd=r["reserve_output_usd"],
        settle_input_usd=r["settle_input_usd"],
        settle_output_usd=r["settle_output_usd"],
        fx="1500",
        multiplier="1.15",
        effort=effort,
        allow_upstream=allow_upstream,
    )


class ControlledSearchClient:
    """Replays recorded Search=Luna plans so Writer models receive identical candidates."""
    def __init__(self, recorded_plans):
        self.recorded = list(recorded_plans)
        self.idx = 0
        self.max_tokens = 4096

    def complete_structured(self, **kw):
        from app.llm.base import LlmResult, Usage
        if kw.get("tool_name") != "plan_evidence_search":
            raise BudgetStop("controlled search only handles plan_evidence_search")
        if self.idx >= len(self.recorded):
            raise BudgetStop("missing recorded Search=Luna output for controlled comparison")
        raw = self.recorded[self.idx]
        self.idx += 1
        return LlmResult(
            parsed=kw["schema"].model_validate(raw),
            usage=Usage(),
            latency_ms=0,
            provider="controlled_luna_replay",
            model_id=MODELS["luna"],
            retried=False,
        )


def _retry_index(path: Path) -> int:
    m = re.search(r"\.retry-(\d+)\.", path.name)
    return int(m.group(1)) if m else 0


def latest_result_path(model_dir: Path, cid: str) -> Path | None:
    retries = sorted(model_dir.glob(f"{cid}.retry-*.result.json"), key=_retry_index)
    if retries:
        return retries[-1]
    base = model_dir / f"{cid}.result.json"
    return base if base.exists() else None


def latest_attempts_path(model_dir: Path, cid: str) -> Path:
    retries = sorted(model_dir.glob(f"{cid}.retry-*.attempts.jsonl"), key=_retry_index)
    if retries:
        return retries[-1]
    return model_dir / f"{cid}.attempts.jsonl"


def _extract_search_outputs(attempts_path: Path) -> list[dict]:
    if not attempts_path.exists():
        return []
    outputs = []
    for line in attempts_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("phase") == "finished" and row.get("role") == "search" and row.get("status") == "ok":
            resp = row.get("response") or {}
            text = ""
            for out_item in resp.get("output") or []:
                for content in out_item.get("content") or []:
                    if content.get("type") == "output_text" and content.get("text"):
                        text = content["text"]
            if text:
                outputs.append(json.loads(text))
    return outputs


def _source_manifest(data: Path):
    data = Path(data)
    source_paths = sorted(
        {p for base in (ROOT / "app", ROOT / "schema", ROOT / "eval/clarifier") for p in base.rglob("*.py")}
        | {ROOT / "requirements.txt"}
    )
    sources = {str(p.relative_to(ROOT)): sha256(p) for p in source_paths}
    role_manifest = data / "roles/manifest.json"
    dataset_manifest = data / "manifest.json"
    return {
        "structure_hash": digest(sources),
        "source_files_sha256": sources,
        "dataset_manifest_sha256": sha256(dataset_manifest) if dataset_manifest.exists() else None,
        "role_manifest_sha256": sha256(role_manifest) if role_manifest.exists() else None,
    }


def _build_saved_replay_client(*, model_key: str, role: str, effort, attempts_path: Path):
    from app.llm.openai_responses import OpenAIResponsesLlm
    from .clients import TOOL_ROLES
    rows = [json.loads(line) for line in attempts_path.read_text(encoding="utf-8").splitlines() if line.strip()] if attempts_path.exists() else []
    finished = [r for r in rows if r.get("phase") == "finished"]
    saved_transport = SavedResponseTransport(finished)

    class SavedReplayTransport:
        def post(self, url, *, headers=None, json=None):
            body = dict(json)
            body["service_tier"] = "default"
            if effort is not None:
                body["reasoning"] = {"effort": effort}
            return saved_transport.post(url, headers=headers, json=body)

    class ReplayBoundClient(OpenAIResponsesLlm):
        def complete_structured(self, **kwargs):
            if TOOL_ROLES.get(kwargs.get("tool_name")) != role:
                raise BudgetStop("tool does not belong to approved role during saved replay")
            return super().complete_structured(**kwargs)

    return ReplayBoundClient(
        model_id=MODELS[model_key],
        api_key="saved-replay-no-network",
        client=SavedReplayTransport(),
        max_tokens=OUTPUT_CAPS[role],
    )


def reprocess_agent3_saved_results(*, out, data=DATA, models=("luna", "terra")):
    """Re-run Agent 3 calculation & post-processing using saved LLM JSON without paid API calls."""
    out = Path(out)
    configure_calc_cache(out / "backend-calc-cache.json")
    fixtures = {r["case_id"]: r for r in load_fixtures(data / "roles")}
    cases = {c["case_id"]: c for c in load_cases(data / "cases.jsonl")}
    history_path = out / "reprocessing-history.jsonl"
    reprocessed = []
    for model in models:
        model_dir = out / "agent3" / model
        if not model_dir.exists():
            continue
        for cid in sorted(cases):
            res_path = latest_result_path(model_dir, cid)
            if res_path is None:
                continue
            row = json.loads(res_path.read_text(encoding="utf-8"))
            if row.get("status") != "ok":
                continue
            if row.get("eval_env_version") == EVAL_ENV_VERSION:
                continue
            att_path = latest_attempts_path(model_dir, cid)
            prev_ver = row.get("eval_env_version") or PREVIOUS_EVAL_ENV_VERSION
            stem = res_path.name[:-len(".result.json")]
            backup_path = model_dir / f"{stem}.pre-{prev_ver}.result.json"
            if not backup_path.exists():
                backup_path.write_text(res_path.read_text(encoding="utf-8"), encoding="utf-8")
            client = _build_saved_replay_client(
                model_key=model,
                role="agent3",
                effort=row.get("effort"),
                attempts_path=att_path,
            )
            env = fixtures[cid]
            new_output = run_agent3_effort(env["input"]["agent3"], client, approved_provider=False)
            updated = dict(row)
            updated["output"] = new_output
            updated["eval_env_version"] = EVAL_ENV_VERSION
            updated["previous_eval_env_version"] = prev_ver
            updated["reprocessed_from_saved_response"] = True
            updated["reprocessed_at"] = datetime.now(timezone.utc).isoformat()
            updated["pre_reprocess_backup"] = backup_path.name
            res_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            event = {
                "timestamp": updated["reprocessed_at"],
                "experiment": "agent3",
                "model_key": model,
                "case_id": cid,
                "result_file": res_path.name,
                "backup_file": backup_path.name,
                "previous_eval_env_version": prev_ver,
                "eval_env_version": EVAL_ENV_VERSION,
                "paid_calls": 0,
            }
            with history_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
            reprocessed.append(event)
    return {"reprocessed_count": len(reprocessed), "eval_env_version": EVAL_ENV_VERSION, "events": reprocessed}


def execute_phase1(
    *,
    transport,
    ledger,
    api_key,
    out,
    approved=False,
    approval_ref=None,
    data=DATA,
    effort="medium",
    experiments=("agent3", "supervisor", "writer", "partial_replay"),
    models_by_exp=None,
    case_ids=None,
    pacer=None,
    max_rate_limit_retries=4,
    backoff_base_sec=5.0,
    max_backoff_sec=65.0,
    retry_error_cases=False,
    retry_reason=None,
):
    """Run Phase 1 experiments serially and durably on the dev dataset only."""
    if approved is not True or not approval_ref or not api_key:
        raise BudgetStop("explicit phase1 approval and injected credentials required")
    status = ledger.status()
    if status["cap_micro_krw"] != 50_000_000_000 or status["stopped"]:
        raise BudgetStop("shared 50,000 KRW ledger must be healthy")

    dataset_report = validate(data)
    cases = load_cases(data / "cases.jsonl")
    if any(c["split"] != "dev" for c in cases):
        raise BudgetStop("phase1 runner only accepts dev split")
    fixtures = {r["case_id"]: r for r in load_fixtures(data / "roles")}
    if case_ids is not None:
        wanted = set(case_ids)
        cases = [c for c in cases if c["case_id"] in wanted]
    selected_ids = [c["case_id"] for c in cases]

    default_models = {
        "agent3": ["luna", "terra"],
        "supervisor": ["luna", "terra", "sol"],
        "writer": ["luna", "terra"],
        "partial_replay": ["luna"],
    }
    models_map = {**default_models, **(models_by_exp or {})}

    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    configure_calc_cache(out / "backend-calc-cache.json")
    if pacer is None and isinstance(transport, SingleAttemptTransport):
        pacer = RatePacer(DEFAULT_PACING_SEC)
    elif pacer is False:
        pacer = None

    manifest_path = out / "manifest.json"
    if not manifest_path.exists():
        manifest = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "approval_ref": approval_ref,
            "stage": PHASE1_STAGE,
            "stage_cap_krw": PHASE1_STAGE_KRW,
            "max_attempts": PHASE1_MAX_ATTEMPTS,
            "eval_env_version": EVAL_ENV_VERSION,
            "controlled_effort": effort,
            "partial_replay_effort": None,
            "experiments": list(experiments),
            "models_by_experiment": {e: [MODELS[m] for m in models_map[e]] for e in experiments},
            "cases": selected_ids,
            "dataset": dataset_report,
            **_source_manifest(data),
            "gold_human_approval": False,
            "formal_scoring": False,
            "upstream_model_calls": {"agent1": 0, "agent2": 0},
            "ledger_path": str(ledger.path.resolve()),
            "initial_ledger": status,
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    recovery_log_path = out / "recovery-history.jsonl"
    summary = {"experiments": {}, "stopped": False, "eval_env_version": EVAL_ENV_VERSION}
    for exp in experiments:
        exp_dir = out / exp
        exp_dir.mkdir(parents=True, exist_ok=True)
        summary["experiments"][exp] = {}
        for model in models_map[exp]:
            model_dir = exp_dir / model
            model_dir.mkdir(parents=True, exist_ok=True)
            runs = []
            for case in cases:
                cid = case["case_id"]
                latest_path = latest_result_path(model_dir, cid)
                retry_no = None
                prev_error_path = None
                if latest_path is not None:
                    existing = json.loads(latest_path.read_text(encoding="utf-8"))
                    if existing.get("status") == "ok":
                        runs.append(existing)
                        continue
                    if not retry_error_cases:
                        raise BudgetStop(f"prior error result requires explicit recovery approval: {latest_path}")
                    prev_error_path = latest_path
                claim_key = f"{exp}:{model}:{cid}"
                if prev_error_path is not None:
                    retry_no = ledger.claim_case_retry(
                        stage=PHASE1_STAGE,
                        case_id=claim_key,
                        execution_id=str(model_dir),
                        approval_ref=approval_ref,
                        previous_result_path=prev_error_path,
                        reason=retry_reason or f"recovering failed case {prev_error_path.name}",
                    )
                    prefix = f"{cid}.retry-{retry_no}"
                else:
                    ledger.claim_case(stage=PHASE1_STAGE, case_id=claim_key, execution_id=str(model_dir))
                    prefix = cid
                result_file = model_dir / f"{prefix}.result.json"
                env = fixtures[cid]
                trace = DurableTraces(model_dir / f"{prefix}.attempts.jsonl")
                exp_effort = None if exp == "partial_replay" else effort
                row = {
                    "experiment": exp,
                    "model_key": model,
                    "model_id": MODELS[model],
                    "effort": exp_effort,
                    "case_id": cid,
                    "retry_no": retry_no,
                    "previous_result_file": prev_error_path.name if prev_error_path else None,
                    "eval_env_version": EVAL_ENV_VERSION,
                    "origin": "guarded_provider",
                    "formal_scoring": False,
                    "upstream_model_calls": {"agent1": 0, "agent2": 0},
                    "input_hash": env["input_hash"],
                }
                (model_dir / f"{prefix}.started.json").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
                started = perf_counter()
                guards = []
                client_kw = dict(
                    pacer=pacer,
                    max_rate_limit_retries=max_rate_limit_retries,
                    backoff_base_sec=backoff_base_sec,
                    max_backoff_sec=max_backoff_sec,
                )
                try:
                    if exp == "agent3":
                        p = make_plan(role="agent3", model=model, effort=exp_effort)
                        client, g = build_client(transport=transport, ledger=ledger, plan=p, traces=trace, api_key=api_key, approved=True, **client_kw)
                        guards.append(g)
                        row["output"] = run_agent3_effort(env["input"]["agent3"], client, approved_provider=True)
                    elif exp == "supervisor":
                        p = make_plan(role="supervisor", model=model, effort=exp_effort)
                        client, g = build_client(transport=transport, ledger=ledger, plan=p, traces=trace, api_key=api_key, approved=True, **client_kw)
                        guards.append(g)
                        with provider_only_network():
                            row["output"] = run_supervisor_role(env["input"]["supervisor"], client)
                    elif exp == "writer":
                        pw = make_plan(role="writer", model=model, effort=exp_effort)
                        writer_client, gw = build_client(transport=transport, ledger=ledger, plan=pw, traces=trace, api_key=api_key, approved=True, **client_kw)
                        guards.append(gw)
                        if model == "luna":
                            ps = make_plan(role="search", model="luna", effort=exp_effort)
                            search_client, gs = build_client(transport=transport, ledger=ledger, plan=ps, traces=trace, api_key=api_key, approved=True, **client_kw)
                            guards.append(gs)
                        else:
                            luna_attempts = latest_attempts_path(out / "writer" / "luna", cid)
                            recorded_searches = _extract_search_outputs(luna_attempts)
                            if not recorded_searches and any(
                                g.get("blocking", True) for g in materialize(case, data)["candidate_gaps"]
                            ):
                                # Fall back to live Search=Luna if Luna writer wasn't run beforehand.
                                ps = make_plan(role="search", model="luna", effort=exp_effort)
                                search_client, gs = build_client(transport=transport, ledger=ledger, plan=ps, traces=trace, api_key=api_key, approved=True, **client_kw)
                                guards.append(gs)
                            else:
                                search_client = ControlledSearchClient(recorded_searches)
                        inp = materialize(case, data)
                        with provider_only_network():
                            row["output"] = run_isolated(inp, {"search": search_client, "writer": writer_client}, draft_mode=True)
                    elif exp == "partial_replay":
                        clients = {}
                        for role in ("agent3", "supervisor", "search", "writer"):
                            p = make_plan(role=role, model=model, effort=None)
                            c, g = build_client(transport=transport, ledger=ledger, plan=p, traces=trace, api_key=api_key, approved=True, **client_kw)
                            clients[role] = c
                            guards.append(g)
                        row["output"] = run_partial_replay(env, clients, approved_provider=True)
                    else:
                        raise ValueError(f"unsupported experiment: {exp}")
                    if any(g.failed for g in guards) or ledger.status()["stopped"]:
                        raise BudgetStop("provider/budget failure; fallback is diagnostic only")
                    row["status"] = "ok"
                except Exception as exc:
                    row.update(status="error", error_type=type(exc).__name__, error=str(exc))
                    summary["stopped"] = True
                finally:
                    row.update(
                        trace=list(trace),
                        ledger=ledger.status(),
                        latency_ms=round((perf_counter() - started) * 1000),
                    )
                    result_file.write_text(json.dumps(row, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    if retry_no is not None:
                        rec_event = {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "experiment": exp,
                            "model_key": model,
                            "case_id": cid,
                            "retry_no": retry_no,
                            "previous_result_file": prev_error_path.name,
                            "new_result_file": result_file.name,
                            "status": row["status"],
                            "approval_ref": approval_ref,
                            "reason": retry_reason,
                            "eval_env_version": EVAL_ENV_VERSION,
                        }
                        with recovery_log_path.open("a", encoding="utf-8") as f:
                            f.write(json.dumps(rec_event, ensure_ascii=False) + "\n")
                    runs.append(row)
                if row["status"] != "ok":
                    summary["experiments"][exp][model] = {"completed": len(runs), "status": "stopped"}
                    (out / "phase1-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    return summary
            summary["experiments"][exp][model] = {
                "completed": len(runs),
                "ok": sum(1 for r in runs if r["status"] == "ok"),
                "paid_attempts": sum(len(r["trace"]) for r in runs),
            }
    summary["ledger"] = ledger.status()
    summary["status"] = "completed"
    (out / "phase1-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary

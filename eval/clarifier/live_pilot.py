"""Explicitly authorized initial five-case pilot; no CLI or credential discovery.

The operator injects a key and a shared persistent ledger. This module never
constructs A1/A2 models or changes production files. Review-needed gold stays so.
"""
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from time import perf_counter

from .budget import BudgetStop
from .clients import AttemptPlan, MODELS, build_client, digest
from .dataset import ROOT, DATA, sha256, validate
from .pilot import PILOT_IDS, cost_plan
from .replay import run_partial_replay
from .role_fixtures import load_fixtures


class DurableTraces(list):
    """Flush request reservations and final HTTP evidence before continuing."""
    def __init__(self, path):
        super().__init__()
        self.path = Path(path)

    def _write(self, phase, row):
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"phase": phase, **row}, ensure_ascii=False, allow_nan=False)+"\n")
            f.flush()
            os.fsync(f.fileno())

    def append(self, row):
        super().append(row)
        self._write("reserved", row)

    def finish(self, row):
        self._write("finished", row)


def execute_pilot(*, transport, ledger, api_key, out, approved=False, approval_ref=None, data=DATA):
    if approved is not True or not approval_ref or not api_key:
        raise BudgetStop("explicit five-case pilot approval and injected credentials required")
    if ledger.status()["cap_micro_krw"] != 50_000_000_000 or ledger.status()["stopped"]:
        raise BudgetStop("shared 50,000 KRW ledger must be healthy")
    dataset_report = validate(data)
    fixtures = {r["case_id"]: r for r in load_fixtures(data/"roles")}
    if not set(PILOT_IDS) <= fixtures.keys():
        raise BudgetStop("approved case fixture missing")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    plan = cost_plan()
    source_paths = sorted({p for base in (ROOT/"app", ROOT/"schema", ROOT/"eval/clarifier") for p in base.rglob("*.py")} | {ROOT/"requirements.txt"})
    sources = {str(p.relative_to(ROOT)): sha256(p) for p in source_paths}
    manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "approval_ref": approval_ref,
        "scope": "initial_baseline_partial_replay", "cases": PILOT_IDS, "repeat_id": 1,
        "model": MODELS["luna"], "effort": None, "processing_tier": "default", "plan": plan,
        "dataset": dataset_report, "dataset_manifest_sha256": sha256(data/"manifest.json"),
        "role_manifest_sha256": sha256(data/"roles/manifest.json"), "fixture_hashes": {c: fixtures[c]["input_hash"] for c in PILOT_IDS},
        "structure_hash": digest(sources), "source_files_sha256": sources,
        "gold_human_approval": False, "formal_scoring": False,
        "upstream_model_calls": {"agent1": 0, "agent2": 0}, "ledger_path": str(ledger.path.resolve()),
        "initial_ledger": ledger.status()}
    (out/"manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+"\n")
    runs = []
    for case_id in PILOT_IDS:
        ledger.claim_case(stage="initial-baseline-pilot", case_id=case_id, execution_id=str(out))
        row = {"case_id": case_id, "origin": "guarded_provider", "formal_scoring": False,
               "upstream_model_calls": {"agent1": 0, "agent2": 0}, "input_hash": fixtures[case_id]["input_hash"]}
        trace = DurableTraces(out/f"{case_id}.attempts.jsonl")
        clients, guards = {}, []
        for role, cap in plan["output_caps"].items():
            attempt = AttemptPlan(stage="initial-baseline-pilot", role=role, model="luna", stage_krw="5000",
                max_attempts=300, input_ceiling=plan["input_ceiling"], output_ceiling=cap, **plan["guard_pricing"])
            clients[role], guard = build_client(transport=transport, ledger=ledger, plan=attempt,
                                                traces=trace, api_key=api_key, approved=True)
            guards.append(guard)
        started = perf_counter()
        (out/f"{case_id}.started.json").write_text(json.dumps(row, ensure_ascii=False)+"\n")
        try:
            row["output"] = run_partial_replay(fixtures[case_id], clients, approved_provider=True)
            if any(g.failed for g in guards) or ledger.status()["stopped"]:
                raise BudgetStop("provider/budget failure; fallback is diagnostic only")
            row["status"] = "ok"
        except Exception as exc:
            # The immutable raw HTTP journal contains details, never a key.
            row.update(status="error", error_type=type(exc).__name__, error=str(exc))
        finally:
            row.update(trace=list(trace), ledger=ledger.status(), latency_ms=round((perf_counter()-started)*1000))
            (out/f"{case_id}.result.json").write_text(json.dumps(row, ensure_ascii=False, indent=2)+"\n")
            runs.append(row)
        if row["status"] != "ok":
            break  # No new cases or new executions after a model/budget failure.
    result = {"manifest": "manifest.json", "approved_cases": PILOT_IDS,
        "executed_cases": [r["case_id"] for r in runs], "runs": runs,
        "not_executed": [c for c in PILOT_IDS if c not in {r["case_id"] for r in runs}],
        "ledger": ledger.status(), "paid_attempts": sum(len(r["trace"]) for r in runs),
        "status": "completed" if len(runs) == 5 and all(r["status"] == "ok" for r in runs) else "stopped",
        "formal_scoring": False, "next_stage_started": False}
    (out/"pilot-results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    return result

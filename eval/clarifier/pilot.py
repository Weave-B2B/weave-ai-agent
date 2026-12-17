"""Preflight and explicitly injected execution for the first evaluation pilot.

The CLI reports readiness only. No live HTTP transport or credentials are read.
Real paid execution requires an approved run plan and verified transport/caps.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from time import perf_counter

from .budget import BudgetStop
from .clients import AttemptPlan, build_client, digest, MODELS
from .dataset import DATA, load_cases, materialize, validate
from .fixtures import inventory, run_agent3_effort
from .run import run_isolated, run_supervisor_role, read_role_fixture

PILOT_IDS = ["CL-DEV-CR02", "CL-DEV-003", "CL-DEV-009", "CL-DEV-012", "CL-DEV-014"]


def readiness(data=DATA):
    report = validate(data)
    rows = [r for r in inventory(data) if r["case_id"] in PILOT_IDS]
    return {"dataset": report["version"], "cases": PILOT_IDS,
            "fixture_readiness": rows, "paid_calls": 0,
            "isolated_offline_ready": len(rows) == len(PILOT_IDS),
            "partial_replay_ready": all(r["replay"] == "offline_ready_review_needed" for r in rows),
            "approved_for_paid": False,
            "illustrative_api_cost_krw": round(5 * .00805 * 1500, 2),
            "expected_with_15pct_buffer_krw": round(5 * .00805 * 1500 * 1.15, 2),
            "expected_conservative_ledger_debit_krw": round(5 * (48000 * .25 + 6500 * 1) / 1_000_000 * 1500 * 1.15, 2),
            "cost_basis": "five planned partial replays; original token/price/FX assumptions; not a bound",
            "maximum_cost_krw": 5000,
            "maximum_kind": "proposed shared pilot ledger cap, not authorized or incurred",
            "cost_plan": cost_plan(),
            "blockers": ["verified runtime model/effort/price/caps and tax/FX",
                         "approved stage/case/role/attempt limits",
                         "review of frozen upstream/dependency preconditions; paid replay wiring remains disabled",
                         "human review for formal scoring"]}


def cost_plan():
    """Verified public rates; deliberately pessimistic context/tier ceiling.

    Use full model context as input bound, long-context cache-write input rate,
    and long-context output rate. Small actual inputs settle at these higher
    rates too: budgeting overcounts rather than discounts unknown cache writes.
    """
    from decimal import Decimal
    from .replay import CALL_LIMITS
    input_ceiling = 1_050_000
    output_caps = {"agent3": 12000, "supervisor": 4096, "search": 4096, "writer": 4096}
    rates = {"input_usd": "0.25", "output_usd": "1.00", "fx": "1500", "multiplier": "1.15"}
    roles = {r: {"structured_calls_per_case": n, "http_attempts_per_case": n*2, "output_cap": output_caps[r]}
             for r, n in CALL_LIMITS.items()}
    maximum_attempts = sum(n["http_attempts_per_case"] for n in roles.values()) * len(PILOT_IDS)
    p = AttemptPlan(stage="initial-baseline-pilot", role="writer", model="luna", stage_krw="5000",
                    max_attempts=maximum_attempts, input_ceiling=input_ceiling, output_ceiling=12000, **rates)
    per_call = Decimal(p.cost(input_ceiling, 12000)) / 1_000_000
    uncapped = sum(Decimal(p.cost(input_ceiling, row["output_cap"])) / 1_000_000
                   * row["http_attempts_per_case"] * len(PILOT_IDS) for row in roles.values())
    return {"model": MODELS["luna"], "effort": None, "processing": "standard_only",
            "input_ceiling": input_ceiling, "output_caps": output_caps, "roles": roles,
            "maximum_http_attempts": maximum_attempts, "maximum_per_attempt_krw": float(per_call),
            "uncapped_token_upper_cost_krw": float(uncapped),
            "stage_cap_krw": 5000, "evaluation_cap_krw": 50000, "incurred_krw": 0,
            "guard_pricing": rates, "rates_checked_at": "2026-12-16",
            "pricing_source": "https://developers.openai.com/api/docs/pricing",
            "model_source": "https://developers.openai.com/api/docs/models/gpt-6-luna",
            "limitation": "high token usage can exhaust stage cap before completing five cases; stop, do not auto-expand"}


def execute_injected(*, case, data, mode, role, plans, transport, ledger, api_key,
                     out, approved=False, approval_ref=None, fixture_path=None,
                     repeat_id=1, structure_hash, draft_mode=True):
    """Single-case paid adapter for later approved use, not invoked by this CLI.

    Caller provides a no-retry/no-redirect transport; caps must be verified.
    A single shared persistent ledger is required for the entire evaluation.
    Full replay/new Gate are deliberately unsupported until implemented.
    """
    if not approved or not approval_ref:
        raise BudgetStop("explicit pilot approval required")
    if case["case_id"] not in PILOT_IDS or repeat_id != 1:
        raise BudgetStop("outside initial pilot scope")
    if not structure_hash:
        raise ValueError("immutable structure hash required")
    if mode == "isolated":
        expected = {"search", "writer"}
    elif mode == "role" and role in {"agent3", "supervisor"}:
        expected = {role}
    else:
        raise ValueError("unsupported pilot mode")
    if set(plans) != expected or any(not isinstance(p, AttemptPlan) or p.role != r or p.model != "luna"
                                     for r, p in plans.items()):
        raise BudgetStop("pilot requires explicit Luna plans for each included role")
    if len({(p.stage, p.stage_krw, p.max_attempts) for p in plans.values()}) != 1:
        raise BudgetStop("shared stage approval required")
    from decimal import Decimal
    from .budget import micro_krw
    if any(micro_krw(p.stage_krw) > micro_krw(5000) or p.max_attempts > 300
           or p.input_ceiling < 1_050_000 or p.output_ceiling > (12000 if p.role == "agent3" else 4096)
           or (p.role == "agent3" and p.output_ceiling < 12000) or p.effort is not None
           or Decimal(p.input_usd) < Decimal("0.25") or Decimal(p.output_usd) < Decimal("1.00")
           or Decimal(p.fx) < 1500 or Decimal(p.multiplier) < Decimal("1.15") for p in plans.values()):
        raise BudgetStop("outside conservative initial pilot cost/cap plan")
    validate(data)
    actual = materialize(case, data)
    if mode == "role":
        if fixture_path is None:
            raise ValueError("reviewed role fixture required")
        actual = read_role_fixture(fixture_path, role, case_id=case["case_id"], approved=True)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Reserve a unique output before any request; never overwrite a prior run.
    with out.open("x", encoding="utf-8") as f:
        f.write(json.dumps({"status": "started", "case_id": case["case_id"],
                            "approval_ref": approval_ref})+"\n")
    trace, clients, guards = [], {}, []
    for r, p in plans.items():
        client, guard = build_client(transport=transport, ledger=ledger, plan=p, traces=trace,
                                     api_key=api_key, approved=True)
        clients[r] = client
        guards.append(guard)
    result = {"case_id": case["case_id"], "family_id": case["family_id"],
              "mode": mode, "role": role, "structure_hash": structure_hash,
              "created_at": datetime.now(timezone.utc).isoformat(),
              "approval_ref": approval_ref, "repeat_id": repeat_id,
              "actual_input": actual, "input_hash": digest(actual),
              "models": {r: MODELS[p.model] for r, p in plans.items()},
              "effort": {r: p.effort for r, p in plans.items()},
              "origin": "guarded_provider", "formal_scoring": False}
    start = perf_counter()
    try:
        if mode == "isolated":
            result["output"] = run_isolated(actual, clients, draft_mode=draft_mode)
        elif role == "supervisor":
            result["output"] = run_supervisor_role(actual, clients[role])
        else:
            result["output"] = run_agent3_effort(actual, clients[role])
        # Legacy Clarifier catches model errors; budget failures must not be
        # recorded as a valid successful case or authorize another attempt.
        if any(g.failed for g in guards) or ledger.status()["stopped"]:
            raise BudgetStop("provider/budget failure; fallback output is diagnostic only")
        result["status"] = "ok"
    except Exception as exc:
        result.update(status="error", error_type=type(exc).__name__)
    finally:
        result.update(trace=trace, ledger=ledger.status(), latency_ms=round((perf_counter()-start)*1000))
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(result, ensure_ascii=False, allow_nan=False)+"\n")
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=DATA)
    args = ap.parse_args()
    print(json.dumps(readiness(args.data), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

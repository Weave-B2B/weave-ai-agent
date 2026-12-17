"""Role fixture inventory and A3 adapter with frozen calculation guards.

Do not transform unreviewed upstream gold into production model output.
Offline readiness is distinct from human review or paid execution approval.
"""
from copy import deepcopy
import json

from .dataset import ROOT, DATA, load_cases, load_jsonl, materialize
from .clients import digest
from .run import FixtureUnavailable


def inventory(data=DATA):
    from .role_fixtures import load_fixtures
    ready = {r["case_id"]: r for r in load_fixtures(data / "roles")} if (data / "roles/manifest.json").exists() else {}
    rows = []
    for case in load_cases(data / "cases.jsonl"):
        ref = case.get("upstream_fixture_ref")
        inp = materialize(case, data)
        a3 = None
        if ref:
            source = next((r for r in load_jsonl(ROOT / ref["path"])
                           if r["case_id"] == ref["case_id"]), None)
            if source:
                a3 = source.get("agent3_input")
        rows.append({"case_id": case["case_id"], "isolated_input_hash": digest(inp),
                     "isolated": "draft", "upstream_reference": ref,
                     "legacy_a3_input": "draft_reference" if a3 else "missing",
                     "legacy_a3_input_hash": digest(a3) if a3 else None,
                     "agent3": "offline_fixture_ready_review_needed" if case["case_id"] in ready else "missing",
                     "supervisor": "offline_fixture_ready_review_needed" if case["case_id"] in ready else "missing",
                     "replay": "offline_ready_review_needed" if case["case_id"] in ready else "not_ready",
                     "role_fixture_hash": ready[case["case_id"]]["input_hash"] if case["case_id"] in ready else None})
    return rows


def legacy_a3_draft(case):
    """Copy existing typed input only, not any A3 gold or expected MD."""
    from schema.schemas import Agent3Input
    ref = case.get("upstream_fixture_ref")
    if not ref:
        raise FixtureUnavailable("no upstream input reference")
    row = next((r for r in load_jsonl(ROOT / ref["path"]) if r["case_id"] == ref["case_id"]), None)
    if not row or not row.get("agent3_input"):
        raise FixtureUnavailable("no typed Agent3Input")
    value = Agent3Input.model_validate(row["agent3_input"]).model_dump(mode="json")
    return {"case_id": case["case_id"], "role": "agent3",
            "review_status": "review_needed", "origin": "legacy_pm_review_fixture_not_model",
            "input": value, "input_hash": digest(value),
            "missing": ["fixed baseline/documents", "rate card", "workbook/schedule",
                        "prompt version", "provisional adaptation if required"]}


def run_agent3_effort(fixture, client, *, approved_provider=False):
    """Existing A3 selection, reasoning and pricing guards on frozen dependencies.

    Calculator hits are existing Backend-generated fixtures only. Missing dynamic
    inputs remain unpriced; this is not official live pricing validation.
    """
    from app.agents.agent3.agent import LlmAgent3
    from app.agents.agent3.contracts import ProvisionalAgent3Input
    from app.agents.agent3.orchestration import Agent3Orchestration
    from .dependencies import no_network, provider_only_network, frozen_dependencies
    # Calculator responses generated after inference are outputs, not a mutable
    # addition to the next model's fixed input/tool snapshot.
    input_hash = digest(fixture)
    fixture = deepcopy(fixture)
    inp = ProvisionalAgent3Input.model_validate(fixture["agent3_input"])
    events = []
    network = provider_only_network() if approved_provider else no_network()
    with network, frozen_dependencies(fixture, events):
        worker = LlmAgent3(client, schedule_reader=lambda *a, **k: deepcopy(fixture["schedule"]))
        view = Agent3Orchestration(worker).estimate_impact(inp)
    return {"output": view["impact"], "needs": view["needs"],
            "scope": "frozen_A3_with_existing_selection_and_calculation_guards",
            "input_hash": input_hash, "tool_events": events,
            "pricing_evaluated": "fixed_responses_only_not_official_dynamic_calculation"}


if __name__ == "__main__":
    print(json.dumps(inventory(), ensure_ascii=False, indent=2))

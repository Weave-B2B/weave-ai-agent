"""Offline tests for clarifier_weave_candidate runner integration, dependency binding, gold isolation, and E2E/controlled compatibility."""
from copy import deepcopy
import json
import shutil

import pytest

from app.kb.loader import retrieval_sources
from app.tools.doc_tools import search_docs
from app.tools.wbs_workbook import expand_staffing
from eval.clarifier.budget import BudgetStop, Ledger
from eval.clarifier.clients import AttemptPlan, E2E_CANDIDATES
from eval.clarifier.fixtures import run_agent3_effort
from eval.clarifier.phase2 import (
    fixed_writer_input,
    frozen_gate_input,
    run_gate,
    run_writer,
    source_manifest,
    structure,
)
from eval.clarifier.project_dependencies import (
    WEAVE_QA_BASELINE_ID,
    WEAVE_QA_PROJECT_ID,
    WEAVE_QA_RATE_ROLES,
    WEAVE_RATE_CARD_ID,
    resolve_project_dependencies,
)
from eval.clarifier.replay import run_partial_replay
from eval.clarifier.run import FixtureUnavailable, ScriptedClient
from eval.clarifier.score import score_choices
from eval.clarifier.weave_candidate import (
    CANDIDATE_DATA,
    E2EScriptedClient,
    E2E_INPUT_CEILINGS,
    PILOT_CANDIDATE_IDS,
    PILOT_E2E_IDS,
    PreflightCeilingClient,
    Utf8CeilingTransport,
    build_candidate_controlled_fixture,
    build_score_adapter_case,
    candidate_pilot_plan,
    e2e_dependencies,
    execute_candidate_e2e_pilot,
    load_e2e_inputs,
    make_e2e_pilot_plan,
    offline_e2e_smoke,
    run_candidate_e2e,
    run_writer_choice_regressions,
    validate_candidate,
)


def test_candidate_validation_and_blind_manifest_integrity():
    report = validate_candidate()
    assert report["cases"] == 20
    assert report["blind_count"] == 0
    assert report["formal_scoring"] is False
    assert report["role_fixtures_ready"] is False
    assert report["retrieval_isolation_ok"] is True
    assert report["dev_reg_id_overlap"] == []
    assert report["dev_reg_family_overlap"] == []
    assert report["paid_calls"] == 0
    blind = report["blind_check"]
    if blind["present"]:
        assert blind["blind_count"] == 40
        assert blind["files_sha256_ok"] is True
        assert blind["role_sources_sha256_ok"] is True
        assert blind["dev_family_overlap"] == []
        assert blind["raw_contents_opened"] is False


def test_weave_qa_project_dependencies_eliminate_synthetic_and_monomarket_fallbacks():
    with pytest.raises(FixtureUnavailable, match="unregistered project/baseline"):
        resolve_project_dependencies("unknown-project", "unknown-baseline")

    deps = resolve_project_dependencies(WEAVE_QA_PROJECT_ID, WEAVE_QA_BASELINE_ID)
    assert deps.rate_card_id == WEAVE_RATE_CARD_ID
    assert deps.prompt_version == "a3-wbs-v4"
    assert set(deps.rate_card["rates"]) | set(deps.rate_card.get("grade_rates") or {}) == {
        r["jobRoleCode"] for r in WEAVE_QA_RATE_ROLES
    }
    assert len(deps.sections) == 159
    assert all(d["doc_type"] not in {"quote", "quotation"} for d in deps.documents.values())
    assert "priority_rank" in deps.sections[0]
    assert deps.workbook["source"]["title"] == "WV-IMPACT-001-v1.0.xlsx"
    # Verify normalized staffing keys align with pseudonymized people aliases
    wb_people = {p["name"] for p in deps.workbook["data"]["people"]}
    assert wb_people == set(deps.workbook["data"]["staffing"]["rates"])
    base_hours, _ = expand_staffing(deps.workbook["data"])
    assert len(base_hours) == 10
    assert deps.schedule["contract_end"] == "2026-12-20"
    assert any(m["id"] == "M8" and m["date"] == "2026-12-20" for m in deps.schedule["milestones"])


def test_gold_cannot_leak_into_e2e_inputs_prompts_or_retrieval_index(tmp_path):
    cand_copy = tmp_path / "cand"
    shutil.copytree(CANDIDATE_DATA, cand_copy)
    gold_path = cand_copy / "gold.jsonl"
    rows = [json.loads(l) for l in gold_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    for r in rows:
        r["expected_supervisor_behavior"] = "SECRET_GOLD_CANARY_BEHAVIOR"
        r["question_rubric"] = "SECRET_GOLD_CANARY_RUBRIC"
        r["choice_rubric"]["allowed_option_meanings"] = ["SECRET_GOLD_CANARY_CHOICE_MEANING"]
    gold_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")

    envs = load_e2e_inputs(cand_copy, case_ids=["CL-WV-CAND-02", "CL-WV-CAND-18"])
    assert "SECRET_GOLD_CANARY" not in json.dumps(
        [{"case_id": e["case_id"], "agent1_input": e["agent1_input"]} for e in envs],
        ensure_ascii=False,
    )
    trace = []
    client = E2EScriptedClient(trace)
    clients = {r: client for r in E2E_CANDIDATES}
    out = run_candidate_e2e(envs[0], clients, approved_provider=False)
    assert out["status"] == "ok"
    assert "SECRET_GOLD_CANARY" not in json.dumps(trace, ensure_ascii=False)
    assert "SECRET_GOLD_CANARY" not in json.dumps(out["tool_events"], ensure_ascii=False)

    ret_paths = retrieval_sources()
    assert not any("clarifier_weave_candidate" in str(p) or "eval" in p.parts for p in ret_paths)
    events = []
    deps = envs[0]["dependencies"]
    dummy_bundle = {
        "agent3_input": {
            "context": envs[0]["agent1_input"]["context"],
            "items": [],
            "constraints": [],
            "a2_result": {"context": envs[0]["agent1_input"]["context"], "status": "READY_FOR_REVIEW", "assessments": []},
            "received_at": envs[0]["agent1_input"]["received_at"],
            "rate_card_id": deps.rate_card_id,
            "target_item_ids": [],
            "answers": [],
            "request_text": envs[0]["agent1_input"]["message_text"],
        },
        "rate_card": deps.rate_card,
        "baselines": deps.baselines,
        "documents": deps.documents,
        "sections": deps.sections,
        "workbook": deps.workbook,
        "schedule": deps.schedule,
        "prompt_version": deps.prompt_version,
        "prompt_sha256": deps.prompt_sha256,
        "effort_rules": deps.effort_rules,
        "quote_checks": [],
        "superseded_baselines": {},
        "calc_policy": deps.calc_policy,
        "calculation_responses": deps.calculation_responses,
        "work_activity": deps.work_activity,
    }
    with e2e_dependencies(deps, dummy_bundle, events):
        hits = search_docs("예시 결과 SECRET_GOLD_CANARY", WEAVE_QA_BASELINE_ID, top_k=5)
        assert not any("SECRET_GOLD_CANARY" in json.dumps(h, ensure_ascii=False) for h in hits)


def test_controlled_mode_compatibility_with_phase2_fixtures_and_partial_replay():
    req = json.loads((CANDIDATE_DATA / "requests.jsonl").read_text(encoding="utf-8").splitlines()[4])  # CL-WV-CAND-05
    deps = resolve_project_dependencies(req["project_id"], req["baseline_id"])
    sec = next(s for s in deps.sections if "WV-F19" in s["heading"] or "WV-F19" in s["text"])
    quote = sec["text"].strip()[:60]
    item_id = f"{req['case_id']}-R1"
    a1_out = {
        "context": {k: req[k] for k in ("project_id", "case_id", "baseline_id", "baseline_as_of")},
        "status": "READY",
        "items": [
            {
                "item_id": item_id,
                "case_id": req["case_id"],
                "display_no": "R1",
                "item_type": "function",
                "intent": "change_request",
                "text": "iOS 및 Android 네이티브 앱 목록·요청 조회",
                "spans": [],
                "inferred": False,
            }
        ],
        "gaps": [],
    }
    a2_out = {
        "context": a1_out["context"],
        "status": "READY_FOR_REVIEW",
        "assessments": [
            {
                "item_id": item_id,
                "label": "out_of_scope",
                "rationale": "Reviewed A2 controlled precondition referencing S-03",
                "evidence_level": "strong",
                "evidence": [
                    {
                        "doc_id": sec["doc_id"],
                        "doc_version": sec["doc_version"],
                        "section_id": sec["section_id"],
                        "quote": quote,
                        "role": "basis",
                        "match_type": "direct",
                        "verified": True,
                    }
                ],
                "missing_info": [],
            }
        ],
        "gaps": [],
    }
    with pytest.raises(FixtureUnavailable, match="reviewed A1/A2 preconditions"):
        build_candidate_controlled_fixture(req, agent1_output=a1_out, agent2_output=a2_out, origin="gold_copy")

    env = build_candidate_controlled_fixture(req, agent1_output=a1_out, agent2_output=a2_out)
    assert env["input"]["agent3"]["rate_card"]["hours_per_md"] == "8"
    assert env["input"]["agent3"]["agent3_input"]["rate_card_id"] == WEAVE_RATE_CARD_ID
    assert env["input"]["agent3"]["workbook"]["source"]["title"] == "WV-IMPACT-001-v1.0.xlsx"
    assert env["input"]["agent3"]["schedule"]["contract_end"] == "2026-12-20"

    client = ScriptedClient([])
    a3_res = run_agent3_effort(env["input"]["agent3"], client, approved_provider=False)
    assert a3_res["output"]["review_required"] and not a3_res["output"]["billing_authorized"]

    with structure("improved"):
        gate_in = frozen_gate_input(env)
        gate_out = run_gate(gate_in, client)
        writer_in = fixed_writer_input(gate_in, gate_out)
        run_writer(writer_in, client)
        roles = {r: client for r in ("agent3", "supervisor", "search", "writer", "gate")}
        replay_out = run_partial_replay(env, roles, complete_question_stage=True)
        assert replay_out["status"] == "ok" and replay_out["upstream_model_calls"] == {"agent1": 0, "agent2": 0}

    manifest = source_manifest(CANDIDATE_DATA)
    assert manifest["dataset_manifest_sha256"] is not None
    assert manifest["role_manifest_sha256"] is None


def test_offline_e2e_smoke_including_search_fault_and_multiturn_history(tmp_path):
    summary = offline_e2e_smoke(tmp_path, case_ids=[*PILOT_CANDIDATE_IDS, "CL-WV-CAND-16", "CL-WV-CAND-17"])
    assert summary["paid_calls"] == 0
    assert not summary["quality_baseline"]
    by_case_mode = {(r["case_id"], r["search_mode"]): r for r in summary["results"]}
    assert by_case_mode[("CL-WV-CAND-02", "normal")]["status"] == "ok"
    assert by_case_mode[("CL-WV-CAND-16", "normal")]["status"] == "ok"
    assert by_case_mode[("CL-WV-CAND-16", "controlled_search_failure")]["status"] == "controlled_fault_raised"
    assert by_case_mode[("CL-WV-CAND-18", "normal")]["status"] == "ok"
    # Verify prior PM question from requests.jsonl history is preserved in coordination state
    cand18 = by_case_mode[("CL-WV-CAND-18", "normal")]
    assert any(q["question_id"] == "candidate-10-question" for q in cand18["coordination"]["questions"])


def test_budget_ledger_preserves_upstream_block_by_default_and_supports_e2e_opt_in(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db")
    with pytest.raises(BudgetStop, match="upstream model calls excluded"):
        ledger.reserve(stage="phase1", role="agent1", maximum=100, stage_krw="5000", max_attempts=5)
    key = ledger.reserve(stage="e2e-pilot", role="agent1", maximum=100, stage_krw="5000", max_attempts=5, allow_upstream=True)
    ledger.settle(key, 50)
    assert ledger.status()["spent_micro_krw"] == 50

    gold_rows = [json.loads(l) for l in (CANDIDATE_DATA / "gold.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    adapted = build_score_adapter_case(gold_rows[0])
    assert adapted["review"]["status"] == "review_needed" and adapted["gold_gaps"] == []


def test_candidate_pilot_plan_is_self_consistent_and_zero_spend():
    plan = candidate_pilot_plan()
    assert plan["cases_count"] == 5
    assert plan["paid_calls"] == 0 and plan["approved"] is False
    assert set(plan["per_role"]) == set(E2E_CANDIDATES)
    assert plan["expected_cost_krw"] > 0 and plan["bounded_cost_krw"] >= plan["expected_cost_krw"]
    assert plan["recommended_stage_cap_krw"] == 5000


def test_choice_rubric_scoring_and_writer_regression_ai_be_fe_preservation():
    gold_rows = [json.loads(l) for l in (CANDIDATE_DATA / "gold.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert all("choice_rubric" in g for g in gold_rows)
    assert next(g for g in gold_rows if g["case_id"] == "CL-WV-CAND-13")["choice_rubric"]["option_requirement"] == "required"
    assert next(g for g in gold_rows if g["case_id"] == "CL-WV-CAND-14")["choice_rubric"]["option_requirement"] == "free_text_only"

    # Unreviewed observations stay non-formal with withheld rates
    pending_score = score_choices(
        gold_rows[12],
        observations=[{"question_id": "q1", "choices": ["A", "B"], "choice_requirement": "required", "reviewed": False}],
        formal=False,
    )
    assert pending_score["formal"] is False
    assert pending_score["choice_quality_rate"]["value"] is None

    # Latest Writer + Validator + Clarifier + AI/BE/FE roundtrip choice regressions
    reg = run_writer_choice_regressions()
    assert reg["paid_calls"] == 0
    assert reg["cases"]["import"]["choices"] == ["사용자가 메시지를 골라 가져오기", "선택한 채널의 메시지를 자동으로 가져오기"]
    assert reg["cases"]["import"]["choice_context"] == "customer_decision"
    assert reg["cases"]["import"]["allow_other"] is True
    assert reg["cases"]["binary"]["choices"] == ["예", "아니요"]
    assert reg["cases"]["free"]["choices"] == []
    assert reg["choice_metrics"]["choice_quality_rate"]["value"] == 1.0
    assert reg["choice_metrics"]["option_needed_recall"]["value"] == 1.0
    assert reg["choice_metrics"]["free_input_preservation"]["value"] == 1.0
    assert reg["choice_metrics"]["choice_preservation_rate"]["value"] == 1.0
    assert "CL-REG-SL01" in reg["clarifier_regression_suggested_options"]
    assert "CL-REG-GH01" in reg["clarifier_regression_suggested_options"]
    if reg["fe_roundtrip_contract"] is not None:
        assert reg["fe_roundtrip_contract"]["all_preserve_allow_other"] is True
        assert reg["fe_roundtrip_contract"]["has_choice_evidence_dict"] is True
        assert reg["fe_roundtrip_contract"]["with_choices_count"] > 0


def test_e2e_pilot_pre_reservation_and_utf8_ceiling_guards(tmp_path):
    assert len(PILOT_E2E_IDS) == 7
    assert {"CL-WV-CAND-10", "CL-WV-CAND-13"} < set(PILOT_E2E_IDS)
    gate_plan = make_e2e_pilot_plan(role="gate", model="terra")
    assert gate_plan.input_ceiling == E2E_INPUT_CEILINGS["gate"] == 140_000
    assert not gate_plan.allow_upstream
    a1_plan = make_e2e_pilot_plan(role="agent1", model="luna")
    assert a1_plan.allow_upstream is True

    called = False

    class DummyInner:
        single_attempt = True

        def complete_structured(self, **kw):
            nonlocal called
            called = True
            return None

        def post(self, url, **kw):
            nonlocal called
            called = True
            return None

    pre_client = PreflightCeilingClient(DummyInner(), max_payload_utf8_bytes=50)
    with pytest.raises(BudgetStop, match="preflight payload utf8 size"):
        pre_client.complete_structured(system="s", user="x" * 200)
    assert called is False

    guarded = Utf8CeilingTransport(DummyInner(), max_payload_utf8_bytes=50)
    with pytest.raises(BudgetStop, match="preflight payload utf8 size"):
        guarded.post("https://api.openai.com/v1/responses", json={"input": "x" * 200})
    assert called is False

    ledger = Ledger(tmp_path / "ledger.db")
    with pytest.raises(BudgetStop, match="explicit Pilot approval"):
        execute_candidate_e2e_pilot(out=tmp_path / "out", ledger=ledger, transport=DummyInner(), api_key="k")
    with pytest.raises(BudgetStop, match="4,000 KRW"):
        execute_candidate_e2e_pilot(
            out=tmp_path / "out", ledger=ledger, transport=DummyInner(), api_key="k",
            approved=True, approval_ref="test-ref", stage_krw="5000",
        )
    assert ledger.status()["attempts"] == 0

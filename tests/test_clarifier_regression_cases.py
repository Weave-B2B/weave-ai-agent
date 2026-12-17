"""Real-request regressions (Slack / GitHub admin integration) stay separate, frozen and privacy-safe."""
import json
import re

from eval.clarifier.dataset import load_cases
from eval.clarifier.regression import BASE, REG
from eval.clarifier.role_fixtures import load_fixtures


def test_regression_fixtures_are_frozen_and_separate_from_dev_and_blind():
    rows = load_fixtures(REG / "roles")
    cases = load_cases(REG / "cases.jsonl")
    assert [r["case_id"] for r in rows] == ["CL-REG-GH01", "CL-REG-SL01"]
    assert all(c["split"] == "dev_regression" and c["review"]["status"] == "review_needed" for c in cases)
    dev = {c["case_id"] for c in load_cases()}
    assert not dev & {c["case_id"] for c in cases}


def test_every_candidate_has_a_gold_label_that_says_who_decides():
    for case in load_cases(REG / "cases.jsonl"):
        snap = next(json.loads(l) for l in (REG / "snapshots/inputs.jsonl").read_text().splitlines()
                    if json.loads(l)["case_id"] == case["case_id"])
        gold = {g["semantic_id"]: g for g in case["gold_gaps"]}
        assert {g["slot"] for g in snap["candidate_gaps"]} == set(gold)
        assert {g["decider"] for g in gold.values()} == {"ai", "client"}
        assert all(g["question_policy"] == "must_not_ask" for g in gold.values() if g["decider"] == "ai")


def test_github_case_uses_recorded_upstream_and_slack_precondition_is_marked_synthetic():
    rows = {r["case_id"]: r for r in load_fixtures(REG / "roles")}
    gh, sl = rows["CL-REG-GH01"], rows["CL-REG-SL01"]
    assert gh["input"]["agent2_output"]["meta"]["model"] == "offline:fixed-upstream"
    assert all(a["label"] == "out_of_scope" for a in gh["input"]["agent2_output"]["assessments"])
    assert sl["synthetic_scope_precondition"] and not gh["synthetic_scope_precondition"]
    assert sl["input"]["agent2_output"]["assessments"][0]["evidence"][0]["section_id"] == "B1-00084"


def test_frozen_baseline_copy_has_no_staffing_rows_or_signatory_names():
    base = json.loads(BASE.read_text(encoding="utf-8"))
    text = " ".join(c["text"] for c in base["chunks"])
    assert not re.search(r"담당|투입|연락처|이메일", text)
    assert "[서명자]" in text and not any(d["doc_type"] == "QUOTATION" for d in base["documents"])

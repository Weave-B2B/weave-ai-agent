"""Evaluation integrity, reuse, review gate and model-input leakage boundaries."""
import copy
import json
import shutil

import pytest

from eval.clarifier.dataset import (
    DATA, INPUT_KEYS, ROOT, continuation_fixture, load_cases, load_jsonl, materialize,
    require_reviewed, sha256, validate,
)
from eval.dataset.clarifier.build import build
from schema.schemas import InfoGap


def test_dataset_is_reproducible_and_has_all_six_strata():
    cases, snapshots = build()
    assert cases == load_cases()
    assert snapshots == load_jsonl(DATA / "snapshots/inputs.jsonl")
    report = validate()
    assert (report["cases"], report["families"], report["gold_gaps"]) == (20, 17, 28)
    assert len(report["types"]) == 6
    assert report["blind_count"] == 0 and report["review_needed"] == 20


def test_existing_inputs_and_upstream_refs_reuse_unmodified_fixtures():
    for case in load_cases():
        ref = case["upstream_fixture_ref"]
        if ref:
            row = next(r for r in load_jsonl(ROOT / ref["path"]) if r["case_id"] == ref["case_id"])
            assert materialize(case)["request"]["message_text"] == row["agent1_input"]["message_text"]
            assert ref["execution_origin"] == "fixture_not_model_output"
            assert ref["status"] == "review_needed"


def test_candidate_gaps_use_existing_wire_schema_and_are_independent_of_gold():
    for case in load_cases():
        for gap in materialize(case)["candidate_gaps"]:
            InfoGap.model_validate(gap)
        poisoned = copy.deepcopy(case)
        poisoned["gold_gaps"] = [{"secret_expected_action": "LEAK"}]
        projected = materialize(poisoned)
        assert set(projected) == set(INPUT_KEYS)
        assert "LEAK" not in json.dumps(projected)
        assert "gold_gaps" not in projected and "expected_state" not in projected
        assert "continuation" not in projected
        projected["items"].clear()
        assert materialize(case)["items"]  # no shared mutable input across runs


def test_cr02_is_dev_only_and_technical_unknown_is_not_confirmed_fact():
    case = next(c for c in load_cases() if c["case_id"] == "CL-DEV-CR02")
    assert case["split"] == "dev" and case["exposure"] == "developer_visible"
    gap = next(g for g in case["gold_gaps"] if g["semantic_id"] == "future_changed_file_count")
    assert gap["question_policy"] == "must_not_ask" and gap["expected_block_level"] == "none"
    assert "actual_file_count" in case["expected_state"]["must_not_invent"]
    assert materialize(case)["history"][0]["disposition"] == "unknown"


def test_failure_and_successful_empty_search_are_distinct():
    cases = {c["case_id"]: c for c in load_cases()}
    a, b = [materialize(cases[c])["tool_snapshots"][0] for c in ["CL-DEV-010", "CL-DEV-011"]]
    assert a["status"] == "ok" and not a["results"] and a["error"] is None
    assert b["status"] == "error" and b["error"] == "timeout"
    assert cases["CL-DEV-010"]["family_id"] == cases["CL-DEV-011"]["family_id"]


def test_essential_owner_mixed_items_and_continuation_are_explicit():
    cases = {c["case_id"]: c for c in load_cases()}
    mixed = cases["CL-DEV-018"]
    assert mixed["expected_state"]["draft_can_proceed"]
    assert mixed["expected_state"]["blocked_item_refs"] == ["R1"]
    assert mixed["gold_gaps"][0]["expected_block_level"] == "item"
    assert cases["CL-DEV-019"]["gold_gaps"][0]["answer_owner"] == "client"
    assert cases["CL-DEV-014"]["expected_continuation"][0]["sufficient"] is False
    assert cases["CL-DEV-017"]["expected_continuation"][0]["sufficient"] is True
    answers = continuation_fixture(cases["CL-DEV-017"])
    assert answers[0]["answer"] == "회원만 허용"
    assert set(answers[0]) == {"semantic_id", "answer", "disposition"}


def test_unreviewed_and_same_person_review_cannot_be_formally_scored():
    with pytest.raises(ValueError, match="human review required"):
        require_reviewed(load_cases())
    cases = copy.deepcopy(load_cases()[:1])
    cases[0]["review"].update(status="approved", pm_reviewer="same", ai_reviewer="same",
                              reviewed_at="2026-12-16", agreement_record="review-record")
    with pytest.raises(ValueError, match="human review required"):
        require_reviewed(cases)


@pytest.mark.parametrize("mutation,match", [
    ("duplicate_case", "duplicate case_id"),
    ("forbidden_ask", "forbidden ASK"),
    ("unknown_item", "unknown item"),
    ("missing_assumption", "missing assumption rubric"),
    ("family_leakage", "family leakage"),
])
def test_validator_rejects_invalid_labels_even_with_updated_file_hash(tmp_path, mutation, match):
    data = tmp_path / "dataset"
    shutil.copytree(DATA, data)
    cases = load_cases(data / "cases.jsonl")
    if mutation == "duplicate_case":
        cases[-1]["case_id"] = cases[0]["case_id"]
    elif mutation == "forbidden_ask":
        cases[0]["gold_gaps"][0]["expected_actions"] = ["ASK"]
    elif mutation == "unknown_item":
        cases[0]["gold_gaps"][0]["item_refs"] = ["missing"]
    elif mutation == "missing_assumption":
        cases[0]["gold_gaps"][0]["acceptable_assumption"] = None
    else:
        # CR-A-001 already appeared in dev before CL-DEV-009.
        cases[8]["split"] = "blind"
    (data / "cases.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cases))
    manifest = json.loads((data / "manifest.json").read_text())
    manifest["files_sha256"]["cases.jsonl"] = sha256(data / "cases.jsonl")
    (data / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match=match):
        validate(data)


def test_validator_detects_snapshot_tampering(tmp_path):
    data = tmp_path / "dataset"
    shutil.copytree(DATA, data)
    with (data / "snapshots/inputs.jsonl").open("a") as f:
        f.write("{}\n")
    with pytest.raises(ValueError, match="dataset hash mismatch"):
        validate(data)


def test_rebuild_preserves_existing_human_review(tmp_path, monkeypatch):
    from eval.dataset.clarifier import build as builder
    data = tmp_path / "dataset"
    shutil.copytree(DATA, data)
    review = data / "review.csv"
    content = review.read_text().replace("CL-DEV-CR02,future_changed_file_count,",
                                         "CL-DEV-CR02,future_changed_file_count,ASSUME", 1)
    review.write_text(content)
    before = {p: p.read_bytes() for p in data.rglob("*") if p.is_file()}
    monkeypatch.setattr(builder, "DATA", data)
    with pytest.raises(ValueError, match="has review data"):
        builder.main()
    assert all(p.read_bytes() == contents for p, contents in before.items())

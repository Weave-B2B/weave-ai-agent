"""Offline dataset validation and gold-free input projection.

Reuse the existing doc-review JSONL loader; importing this module never loads
runtime settings, tools, credentials or an LLM. Validation is not gold approval.
"""
import copy
import hashlib
import json
from collections import Counter
from pathlib import Path

from eval.doc_review.dataset import load_cases as load_jsonl

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "eval/dataset/clarifier"
ACTIONS = {"ASK", "ASSUME", "RESOLVE", "INVESTIGATE", "IGNORE", "DEFER"}
POLICIES = {"essential", "optional", "must_not_ask"}
BLOCKS = {"none", "item", "final_review", "run"}
INPUT_KEYS = ("case_id", "analysis_goal", "request", "items", "candidate_gaps",
              "history", "tool_snapshots", "available_owners")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_cases(path: Path = DATA / "cases.jsonl") -> list[dict]:
    return load_jsonl(path)


def materialize(case: dict, data: Path = DATA) -> dict:
    """Only fixture inputs cross the runner boundary; never the case's gold.

    Legacy upstream gold is referenced for future reviewed fixed-input replay,
    not silently injected as a real Agent 1/2 model result.
    """
    snapshots = {s["snapshot_id"]: s for s in load_jsonl(data / "snapshots/inputs.jsonl")}
    snapshot = snapshots[case["context_snapshot_ref"]]
    return copy.deepcopy({k: snapshot[k] for k in INPUT_KEYS})


def continuation_fixture(case: dict, data: Path = DATA) -> list[dict]:
    """Runner-only answers; do not send future answers in the initial prompt."""
    snapshot = next(s for s in load_jsonl(data / "snapshots/inputs.jsonl")
                    if s["snapshot_id"] == case["context_snapshot_ref"])
    return copy.deepcopy(snapshot["continuation"])


def require_reviewed(cases: list[dict]) -> None:
    """Formal scoring is blocked until independent review is recorded."""
    for case in cases:
        review = case["review"]
        pm, ai = review.get("pm_reviewer"), review.get("ai_reviewer")
        if (review.get("status") != "approved" or not pm or not ai or pm == ai
                or not review.get("reviewed_at") or not review.get("agreement_record")):
            raise ValueError(f"{case['case_id']}: independent human review required")


def validate(data: Path = DATA) -> dict:
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
    for relative, digest in manifest["files_sha256"].items():
        if sha256(data / relative) != digest:
            raise ValueError(f"dataset hash mismatch: {relative}")
    for relative, digest in manifest["sources_sha256"].items():
        if sha256(ROOT / relative) != digest:
            raise ValueError(f"source drift: {relative}")
    cases = load_cases(data / "cases.jsonl")
    snapshots = load_jsonl(data / "snapshots/inputs.jsonl")
    by_snapshot = {s["snapshot_id"]: s for s in snapshots}
    if len(by_snapshot) != len(snapshots):
        raise ValueError("duplicate snapshot_id")
    ids, families = set(), {}
    for case in cases:
        cid = case["case_id"]
        if cid in ids:
            raise ValueError(f"duplicate case_id: {cid}")
        ids.add(cid)
        family, split = case["family_id"], case["split"]
        if family in families and families[family] != split:
            raise ValueError(f"family leakage: {family}")
        families[family] = split
        if split != "dev":
            raise ValueError("v0.1 contains exposed dev assets only; blind intake is separate")
        snap = by_snapshot[case["context_snapshot_ref"]]
        if snap["case_id"] != cid or snap["analysis_goal"] != case["analysis_goal"]:
            raise ValueError(f"snapshot identity mismatch: {cid}")
        item_ids = {i["item_id"] for i in snap["items"]}
        semantic_ids = set()
        for gap in case["gold_gaps"]:
            sid = gap["semantic_id"]
            if sid in semantic_ids:
                raise ValueError(f"duplicate semantic_id: {cid}/{sid}")
            semantic_ids.add(sid)
            if not set(gap["item_refs"]) <= item_ids:
                raise ValueError(f"unknown item: {cid}/{sid}")
            actions = set(gap["expected_actions"])
            policy = gap["question_policy"]
            if not actions or not actions <= ACTIONS or policy not in POLICIES:
                raise ValueError(f"invalid action/policy: {cid}/{sid}")
            if gap["expected_block_level"] not in BLOCKS or gap["answer_owner"] not in {
                    "agent", "tool", "pm", "client", "technical_owner"}:
                raise ValueError(f"invalid block/owner: {cid}/{sid}")
            if policy == "essential" and ("ASK" not in actions or not gap.get("accepted_question_intent")):
                raise ValueError(f"essential needs an ASK intent: {cid}/{sid}")
            if policy == "must_not_ask" and "ASK" in actions:
                raise ValueError(f"forbidden ASK: {cid}/{sid}")
            if "ASSUME" in actions and not gap.get("acceptable_assumption"):
                raise ValueError(f"missing assumption rubric: {cid}/{sid}")
            if not gap["reason"] or not gap["label_basis"]:
                raise ValueError(f"missing label basis: {cid}/{sid}")
        for candidate in snap["candidate_gaps"]:
            if not set(candidate["item_ids"]) <= item_ids:
                raise ValueError(f"candidate references unknown item: {cid}")
        for turn in snap["continuation"]:
            if turn["semantic_id"] not in semantic_ids:
                raise ValueError(f"unknown continuation semantic_id: {cid}")
            if set(turn) != {"semantic_id", "answer", "disposition"}:
                raise ValueError(f"continuation must not contain expected outcomes: {cid}")
        if ({t["semantic_id"] for t in snap["continuation"]}
                != {t["semantic_id"] for t in case["expected_continuation"]}):
            raise ValueError(f"continuation gold/input mismatch: {cid}")
        if not set(case["expected_state"]["blocked_item_refs"]) <= item_ids:
            raise ValueError(f"unknown blocked item: {cid}")
        for source in case["provenance"]:
            if source["path"] not in manifest["sources_sha256"]:
                raise ValueError(f"unhashed source: {source['path']}")
    if len(cases) != manifest["dev_count"] or len(snapshots) != len(cases):
        raise ValueError("case/snapshot count mismatch")
    return {"version": manifest["version"], "cases": len(cases), "families": len(families),
            "gold_gaps": sum(len(c["gold_gaps"]) for c in cases),
            "types": dict(Counter(c["primary_type"] for c in cases)),
            "policies": dict(Counter(g["question_policy"] for c in cases for g in c["gold_gaps"])),
            "review_needed": sum(c["review"]["status"] == "review_needed" for c in cases),
            "blind_count": manifest["blind_count"], "paid_calls": 0}


if __name__ == "__main__":
    print(json.dumps(validate(), ensure_ascii=False, indent=2))

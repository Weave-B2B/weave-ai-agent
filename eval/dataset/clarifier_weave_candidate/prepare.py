"""Offline candidate preparation only. Run from weave-ai-agent root.
No LLM, database, network, production configuration, or existing dataset writes.
"""
import csv
import hashlib
import json
from pathlib import Path
from collections import Counter

from eval.clarifier.dataset import ROOT, load_jsonl
from schema.schemas import Agent1Input

HERE = Path(__file__).resolve().parent
SOURCE = ROOT / "eval/dataset/clarifier_regression/weave_qa_baseline.json"
RATES = ROOT / "eval/dataset/clarifier/roles/project_snapshots.json"
BLIND = "/Users/mac/Documents/Project/Practical_Project/outputs/clarifier-blind-v0.1.0-20261216/"
FAMILIES = [
    ["03", "04", "07", "08", "20"],
    ["05", "09"],
    ["06", "12"],
    ["10", "18"],
    ["13", "17"],
    ["14", "15"],
]

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def prepare():
    requests = load_jsonl(HERE / "requests.jsonl")
    gold = load_jsonl(HERE / "gold.jsonl")
    snapshot = json.loads(SOURCE.read_text(encoding="utf-8"))
    assert len(requests) == len(gold) == 20
    ids = [r["case_id"] for r in requests]
    assert len(set(ids)) == 20 and ids == [g["case_id"] for g in gold]
    payloads = []
    for r, g in zip(requests, gold):
        assert r["project_id"] == snapshot["project_id"]
        assert r["baseline_id"] == snapshot["baseline"]["baseline_id"]
        assert r["baseline_as_of"] == snapshot["baseline"]["as_of"]
        assert g["review"]["status"] == "review_needed" and not g["formal_scoring"]
        assert not g["external_writes_allowed"] and not g["md_accuracy_scoring"]
        assert not {"items", "expected_scope", "question_rubric", "choice_rubric", "gold", "expected_block_level", "allowed_option_meanings", "free_input_condition", "option_requirement"} & r.keys()
        cr = g.get("choice_rubric")
        assert isinstance(cr, dict), (r["case_id"], "missing choice_rubric")
        assert cr.get("option_requirement") in {"required", "optional", "free_text_only", "no_question"}, r["case_id"]
        assert cr.get("choice_kind") in {"policy_option", "answer_form", "fact", "none"}, r["case_id"]
        assert isinstance(cr.get("allowed_option_meanings"), list) and all(isinstance(x, str) for x in cr["allowed_option_meanings"])
        assert isinstance(cr.get("free_input_condition"), str) and cr["free_input_condition"].strip()
        for item in g["items"]:
            for locator in item["evidence_locators"]:
                assert any(locator in c["heading"] or locator in c["text"] for c in snapshot["chunks"]), (r["case_id"], locator)
        # Explicit allowlist: gold and scenario metadata cannot cross the DTO boundary.
        dto = Agent1Input.model_validate({
            "context": {k: r[k] for k in ("project_id", "case_id", "baseline_id", "baseline_as_of")},
            "channel": r["channel"], "received_at": r["received_at"],
            "sender_role": r["sender_role"], "subject": r["title"],
            "message_text": r["message_text"], "thread_context": r["history"],
        })
        payloads.append({"case_id": r["case_id"], "agent1_input": dto.model_dump(mode="json")})
    # These are projected A1 inputs only, not fixed A1/A2 outputs or a paid-run fixture.
    (HERE / "agent1_inputs.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in payloads), encoding="utf-8")
    with (HERE / "review.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["case_id","title","message","scope_draft","locators","block","behavior","questions","option_requirement","choice_kind","allowed_option_meanings","free_input_condition","review_status","pm_reviewer","ai_reviewer"])
        for r,g in zip(requests,gold):
            cr = g["choice_rubric"]
            writer.writerow([r["case_id"],r["title"],r["message_text"],"; ".join(str(i["expected_scope"]) for i in g["items"]),"; ".join(",".join(i["evidence_locators"]) for i in g["items"]),g["expected_block_level"],g["expected_supervisor_behavior"],g["question_rubric"],cr["option_requirement"],cr["choice_kind"],"; ".join(cr["allowed_option_meanings"]),cr["free_input_condition"],"review_needed","",""])
    (HERE / "screen_requests.md").write_text("# Weave QA manual candidate inputs\n\n" + "\n\n".join("## "+r["case_id"]+" — "+r["title"]+"\n\n"+r["message_text"]+("\n\nHistory (seed separately): "+json.dumps(r["history"],ensure_ascii=False) if r["history"] else "") for r in requests)+"\n",encoding="utf-8")
    files = ["requests.jsonl","gold.jsonl","agent1_inputs.jsonl","review.csv","screen_requests.md","prepare.py","README.md"]
    manifest = {
        "version":"0.1.0-candidate","status":"review_needed","cases":20,
        "blind_count":0,"human_approved_count":0,"retrieval_index_allowed":False,
        "formal_scoring":False,"paid_calls":0,"role_fixtures_ready":False,
        "project_id":snapshot["project_id"],"baseline":snapshot["baseline"],
        "blind_archive_path":BLIND,"blind_archive_contents_verified":False,
        "related_family_groups":[["CL-WV-CAND-"+n for n in group] for group in FAMILIES],
        "files_sha256":{name:sha(HERE/name) for name in files},
        "sources_sha256":{str(p.relative_to(ROOT)):sha(p) for p in (SOURCE,RATES)},
        "limitations":["actual QA DB not reverified","independent family audit not complete","A1/A2 fixed outputs not built","role fixture provider not generalized","multiturn requires run state and answers adapter","search fault requires isolated adapter"]
    }
    (HERE / "manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"requests":len(requests),"gold":len(gold),"dto_projection":len(payloads),"paid_calls":0,"status":"review_needed"},ensure_ascii=False))
    
if __name__ == "__main__":
    prepare()

"""Evaluation runner. CLI is offline only until pilot approval/wiring.

Uses the real legacy Clarifier and Supervisor decision function. No upstream
agent execution, no remote Jira/Backend, and no model construction by default.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from time import perf_counter

from .clients import RoleRouter, digest
from .dataset import DATA, ROOT, load_cases, materialize, validate, sha256


class FixtureUnavailable(RuntimeError):
    pass


class ScriptedClient:
    """Offline smoke response, NOT a prediction or a quality baseline."""
    def __init__(self, trace, *, fail_writer=False):
        self.trace = trace
        self.fail_writer = fail_writer
        self.max_tokens = 12000

    def complete_structured(self, **kw):
        tool = kw["tool_name"]
        row = {"tool": tool, "system": kw["system"], "user": kw["user"],
               "schema_hash": digest(kw["schema"].model_json_schema()),
               "status": "fixture", "origin": "offline_script"}
        self.trace.append(row)
        if tool == "plan_evidence_search":
            result = {"searches": []}
        elif tool == "write_pm_questions":
            if self.fail_writer:
                row["status"] = "fixture_error"
                raise RuntimeError("scripted writer failure")
            result = {"questions": []}
        elif tool == "decide_clarification":
            payload = json.loads(kw["user"])
            result = {"decisions": [{"gap_id": g["gap_id"], "action": "DEFER", "block_level": "item",
                "gap_type": "implementation_detail", "answer_owner": "technical_owner", "answerability": "low",
                "materiality": "medium", "reason": "오프라인 연결 검증용 고정 판정이며 품질 예측이 아닙니다."} for g in payload["gaps"]]}
        elif tool == "write_confirmed_questions":
            payload = json.loads(kw["user"])
            result = {"questions": [{"gap_id": g["gap_id"], "question": g["missing"].rstrip(".?") + "에 대해 알려주시겠어요?"}
                                    for g in payload["confirmed_ask"]]}
        elif tool == "choose_next_action":
            payload = json.loads(kw["user"].split("\n이전", 1)[0])
            allowed = payload["allowed_actions"]
            if "assess_scope" in allowed:
                args = {"item_ids": payload["assess_scope_item_ids"]}
                if payload["state"].get("scope") and not payload["state"].get("answer_pending_review"):
                    args["focus"] = "계약 조건·제외 범위 확인"
                result = {"action": "assess_scope", "args": args, "reason": "고정 상류 fixture 재생"}
            elif "link_quote" in allowed:
                result = {"action": "link_quote", "args": {"quote_item_id": payload["unlinked_quote_item_ids"][0], "item_ids": payload["link_quote_target_item_ids"]}, "reason": "오프라인 견적 대상 연결"}
            elif "estimate_impact" in allowed:
                result = {"action": "estimate_impact", "args": {"item_ids": payload["estimate_impact_item_ids"]}, "reason": "오프라인 영향 산정"}
            elif "draft_documents" in allowed:
                result = {"action": "draft_documents", "args": {"item_ids": payload["draft_documents_item_ids"], "kind": "negotiation_email"}, "reason": "부분 replay 문서 생성 전 경계"}
            else:
                result = {"action": "hold", "args": {}, "reason": "오프라인 대기"}
        elif tool == "submit_impact":
            payload = json.loads(kw["user"].split("\n", 1)[0])
            numbers = [t["number"] for t in payload["targets"]]
            if "Activity" in kw["schema"].__name__:
                lines = [{"task": "오프라인 합성 API 작업", "item_numbers": numbers, "role": "BE",
                          "assumption": "합성 시간 fixture", "rationale": "모델 성능 평가가 아닌 연결 검증",
                          "activities": [{"name": "응답 필드 수정", "deliverable": "합성 변경", "low_hours": 1,
                                          "base_hours": 2, "high_hours": 3, "quantity": "1건", "hours_reason": "오프라인 고정값",
                                          "low_condition": "단순", "high_condition": "복잡", "evidence_refs": []}]}]
                result = {"estimates": [{"item_numbers": numbers, "status": "draft", "lines": lines}]}
            elif "test_effort_rules" in payload and payload["test_effort_rules"]["rules"]:
                rules = payload["test_effort_rules"]["rules"]
                lines = [{"task": r.get("description", k)[:150], "item_numbers": numbers, "role": r["role"],
                          "rule_id": k, "md": r.get("md", 1), "assumption": "오프라인 합성 기준"} for k, r in rules.items()]
                result = {"estimates": [{"item_numbers": numbers, "status": "draft", "lines": lines}]}
            else:
                result = {"estimates": [{"item_numbers": numbers, "status": "not_estimable", "reason": "오프라인 고정 근거 부족", "lines": []}]}
        else:
            raise FixtureUnavailable("no offline scripted response for " + tool)
        row["output"] = result
        from app.llm.base import LlmResult, Usage
        return LlmResult(parsed=kw["schema"].model_validate(result), usage=Usage(), latency_ms=0,
                         provider="offline", model_id="scripted", retried=False)


class FixedEvidence:
    """Read only the case's tool snapshots, never the actual integrations."""
    def __init__(self, snapshots, events):
        self.snapshots = deepcopy(snapshots)
        self.events = events
        self.evidence = {}

    def search(self, query):
        rows = [s for s in self.snapshots if s["tool"] == "search_docs"]
        if not rows:
            self.events.append({"tool": "search_docs", "status": "fixture_absent", "query": query})
            return []
        row = rows[0]
        self.events.append({"tool": "search_docs", "status": row["status"], "query": query})
        if row["status"] != "ok":
            raise FixtureUnavailable("scripted doc search failure")
        return deepcopy(row["results"])

    def epic_titles(self):
        return []

    def for_query(self, query, preferred=None):
        from schema.schemas import EvidenceRef
        rows = [s for s in self.snapshots if s["tool"] == "get_jira_issue"]
        self.events.append({"tool": "jira_snapshot", "query": query, "preferred": preferred,
                            "status": rows[0]["status"] if rows else "fixture_absent"})
        if not rows or rows[0]["status"] != "ok":
            return []
        candidates = []
        for r in rows[0]["results"]:
            ref = r["key"]
            self.evidence[ref] = EvidenceRef(source_type="activity", system="jira", ref=ref,
                                             title=r["title"], snapshot_hash=digest(r))
            candidates.append({"ref": ref, "source": "activity",
                               "snippet": r["title"] + " · " + r["status"]})
        return candidates


def _coordination(inp):
    from app.orchestration.run_coordination import CoordinationState, PMQuestion
    questions = []
    for h in inp["history"]:
        g = next((g for g in inp["candidate_gaps"]
                  if g["slot"] == h["slot"] and set(g["item_ids"]) == set(h["item_ids"])), None)
        if g is None:
            raise FixtureUnavailable("history has no matching stage/target fixture")
        questions.append(PMQuestion(question_id=h["question_id"], field=h["slot"], slot=h["slot"],
                       item_ids=h["item_ids"], text=h["text"], stage=g["stage"], target=g.get("target") or "pm",
                       blocking=g["blocking"], status=h.get("status", "resolved"),
                       answer=h.get("answer"), disposition=h.get("disposition")))
    return CoordinationState(questions=questions)


def run_isolated(inp, clients, *, draft_mode=True, ask_new=True, gate_context=None):
    """Actual legacy Clarifier; output is coordination state, not Gate actions."""
    from app.orchestration.clarifier import Clarifier
    from app.orchestration.run_supervisor import as_draft
    from schema.schemas import InfoGap
    gaps = [InfoGap.model_validate(g) for g in inp["candidate_gaps"]]
    before = _coordination(inp)
    events = []
    evidence = FixedEvidence(inp["tool_snapshots"], events)
    activity = evidence if any(s["tool"] == "get_jira_issue" for s in inp["tool_snapshots"]) else None
    router = RoleRouter(clients)
    started = perf_counter()
    clarifier = Clarifier(router, search=evidence.search, activity=activity, require_choices=draft_mode)
    result = clarifier.reconcile(
        before.model_copy(deep=True), gaps, item_text={i["item_id"]: i["text"] for i in inp["items"]},
        evidence_context=lambda: {"message_text": inp["request"]["message_text"], **(gate_context or {})},
        ask_new=ask_new)
    if draft_mode:
        result = as_draft(before, result)
    old = {q.question_id for q in before.questions}
    return {"coordination": result.model_dump(mode="json"),
            "gate_decisions": clarifier.last_decisions,
            "new_questions": [q.model_dump(mode="json") for q in result.questions if q.question_id not in old],
            "tool_events": events, "latency_ms": round((perf_counter()-started)*1000),
            "scope": "legacy_isolated_coordination_not_full_run",
            "input_hash": digest(inp)}


def run_supervisor_role(fixture, client):
    """Actual decision step, no dispatch. Full state must be supplied/validated."""
    from app.orchestration.decision import choose_action
    mandatory = {"state_summary", "allowed_actions", "item_ids"}
    optional = {"question_ids", "scope_item_ids", "assessed_item_ids", "estimate_item_ids",
                "unlinked_quote_ids", "all_scope_item_ids"}
    if not mandatory <= fixture.keys() or not fixture.keys() <= mandatory | optional:
        raise FixtureUnavailable("incomplete or unexpected supervisor fixture")
    if not isinstance(fixture["state_summary"], dict):
        raise FixtureUnavailable("invalid supervisor state")
    kw = {k: set(v) if k != "state_summary" and v is not None else deepcopy(v) for k, v in fixture.items()}
    result = choose_action(client, **kw)
    return result.model_dump(mode="json")


def read_role_fixture(path, role, *, case_id, approved=False):
    """Typed fixture envelope. No fallback to live upstream tools."""
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if value.get("case_id") != case_id or value.get("role") != role:
        raise FixtureUnavailable("fixture identity mismatch")
    if role not in {"agent3", "supervisor"}:
        raise FixtureUnavailable("unsupported role fixture")
    if value.get("input_hash") != digest(value["input"]):
        raise FixtureUnavailable("fixture hash mismatch")
    if approved and (value.get("review_status") != "approved" or not value.get("review_record")):
        raise FixtureUnavailable("unreviewed role fixture")
    return deepcopy(value["input"])


def smoke(case, data):
    inp = materialize(case, data)
    trace = []
    stub = ScriptedClient(trace, fail_writer=any(
        s["tool"] == "question_writer" and s["status"] == "error" for s in inp["tool_snapshots"]))
    try:
        output = run_isolated(inp, {"search": stub, "writer": stub})
        status = "ok"
    except Exception as exc:
        output, status = {"error_type": type(exc).__name__, "error": str(exc)}, "error"
    return {"case_id": case["case_id"], "family_id": case["family_id"], "mode": "offline_smoke",
            "origin": "scripted_not_model", "status": status, "input_hash": digest(inp),
            "output": output, "trace": trace, "paid_calls": 0}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=DATA)
    ap.add_argument("--mode", choices=["validate-only", "offline-smoke", "offline-replay"], default="validate-only")
    ap.add_argument("--cases", help="comma-separated dev case IDs")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    report = validate(args.data)
    cases = load_cases(args.data / "cases.jsonl")
    if args.cases:
        wanted = set(args.cases.split(","))
        if not wanted <= {c["case_id"] for c in cases}:
            ap.error("unknown case ID")
        cases = [c for c in cases if c["case_id"] in wanted]
    result = {"mode": args.mode, "created_at": datetime.now(timezone.utc).isoformat(),
              "dataset": report, "selected": [c["case_id"] for c in cases], "paid_calls": 0,
              "formal_scoring": False}
    source_paths = sorted({p for base in (ROOT/"app", ROOT/"schema", ROOT/"eval/clarifier")
                           for p in base.rglob("*.py")} | {ROOT/"requirements.txt"})
    files = {str(p.relative_to(ROOT)): sha256(p) for p in source_paths}
    result["source_manifest"] = {"files_sha256": files, "structure_hash": digest(files),
        "dataset_manifest_sha256": sha256(args.data/"manifest.json"),
        "role_manifest_sha256": sha256(args.data/"roles/manifest.json") if (args.data/"roles/manifest.json").exists() else None}
    if args.mode == "offline-smoke":
        from .dependencies import no_network
        with no_network():
            result["runs"] = [smoke(c, args.data) for c in cases]
    elif args.mode == "offline-replay":
        from .role_fixtures import load_fixtures
        from .replay import offline_replay
        fixtures = {f["case_id"]: f for f in load_fixtures(args.data / "roles")}
        result["runs"] = [offline_replay(fixtures[c["case_id"]]) for c in cases]
    if args.out:
        # Never overwrite evidence from earlier runs.
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in result.items() if k not in {"runs", "source_manifest"}}, ensure_ascii=False, indent=2))
    if "runs" in result:
        failed = [r["case_id"] for r in result["runs"] if r["status"] != "ok"]
        print(json.dumps({"smoke_failures": failed}, ensure_ascii=False))
        return 1 if failed else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

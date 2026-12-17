"""Frozen A1/A2 and downstream dependencies. Offline construction, no inference.

Synthetic preconditions are explicitly distinct from recovered business facts.
Gold Clarifier actions, expected questions and future answers are never read.
"""
from copy import deepcopy
import json
from pathlib import Path

from .clients import digest
from .dataset import DATA, ROOT, load_cases, load_jsonl, materialize, sha256
from .run import FixtureUnavailable

ROLE_DATA = DATA / "roles"
KB = ROOT / "data/kb"
PROJECT_SNAPSHOTS_PATH = ROLE_DATA / "project_snapshots.json"


def _clean(value):
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if k != "gold_origin"}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def build_fixture(case, inp=None):
    from schema.schemas import Agent1Input, Agent1Output, Agent2Output, Assessment, Context, Evidence, Item, InfoGap
    from app.agents.agent3.contracts import ProvisionalAgent3Input
    from app.agents.agent2.orchestrator_adapter import SCOPE_INTENTS
    from app.agents.target_guard import blocked_target_ids
    from app.agents.agent3 import prompts
    from app.kb.backend_rates import to_card

    inp = deepcopy(inp) if inp is not None else materialize(case)
    ref = case.get("upstream_fixture_ref")
    cid = case["case_id"]
    if ref:
        row = next(r for r in load_jsonl(ROOT / ref["path"]) if r["case_id"] == ref["case_id"])
        a1in = Agent1Input.model_validate(_clean(row["agent1_input"]))
        a1 = Agent1Output.model_validate(_clean(row["agent1_gold"]))
        a2 = Agent2Output.model_validate(_clean(row["agent2_gold"]))
        origin = "existing_chain_draft_not_model_output"
        # The isolated R1 aliases refer to the first actual feature, never a constraint.
        features = [i for i in a1.items if i.item_type not in {"constraint", "deadline", "dependency"}]
        aliases = {i["item_id"]: features[n].item_id for n, i in enumerate(inp["items"])}
        ctx = a1in.context
        baselines = json.loads((KB / "baselines.json").read_text())["baselines"]
        baseline = deepcopy(baselines[ctx.baseline_id])
        docs = {d["doc_id"]: d for d in load_jsonl(KB / "documents.jsonl") if d["doc_id"] in baseline["document_ids"]}
        sections = [s for s in load_jsonl(KB / "sections.jsonl") if s["doc_id"] in docs]
    else:
        ctx = Context(project_id=f"P-EVAL-{cid}", case_id=cid, request_revision=1,
                      baseline_id=f"BL-EVAL-{cid}", baseline_as_of="2026-12-16", analysis_id=f"AN-{cid}")
        a1in = Agent1Input(context=ctx, message_text=inp["request"]["message_text"],
                           received_at="2026-12-16T00:00:00Z", sender_role="synthetic_eval")
        aliases = {i["item_id"]: f"{cid}-{i['item_id']}" for i in inp["items"]}
        items = [Item(item_id=aliases[i["item_id"]], case_id=cid, display_no=i["item_id"],
                      item_type="function", intent="change_request", text=i["text"], spans=[], inferred=False)
                 for i in inp["items"]]
        a1 = Agent1Output(context=ctx, status="READY", items=items)
        a2 = Agent2Output(context=ctx, status="READY_FOR_REVIEW", assessments=[
            Assessment(item_id=i.item_id, label="unclear", rationale="계약 근거 미제공: 합성 입력의 미확정 판단",
                       evidence_level="none", evidence=[], missing_info=["승인된 계약 근거 필요"]) for i in items])
        baseline = {"project_id": ctx.project_id, "as_of": ctx.baseline_as_of, "document_ids": []}
        docs, sections = {}, []
        origin = "synthetic_upstream_precondition_not_model_output"

    candidates = deepcopy(inp["candidate_gaps"])
    for g in candidates:
        g["item_ids"] = [aliases[i] for i in g["item_ids"]]
    from schema.schemas import Answer
    if inp["history"]:
        a1in.answers = [Answer(answer_id=f"FIXED-{cid}-answer-{n}", question_id=h["question_id"],
            text=h["answer"], answered_by="pm", answered_at="2026-12-16T00:00:00Z", verified=False)
            for n, h in enumerate(inp["history"]) if h.get("answer") is not None]
    # Preserve planned candidate defects, including legacy must-ask promotion.
    for stage, output in [("agent1", a1), ("agent2", a2)]:
        output.gaps = [InfoGap.model_validate(g) for g in candidates if g["stage"] == stage] or output.gaps
        output.meta.model = "offline:fixed-upstream"
        output.meta.result_id = f"FIXED-{cid}-{stage}"
    a3_candidates = [g for g in candidates if g["stage"] == "agent3"]
    a2.context = a1in.context
    blocked = blocked_target_ids(a1)
    items = [i for i in a1.items if i.item_type not in {"constraint", "deadline", "dependency"}]
    constraints = [i for i in a1.items if i not in items]
    targets = [i.item_id for i in items if i.intent == "change_request" and i.item_id not in blocked]

    def attach_synthetic_out_of_scope(scope_obj, target_ids, title, quote, rationale):
        doc_id = f"SOW-EVAL-{cid}"
        docs[doc_id] = {"doc_id": doc_id, "project_id": ctx.project_id, "version": "1.0", "doc_type": "sow", "title": title}
        if not any(s["doc_id"] == doc_id and s["section_id"] == "EVAL-1" for s in sections):
            sections.append({"doc_id": doc_id, "section_id": "EVAL-1", "text": quote})
        if doc_id not in baseline["document_ids"]:
            baseline["document_ids"].append(doc_id)
        for a in scope_obj.assessments:
            if a.item_id in target_ids:
                a.label, a.evidence_level, a.missing_info = "out_of_scope", "strong", []
                a.evidence = [Evidence(doc_id=doc_id, doc_version="1.0", section_id="EVAL-1", quote=quote,
                                       role="basis", match_type="direct", verified=True)]
                a.rationale = rationale

    card_id = "RC-SYNTH-2026H2-v1"
    card = json.loads((KB / "rate_cards.json").read_text())["rate_cards"][card_id]
    project_snaps = json.loads(PROJECT_SNAPSHOTS_PATH.read_text(encoding="utf-8")) if PROJECT_SNAPSHOTS_PATH.exists() else {}
    schedules_kb = json.loads((KB / "schedules.json").read_text(encoding="utf-8")).get("schedules", {}) if (KB / "schedules.json").exists() else {}
    synthetic_grade = cid in {"CL-DEV-014", "CL-DEV-020"} or any(g["slot"].startswith("rate_grade_") for g in a3_candidates)
    wbs_cases = {"CL-DEV-CR02", "CL-DEV-012", "CL-DEV-013", "CL-DEV-017", "CL-DEV-018", "CL-DEV-019"}
    workbook_data = deepcopy((project_snaps.get("monomarket") or {}).get("workbook")) if project_snaps else None
    schedule_data = deepcopy(schedules_kb.get(ctx.project_id) or schedules_kb.get("P-COM-101") or {})
    if synthetic_grade:
        card_id = "RC-EVAL-SYNTH-GRADED"
        card = to_card({"hoursPerMd": 8, "roleRates": [
            {"roleRateId": "eval-be-mid", "jobRoleCode": "BE", "grade": "MID", "internalRate": 340000, "sellingRate": 500000},
            {"roleRateId": "eval-be-junior", "jobRoleCode": "BE", "grade": "JUNIOR", "internalRate": 260000, "sellingRate": 330000}]})
        attach_synthetic_out_of_scope(
            a2, set(targets), "합성 등급 검증 전제",
            "이 평가용 신규 API는 최초 계약 범위에서 제외한다.",
            "합성 단가 등급 테스트의 범위 제외 전제; 실제 계약 판단 아님",
        )
    elif cid == "CL-DEV-CR02" and "weave_qa" in project_snaps:
        card_id = "RC-WV-EVAL-v1"
        wv_roles = project_snaps["weave_qa"]["rate_card_roles"]
        card = to_card({"hoursPerMd": 8, "roleRates": [
            {"roleRateId": f"wv-{r['role'].lower()}-{r['grade'].lower()}", "jobRoleCode": r["role"],
             "grade": r["grade"], "internalRate": r["internal_rate"], "sellingRate": r["selling_rate"]}
            for r in wv_roles]})
        workbook_data = deepcopy(project_snaps["weave_qa"]["workbook"])
    elif cid == "CL-DEV-012" and "tripbranch" in project_snaps:
        card_id = "RC-TB-EVAL-v1"
        tb_roles = project_snaps["tripbranch"]["rate_card_roles"]
        card = to_card({"hoursPerMd": 8, "roleRates": [
            {"roleRateId": f"tb-{r['role'].lower()}-{r['grade'].lower()}", "jobRoleCode": r["role"],
             "grade": r["grade"], "internalRate": r["internal_rate"], "sellingRate": r["selling_rate"]}
            for r in tb_roles]})
        workbook_data = deepcopy(project_snaps["tripbranch"]["workbook"])
    elif cid.startswith("CL-BLD-") and cid.endswith(("TB",)) and "tripbranch" in project_snaps:
        card_id = "RC-TB-EVAL-v1"
        tb_roles = project_snaps["tripbranch"]["rate_card_roles"]
        card = to_card({"hoursPerMd": 8, "roleRates": [
            {"roleRateId": f"tb-{r['role'].lower()}-{r['grade'].lower()}", "jobRoleCode": r["role"],
             "grade": r["grade"], "internalRate": r["internal_rate"], "sellingRate": r["selling_rate"]}
            for r in tb_roles]})
        workbook_data = deepcopy(project_snaps["tripbranch"]["workbook"])
    elif cid in wbs_cases or (not ref and cid not in {"CL-DEV-009", "CL-DEV-010", "CL-DEV-011", "CL-DEV-015"}):
        card_id = "RC-EVAL-SYNTH-WBS"
        card = to_card({"hoursPerMd": 8, "roleRates": [
            {"roleRateId": f"eval-{r.lower()}-mid", "jobRoleCode": r, "grade": "MID", "internalRate": 320000, "sellingRate": 480000}
            for r in ("PM", "UX", "FE", "BE", "QA")]})

    # Synthetic cases without a contract_evidence/target_missing premise get an
    # explicit synthetic out_of_scope precondition so partial_replay reaches their
    # real Clarifier/A3 scenario instead of triggering spurious scope_missing.
    replay_out_of_scope_cases = {
        "CL-DEV-012", "CL-DEV-013", "CL-DEV-015", "CL-DEV-016",
        "CL-DEV-017", "CL-DEV-018", "CL-DEV-019",
    }
    if not ref and not synthetic_grade and (
        cid in replay_out_of_scope_cases
        or (cid.startswith("CL-BLD-") and not any(g["stage"] == "agent2" or g["slot"] in {"scope_missing", "request_target", "target_identity"} for g in candidates))
    ):
        attach_synthetic_out_of_scope(
            a2, set(targets), "합성 사전 견적 범위 전제",
            "이 평가용 변경 요청 항목은 기존 계약 범위에서 제외되어 별도 견적 대상으로 본다.",
            "합성 평가용 범위 제외 전제; 실제 계약 판단 아님",
        )

    version = prompts.prompt_version_for_card(card)
    a3_scope = a2.model_copy(deep=True)
    # For standalone Agent 3 role comparison, cases whose partial_replay keeps
    # unclear contract scope (e.g. CR-02, 010) still receive an explicit A3-only
    # synthetic out_of_scope precondition so LlmAgent3 actually executes.
    synthetic_a3_role_precondition = False
    if targets and any(a.item_id in set(targets) and a.label == "unclear" for a in a3_scope.assessments):
        if cid in {"CL-DEV-CR02", "CL-DEV-010"} or cid.startswith("CL-BLD-"):
            synthetic_a3_role_precondition = True
            attach_synthetic_out_of_scope(
                a3_scope, set(targets), "합성 Agent 3 단독 평가 범위 전제",
                "이 평가용 변경 요청 항목은 Agent 3 단독 공수 산정 비교를 위해 계약 범위 제외로 가정한다.",
                "합성 Agent 3 단독 평가용 범위 제외 전제; partial_replay/실제 계약 판단 아님",
            )
    item_ids = {i.item_id for i in items}
    # Same projection as RunSupervisorRuntime._agent3_input: constraint questions
    # remain in upstream/Clarifier context, not invalid foreign A3 target refs.
    a3_scope.questions = [q for q in a3_scope.questions if not q.item_ids or set(q.item_ids) <= item_ids]
    a3_input = ProvisionalAgent3Input(context=ctx, items=items, constraints=constraints,
        a2_result=a3_scope, received_at=a1in.received_at, rate_card_id=card_id, target_item_ids=targets, answers=a1in.answers,
        request_text=a1in.message_text)
    from app.integrations.work_activity.models import WorkActivitySnapshot, JiraIssue, PullRequest, Commit
    issues = [JiraIssue.model_validate(r) for s in inp["tool_snapshots"]
              if s["tool"] == "get_jira_issue" and s["status"] == "ok"
              for r in s["results"] if r["key"].split("-", 1)[0] in s.get("allowed_projects", [])]
    prs = [PullRequest.model_validate(r) for s in inp["tool_snapshots"]
           if s["tool"] == "search_pull_requests" and s["status"] == "ok"
           for r in s.get("results", [])]
    commits = [Commit.model_validate(r) for s in inp["tool_snapshots"]
               if s["tool"] == "list_commits" and s["status"] == "ok"
               for r in s.get("results", [])]
    if cid == "CL-DEV-012" and not prs:
        tb_syn = json.loads((ROOT / "data/work_activity/tripbranch-synthetic.json").read_text(encoding="utf-8"))
        prs = [PullRequest.model_validate(p) for p in tb_syn.get("pull_requests", []) if "TRIP-101" in p.get("issue_keys", [])]
        commits = [Commit.model_validate(c) for c in tb_syn.get("commits", [])]
    elif cid == "CL-DEV-CR02" and not prs and "weave_qa" in project_snaps:
        prs = [PullRequest.model_validate(p) for p in project_snaps["weave_qa"].get("public_prs", [])]
    if issues or prs or commits:
        a3_input.work_activity = WorkActivitySnapshot.build(
            fetched_at="2026-12-16T00:00:00Z", issues=issues, pull_requests=prs, commits=commits)
    checks = []
    for scope_obj in (a2, a3_scope):
        for a in scope_obj.assessments:
            for ev in a.evidence:
                checks.append({"doc_id": ev.doc_id, "section_id": ev.section_id, "quote": ev.quote,
                    "verified": any(s["doc_id"] == ev.doc_id and s["section_id"] == ev.section_id
                                    and ev.quote in s["text"] for s in sections)})
    checks = list({(c["doc_id"], c["section_id"], c["quote"]): c for c in checks}.values())
    from app.agents.agent3.effort import load_effort_rules
    dependencies = {"agent3_input": a3_input.model_dump(mode="json"), "rate_card": card,
        "baselines": {ctx.baseline_id: baseline}, "documents": docs, "sections": sections,
        "workbook": workbook_data, "schedule": schedule_data, "prompt_version": version,
        "prompt_sha256": sha256(prompts.PROMPT_DIR / f"{version}.txt"),
        "effort_rules": load_effort_rules(),
        "quote_checks": checks, "superseded_baselines": {},
        "calc_policy": json.loads((KB / "calc_policy.json").read_text()),
        "calculation_responses": json.loads((ROOT / "data/fixtures/backend_calculations.json").read_text())["responses"],
        "work_activity": a3_input.work_activity.model_dump(mode="json") if a3_input.work_activity else None}
    scoped = {i.item_id for i in items if i.intent in SCOPE_INTENTS}
    quote_ids = sorted(i.item_id for i in items if i.intent == "estimate_request")
    supervisor = {"state_summary": {"items": [i.model_dump(mode="json") for i in items],
        "message_text": a1in.message_text, "scope": a2.model_dump(mode="json"), "impact": None,
        "answers": [], "quote_links": {}, "pm_judgments": {}, "needs": []},
        "allowed_actions": ["hold", "estimate_impact"] if targets else ["hold", "draft_documents"],
        "item_ids": sorted({i.item_id for i in items}), "scope_item_ids": [],
        "all_scope_item_ids": sorted(scoped), "assessed_item_ids": sorted(scoped),
        "estimate_item_ids": targets, "unlinked_quote_ids": []}
    if quote_ids and scoped:
        supervisor["unlinked_quote_ids"] = quote_ids
        supervisor["allowed_actions"] = ["hold", "link_quote"]
        supervisor["estimate_item_ids"] = []
    elif cid in {"CL-DEV-CR02", "CL-DEV-010", "CL-DEV-011", "CL-DEV-012"}:
        # Post-A3 more_evidence decision state: tests focus rule on assess_scope vs draft_documents(scope_response).
        need = {"kind": "more_evidence", "item_ids": sorted(targets or scoped), "topic": "계약 조건·제외 범위 확인", "blocking": True}
        supervisor["state_summary"]["impact"] = {"status": "NEEDS_INPUT", "estimates": [], "needs": [need]}
        supervisor["state_summary"]["needs"] = [need]
        supervisor["allowed_actions"] = ["hold", "assess_scope", "draft_documents"]
        supervisor["scope_item_ids"] = sorted(scoped)
    elif cid in {"CL-DEV-013", "CL-DEV-017"}:
        # not_estimable impact: tests scope_response vs erroneous negotiation_email choice.
        need = {"kind": "client_input", "item_ids": sorted(targets), "topic": "구현·정책 범위 확인 필요", "blocking": True}
        supervisor["state_summary"]["impact"] = {"status": "NEEDS_INPUT", "estimates": [{"item_ids": sorted(targets), "status": "not_estimable", "lines": []}], "needs": [need]}
        supervisor["state_summary"]["needs"] = [need]
        supervisor["allowed_actions"] = ["hold", "draft_documents"]
    elif cid in {"CL-DEV-014", "CL-DEV-020"}:
        # Draft effort lines present with grade pending: tests negotiation_email choice.
        need = {"kind": "client_input", "item_ids": sorted(targets), "topic": "BE 작업에는 어떤 등급의 인력이 투입되나요?", "blocking": True}
        supervisor["state_summary"]["impact"] = {"status": "NEEDS_INPUT", "estimates": [{"item_ids": sorted(targets), "status": "draft", "lines": [{"task": "API 구현", "item_ids": sorted(targets), "role": "BE", "md": 2.0}], "totals": None}], "needs": [need]}
        supervisor["state_summary"]["needs"] = [need]
        supervisor["allowed_actions"] = ["hold", "draft_documents"]
    elif cid == "CL-DEV-015":
        supervisor["state_summary"]["answer_pending_review"] = True
        supervisor["state_summary"]["answers"] = [{"question_id": "photo-limit", "text": "최대 3장"}]
        supervisor["allowed_actions"] = ["hold", "assess_scope", "estimate_impact"]
        supervisor["scope_item_ids"] = sorted(scoped)
    if blocked and not (item_ids - blocked):
        supervisor["allowed_actions"] = ["hold"]
    isolated = deepcopy(inp)
    isolated["items"] = [{"item_id": i.item_id, "text": i.text} for i in items]
    isolated["candidate_gaps"] = candidates
    for h in isolated["history"]:
        h["item_ids"] = [aliases[i] for i in h["item_ids"]]
    return {"case_id": case["case_id"], "family_id": case["family_id"], "review_status": "review_needed",
        "origin": origin, "synthetic_scope_precondition": synthetic_grade or (cid in replay_out_of_scope_cases),
        "synthetic_a3_role_precondition": synthetic_a3_role_precondition,
        "input": {"agent1_input": a1in.model_dump(mode="json"), "agent1_output": a1.model_dump(mode="json"),
                  "agent2_output": a2.model_dump(mode="json"), "agent3": dependencies,
                  "supervisor": supervisor, "coordination_input": isolated,
                  "a3_candidate_gaps": a3_candidates, "item_aliases": aliases}}


def build_all(destination=ROLE_DATA, *, cases=None, inputs_by_snapshot=None, extra_sources=()):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    if (destination / "manifest.json").exists():
        prev = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
        if prev.get("version") == "0.1.0" and not (destination / "manifest.previous-v0.1.0.json").exists():
            (destination / "manifest.previous-v0.1.0.json").write_text(
                json.dumps(prev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    case_list = list(cases) if cases is not None else load_cases()
    rows = [build_fixture(c, inp=(inputs_by_snapshot[c["context_snapshot_ref"]] if inputs_by_snapshot else None)) for c in case_list]
    # Store shared calculator response table once, not N copies.
    responses = rows[0]["input"]["agent3"].pop("calculation_responses")
    (destination / "calculation_responses.json").write_text(json.dumps(responses, ensure_ascii=False)+"\n")
    for row in rows:
        row["input"]["agent3"].pop("calculation_responses", None)
        row["input_hash"] = digest(row["input"])
    path = destination / "fixtures.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in rows), encoding="utf-8")
    sources = {"eval/dataset/clarifier/cases.jsonl", "eval/dataset/clarifier/snapshots/inputs.jsonl",
               "eval/clarifier/role_fixtures.py", "data/fixtures/backend_calculations.json",
               "data/templates/impact-workbook-example.xlsx", "data/work_activity/tripbranch-synthetic.json",
               "eval/dataset/clarifier/roles/project_snapshots.json"} if cases is None else {
               "eval/clarifier/role_fixtures.py", "data/fixtures/backend_calculations.json",
               "data/templates/impact-workbook-example.xlsx", "data/work_activity/tripbranch-synthetic.json",
               "eval/dataset/clarifier/roles/project_snapshots.json", *extra_sources}
    sources.update(f"data/kb/{p}" for p in ["baselines.json", "documents.jsonl", "sections.jsonl", "schedules.json", "rate_cards.json", "calc_policy.json", "effort_rules.json", "effort_example_rules.json", "effort_general_rules.json"])
    sources.update(c["upstream_fixture_ref"]["path"] for c in case_list if c.get("upstream_fixture_ref"))
    sources.update(f"app/agents/agent3/prompts/{r['input']['agent3']['prompt_version']}.txt" for r in rows)
    manifest = {"version": "0.1.1" if cases is None else "0.1.0", "cases": len(rows), "human_approved": 0,
                "files_sha256": {p: sha256(destination / p) for p in ["fixtures.jsonl", "calculation_responses.json"]},
                "sources_sha256": {p: sha256(ROOT / p) if (ROOT / p).exists() else sha256(Path(p)) for p in sorted(sources)}}
    (destination / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+"\n")
    return rows


def load_fixtures(data=ROLE_DATA):
    data = Path(data)
    manifest = json.loads((data / "manifest.json").read_text())
    for p, h in manifest["files_sha256"].items():
        if sha256(data / p) != h:
            raise FixtureUnavailable(f"role fixture drift: {p}")
    for p, h in manifest["sources_sha256"].items():
        if sha256(ROOT / p) != h:
            raise FixtureUnavailable(f"role source drift: {p}")
    rows = load_jsonl(data / "fixtures.jsonl")
    if len(rows) != manifest["cases"] or len({r["case_id"] for r in rows}) != len(rows):
        raise FixtureUnavailable("role fixture count/identity mismatch")
    responses = json.loads((data / "calculation_responses.json").read_text())
    for row in rows:
        if digest(row["input"]) != row["input_hash"]:
            raise FixtureUnavailable("role input hash mismatch")
        row["input"]["agent3"]["calculation_responses"] = deepcopy(responses)
    return rows


if __name__ == "__main__":
    print(json.dumps({"built": len(build_all()), "path": str(ROLE_DATA), "paid_calls": 0}))

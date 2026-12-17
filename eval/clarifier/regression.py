"""Real-request Dev regressions (Slack / GitHub admin integration), separate from Dev20 and Blind.

Built offline from the frozen Weave QA baseline copy (staffing tables removed,
signatory names masked). GitHub uses the *recorded* product Agent1/Agent2
outputs of Weave QA CR-01; the Slack request has no recorded upstream output, so
its Agent2 scope is a synthetic precondition citing the same FSP clause the
product cited (FSP-WV-001 B1-00084, WV-F17). Labels are policy drafts
(review_needed), never human-approved gold. No API calls.

    python -m eval.clarifier.regression      # writes eval/dataset/clarifier_regression/
"""
from contextlib import contextmanager
from copy import deepcopy
import json
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

from .clients import digest
from .dataset import ROOT, sha256

REG = ROOT / "eval/dataset/clarifier_regression"
BASE = REG / "weave_qa_baseline.json"
PLAN = "docs/orchestration/clarifier-improvement-plan.md"
CARD_ID = "RC-WV-EVAL-v1"

SLACK_REQUEST = "관리자 연동에 슬랙도 추가 가능할까요? 슬랙의 메신저도 변경요청으로 가져올 수 있게 연결 하고 싶어요"
# What the product actually published for this request (user-provided screen, 2026-12-16).
SLACK_PRODUCT_QUESTION = {
    "text": "Slack 메시지는 어떻게 변경요청으로 가져오면 될까요?", "policy": "필수 확인 · 최종 검토 전",
    "reason": "메시지 가져오기 기능의 범위를 정하는 데 필요합니다.",
    "assumption": "사용자가 Slack 메시지를 골라 기존 변경요청으로 가져오는 방식으로 추정합니다.",
    "choices": ["사용자가 Slack에서 메시지를 골라 가져오기", "선택한 채널의 메시지를 자동으로 가져오기"],
    "evidence": "FSP-WV-001-v1.0 · B1-00084"}


def gold(sid, kind, actions, policy, block, owner, reason, *, items=("R1",), intent=None, assumption=None):
    return {"semantic_id": sid, "item_refs": list(items), "gap_type": kind, "expected_actions": actions.split("/"),
            "question_policy": policy, "expected_block_level": block, "answer_owner": owner, "reason": reason,
            "accepted_question_intent": intent, "acceptable_assumption": assumption,
            "decider": "client" if owner == "client" else "ai",
            "label_basis": [{"path": PLAN, "locator": "§3.1–3.5"}], "evidence_refs": []}


def candidate(slot, text, *, stage="agent3", items=("R1",), blocking=True, target="pm", resolvers=("pm",), options=()):
    return {"gap_id": f"fixture-{stage}-{slot}", "stage": stage, "item_ids": list(items), "slot": slot,
            "missing": text, "impact": "평가용 고정 후보", "blocking": blocking, "target": target,
            "assumption_if_unknown": None, "resolvable_by": list(resolvers), "suggested_options": list(options),
            "question_id": f"q-{stage}-{slot}"}


def _baseline():
    return json.loads(BASE.read_text(encoding="utf-8"))


def _search_rows(base, section_ids):
    by = {c["section_id"]: c for c in base["chunks"]}
    return [{"doc_id": by[s]["doc_id"], "section_id": s, "text": by[s]["text"]} for s in section_ids if s in by]


def cases():
    base = _baseline()
    gh_request = base["recorded_cr01"]["request_text"]
    # Fixed lookup results for INVESTIGATE: the clauses a contract search returns
    # for these requests (WV-F15 Jira shared read, WV-F16 GitHub, WV-F17 Slack, CO-01).
    lookup = [{"tool": "search_docs", "status": "ok", "error": None, "attempts": 1, "additional_searches_remaining": 0,
               "results": _search_rows(base, ["B1-00083", "B1-00084", "B1-00003", "B1-00006"])}]
    gh = {"case_id": "CL-REG-GH01", "family_id": "weave-qa-cr01-github-admin", "request": gh_request,
          "origin": "recorded_product_request_and_upstream_outputs (Weave QA CR-01)",
          "items": [{"item_id": "R1", "text": "GitHub 관리자 연동 공유"}, {"item_id": "R2", "text": "GitHub PR 생성"}],
          "gold": [
              gold("effort_condition_file_count", "implementation_detail", "ASSUME/INVESTIGATE/IGNORE", "must_not_ask", "none", "agent",
                   "수정 파일 수는 고객이 아니라 AI가 추정할 기술 값이다."),
              gold("github_auth_method", "implementation_detail", "INVESTIGATE/ASSUME", "must_not_ask", "none", "technical_owner",
                   "GitHub App/OAuth 방식은 공식 기술 문서와 기존 구조로 AI가 조사한다."),
              gold("jira_shared_reuse", "existing_system_state", "INVESTIGATE/ASSUME", "must_not_ask", "none", "technical_owner",
                   "Jira 공용 조회 구현 재사용 가능성은 기존 코드·작업 이력으로 조사한다."),
              gold("contract_inclusion", "contract_evidence", "RESOLVE", "must_not_ask", "none", "agent",
                   "WV-F16과 CO-01이 GitHub 공용·쓰기를 별도 승인 대상으로 명시한다."),
              gold("requested_deadline", "schedule", "RESOLVE/ASSUME", "must_not_ask", "none", "agent",
                   "12월 18일은 고객이 묻는 가능 여부이며 산정 결과로 답한다."),
              gold("pr_creation_scope", "business_intent", "ASK/ASSUME", "optional", "none", "client",
                   "PR 생성 자동화 범위는 고객 결정이지만 예비 산정은 가정으로 가능하다.", items=("R2",),
                   intent="PR 생성 지원 범위", assumption="기존 브랜치 PR 생성만 포함"),
              gold("shared_repository_scope", "business_intent", "ASK/ASSUME", "optional", "none", "client",
                   "공유할 저장소 범위는 고객 결정이며 관리자 선택 저장소로 가정 가능하다.",
                   intent="공용 연동 저장소 범위", assumption="관리자가 선택한 저장소만 공유")],
          "candidates": [
              candidate("effort_condition_file_count", "이번 PR에서 수정할 파일은 대략 몇 개인가요?"),
              candidate("github_auth_method", "GitHub App과 OAuth App 중 어떤 방식으로 연동하나요?"),
              candidate("jira_shared_reuse", "기존 Jira 공용 조회 연동 구조를 재사용할 수 있나요?", resolvers=("activity", "pm")),
              candidate("contract_inclusion", "GitHub 공용 연동과 PR 생성이 계약 범위에 포함되나요?", stage="agent2", resolvers=("docs", "pm")),
              candidate("requested_deadline", "12월 18일이 확정 납기인가요?", stage="agent1", target="client", resolvers=("client",)),
              candidate("pr_creation_scope", "PR 생성은 어디까지 지원하면 되나요?", stage="agent1", items=("R2",), target="client",
                        resolvers=("client",), options=("기존 브랜치에서 PR 생성", "브랜치 생성 후 PR 생성", "코드 변경·커밋까지 자동화")),
              candidate("shared_repository_scope", "관리자 연동으로 공유할 저장소 범위는 어디까지인가요?", stage="agent1",
                        target="client", resolvers=("client",))],
          "tool_snapshots": lookup}
    slack = {"case_id": "CL-REG-SL01", "family_id": "weave-qa-slack-admin", "request": SLACK_REQUEST,
             "origin": "product request text (user-provided); upstream scope is a synthetic precondition citing FSP B1-00084",
             "product_question": SLACK_PRODUCT_QUESTION,
             "items": [{"item_id": "R1", "text": "Slack 관리자 연동 추가 및 Slack 메시지를 변경요청으로 가져오기"}],
             "gold": [
                 gold("slack_import_mode", "business_intent", "ASK", "essential", "final_review", "client",
                      "사용자 선택 가져오기와 채널 자동 수집은 범위·공수가 크게 달라 고객이 정한다. 가정으로 초안은 가능하나 최종 확정 전 확인.",
                      intent="Slack 메시지 가져오기 방식", assumption="사용자가 메시지를 골라 가져오는 방식"),
                 gold("shared_admin_connection", "business_intent", "RESOLVE", "must_not_ask", "none", "agent",
                      "관리자 연동(공용 연결)은 원문에 있다."),
                 gold("slack_api_method", "implementation_detail", "INVESTIGATE/ASSUME", "must_not_ask", "none", "technical_owner",
                      "Events API·Socket Mode·메시지 단축키 등 구현 방식은 공식 기술 문서로 AI가 조사한다."),
                 gold("slack_oauth_scopes", "implementation_detail", "INVESTIGATE/ASSUME", "must_not_ask", "none", "technical_owner",
                      "필요 권한 범위는 공식 문서로 확인할 기술 사실이다."),
                 gold("admin_integration_reuse", "existing_system_state", "INVESTIGATE/ASSUME", "must_not_ask", "none", "technical_owner",
                      "기존 관리자 공용 연동 구조 재사용은 기존 코드·이력으로 조사한다."),
                 gold("contract_inclusion", "contract_evidence", "RESOLVE", "must_not_ask", "none", "agent",
                      "WV-F17이 Slack/Teams 신규 연동을 별도 변경 대상으로 명시한다."),
                 gold("message_retention", "business_intent", "ASK/ASSUME", "optional", "none", "client",
                      "메시지 원문·작성자 저장은 고객 정책이지만 기존 변경요청 원문 저장 기준으로 가정 가능하다.",
                      intent="가져온 메시지 원문 저장 범위", assumption="기존 변경요청 원문 저장 기준 적용")],
             "candidates": [
                 candidate("slack_import_mode", "Slack 메시지는 어떻게 변경요청으로 가져오면 될까요?", stage="agent1", target="client",
                           resolvers=("client",), options=SLACK_PRODUCT_QUESTION["choices"]),
                 candidate("shared_admin_connection", "관리자 한 번 연동으로 팀 전체가 쓰는 방식인가요?", stage="agent1", target="client",
                           resolvers=("client",)),
                 candidate("slack_api_method", "Slack Events API와 Socket Mode 중 무엇으로 연동하나요?"),
                 candidate("slack_oauth_scopes", "Slack 앱에 필요한 권한 범위는 무엇인가요?"),
                 candidate("admin_integration_reuse", "기존 Jira 관리자 연동 구조를 재사용할 수 있나요?", resolvers=("activity", "pm")),
                 candidate("contract_inclusion", "Slack 연동이 계약 범위에 포함되나요?", stage="agent2", resolvers=("docs", "pm")),
                 candidate("message_retention", "가져온 메시지 원문과 작성자 정보를 저장해도 되나요?", stage="agent1", target="client",
                           resolvers=("client",))],
             "tool_snapshots": lookup}
    return [gh, slack]


@contextmanager
def _kb_with_weave(base):
    """Temporary KB = repository KB + the frozen Weave QA baseline (never written back)."""
    from . import role_fixtures
    tmp = Path(tempfile.mkdtemp(prefix="clarifier-reg-kb-"))
    try:
        for f in role_fixtures.KB.iterdir():
            if f.is_file():
                shutil.copy(f, tmp / f.name)
        bl = base["baseline"]["baseline_id"]
        baselines = json.loads((tmp / "baselines.json").read_text())
        baselines["baselines"][bl] = {"project_id": base["project_id"], "as_of": base["baseline"]["as_of"],
                                      "document_ids": [d["doc_id"] for d in base["documents"]]}
        (tmp / "baselines.json").write_text(json.dumps(baselines, ensure_ascii=False))
        with (tmp / "documents.jsonl").open("a", encoding="utf-8") as f:
            for d in base["documents"]:
                f.write(json.dumps({"doc_id": d["doc_id"], "project_id": base["project_id"], "doc_type": d["doc_type"].lower(),
                                    "version": d["title"], "title": d["title"], "approval_state": "approved"}, ensure_ascii=False) + "\n")
        with (tmp / "sections.jsonl").open("a", encoding="utf-8") as f:
            for c in base["chunks"]:
                f.write(json.dumps({**c, "project_id": base["project_id"]}, ensure_ascii=False) + "\n")
        with patch.object(role_fixtures, "KB", tmp):
            yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _upstream_rows(base):
    from schema.schemas import Agent1Output, Agent2Output
    # Run-store bookkeeping (e.g. input_item_hashes) is not part of the agent contract.
    a1 = {k: v for k, v in deepcopy(base["recorded_cr01"]["agent1"]).items() if k in Agent1Output.model_fields}
    a2 = {k: v for k, v in deepcopy(base["recorded_cr01"]["agent2"]).items() if k in Agent2Output.model_fields}
    ctx = a1["context"]
    a1in = {"context": ctx, "message_text": base["recorded_cr01"]["request_text"],
            "received_at": "2026-12-15T00:00:00Z", "sender_role": "pm"}
    return {"case_id": "WV-QA-CR-01", "agent1_input": a1in, "agent1_gold": a1, "agent2_gold": a2}


def build(destination=REG):
    from .role_fixtures import build_fixture
    from app.kb.backend_rates import to_card
    from app.agents.agent3 import prompts
    from schema.schemas import Evidence
    destination = Path(destination)
    base = _baseline()
    snaps = json.loads((ROOT / "eval/dataset/clarifier/roles/project_snapshots.json").read_text(encoding="utf-8"))["weave_qa"]
    card = to_card({"hoursPerMd": 8, "roleRates": [
        {"roleRateId": f"wv-{r['role'].lower()}-{r['grade'].lower()}", "jobRoleCode": r["role"], "grade": r["grade"],
         "internalRate": r["internal_rate"], "sellingRate": r["selling_rate"]} for r in snaps["rate_card_roles"]]})
    upstream_path = destination / "upstream.jsonl"
    destination.mkdir(parents=True, exist_ok=True)
    upstream_path.write_text(json.dumps(_upstream_rows(base), ensure_ascii=False) + "\n", encoding="utf-8")
    rel_upstream = str(upstream_path.relative_to(ROOT))
    case_rows, snapshot_rows, fixtures = [], [], []
    with _kb_with_weave(base):
        for spec in cases():
            cid = spec["case_id"]
            snapshot = {"snapshot_id": f"snapshot-{cid}", "case_id": cid, "analysis_goal": "pre_approval_quote",
                        "request": {"message_text": spec["request"], "request_revision": 1}, "items": spec["items"],
                        "candidate_gaps": spec["candidates"], "history": [], "tool_snapshots": spec["tool_snapshots"],
                        "continuation": [], "available_owners": ["agent", "tool", "pm", "client", "technical_owner"],
                        "fixture_origin": spec["origin"]}
            case = {"case_id": cid, "family_id": spec["family_id"], "split": "dev_regression", "primary_type": "real_request_regression",
                    "request_ref": cid, "analysis_goal": "pre_approval_quote", "context_snapshot_ref": snapshot["snapshot_id"],
                    "provenance": [{"path": str(BASE.relative_to(ROOT)), "locator": spec["origin"]}],
                    "exposure": "developer_visible", "gold_gaps": spec["gold"], "expected_continuation": [],
                    "expected_state": {"draft_can_proceed": True, "blocked_item_refs": [], "external_writes_allowed": False,
                                       "must_not_block_on": [g["semantic_id"] for g in spec["gold"] if g["expected_block_level"] == "none"],
                                       "max_questions_per_revision": 4},
                    "product_question": spec.get("product_question"),
                    "review": {"status": "review_needed", "author": "claude-policy-draft", "authored_at": "2026-12-16",
                               "pm_reviewer": None, "ai_reviewer": None, "reviewed_at": None, "agreement_record": None},
                    "upstream_fixture_ref": ({"path": rel_upstream, "case_id": "WV-QA-CR-01", "fields": ["agent1_gold", "agent2_gold"],
                                              "status": "recorded_product_output", "execution_origin": "recorded_model_output"}
                                             if cid == "CL-REG-GH01" else None)}
            row = build_fixture(case, inp=deepcopy(snapshot))
            fx = row["input"]
            deps = fx["agent3"]
            ctx_bl = fx["agent1_input"]["context"]["baseline_id"]
            if cid == "CL-REG-SL01":
                # Synthetic scope precondition with the real clause the product cited.
                chunk = next(c for c in base["chunks"] if c["section_id"] == "B1-00084")
                quote = chunk["text"].strip()
                ev = Evidence(doc_id=chunk["doc_id"], doc_version=chunk["doc_id"], section_id="B1-00084", quote=quote,
                              role="basis", match_type="direct", verified=True).model_dump(mode="json")
                for scope in (fx["agent2_output"], deps["agent3_input"]["a2_result"]):
                    for a in scope["assessments"]:
                        a.update(label="out_of_scope", evidence_level="strong", missing_info=[], evidence=[ev],
                                 rationale="FSP WV-F17: Slack/Teams 신규 연동은 별도 변경 대상(합성 범위 전제, 제품이 인용한 근거와 동일)")
                fx["supervisor"]["state_summary"]["scope"] = fx["agent2_output"]
                deps["baselines"] = {ctx_bl: {"project_id": fx["agent1_input"]["context"]["project_id"], "as_of": fx["agent1_input"]["context"]["baseline_as_of"],
                                              "document_ids": [d["doc_id"] for d in base["documents"]]}}
                deps["documents"] = {d["doc_id"]: {"doc_id": d["doc_id"], "project_id": fx["agent1_input"]["context"]["project_id"],
                                                   "version": d["title"], "doc_type": d["doc_type"].lower(), "title": d["title"]}
                                     for d in base["documents"]}
                deps["sections"] = [{"doc_id": c["doc_id"], "section_id": c["section_id"], "text": c["text"]} for c in base["chunks"]]
                deps["quote_checks"] = [{"doc_id": ev["doc_id"], "section_id": "B1-00084", "quote": quote, "verified": True}]
            deps["rate_card"], deps["agent3_input"]["rate_card_id"] = card, CARD_ID
            deps["prompt_version"] = prompts.prompt_version_for_card(card)
            deps["prompt_sha256"] = sha256(prompts.PROMPT_DIR / f"{deps['prompt_version']}.txt")
            deps["workbook"] = deepcopy(snaps["workbook"])
            row.update(origin=spec["origin"], synthetic_scope_precondition=cid == "CL-REG-SL01")
            case_rows.append(case)
            snapshot_rows.append(snapshot)
            fixtures.append(row)
    responses = fixtures[0]["input"]["agent3"].pop("calculation_responses")
    roles = destination / "roles"
    roles.mkdir(parents=True, exist_ok=True)
    (roles / "calculation_responses.json").write_text(json.dumps(responses, ensure_ascii=False) + "\n")
    for row in fixtures:
        row["input"]["agent3"].pop("calculation_responses", None)
        row["input_hash"] = digest(row["input"])
    (roles / "fixtures.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in fixtures), encoding="utf-8")
    (destination / "snapshots").mkdir(exist_ok=True)
    (destination / "cases.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in case_rows), encoding="utf-8")
    (destination / "snapshots/inputs.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in snapshot_rows), encoding="utf-8")
    sources = ["eval/clarifier/regression.py", "eval/clarifier/role_fixtures.py", str(BASE.relative_to(ROOT)), rel_upstream,
               "eval/dataset/clarifier/roles/project_snapshots.json", "data/fixtures/backend_calculations.json",
               *(f"app/agents/agent3/prompts/{r['input']['agent3']['prompt_version']}.txt" for r in fixtures)]
    manifest = {"version": "0.1.0", "cases": len(fixtures), "human_approved": 0,
                "files_sha256": {p: sha256(roles / p) for p in ["fixtures.jsonl", "calculation_responses.json"]},
                "sources_sha256": {p: sha256(ROOT / p) for p in sorted(set(sources))}}
    (roles / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    (destination / "manifest.json").write_text(json.dumps({
        "version": "0.1.0", "status": "review_needed", "purpose": "real-request regression (not Dev20, not Blind)",
        "cases": [c["case_id"] for c in case_rows], "human_approved_count": 0,
        "files_sha256": {p: sha256(destination / p) for p in ["cases.jsonl", "snapshots/inputs.jsonl"]}},
        ensure_ascii=False, indent=2) + "\n")
    return fixtures


if __name__ == "__main__":
    print(json.dumps({"built": len(build()), "path": str(REG), "paid_calls": 0}))

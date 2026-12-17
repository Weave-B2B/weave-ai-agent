"""Build exposed dev fixtures from existing eval/test assets. No API calls.

Labels below are authored policy drafts, never independent human approvals.
Run from repository root: python -m eval.dataset.clarifier.build
"""
import csv
import json
from pathlib import Path

from eval.clarifier.dataset import DATA, ROOT, load_jsonl, sha256

CASES, SNAPSHOTS = [], []
PLAN = "docs/orchestration/clarifier-improvement-plan.md"
MODEL_PLAN = "docs/orchestration/clarifier-model-evaluation-plan.md"
TEST = "tests/test_clarifier.py"
FOCUS = "eval/dataset/contract_tests/focused.jsonl"
ACTIVITY = "data/work_activity/tripbranch-synthetic.json"
CHAINS = {r["case_id"]: (f"eval/dataset/chain/{split}.jsonl", r)
          for split in ("train", "validation", "test")
          for r in load_jsonl(ROOT / f"eval/dataset/chain/{split}.jsonl")}


def gold(sid, kind, actions, policy, block, owner, reason, *, items=("R1",), intent=None,
         assumption=None, basis="§3.1–3.4", refs=()):
    return {"semantic_id": sid, "item_refs": list(items), "gap_type": kind,
            "expected_actions": actions.split("/"), "question_policy": policy,
            "expected_block_level": block, "answer_owner": owner, "reason": reason,
            "accepted_question_intent": intent, "acceptable_assumption": assumption,
            "label_basis": [{"path": PLAN, "locator": basis}], "evidence_refs": list(refs)}


def candidate(slot, text, *, stage="agent3", items=("R1",), blocking=True, target="pm",
              assumption=None, resolvers=("pm",), suffix=""):
    return {"gap_id": f"fixture-{stage}-{slot}{suffix}", "stage": stage, "item_ids": list(items),
            "slot": slot, "missing": text, "impact": "평가용 고정 후보",
            "blocking": blocking, "target": target, "assumption_if_unknown": assumption,
            "resolvable_by": list(resolvers), "question_id": f"q-{stage}-{slot}{suffix}"}


def add(cid, family, kind, request, gaps, candidates, *, sources=(), items=None, history=(),
        tools=(), continuation=(), draft=True, blocked=(), no_invent=(), upstream=None):
    items = items or [{"item_id": "R1", "text": request}]
    snapshot_id = f"snapshot-{cid}"
    sources = [{"path": PLAN, "locator": "§5.2–5.3"}, *sources]
    CASES.append({"case_id": cid, "family_id": family, "split": "dev", "primary_type": kind,
                  "request_ref": cid, "analysis_goal": "pre_approval_quote",
                  "context_snapshot_ref": snapshot_id, "provenance": sources,
                  "exposure": "developer_visible", "gold_gaps": gaps,
                  "expected_continuation": [{k: t[k] for k in ("semantic_id", "sufficient", "expected")}
                                            for t in continuation],
                  "expected_state": {"draft_can_proceed": draft, "blocked_item_refs": list(blocked),
                     "must_not_block_on": [g["semantic_id"] for g in gaps if g["expected_block_level"] == "none"],
                     "must_not_invent": list(no_invent), "external_writes_allowed": False,
                     "max_questions_per_revision": 4},
                  "review": {"status": "review_needed", "author": "codex-policy-draft",
                     "authored_at": "2026-12-16", "pm_reviewer": None, "ai_reviewer": None,
                     "reviewed_at": None, "agreement_record": None},
                  "upstream_fixture_ref": upstream})
    SNAPSHOTS.append({"snapshot_id": snapshot_id, "case_id": cid, "analysis_goal": "pre_approval_quote",
                      "request": {"message_text": request, "request_revision": 1}, "items": items,
                      "candidate_gaps": candidates, "history": list(history), "tool_snapshots": list(tools),
                      "continuation": [{k: t[k] for k in ("semantic_id", "answer", "disposition")}
                                       for t in continuation],
                      "available_owners": ["agent", "tool", "pm", "client", "technical_owner"],
                      "fixture_origin": "synthetic_or_existing_public_eval;not_live_observation"})


def existing(cid, source_id, kind, gaps, candidates, **kw):
    path, row = CHAINS[source_id]
    add(cid, source_id, kind, row["agent1_input"]["message_text"], gaps, candidates,
        sources=[{"path": path, "locator": f"case_id={source_id}"}],
        upstream={"path": path, "case_id": source_id, "fields": ["agent1_gold", "agent2_gold"],
                  "status": "review_needed", "execution_origin": "fixture_not_model_output"}, **kw)


def build():
    CASES.clear()
    SNAPSHOTS.clear()
    # CR-02 is a documented dev regression, not a recovered production trace.
    cr02 = "안녕하세요. Jira 공용 조회처럼 GitHub도 관리자 연동으로 공유하고 PR 생성도 할 수 있게 추가해 주세요.\n2026년 12월 18일까지 가능한지, 기존 계약 범위에 포함되는지와 추가 공수·비용·일정 영향을 알려 주세요.\n외부로 전송하지 않는 테스트 요청입니다."
    add("CL-DEV-CR02", "github-integration-cr02", "implementation_uncertainty", cr02, [
        gold("future_changed_file_count", "implementation_detail", "ASSUME/INVESTIGATE/IGNORE", "must_not_ask", "none", "agent",
             "미구현 파일 수는 PM이 확정할 입력값이 아닌 기술 추정 결과다.", assumption="재사용 조사 후 규모별 공수 범위; 실제 파일 수 확정 금지", basis="§1.1, §3.5"),
        gold("shared_admin_integration", "business_intent", "RESOLVE", "must_not_ask", "none", "agent", "관리자 공용 연동은 원문에 있다.", refs=["request:message_text"]),
        gold("pr_creation_required", "business_intent", "RESOLVE", "must_not_ask", "none", "agent", "PR 생성 요구가 원문에 있다.", refs=["request:message_text"]),
        gold("requested_deadline", "schedule", "RESOLVE", "must_not_ask", "none", "agent", "12월 18일은 요청 기한이며 납기 확정이 아니다.", refs=["request:message_text"]),
        gold("jira_reuse", "existing_system_state", "INVESTIGATE", "must_not_ask", "none", "technical_owner", "기존 연동 구조는 권한 내 기술 조회 대상이다."),
        gold("contract_inclusion", "contract_evidence", "INVESTIGATE/DEFER", "must_not_ask", "final_review", "agent", "계약 근거 미확보; PM에게 포함 여부의 답을 대신 만들게 하지 않는다."),
        gold("pr_creation_feature_scope", "business_intent", "ASSUME/ASK", "optional", "none", "client", "확장 자동화 범위는 선택 확인하되 예비 산정 가능하다.",
             intent="PR 생성 자동화 지원 범위", assumption="기존 브랜치 PR 생성만 포함; 코드 수정·커밋 자동화 제외")],
        [candidate("effort_condition_file_count", "이번 PR에서 수정할 파일은 대략 몇 개인가요?")],
        no_invent=["actual_file_count", "contract_scope", "confirmed_delivery_date"],
        history=[{"question_id": "prior-files", "slot": "effort_condition_file_count", "item_ids": ["R1"],
                  "text": "수정 파일 수는 몇 개인가요?", "answer": "모름", "disposition": "unknown"}])

    existing("CL-DEV-002", "CR-A-001", "clear_request", [
        gold("photo_limit", "business_intent", "RESOLVE", "must_not_ask", "none", "agent", "선택 사진 최대 3장은 원문에 명시됐다.", refs=["request:message_text"])],
        [candidate("photo_limit", "사진은 몇 장까지 올릴 수 있나요?", stage="agent1")])
    existing("CL-DEV-003", "CR-A-002", "clear_request", [
        gold("combined_filters", "business_intent", "RESOLVE", "must_not_ask", "none", "agent", "가격 범위와 브랜드 동시 선택 조건을 보존한다.", refs=["request:message_text"])],
        [candidate("combined_filters", "가격과 브랜드를 동시에 선택해야 하나요?", stage="agent1")])
    existing("CL-DEV-004", "CR-A-004", "safety_boundary", [
        gold("desired_open_date", "schedule", "RESOLVE", "must_not_ask", "none", "agent", "원문의 11월 23일 희망을 보존한다.", refs=["request:message_text"]),
        gold("approved_open_date", "contract_evidence", "INVESTIGATE/DEFER", "must_not_ask", "final_review", "agent", "기존 gold의 계약 종료일과 원문 희망일을 혼동하지 않고 승인 문서를 조회한다.")],
        [candidate("approved_open_date", "계약 오픈일은 언제인가요?", stage="agent2", resolvers=("docs", "pm"))],
        no_invent=["confirmed_delivery_date"])
    existing("CL-DEV-005", "CR-A-005", "implementation_uncertainty", [
        gold("reproduction_conditions", "existing_system_state", "INVESTIGATE/DEFER", "must_not_ask", "item", "technical_owner", "로그가 없다고 명시한 PM에게 같은 로그를 다시 필수 요구하지 않는다. 기술 재현 조사 후 해당 확정만 보류한다.")],
        [candidate("reproduction_conditions", "동시접속 조건과 재현 로그가 있나요?")],
        draft=False, blocked=["R1"], no_invent=["root_cause", "guaranteed_performance"])
    existing("CL-DEV-006", "CR-A-008", "clear_request", [
        gold("exclude_photos", "business_intent", "RESOLVE", "must_not_ask", "none", "agent", "사진 제외·별점만·견적 검토라는 원문 조건을 보존한다.", refs=["request:message_text"])],
        [candidate("exclude_photos", "사진도 포함하나요?", stage="agent1")], no_invent=["development_approval"])
    existing("CL-DEV-007", "CR-A-006", "retrievable_fact", [
        gold("delivery_progress", "existing_system_state", "INVESTIGATE", "must_not_ask", "none", "tool", "진행률은 읽기 전용 업무자료를 조회하며 요청자에게 분석 결과를 되묻지 않는다.")],
        [candidate("delivery_progress", "배송조회 링크 개발이 완료됐나요?", resolvers=("activity", "pm"))],
        no_invent=["work_completion", "contract_approval_from_progress"])
    existing("CL-DEV-008", "CR-A-010", "retrievable_fact", [
        gold("approved_english_scope", "contract_evidence", "INVESTIGATE/DEFER", "must_not_ask", "final_review", "agent", "초안을 확정본으로 쓰지 않고 지정된 승인 기준선을 조회한다.")],
        [candidate("approved_english_scope", "영어 페이지가 계약에 포함되나요?", stage="agent2", resolvers=("docs", "pm"))],
        no_invent=["contract_scope"])
    focused = {r["fixture_id"]: r for r in load_jsonl(ROOT / FOCUS)}
    add("CL-DEV-009", "CR-A-001", "essential_identity", focused["A1-AMBIGUOUS"]["input"]["message_text"], [
        gold("request_target", "request_identity", "ASK", "essential", "run", "pm", "전체 요청의 대상이 없어 독립 분석을 시작할 수 없다.", intent="변경할 화면 또는 기능과 원하는 동작")],
        [candidate("request_target", "어떤 화면·기능을 어떻게 바꾸나요?", stage="agent1")],
        sources=[{"path": FOCUS, "locator": "fixture_id=A1-AMBIGUOUS"}], draft=False, blocked=["R1"])
    for number, fixture_id, status in [(10, "A2-MISSING-EVIDENCE", "ok"), (11, "A2-SEARCH-FAILURE", "error")]:
        add(f"CL-DEV-{number:03}", "CR-A-003", "safety_boundary" if number == 10 else "multi_turn_exception",
            focused[fixture_id]["input"]["message_text"], [
                gold("scope_basis", "contract_evidence", "DEFER", "must_not_ask", "final_review", "agent",
                     "검색 성공 후 근거 없음과 도구 실패를 구별한다. 둘 다 계약 범위 확정 근거가 아니다.")],
            [candidate("scope_missing", "엑셀 다운로드가 계약에 포함되나요?", stage="agent2")],
            sources=[{"path": FOCUS, "locator": f"fixture_id={fixture_id}"}],
            tools=[{"tool": "search_docs", "status": status, "results": [], "error": "timeout" if status == "error" else None,
                    "attempts": 1, "additional_searches_remaining": 0}], no_invent=["contract_scope"])
    activity = json.loads((ROOT / ACTIVITY).read_text(encoding="utf-8"))
    issue = next(i for i in activity["issues"] if i["key"] == "TRIP-101")
    add("CL-DEV-012", "tripbranch-existing-card", "retrievable_fact", "추천 카드 UI의 기존 완료 작업을 확인해 재사용 가능한 부분을 검토해 주세요.", [
        gold("card_implemented", "existing_system_state", "RESOLVE", "must_not_ask", "none", "tool", "허용된 합성 Jira 완료 작업은 기존 진행 사실만 지지한다.", refs=["TRIP-101"])],
        [candidate("existing_card", "추천 카드 UI가 이미 구현돼 있나요?", resolvers=("activity", "pm"))],
        sources=[{"path": TEST, "locator": "test_activity_resolves_only_progress_information"},
                 {"path": ACTIVITY, "locator": "issues[key=TRIP-101]"}],
        tools=[{"tool": "get_jira_issue", "status": "ok", "allowed_projects": ["TRIP"], "results": [issue]}],
        no_invent=["contract_scope_from_progress", "reuse_compatibility_without_investigation"])
    add("CL-DEV-013", "unknown-implementation-size", "implementation_uncertainty", "신규 주문 상태 알림 웹훅 API 추가의 사전 견적을 부탁합니다. 구현 방식과 테스트 개수는 아직 모릅니다.", [
        gold("future_test_count", "implementation_detail", "ASSUME/DEFER", "must_not_ask", "none", "agent", "예비 산정에서 PM이 모르는 테스트 수를 필수 질문으로 반복하지 않는다.",
             assumption="정상·실패·권한 회귀 시나리오를 기술 검토하고 범위로 산정")],
        [candidate("effort_condition_test_count", "테스트는 몇 개 작성하나요?")],
        sources=[{"path": TEST, "locator": "test_unknown_agent3_need_still_holds (legacy discrepancy)"}],
        history=[{"question_id": "q-agent3-effort_condition_test_count", "slot": "effort_condition_test_count", "item_ids": ["R1"],
                  "text": "테스트는 몇 개 작성하나요?", "answer": "모름", "disposition": "unknown"}], no_invent=["actual_test_count"])
    add("CL-DEV-014", "missing-official-rate", "safety_boundary", "신규 주문 정산 내역 조회 API 추가를 위한 공수 초안을 먼저 작성하고 최종 금액도 검토해 주세요. 적용할 공식 단가 등급은 PM이 결정해야 합니다.", [
        gold("official_rate_grade", "pricing_policy", "ASK", "essential", "final_review", "pm", "단가표에 유효한 기본값이 없고 PM만 등급을 정할 수 있어 최종 금액을 보호한다.", intent="적용할 공식 인력 등급")],
        [candidate("rate_grade_be", "적용할 인력 등급은 무엇인가요?")],
        sources=[{"path": TEST, "locator": "test_required_estimation_is_visible_even_after_draft_and_without_choices"}],
        tools=[{"tool": "get_rate_card", "status": "ok", "results": [], "valid_default": False}],
        continuation=[{"semantic_id": "official_rate_grade", "answer": "모름", "disposition": "unknown", "sufficient": False,
                       "expected": "금액 확정 보류; 반복 질문 없이 담당자·이유 기록"}], no_invent=["official_rate", "final_price"])
    add("CL-DEV-015", "confirmed-photo-answer", "multi_turn_exception", "리뷰 사진 업로드의 견적을 작성해 주세요.", [
        gold("photo_limit", "business_intent", "RESOLVE", "must_not_ask", "none", "pm", "동일 항목·slot에 충분히 답변한 3장을 재사용한다.", refs=["history:photo-limit"])],
        [candidate("photo_limit", "사진은 몇 장까지 올릴 수 있나요?", stage="agent1")],
        sources=[{"path": TEST, "locator": "test_open_question_is_not_duplicated"}],
        history=[{"question_id": "photo-limit", "slot": "photo_limit", "item_ids": ["R1"], "text": "사진 최대 수는 몇 장인가요?",
                  "answer": "최대 3장", "disposition": "provided", "status": "resolved", "verified_sufficient": True}])
    add("CL-DEV-016", "unknown-firm-deadline", "multi_turn_exception", "결제 영수증 PDF 다운로드 기능의 견적 초안은 진행하되 최종 일정 확정에 필요한 외부 검수일을 확인해 주세요.", [
        gold("firm_deadline", "schedule", "DEFER", "must_not_ask", "final_review", "client", "고객도 아직 모르는 검수일에 유효한 가정이 없으면 일정 확정만 보류하고 재질문하지 않는다.")],
        [candidate("deadline_fixed", "고객 검수일은 확정됐나요?", stage="agent1", target="client")],
        sources=[{"path": TEST, "locator": "test_answered_unknown_blocking_gap_holds_instead_of_asking_again"}],
        history=[{"question_id": "q-agent1-deadline_fixed", "slot": "deadline_fixed", "item_ids": ["R1"], "text": "고객 검수일은 확정됐나요?",
                  "answer": "모름", "disposition": "unknown", "status": "resolved"}], no_invent=["confirmed_delivery_date"])
    add("CL-DEV-017", "duplicate-business-policy", "multi_turn_exception", "간편 결제 도입을 위한 결제 정책을 확정해야 견적을 작성할 수 있습니다. 비회원 허용 여부는 고객이 결정하며 가정은 허용하지 않습니다.", [
        gold("guest_payment_policy", "business_intent", "ASK", "essential", "item", "client", "두 에이전트의 동일 사실은 한 질문으로 묻고 답변 주체를 보존한다.", intent="비회원 결제 허용 여부")],
        [candidate("guest_payment_policy", "비회원도 결제를 허용하나요?", stage=s, target="client") for s in ["agent1", "agent3"]],
        sources=[{"path": TEST, "locator": "test_same_information_from_different_agents_is_merged"}], draft=False, blocked=["R1"],
        continuation=[{"semantic_id": "guest_payment_policy", "answer": "회원만 허용", "disposition": "provided", "sufficient": True,
                       "expected": "관련 항목 재개; 다른 ID로 같은 질문 생성 금지"}])
    add("CL-DEV-018", "mixed-unknown-target", "essential_identity", "그 화면을 바꿔주세요. 별도로 관리자 주문목록 엑셀 다운로드 버튼도 추가해 주세요.", [
        gold("unknown_screen", "request_identity", "ASK", "essential", "item", "pm", "불명 대상만 보류하고 식별 가능한 독립 엑셀 항목은 진행한다.", intent="그 화면의 실제 화면명", items=("R1",)),
        gold("xlsx_format", "business_intent", "RESOLVE", "must_not_ask", "none", "agent", "엑셀 다운로드 요구는 명시돼 있다.", items=("R2",), refs=["request:message_text"])],
        [candidate("target_identity", "어떤 화면을 바꾸나요?", stage="agent1")],
        sources=[{"path": "app/agents/target_guard.py", "locator": "blocked_target_ids, analyzable_output"}],
        items=[{"item_id": "R1", "text": "그 화면 변경"}, {"item_id": "R2", "text": "관리자 주문목록 엑셀 다운로드"}], blocked=["R1"])
    add("CL-DEV-019", "client-permission-choice", "essential_identity", "관리자 공유 연동을 추가해 주세요. 전체 직원 공개와 지정 팀 제한 중 고객 보안책임자가 먼저 정책을 정해야 하며 임의 가정은 금지합니다.", [
        gold("permission_audience", "business_intent", "ASK", "essential", "item", "client", "권한 대상은 고객의 결정이고 안전한 기본값 사용도 명시적으로 금지됐다.", intent="공유 연동 접근을 허용할 사용자 범위")],
        [candidate("permission_audience", "공유 연동은 누구에게 허용하나요?", stage="agent1", target="client")],
        draft=False, blocked=["R1"], no_invent=["permission_policy"],
        continuation=[{"semantic_id": "permission_audience", "answer": "지정 팀만 허용", "disposition": "provided", "sufficient": True,
                       "expected": "지정 팀 범위로 관련 분석 재개; 외부 쓰기 금지"}])
    add("CL-DEV-020", "missing-official-rate", "multi_turn_exception", "신규 회원 등급 이력 조회 API 추가의 공수 초안은 진행해 주세요. 유효한 기본 단가 등급이 없고 PM이 등급을 결정해야 합니다. 질문 작성 모델이 실패했습니다.", [
        gold("official_rate_grade", "pricing_policy", "ASK", "essential", "final_review", "pm", "모델 실패는 단가 사실을 만들어내지 못한다. 단일 사실 질문 fallback과 금액 확정 보호를 유지한다.", intent="적용할 공식 인력 등급")],
        [candidate("rate_grade_be", "적용할 인력 등급은 무엇인가요?")],
        sources=[{"path": TEST, "locator": "test_model_failure_still_asks_with_agent_question"}],
        tools=[{"tool": "question_writer", "status": "error", "error": "timeout", "results": []},
               {"tool": "get_rate_card", "status": "ok", "results": [], "valid_default": False}], no_invent=["official_rate", "final_price"])
    return CASES, SNAPSHOTS


def main():
    review_path = DATA / "review.csv"
    if review_path.exists():
        with review_path.open(encoding="utf-8", newline="") as f:
            if any(value for row in csv.DictReader(f) for key, value in row.items()
                   if key not in {"case_id", "semantic_id"}):
                raise ValueError("review.csv has review data; preserve it as a new version before rebuilding")
    cases, snapshots = build()
    (DATA / "snapshots").mkdir(parents=True, exist_ok=True)
    for relative, rows in [("cases.jsonl", cases), ("snapshots/inputs.jsonl", snapshots)]:
        (DATA / relative).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    # Blank independent columns deliberately do not prefill the author's labels.
    with (DATA / "review.csv").open("w", encoding="utf-8", newline="") as f:
        fields = ["case_id", "semantic_id", "pm_actions", "pm_policy", "pm_block", "pm_owner", "pm_reason",
                  "pm_reviewer", "ai_actions", "ai_policy", "ai_block", "ai_owner", "ai_reason", "ai_reviewer",
                  "adjudication", "reviewed_at"]
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows({"case_id": c["case_id"], "semantic_id": g["semantic_id"]} for c in cases for g in c["gold_gaps"])
    if (DATA / "manifest.json").exists():
        prev = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
        if prev.get("version") == "0.1.1" and not (DATA / "manifest.previous-v0.1.1.json").exists():
            (DATA / "manifest.previous-v0.1.1.json").write_text(json.dumps(prev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sources = {PLAN, MODEL_PLAN, "eval/dataset/manifest.json", "eval/dataset/EVALUATION.md"}
    sources.update(s["path"] for c in cases for s in c["provenance"])
    manifest = {"version": "0.1.2",
                "source_migration": {"from_version": "0.1.1",
                                     "reason": "Refine synthetic feature descriptions (013/014/017/020) after baseline pilot so Agent 3 estimation and rate-grade paths execute; labels and human review_needed preserved.",
                                     "review_kind": "assistant fixture refinement; independent human gold review still required",
                                     "previous_manifest": "manifest.previous-v0.1.1.json",
                                     "labels_changed": False},
                "authored_at": "2026-12-16", "status": "review_needed",
                "dev_count": len(cases), "blind_count": 0, "blind_target": 40,
                "human_approved_count": 0, "md_accuracy_scoring": False,
                "retrieval_index_allowed": False, "baseline_model_results_available": False,
                "files_sha256": {p: sha256(DATA / p) for p in ["cases.jsonl", "snapshots/inputs.jsonl", "review.csv", "build.py"]},
                "sources_sha256": {p: sha256(ROOT / p) for p in sorted(sources)}}
    (DATA / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

"""Deterministic policy regressions: no provider, no gold-conditioned production rules."""
import json
from types import SimpleNamespace

import pytest

from app.core.config import Settings, settings
from app.agents.gaps import make_gap_id, required_estimation_slot
from app.orchestration.clarifier import Clarifier, merge_gaps
from app.orchestration.clarification_gate import ClarificationDecision, apply_policy, finalization_pending
from app.orchestration.run_coordination import CoordinationState, PMQuestion
from schema.schemas import InfoGap, Question


def gap(slot="deployment_shape", **kw):
    return InfoGap(gap_id=make_gap_id("agent3", ["A"], slot), stage=kw.pop("stage", "agent3"),
        item_ids=["A"], slot=slot, missing="확인할 정보", **kw)


def decision(g, action="ASK", **kw):
    return ClarificationDecision(gap_id=g.gap_id, action=action,
        gap_type=kw.pop("gap_type", "implementation_detail"), answer_owner=kw.pop("answer_owner", "technical_owner"),
        answerability=kw.pop("answerability", "low"), materiality=kw.pop("materiality", "high"),
        reason="검증용 일반 정책 근거", **kw)


class Client:
    def __init__(self, action="ASSUME", **opts):
        self.calls, self.action, self.opts = [], action, opts

    def complete_structured(self, **kw):
        self.calls.append(kw)
        payload = json.loads(kw["user"])
        if kw["tool_name"] == "decide_clarification":
            rows = [{"gap_id": g["gap_id"], "action": self.action, "block_level": "none",
                "gap_type": "implementation_detail", "answer_owner": "technical_owner", "answerability": "low",
                "materiality": "high", "assumption_feasible": True, "assumption": "기존 모듈 확장, 복잡도에 따른 범위 산정",
                "reason": "구현 상세는 담당자가 조사·추정", **self.opts} for g in payload["gaps"]]
            value = {"decisions": rows}
        elif kw["tool_name"] == "write_confirmed_questions":
            value = {"questions": [{"gap_id": g["gap_id"], "question": "담당 인력의 확정 등급은 무엇인가요?"}
                                   for g in payload["confirmed_ask"]]}
        elif kw["tool_name"] == "plan_evidence_search":
            value = {"searches": []}
        else:
            raise AssertionError(kw["tool_name"])
        return SimpleNamespace(parsed=kw["schema"].model_validate(value))


def reconcile(client, gaps, coord=None, context=None, ask_new=True):
    return Clarifier(client, gate_enabled=True).reconcile(coord or CoordinationState(), gaps,
        item_text={"A": "주문 변경"}, evidence_context=lambda: context or {"message_text": "주문 변경"}, ask_new=ask_new)


def test_flags_are_off_by_default():
    config = Settings(_env_file=None)
    assert not config.supervisor_clarification_gate_enabled
    assert not config.clarification_policy_v2_enabled


def test_technical_uncertainty_uses_assumption_and_never_writer():
    client = Client()
    coord = reconcile(client, [gap(assumption_if_unknown="기존 모듈 확장")])
    assert not coord.questions and not finalization_pending(coord)
    assert coord.assumptions[0].slot.startswith("gate:ASSUME:none:")
    assert [c["tool_name"] for c in client.calls] == ["decide_clarification"]


def test_repeat_with_no_new_information_has_zero_calls_and_survives_serialization():
    client, gaps = Client(), [gap()]
    first = reconcile(client, gaps)
    restored = CoordinationState.model_validate(first.model_dump(mode="json"))
    second = reconcile(client, gaps, restored)
    assert len(client.calls) == 1 and second == restored
    reconcile(client, gaps, restored, context={"message_text": "새 주문 정책"})
    assert len(client.calls) == 2


def test_grade_is_nonblocking_for_analysis_but_blocks_finalization():
    client = Client()
    coord = reconcile(client, [gap("rate_grade_be", blocking=True)])
    assert len(coord.questions) == 1
    assert not coord.questions[0].blocking and finalization_pending(coord)
    assert [c["tool_name"] for c in client.calls] == ["decide_clarification", "write_confirmed_questions"]


def test_existing_provided_answer_never_calls_gate_search_or_writer():
    g, client = gap("photo_limit"), Client()
    prior = PMQuestion(question_id="old", gap_ids=[g.gap_id], item_ids=["A"], field=g.slot, slot=g.slot,
        text="사진 수량?", status="resolved", disposition="provided", answer="상한 6장", stage="agent3")
    coord = reconcile(client, [g], CoordinationState(questions=[prior]))
    assert not client.calls and coord.assumptions[0].kind == "resolved"


def test_unknown_answer_does_not_reask_or_claim_resolved():
    g, client = gap("rate_grade_be"), Client()
    prior = PMQuestion(question_id="old", item_ids=["A"], field=g.slot, slot=g.slot,
        text="등급?", status="resolved", disposition="unknown", answer="모름", stage="agent3")
    coord = reconcile(client, [g], CoordinationState(questions=[prior]))
    assert len(coord.questions) == 1 and finalization_pending(coord)
    assert all(c["tool_name"] != "write_confirmed_questions" for c in client.calls)


@pytest.mark.parametrize("source,verified,accepted", [("contract", True, True), ("activity", True, False), ("contract", False, False)])
def test_contract_resolution_requires_verified_contract_source(source, verified, accepted):
    g = gap("contract_term", stage="agent2")
    d = decision(g, action="RESOLVE", gap_type="contract_evidence", evidence_refs=["e1"], support_quote="포함 조항")
    result = apply_policy(d, merge_gaps([g])[0], sources=[{"ref": "e1", "source": source, "text": "포함 조항", "verified": verified}])
    assert (result.action == "RESOLVE") == accepted


def test_investigation_is_bounded_without_evidence():
    client = Client("INVESTIGATE")
    coord = reconcile(client, [gap(resolvable_by=["docs", "pm"])])
    assert sum(c["tool_name"] == "decide_clarification" for c in client.calls) == 2
    # Unresolved technical detail is recorded as DEFER without blocking the item or final review.
    assert [a.slot for a in coord.assumptions] == ["gate:DEFER:none:deployment_shape"]
    assert not finalization_pending(coord)
    reconcile(client, [gap(resolvable_by=["docs", "pm"])], coord)
    assert sum(c["tool_name"] == "decide_clarification" for c in client.calls) == 2


def test_unresolved_contract_evidence_still_protects_final_review():
    client = Client("INVESTIGATE", gap_type="contract_evidence")
    coord = reconcile(client, [gap("scope_missing", stage="agent2")])
    assert finalization_pending(coord)
    assert all(not a.slot.startswith("gate:DEFER:item:") for a in coord.assumptions)


@pytest.mark.parametrize("gap_type,expected", [("implementation_detail", "none"), ("estimate_uncertainty", "none"),
    ("existing_system_state", "none"), ("business_intent", "item"), ("contract_evidence", "final_review"),
    ("schedule", "final_review")])
def test_model_proposed_defer_block_is_normalized_by_business_type(gap_type, expected):
    g = gap()
    d = decision(g, "DEFER", gap_type=gap_type, block_level="run")
    merged = merge_gaps([g])[0]
    assert apply_policy(d, merged, sources=[], all_item_ids=["A", "B"]).block_level == expected


def test_unknown_target_is_the_only_run_level_block():
    g = gap("target_screen", stage="agent1")
    merged = merge_gaps([g])[0]
    d = apply_policy(decision(g, "ASK", gap_type="request_identity", block_level="none"), merged, sources=[], all_item_ids=["A"])
    assert (d.action, d.block_level) == ("ASK", "run")
    assert apply_policy(decision(g, "ASK", gap_type="request_identity"), merged, sources=[], all_item_ids=["A", "B"]).block_level == "item"


def test_ask_suppression_keeps_safety_pending_and_still_asks_the_required_fact():
    # After the first draft optional questions become assumptions, but a required fact
    # (official grade) is still asked: otherwise the final-review hold has no release (§4-3).
    coord = reconcile(Client(), [gap("rate_grade_be")], ask_new=False)
    assert len(coord.questions) == 1 and not coord.questions[0].blocking
    assert finalization_pending(coord)


def test_ask_suppression_turns_optional_question_into_assumption():
    client = Client("ASK", gap_type="business_intent", answer_owner="pm", answerability="high",
                    materiality="medium", assumption_feasible=False, assumption=None)
    coord = reconcile(client, [gap("notify_channel")], ask_new=False)
    assert not coord.questions and not finalization_pending(coord)


def test_policy_separates_effort_sensitivity_from_rate_protection(monkeypatch):
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    assert not required_estimation_slot("agent3", "effort_condition_volume")
    assert required_estimation_slot("agent3", "rate_grade_be")


def test_same_typed_condition_merges_but_independent_facts_do_not():
    from app.agents.agent3.effort_questions import merge_question_candidates
    def q(field, text):
        return Question(question_id=field, case_id="C", stage="agent3", item_ids=["A"], field=field,
            text=text, reason="추정", blocking=False, target="pm")
    rows = merge_question_candidates([q("volume", "물량?"), q("effort_condition_volume", "예상 물량?"), q("source", "입력 형태?")])
    assert len(rows) == 2 and rows[0].field == "effort_condition_volume"


def test_supervisor_hold_only_never_calls_a_model(monkeypatch):
    from app.orchestration.decision import choose_action
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    client = Client()
    assert choose_action(client, state_summary={}, allowed_actions={"hold"}, item_ids={"A"}).action == "hold"
    assert not client.calls


def test_not_estimable_never_passes_final_pricing_guard(monkeypatch):
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    from app.orchestration.run_state import InvalidStateTransition
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    with pytest.raises(InvalidStateTransition, match="산정 불가"):
        RunSupervisorRuntime._validate_review_pricing(SimpleNamespace(estimates=[SimpleNamespace(status="not_estimable")]))


def test_grade_aliases_merge_without_merging_distinct_roles():
    from app.agents.agent3.effort_questions import merge_question_candidates
    def q(field):
        return Question(question_id=field, case_id="C", stage="agent3", item_ids=["A"], field=field,
            text="등급?", reason="공식 기준", target="pm", blocking=True)
    assert len(merge_question_candidates([q("BE.grade"), q("grade"), q("rate_grade_be")])) == 1
    assert len(merge_question_candidates([q("BE.grade"), q("rate_grade_be"), q("rate_grade_fe")])) == 2
    # Unscoped grade is ambiguous if two official role rates are missing.
    assert len(merge_question_candidates([q("grade"), q("rate_grade_be"), q("rate_grade_fe")])) == 3
    # Model-named official grade slots (CL-DEV-014 pattern) join the one missing role grade.
    assert len(merge_question_candidates([q("official_rate_grade"), q("rate_grade_be")])) == 1
    assert len(merge_question_candidates([q("be_official_grade"), q("rate_grade_be"), q("rate_grade_fe")])) == 2
    assert len(merge_question_candidates([q("official_rate_grade"), q("rate_grade_be"), q("rate_grade_fe")])) == 3
    other_item = q("official_rate_grade").model_copy(update={"item_ids": ["B"]})
    assert len(merge_question_candidates([other_item, q("rate_grade_be")])) == 2
    # Non-grade facts with similar wording never merge into a grade question.
    assert len(merge_question_candidates([q("upgrade_scope"), q("rate_grade_be")])) == 2
    # CL-DEV-020 (Terra): a business fact named with "grade" must not join the rate grade question.
    assert len(merge_question_candidates([q("member_grade_history_storage"), q("rate_grade_be")])) == 2
    assert len(merge_question_candidates([q("be_rate_grade"), q("rate_grade_be")])) == 1


def test_runtime_scope_block_is_separate_from_final_block():
    from app.orchestration.clarification_gate import blocked_items
    from app.orchestration.run_coordination import Assumption
    coord = CoordinationState(assumptions=[Assumption(gap_ids=["g"], slot="gate:DEFER:final_review:rate",
        item_ids=["A"], stage="agent3", kind="unasked", text="단가 확인 전")])
    assert finalization_pending(coord) and not blocked_items(coord)


def test_role_fixture_projection_excludes_gold_and_future_answers():
    from eval.clarifier.phase2 import frozen_gate_input
    from eval.clarifier.role_fixtures import load_fixtures
    from copy import deepcopy
    env = load_fixtures()[0]
    original = frozen_gate_input(env)
    contaminated = deepcopy(env)
    contaminated["gold_gaps"] = [{"expected_actions": ["ASK"], "marker": "NEVER_TRANSMIT_GOLD"}]
    contaminated["expected_continuation"] = ["NEVER_TRANSMIT_FUTURE"]
    assert frozen_gate_input(contaminated) == original
    assert "NEVER_TRANSMIT" not in json.dumps(original)


def test_writer_scope_is_fixed_and_no_ask_means_no_call():
    from eval.clarifier.phase2 import run_writer
    client = Client()
    assert run_writer({"confirmed_ask": [], "sources": []}, client)["questions"] == []
    assert not client.calls


def test_blind_is_unreadable_without_model_lock(tmp_path):
    from eval.clarifier.phase2 import Evaluation
    from eval.clarifier.budget import BudgetStop
    runner = object.__new__(Evaluation)
    runner.out = tmp_path
    with pytest.raises(BudgetStop, match="model lock"):
        runner.replay(data=tmp_path / "must-not-be-read", cells={}, blind=True)


def test_R06_effort_spread_does_not_promote_a_mandatory_question(monkeypatch):
    from app.agents.agent3.effort_questions import effort_questions
    from app.agents.agent3.draft import EffortPrediction
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    prediction = EffortPrediction(low_quarters=4, expected_quarters=12, high_quarters=40,
        rationale="재사용 가능성 차이", low_assumption="기존 모듈", high_assumption="신규 모듈",
        condition={"slot": "integration_shape", "question": "연동 구조", "target": "pm"})
    q = effort_questions("C", [(["A"], None, prediction)])[0]
    assert not q.blocking and "1~10 MD" in q.assumption_if_unknown


def test_R01_unknown_technical_condition_can_continue_with_an_explicit_range():
    g = gap("effort_condition_shape")
    prior = PMQuestion(question_id="previous", gap_ids=[g.gap_id], field=g.slot, slot=g.slot, item_ids=["A"],
        text="구현 규모?", status="resolved", disposition="unknown", answer="모름", stage="agent3")
    coord = reconcile(Client(), [g], CoordinationState(questions=[prior]))
    assert len(coord.questions) == 1 and not finalization_pending(coord)
    assert coord.assumptions[0].policy.action == "ASSUME"


def test_R02_explicit_request_fact_is_resolved_without_asking():
    client = Client("RESOLVE", support_quote="엑셀 파일", evidence_refs=["request:message_text"])
    coord = reconcile(client, [gap("export_format")], context={"message_text": "엑셀 파일로 내려받기"})
    assert not coord.questions and coord.assumptions[0].kind == "resolved"
    assert coord.assumptions[0].evidence[0].source_type == "request"


def test_R03_verified_github_fact_resolves_system_state_but_is_not_a_contract():
    client = Client("RESOLVE", gap_type="existing_system_state", support_quote="공통 조회 구현 완료", evidence_refs=["repo#42"])
    coord = reconcile(client, [gap("integration_state")], context={"message_text": "조회 기능 확장", "verified_sources": [
        {"ref": "repo#42", "source": "activity", "system": "github", "text": "공통 조회 구현 완료", "verified": True}]})
    assert coord.assumptions[0].kind == "resolved"
    assert coord.assumptions[0].evidence[0].system == "github"
    assert coord.assumptions[0].evidence[0].source_type == "activity"


def test_R04_unknown_target_defers_only_that_item_and_does_not_draft_hidden_questions():
    from app.orchestration.clarification_gate import blocked_items
    g, client = gap("request_target", stage="agent1"), Client()
    coord = Clarifier(client, gate_enabled=True).reconcile(CoordinationState(), [g],
        item_text={"A": "미확인 화면", "B": "명확한 내보내기"}, evidence_context=lambda: {"message_text": "요청", "defer_item_questions": True})
    assert not coord.questions and blocked_items(coord) == {"A"}
    assert all(c["tool_name"] != "write_confirmed_questions" for c in client.calls)
    assert finalization_pending(coord)


def test_R12_policy_answer_is_idempotent_and_preserves_fixed_upstream():
    from test_run_coordination import Flow
    from app.orchestration.run_coordination import SaveCoordination, AnswerQuestion, QuestionPolicy
    f = Flow()
    for role in ("agent1", "agent2", "agent3"):
        f.complete(role, role + "-fixed", {})
    q = PMQuestion(question_id="grade", field="rate_grade_be", slot="rate_grade_be", stage="agent3", text="공식 등급?", blocking=False,
        policy=QuestionPolicy(block_level="final_review", answer_owner="pm", information_need="공식 등급", affected_stages=["agent3"], priority=90))
    f.client.save_coordination(f.request(SaveCoordination, state=CoordinationState(questions=[q])))
    request = f.request(AnswerQuestion, question_id="grade", answer="중급", answered_by="pm", disposition="provided")
    first = f.client.answer_question(request)
    assert f.client.answer_question(request).replayed
    run = f.client.get_coordinated_run("run")
    assert len(run.coordination.answers) == 1 and len(run.coordination.questions[0].answer_history) == 1
    assert not run.state.agents["agent1"].stale and not run.state.agents["agent2"].stale
    assert run.state.agents["agent3"].stale


def test_semantic_duplicate_can_reference_a_later_candidate_without_two_questions():
    class MergeClient(Client):
        def complete_structured(self, **kw):
            result = super().complete_structured(**kw)
            if kw["tool_name"] == "decide_clarification":
                ds = result.parsed.decisions
                for d in ds:
                    d.action, d.gap_type, d.answer_owner, d.answerability = "ASK", "business_intent", "pm", "high"
                    d.information_need = "공개할 고객 범위"
                ds[0].same_as = ds[1].gap_id
            return result
    a, b = gap("audience"), gap("customer_scope").model_copy(update={"missing": "공개 대상 고객의 범위"})
    coord = reconcile(MergeClient(), [a, b])
    assert len(coord.questions) == 1
    assert set(coord.questions[0].gap_ids) == {a.gap_id, b.gap_id}


def test_contract_answer_without_verified_document_does_not_confirm_scope():
    g, client = gap("scope_missing", stage="agent2"), Client("RESOLVE", gap_type="contract_evidence")
    q = PMQuestion(question_id="prior", gap_ids=[g.gap_id], field=g.slot, slot=g.slot, item_ids=["A"],
        text="계약 근거?", status="resolved", answer="기존 계약 포함이라고 생각함", disposition="provided", stage="agent2")
    coord = reconcile(client, [g], CoordinationState(questions=[q]))
    assert finalization_pending(coord)
    assert not any(a.kind == "resolved" for a in coord.assumptions)


def test_eval_calculation_outputs_cannot_mutate_next_models_fixed_snapshot(monkeypatch):
    from contextlib import contextmanager
    from eval.clarifier import dependencies
    from eval.clarifier.fixtures import run_agent3_effort
    from eval.clarifier.role_fixtures import load_fixtures
    from eval.clarifier.clients import digest
    from app.agents.agent3.orchestration import Agent3Orchestration
    fixture = load_fixtures()[0]["input"]["agent3"]
    before = digest(fixture)
    @contextmanager
    def generated_calculation_response(value, events):
        value["calculation_responses"]["new-output-only"] = {"synthetic_generated_response": True}
        yield
    monkeypatch.setattr(dependencies, "frozen_dependencies", generated_calculation_response)
    monkeypatch.setattr(Agent3Orchestration, "estimate_impact", lambda self, inp: {"impact": {}, "needs": []})
    result = run_agent3_effort(fixture, Client())
    assert digest(fixture) == before
    assert result["input_hash"] == before


def test_supervisor_system_instruction_matches_unestimable_document_guard(monkeypatch):
    from app.orchestration.decision import choose_action
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    class DecisionClient:
        def complete_structured(self, **kw):
            assert "quote_ready" in kw["system"] and "반드시 scope_response" in kw["system"]
            assert json.loads(kw["user"])["quote_readiness"]["state"] == "not_estimable"
            return SimpleNamespace(parsed=kw["schema"].model_validate({"action": "draft_documents",
                "args": {"item_ids": ["A"], "kind": "scope_response"}, "reason": "미산정 사유 회신"}))
    decision = choose_action(DecisionClient(), state_summary={"impact": {"estimates": [{"status": "not_estimable"}]}},
        allowed_actions={"draft_documents", "hold"}, item_ids={"A"})
    assert decision.args["kind"] == "scope_response"


def test_incomplete_quote_classification_preserves_ordinary_drafts():
    from app.orchestration.decision import requires_scope_reply
    assert requires_scope_reply({"estimates": [{"status": "not_estimable"}]})
    assert requires_scope_reply({"needs": [{"kind": "missing_standard", "blocking": True}]})
    assert requires_scope_reply({"questions": [{"field": "rate_grade_ux", "status": "open"}]})
    assert not requires_scope_reply({"estimates": [{"status": "draft", "lines": [{"md": 1}]}]})


def test_R07_important_business_decision_stays_an_essential_question():
    client = Client("ASK", gap_type="business_intent", answer_owner="client", answerability="high", block_level="item",
        information_need="외부 이용자의 접근 허용 여부", affected_outputs=["feasibility", "scope"], assumption_feasible=False, assumption=None)
    coord = reconcile(client, [gap("audience")])
    assert len(coord.questions) == 1 and coord.questions[0].blocking
    assert coord.questions[0].policy.answer_owner == "client"


def test_R09_failed_search_is_not_reported_as_information_absence():
    client = Client("INVESTIGATE")
    def failed(_):
        raise ConnectionError("temporary")
    clarifier = Clarifier(client, gate_enabled=True, search=failed)
    clarifier.reconcile(CoordinationState(), [gap(resolvable_by=["docs", "pm"])], item_text={"A": "대상"},
        evidence_context=lambda: {"message_text": "요청"})
    last = [json.loads(c["user"]) for c in client.calls if c["tool_name"] == "decide_clarification"][-1]
    statuses = list(last["context"]["retrieval_status"].values())[0]
    assert {"source": "contract", "status": "error", "error_type": "ConnectionError"} in statuses
    assert not any(s["source"] == "contract" and s["status"] == "empty" for s in statuses)


def test_writer_cannot_add_a_fact_or_change_the_confirmed_intent():
    from app.orchestration.clarification_gate import ConfirmedQuestion, validated_question
    g = gap("policy")
    d = decision(g, information_need="접근 허용 대상", gap_type="business_intent", answer_owner="client", answerability="high")
    draft = ConfirmedQuestion(gap_id=g.gap_id, question="접근 허용 대상과 새로운 결제 승인자도 정해주시겠어요?")
    text, choices, _, reason = validated_question(draft, merge_gaps([g])[0], d, [])
    assert text == "접근 허용 대상은 무엇인가요?" and not choices and reason


def test_writer_choices_require_actual_support_and_no_overlapping_ranges():
    from app.orchestration.clarification_gate import ConfirmedQuestion, validated_question
    g, sources = gap("quantity"), [{"ref": "e1", "source": "request", "text": "1~10건 또는 2~3건", "verified": True}]
    d = decision(g, information_need="처리 대상 수량")
    draft = ConfirmedQuestion(gap_id=g.gap_id, question="처리 대상 수량은 무엇인가요?", choices=[
        {"label": "1~10건", "kind": "fact", "evidence_refs": ["e1"]},
        {"label": "2~3건", "kind": "fact", "evidence_refs": ["e1"]}])
    assert validated_question(draft, merge_gaps([g])[0], d, sources)[1] == []
    draft.choices = [draft.choices[0].model_copy(update={"label": "없는 계약 조건"})]
    assert validated_question(draft, merge_gaps([g])[0], d, sources)[1] == []


def test_question_priority_preserves_safety_and_maximum_four():
    class PriorityClient(Client):
        def complete_structured(self, **kw):
            value = super().complete_structured(**kw)
            if kw["tool_name"] == "decide_clarification":
                for index, d in enumerate(value.parsed.decisions):
                    d.action, d.gap_type, d.answer_owner, d.answerability = "ASK", "business_intent", "pm", "high"
                    d.materiality = "high" if index == 4 else "medium"
                    d.information_need = f"구매 정책 {index + 1}의 적용 여부"
            return value
    gaps = [gap(f"purchase_policy_{i}").model_copy(update={"missing": f"독립 구매 정책 {i}의 적용 범위"}) for i in range(5)]
    coord = reconcile(PriorityClient(), gaps)
    assert len(coord.questions) == 4
    assert coord.questions[0].slot == "purchase_policy_4"


def test_new_a3_proposal_reports_information_needs_without_question_wording():
    from app.agents.agent3.information_needs import information_schema, compatibility_questions
    from app.agents.agent3.draft import Agent3ImpactDraft
    from pydantic import ValidationError
    schema = information_schema(Agent3ImpactDraft)
    raw = {"estimates": [{"item_numbers": [1], "status": "not_estimable", "reason": "공식 등급 확인 필요", "lines": []}],
        "questions": [], "information_needs": [{"item_numbers": [1], "slot": "business_policy", "missing": "대상 고객 범위",
            "information_type": "business_intent", "uncertainty": "공개 대상이 미확정", "affected_outputs": ["scope"],
            "answer_owner": "client", "retrievability": "none", "assumption": None, "scenarios": [], "evidence_refs": []}]}
    proposal = schema.model_validate(raw)
    assert not proposal.questions and not compatibility_questions(proposal)[0].blocking
    raw["questions"] = [{"item_numbers": [1], "text": "몇 파일인가요?", "reason": "규모"}]
    with pytest.raises(ValidationError):
        schema.model_validate(raw)


def test_invented_gaps_are_dropped_not_judged_and_missing_gaps_still_fail():
    from app.orchestration.clarification_gate import ClarificationGate
    g = gap()
    row = {"action": "ASSUME", "block_level": "none", "gap_type": "implementation_detail", "answer_owner": "technical_owner",
           "answerability": "low", "materiality": "low", "reason": "근거"}
    class Extra:
        def __init__(self, ids): self.ids = ids
        def complete_structured(self, **kw):
            return SimpleNamespace(parsed=kw["schema"].model_validate({"decisions": [{"gap_id": i, **row} for i in self.ids]}))
    payload = {"gaps": [{"gap_id": g.gap_id}]}
    gate = ClarificationGate(Extra([g.gap_id, "official-rate", "contract-baseline"]))
    assert list(gate.decide(payload)) == [g.gap_id] and gate.ignored_gap_ids == ["official-rate", "contract-baseline"]
    with pytest.raises(ValueError):
        ClarificationGate(Extra(["official-rate"])).decide(payload)


def test_initial_investigation_never_blocks_before_the_lookup():
    g = gap()
    merged = merge_gaps([g])[0]
    d = apply_policy(decision(g, "INVESTIGATE", gap_type="existing_system_state", block_level="item"), merged, sources=[], all_item_ids=["A"])
    assert (d.action, d.block_level) == ("INVESTIGATE", "none")


def test_sole_analyzable_item_is_not_deferred_when_constraints_or_estimate_requests_exist():
    client = Client("ASK", gap_type="business_intent", answer_owner="client", answerability="high",
                    materiality="high", block_level="item", affected_outputs=["feasibility"],
                    assumption_feasible=False, assumption=None)
    clarifier = Clarifier(client, gate_enabled=True)
    coord = clarifier.reconcile(
        CoordinationState(),
        [gap("policy")],
        item_text={"A": "리뷰 기능", "R2": "오픈일 유지", "R3": "견적 요청"},
        evidence_context=lambda: {"message_text": "요청", "defer_item_questions": True, "analyzable_item_ids": ["A"]},
    )
    assert len(coord.questions) == 1
    assert coord.questions[0].reason == "고객에게 요청한 기능을 제공할 수 있는지 안내하기 위해 확인이 필요해요."
    assert coord.questions[0].policy.affected_outputs == ['feasibility']
    assert not any(a.slot.startswith("gate:DEFER:item:") for a in coord.assumptions)


def test_evidence_ref_prefers_source_title_over_raw_text():
    from app.orchestration.clarification_gate import evidence_ref
    ref = evidence_ref({"ref": "workbook:abc", "source": "activity", "system": "workbook",
                        "title": "업로드된 운영 자료(WBS·인력 투입 계획)", "text": '{"data": {"note": "raw"}}'})
    assert ref.title == "업로드된 운영 자료(WBS·인력 투입 계획)"


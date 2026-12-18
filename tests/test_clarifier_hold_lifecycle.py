"""Clarifier V2 hold lifecycle regressions (gap → decision → block → ask → release → rerun).

Deterministic fixtures and mocks only, no provider. Real-run logs were not available in this
workspace; the CR-10 / EKS XLSX (848aee98…, c9757ab3…), CR-09 (ddc766f4…) and CR-06 cases are
rebuilt from their reported symptoms and named after them (simulated reproduction, not replay).
"""
import copy
import json
from types import SimpleNamespace

import pytest

from app.agents.agent3.contracts import Agent3Need
from app.agents.gaps import make_gap_id, normalize_slot
from app.core.config import settings
from app.orchestration.clarification_gate import (
    FINAL_HOLD, QUESTION_LIMIT_HOLD, REQUIRED_FALLBACK_QUESTION, blocked_items, effective_need_blocking,
    effective_needs, finalization_pending, release_paths, unreleasable_holds,
)
from app.orchestration.clarifier import Clarifier
from app.orchestration.decision import quote_readiness
from app.orchestration.run_coordination import (
    Assumption, CoordinationState, PMQuestion, QuestionPolicy, questions_within_limits,
)
from schema.schemas import InfoGap

ITEMS = {"A": "엑셀(XLSX) 다운로드 추가", "B": "주문 목록 필터 추가"}


def need_gap(topic, *, items=("A",), kind="client_input", target="pm", blocking=True, stage="agent3"):
    """The Gate gap that gaps_from_output builds for a legacy Agent 3 need."""
    slot = normalize_slot(f"need:{kind}:{topic}", "need")
    return InfoGap(gap_id=make_gap_id(stage, list(items), slot), stage=stage, item_ids=list(items), slot=slot,
                   missing=topic, impact="영향 산정에 필요합니다.", blocking=blocking, target=target,
                   resolvable_by=["pm", "docs", "activity"])


def plain_gap(slot, missing, *, items=("A",), stage="agent3", target="pm", blocking=True, **kw):
    return InfoGap(gap_id=make_gap_id(stage, list(items), slot), stage=stage, item_ids=list(items), slot=slot,
                   missing=missing, blocking=blocking, target=target, **kw)


def legacy_need(topic, *, items=("A",), kind="client_input"):
    return Agent3Need(kind=kind, item_ids=list(items), topic=topic, source="agent3", target="pm").model_dump()


class Gate:
    """Provider mock. ``rules`` maps a gap slot (prefix) to a decision override."""

    def __init__(self, rules=None, *, default=None, writer=True):
        self.calls, self.rules, self.writer = [], rules or {}, writer
        self.default = default or {"action": "ASSUME", "gap_type": "existing_system_state", "answer_owner": "technical_owner",
                                   "answerability": "low", "materiality": "medium", "assumption_feasible": True,
                                   "assumption": "기존 다운로드 모듈을 확장한다고 가정하고 범위로 산정"}

    def decision(self, gap):
        rule = next((v for k, v in self.rules.items() if gap["slot"].startswith(k)), {})
        return {"gap_id": gap["gap_id"], "block_level": "none", "reason": "검증용 정책 근거", **self.default, **rule}

    def complete_structured(self, **kw):
        self.calls.append(kw["tool_name"])
        payload = json.loads(kw["user"])
        if kw["tool_name"] == "decide_clarification":
            value = {"decisions": [self.decision(g) for g in payload["gaps"]]}
        elif kw["tool_name"] == "write_confirmed_questions":
            if not self.writer:
                raise RuntimeError("writer unavailable")
            value = {"questions": [{"gap_id": g["gap_id"], "question": f"{g['information_need']}을 알려주시겠어요?"}
                                   for g in payload["confirmed_ask"]]}
        elif kw["tool_name"] == "plan_evidence_search":
            value = {"searches": []}
        else:
            raise AssertionError(kw["tool_name"])
        return SimpleNamespace(parsed=kw["schema"].model_validate(value))


def reconcile(gate, gaps, coord=None, *, ask_new=True, context=None):
    ctx = {"message_text": "주문 목록을 엑셀로 내려받게 해 주세요.", **(context or {})}
    return Clarifier(gate, gate_enabled=True).reconcile(coord or CoordinationState(), gaps, item_text=dict(ITEMS),
                                                        evidence_context=lambda: dict(ctx), ask_new=ask_new)


def answered(question_id, text, answer, *, items=("A",), slot="jira_write", disposition="provided", target="pm"):
    return PMQuestion(question_id=question_id, item_ids=list(items), field=slot, slot=slot, text=text, stage="agent3",
                      status="resolved", disposition=disposition, answer=answer, target=target,
                      policy=QuestionPolicy(block_level="item", answer_owner=target, information_need=text, priority=50))


ASK_ITEM = {"action": "ASK", "block_level": "item", "gap_type": "business_intent", "answer_owner": "pm",
            "answerability": "high", "materiality": "high", "assumption_feasible": False, "assumption": None}


# ---------------------------------------------------------------- 1~4: decision vs legacy need

def test_cr10_eks_xlsx_assume_settles_the_legacy_blocking_need():
    """CASE 1 (EKS dev 848aee98…, local CR-10 c9757ab3…): Gate ASSUME, legacy need blocking=true."""
    topic = "기존 XLSX 다운로드 모듈 재사용 가능 여부"
    coord = reconcile(Gate(), [need_gap(topic)])
    assert not coord.questions and not finalization_pending(coord)
    assert coord.assumptions[0].slot.startswith("gate:ASSUME:none:")
    impact = {"estimates": [{"item_ids": ["A"], "status": "draft"}], "needs": [legacy_need(topic)]}
    assert quote_readiness(impact)["state"] == "evidence_pending"           # before: raw report blocks
    needs, audit = effective_needs(coord, impact["needs"])
    assert needs[0]["blocking"] is False and audit[0]["original_blocking"] is True
    assert quote_readiness({**impact, "needs": needs})["state"] == "estimated"


def test_assume_never_releases_a_separate_required_block_on_the_same_item():
    assumed, required = "기존 XLSX 모듈 재사용 여부", "다운로드 허용 사용자 범위"
    gate = Gate({normalize_slot(f"need:client_input:{required}", ""): ASK_ITEM})
    coord = reconcile(gate, [need_gap(assumed), need_gap(required)])
    assert effective_need_blocking(coord, legacy_need(assumed)) is False
    assert effective_need_blocking(coord, legacy_need(required)) is True     # same item, other fact
    assert [q.blocking for q in coord.questions] == [True] and blocked_items(coord) == {"A"}


def test_resolved_need_regenerated_by_a_rerun_does_not_block_again():
    topic = "주문 목록 화면 이름"
    gate = Gate(default={"action": "RESOLVE", "gap_type": "existing_system_state", "answer_owner": "agent",
                         "answerability": "high", "materiality": "medium", "evidence_refs": ["request:message_text"],
                         "support_quote": "주문 목록을 엑셀로 내려받게"})
    first = reconcile(gate, [need_gap(topic)])
    again = reconcile(gate, [need_gap(topic)], CoordinationState.model_validate(first.model_dump(mode="json")))
    assert gate.calls == ["decide_clarification"]                              # cached, no new call
    assert again.assumptions[0].kind == "resolved"
    assert effective_need_blocking(again, legacy_need(topic)) is False


def test_ignored_nonessential_need_does_not_block():
    topic = "다운로드 버튼 아이콘 색상"
    gate = Gate(default={"action": "IGNORE", "gap_type": "irrelevant", "answer_owner": "pm", "answerability": "high",
                         "materiality": "low"})
    coord = reconcile(gate, [need_gap(topic)])
    assert not coord.questions and not coord.assumptions
    assert effective_need_blocking(coord, legacy_need(topic)) is False
    # A later different decision for the same gap wins over the old IGNORE record.
    coord.assumptions.append(Assumption(gap_ids=[need_gap(topic).gap_id], slot="gate:DEFER:item:x", item_ids=["A"],
                                        stage="agent3", kind="unasked", text="보류"))
    assert effective_need_blocking(coord, legacy_need(topic)) is True


# ---------------------------------------------------------------- 5~6: answer reuse

def test_cr09_reworded_need_reuses_the_answered_jira_permission():
    """CASE 2 (local CR-09 ddc766f4…): answered, Agent 3 re-reports it in other words."""
    prior = answered("q-jira", "Jira에 이슈를 생성할 쓰기 권한이 있나요?", "예, 서비스 계정에 쓰기 권한이 있습니다")
    gate = Gate({"need:": ASK_ITEM})
    coord = reconcile(gate, [need_gap("Jira 이슈 쓰기 권한 보유 여부 확인")], CoordinationState(questions=[prior]))
    assert len(coord.questions) == 1 and "write_confirmed_questions" not in gate.calls
    assert coord.assumptions[-1].kind == "resolved" and "기존 확인 답변 반영" in coord.assumptions[-1].text
    assert not blocked_items(coord) and not finalization_pending(coord)
    assert effective_need_blocking(coord, legacy_need("Jira 이슈 쓰기 권한 보유 여부 확인")) is False


@pytest.mark.parametrize("topic", ["Jira 읽기 권한 범위", "Slack 알림 채널 이름"])
def test_really_new_information_is_still_asked(topic):
    prior = answered("q-jira", "Jira에 이슈를 생성할 쓰기 권한이 있나요?", "예")
    coord = reconcile(Gate({"need:": ASK_ITEM}), [need_gap(topic)], CoordinationState(questions=[prior]))
    assert len(coord.questions) == 2 and coord.questions[-1].status == "open" and coord.questions[-1].blocking


# ---------------------------------------------------------------- 7~8: granular holds

def test_defer_item_holds_only_that_item_and_gets_an_answerable_question():
    gate = Gate({"need:": {**ASK_ITEM, "action": "DEFER"}})
    coord = reconcile(gate, [need_gap("필터 기본값을 고객이 정해야 하는지", items=("B",))])
    assert blocked_items(coord) == {"B"}                                       # A keeps being analyzed
    assert len(coord.questions) == 1 and coord.questions[0].item_ids == ["B"]
    assert not unreleasable_holds(coord)


def test_defer_final_review_keeps_the_draft_and_blocks_only_finalization():
    gate = Gate(default={"action": "DEFER", "gap_type": "contract_evidence", "answer_owner": "pm", "answerability": "low",
                         "materiality": "high", "block_level": "final_review"})
    coord = reconcile(gate, [plain_gap("scope_missing", "변경합의서 승인 여부", stage="agent2")])
    assert not coord.questions and not blocked_items(coord) and finalization_pending(coord)
    assert release_paths(coord, coord.assumptions[0]) == ["pm_scope_judgment"]


# ---------------------------------------------------------------- 9~10: PM judgment sync

def _cr06_hold():
    gate = Gate(default={"action": "DEFER", "gap_type": "contract_evidence", "answer_owner": "pm", "answerability": "low",
                         "materiality": "high"})
    g = plain_gap("scope_missing", "변경합의서 승인 여부 미확인", stage="agent2")
    coord = reconcile(gate, [g])
    coord.hold_reason = FINAL_HOLD
    return gate, g, coord


def test_cr06_pm_scope_judgment_releases_the_contract_final_review_hold():
    """CASE 3 (local CR-06): PM sets the scope judgment; the old DEFER must be re-evaluated."""
    gate, g, coord = _cr06_hold()
    coord.pm_judgments = {"A": "in_scope"}
    after = reconcile(gate, [g], coord)
    assert not finalization_pending(after) and after.hold_reason is None
    assert after.assumptions[-1].kind == "resolved" and "담당자 범위 판단 반영" in after.assumptions[-1].text
    assert gate.calls.count("decide_clarification") == 1                       # settled without a model call


def test_pm_judgment_keeps_unrelated_required_holds_and_can_be_withdrawn():
    gate, g, coord = _cr06_hold()
    rate = plain_gap("rate_grade_be", "BE 투입 등급")
    tech = need_gap("다운로드 대용량 처리 방식")
    gate.rules = {"rate_grade_": {"action": "ASK", "gap_type": "pricing_policy", "answer_owner": "pm"},
                  "need:": {"action": "ASSUME", "gap_type": "implementation_detail"}}
    coord.pm_judgments = {"A": "out_of_scope"}
    after = reconcile(gate, [g, rate, tech], coord)
    assert finalization_pending(after)                                        # official grade still protects
    assert any(a.slot.startswith("gate:ASK:final_review:rate_grade_be") for a in after.assumptions)
    assert not any(a.slot.startswith("gate:DEFER:final_review:scope_missing") for a in after.assumptions)
    # Withdrawn ("unclear") judgment: the contract gap goes back to the Gate and protects again.
    after.pm_judgments = {"A": "unclear"}
    again = reconcile(gate, [g, rate, tech], after)
    assert any(a.slot.startswith("gate:DEFER:final_review:scope_missing") for a in again.assumptions)


# ---------------------------------------------------------------- 11~14: protections and limits

def test_official_rate_stays_protected_and_is_asked_even_after_the_first_draft():
    coord = reconcile(Gate({"rate_grade_": {"action": "ASK", "gap_type": "pricing_policy", "answer_owner": "pm"}}),
                      [plain_gap("rate_grade_be", "BE 투입 등급")], ask_new=False)
    assert finalization_pending(coord) and len(coord.questions) == 1 and not coord.questions[0].blocking
    assert not unreleasable_holds(coord)


PRICED = {"rate_card_id": "card-1", "input_hash": "84380a03088967d4aa", "policy_status": "SYNTHETIC",
          "provisional_reasons": ["policy:SYNTHETIC", "expenses:NOT_ENTERED"],
          "lines": [{"role": "PM", "sell_rate": 740000}, {"role": "BE", "sell_rate": 330000}]}
PRICING_ASK = {"action": "ASK", "block_level": "final_review", "gap_type": "pricing_policy", "answer_owner": "pm",
               "answerability": "high", "materiality": "high", "assumption_feasible": False, "assumption": None,
               "information_need": "이번 변경 견적에 적용할 승인된 직군별 단가표"}


def priced_context(pricing=PRICED):
    from app.orchestration.clarification_gate import calculation_source
    return {"verified_sources": [calculation_source(pricing)]}


def test_rate_priced_by_the_server_calculator_is_never_asked_to_the_pm():
    """Local run 92d13dd2: a registered card priced every line, yet "approved rate card?" was asked."""
    gaps = [plain_gap("approved_quote_rate", "변경 견적에 적용할 승인된 직군별 단가 또는 견적 산정 정책"),
            need_gap("추가 견적 금액 산정 기준")]
    gate = Gate(default=PRICING_ASK)
    coord = reconcile(gate, gaps, ask_new=False, context=priced_context())
    assert not coord.questions and not finalization_pending(coord)
    resolved = [a for a in coord.assumptions if a.kind == "resolved"]
    assert len(resolved) == 2 and all("등록 단가표" in a.text for a in resolved)
    assert effective_need_blocking(coord, legacy_need("추가 견적 금액 산정 기준")) is False


def test_calculation_policy_and_expenses_are_not_shown_to_the_gate():
    """Impact estimates are labor-only: the policy status and expense review are not reasons to ask."""
    from app.orchestration.clarification_gate import calculation_source
    source = calculation_source(PRICED)
    assert "SYNTHETIC" not in source["text"] and "expenses" not in source["text"]
    coord = reconcile(Gate(default=PRICING_ASK), [plain_gap("approved_quote_rate", "승인 단가")],
                      context=priced_context())
    assert not coord.questions and [a.kind for a in coord.assumptions] == ["resolved"]


def test_unpriced_role_or_grade_choice_is_still_asked():
    from app.orchestration.clarification_gate import calculation_source
    assert calculation_source({**PRICED, "lines": [{"role": "PM", "sell_rate": None}]}) is None
    assert calculation_source({**PRICED, "rate_card_id": None}) is None
    without_card = reconcile(Gate(default=PRICING_ASK), [plain_gap("approved_quote_rate", "승인 단가")], ask_new=False)
    assert finalization_pending(without_card) and len(without_card.questions) == 1
    grade = reconcile(Gate({"rate_grade_": {"action": "ASK", "gap_type": "pricing_policy", "answer_owner": "pm"}}),
                      [plain_gap("rate_grade_be", "BE 투입 등급")], ask_new=False, context=priced_context())
    assert finalization_pending(grade) and len(grade.questions) == 1           # grade choice stays a PM decision


def test_agent3_is_told_that_the_server_prices_from_the_registered_card():
    from app.agents.agent3.prompts import PRICING_RULE, build_user_prompt
    from test_agent3_quote_prompt import _input
    inp = _input()
    prompt = json.loads(build_user_prompt(inp, priced_roles={"PM", "BE"}))
    assert prompt["pricing_context"] == {"rate_card_registered": True, "roles_with_rates": ["BE", "PM"],
                                         "calculated_by": "server", "rule": PRICING_RULE}
    assert "서버 계산기" in PRICING_RULE and "보고하지 않는다" in PRICING_RULE
    assert "pricing_context" not in json.loads(build_user_prompt(inp))      # no card, no claim


SCHEDULE_ASK = {"action": "ASK", "block_level": "final_review", "gap_type": "schedule", "answer_owner": "pm",
                "answerability": "high", "materiality": "high", "assumption_feasible": True,
                "assumption": "인력과 배포 일정이 확보될 경우를 전제로 예비 일정을 검토하되 희망일은 확정하지 않습니다.",
                "information_need": "희망 반영일 전 개발·검증 인력과 배포 일정 확보 여부",
                "affected_outputs": ["schedule", "feasibility"]}


def test_schedule_is_confirmed_at_final_review_with_the_conditional_schedule_and_choices():
    """Local run 6cff2c2b: an open-ended "인력·배포 확보 여부는 무엇인가요?" becomes a confirmation."""
    from app.orchestration.clarification_gate import SCHEDULE_CHOICES, schedule_facts
    impact = SimpleNamespace(
        schedule_detail={"work_business_days_by_role": {"BE": 2, "FE": 1, "PM": 1, "QA": 1}, "estimated_end_date": None},
        impact_workbook={"data": {"people": [{"name": "임종석", "role": "PM"}, {"name": "김태민", "role": "BE"}]}})
    a1 = SimpleNamespace(items=[SimpleNamespace(item_type="deadline", text="희망 반영일: 2026년 12월 30일")])
    facts = schedule_facts(impact, a1)
    assert facts["unstaffed_roles"] == ["FE", "QA"] and facts["deadline"] == "희망 반영일: 2026년 12월 30일"
    coord = reconcile(Gate(default=SCHEDULE_ASK), [plain_gap("delivery_capacity", "희망 반영일까지 인력·배포 일정 확보 여부")],
                      ask_new=False, context={"schedule_facts": facts})
    [q] = coord.questions
    assert q.text.startswith("요청 일정(희망 반영일: 2026년 12월 30일)을 어떻게 확정할까요?")
    assert "BE 2일·FE 1일·PM 1일·QA 1일(전일 투입 기준)" in q.text and "FE·QA 담당 인력 없음" in q.text
    assert q.choices == SCHEDULE_CHOICES and q.allow_other                       # UI adds "기타 직접 입력"
    assert not q.blocking and finalization_pending(coord) and not unreleasable_holds(coord)


@pytest.mark.parametrize("answer", ["조건부 일정으로 안내 (담당자 배정 후 확정)", "FE 임종석, QA 김태민 배정 · 12월 29일 배포"])
def test_schedule_choice_or_free_answer_releases_the_final_hold(answer):
    facts = {"work_business_days_by_role": {"BE": 2}, "estimated_end_date": None, "unstaffed_roles": [], "deadline": None}
    gap = plain_gap("delivery_capacity", "인력·배포 일정 확보 여부")
    gate = Gate(default=SCHEDULE_ASK)
    coord = reconcile(gate, [gap], ask_new=False, context={"schedule_facts": facts})
    q = coord.questions[0]
    q.status, q.answer, q.disposition = "resolved", answer, "provided"
    again = reconcile(gate, [gap], CoordinationState.model_validate(coord.model_dump(mode="json")), ask_new=False,
                      context={"schedule_facts": facts})
    assert len(again.questions) == 1 and not finalization_pending(again)
    assert any(a.kind == "resolved" and answer in a.text for a in again.assumptions)


def test_computed_end_date_is_shown_and_missing_facts_keep_the_writer_question():
    from app.orchestration.clarification_gate import schedule_question
    text, _ = schedule_question({"estimated_end_date": "2026-12-24", "work_business_days_by_role": {"BE": 2}})
    assert text == "반영 일정을 어떻게 확정할까요? 조건부 일정: 완료 예상일 2026-12-24."
    coord = reconcile(Gate(default=SCHEDULE_ASK), [plain_gap("delivery_capacity", "인력·배포 일정 확보 여부")], ask_new=False)
    assert coord.questions[0].choices == [] and "조건부 일정" not in coord.questions[0].text


def test_not_estimable_still_requires_input_after_needs_are_settled(monkeypatch):
    from app.agents.agent3.orchestration import settled_status
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", True)
    out = SimpleNamespace(status="NEEDS_INPUT", questions=[], needs=[],
                          estimates=[SimpleNamespace(status="draft"), SimpleNamespace(status="not_estimable")])
    assert settled_status(out) == "NEEDS_INPUT"
    out.estimates = [SimpleNamespace(status="draft")]
    assert settled_status(out) == "IMPACT_DRAFT_READY"


def test_required_question_passes_the_optional_budget_but_not_the_hard_ceiling():
    answered_four = [answered(f"q{n}", f"질문 {n}", "예", slot=f"s{n}") for n in range(4)]
    gate = Gate({"need:": ASK_ITEM})
    coord = reconcile(gate, [need_gap("다운로드 허용 사용자 범위")], CoordinationState(questions=answered_four))
    assert len(coord.questions) == 5 and coord.questions[-1].status == "open"
    optional = Gate({"need:": {**ASK_ITEM, "materiality": "medium", "block_level": "none"}})
    coord = reconcile(optional, [need_gap("파일 이름 규칙")], CoordinationState(questions=answered_four))
    assert len(coord.questions) == 4                                           # optional budget unchanged
    eight = [answered(f"q{n}", f"질문 {n}", "예", slot=f"s{n}") for n in range(8)]
    coord = reconcile(gate, [need_gap("다운로드 허용 사용자 범위")], CoordinationState(questions=eight))
    assert len(coord.questions) == 8 and coord.hold_reason == QUESTION_LIMIT_HOLD
    calls = len(gate.calls)
    reconcile(gate, [need_gap("다운로드 허용 사용자 범위")], coord)
    assert len(gate.calls) == calls                                            # bounded: no re-judge loop


def test_required_question_waits_for_open_questions_then_is_asked():
    opened = [PMQuestion(question_id=f"o{n}", item_ids=["B"], field=f"o{n}", slot=f"o{n}", text=f"열린 질문 {n}", stage="agent3",
                         policy=QuestionPolicy(block_level="item", answer_owner="pm", information_need=f"열린 질문 {n}", priority=40))
              for n in range(4)]
    gate = Gate({"need:": ASK_ITEM})
    g = need_gap("다운로드 허용 사용자 범위")
    coord = reconcile(gate, [g], CoordinationState(questions=opened))
    hold = next(a for a in coord.assumptions if ":capacity:" in a.slot)
    assert release_paths(coord, hold) == ["answer_open_questions_first"]
    for q in coord.questions:
        q.status, q.disposition, q.answer = "resolved", "provided", "확인"
    coord = reconcile(gate, [g], coord)
    assert coord.questions[-1].gap_ids == [g.gap_id] and coord.questions[-1].status == "open"


def test_writer_failure_or_unsafe_wording_never_leaves_a_silent_required_hold():
    coord = reconcile(Gate({"need:": {**ASK_ITEM, "information_need": "gap-0123456789abcdef 확인"}}, writer=False),
                      [need_gap("다운로드 허용 사용자 범위")])
    assert len(coord.questions) == 1 and coord.questions[0].blocking and not unreleasable_holds(coord)
    unsafe = need_gap("CR-A-001-1 / A3Q-1 항목의 기준과 범위와 일정은?")
    coord = reconcile(Gate({"need:": {**ASK_ITEM, "information_need": "gap-0123456789abcdef"}}, writer=False), [unsafe])
    assert [q.text for q in coord.questions] == [REQUIRED_FALLBACK_QUESTION]


def test_unknown_answer_keeps_a_supplementable_hold_without_reasking():
    prior = answered("q-rate", "BE 투입 등급은?", "모름", slot="rate_grade_be", disposition="unknown")
    gate = Gate({"rate_grade_": {"action": "ASK", "gap_type": "pricing_policy", "answer_owner": "pm"}})
    g = plain_gap("rate_grade_be", "BE 투입 등급")
    coord = reconcile(gate, [g], CoordinationState(questions=[prior]))
    hold = next(a for a in coord.assumptions if a.slot.startswith("gate:DEFER:final_review"))
    assert len(coord.questions) == 1 and release_paths(coord, hold) == ["supplement_answer"]
    calls = len(gate.calls)
    reconcile(gate, [g], coord)
    assert len(gate.calls) == calls


def test_saved_waiting_run_with_an_orphan_item_hold_is_re_evaluated():
    """15: a waiting run saved before the invariant (DEFER:item, no question) is judged again."""
    g = need_gap("다운로드 허용 사용자 범위")
    legacy = CoordinationState(assumptions=[Assumption(gap_ids=[g.gap_id], slot=f"gate:DEFER:item:{g.slot}", item_ids=["A"],
        stage="agent3", kind="unasked", text="미확정·담당 확인 필요")], hold_reason="확인이 필요한 조건이 남아 있어요")
    assert unreleasable_holds(legacy)
    gate = Gate({"need:": ASK_ITEM})
    coord = reconcile(gate, [g], legacy)
    assert len(coord.questions) == 1 and not unreleasable_holds(coord)


def test_question_publish_limits_shared_with_the_backend():
    q = lambda n, required=True, status="open": PMQuestion(question_id=f"q{n}", field=f"f{n}", text="질문", status=status,
        answer=None if status == "open" else "예", disposition=None if status == "open" else "provided",
        policy=QuestionPolicy(block_level="item" if required else "none", answer_owner="pm", information_need=f"n{n}", priority=1))
    old = [q(n, status="resolved") for n in range(4)]
    assert questions_within_limits(old, old + [q(4)])
    assert not questions_within_limits(old, old + [q(4, required=False)])
    assert not questions_within_limits([q(n) for n in range(4)], [q(n) for n in range(5)])
    eight = [q(n, status="resolved") for n in range(8)]
    assert not questions_within_limits(eight, eight + [q(8)])


# ---------------------------------------------------------------- Supervisor runs (mock E2E, fake Backend store)

LINES = [{"task": "리뷰 API", "item_numbers": [1], "role": "BE", "rule_id": "review_be", "md": 2.5, "assumption": "기존 저장소 재사용"},
         {"task": "리뷰 UI, 선택적 사진 최대 3장", "item_numbers": [1], "role": "FE", "rule_id": "review_fe", "md": 2.0, "assumption": "사진 포함 가정"},
         {"task": "테스트", "item_numbers": [1], "role": "QA", "rule_id": "review_qa", "md": 0.5, "assumption": ""}]
IDS = ["CR-A-001-1"]
FLOW = [{"action": "assess_scope", "args": {"item_ids": IDS}, "reason": "범위"},
        {"action": "link_quote", "args": {"quote_item_id": "CR-A-001-3", "item_ids": IDS}, "reason": "연결"},
        {"action": "estimate_impact", "args": {"item_ids": IDS}, "reason": "산정"},
        {"action": "draft_documents", "args": {"item_ids": IDS + ["CR-A-001-3"], "kind": "negotiation_email"}, "reason": "초안"}]


def _flags(monkeypatch, *, gate=True):
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", True)
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    monkeypatch.setattr(settings, "supervisor_clarification_gate_enabled", gate)
    monkeypatch.setattr(settings, "clarification_policy_v2_enabled", gate)


def _world(needs=(), extra_scope_question=None, actions=FLOW):
    from test_agent2_orchestrator_adapter import CountingAgent
    from test_run_supervisor import ActionsOnlyLlm
    from app.agents.agent3.agent import LlmAgent3
    from app.agents.base import AgentSet
    from app.agents.fixture import FixtureAgent1, load_chain
    from app.llm.fake import FakeLlm
    from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
    from app.orchestration.run_state import RunInputs
    from schema.schemas import Agent1Input
    chain = load_chain()
    state = FakeCoordinatedRunStateClient()
    state.create_run("run-1", RunInputs(agent1_input=Agent1Input.model_validate(chain["CR-A-001"]["agent1_input"]),
                                        rate_card_id="RC-SYNTH-2026H2-v1"))
    payload = {"estimates": [{"item_numbers": [1], "status": "draft", "lines": copy.deepcopy(LINES)}], "questions": [],
               "needs": [{"kind": "client_input", "item_numbers": [1], "topic": t} for t in needs]}
    scope = CountingAgent("CR-A-001")
    if extra_scope_question:
        original = scope.run
        def run_with_question(inp, focus=None):
            out = original(inp, focus=focus)
            out.questions = list(out.questions) + [extra_scope_question.model_copy(update={"case_id": inp.context.case_id})]
            return out
        scope.run = run_with_question
    workers = AgentSet(FixtureAgent1(chain), scope, LlmAgent3(FakeLlm([copy.deepcopy(payload)] * 8)))
    return state, workers, ActionsOnlyLlm(list(actions) * 3)


def _drive(state, workers, decisions, gate, limit=16):
    from app.agents.agent3.workflow import FAKE_EMAIL
    from app.llm.fake import FakeLlm
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    outcome = None
    for _ in range(limit):
        outcome = RunSupervisorRuntime(state, workers, decisions, FakeLlm([copy.deepcopy(FAKE_EMAIL)] * 6),
                                       gate_llm=gate, writer_llm=gate).step("run-1")
        if outcome["status"] != "ready":
            break
    return outcome


def _a3(state):
    run = state.get_coordinated_run("run-1")
    return state.get_result("run-1", run.state.agents["agent3"].current_result_id).result_payload


def test_e2e_cr10_assumed_legacy_need_reaches_final_review_with_a_conditional_draft(monkeypatch):
    _flags(monkeypatch)
    state, workers, decisions = _world(needs=["기존 XLSX 다운로드 모듈 재사용 가능 여부"])
    gate = Gate()
    outcome = _drive(state, workers, decisions, gate)
    assert outcome["status"] == "waiting_final_review", outcome.get("reason")
    a3 = _a3(state)
    assert a3["status"] == "IMPACT_DRAFT_READY" and a3["documents"]
    assert [(n["topic"], n["blocking"]) for n in a3["needs"]] == [("기존 XLSX 다운로드 모듈 재사용 가능 여부", False)]
    coord = outcome["run"].coordination
    assert [a.slot.split(":")[1] for a in coord.assumptions] == ["ASSUME"] and not coord.questions
    assert gate.calls.count("decide_clarification") == 1                       # settling is not new evidence


def test_e2e_cr06_pm_scope_judgment_releases_final_hold_and_reaches_review(monkeypatch):
    from app.orchestration.run_coordination import SaveCoordination
    _flags(monkeypatch)
    from schema.schemas import Question
    approval = Question(question_id="A2-approval", case_id="CR-A-001", stage="agent2", item_ids=IDS,
                        field="change_order_approval", text="변경합의서가 승인되었나요?",
                        reason="승인된 변경합의서가 있으면 계약 범위 판단이 달라집니다.", target="pm", blocking=True)
    state, workers, decisions = _world(extra_scope_question=approval)
    gate = Gate({"change_order_approval": {"action": "DEFER", "gap_type": "contract_evidence", "answer_owner": "pm",
                                           "materiality": "high", "block_level": "final_review"}})
    held = _drive(state, workers, decisions, gate)
    assert held["status"] == "waiting" and held["reason"] == FINAL_HOLD
    assert release_paths(held["run"].coordination, held["run"].coordination.assumptions[0]) == ["pm_scope_judgment"]
    # Backend reanalysis with a PM judgment: pm_judgments filled, hold cleared (RunCoordinationService.reanalyze).
    run = state.get_coordinated_run("run-1")
    coord = run.coordination.model_copy(deep=True)
    coord.pm_judgments, coord.hold_reason = {"CR-A-001-1": "out_of_scope"}, None
    state.save_coordination(SaveCoordination(run_id="run-1", expected_state_revision=run.state.state_revision,
                                             operation_id="reanalyze-judgment", state=coord))
    from test_run_supervisor import ActionsOnlyLlm
    resumed = _drive(state, workers, ActionsOnlyLlm(FLOW[2:] * 2), gate)
    assert resumed["status"] == "waiting_final_review", resumed.get("reason")
    assert not finalization_pending(resumed["run"].coordination)


def test_e2e_flags_off_keeps_the_legacy_blocking_contract(monkeypatch):
    _flags(monkeypatch, gate=False)
    state, workers, decisions = _world(needs=["기존 XLSX 다운로드 모듈 재사용 가능 여부"])
    outcome = _drive(state, workers, decisions, Gate())
    assert outcome["status"] in ("waiting", "waiting_input")
    assert [n["blocking"] for n in _a3(state)["needs"]] == [True]


def test_e2e_information_needs_and_legacy_needs_together_reach_final_review(monkeypatch):
    from test_agent2_orchestrator_adapter import CountingAgent
    from test_run_supervisor import ActionsOnlyLlm
    from app.agents.agent3.agent import LlmAgent3
    from app.agents.base import AgentSet
    from app.agents.fixture import FixtureAgent1, load_chain
    from app.llm.fake import FakeLlm
    from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
    from app.orchestration.run_state import RunInputs
    from schema.schemas import Agent1Input
    _flags(monkeypatch)
    chain = load_chain()
    state = FakeCoordinatedRunStateClient()
    state.create_run("run-1", RunInputs(agent1_input=Agent1Input.model_validate(chain["CR-A-001"]["agent1_input"]),
                                        rate_card_id="RC-SYNTH-2026H2-v1"))
    payload = {
        "estimates": [{"item_numbers": [1], "status": "draft", "lines": copy.deepcopy(LINES)}],
        "questions": [],
        "information_needs": [{
            "item_numbers": [1], "slot": "list_export_reuse", "missing": "기존 검색·필터 재사용 여부",
            "information_type": "existing_system_state", "uncertainty": "재사용 가능 시 공수 절감",
            "affected_outputs": ["effort"], "answer_owner": "technical_owner",
            "retrievability": "none", "assumption": "재사용 전제로 산정", "scenarios": [], "evidence_refs": [],
        }],
        "needs": [{"kind": "client_input", "item_numbers": [1], "topic": "기존 검색·필터 재사용 가능 여부 확인"}],
    }
    workers = AgentSet(FixtureAgent1(chain), CountingAgent("CR-A-001"), LlmAgent3(FakeLlm([copy.deepcopy(payload)] * 8)))
    outcome = _drive(state, workers, ActionsOnlyLlm(list(FLOW) * 3), Gate())
    assert outcome["status"] == "waiting_final_review", outcome.get("reason")
    a3 = _a3(state)
    assert a3["status"] == "IMPACT_DRAFT_READY"
    assert all(not n["blocking"] for n in a3["needs"])


def test_e2e_more_evidence_blocks_premature_draft_documents_and_keeps_legitimate_block(monkeypatch):
    from test_agent2_orchestrator_adapter import CountingAgent
    from test_run_supervisor import ActionsOnlyLlm
    from app.agents.agent3.agent import LlmAgent3
    from app.agents.base import AgentSet
    from app.agents.fixture import FixtureAgent1, load_chain
    from app.llm.fake import FakeLlm
    from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
    from app.orchestration.run_state import RunInputs
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    from schema.schemas import Agent1Input
    _flags(monkeypatch)
    chain = load_chain()
    state = FakeCoordinatedRunStateClient()
    state.create_run("run-1", RunInputs(agent1_input=Agent1Input.model_validate(chain["CR-A-001"]["agent1_input"]),
                                        rate_card_id="RC-SYNTH-2026H2-v1"))
    payload = {
        "estimates": [{"item_numbers": [1], "status": "draft", "lines": copy.deepcopy(LINES)}],
        "questions": [],
        "needs": [{"kind": "more_evidence", "item_numbers": [1], "topic": "사진 저장소 제외 조항 근거 확인"}],
    }
    scope = CountingAgent("CR-A-001")
    workers = AgentSet(FixtureAgent1(chain), scope, LlmAgent3(FakeLlm([copy.deepcopy(payload)] * 8)))
    # Model tries to pick draft_documents right after estimate_impact even though more_evidence hasn't retried Agent 2.
    # Because draft_documents is omitted from allowed while eligible retry exists, it must fail validation if picked,
    # proving premature draft_documents cannot bypass assess_scope.
    allowed_trace = []
    class TracingDecisions(ActionsOnlyLlm):
        def _call(self, *, system, user, schema, tool_name, max_tokens, temperature):
            import json as _json
            allowed_trace.append(_json.loads(user).get("allowed_actions", []))
            return super()._call(system=system, user=user, schema=schema, tool_name=tool_name,
                                 max_tokens=max_tokens, temperature=temperature)

    decisions = TracingDecisions([
        FLOW[0], FLOW[1], FLOW[2],
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"], "focus": "사진 저장소 제외 조항 근거 확인"}, "reason": "재조사"},
        FLOW[3],
    ] * 2)
    gate = Gate({"scope_missing": ASK_ITEM})
    from app.agents.agent3.workflow import FAKE_EMAIL
    outcome = None
    for _ in range(12):
        outcome = RunSupervisorRuntime(state, workers, decisions, FakeLlm([copy.deepcopy(FAKE_EMAIL)] * 4),
                                       gate_llm=gate, writer_llm=gate).step("run-1")
        if outcome["status"] != "ready":
            break
    # Right after estimate_impact (4th decision), allowed_actions must offer assess_scope and NOT draft_documents.
    assert "assess_scope" in allowed_trace[3] and "draft_documents" not in allowed_trace[3]
    assert len(scope.calls) == 2
    assert outcome["status"] == "waiting" and outcome["reason"] == FINAL_HOLD
    assert any(release_paths(outcome["run"].coordination, a) == ["pm_scope_judgment"]
               for a in outcome["run"].coordination.assumptions)

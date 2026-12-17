"""Writer presentation regressions; fixed ASK, no models or evaluation labels."""
import json
from types import SimpleNamespace

import pytest

from app.orchestration.clarification_gate import (
    ClarificationDecision, ConfirmedQuestion, validated_question, writer_payload,
)
from app.orchestration.clarifier import Clarifier, merge_gaps
from app.orchestration.run_coordination import CoordinationState
from schema.schemas import InfoGap


def scenario(need="메시지 가져오기 방식", options=(), **overrides):
    g = InfoGap(gap_id="writer-choice-gap", stage="agent1", item_ids=["I"], slot="business_policy",
                missing=need, impact="범위에 영향", target="client", suggested_options=list(options))
    d = ClarificationDecision(gap_id=g.gap_id, action="ASK", block_level="final_review",
        gap_type="business_intent", answer_owner="client", answerability="high", materiality="high",
        information_need=need, affected_outputs=["scope", "effort"], reason="업무 범위를 정하는 고객 결정", **overrides)
    return merge_gaps([g])[0], d


def validate(g, d, question=None, choices=(), answer_type="choice", sources=()):
    draft = ConfirmedQuestion(gap_id=g.key, question=question or d.information_need + "은 무엇인가요?",
                              choices=list(choices), answer_type=answer_type)
    return validated_question(draft, g, d, list(sources))


def test_natural_question_keeps_same_information_without_literal_phrase():
    g, d = scenario("양측이 서명한 변경합의서 존재 여부")
    text, choices, _, issue = validate(g, d, "양측이 서명한 변경합의서가 있나요?", answer_type="yes_no")
    assert text == "양측이 서명한 변경합의서가 있나요?" and issue is None
    assert choices == ["예", "아니요"]


def test_natural_reordering_and_particles_do_not_add_awkward_suffix():
    g, d = scenario("접근 허용 대상")
    assert validate(g, d, "접근을 허용할 대상은 누구인가요?")[0] == "접근을 허용할 대상은 누구인가요?"


@pytest.mark.parametrize("need,wording", [
    ("비회원 결제 허용 여부", "비회원도 결제할 수 있도록 허용할까요?"),
    ("비회원 결제 허용 여부", "비회원도 결제할 수 있도록 허용하나요?"),
    ("메시지 가져오기 방식", "메시지를 어떤 방식으로 가져올까요?"),
    ("메시지 가져오기 방식", "메시지를 어떤 방식으로 가져오길 원하시나요?"),
    ("변경할 화면의 이름 또는 위치", "변경할 화면의 이름이나 위치를 알려주시겠어요?"),
])
def test_inflection_and_alternative_grammar_preserve_natural_wording(need, wording):
    g, d = scenario(need)
    assert validate(g, d, wording)[0] == wording


def test_added_negation_is_not_a_grammatical_rewrite():
    g, d = scenario("비회원 결제 허용 여부")
    text, _, _, issue = validate(g, d, "비회원 결제를 허용하지 않나요?")
    assert text != "비회원 결제를 허용하지 않나요?" and issue


@pytest.mark.parametrize("question", ["접근 허용 대상과 결제 승인자는 누구인가요?", "접근 허용 대상은 무엇인가요? 금액은요?",
                                         "접근 허용 대상을 분석해 주세요.", "접근 거부 대상은 누구인가요?"])
def test_new_subject_predicate_or_analysis_request_does_not_change_ask(question):
    g, d = scenario("접근 허용 대상")
    text, choices, _, issue = validate(g, d, question, [{"label": "결제 승인자", "kind": "policy_option"}])
    assert text == "접근 허용 대상은 무엇인가요?" and choices == [] and issue


def test_new_customer_policy_choices_do_not_require_a_contract_quote():
    g, d = scenario()
    labels = ["사용자가 메시지를 골라 가져오기", "선택한 채널의 메시지를 자동으로 가져오기"]
    text, choices, evidence, _ = validate(g, d, choices=[{"label": x, "kind": "policy_option"} for x in labels])
    assert choices == labels and evidence == {}


@pytest.mark.parametrize("draft", [None, ConfirmedQuestion(gap_id="writer-choice-gap", question="메시지 가져오기 방식은 무엇인가요?")])
def test_safe_suggested_options_are_restored_even_if_writer_missing_or_empty(draft):
    labels = ["메시지를 선택해 가져오기", "채널 메시지를 자동 수집하기"]
    g, d = scenario(options=labels)
    assert validated_question(draft, g, d, [])[1] == labels


def test_suggested_options_cannot_smuggle_unrelated_or_existing_facts():
    g, d = scenario(options=["결제 승인자 지정", "이미 지원되는 메시지 가져오기", "메시지를 선택해 가져오기"])
    assert validated_question(None, g, d, [])[1] == ["메시지를 선택해 가져오기"]


def test_existing_state_cannot_be_recast_as_an_unsupported_customer_policy():
    g, d = scenario("현재 메시지 수집 방식", options=["메시지 자동 수집"])
    d.gap_type = "existing_system_state"
    assert validate(g, d, choices=[{"label": "메시지 자동 수집", "kind": "policy_option"}])[1] == []


@pytest.mark.parametrize("verified", [True, False])
def test_fact_choices_only_carry_direct_verified_support(verified):
    g, d = scenario("적용할 단가 등급")
    d.gap_type = "pricing_policy"
    source = {"ref": "rate", "source": "contract", "text": "중급 · 고급", "verified": verified}
    _, choices, evidence, _ = validate(g, d, choices=[{"label": "중급", "kind": "fact", "evidence_refs": ["rate"]},
        {"label": "특급", "kind": "fact", "evidence_refs": ["rate"]}], sources=[source])
    assert choices == (["중급"] if verified else [])
    assert list(evidence) == choices


def test_fact_suggested_options_need_support_and_keep_evidence():
    g, d = scenario("적용할 단가 등급", options=["중급", "특급"])
    d.gap_type = "pricing_policy"
    source = {"ref": "rate", "source": "contract", "text": "중급", "verified": True}
    assert validated_question(None, g, d, [source])[1:3][0] == ["중급"]
    assert validated_question(None, g, d, [source])[2]["중급"][0].ref == "rate"


@pytest.mark.parametrize("draft_type", ["free", "choice", "yes_no"])
def test_clear_binary_question_always_has_yes_no_even_without_writer_choices(draft_type):
    g, d = scenario("이 일정은 확정인가요?")
    assert validate(g, d, d.information_need, answer_type=draft_type)[1] == ["예", "아니요"]
    assert validated_question(None, g, d, [])[1] == ["예", "아니요"]


@pytest.mark.parametrize("need", ["적용 날짜는 언제인가요?", "요청 수량은 몇 개인가요?", "표시할 안내 문구는 무엇인가요?",
                                  "메시지를 선택하나요, 자동 수집하나요?"])
def test_free_input_and_alternative_question_do_not_get_false_binary_choices(need):
    g, d = scenario(need)
    assert validate(g, d, need, answer_type="yes_no")[1] == []


def test_general_answer_formats_do_not_need_evidence():
    g, d = scenario("알림 포함 여부")
    assert validate(g, d, choices=[{"label": "포함", "kind": "answer_form"}, {"label": "제외", "kind": "answer_form"}])[1] == ["포함", "제외"]


def test_non_business_suggested_answer_formats_are_reused_when_relevant():
    g, d = scenario("요청 일정의 확정 상태", options=["확정", "조정 가능"])
    d.gap_type = "schedule"
    assert validated_question(None, g, d, [])[1] == ["확정", "조정 가능"]


def test_general_formats_cannot_fill_an_unrelated_field():
    g, d = scenario("적용할 변경 날짜", options=["포함", "제외"])
    d.gap_type = "schedule"
    assert validated_question(None, g, d, [])[1] == []


@pytest.mark.parametrize("reserved", ["기타", "모름"])
def test_reserved_and_internal_id_options_are_not_shown(reserved):
    g, d = scenario(options=[reserved, "메시지 CR-019", "메시지를 선택해 가져오기"])
    assert validated_question(None, g, d, [])[1] == ["메시지를 선택해 가져오기"]


def test_question_metadata_and_gate_decision_are_unchanged_when_fallback_adds_choices():
    g, d = scenario("메시지는 어떻게 가져올까요?", options=["메시지를 선택해 가져오기", "채널 메시지 자동 수집"])
    original = d.model_dump(mode="json")
    class Client:
        def complete_structured(self, **kw):
            if kw["tool_name"] == "decide_clarification":
                value = {"decisions": [original]}
            elif kw["tool_name"] == "write_confirmed_questions":
                value = {"questions": [{"gap_id": g.key, "question": d.information_need, "choices": []}]}
            else:
                raise AssertionError(kw["tool_name"])
            return SimpleNamespace(parsed=kw["schema"].model_validate(value))
    result = Clarifier(Client(), gate_enabled=True).reconcile(CoordinationState(), g.gaps, item_text={"I": "메신저 연동"},
        evidence_context=lambda: {"message_text": "메신저 연결"})
    q = result.questions[0]
    assert q.choices == g.suggested_options and q.policy.block_level == "final_review" and not q.blocking
    assert q.policy.action == "ASK" and q.policy.answer_owner == "client" and q.gap_ids == g.gap_ids
    assert d.model_dump(mode="json") == original


def test_payload_distinguishes_business_candidates_from_existing_facts():
    g, d = scenario()
    assert writer_payload([g], {g.key: d}, [], {})["confirmed_ask"][0]["choice_context"] == "customer_decision"
    d.gap_type = "pricing_policy"
    assert writer_payload([g], {g.key: d}, [], {})["confirmed_ask"][0]["choice_context"] == "existing_fact"


def test_benign_procedural_paraphrase_preserves_safe_policy_choices_while_unsafe_rewrites_drop():
    g, d = scenario("대리 발송에 적용할 승인 절차")
    cand10_choices = [
        {"label": "사전 승인 없이 발송", "kind": "policy_option"},
        {"label": "발송 전에 담당자 승인", "kind": "policy_option"},
        {"label": "발송 전에 관리자 승인", "kind": "policy_option"},
    ]
    text, choices, _, issue = validate(
        g, d, "대리 발송 전에 어떤 승인 절차를 거치도록 할까요?", choices=cand10_choices,
    )
    assert text == "대리 발송에 적용할 승인 절차는 무엇인가요?"
    assert issue == "writer intent/wording guard applied"
    assert choices == ["사전 승인 없이 발송", "발송 전에 담당자 승인", "발송 전에 관리자 승인"]

    # Unsafe rewrites (negation, foreign subject, multi-question) still drop draft choices even if option overlaps
    for bad_q in [
        "대리 발송에 적용할 승인 절차는 없나요?",
        "대리 발송에 적용할 승인 절차와 비용 한도는 무엇인가요?",
        "대리 발송에 적용할 승인 절차는 무엇인가요? 담당자 연락처도요?",
    ]:
        _, bad_choices, _, bad_issue = validate(g, d, bad_q, choices=cand10_choices)
        assert bad_choices == [] and bad_issue == "writer intent/wording guard applied"

"""총괄 Clarifier: gap 합치기·질문/가정 선별·근거 검증·되풀이 방지."""
import json
from types import SimpleNamespace

import pytest

from app.agents.gaps import gaps_from_output, make_gap_id
from app.orchestration.clarifier import Clarifier, ClarifierDraft, ClarifierSearchPlan, is_question_sentence, merge_gaps
from app.orchestration.run_coordination import CoordinationState, PMQuestion
from schema.schemas import InfoGap, Question


class StubLlm:
    """질문 작성 호출은 calls, 검색어 결정 호출은 plan_calls에 따로 기록한다."""
    def __init__(self, draft=None, error=None, plan=None):
        self.draft, self.error, self.plan, self.calls, self.plan_calls = draft, error, plan, [], []

    def complete_structured(self, **kw):
        if kw["schema"] is ClarifierSearchPlan:
            self.plan_calls.append(kw)
            if self.error or self.plan is None:
                raise self.error or RuntimeError("검색어 미제공")
            return SimpleNamespace(parsed=ClarifierSearchPlan.model_validate(self.plan))
        self.calls.append(kw)
        if self.error:
            raise self.error
        return SimpleNamespace(parsed=ClarifierDraft.model_validate(self.draft))


def gap(stage="agent1", items=("R1",), slot="deadline_fixed", missing="12월 말 검수일은 확정 일정인가요?", **kw):
    return InfoGap(gap_id=make_gap_id(stage, list(items), slot), stage=stage, item_ids=list(items), slot=slot,
                   missing=missing, impact=kw.pop("impact", "일정 산정에 필요"), **kw)


SEARCH = lambda q: [{"doc_id": "SOW-1", "section_id": "4.2", "text": "최종 검수는 12월 31일까지 완료한다."}]
CONTEXT = lambda: {"message_text": "원문", "doc_titles": {"SOW-1": "과업지시서"}}


def run(clarifier, gaps, coord=None):
    return clarifier.reconcile(coord or CoordinationState(), gaps, item_text={"R1": "맛집 정보 추가"},
                               evidence_context=CONTEXT)


# ---- gap 만들기 ----
def test_gaps_from_questions_unclear_scope_and_agent3_needs():
    q = Question(question_id="A1Q1", case_id="C", stage="agent1", item_ids=["R1"], field="Photo Limit",
                 text="사진은 몇 장인가요?", reason="수량", target="pm", blocking=True, choices=["3장", "5장"],
                 assumption_if_unknown="3장으로 가정")
    g = gaps_from_output("agent1", SimpleNamespace(gaps=[], questions=[q]))[0]
    assert (g.slot, g.blocking, g.question_id, g.suggested_options, g.assumption_if_unknown) == (
        "photo_limit", True, "A1Q1", ["3장", "5장"], "3장으로 가정")

    a2 = SimpleNamespace(gaps=[], questions=[], assessments=[SimpleNamespace(
        item_id="R2", label="unclear", missing_info=["재사용 여부"], rationale="근거 부족", evidence=[])])
    scope = gaps_from_output("agent2", a2)[0]
    assert (scope.slot, scope.blocking, scope.resolvable_by) == ("scope_missing", True, ["docs", "pm"])

    needs = [SimpleNamespace(kind="client_input", item_ids=["R1"], topic="맛집 수량", target="client", blocking=False,
                             question_id=None, reason="", choices=["3곳"], assumption_if_unknown="3곳으로 가정"),
             SimpleNamespace(kind="more_evidence", item_ids=["R1"], topic="계약 조항", target="agent2", blocking=True,
                             question_id=None)]
    a3 = gaps_from_output("agent3", SimpleNamespace(gaps=[], questions=[], needs=needs))
    assert [(g.target, g.blocking, g.suggested_options) for g in a3] == [("client", False, ["3곳"])]


def test_existing_gaps_are_used_as_reported():
    reported = [gap()]
    assert gaps_from_output("agent1", SimpleNamespace(gaps=reported, questions=[])) == reported


def test_gaps_from_output_keeps_unreported_agent3_needs_when_gaps_already_exist():
    from app.agents.agent3.contracts import Agent3Need
    existing = gap(stage="agent3", slot="list_export_reuse", blocking=False, missing="기존 검색·필터 재사용")
    deferred_need = Agent3Need(kind="client_input", item_ids=["R1"], topic="권한 검증 방식 확인", source="server", target="pm")
    actual = gaps_from_output("agent3", SimpleNamespace(gaps=[existing], questions=[], needs=[deferred_need]))
    assert [g.slot for g in actual] == ["list_export_reuse", "need:client_input:권한_검증_방식_확인"]
    assert actual[1].blocking is True


def test_finalized_material_question_replaces_old_gap_identity():
    old = gap(stage="agent3", slot="effort_condition_data_source", blocking=True, question_id="old")
    q = Question(question_id="current", case_id="C", stage="agent3", item_ids=["R1"], field=old.slot,
                 text="데이터 제공 형태는 무엇인가요?", reason="공수 차이 3 MD", target="client", blocking=True)
    actual = gaps_from_output("agent3", SimpleNamespace(gaps=[old], questions=[q]))
    assert len(actual) == 1 and actual[0].question_id == "current"


@pytest.mark.parametrize("slot", ["effort_condition_data_source", "rate_grade_be"])
def test_required_estimation_is_visible_even_after_draft_and_without_choices(slot):
    from app.orchestration.run_coordination import Assumption
    g = gap(stage="agent3", slot=slot, blocking=True, missing="제공 형태는 무엇인가요?", question_id="required")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": g.missing,
                                  "choices": [], "answer_type": "choice"}]})
    old = Assumption(gap_ids=[g.gap_id], slot=slot, item_ids=["R1"], stage="agent3", kind="unasked", text="확인 전")
    coord = Clarifier(llm, require_choices=True).reconcile(CoordinationState(assumptions=[old], draft_ready=True), [g],
        item_text={"R1": "지역 추가"}, evidence_context=CONTEXT, ask_new=False)
    assert [(q.question_id, q.blocking, q.status, q.choices) for q in coord.questions] == [("required", True, "open", [])]
    assert not coord.assumptions


def test_required_and_optional_same_fact_keep_required_slot_and_id():
    from app.orchestration.run_supervisor import as_draft
    optional = gap(stage="agent3", slot="source_ready", blocking=False, question_id="optional")
    required = gap(stage="agent3", slot="effort_condition_source", blocking=True, question_id="required")
    coord = run(Clarifier(StubLlm(error=RuntimeError('offline')), require_choices=True), [optional, required])
    coord = as_draft(CoordinationState(), coord)
    assert len(coord.questions) == 1
    assert (coord.questions[0].question_id, coord.questions[0].slot, coord.questions[0].blocking) == ('required', required.slot, True)


def test_independent_required_conditions_on_same_item_are_not_treated_as_rechecks():
    old = PMQuestion(question_id="grade", item_ids=["R1"], field="rate_grade_be", slot="rate_grade_be",
                     text="인력 등급은 무엇인가요?", stage="agent3", status="resolved", answer="중급", disposition="provided")
    new = gap(stage="agent3", slot="effort_condition_source", blocking=True, question_id="source",
              missing="데이터 형태는 무엇인가요?")
    coord = run(Clarifier(StubLlm(error=RuntimeError('offline'))), [new], CoordinationState(questions=[old]))
    assert coord.questions[-1].question_id == 'source'
    assert coord.questions[0] == old


# ---- 합치기 ----
def test_same_information_from_different_agents_is_merged():
    merged = merge_gaps([gap(stage="agent3", blocking=True), gap(stage="agent1", blocking=False),
                         gap(stage="agent2", slot="other_name", missing="12월 말 검수일은 확정 일정인가요 ?")])
    assert len(merged) == 1
    m = merged[0]
    assert (m.stage, m.blocking, len(m.gap_ids)) == ("agent1", True, 3)


def test_question_sentence_check_rejects_review_requests():
    assert is_question_sentence("검수일은 확정 일정인가요?")
    assert not is_question_sentence("반영 가능 여부와 일정 영향을 검토해 주세요.")
    assert not is_question_sentence("일정 영향을 검토해 주세요?")


# ---- 선별 ----
def test_non_blocking_gap_becomes_assumption_without_model_call():
    llm = StubLlm()
    coord = run(Clarifier(llm, search=SEARCH), [gap(blocking=False, assumption_if_unknown="검수일은 확정으로 가정")])
    assert not coord.questions and not llm.calls
    assert [(a.kind, a.text) for a in coord.assumptions] == [("unasked", "검수일은 확정으로 가정")]


# ---- 작성·검증 ----
def test_blocking_gap_is_written_with_grounded_choices_only():
    g = gap(blocking=True, suggested_options=["협의해 조정 가능"])
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "12월 말 검수일은 변경할 수 없는 확정 일정인가요?",
        "choices": [{"label": "확정 일정이며 변경 불가", "evidence_refs": ["SOW-1:4.2"]},
                    {"label": "근거 없는 지어낸 선택지", "evidence_refs": ["FAKE:9"]},
                    {"label": "협의해 조정 가능", "evidence_refs": []},
                    {"label": "모름", "evidence_refs": ["SOW-1:4.2"]}]}]})
    coord = run(Clarifier(llm, search=SEARCH), [g])
    q = coord.questions[0]
    # 정보가 필요한 에이전트의 질문을 그대로 묻는다(작성 모델이 바꾼 문장을 쓰지 않는다)
    assert q.text == g.missing == "12월 말 검수일은 확정 일정인가요?"
    # 예/아니요 질문에는 에이전트가 준 선택지와 예/아니요만 붙는다. 문서 내용을 담은 선택지는 다른 것을 묻게 하므로 뺀다
    assert q.choices == ["예", "아니요", "협의해 조정 가능"]
    assert (q.gap_ids, q.slot, q.stage) == ([g.gap_id], "deadline_fixed", "agent1")
    assert len(llm.calls) == 1


def test_review_request_from_model_falls_back_to_agent_question():
    g = gap(blocking=True, question_id="A3Q1")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "일정 영향을 검토해 주세요.", "choices": []}]})
    q = run(Clarifier(llm, search=SEARCH), [g]).questions[0]
    assert (q.question_id, q.text) == ("A3Q1", "12월 말 검수일은 확정 일정인가요?")


def test_model_failure_still_asks_with_agent_question():
    g = gap(blocking=True, suggested_options=["확정", "조정 가능"])
    q = run(Clarifier(StubLlm(error=RuntimeError("timeout")), search=SEARCH), [g]).questions[0]
    assert q.text == g.missing and q.choices == ["확정", "조정 가능"]


@pytest.mark.parametrize("refs, resolvable, asked", [
    (["SOW-1:4.2"], ["docs", "pm"], False),   # 문서가 답함 → 가정으로 기록
    (["FAKE:1"], ["docs", "pm"], True),       # 근거가 검색 결과에 없음 → 질문
    (["SOW-1:4.2"], ["pm"], True),            # 문서로 해결할 수 없는 정보 → 질문
])
def test_documents_can_resolve_a_gap_only_with_grounded_refs(refs, resolvable, asked):
    g = gap(blocking=True, resolvable_by=resolvable)
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "resolved", "question": "검수일은 확정인가요?",
                                  "resolved_answer": "최종 검수는 12월 31일까지입니다.", "resolved_refs": refs}]})
    coord = run(Clarifier(llm, search=SEARCH), [g])
    assert bool(coord.questions) is asked
    if not asked:
        a = coord.assumptions[0]
        assert (a.kind, a.evidence[0].source_type) == ("resolved", "contract")


# ---- 되풀이 방지·한도 ----
def test_answered_unknown_blocking_gap_holds_instead_of_asking_again():
    g = gap(blocking=True, question_id="A1Q1")
    prior = PMQuestion(question_id="A1Q1", item_ids=["R1"], field="deadline_fixed", text=g.missing,
                       status="resolved", answer="모름", disposition="unknown")
    llm = StubLlm()
    coord = run(Clarifier(llm, search=SEARCH), [g], CoordinationState(questions=[prior]))
    assert len(coord.questions) == 1 and not llm.calls
    assert "모름" in coord.hold_reason


def _answered(g, answer, disposition=None, **kw):
    return PMQuestion(question_id="A1Q1", item_ids=["R1"], field="deadline_fixed", slot="deadline_fixed",
                      text=g.missing, status="resolved", answer=answer, disposition=disposition, **kw)


def test_unknown_blocking_gap_with_assumption_proceeds_as_unconfirmed_assumption():
    g = gap(blocking=True, question_id="A1Q1", assumption_if_unknown="12월 31일 검수를 확정으로 가정")
    llm = StubLlm()
    coord = run(Clarifier(llm, search=SEARCH), [g], CoordinationState(questions=[_answered(g, "모름", "unknown")]))
    assert coord.hold_reason is None and len(coord.questions) == 1 and not llm.calls
    assert [(a.kind, a.text) for a in coord.assumptions] == [("unknown", "12월 31일 검수를 확정으로 가정")]
    # 다음 단계에서 같은 gap이 다시 와도 가정을 중복 기록하지 않는다
    again = run(Clarifier(llm, search=SEARCH), [g], coord)
    assert len(again.assumptions) == 1 and again.hold_reason is None


def test_unknown_answer_text_counts_when_disposition_missing():
    g = gap(blocking=True, question_id="A1Q1", assumption_if_unknown="확정으로 가정")
    coord = run(Clarifier(StubLlm(), search=SEARCH), [g], CoordinationState(questions=[_answered(g, "현재 확인 불가")]))
    assert coord.hold_reason is None and coord.assumptions[0].kind == "unknown"


def test_unknown_agent3_need_still_holds():
    g = gap(stage="agent3", blocking=True, question_id="A1Q1", assumption_if_unknown="가정")
    coord = run(Clarifier(StubLlm(), search=SEARCH), [g], CoordinationState(questions=[_answered(g, "모름", "unknown")]))
    assert "모름" in coord.hold_reason and not coord.assumptions


def test_unresolved_answer_is_rechecked_once_with_previous_answer():
    g = gap(blocking=True, question_id="A1Q1")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "검수 마감일은 정확히 언제인가요?",
                                  "choices": []}]})
    coord = run(Clarifier(llm, search=SEARCH), [g], CoordinationState(questions=[_answered(g, "적절히 조정")]))
    assert coord.hold_reason is None
    recheck = coord.questions[-1]
    assert (recheck.question_id, recheck.field, recheck.status) == ("A1Q1-recheck", "deadline_fixed:recheck", "open")
    assert recheck.text == "검수 마감일은 정확히 언제인가요?" and "적절히 조정" in recheck.reason
    sent = json.loads(llm.calls[0]["user"])["gaps"][0]
    assert (sent["previous_question"], sent["previous_answer"]) == (g.missing, "적절히 조정")
    # 재확인 질문이 열려 있는 동안에는 다시 만들지 않는다
    assert len(run(Clarifier(llm, search=SEARCH), [g], coord).questions) == 2


def test_recheck_still_unresolved_holds_without_new_questions():
    g = gap(blocking=True, question_id="A1Q1")
    other = gap(blocking=True, slot="photo_limit", missing="사진은 몇 장까지인가요?")
    first = _answered(g, "적절히 조정")
    recheck = PMQuestion(question_id="A1Q1-recheck", item_ids=["R1"], field="deadline_fixed:recheck",
                         slot="deadline_fixed", gap_ids=[g.gap_id], text="검수 마감일은 언제인가요?",
                         status="resolved", answer="나중에 정함")
    llm = StubLlm()
    coord = run(Clarifier(llm, search=SEARCH), [g, other], CoordinationState(questions=[first, recheck]))
    assert "해소되지 않았습니다" in coord.hold_reason
    assert len(coord.questions) == 2 and not llm.calls and not llm.plan_calls


def _cr17_answered(qid, field, answer, stage="agent2", **kw):
    return PMQuestion(question_id=qid, item_ids=["R1"], field=field, slot=field, stage=stage,
                      text=f"{field} 질문?", status="resolved", answer=answer, **kw)


def test_follow_up_from_same_agent_and_item_counts_as_recheck():
    """CR-17: Agent 2가 답을 받을 때마다 ID·필드를 바꿔 더 세부적인 필수 질문을 이어 냈다."""
    first = _cr17_answered("A2Q-1", "question:A2Q-1", "거리 자료의 점수·순위 반영")
    narrower = gap(stage="agent2", blocking=True, slot="expected_result", question_id="A2Q-2",
                   missing="거리 기반 추천에서 어떤 점수·순위 규칙을 적용해야 하나요?")
    llm = StubLlm({"questions": [{"gap_id": narrower.gap_id, "action": "ask", "question": narrower.missing, "choices": []}]})
    coord = run(Clarifier(llm, search=SEARCH), [narrower], CoordinationState(questions=[first]))
    recheck = coord.questions[-1]
    assert (recheck.question_id, recheck.field) == ("A2Q-1-recheck", "question:A2Q-1:recheck")
    # 재확인에도 또 다른 세부 질문이 오면 더 묻지 않고 보류한다
    recheck.status, recheck.answer = "resolved", "반경 3km"
    even_narrower = gap(stage="agent2", blocking=True, slot="weight", question_id="A2Q-3", missing="가중치는 몇 %인가요?")
    held = run(Clarifier(StubLlm(), search=SEARCH), [even_narrower], coord)
    assert "해소되지 않았습니다" in held.hold_reason and len(held.questions) == 2


def test_follow_up_from_other_agent_or_item_is_a_new_question():
    a3 = _cr17_answered("A3Q1", "question:A3Q1", "위치·거리", stage="agent3")
    g = gap(stage="agent2", blocking=True, slot="expected_result", question_id="A2Q-1", missing="어떤 규칙인가요?")
    coord = run(Clarifier(StubLlm(error=RuntimeError()), search=SEARCH), [g], CoordinationState(questions=[a3]))
    assert coord.questions[-1].question_id == "A2Q-1" and coord.hold_reason is None


def test_follow_up_unknown_does_not_borrow_previous_questions_assumption():
    first = _cr17_answered("A2Q-1", "question:A2Q-1", "모름", assumption_if_unknown="앞 질문의 가정")
    g = gap(stage="agent2", blocking=True, slot="expected_result", question_id="A2Q-2", missing="규칙은?")
    coord = run(Clarifier(StubLlm(), search=SEARCH), [g], CoordinationState(questions=[first]))
    assert "모름" in coord.hold_reason and not coord.assumptions


def test_open_question_is_not_duplicated():
    g = gap(blocking=True)
    prior = PMQuestion(question_id="x", item_ids=["R1"], field="deadline_fixed", text="다른 표현의 질문?")
    coord = run(Clarifier(StubLlm(), search=SEARCH), [g], CoordinationState(questions=[prior]))
    assert len(coord.questions) == 1 and coord.hold_reason is None


def test_question_limit_holds():
    gaps = [gap(blocking=True, slot=f"s{i}", missing=f"정보 {i}는 무엇인가요?") for i in range(5)]
    coord = run(Clarifier(StubLlm(error=RuntimeError()), search=SEARCH), gaps)
    assert len(coord.questions) == 4 and "한도" in coord.hold_reason


# ---- 실제 모델 확인에서 나온 보완 ----
def test_single_fact_check_and_fallback_assumption_text():
    from app.orchestration.clarifier import is_single_fact, unasked_assumption_text
    assert is_single_fact("변경할 화면은 어디인가요?")
    assert not is_single_fact("변경 대상 화면은 무엇이며, 바꾸려는 결과는 각각 무엇인가요?")
    assert not is_single_fact("화면은 어디인가요? 결과는 무엇인가요?")
    coord = run(Clarifier(StubLlm(), search=SEARCH), [gap(blocking=False, missing="맛집은 몇 곳을 보여줄까요?")])
    assert coord.assumptions[0].text == "확인 전까지 미확정으로 두고 진행합니다 (확인할 내용: 맛집은 몇 곳을 보여줄까요?)"


def test_compound_model_question_falls_back_to_single_fact_agent_question():
    g = gap(blocking=True, question_id="A2Q", missing="변경할 화면은 어디인가요?")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "choices": [],
                                  "question": "변경 대상 화면은 무엇이며, 결과는 각각 무엇인가요?"}]})
    assert run(Clarifier(llm, search=SEARCH), [g]).questions[0].text == "변경할 화면은 어디인가요?"


def test_model_marks_same_information_and_one_question_covers_both():
    first = gap(stage="agent1", slot="target_screen", missing="어느 화면을 바꾸나요?", blocking=True)
    second = gap(stage="agent2", slot="scope_target", missing="변경 대상 화면이 무엇인가요?", blocking=True)
    llm = StubLlm({"questions": [
        {"gap_id": first.gap_id, "action": "ask", "question": "어느 화면을 바꾸나요?", "choices": []},
        {"gap_id": second.gap_id, "action": "ask", "question": "변경 대상 화면이 무엇인가요?", "choices": [],
         "same_as": first.gap_id}]})
    coord = run(Clarifier(llm, search=SEARCH), [first, second])
    assert len(coord.questions) == 1
    assert set(coord.questions[0].gap_ids) == {first.gap_id, second.gap_id}


def test_question_supersedes_assumption_about_same_information():
    earlier = gap(stage="agent1", slot="화면_변경_내용", missing="어떤 화면을 바꾸나요?", blocking=False)
    coord = run(Clarifier(StubLlm(), search=SEARCH), [earlier])
    assert len(coord.assumptions) == 1
    later = gap(stage="agent2", slot="target_screen_and_expected_change", missing="변경 대상 화면이 무엇인가요?", blocking=True)
    llm = StubLlm({"questions": [{"gap_id": later.gap_id, "action": "ask", "question": "변경 대상 화면이 무엇인가요?",
                                  "choices": [], "supersedes": [earlier.gap_id, "gap-unknown"]}]})
    coord = run(Clarifier(llm, search=SEARCH), [earlier, later], coord)
    assert coord.assumptions == []
    assert earlier.gap_id in coord.questions[0].gap_ids and "gap-unknown" not in coord.questions[0].gap_ids
    assert coord.questions[0].text == "변경 대상 화면이 무엇인가요?"  # 질문 문장·근거는 대체한 gap이 아닌 원래 gap 기준


def test_gap_becoming_blocking_retires_its_earlier_assumption_without_model_help():
    non_blocking = gap(blocking=False)
    coord = run(Clarifier(StubLlm(), search=SEARCH), [non_blocking])
    now_blocking = gap(blocking=True)  # 같은 항목·slot — 다시 실행된 에이전트가 필수로 올림
    coord = run(Clarifier(StubLlm(error=RuntimeError()), search=SEARCH), [now_blocking], coord)
    assert coord.assumptions == [] and len(coord.questions) == 1


# ---- F단계: 진행 자료(Jira)를 선택지·조회 해결에 쓴다 ----
def _activity():
    from app.integrations.work_activity.base import WorkActivityTools
    from app.integrations.work_activity.fake import FakeWorkActivitySource
    from app.orchestration.clarifier import ActivityCandidates
    return ActivityCandidates(WorkActivityTools(FakeWorkActivitySource(), clock=lambda: "2026-11-27T10:00:00+00:00"))


def test_only_agent3_information_can_be_filled_from_activity():
    q = lambda stage: Question(question_id=f"{stage}-q", case_id="C", stage=stage, item_ids=["R1"], field="reuse",
                               text="기존 카드를 재사용할 수 있나요?", reason="r", target="pm", blocking=True)
    resolvers = [gaps_from_output(stage, SimpleNamespace(gaps=[], questions=[q(stage)]))[0].resolvable_by
                 for stage in ("agent1", "agent2", "agent3")]
    assert [("activity" in r, "docs" in r) for r in resolvers] == [(False, False), (False, False), (True, True)]


def test_activity_candidates_back_choices_with_progress_evidence():
    g = gap(stage="agent1", slot="target_screen", missing="어느 추천 화면을 바꾸나요?", blocking=True)
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "어느 추천 화면을 바꾸나요?",
        "choices": [{"label": "관광지 추천 카드", "evidence_refs": ["TRIP-101"]},
                    {"label": "추천 고도화 에픽 전체", "evidence_refs": ["TRIP-100"]}]}]})
    coord = run(Clarifier(llm, search=SEARCH, activity=_activity()), [g])
    sent = llm.calls[0]["user"]
    assert '"source": "activity"' in sent and '"source": "contract"' in sent
    assert sent.count('"ref": "TRIP-100"') == 1  # 검색에도 걸린 에픽은 후보에 한 번만
    q = coord.questions[0]
    assert q.choices == ["관광지 추천 카드", "추천 고도화 에픽 전체"]
    ev = q.choice_evidence["관광지 추천 카드"][0]
    assert (ev.source_type, ev.system, ev.ref, ev.title) == ("activity", "jira", "TRIP-101", "관광지 추천 답변 카드 UI")


@pytest.mark.parametrize("stage, resolvable, asked", [("agent3", ["pm", "activity"], False), ("agent1", ["pm"], True)])
def test_activity_resolves_only_progress_information(stage, resolvable, asked):
    g = gap(stage=stage, slot="existing_card", missing="추천 카드가 이미 구현돼 있나요?", blocking=True, resolvable_by=resolvable)
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "resolved", "question": "추천 카드가 이미 구현돼 있나요?",
                                  "resolved_answer": "추천 카드 UI는 TRIP-101로 완료되어 재사용할 수 있습니다.",
                                  "resolved_refs": ["TRIP-101"]}]})
    coord = run(Clarifier(llm, search=SEARCH, activity=_activity()), [g])
    assert bool(coord.questions) is asked
    if not asked:
        a = coord.assumptions[0]
        assert (a.kind, a.evidence[0].source_type, a.evidence[0].ref) == ("resolved", "activity", "TRIP-101")


def test_activity_lookup_failure_still_asks_with_contract_candidates():
    from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools
    from app.integrations.work_activity.fake import FakeWorkActivitySource
    from app.orchestration.clarifier import ActivityCandidates

    class Down(FakeWorkActivitySource):
        def list_project_components(self):
            raise WorkActivityError("unavailable", "Jira 인증 실패")

    g = gap(blocking=True)
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "검수일은 확정 일정인가요?", "choices": []}]})
    coord = run(Clarifier(llm, search=SEARCH, activity=ActivityCandidates(WorkActivityTools(Down()))), [g])
    assert coord.questions and '"source": "activity"' not in llm.calls[0]["user"]


def test_supervisor_builds_activity_candidates_only_when_configured(monkeypatch):
    from app.core.config import settings
    from app.orchestration.clarifier import ActivityCandidates
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    assert RunSupervisorRuntime._clarifier_activity() is None  # 테스트 기본값 none
    monkeypatch.setattr(settings, "work_activity_source", "fake")
    built = RunSupervisorRuntime._clarifier_activity()
    assert isinstance(built, ActivityCandidates) and built.tools.budget == 6
    for name, value in {"work_activity_source": "jira", "jira_direct_enabled": True,
                        "jira_allowed_weave_project_ids": "P-A", "jira_base_url": "https://x.atlassian.net",
                        "jira_email": "a@b.c", "jira_api_token": "t", "jira_projects": "TRIP"}.items():
        monkeypatch.setattr(settings, name, value)
    assert RunSupervisorRuntime._clarifier_activity("P-A").tools.source.jira_projects == ("TRIP",)
    assert RunSupervisorRuntime._clarifier_activity("P-B") is None  # 허용하지 않은 프로젝트
    assert RunSupervisorRuntime._clarifier_activity() is None       # 프로젝트를 모르면 조회하지 않는다
    monkeypatch.setattr(settings, "jira_direct_enabled", False)
    assert RunSupervisorRuntime._clarifier_activity("P-A") is None


# ---- 진행 자료 검색어 ----
@pytest.mark.parametrize("text, expected", [
    ("변경하려는 관광지 추천 조건은 무엇인가요? 관광지 추천 조건 — 운영 방침에 맞게 변경", ["관광지", "추천", "조건", "운영"]),
    ("휠체어 이용자도 갈 수 있는 무장애 관광지만 골라서 보여주는 옵션", ["휠체어", "이용자", "무장애", "관광지"]),
    ("어떤 화면을 변경하면 될까요?", []),
])
def test_search_keywords_drop_particles_and_weak_words(text, expected):
    from app.integrations.work_activity.base import search_keywords
    assert search_keywords(text) == expected


def test_activity_search_narrows_then_widens():
    from app.orchestration.clarifier import ActivityCandidates
    assert ActivityCandidates.queries("주변 맛집 정보를 맛집 카드에 추가할까요?") == ["맛집 주변", "맛집"]
    assert ActivityCandidates.queries("무엇인가요?") == []

    calls = []
    activity = _activity()
    original = activity.tools.search_jira_issues
    # 실제 Jira는 여러 단어를 모두 포함해야 걸린다 — 두 단어 검색이 비면 한 단어로 넓히는지 본다
    activity.tools.search_jira_issues = lambda q, **kw: calls.append(q) or ([] if " " in q else original(q, **kw))
    found = [c["ref"] for c in activity.for_query("관광지 맛집 연동은 어떻게 할까요?")]
    assert calls == ["관광지 맛집", "관광지"]
    assert "TRIP-101" in found



# ---- 총괄 LLM이 검색어를 정한다 ----
def test_model_chosen_queries_drive_document_and_jira_search():
    g = gap(stage="agent1", slot="target_condition", missing="변경하려는 관광지 추천 조건은 무엇인가요?", blocking=True)
    doc_queries, jira_queries = [], []
    activity = _activity()
    original = activity.tools.search_jira_issues
    activity.tools.search_jira_issues = lambda q, **kw: jira_queries.append(q) or original(q, **kw)
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": g.missing, "choices": []}]},
                  plan={"searches": [{"gap_id": g.gap_id, "doc_query": "추천 필터 조건", "jira_query": "맛집"}]})
    clarifier = Clarifier(llm, search=lambda q: doc_queries.append(q) or SEARCH(q), activity=activity)
    run(clarifier, [g])
    assert doc_queries == ["추천 필터 조건"] and jira_queries[0] == "맛집"
    plan_payload = json.loads(llm.plan_calls[0]["user"])
    assert plan_payload["activity_available"] is True and plan_payload["gaps"][0]["gap_id"] == g.gap_id
    assert '"ref": "TRIP-118"' in llm.calls[0]["user"]  # 모델 검색어로 찾은 이슈가 질문 작성에 후보로 간다


def test_search_plan_failure_falls_back_to_rule_keywords():
    g = gap(stage="agent1", slot="target_condition", missing="변경하려는 관광지 추천 조건은 무엇인가요?", blocking=True)
    doc_queries, jira_queries = [], []
    activity = _activity()
    activity.tools.search_jira_issues = lambda q, **kw: jira_queries.append(q) or []
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": g.missing, "choices": []}]})  # plan 없음
    run(Clarifier(llm, search=lambda q: doc_queries.append(q) or [], activity=activity), [g])
    assert len(llm.plan_calls) == 1
    assert doc_queries[0].startswith("변경하려는 관광지 추천 조건은")  # 문서는 gap 문장으로
    assert jira_queries[:2] == ["관광지 추천", "관광지"]          # Jira는 규칙 기반 핵심 단어로


def test_no_search_plan_call_when_nothing_to_ask():
    llm = StubLlm()
    run(Clarifier(llm, search=SEARCH), [gap(blocking=False)])
    assert not llm.plan_calls and not llm.calls


def test_orchestration_prompts_carry_no_test_project_knowledge():
    """새 Jira·문서를 연결해도 같은 지침이어야 한다 — 테스트 프로젝트 분야 단어를 지침에 넣지 않는다."""
    from pathlib import Path
    from app.agents.agent3.activity_probe import PROBE_SYSTEM
    from app.orchestration.clarifier import SEARCH_SYSTEM, WRITER_SYSTEM
    v4 = (Path(__file__).resolve().parents[1] / "app/agents/agent1/prompts/a1-draft-v4.txt").read_text(encoding="utf-8")
    v3 = (Path(__file__).resolve().parents[1] / "app/agents/agent1/prompts/a1-draft-v3.txt").read_text(encoding="utf-8")
    added_in_v4 = "\n".join(line for line in v4.splitlines() if line not in v3.splitlines())
    for prompt in (SEARCH_SYSTEM, WRITER_SYSTEM, PROBE_SYSTEM, added_in_v4):
        for word in ("관광", "맛집", "무장애", "휠체어", "챗봇", "휴무", "TripBranch", "TRIP-", "TP-"):
            assert word not in prompt, word


# ---- 총괄 LLM이 조회할 곳을 고른다 ----
@pytest.mark.parametrize("sources, docs_called, jira_called", [
    (["docs"], True, False),
    (["jira"], False, True),
    ([], False, False),          # 기록이 없을 정보 — 조회 없이 직접 입력으로 묻는다
    (None, True, True),          # 모델이 고르지 않으면 둘 다 조회한다
])
def test_model_chosen_sources_limit_lookups(sources, docs_called, jira_called):
    g = gap(stage="agent1", slot="target_condition", missing="변경하려는 관광지 추천 조건은 무엇인가요?", blocking=True)
    doc_queries, jira_queries = [], []
    activity = _activity()
    original = activity.tools.search_jira_issues
    activity.tools.search_jira_issues = lambda q, **kw: jira_queries.append(q) or original(q, **kw)
    plan = {"gap_id": g.gap_id, "doc_query": "추천 조건", "jira_query": "맛집"}
    if sources is not None:
        plan["sources"] = sources
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": g.missing, "choices": []}]},
                  plan={"searches": [plan]})
    coord = run(Clarifier(llm, search=lambda q: doc_queries.append(q) or SEARCH(q), activity=activity), [g])
    sent = llm.calls[0]["user"]
    assert bool(doc_queries) is docs_called and ('"source": "contract"' in sent) is docs_called
    assert bool(jira_queries) is jira_called and ('"source": "activity"' in sent) is jira_called
    assert coord.questions  # 조회 대상과 무관하게 질문은 만든다


def test_search_prompt_explains_source_choice():
    from app.orchestration.clarifier import SEARCH_SYSTEM
    assert "sources" in SEARCH_SYSTEM and '"docs"' in SEARCH_SYSTEM and '"jira"' in SEARCH_SYSTEM


def test_scope_prompt_judges_condition_changes_without_rule_values():
    from app.agents.agent2.prompts import JUDGE_SYSTEM, _JUDGE_RULES
    for prompt in (JUDGE_SYSTEM, _JUDGE_RULES):
        assert "세부 값(수치·가중치·정렬 방식 등)을 몰라도 판정한다" in prompt
        assert "후속 질문을 이어서 만들지 않는다" in prompt
        assert "'모름'은 선택지가 아니므로" in prompt


def test_agents_receive_answers_with_question_choices_and_evidence():
    from app.orchestration.run_supervisor import answers_with_questions
    from schema.schemas import Answer, EvidenceRef
    ev = EvidenceRef(source_type="contract", system="doc", ref="FSP-1:B1", title="기능명세 B1")
    q = PMQuestion(question_id="A1Q1", item_ids=["R1"], field="target", text="변경할 조건은 무엇인가요?",
                   choices=["조회 조건", "순위 조건"], choice_evidence={"순위 조건": [ev]}, status="resolved", answer="순위 조건")
    answers = [Answer(answer_id="a1", question_id="A1Q1", text="순위 조건", answered_by="pm", answered_at="t"),
               Answer(answer_id="a2", question_id="other", text="그대로", answered_by="pm", answered_at="t")]
    out = answers_with_questions(answers, [q])
    assert out[0].text == "질문: 변경할 조건은 무엇인가요?\n선택지: 조회 조건 / 순위 조건\n답: 순위 조건\n답의 근거: 기능명세 B1"
    assert out[1].text == "그대로" and answers[0].text == "순위 조건"  # 질문이 없는 답, 원본은 그대로
    unknown = answers_with_questions([answers[0].model_copy(update={"text": "모름"})], [q])[0].text
    assert "미확정" in unknown


def test_agent1_v4_does_not_ask_rule_details_after_target_is_answered():
    from pathlib import Path
    v4 = (Path(__file__).resolve().parents[1] / "app/agents/agent1/prompts/a1-draft-v4.txt").read_text(encoding="utf-8")
    assert "세부 값(규칙·수치·방식)을 이어서 묻지 않는다" in v4 and "새 규칙의 세부 값이 없으면 blocking=false" in v4


def test_agent3_prompt_estimates_with_assumptions_instead_of_detail_questions():
    from app.agents.agent3.prompts import PLAN_SYSTEM as SYSTEM
    assert "세부 규칙·값을 몰라도 작업 규모를 가정해 산정한다" in SYSTEM
    assert "더 세부적인 값을 묻는 후속 질문이나 needs를 만들지 않는다" in SYSTEM


def test_existing_question_with_same_id_or_key_is_not_added_again():
    """재확인 질문이 이미 있으면 다시 만들지 않는다 (중복 ID·키로 조율 상태 저장이 실패하던 문제)."""
    g = gap(blocking=True, question_id="A1Q1")
    first = _answered(g, "적절히 조정")
    existing = PMQuestion(question_id="A1Q1-recheck", item_ids=["R2"], field="other", slot="other", text="다른 질문?")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "검수 마감일은 언제인가요?", "choices": []}]})
    coord = run(Clarifier(llm, search=SEARCH), [g], CoordinationState(questions=[first, existing]))
    CoordinationState.model_validate(coord.model_dump())  # 저장 검증(고유 ID·키)을 통과한다
    assert [q.question_id for q in coord.questions] == ["A1Q1", "A1Q1-recheck"]


# ---- 질문 형태: 짧은 사유, 고를 수 있는 답 ----
LONG_IMPACT = ("기능명세서는 장소 정보 질의에서 운영시간을 특정 정보 유형으로 우선 표시하도록 정하고 있어 운영시간 안내 기능 자체는 "
               "기준선에 포함됩니다. 다만 입장 마감 표시와 휴무일 문구의 우선 표시를 추가하는 것은 기존 응답 동작을 바꾸는 요청입니다. "
               "현재 제공된 유효 문서에서 이 응답 변경이 승인된 근거가 확인되지 않으므로 범위 밖으로 판단합니다.")


def test_question_reason_is_one_short_sentence_from_the_writer():
    g = gap(blocking=True, impact=LONG_IMPACT)
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "양측이 서명한 변경합의서가 있나요?",
                                  "reason": "입장 마감 표시가 계약 범위에 포함되는지 판단하는 데 필요합니다.",
                                  "answer_type": "yes_no", "choices": []}]})
    q = run(Clarifier(llm, search=SEARCH), [g]).questions[0]
    assert q.reason == "입장 마감 표시가 계약 범위에 포함되는지 판단하는 데 필요합니다."
    assert q.choices == ["예", "아니요"]  # 서술형 대신 예/아니요로 고른다


def test_long_agent_reason_is_shortened_when_the_writer_gives_none():
    g = gap(blocking=True, impact=LONG_IMPACT)
    q = run(Clarifier(StubLlm(error=RuntimeError("timeout")), search=SEARCH), [g]).questions[0]
    assert len(q.reason) <= 80 and "\n" not in q.reason
    assert q.reason.startswith("기능명세서는 장소 정보 질의에서")
    # 모델이 없어도 '~인가요?' 질문은 예/아니요로 고르게 한다
    assert q.choices == ["예", "아니요"]


def test_open_question_without_candidates_stays_free_text():
    g = gap(blocking=True, missing="챗봇 응답 변경의 BE 공수 산정에는 어떤 기준을 적용하나요?")
    q = run(Clarifier(StubLlm(error=RuntimeError("timeout")), search=SEARCH), [g]).questions[0]
    assert q.choices == []  # 의문사가 있는 질문에 예/아니요를 붙이지 않는다


def test_writer_prompt_asks_for_short_reason_and_selectable_answers():
    from app.orchestration.clarifier import WRITER_SYSTEM, is_yes_no
    assert "60자 이내" in WRITER_SYSTEM and "yes_no" in WRITER_SYSTEM
    assert is_yes_no("변경합의서가 있나요?") and is_yes_no("확정 일정인가요?")
    assert not is_yes_no("어떤 기준을 적용하나요?") and not is_yes_no("몇 장인가요?")


# ---- 질문과 선택지를 함께: 답의 형태는 근거 없이, 사실은 근거와 함께 ----
def test_answer_form_choices_need_no_evidence_but_facts_do():
    g = gap(blocking=True, missing="휴무일 문구를 운영시간보다 먼저 보여 줄까요?")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "휴무일 문구를 운영시간보다 먼저 보여 줄까요?",
        "answer_type": "choice", "choices": [
            {"label": "먼저 표시", "kind": "answer_form"},
            {"label": "지금처럼 뒤에 표시", "kind": "answer_form"},
            {"label": "공휴일 전용 배너 신설 후 상단 고정 노출", "kind": "answer_form"},  # 길면 사실을 담은 것으로 본다
            {"label": "근거 없는 지어낸 기능", "kind": "fact"}]}]})
    q = run(Clarifier(llm, search=SEARCH), [g]).questions[0]
    assert q.choices == ["먼저 표시", "지금처럼 뒤에 표시"]


def test_question_without_any_choice_becomes_assumption_when_choices_are_required():
    g = gap(blocking=True, missing="챗봇 응답 변경의 BE 공수 산정에는 어떤 기준을 적용하나요?",
            assumption_if_unknown="유사 기능의 과거 공수를 기준으로 산정합니다")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": g.missing,
                                  "answer_type": "choice", "choices": [{"label": "지어낸 기준", "kind": "fact"}]}]})
    coord = run(Clarifier(llm, search=SEARCH, require_choices=True), [g])
    assert coord.questions == []  # 서술형으로 묻지 않는다
    assert [(a.kind, a.text) for a in coord.assumptions] == [("unasked", "유사 기능의 과거 공수를 기준으로 산정합니다")]


def test_free_value_questions_are_still_asked_without_choices():
    g = gap(blocking=True, missing="변경 반영 희망일은 언제인가요?")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": g.missing, "answer_type": "free", "choices": []}]})
    q = run(Clarifier(llm, search=SEARCH, require_choices=True), [g]).questions[0]
    assert q.choices == []


def test_agent2_prompt_asks_for_choices_with_the_question():
    from app.agents.agent2.prompts import _JUDGE_RULES
    assert '["예", "아니요"]' in _JUDGE_RULES and "서술형 답을 요구하는 질문은 만들지 않는다" in _JUDGE_RULES


def test_draft_mode_requires_choices_by_default(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    assert Clarifier(StubLlm(), search=SEARCH).require_choices is True
    monkeypatch.setattr(settings, "supervisor_draft_mode", False)
    assert Clarifier(StubLlm(), search=SEARCH).require_choices is False



# ---- 실제 에이전트가 묻는 방식: 묻는 쪽의 질문 그대로, 처음에만, 정리된 것은 다시 묻지 않음 ----
def test_agent_question_is_asked_as_is_and_unrelated_document_choices_are_dropped():
    """CR-42: 영향 산정이 '산정 기준이 있나요?'를 물었는데 작성 모델이 '순위 기준은 무엇인가요?'로 바꾸고
    문서의 순위 요소를 선택지로 붙였던 문제."""
    g = gap(stage="agent3", slot="need:missing_standard:be", blocking=True,
            missing="추천 정렬 알고리즘 변경 BE 작업에 적용할 산정 기준이 있나요?")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "추천 결과 순위에 반영할 기준은 무엇인가요?",
        "answer_type": "choice", "choices": [{"label": "운영시간", "kind": "fact", "evidence_refs": ["SOW-1:4.2"]},
                                            {"label": "날씨", "kind": "fact", "evidence_refs": ["SOW-1:4.2"]}]}]})
    q = run(Clarifier(llm, search=SEARCH), [g]).questions[0]
    assert q.text == "추천 정렬 알고리즘 변경 BE 작업에 적용할 산정 기준이 있나요?"
    assert q.choices == ["예", "아니요"]


def test_long_agent_question_uses_the_shortened_sentence():
    long = "입장 마감 시간 표시와 휴무일 우선 안내 변경에 대해 양측 승인 권한자가 서명하고 효력일이 도래한 변경합의서가 있나요?"
    g = gap(blocking=True, missing=long)
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "양측이 서명한 변경합의서가 있나요?",
                                  "answer_type": "yes_no", "choices": []}]})
    q = run(Clarifier(llm, search=SEARCH), [g]).questions[0]
    assert q.text == "양측이 서명한 변경합의서가 있나요?" and q.choices == ["예", "아니요"]


def test_reanalysis_records_assumptions_instead_of_new_questions():
    g = gap(blocking=True, assumption_if_unknown="검수일은 확정 일정으로 가정합니다")
    llm = StubLlm()
    coord = Clarifier(llm, search=SEARCH).reconcile(CoordinationState(), [g], item_text={}, evidence_context=CONTEXT,
                                                     ask_new=False)
    assert coord.questions == [] and not llm.calls and not llm.plan_calls
    assert [(a.kind, a.text) for a in coord.assumptions] == [("unasked", "검수일은 확정 일정으로 가정합니다")]


def test_already_assumed_information_is_not_asked_again_in_draft_mode():
    from app.orchestration.run_coordination import Assumption
    g = gap(blocking=True)
    earlier = Assumption(gap_ids=["other"], slot=g.slot, item_ids=list(g.item_ids), stage="agent1", kind="unasked",
                         text="검수일은 확정으로 가정")
    llm = StubLlm()
    coord = run(Clarifier(llm, search=SEARCH, require_choices=True), [g], CoordinationState(assumptions=[earlier]))
    assert coord.questions == [] and not llm.calls
    assert [a.text for a in coord.assumptions] == ["검수일은 확정으로 가정"]


def test_model_marked_duplicate_of_recorded_assumption_is_not_asked_in_draft_mode():
    from app.orchestration.run_coordination import Assumption
    g = gap(blocking=True, slot="sort_rule", missing="추천 정렬 기준은 무엇으로 바꾸나요?")
    earlier = Assumption(gap_ids=["gap-old"], slot="sort_default", item_ids=["R1"], stage="agent1", kind="unasked",
                         text="기준이 정해지지 않으면 인기순으로 가정")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": g.missing, "answer_type": "choice",
                                  "choices": [{"label": "인기순", "kind": "answer_form"}, {"label": "평점순", "kind": "answer_form"}],
                                  "supersedes": ["gap-old"]}]})
    coord = run(Clarifier(llm, search=SEARCH, require_choices=True), [g], CoordinationState(assumptions=[earlier]))
    assert coord.questions == []
    assert [a.text for a in coord.assumptions] == ["기준이 정해지지 않으면 인기순으로 가정"]



def test_alternative_question_is_not_yes_no():
    from app.orchestration.clarifier import is_yes_no
    assert not is_yes_no("찜 목록 기능은 비회원도 쓸 수 있어야 하나요, 회원만 쓰면 되나요?")
    assert not is_yes_no("이번 배포에 넣을까요 아니면 다음 배포에 넣을까요?")
    assert is_yes_no("변경합의서가 있나요?")
    g = gap(blocking=True, slot="이용_대상", missing="찜 목록 기능은 비회원도 쓸 수 있어야 하나요, 회원만 쓰면 되나요?")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": g.missing, "answer_type": "choice",
        "choices": [{"label": "비회원도 사용", "kind": "answer_form"}, {"label": "회원만 사용", "kind": "answer_form"}]}]})
    q = run(Clarifier(llm, search=SEARCH), [g]).questions[0]
    assert q.text == g.missing and q.choices == ["비회원도 사용", "회원만 사용"]



def test_question_and_choices_are_chosen_as_a_pair():
    """에이전트의 '둘 중 하나' 질문에 선택지가 없고 작성 모델이 예/아니요 질문으로 고쳐 썼다면,
    고쳐 쓴 질문과 예/아니요를 함께 쓴다(원래 질문에 예/아니요를 붙이지 않는다)."""
    g = gap(blocking=True, slot="이용_대상", missing="찜 목록 기능은 비회원도 쓸 수 있어야 하나요, 회원만 쓰면 되나요?")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": "비회원도 찜 목록을 사용할 수 있어야 하나요?",
                                  "answer_type": "yes_no", "choices": []}]})
    q = run(Clarifier(llm, search=SEARCH), [g]).questions[0]
    assert (q.text, q.choices) == ("비회원도 찜 목록을 사용할 수 있어야 하나요?", ["예", "아니요"])


@pytest.mark.parametrize("stage", ["agent1", "agent2"])
def test_material_question_merge_keeps_earlier_blocking_stage(stage):
    from app.orchestration.run_supervisor import as_draft
    early = gap(stage=stage, slot="source", blocking=True, missing="데이터 제공 형태는 무엇인가요?", question_id="early")
    required = gap(stage="agent3", slot="effort_condition_source", blocking=True,
                   missing=early.missing, question_id="material")
    after = run(Clarifier(StubLlm(error=RuntimeError()), search=SEARCH), [early, required])
    assert len(after.questions) == 1
    q = as_draft(CoordinationState(), after).questions[0]
    assert q.stage == stage and q.blocking
    assert q.question_id == "material" and q.slot == required.slot


@pytest.mark.parametrize("slot", ["target_identity", "target_screen"])
@pytest.mark.parametrize("blocking", [False, True])
def test_target_identity_cannot_become_an_assumption_even_after_draft(slot, blocking):
    from app.orchestration.run_coordination import Assumption
    from app.orchestration.run_supervisor import as_draft
    g = gap(slot=slot, blocking=blocking, missing="어떤 화면인가요?", question_id="target",
            assumption_if_unknown="로그인 화면으로 가정")
    llm = StubLlm({"questions": [{"gap_id": g.gap_id, "action": "ask", "question": g.missing,
        "answer_type": "choice", "choices": []}]})
    before = CoordinationState(draft_ready=True, assumptions=[Assumption(
        gap_ids=[g.gap_id], slot=slot, item_ids=["R1"], stage="agent1", text="임의 가정", kind="unasked")])
    coord = Clarifier(llm, require_choices=True).reconcile(before.model_copy(deep=True), [g],
        item_text={}, evidence_context=CONTEXT, ask_new=False)
    coord = as_draft(before, coord)
    assert [(q.question_id, q.blocking, q.choices, q.assumption_if_unknown) for q in coord.questions] == [
        ("target", True, [], None)]
    assert coord.assumptions == []


def test_unknown_target_cannot_use_suggested_identity_assumption():
    g = gap(slot="target_identity", blocking=True, question_id="target",
            assumption_if_unknown="로그인 화면으로 가정")
    coord = run(Clarifier(StubLlm()), [g], CoordinationState(questions=[_answered(g, "모름", "unknown")]))
    assert coord.hold_reason and not coord.assumptions



def test_every_new_writer_and_search_call_receives_saved_question_answers():
    first = PMQuestion(question_id="prior", item_ids=["R1"], field="data_source", stage="agent2",
        text="어떤 데이터를 사용하나요?", status="resolved", disposition="provided", answer="기존 장소 API")
    unknown = PMQuestion(question_id="unknown", item_ids=["R2"], field="owner", stage="agent2",
        text="담당자는 누구인가요?", status="resolved", disposition="unknown", answer="모름")
    g = gap(stage="agent2", items=("R3",), blocking=True)
    llm = StubLlm(error=RuntimeError("fallback"))
    coord = run(Clarifier(llm, require_choices=False), [g], CoordinationState(questions=[first, unknown]))
    assert len(coord.questions) == 3
    for call in [*llm.plan_calls, *llm.calls]:
        history = json.loads(call["user"])["previous_questions"]
        assert [(h["question_id"], h["answer"], h["disposition"]) for h in history] == [
            ("prior", "기존 장소 API", "provided"), ("unknown", "모름", "unknown")]
        assert history[0]["answer_ref"] == "question_answer:prior"
        assert history[1]["answer_ref"] is None
    assert llm.calls and llm.plan_calls


def test_same_fact_with_a_different_slot_reuses_only_the_saved_answer():
    prior = PMQuestion(question_id="prior", item_ids=["R1"], field="source_format", stage="agent1",
        text="데이터는 어떤 형식인가요?", status="resolved", disposition="provided", answer="기존 JSON API")
    g = gap(stage="agent2", slot="data_delivery_mode", blocking=True, missing="제공 형태는 무엇인가요?")
    llm = StubLlm({"questions": [{"gap_id":g.gap_id,"action":"resolved","question":g.missing,
        "resolved_answer":"모델이 만들어낸 별도 API", "resolved_refs":["question_answer:prior"]}]})
    coord = run(Clarifier(llm, require_choices=False), [g], CoordinationState(questions=[prior]))
    assert len(coord.questions) == 1 and coord.assumptions[0].kind == "resolved"
    assert "기존 JSON API" in coord.assumptions[0].text
    assert "만들어낸" not in coord.assumptions[0].text


@pytest.mark.parametrize("items,disposition,answer", [(["R2"],"provided","기존 JSON API"),
    (["R1"],"unknown","모름"), (["R1"],"provided","현재 확인 불가")])
def test_other_item_or_unknown_answer_cannot_resolve_a_new_gap(items, disposition, answer):
    prior = PMQuestion(question_id="prior", item_ids=items, field="source", stage="agent1",
        text="데이터 형식은 무엇인가요?", status="resolved", disposition=disposition, answer=answer)
    g = gap(stage="agent2", slot="delivery", blocking=True)
    llm = StubLlm({"questions":[{"gap_id":g.gap_id,"action":"resolved","question":g.missing,
        "resolved_answer":"확인됨", "resolved_refs":["question_answer:prior"]}]})
    coord = run(Clarifier(llm, require_choices=False), [g], CoordinationState(questions=[prior]))
    assert len(coord.questions) == 2 and not coord.assumptions


@pytest.mark.parametrize("stage,slot", [("agent1","target_identity"),("agent3","effort_condition_source")])
def test_saved_answer_reuse_never_clears_identity_or_material_estimation_gate(stage,slot):
    prior = PMQuestion(question_id="prior", item_ids=["R1"], field="context", stage="agent2",
        text="기존 자료가 있나요?", status="resolved", disposition="provided", answer="예")
    g = gap(stage=stage,slot=slot,blocking=True,missing="어떤 화면인가요?")
    llm = StubLlm({"questions":[{"gap_id":g.gap_id,"action":"resolved","question":g.missing,
        "resolved_answer":"확인됨","resolved_refs":["question_answer:prior"]}]})
    coord = run(Clarifier(llm, require_choices=False), [g], CoordinationState(questions=[prior]))
    assert len(coord.questions) == 2 and coord.questions[-1].blocking and not coord.assumptions


def test_resolved_non_blocking_question_is_not_rechecked_or_held():
    """초안 모드에서 비차단(blocking=False)으로 답한 질문은 이후 같은 gap이 나와도 재확인·보류로 올리지 않는다."""
    g = gap(stage="agent2", blocking=True, slot="scope_missing", question_id="A2Q-1")
    recheck_non_blocking = PMQuestion(
        question_id="A2Q-1-recheck", item_ids=["R1"], field="scope_missing:recheck",
        slot="scope_missing", stage="agent2", text=g.missing,
        status="resolved", answer="예", disposition="provided", blocking=False,
    )
    llm = StubLlm()
    coord = run(Clarifier(llm, search=SEARCH), [g], CoordinationState(questions=[recheck_non_blocking]))
    assert coord.hold_reason is None
    assert len(coord.questions) == 1
    assert not llm.calls and not llm.plan_calls


def test_unknown_non_blocking_question_does_not_hold_or_block_required_questions():
    """비차단 질문에 '모름'으로 답해도 보류하지 않고 뒤따르는 필수 질문을 정상 생성한다."""
    non_blocking_unknown = PMQuestion(
        question_id="A3Q-opt", item_ids=["R1"], field="need:client_input:opt",
        slot="need:client_input:opt", stage="agent3", text="선택 조건이 있나요?",
        status="resolved", answer="모름", disposition="unknown", blocking=False,
    )
    opt_gap = gap(stage="agent3", blocking=True, slot="need:client_input:opt", question_id="A3Q-opt", missing="선택 조건이 있나요?")
    req_gap = gap(stage="agent1", blocking=True, slot="target_identity", question_id="A1Q-target", missing="어떤 화면인가요?")
    llm = StubLlm({"questions": [{"gap_id": req_gap.gap_id, "action": "ask", "question": "어떤 화면인가요?", "choices": []}]})
    coord = run(Clarifier(llm, search=SEARCH), [opt_gap, req_gap], CoordinationState(questions=[non_blocking_unknown]))
    assert coord.hold_reason is None
    assert [q.question_id for q in coord.questions] == ["A3Q-opt", "A1Q-target"]


def test_item_split_question_promotes_stage_to_agent1():
    g = gap(stage="agent2", blocking=True, slot="item_split", question_id="A2Q-split", missing="항목을 나누어야 하나요?")
    coord = run(Clarifier(StubLlm(error=RuntimeError()), search=SEARCH), [g])
    assert coord.questions[-1].stage == "agent1"

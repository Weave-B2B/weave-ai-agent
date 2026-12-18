"""Run-backed orchestrator integration with synthetic workers and no live API."""
import copy

import pytest

from test_agent3_agent import a3_payload
from test_agent2_orchestrator_adapter import CountingAgent
from app.agents.agent3.agent import LlmAgent3
from app.agents.agent3.workflow import FAKE_EMAIL
from app.agents.base import AgentSet
from app.agents.fixture import FixtureAgent1, load_chain
from app.llm.fake import FakeLlm
from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
from app.orchestration.run_coordination import AnswerQuestion, FinalReviewDecision
from app.orchestration.run_state import RunInputs, StateRevisionConflict
from app.orchestration.run_supervisor import RunSupervisorRuntime
from schema.schemas import Agent1Input, Question


@pytest.fixture
def setup(a3_payload):
    chain = load_chain()
    inp = Agent1Input.model_validate(chain["CR-A-001"]["agent1_input"])
    state = FakeCoordinatedRunStateClient()
    state.create_run("run-1", RunInputs(agent1_input=inp, rate_card_id="RC-SYNTH-2026H2-v1"))
    scope = CountingAgent("CR-A-001")
    worker_llm = FakeLlm([copy.deepcopy(a3_payload)] * 8)
    workers = AgentSet(FixtureAgent1(chain), scope, LlmAgent3(worker_llm))
    ids = ["CR-A-001-1"]
    decisions = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": ids}, "reason": "범위 확인"},
        {"action": "link_quote", "args": {"quote_item_id": "CR-A-001-3", "item_ids": ids}, "reason": "견적 연결"},
        {"action": "estimate_impact", "args": {"item_ids": ids}, "reason": "잠정 산정"},
        {"action": "draft_documents", "args": {"item_ids": ids + ["CR-A-001-3"], "kind": "negotiation_email"}, "reason": "초안"},
    ])
    draft = FakeLlm([copy.deepcopy(FAKE_EMAIL)] * 4)
    return state, workers, decisions, draft


def runtime(setup):
    return RunSupervisorRuntime(*setup)


def test_failed_run_stops_before_calling_model_until_explicit_resume(setup):
    state, workers, decisions, _ = setup
    def fail(_):
        raise RuntimeError('unavailable')
    workers.agent1.run = fail
    with pytest.raises(RuntimeError):
        runtime(setup).step('run-1')
    revision = state.get_state('run-1').state_revision
    result = runtime(setup).step('run-1')
    assert result['status'] == 'error'
    assert state.get_state('run-1').state_revision == revision
    assert not decisions.calls


def test_new_runtime_per_step_reads_run_and_reuses_impact_for_drafting(setup):
    state, workers, decisions, draft = setup
    results = [runtime(setup).step("run-1") for _ in range(6)]
    assert [r.get("action") for r in results[:5]] == [
        "analyze_request", "assess_scope", "link_quote", "estimate_impact", "draft_documents"]
    assert results[-1]["status"] == "waiting_final_review"
    run = state.get_coordinated_run("run-1")
    assert run.state.status == "WAITING_PM_REVIEW"
    assert len(workers.agent3.llm.calls) == 1  # restoring for documents did not call estimation again
    assert len(draft.calls) == 1 and len(decisions.calls) == 4
    payload = state.get_result("run-1", run.state.agents["agent3"].current_result_id).result_payload
    assert payload["documents"]["email"]["body"] and payload["documents"]["agreement"]["body"]
    assert "session_id" not in str(payload) and "a2_result" not in payload
    assert payload["source"]["a2_result_id"] == run.state.agents["agent2"].current_result_id
    for stage in ("agent1", "agent2"):
        rid = run.state.agents[stage].current_result_id
        assert state.get_result("run-1", rid).result_payload["meta"]["result_id"] == rid
    receipt = runtime(setup).review(FinalReviewDecision(run_id="run-1", operation_id="approve",
        expected_state_revision=run.state.state_revision, bundle=run.review_bundle,
        reviewed_by="pm", decision="approve"))
    assert receipt.status == "COMPLETED"
    assert runtime(setup).step("run-1")["status"] == "completed"


def test_calculation_context_reaches_agent3_and_is_saved_with_the_result(setup, monkeypatch):
    from app.orchestration.run_state import CalculationContext
    state, workers, _, _ = setup
    get_inputs = state.get_inputs
    def pinned_inputs(run_id):
        original = get_inputs(run_id)
        return original.model_copy(update={
            "calculation_context":CalculationContext(rate_card_id=original.rate_card_id),
            "calculation_context_revision":1})
    monkeypatch.setattr(state,"get_inputs",pinned_inputs)
    seen=[]
    run_agent = workers.agent3.run
    def capture(inp):
        seen.append(inp.model_copy(deep=True))
        return run_agent(inp)
    monkeypatch.setattr(workers.agent3,"run",capture)
    for _ in range(6):
        result=runtime(setup).step("run-1")
    assert result["status"] == "waiting_final_review"
    assert seen[0].workbook_source_pinned is True and seen[0].workbook_source is None
    run=state.get_coordinated_run("run-1")
    payload=state.get_result("run-1",run.state.agents["agent3"].current_result_id).result_payload
    assert payload["source"]["calculation_context_revision"] == 1
    assert payload["source"]["workbook_source_pinned"] is True


def test_supervisor_input_carries_the_pinned_workbook_reference(setup):
    from app.orchestration.run_state import CalculationContext
    from app.orchestration.run_agent3_payload import Agent2RunOutput
    from schema.schemas import Agent1Output
    state = setup[0]
    runtime(setup).step("run-1")
    runtime(setup).step("run-1")
    run = state.get_state("run-1")
    inp=state.get_inputs("run-1").agent1_input
    a1=Agent1Output.model_validate(state.get_result("run-1",run.agents["agent1"].current_result_id).result_payload)
    a2=Agent2RunOutput.model_validate(state.get_result("run-1",run.agents["agent2"].current_result_id).result_payload)
    context=CalculationContext(rate_card_id="RC-SYNTH-2026H2-v1",workbook_document_version_id="workbook-uuid",workbook_sha256="a"*64)
    result=runtime(setup)._agent3_input(inp,a1,a2,context.rate_card_id,{},run.agents["agent1"].current_result_id,context)
    assert result.workbook_source_pinned is True
    assert result.workbook_source.document_version_id == "workbook-uuid"
    assert result.workbook_source.sha256 == "a"*64


def test_agent2_pm_question_stops_before_agent3_and_answer_reaches_new_worker(setup):
    state, workers, decisions, draft = setup
    original = workers.agent2.run
    seen_answers = []
    def scope_with_question(inp, focus=None):
        seen_answers.append(list(inp.answers))
        out = original(inp, focus=focus)
        if not inp.answers:
            out.questions.append(Question(question_id="reuse-q", case_id=inp.context.case_id, stage="agent2",
                item_ids=["CR-A-001-1"], field="photo_reuse", text="기존 사진 기능을 재사용할 수 있나요?",
                reason="개발 담당 확인", target="pm", blocking=False))
        return out
    workers.agent2.run = scope_with_question
    runtime(setup).step("run-1")
    runtime(setup).step("run-1")
    waiting = runtime(setup).step("run-1")
    assert waiting["status"] == "waiting_input"
    assert not workers.agent3.llm.calls
    run = waiting["run"]
    req = AnswerQuestion(run_id="run-1", expected_state_revision=run.state.state_revision,
        operation_id="answer", question_id="reuse-q", answer="기존 업로드 API를 재사용합니다", answered_by="pm")
    runtime(setup).answer(req)
    # After a PM answer the orchestrator must re-check scope, not consume the old link-quote decision.
    new_decision = FakeLlm([{"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "답변 반영"}])
    next_runtime = RunSupervisorRuntime(state, workers, new_decision, draft)
    assert next_runtime.step("run-1")["action"] == "assess_scope"
    # 에이전트에는 무엇을 물었는지 함께 넘긴다 (저장된 답변은 그대로)
    assert seen_answers[-1][0].text == "질문: 기존 사진 기능을 재사용할 수 있나요?\n답: " + req.answer
    assert state.get_coordinated_run("run-1").coordination.answers[0].question_id == "reuse-q"


def test_item_split_answer_reruns_agent1(setup):
    """Agent 2의 항목 분리 질문은 Agent 1 질문으로 올린다. 답하면 Agent 1부터 다시 나눈다 (#140).

    agent2 질문으로 두면 답변 후 Agent 2만 다시 돌아 항목이 그대로 남고, 같은 판단 보류가 되풀이된다.
    """
    state, workers, decisions, draft = setup
    original = workers.agent2.run
    def scope_with_split(inp, focus=None):
        out = original(inp, focus=focus)
        if not inp.answers:
            out.questions.append(Question(question_id="split-q", case_id=inp.context.case_id, stage="agent2",
                item_ids=["CR-A-001-1"], field="item_split", text="기존 기능과 추가 기능을 나눌까요?",
                reason="포함·제외 기능이 섞여 있음", target="pm", blocking=True))
        return out
    workers.agent2.run = scope_with_split
    waiting = None
    for _ in range(4):
        waiting = runtime(setup).step("run-1")
        if waiting["status"] == "waiting_input":
            break
    assert waiting["status"] == "waiting_input"
    question = next(q for q in waiting["run"].coordination.questions if q.question_id == "split-q")
    assert question.stage == "agent1"
    run = waiting["run"]
    runtime(setup).answer(AnswerQuestion(run_id="run-1", expected_state_revision=run.state.state_revision,
        operation_id="answer-split", question_id="split-q", answer="기존 기능과 추가 기능으로 나눠 주세요", answered_by="pm"))
    assert state.get_coordinated_run("run-1").state.agents["agent1"].stale


def test_unknown_answer_does_not_call_more_models(setup):
    state, workers, decisions, draft = setup
    from app.orchestration.run_coordination import CoordinationState, PMQuestion, SaveCoordination
    runtime(setup).step("run-1")
    run = state.get_coordinated_run("run-1")
    coord = run.coordination.model_copy(deep=True)
    coord.questions = [PMQuestion(question_id="q1", item_ids=["CR-A-001-1"], field="photo_reuse", text="재사용 가능한가요?")]
    state.save_coordination(SaveCoordination(run_id="run-1", expected_state_revision=run.state.state_revision,
        operation_id="question", state=coord))
    run = state.get_coordinated_run("run-1")
    runtime(setup).answer(AnswerQuestion(run_id="run-1", expected_state_revision=run.state.state_revision,
        operation_id="unknown", question_id="q1", answer="모름", disposition="unknown", answered_by="pm"))
    # 같은 질문을 다시 띄우지 않는다(이전에는 open으로 남아 무한 반복).
    run = state.get_coordinated_run("run-1")
    assert run.state.status == "RUNNING" and run.coordination.questions[0].status == "resolved"
    # 모름은 새 사실이 아니므로 Agent 1 결과를 다시 만들지 않는다.
    assert not run.state.agents["agent1"].stale


def test_unknown_answer_to_blocking_agent_question_holds_instead_of_repeating(setup):
    workers = setup[1]
    original = workers.agent1.run
    def blocking_question(inp):
        out = original(inp)
        out.questions = [Question(question_id="deadline", case_id=inp.context.case_id, stage="agent1",
            item_ids=[], field="deadline_fixed", text="12월 말 최종 검수일은 변경할 수 없는 확정 일정인가요?",
            reason="검수일 조정 가능 여부에 따라 반영 범위가 달라집니다", target="pm", blocking=True,
            choices=["확정 일정이며 변경 불가", "고객과 협의해 조정 가능", "모름"])]
        out.status = "NEEDS_INPUT"
        return out
    workers.agent1.run = blocking_question
    state = setup[0]
    runtime(setup).step("run-1")
    waiting = runtime(setup).step("run-1")
    q = waiting["run"].coordination.questions[0]
    assert waiting["status"] == "waiting_input"
    assert (q.reason, q.target) == ("검수일 조정 가능 여부에 따라 반영 범위가 달라집니다", "pm")
    # '기타'·'모름'은 화면 컨트롤이라 선택지에서 빠진다 → 화면에는 구체 선택지 2개 + 기타.
    assert q.choices == ["확정 일정이며 변경 불가", "고객과 협의해 조정 가능"]
    runtime(setup).answer(AnswerQuestion(run_id="run-1", expected_state_revision=waiting["run"].state.state_revision,
        operation_id="unknown", question_id="deadline", answer="모름", disposition="unknown", answered_by="pm"))
    held = runtime(setup).step("run-1")
    assert held["status"] == "waiting" and "모름" in held["reason"]
    assert len(held["run"].coordination.questions) == 1  # 같은 질문을 새로 만들지 않는다
    assert state.get_coordinated_run("run-1").state.status != "WAITING_INPUT"
    assert not setup[2].calls


def test_new_pm_question_carries_structured_evidence(setup):
    workers = setup[1]
    original = workers.agent1.run
    def cited_question(inp):
        out = original(inp)
        out.questions = [Question(question_id="cited", case_id=inp.context.case_id, stage="agent1",
            item_ids=[], field="photo_count", text="사진은 몇 장까지 올릴 수 있어야 하나요?", reason="수량 미정",
            basis_refs=["message_text[0:6]", "SOW-A-001-v1.0:2.1", "TRIP-7", "QA"], target="pm", blocking=True)]
        out.status = "NEEDS_INPUT"
        return out
    workers.agent1.run = cited_question
    runtime(setup).step("run-1")
    q = runtime(setup).step("run-1")["run"].coordination.questions[0]
    message = setup[0].get_inputs("run-1").agent1_input.message_text
    assert [(e.source_type, e.ref) for e in q.evidence] == [
        ("request", "message_text[0:6]"), ("contract", "SOW-A-001-v1.0:2.1"), ("activity", "TRIP-7")]
    assert q.evidence[0].title == message[0:6].strip()
    assert q.basis_refs[-1] == "QA"  # 형식을 모르는 근거는 원문 문자열로만 남는다


def test_clarifier_asks_only_blocking_gaps_and_records_assumptions(setup, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", True)
    workers = setup[1]
    original = workers.agent1.run
    def two_gaps(inp):
        out = original(inp)
        out.questions = [
            Question(question_id="must", case_id=inp.context.case_id, stage="agent1", item_ids=[], field="target_screen",
                     text="어떤 화면을 변경하면 될까요?", reason="대상 화면 불명", target="pm", blocking=True),
            Question(question_id="nice", case_id=inp.context.case_id, stage="agent1", item_ids=[], field="photo_order",
                     text="사진 정렬 순서가 정해져 있나요?", reason="표시 순서", target="pm", blocking=False,
                     assumption_if_unknown="업로드 순서대로 표시한다고 가정")]
        out.status = "NEEDS_INPUT"
        return out
    workers.agent1.run = two_gaps
    runtime(setup).step("run-1")
    waiting = runtime(setup).step("run-1")
    coord = waiting["run"].coordination
    assert waiting["status"] == "waiting_input"
    assert [(q.question_id, q.slot, q.text) for q in coord.questions] == [("must", "target_screen", "어떤 화면을 변경하면 될까요?")]
    assert coord.questions[0].gap_ids
    assert [(a.kind, a.text) for a in coord.assumptions] == [("unasked", "업로드 순서대로 표시한다고 가정")]
    # 같은 상태로 다시 돌려도 질문·가정을 새로 만들지 않는다
    again = runtime(setup).step("run-1")["run"].coordination
    assert len(again.questions) == 1 and len(again.assumptions) == 1


def test_clarifier_model_call_without_change_returns_current_revision(setup, monkeypatch):
    """CL-DEV-017 (policy_only 재현): 질문 정리 중 모델 호출만 기록되고 질문이 그대로면
    호출 기록이 반영된 최신 revision을 돌려줘 다음 저장(초안 대기 등)이 충돌하지 않는다."""
    from app.core.config import settings
    from app.orchestration import clarifier as clarifier_mod
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", True)
    state = setup[0]
    rt = runtime(setup)
    rt.step("run-1")
    run = state.get_coordinated_run("run-1")
    reserve = rt._llm_attempt_reserver("run-1")
    original = clarifier_mod.Clarifier.reconcile

    def reconcile_with_model_call(self, *args, **kwargs):
        reserve()                                    # 검색 계획·질문 작성 호출 1회 기록 → revision 증가
        return original(self, *args, **kwargs)
    monkeypatch.setattr(clarifier_mod.Clarifier, "reconcile", reconcile_with_model_call)
    outputs = {stage: rt._result(run, stage, model) for stage, model in (
        ("agent1", __import__("schema.schemas", fromlist=["Agent1Output"]).Agent1Output), ("agent2", None), ("agent3", None))
        if stage == "agent1"}
    outputs.update(agent2=None, agent3=None)
    first = rt._clarify(run, outputs)
    second = rt._clarify(first, outputs)              # 같은 입력: 질문 변화 없음, 모델 호출 기록만 증가
    assert second.coordination.questions == first.coordination.questions
    assert second.state.state_revision == state.get_coordinated_run("run-1").state.state_revision
    # 돌려받은 상태로 바로 저장해도 revision 충돌이 나지 않는다
    coord = second.coordination.model_copy(deep=True)
    coord.hold_reason = "확인 대기"
    rt._save(second, coord)


class ActionsOnlyLlm(FakeLlm):
    """실행 선택만 정해 둔 응답으로 답하고, Clarifier 호출(검색 계획·질문 작성)은 실패시켜 기본 문장으로 대체되게 한다."""
    def complete_structured(self, **kw):
        if kw.get("tool_name") != "choose_next_action":
            raise RuntimeError("clarifier fallback")
        return super().complete_structured(**kw)


def test_draft_mode_keeps_detail_questions_as_non_blocking_and_runs_to_final_review(setup, monkeypatch):
    """대상이 알려진 항목의 표시 조건은 초안 모드에서 가정하고 진행한다."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", True)
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    workers = setup[1]
    original = workers.agent1.run
    def must_gap(inp):
        out = original(inp)
        out.questions = [Question(question_id="must", case_id=inp.context.case_id, stage="agent1", item_ids=[],
                                  field="photo_display_order", text="사진을 어떤 순서로 표시할까요?", reason="표시 순서 미정",
                                  target="pm", blocking=True)]
        out.status = "NEEDS_INPUT"
        return out
    workers.agent1.run = must_gap
    ids = ["CR-A-001-1"]
    decisions = ActionsOnlyLlm([
        {"action": "assess_scope", "args": {"item_ids": ids}, "reason": "범위 확인"},
        {"action": "link_quote", "args": {"quote_item_id": "CR-A-001-3", "item_ids": ids}, "reason": "견적 연결"},
        {"action": "estimate_impact", "args": {"item_ids": ids}, "reason": "잠정 산정"},
        {"action": "draft_documents", "args": {"item_ids": ids + ["CR-A-001-3"], "kind": "negotiation_email"}, "reason": "초안"}])
    outcome = None
    for _ in range(12):
        outcome = RunSupervisorRuntime(setup[0], workers, decisions, setup[3]).step("run-1")
        if outcome["status"] != "ready":
            break
    coord = outcome["run"].coordination
    assert outcome["status"] == "waiting_final_review", outcome.get("reason")
    assert [(q.question_id, q.blocking, q.status) for q in coord.questions] == [("must", False, "open")]
    assert coord.hold_reason is None
    assert coord.draft_ready  # 1차 초안 완료를 기록한다(이후 재분석은 새 질문을 만들지 않는다)


def test_reanalysis_after_first_draft_asks_no_new_questions(setup, monkeypatch):
    """1차 초안 뒤 AI 재분석: 영향 산정이 새로 빠진 정보를 보고해도 질문을 만들지 않고 가정으로 기록한다."""
    from app.core.config import settings
    from app.orchestration import clarifier as cl
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    seen = []
    original = cl.Clarifier.reconcile
    def spy(self, coord, gaps, **kw):
        seen.append(kw.get("ask_new", True))
        return original(self, coord, gaps, **kw)
    monkeypatch.setattr(cl.Clarifier, "reconcile", spy)
    rt = runtime(setup)
    run = setup[0].get_coordinated_run("run-1")
    assert rt._clarify(run, {}) is not None and seen == [True]  # 1차 분석: 물을 수 있다
    ready = run.coordination.model_copy(deep=True)
    ready.draft_ready = True
    run = rt._save(run, ready)
    rt._clarify(run, {})
    assert seen[-1] is False  # 재분석: 새 질문 없음


def test_draft_answers_are_not_used_for_scope_judgment():
    from app.orchestration.run_coordination import PMQuestion
    from app.orchestration.run_supervisor import scope_answers
    from schema.schemas import Answer
    qs = [PMQuestion(question_id="draft", item_ids=[], field="f", text="?", blocking=False),
          PMQuestion(question_id="must", item_ids=[], field="g", text="?", blocking=True)]
    answers = [Answer(answer_id=i, question_id=i, text="답", answered_by="pm", answered_at="t") for i in ("draft", "must", "other")]
    assert [a.question_id for a in scope_answers(answers, qs)] == ["must", "other"]

    # 영향 산정의 공수 조건·인력 등급 질문은 막는 질문이어도 범위 판단 답변으로 쓰지 않는다
    from app.agents.agent3.effort_questions import FIELD_PREFIX, RATE_GRADE_PREFIX
    qs += [PMQuestion(question_id="effort", item_ids=[], field=FIELD_PREFIX + "x", text="?", blocking=True),
           PMQuestion(question_id="grade", item_ids=[], field=RATE_GRADE_PREFIX + "be", text="?", blocking=True)]
    answers += [Answer(answer_id=i, question_id=i, text="답", answered_by="pm", answered_at="t") for i in ("effort", "grade")]
    assert [a.question_id for a in scope_answers(answers, qs)] == ["must", "other"]


@pytest.mark.parametrize("unknown", [False, True])
def test_material_estimation_question_survives_draft_and_answer_preserves_scope(setup, monkeypatch, unknown):
    from app.core.config import settings
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", True)
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    state, workers, _, draft = setup
    original = workers.agent3.run

    def estimate(inp):
        out = original(inp)
        if not inp.answers:
            out.questions.append(Question(question_id="material", case_id=inp.context.case_id, stage="agent3",
                item_ids=["CR-A-001-1"], field="effort_condition_source", text="어떤 데이터 형태로 제공되나요?",
                reason="조건에 따라 2~5 MD", target="client", blocking=True))
            out.gaps = []
        return out

    workers.agent3.run = estimate
    ids = ["CR-A-001-1"]
    decisions = ActionsOnlyLlm([
        {"action": "assess_scope", "args": {"item_ids": ids}, "reason": "범위 확인"},
        {"action": "link_quote", "args": {"quote_item_id": "CR-A-001-3", "item_ids": ids}, "reason": "견적 연결"},
        {"action": "estimate_impact", "args": {"item_ids": ids}, "reason": "산정"},
    ])
    rt = RunSupervisorRuntime(state, workers, decisions, draft)
    result = rt.run("run-1")
    assert result["status"] == "waiting_input"
    run = state.get_coordinated_run("run-1")
    assert len(run.coordination.questions) == 1 and run.coordination.questions[0].blocking
    a1, a2 = (run.state.agents[s].current_result_id for s in ("agent1", "agent2"))
    rt.answer(AnswerQuestion(run_id="run-1", expected_state_revision=run.state.state_revision, operation_id="material-answer",
        question_id=run.coordination.questions[0].question_id, answer="모름" if unknown else "JSON API 제공",
        disposition="unknown" if unknown else "provided", answered_by="pm"))
    if unknown:
        held = rt.step("run-1")
        assert held["status"] == "waiting" and "모름" in held["reason"]
        assert not draft.calls
        latest = state.get_coordinated_run("run-1")
        assert latest.coordination.question_hold.question_ids == [latest.coordination.questions[0].question_id]
        rt.answer(AnswerQuestion(run_id="run-1", expected_state_revision=latest.state.state_revision,
            operation_id="supplement", question_id=latest.coordination.questions[0].question_id,
            answer="JSON API 제공", disposition="provided", answered_by="pm", supplement=True))
        current = state.get_coordinated_run("run-1")
        assert current.coordination.hold_reason is None and current.coordination.question_hold is None
        assert len(current.coordination.answers) == 2
        assert [e.disposition for e in current.coordination.questions[0].answer_history] == ["unknown", "provided"]
    latest = state.get_state("run-1")
    assert not latest.agents["agent1"].stale and not latest.agents["agent2"].stale
    assert latest.agents["agent3"].stale
    resumed = RunSupervisorRuntime(state, workers, ActionsOnlyLlm([
        {"action": "estimate_impact", "args": {"item_ids": ids}, "reason": "답변 반영"},
        {"action": "draft_documents", "args": {"item_ids": ids + ["CR-A-001-3"], "kind": "negotiation_email"}, "reason": "초안"},
    ]), draft).run("run-1")
    assert resumed["status"] == "waiting_final_review"
    assert [state.get_state("run-1").agents[s].current_result_id for s in ("agent1", "agent2")] == [a1, a2]


def test_reworded_duplicate_from_another_agent_is_not_asked_again(setup):
    from app.orchestration.run_coordination import PMQuestion, SaveCoordination
    state = setup[0]
    run = state.get_coordinated_run("run-1")
    coord = run.coordination.model_copy(deep=True)
    coord.questions = [PMQuestion(question_id="old", item_ids=["CR-A-001-1"], field="reuse", text="기존 기능을 재사용할 수 있나요?",
                                  status="resolved", answer="가능", disposition="provided")]
    # Agent 2가 답변 후 다른 ID·필드로 같은 질문을 다시 낸 상황
    from app.orchestration.run_supervisor import _question_text_key
    assert _question_text_key("기존 기능을 재사용할 수 있나요 ?") == _question_text_key(coord.questions[0].text)


def test_old_answer_revision_is_rejected(setup):
    from app.orchestration.run_coordination import CoordinationState, PMQuestion, SaveCoordination
    state = setup[0]
    state.save_coordination(SaveCoordination(run_id="run-1", expected_state_revision=0, operation_id="question",
        state=CoordinationState(questions=[PMQuestion(question_id="q1", item_ids=["CR-A-001-1"], field="x", text="확인?")])))
    with pytest.raises(StateRevisionConflict):
        runtime(setup).answer(AnswerQuestion(run_id="run-1", expected_state_revision=0, operation_id="old",
            question_id="q1", answer="확인", answered_by="pm"))


def test_research_without_new_evidence_keeps_result_ids_then_asks_pm(setup):
    from app.agents.agent3.contracts import Agent3Need
    state, workers, _, draft = setup
    original = workers.agent3.run
    def missing_evidence(inp):
        output = original(inp)
        output.status = "NEEDS_INPUT"
        output.needs = [Agent3Need(kind="more_evidence", item_ids=["CR-A-001-1"], topic="사진 저장소 재사용 조건")]
        return output
    workers.agent3.run = missing_evidence
    decisions = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "범위 확인"},
        {"action": "link_quote", "args": {"quote_item_id": "CR-A-001-3", "item_ids": ["CR-A-001-1"]}, "reason": "견적 연결"},
        {"action": "estimate_impact", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "산정"},
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"], "focus": "사진 저장소 재사용 조건"}, "reason": "추가 조사"},
    ])
    args = state, workers, decisions, draft
    for _ in range(4):
        runtime(args).step("run-1")
    before = state.get_state("run-1")
    assert runtime(args).step("run-1")["action"] == "assess_scope"
    after = state.get_state("run-1")
    assert before.agents["agent2"].current_result_id == after.agents["agent2"].current_result_id
    assert before.agents["agent3"].current_result_id == after.agents["agent3"].current_result_id
    assert after.agents["agent2"].status == "COMPLETED"
    waiting = runtime(args).step("run-1")
    assert waiting["status"] == "waiting_input"
    assert "재사용" in waiting["run"].coordination.questions[0].text
    assert len(workers.agent2.calls) == 2 and len(workers.agent3.llm.calls) == 1


def test_duplicate_step_revision_does_not_execute_another_agent(setup):
    runtime(setup).step("run-1", expected_revision=0)
    with pytest.raises(StateRevisionConflict):
        runtime(setup).step("run-1", expected_revision=0)
    assert not setup[2].calls


def test_step_limit_stops_before_next_model_call(setup):
    from app.orchestration.run_coordination import SaveCoordination
    state = setup[0]
    run = state.get_coordinated_run("run-1")
    coord = run.coordination.model_copy(deep=True)
    coord.segment_steps = 12
    state.save_coordination(SaveCoordination(run_id="run-1", expected_state_revision=0,
        operation_id="cap", state=coord))
    assert runtime(setup).step("run-1")["status"] == "waiting"
    assert not setup[2].calls and not setup[1].agent3.llm.calls


@pytest.fixture
def api(setup):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.api import run_supervisor_routes as routes
    from app.orchestration.services import RunSupervisorServices
    app.dependency_overrides[routes.get_services] = lambda: RunSupervisorServices(setup[0], runtime(setup))
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.pop(routes.get_services, None)


def test_api_step_chain_and_no_execution_token_leak(api):
    headers = {"X-Actor-Member-Id": "member-1"}
    for _ in range(6):
        current = api.get("/api/v2/runs/run-1/supervisor", headers=headers).json()
        response = api.post("/api/v2/runs/run-1/supervisor/step", headers=headers,
            json={"expected_state_revision": current["state"]["state_revision"]})
        assert response.status_code == 200, response.text
        assert "execution_token" not in response.text and "executions" not in response.json()
    final = response.json()
    assert final["status"] == "waiting_final_review" and final["documents"]["email"]["body"]
    approved = api.post("/api/v2/runs/run-1/supervisor/final-review", headers=headers,
        json={"expected_state_revision": final["state"]["state_revision"], "operation_id": "pm-approve",
              "bundle": final["review_bundle"], "decision": "approve"})
    assert approved.status_code == 200 and approved.json()["status"] == "completed"


def test_api_view_includes_recorded_assumptions(api, setup):
    """총괄이 기록한 가정(묻지 않은 조건·문서로 채운 조건·모름 답변)을 화면 응답에 싣는다."""
    from app.orchestration.run_coordination import Assumption, SaveCoordination
    state = setup[0]
    coord = state.get_coordinated_run("run-1").coordination.model_copy(deep=True)
    coord.assumptions = [Assumption(slot="photo_order", stage="agent1", kind="unasked", text="업로드 순서대로 표시")]
    state.save_coordination(SaveCoordination(run_id="run-1", expected_state_revision=0, operation_id="assume", state=coord))
    body = api.get("/api/v2/runs/run-1/supervisor", headers={"X-Actor-Member-Id": "member-1"}).json()
    assert [(a["kind"], a["text"]) for a in body["assumptions"]] == [("unasked", "업로드 순서대로 표시")]


def test_api_requires_actor_and_rejects_actor_spoofing(api):
    assert api.get("/api/v2/runs/run-1/supervisor").status_code == 422
    response = api.post("/api/v2/runs/run-1/supervisor/answers", headers={"X-Actor-Member-Id": "member-1"},
        json={"expected_state_revision": 0, "operation_id": "answer", "question_id": "q1",
              "answer": "예", "answered_by": "other-member"})
    assert response.status_code == 422


def test_http_api_is_disabled_without_backend_contract_support(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.core.config import settings
    monkeypatch.setattr(settings, "backend_coordination_enabled", False)
    with TestClient(app) as client:
        result = client.get("/api/v2/runs/run-1/supervisor", headers={"X-Actor-Member-Id": "member-1"})
    assert result.status_code == 503 and "BACKEND_COORDINATION_ENABLED" in result.json()["message"]


def test_request_wide_agent1_question_is_not_dropped(setup):
    workers = setup[1]
    original = workers.agent1.run
    def global_question(inp):
        out = original(inp)
        out.questions = [Question(question_id="global", case_id=inp.context.case_id, stage="agent1",
            item_ids=[], field="request_context", text="어느 프로젝트 요청인가요?", reason="프로젝트 확인",
            target="pm", blocking=True)]
        out.status = "NEEDS_INPUT"
        return out
    workers.agent1.run = global_question
    runtime(setup).step("run-1")
    waiting = runtime(setup).step("run-1")
    assert waiting["status"] == "waiting_input"
    assert waiting["run"].coordination.questions[0].item_ids == []
    assert not setup[2].calls


def test_pm_answer_starts_new_segment_but_keeps_total_budget(setup):
    from app.orchestration.run_coordination import PMQuestion, SaveCoordination
    state = setup[0]
    run = state.get_coordinated_run("run-1")
    coord = run.coordination.model_copy(deep=True)
    coord.segment_steps, coord.segment_llm_calls, coord.llm_calls = 11, 30, 55
    coord.questions = [PMQuestion(question_id="q", field="reuse", text="재사용 여부?", item_ids=["CR-A-001-1"])]
    state.save_coordination(SaveCoordination(run_id="run-1", expected_state_revision=0, operation_id="question", state=coord))
    run = state.get_coordinated_run("run-1")
    runtime(setup).answer(AnswerQuestion(run_id="run-1", expected_state_revision=run.state.state_revision,
        operation_id="answer", question_id="q", answer="가능합니다", answered_by="pm"))
    saved = state.get_coordinated_run("run-1").coordination
    assert saved.llm_calls == 55 and saved.segment_llm_calls == 0 and saved.segment_steps == 0


def test_worker_failure_returns_safe_error_and_does_not_leave_running(api, setup):
    from app.agents.base import AgentFailure
    from schema.schemas import AgentError
    def failed(inp):
        raise AgentFailure(AgentError(code="MODEL_TIMEOUT", message="모델 연결 시간이 초과되었습니다", retryable=True))
    setup[1].agent1.run = failed
    result = api.post("/api/v2/runs/run-1/supervisor/step", headers={"X-Actor-Member-Id": "member-1"},
        json={"expected_state_revision": 0})
    assert result.status_code == 502 and result.json()["code"] == "MODEL_TIMEOUT"
    assert setup[0].get_state("run-1").agents["agent1"].status == "FAILED"
    assert setup[0].get_coordinated_run("run-1").executions == {}


def test_auto_execute_api_runs_until_final_review_without_continue_clicks(api):
    response = api.post("/api/v2/runs/run-1/supervisor/execute", headers={"X-Actor-Member-Id": "member-1"},
                        json={"expected_state_revision": 0})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "waiting_final_review"
    assert response.json()["documents"]["email"]["body"]


def test_auto_execution_stops_at_pm_question_without_agent3(setup):
    original = setup[1].agent2.run
    def scope_question(inp, focus=None):
        out = original(inp, focus=focus)
        out.questions = [Question(question_id="q", case_id=inp.context.case_id, stage="agent2", item_ids=["CR-A-001-1"],
            field="reuse", text="기존 기능 재사용 가능 여부를 확인해 주세요", reason="담당자 확인", target="pm", blocking=False)]
        return out
    setup[1].agent2.run = scope_question
    result = runtime(setup).run("run-1", expected_revision=0)
    assert result["status"] == "waiting_input"
    assert [e["action"] for e in result["events"]] == ["analyze_request", "assess_scope"]
    assert not setup[1].agent3.llm.calls


def test_pm_answer_after_impact_researches_reestimates_and_drafts_same_run(setup):
    from app.agents.agent3.contracts import Agent3Need
    state, workers, decisions, draft = setup
    original = workers.agent3.run
    inputs = []
    def need_once(inp):
        inputs.append(inp.model_copy(deep=True))
        out = original(inp)
        if len(inputs) == 1:
            out.status = "NEEDS_INPUT"
            out.needs = [Agent3Need(kind="client_input", item_ids=["CR-A-001-1"], topic="사진 업로드 재사용 가능 여부")]
        return out
    workers.agent3.run = need_once
    first = runtime(setup).run("run-1", expected_revision=0)
    assert first["status"] == "waiting_input"
    waiting = first["run"]
    qid = waiting.coordination.questions[0].question_id
    runtime(setup).answer(AnswerQuestion(run_id="run-1", expected_state_revision=waiting.state.state_revision,
        operation_id="reuse-answer", question_id=qid, answer="기존 사진 업로드를 재사용할 수 있습니다", answered_by="pm"))
    followup = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "답변을 근거 검토에 반영"},
        {"action": "estimate_impact", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "가정 갱신"},
        {"action": "draft_documents", "args": {"item_ids": ["CR-A-001-1", "CR-A-001-3"], "kind": "negotiation_email"}, "reason": "초안"},
    ])
    resumed = RunSupervisorRuntime(state, workers, followup, draft).run("run-1")
    assert resumed["status"] == "waiting_final_review"
    assert len(inputs) == 2 and inputs[-1].answers[0].question_id == qid
    assert resumed["run"].state.run_id == "run-1"
    assert resumed["run"].state.agents["agent3"].result_revision == 3  # initial impact, re-estimate, documents
    assert len(workers.agent2.calls) == 2 and len(draft.calls) == 1


def test_partial_reestimate_falls_back_to_full_estimate_when_shared_inputs_changed(setup, monkeypatch):
    """재분석에서 총괄이 일부 항목만 다시 산정하라고 골라도, 답변처럼 요청 전체 입력이 바뀌었으면 실패하지 않고 전체를 다시 산정한다."""
    from app.agents.agent3.contracts import Agent3Need
    from app.agents.agent3.orchestration import Agent3Orchestration, FullReestimationRequired
    state, workers, decisions, draft = setup
    original = workers.agent3.run
    inputs = []
    def need_once(inp):
        inputs.append(inp.model_copy(deep=True))
        out = original(inp)
        if len(inputs) == 1:
            out.status = "NEEDS_INPUT"
            out.needs = [Agent3Need(kind="client_input", item_ids=["CR-A-001-1"], topic="사진 업로드 재사용 가능 여부")]
        return out
    workers.agent3.run = need_once
    waiting = runtime(setup).run("run-1", expected_revision=0)["run"]
    qid = waiting.coordination.questions[0].question_id
    runtime(setup).answer(AnswerQuestion(run_id="run-1", expected_state_revision=waiting.state.state_revision,
        operation_id="reuse-answer", question_id=qid, answer="재사용할 수 있습니다", answered_by="pm"))
    calls = []
    def refuse_partial(self, *args, **kwargs):
        calls.append(1)
        raise FullReestimationRequired("global or other-item changes require reestimating all items")
    monkeypatch.setattr(Agent3Orchestration, "reestimate", refuse_partial)
    followup = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "답변 반영"},
        {"action": "estimate_impact", "args": {"item_ids": ["CR-A-001-3"]}, "reason": "일부만 재산정"},
        {"action": "draft_documents", "args": {"item_ids": ["CR-A-001-1", "CR-A-001-3"], "kind": "negotiation_email"}, "reason": "초안"},
    ])
    resumed = RunSupervisorRuntime(state, workers, followup, draft).run("run-1")
    assert resumed["status"] == "waiting_final_review", resumed.get("reason")
    assert calls, "일부 재산정 경로를 지나야 한다"
    assert len(inputs) == 2 and inputs[-1].answers[0].question_id == qid  # 전체 항목으로 다시 산정했다


def test_optional_agent3_suggestion_does_not_restart_pm_round(setup):
    original = setup[1].agent3.run
    def with_suggestion(inp):
        out = original(inp)
        out.questions.append(Question(question_id="optional", case_id=inp.context.case_id, stage="agent3",
            item_ids=["CR-A-001-1"], text="평균 별점도 필요할 수 있습니다", field="extra_display", target="pm",
            reason="추가 제안", blocking=False))
        return out
    setup[1].agent3.run = with_suggestion
    result = runtime(setup).run("run-1")
    assert result["status"] == "waiting_final_review"
    assert result["run"].coordination.questions == []
    assert len(setup[1].agent3.llm.calls) == 1


def test_backend_pm_edit_snapshot_regenerates_documents_without_estimation_call(setup):
    from app.orchestration.run_state import RecordEditRequest
    from app.tools.calc_cost import calc_cost
    state, workers, decisions, draft = setup
    for _ in range(6):
        runtime(setup).step("run-1")
    before = state.get_coordinated_run("run-1")
    old_id = before.state.agents["agent3"].current_result_id
    raw = copy.deepcopy(state.get_result("run-1", old_id).result_payload)
    estimate = raw["estimates"][0]
    estimate["lines"][0]["md"] += 0.5
    estimate["totals"] = calc_cost(estimate["lines"], raw["source"]["rate_card_id"])
    from app.tools.calc_pricing import calc_pricing
    raw["pricing"] = calc_pricing(
        [{"key":f"E1L{i+1}", "role":l["role"], "md":l["md"]} for i,l in enumerate(estimate["lines"])],
        raw["source"]["rate_card_id"], project_id=raw["context"]["project_id"], as_of=raw["context"]["baseline_as_of"])["pricing"]
    raw["meta"]["result_id"] = "pm-result"
    raw["source"]["pm_edit_id"] = "pm-result"
    raw["documents"] = {}
    raw["draft"] = None
    state.record_edit(RecordEditRequest(run_id="run-1", agent_type="agent3", target_result_id=old_id,
        new_result_id="pm-result", operation_id="pm-change", expected_state_revision=before.state.state_revision,
        edited_by="pm", edited_payload=raw, reason="공수 수정"))
    worker_calls = len(workers.agent3.llm.calls)
    selector = FakeLlm([{"action": "draft_documents", "args": {"item_ids": ["CR-A-001-1", "CR-A-001-3"],
        "kind": "negotiation_email"}, "reason": "PM 수정본 문서 재생성"}])
    rt = RunSupervisorRuntime(state, workers, selector, draft)
    assert rt.step("run-1")["action"] == "draft_documents"
    assert rt.step("run-1")["status"] == "waiting_final_review"
    after = state.get_coordinated_run("run-1")
    out = state.get_result("run-1", after.state.agents["agent3"].current_result_id).result_payload
    assert len(workers.agent3.llm.calls) == worker_calls
    assert out["estimates"][0]["lines"][0]["md"] == estimate["lines"][0]["md"]
    assert out["source"]["pm_edit_id"] == "pm-result"
    assert out["documents"]["email"]["body"]
    assert out["documents"]["agreement"]["body"]
    assert f'{estimate["totals"]["price"]:,}' in out["documents"]["agreement"]["body"]
    assert after.review_bundle.document_fingerprint != before.review_bundle.document_fingerprint


def test_final_review_waits_for_calculation_confirmation_without_retrying(setup, monkeypatch):
    from types import SimpleNamespace

    from app.orchestration.http_run_state import RunCalculationConfirmationRequired
    from app.orchestration.run_coordination import ResumeRun
    from app.worker.jobs import orchestration_job
    from test_worker import FakeSqs, Q, _msg, _worker

    state, _, _, _ = setup
    for _ in range(5):
        runtime(setup).step("run-1")
    attempts = []
    request_final_review = state.request_final_review

    def reject(request):
        attempts.append(request)
        raise RunCalculationConfirmationRequired("별도 항목의 원가를 입력해 주세요.", run_id="run-1")

    monkeypatch.setattr(state, "request_final_review", reject)
    rt = runtime(setup)

    def services(_actor):
        yield SimpleNamespace(runtime=rt)

    monkeypatch.setattr("app.orchestration.services.build_run_supervisor_services", services)
    sqs = FakeSqs()
    worker = _worker(sqs, orchestration_job)
    payload = {"runId": "run-1", "actorMemberId": "pm", "operationId": "first"}
    worker.handle(Q, _msg(payload))

    persisted = state.get_coordinated_run("run-1")
    assert persisted.coordination.draft_ready is True
    assert "별도 항목의 원가" in persisted.coordination.hold_reason
    worker.handle(Q, _msg({**payload, "operationId": "already-queued"}, receipt="r2"))
    assert sqs.deleted == ["r1", "r2"]
    assert len(attempts) == 1

    monkeypatch.setattr(state, "request_final_review", request_final_review)
    state.resume_run(ResumeRun(run_id="run-1", resumed_by="pm", operation_id="resume",
                              expected_state_revision=persisted.state.state_revision))
    assert rt.run("run-1")["status"] == "waiting_final_review"


@pytest.mark.parametrize("failure", ["missing", "policy", "amount", "unconfirmed"])
def test_integrated_final_review_rechecks_calculation_snapshot(setup, monkeypatch, failure):
    from app.kb import loader
    from app.core.config import settings
    from app.orchestration.run_state import InvalidStateTransition
    state, _, _, _ = setup
    for _ in range(6): runtime(setup).step("run-1")
    run = state.get_coordinated_run("run-1")
    payload = state._get("run-1").results[run.state.agents["agent3"].current_result_id].result_payload
    if failure == "missing": payload["pricing"] = None
    elif failure == "amount": payload["pricing"]["total_with_vat"] += 1
    elif failure == "unconfirmed": monkeypatch.setattr(settings, "calc_require_confirmed_policy", True)
    else:
        policy = copy.deepcopy(loader.calc_policy()); policy["vat"]["ratio"] = "0.20"
        monkeypatch.setattr(loader, "calc_policy", lambda: policy)
    req = FinalReviewDecision(run_id="run-1", operation_id="blocked-calc", expected_state_revision=run.state.state_revision,
        bundle=run.review_bundle, reviewed_by="pm", decision="approve")
    with pytest.raises(InvalidStateTransition): runtime(setup).review(req)
    # Direct persistence API cannot bypass the runtime guard either.
    with pytest.raises(InvalidStateTransition): state.final_review(req)
    assert state.get_state("run-1").status != "COMPLETED"


def test_supervisor_uses_same_agent1_as_direct_call(setup):
    """Agent 1은 개별 호출과 오케스트레이션에서 같은 인스턴스·같은 시스템 프롬프트로 실행된다."""
    from app.agents.agent1.agent import LlmAgent1
    from app.agents.agent1.prompts import SYSTEM
    from app.agents.base import AgentFailure
    state, workers, decisions, draft = setup
    llm = FakeLlm([])
    agent1 = LlmAgent1(llm)
    rt = RunSupervisorRuntime(state, AgentSet(agent1, workers.agent2, workers.agent3), decisions, draft)
    assert rt.agents.agent1 is agent1
    inp = state.get_inputs("run-1").agent1_input
    with pytest.raises(AgentFailure):
        rt._analyze(inp)                                  # 빈 FakeLlm — 호출된 프롬프트만 확인한다
    assert llm.calls[0]["system"] == SYSTEM


def test_expired_execution_lease_is_not_treated_as_running():
    """앞선 실행이 비정상 종료해 점유 기한이 지나면 진행 중으로 보지 않는다 (다음 이어 실행이 회수)."""
    from datetime import datetime, timedelta, timezone
    from app.orchestration.run_coordination import ExecutionLease
    from app.orchestration.run_supervisor import active_executions
    now = datetime.now(timezone.utc)
    leases = {"agent3": ExecutionLease(token="old", expires_at=now - timedelta(minutes=5), upstream_result_ids=[]),
              "agent2": ExecutionLease(token="new", expires_at=now + timedelta(minutes=5), upstream_result_ids=[])}
    assert list(active_executions(leases)) == ["agent2"]
    assert active_executions({}) == {}


def test_draft_without_amounts_holds_with_next_step_instead_of_failing(setup, monkeypatch):
    """초안 모드에서 금액을 계산하지 못하면 실행 오류로 멈추지 않고, PM이 할 일(답변·재분석)을 알려 주며 보류한다."""
    from app.core.config import settings
    from app.orchestration import run_supervisor as rs
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    def no_amount(_output):
        raise rs.InvalidStateTransition("계산식 v1 금액이 없습니다.")
    monkeypatch.setattr(rs.RunSupervisorRuntime, "_validate_review_pricing", staticmethod(no_amount))
    outcome = None
    for _ in range(8):
        outcome = runtime(setup).step("run-1")
        if outcome["status"] != "ready":
            break
    assert outcome["status"] == "waiting" and "AI 재분석" in outcome["reason"]
    assert outcome["run"].coordination.draft_ready  # 금액 미산정 보류도 1차 초안 완료로 본다


def test_pm_judgments_override_ai_scope_labels_for_impact_input():
    """AI 재분석: PM이 확정한 항목 판단을 AI 범위 판단보다 우선해 영향 산정에 쓴다 (범위 판단은 다시 하지 않음)."""
    from app.agents.fixture import load_chain
    from app.orchestration.run_supervisor import with_pm_judgments
    from schema.schemas import Agent2Output
    a2 = Agent2Output.model_validate(load_chain()["CR-A-001"]["agent2_gold"])
    item, original = a2.assessments[0].item_id, a2.assessments[0].label
    target = "in_scope" if original != "in_scope" else "out_of_scope"
    out = with_pm_judgments(a2, {item: target})
    assert out.assessments[0].label == target and "담당자가" in out.assessments[0].rationale
    assert a2.assessments[0].label == original  # 원본 결과는 바꾸지 않는다
    assert with_pm_judgments(a2, {}) is a2


def test_pm_unclear_judgment_keeps_impact_input_valid():
    """PM이 '판단 보류(unclear)'로 확정해도 영향 산정 입력이 검증을 통과해야 한다 (#140).

    AI가 범위를 확정해 missing_info·질문이 없던 항목을 unclear로 덮어쓰면
    'unclear는 missing_info 또는 질문 필요' 검증에 걸려 실행이 오류로 끝났다.
    """
    from app.agents.fixture import load_chain
    from app.orchestration.run_supervisor import with_pm_judgments
    from schema.schemas import Agent2Output
    a2 = Agent2Output.model_validate(load_chain()["CR-A-001"]["agent2_gold"])
    asked = {i for q in a2.questions for i in q.item_ids}
    target = next(a for a in a2.assessments if a.label != "unclear" and a.item_id not in asked)
    target.missing_info = []
    out = with_pm_judgments(a2, {target.item_id: "unclear"})
    changed = next(a for a in out.assessments if a.item_id == target.item_id)
    assert changed.label == "unclear" and changed.missing_info
    Agent2Output.model_validate(out.model_dump())


@pytest.mark.parametrize("question_status", ["open", "answered"])
def test_pm_confirmed_item_is_estimated_despite_unresolved_split_question(question_status):
    """PM이 범위를 확정한 항목은 Agent 2의 항목 분리 질문이 남아 있어도 영향 산정 대상이 된다 (#140).

    dev CR-03: R1이 unclear + item_split 질문으로 남은 상태에서 PM이 '범위 밖'으로 확정했지만
    산정 대상이 0건이라 합의서 초안까지 가지 못했다.
    """
    import copy
    from app.agents.fixture import load_chain
    from app.agents.agent3.contracts import ProvisionalAgent3Input
    from app.orchestration.preflight import provisional_selection
    from app.orchestration.run_supervisor import with_pm_judgments
    from schema.schemas import Agent2Output
    chain = load_chain()["CR-A-001"]
    data = copy.deepcopy(chain["agent2_gold"])
    item = data["assessments"][0]["item_id"]
    data["assessments"][0].update(label="unclear", missing_info=["항목 분리 필요"])
    data["questions"] = [{"question_id": f"{item}-A2Q-split", "case_id": data["context"]["case_id"], "stage": "agent2",
                          "item_ids": [item], "target": "pm", "field": "item_split", "text": "항목을 나눌까요?",
                          "reason": "포함·제외 기능이 섞여 있음", "blocking": True, "status": question_status}]
    if question_status == "open":
        data["status"] = "NEEDS_INPUT"
    a2 = Agent2Output.model_validate(data)
    base = {**chain["agent3_input"], "pm_review": None, "answers": [], "target_item_ids": [item]}

    def selected(scope):
        allowed, _ = provisional_selection(ProvisionalAgent3Input.model_validate({**base, "a2_result": scope.model_dump()}))
        return allowed

    assert selected(a2) == []  # PM 확정 전에는 질문이 산정을 막는다
    effective = with_pm_judgments(a2, {item: "out_of_scope"})
    Agent2Output.model_validate(effective.model_dump())
    assert selected(effective) == [item]
    assert a2.questions[0].status == question_status  # 원본 결과는 바꾸지 않는다


def test_pm_judgments_are_recorded_in_impact_source_so_document_step_reuses_estimate(setup):
    """PM 판단으로 산정한 결과를 문서 작성 단계가 다시 쓸 때, 같은 판단으로 입력을 재구성해야 충돌하지 않는다."""
    from app.orchestration.run_coordination import SaveCoordination
    state = setup[0]
    run = state.get_coordinated_run("run-1")
    coord = run.coordination.model_copy(deep=True)
    coord.pm_judgments = {"CR-A-001-1": "out_of_scope"}
    state.save_coordination(SaveCoordination(run_id="run-1", expected_state_revision=run.state.state_revision,
                                             operation_id="pm", state=coord))
    outcome = None
    for _ in range(8):
        outcome = runtime(setup).step("run-1")
        if outcome["status"] != "ready":
            break
    assert outcome["status"] == "waiting_final_review"
    from app.orchestration.run_agent3_payload import Agent3RunOutput
    a3 = state.get_result("run-1", outcome["run"].state.agents["agent3"].current_result_id).result_payload
    assert Agent3RunOutput.model_validate(a3).source.pm_judgments == {"CR-A-001-1": "out_of_scope"}


def test_failed_run_stops_before_calling_model(setup):
    state, workers, decisions, _ = setup
    def fail(_):
        raise RuntimeError("unavailable")
    workers.agent1.run = fail
    with pytest.raises(RuntimeError):
        runtime(setup).step("run-1")
    revision = state.get_state("run-1").state_revision
    result = runtime(setup).step("run-1")
    assert result["status"] == "error"
    assert state.get_state("run-1").state_revision == revision
    assert not decisions.calls


def test_supervisor_summary_distinguishes_pm_confirmed_and_unconfirmed_items(setup):
    import json
    from app.orchestration.run_coordination import SaveCoordination
    state, workers, decisions, _ = setup
    run = state.get_coordinated_run("run-1")
    coord = run.coordination.model_copy(deep=True)
    coord.pm_judgments = {"CR-A-001-1": "out_of_scope"}
    state.save_coordination(SaveCoordination(run_id="run-1", expected_state_revision=run.state.state_revision,
                                             operation_id="pm", state=coord))
    for _ in range(3):
        runtime(setup).step("run-1")
    link_prompt = json.loads(decisions.calls[1]["user"])
    assert link_prompt["state"]["pm_judgments"] == {"CR-A-001-1": "out_of_scope"}
    assert link_prompt["state"]["unconfirmed_scope_item_ids"] == []
    assert link_prompt["state"]["scope"]["assessments"][0]["label"] == "out_of_scope"
    assert "담당자가" in link_prompt["state"]["scope"]["assessments"][0]["rationale"]


def test_supervisor_falls_back_to_estimate_impact_when_only_estimate_remains(setup):
    state, workers, _, draft = setup
    ids = ["CR-A-001-1"]
    bad_decisions = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": ids}, "reason": "범위 확인"},
        {"action": "link_quote", "args": {"quote_item_id": "CR-A-001-3", "item_ids": ids}, "reason": "견적 연결"},
        {"action": "hold", "args": {}, "reason": "No further actions can be taken automatically."},
        {"action": "hold", "args": {}, "reason": "No further actions can be taken automatically."},
        {"action": "draft_documents", "args": {"item_ids": ids + ["CR-A-001-3"], "kind": "negotiation_email"}, "reason": "초안"},
    ])
    rt = RunSupervisorRuntime(state, workers, bad_decisions, draft)
    outcomes = [rt.step("run-1") for _ in range(6)]
    assert outcomes[3]["action"] == "estimate_impact"
    assert outcomes[4]["action"] == "draft_documents"
    assert outcomes[5]["status"] == "waiting_final_review"


def test_cr50_isolated_flow_contradiction_pm_judgment_and_estimate(a3_payload, monkeypatch):
    """CR-50 격리 재현: 근거 모순 보류 → PM 확정 → hold 거부 후 link_quote/estimate_impact → 재시도 판단 유지."""
    import app.agents.agent2.guards as guards_mod
    from app.orchestration.run_coordination import SaveCoordination
    from schema.schemas import Agent2Output, Assessment, Context, Evidence, Item, Span

    ctx = Context(
        project_id="4c4566be-e401-49c5-ada3-1ff477f59628",
        case_id="1cc2777a-960b-4eba-bada-0f46f5529f4b",
        baseline_id="d20d557d-143b-4f43-af2d-66c8b539c9d2",
        baseline_as_of="2026-07-13",
    )
    r1_id = "1cc2777a-960b-4eba-bada-0f46f5529f4b-1"
    r2_id = "1cc2777a-960b-4eba-bada-0f46f5529f4b-2"
    inp = Agent1Input(
        context=ctx,
        received_at="2026-07-13T01:28:00Z",
        sender_role="CLIENT",
        message_text="TripBranch 챗봇에 부산 지역 관광지 추천 기능을 추가하고 견적을 요청합니다.",
    )
    r1 = Item(
        item_id=r1_id, case_id=ctx.case_id, display_no="R1", item_type="function",
        intent="change_request", text="TripBranch 챗봇 부산 관광지 추천 기능 추가",
        spans=[Span(start=0, end=20, text="부산 지역 관광지 추천 기능을 추가")],
    )
    r2 = Item(
        item_id=r2_id, case_id=ctx.case_id, display_no="R2", item_type="question",
        intent="estimate_request", text="견적 요청",
        spans=[Span(start=21, end=30, text="견적을 요청합니다")],
    )

    class Cr50Agent1:
        def run(self, request):
            from schema.schemas import Agent1Output
            return Agent1Output(context=request.context, status="READY", items=[r1, r2])

    monkeypatch.setattr(guards_mod, "baselines", lambda: {ctx.baseline_id: {"document_ids": ["DOC-B1"]}})
    monkeypatch.setattr(guards_mod, "documents", lambda: {"DOC-B1": {"project_id": ctx.project_id, "doc_type": "functional_spec", "version": "DOC-B1"}})
    monkeypatch.setattr(guards_mod, "verify_quote", lambda q, d, s: {"verified": True})
    monkeypatch.setattr("app.orchestration.preflight.baselines", lambda: {
        ctx.baseline_id: {"document_ids": ["DOC-B1"], "project_id": ctx.project_id, "as_of": ctx.baseline_as_of}
    })
    monkeypatch.setattr("app.orchestration.preflight.documents", lambda: {
        "DOC-B1": {"project_id": ctx.project_id, "doc_type": "functional_spec", "version": "DOC-B1"}
    })
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_a, **_kw: None)
    monkeypatch.setattr("app.agents.agent3.agent.effort_questions", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        "app.agents.agent3.guards.calc_cost",
        lambda lines, rate_card_id, **_kw: {
            "md": sum(l["md"] for l in lines),
            "md_by_role": {l["role"]: l["md"] for l in lines},
            "price": 1500000,
            "cost": 1000000,
            "margin": 0.33,
            "rate_card_id": rate_card_id,
        },
    )
    monkeypatch.setattr("app.core.config.settings.supervisor_draft_mode", True)

    class Cr50Agent2:
        def run(self, a2_inp, focus=None):
            raw = Agent2Output(
                context=a2_inp.context,
                status="READY_FOR_REVIEW",
                assessments=[
                    Assessment(
                        item_id=r1_id,
                        label="in_scope",
                        evidence=[
                            Evidence(
                                doc_id="DOC-B1", doc_version="DOC-B1", section_id="B1-00035",
                                quote="| AT-03-3 | 부산역을 탐색 중심으로 입력 | 지원 지역 안내를 제공한다. 부산역 주변 후보를 구성하지 않는다. |",
                                role="basis", match_type="direct", verified=False,
                            )
                        ],
                        rationale="기능명세서에 부산 언급이 있어 포함됩니다.",
                        evidence_level="strong",
                    )
                ],
            )
            return guards_mod.apply_guards(raw)

    state = FakeCoordinatedRunStateClient()
    state.create_run("cr50-run", RunInputs(agent1_input=inp, rate_card_id="RC-SYNTH-2026H2-v1"))
    workers = AgentSet(Cr50Agent1(), Cr50Agent2(), LlmAgent3(FakeLlm([copy.deepcopy(a3_payload)] * 4)))
    decisions = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": [r1_id]}, "reason": "범위 검토"},
        # R2 link_quote가 남아있는데 hold를 시도하면 거부되고 재시도에서 link_quote 선택
        {"action": "hold", "args": {}, "reason": "No further actions can be taken automatically."},
        {"action": "link_quote", "args": {"quote_item_id": r2_id, "item_ids": [r1_id]}, "reason": "견적 대상 연결"},
        {"action": "estimate_impact", "args": {"item_ids": [r1_id]}, "reason": "영향 산정"},
        {"action": "draft_documents", "args": {"item_ids": [r1_id, r2_id], "kind": "negotiation_email"}, "reason": "초안 작성"},
    ])
    draft = FakeLlm([copy.deepcopy(FAKE_EMAIL)] * 2)
    rt = RunSupervisorRuntime(state, workers, decisions, draft)

    assert rt.step("cr50-run")["action"] == "analyze_request"
    assert rt.step("cr50-run")["action"] == "assess_scope"

    # 1) Agent 2 모순 가드 확인: in_scope + "구성하지 않는다" -> unclear + 확인 사유
    a2_saved = state.get_result("cr50-run", state.get_state("cr50-run").agents["agent2"].current_result_id).result_payload
    assert a2_saved["assessments"][0]["label"] == "unclear"
    assert any("구성하지 않는다" in m for m in a2_saved["assessments"][0]["missing_info"])

    # 2) 담당자 확정(out_of_scope) 저장 (미확정 scope_missing 질문 해소 포함)
    run = state.get_coordinated_run("cr50-run")
    coord = run.coordination.model_copy(deep=True)
    coord.pm_judgments = {r1_id: "out_of_scope"}
    coord.questions = [q for q in coord.questions if q.field != "scope_missing"]
    state.save_coordination(SaveCoordination(
        run_id="cr50-run", expected_state_revision=run.state.state_revision,
        operation_id="pm-confirm", state=coord,
    ))
    if state.get_state("cr50-run").status == "WAITING_INPUT":
        s = state.get_state("cr50-run")
        s.status = "RUNNING"

    # 3) hold 거부 → link_quote → estimate_impact → PM 판단 보존 및 산정 결과 확인
    assert rt.step("cr50-run")["action"] == "link_quote"
    est_step = rt.step("cr50-run")
    assert est_step["action"] == "estimate_impact"
    a3_saved = state.get_result("cr50-run", est_step["run"].state.agents["agent3"].current_result_id).result_payload
    assert a3_saved["source"]["pm_judgments"] == {r1_id: "out_of_scope"}
    assert len(a3_saved["estimates"]) == 1


def test_only_latest_supplemented_answer_is_sent_to_agents():
    from app.orchestration.run_supervisor import answers_with_questions
    from app.orchestration.run_coordination import PMQuestion
    from schema.schemas import Answer
    question = PMQuestion(question_id="q", field="effort_condition_source", text="제공 형태는?", stage="agent3",
                          status="resolved", answer="JSON API", disposition="provided")
    answers = [Answer(answer_id="old", question_id="q", text="모름", answered_by="pm", answered_at="old"),
               Answer(answer_id="new", question_id="q", text="JSON API", answered_by="pm", answered_at="new")]
    actual = answers_with_questions(answers, [question])
    assert len(actual) == 1 and actual[0].answer_id == "new"
    assert "JSON API" in actual[0].text and "모름" not in actual[0].text


def test_parallel_item_reviews_reserve_model_calls_without_revision_conflict(setup):
    """#109: Agent 2가 항목을 병렬로 검토할 때 모델 호출 예약이 같은 revision으로 겹쳐 실패하지 않는다."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    state = setup[0]
    read = state.get_state

    def racing_read(run_id):                         # 읽은 뒤 잠깐 멈춰 다른 스레드도 같은 revision을 읽게 만든다
        snapshot = read(run_id)
        time.sleep(0.03)
        return snapshot
    state.get_state = racing_read
    reserve = runtime(setup)._llm_attempt_reserver("run-1")
    before = state.get_coordinated_run("run-1").coordination.llm_calls

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [f.result() for f in [pool.submit(reserve) for _ in range(4)]]

    assert len(results) == 4
    assert state.get_coordinated_run("run-1").coordination.llm_calls == before + 4


def test_unestimated_client_input_reanalysis_with_approved_workbook_avoids_workflow_conflict(monkeypatch):
    """f650072c 재현: 승인 통합시트가 있어도 client_input 미산정 NEEDS_INPUT의 draft_documents·재분석이 WorkflowConflict로 실패하지 않는다."""
    from unittest.mock import Mock
    import app.agents.agent2.guards as guards_mod
    import app.tools.impact_workbook as impact_workbook_mod
    from app.core.config import settings
    from app.orchestration.run_coordination import SaveCoordination
    from schema.schemas import Agent1Output, Agent2Output, Assessment, Context, Evidence, Item, Span

    ctx = Context(
        project_id="4c4566be-e401-49c5-ada3-1ff477f59628",
        case_id="c795a34d-f0b9-4e11-b867-5f199f2b14f4",
        baseline_id="d20d557d-143b-4f43-af2d-66c8b539c9d2",
        baseline_as_of="2026-07-13",
    )
    monkeypatch.setattr(guards_mod, "baselines", lambda: {ctx.baseline_id: {"document_ids": ["DOC-B1"]}})
    monkeypatch.setattr(guards_mod, "documents", lambda: {"DOC-B1": {"project_id": ctx.project_id, "doc_type": "functional_spec", "version": "DOC-B1"}})
    monkeypatch.setattr(guards_mod, "verify_quote", lambda q, d, s: {"verified": True})
    r1_id = f"{ctx.case_id}-1"
    r2_id = f"{ctx.case_id}-2"
    inp = Agent1Input(
        context=ctx,
        received_at="2026-07-13T01:28:00Z",
        sender_role="CLIENT",
        message_text="결제 수단 확장 가능 여부 확인과 변경 시 견적 요청드립니다.",
    )
    r1 = Item(
        item_id=r1_id, case_id=ctx.case_id, display_no="R1", item_type="function",
        intent="change_request", text="결제 수단 확장", spans=[Span(start=0, end=10, text="결제 수단 확장")],
    )
    r2 = Item(
        item_id=r2_id, case_id=ctx.case_id, display_no="R2", item_type="question",
        intent="estimate_request", text="변경 시 견적 요청", spans=[Span(start=11, end=20, text="견적 요청")],
    )

    class ReproAgent1:
        def run(self, request):
            return Agent1Output(context=request.context, status="READY", items=[r1, r2])

    class ReproAgent2:
        def run(self, a2_inp, focus=None):
            return Agent2Output(
                context=a2_inp.context,
                status="NEEDS_INPUT",
                assessments=[
                    Assessment(
                        item_id=r1_id,
                        label="unclear",
                        evidence=[
                            Evidence(
                                doc_id="DOC-B1",
                                doc_version="DOC-B1",
                                section_id="B1-0001",
                                quote="초기 계약은 기본 카드 결제만 지원한다.",
                                role="basis",
                                match_type="direct",
                                verified=True,
                            )
                        ],
                        rationale="요청 범위에 포함될지 고객 확인이 필요합니다.",
                        evidence_level="medium",
                        missing_info=["구체적인 결제 수단 범위 확인 필요"],
                    )
                ],
                questions=[
                    Question(
                        question_id=f"{r1_id}-A2Q-01a3d2e980",
                        case_id=a2_inp.context.case_id,
                        stage="agent2",
                        item_ids=[r1_id],
                        field="scope_missing",
                        text="추가하려는 구체적인 결제 수단과 연동 방식을 알려주세요.",
                        reason="요청 범위에 포함될지 고객 확인 필요",
                        target="client",
                        blocking=True,
                    )
                ],
            )

    approved_source = {
        "documentVersionId": "1036674b-edd9-4210-8911-273f510694dc",
        "sha256": "080b72cc2f8e462fc12ef1fa26e3aa690715dcbb2edc6cb79638f7b829c15c02",
    }
    source_mock = Mock(return_value=approved_source)
    monkeypatch.setattr(impact_workbook_mod, "current_source", source_mock)
    monkeypatch.setattr(impact_workbook_mod, "load_workbook", lambda _pid, **_kw: {
        "source": approved_source,
        "data": {"tasks": [], "people": [], "milestones": []},
    })
    monkeypatch.setattr("app.agents.agent3.agent.effort_questions", lambda *_a, **_kw: [])
    monkeypatch.setattr("app.orchestration.preflight.baselines", lambda: {
        ctx.baseline_id: {"document_ids": ["DOC-B1"], "project_id": ctx.project_id, "as_of": ctx.baseline_as_of}
    })
    monkeypatch.setattr("app.orchestration.preflight.documents", lambda: {
        "DOC-B1": {"project_id": ctx.project_id, "doc_type": "functional_spec", "version": "DOC-B1"}
    })
    monkeypatch.setattr("app.orchestration.clarifier.Clarifier._plan_searches", lambda *_a, **_kw: {})
    monkeypatch.setattr("app.orchestration.clarifier.Clarifier._write", lambda *_a, **_kw: {})
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", True)
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    monkeypatch.setattr(settings, "calculation_mode", "fixture")

    estimated_payload = {
        "estimates": [
            {
                "item_numbers": [1],
                "lines": [
                    {
                        "assumption": "기존 PG 모듈 외 신규 연동",
                        "item_numbers": [1],
                        "md": 1.5,
                        "role": "BE",
                        "rule_id": "general_be_small",
                        "task": "신규 결제 연동 API",
                    }
                ],
                "status": "draft",
            }
        ],
        "questions": [],
    }

    state = FakeCoordinatedRunStateClient()
    state.create_run("f650072c-run", RunInputs(agent1_input=inp, rate_card_id="RC-SYNTH-2026H2-v1"))
    workers = AgentSet(ReproAgent1(), ReproAgent2(), LlmAgent3(FakeLlm([estimated_payload] * 4)))
    decisions = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": [r1_id]}, "reason": "범위 확인"},
        {"action": "link_quote", "args": {"quote_item_id": r2_id, "item_ids": [r1_id]}, "reason": "견적 연결"},
        {"action": "estimate_impact", "args": {"item_ids": [r1_id]}, "reason": "영향 산정"},
        {"action": "draft_documents", "args": {"item_ids": [r1_id, r2_id], "kind": "scope_response"}, "reason": "초안 작성"},
        # 재분석 1회차(판단 변경 전): 다시 산정·초안 작성해도 WorkflowConflict 없이 대기
        {"action": "estimate_impact", "args": {"item_ids": [r1_id]}, "reason": "재분석 영향 산정"},
        {"action": "draft_documents", "args": {"item_ids": [r1_id, r2_id], "kind": "scope_response"}, "reason": "재분석 초안 작성"},
        # 재분석 2회차(고객/PM 답변 + PM 범위 확정 후): 통합시트 소비 산정 → 최종 검토 전환
        {"action": "estimate_impact", "args": {"item_ids": [r1_id]}, "reason": "확정 후 영향 산정"},
        {"action": "draft_documents", "args": {"item_ids": [r1_id, r2_id], "kind": "negotiation_email"}, "reason": "확정 후 초안 작성"},
    ])
    draft = FakeLlm([copy.deepcopy(FAKE_EMAIL)] * 4)
    rt = RunSupervisorRuntime(state, workers, decisions, draft)

    # 1) 초기 실행: 미산정 NEEDS_INPUT 상태에서 scope_reply 초안을 만든 뒤 waiting 으로 정지 (WorkflowConflict / request_final_review 409 없음)
    first = rt.run("f650072c-run")
    assert first["status"] == "waiting"
    run_after_first = state.get_coordinated_run("f650072c-run")
    assert run_after_first.coordination.draft_ready is True
    assert run_after_first.coordination.hold_reason is not None
    a3_first = state.get_result("f650072c-run", run_after_first.state.agents["agent3"].current_result_id).result_payload
    assert a3_first["status"] == "NEEDS_INPUT"
    assert a3_first["estimates"] == []
    assert a3_first["impact_workbook"] is None
    assert "email" in a3_first["documents"]
    assert source_mock.call_count == 0

    # 2) 답변·판단 변경 없이 Agent 3 재분석을 다시 실행해도 동일하게 WorkflowConflict 없이 완료
    def simulate_reanalyze(pm_judgments=None):
        latest = state.get_coordinated_run("f650072c-run")
        coord = latest.coordination.model_copy(deep=True)
        coord.hold_reason = None
        if pm_judgments is not None:
            coord.pm_judgments = pm_judgments
        state.save_coordination(SaveCoordination(
            run_id="f650072c-run",
            expected_state_revision=latest.state.state_revision,
            operation_id=f"reanalyze-{latest.state.state_revision}",
            state=coord,
        ))
        stored = state._runs["f650072c-run"]
        stored.agents["agent3"].status = "STALE"
        stored.status = "RUNNING"

    simulate_reanalyze()
    reanalyzed = rt.run("f650072c-run")
    assert reanalyzed["status"] == "waiting"
    assert source_mock.call_count == 0

    # 3) 확인 필요 질문 답변 및 PM 범위 외 확정 후 AI 재분석하면 통합시트를 읽어 산정하고 최종 검토(waiting_final_review)로 전환
    answered = rt.answer(AnswerQuestion(
        run_id="f650072c-run",
        expected_state_revision=reanalyzed["run"].state.state_revision,
        operation_id="client-answer-1",
        question_id=f"{r1_id}-A2Q-01a3d2e980",
        answer="카카오페이 신규 PG 연동을 추가해 주세요.",
        answered_by="pm",
    ))
    assert answered.state_revision > reanalyzed["run"].state.state_revision
    simulate_reanalyze(pm_judgments={r1_id: "out_of_scope"})
    confirmed = rt.run("f650072c-run")
    assert confirmed["status"] == "waiting_final_review"
    a3_final = state.get_result(
        "f650072c-run",
        confirmed["run"].state.agents["agent3"].current_result_id,
    ).result_payload
    assert a3_final["status"] == "IMPACT_DRAFT_READY"
    assert len(a3_final["estimates"]) == 1
    assert a3_final["impact_workbook"]["source"] == approved_source
    assert source_mock.call_count >= 1


def test_choose_action_agent_failure_uses_deterministic_fallback_or_holds_without_stuck_running(setup):
    """choose_action 모델 호출이 AgentFailure(예: Bedrock ToolUse 오류)로 실패해도 RUNNING에 갇히지 않고 fallback/대기한다."""
    from app.agents.base import AgentFailure
    from schema.schemas import AgentError

    state, workers, _, draft = setup
    err = AgentFailure(AgentError(code="INTERNAL_ERROR", message="ModelErrorException: provider request failed"))
    decisions = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "범위 확인"},
        {"action": "link_quote", "args": {"quote_item_id": "CR-A-001-3", "item_ids": ["CR-A-001-1"]}, "reason": "견적 연결"},
        # estimate_impact 단계에서 choose_action이 AgentFailure를 내도 결정적 fallback으로 진행
        err,
        # draft_documents 단계에서도 choose_action이 AgentFailure를 내도 결정적 fallback으로 진행
        err,
    ])
    rt = RunSupervisorRuntime(state, workers, decisions, draft)
    outcome = rt.run("run-1")
    assert outcome["status"] == "waiting_final_review"

    # fallback 경로가 없는 모호한 단계에서 AgentFailure가 나도 waiting + hold_reason 으로 정지(무한 로딩 방지)
    state2, workers2, _, draft2 = setup
    state2.create_run("run-ambiguous", RunInputs(agent1_input=state.get_inputs("run-1").agent1_input, rate_card_id="RC-SYNTH-2026H2-v1"))
    rt2 = RunSupervisorRuntime(state2, workers2, FakeLlm([err, err]), draft2)
    assert rt2.step("run-ambiguous")["action"] == "analyze_request"
    assert rt2.step("run-ambiguous")["action"] == "link_quote"
    held = rt2.step("run-ambiguous")
    assert held["status"] == "waiting"
    assert held["run"].coordination.hold_reason is not None


def test_supervisor_switches_confirmation_not_required_to_conditional_estimate_without_rerunning_a1_a2(setup):
    """confirmation + out_of_scope + verified evidence가 NOT_REQUIRED로 끝난 뒤 conditional_item_ids 설정 시 Agent 1/2 재실행 없이 Agent 3만 산정한다."""
    from schema.schemas import Agent1Output

    state, workers, _, draft = setup
    a1_calls = 0
    a2_calls = 0
    orig_a1 = workers.agent1.run
    orig_a2 = workers.agent2.run

    def confirmation_a1(inp):
        nonlocal a1_calls
        a1_calls += 1
        out = orig_a1(inp)
        first = out.items[0].model_copy(update={"intent": "confirmation", "conditional_followup": None})
        return Agent1Output.model_validate({**out.model_dump(), "items": [first]})

    def counted_a2(inp, focus=None):
        nonlocal a2_calls
        a2_calls += 1
        return orig_a2(inp, focus=focus)

    workers.agent1.run = confirmation_a1
    workers.agent2.run = counted_a2

    decisions = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "범위 확인"},
        {"action": "draft_documents", "args": {"item_ids": ["CR-A-001-1"], "kind": "scope_reply"}, "reason": "범위 확인 답변 초안"},
        {"action": "estimate_impact", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "PM 요청으로 조건부 유상 산정"},
        {"action": "draft_documents", "args": {"item_ids": ["CR-A-001-1"], "kind": "negotiation_email"}, "reason": "협의 메일 초안"},
    ])
    rt = RunSupervisorRuntime(state, workers, decisions, draft)

    first_outcome = rt.run("run-1")
    assert first_outcome["status"] == "waiting_final_review"
    run_before = state.get_coordinated_run("run-1")
    a1_id_before = run_before.state.agents["agent1"].current_result_id
    a2_id_before = run_before.state.agents["agent2"].current_result_id
    a3_before = state.get_result("run-1", run_before.state.agents["agent3"].current_result_id).result_payload
    assert a3_before["status"] == "NOT_REQUIRED"
    assert a3_before["estimates"] == []
    assert len(workers.agent3.llm.calls) == 0

    coord = run_before.coordination.model_copy(deep=True)
    coord.conditional_item_ids = ["CR-A-001-1"]
    from app.orchestration.run_coordination import SaveCoordination
    state.save_coordination(SaveCoordination(
        run_id="run-1",
        operation_id="enable-conditional-estimate",
        expected_state_revision=run_before.state.state_revision,
        state=coord,
    ))

    switched_outcome = rt.run("run-1")
    assert switched_outcome["status"] == "waiting_final_review"
    run_after = state.get_coordinated_run("run-1")
    assert run_after.state.agents["agent1"].current_result_id == a1_id_before
    assert run_after.state.agents["agent2"].current_result_id == a2_id_before
    assert a1_calls == 1
    assert a2_calls == 1
    assert len(workers.agent3.llm.calls) == 1
    a3_after = state.get_result("run-1", run_after.state.agents["agent3"].current_result_id).result_payload
    assert a3_after["status"] == "IMPACT_DRAFT_READY"
    assert len(a3_after["estimates"]) == 1
    assert a3_after["source"]["conditional_item_ids"] == ["CR-A-001-1"]


@pytest.mark.parametrize("clarifier", [False, True])
@pytest.mark.parametrize("blocking", [False, True])
def test_unknown_target_is_mandatory_and_never_estimated_in_draft_mode(setup, monkeypatch, clarifier, blocking):
    from app.core.config import settings
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", clarifier)
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    state, workers, decisions, _ = setup
    original = workers.agent1.run
    def ambiguous(inp):
        out = original(inp)
        out.questions = [Question(question_id="identity", case_id=inp.context.case_id, stage="agent1",
            item_ids=[], field="target_screen", text="어떤 화면인가요?", reason="대상 미확인",
            blocking=blocking, assumption_if_unknown="로그인 화면으로 가정", target="pm")]
        return out
    workers.agent1.run = ambiguous
    decisions = ActionsOnlyLlm([])
    rt = RunSupervisorRuntime(state, workers, decisions, setup[3])
    outcome = rt.run("run-1")
    assert outcome["status"] == "waiting_input"
    assert not workers.agent2.calls and not workers.agent3.llm.calls and not decisions.calls
    q = outcome["run"].coordination.questions[0]
    assert q.blocking and q.assumption_if_unknown is None
    assert not outcome["run"].coordination.assumptions
    revision = outcome["run"].state.state_revision
    assert rt.step("run-1")["status"] == "waiting_input"
    assert state.get_state("run-1").state_revision == revision


def _mixed_target_setup(setup, monkeypatch, clarifier):
    from app.core.config import settings
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", clarifier)
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    state, workers, _, draft = setup
    original = workers.agent1.run
    def mixed(inp):
        out = original(inp)
        item = out.items[0].model_copy(update={"item_id": "CR-A-001-4", "display_no": "R4",
            "text": "회의 때 말한 화면 변경", "spans": []}, deep=True)
        out.items.append(item)
        out.questions = [Question(question_id="identity", case_id=inp.context.case_id, stage="agent1",
            item_ids=[item.item_id], field="target_identity", text="어떤 화면인가요?", reason="대상 미확인",
            blocking=True, target="pm")]
        out.status = "NEEDS_INPUT"
        return out
    workers.agent1.run = mixed
    ids = ["CR-A-001-1"]
    decisions = ActionsOnlyLlm([
        {"action": "assess_scope", "args": {"item_ids": ids}, "reason": "명확한 대상 범위 검토"},
        {"action": "estimate_impact", "args": {"item_ids": ids}, "reason": "명확한 대상 산정"},
        {"action": "draft_documents", "args": {"item_ids": ids, "kind": "negotiation_email"}, "reason": "부분 초안"},
    ])
    return RunSupervisorRuntime(state, workers, decisions, draft)


@pytest.mark.parametrize("clarifier", [False, True])
def test_mixed_requests_estimate_clear_items_before_asking_unknown_target(setup, monkeypatch, clarifier):
    from app.orchestration.run_state import InvalidStateTransition
    rt = _mixed_target_setup(setup, monkeypatch, clarifier)
    state, workers, _, _ = setup
    seen = []
    original = workers.agent3.run
    def capture(inp):
        seen.append(inp.model_copy(deep=True))
        return original(inp)
    workers.agent3.run = capture
    outcome = rt.run("run-1")
    assert outcome["status"] == "waiting_input", outcome.get("reason")
    assert [e["action"] for e in outcome["events"]] == [
        "analyze_request", "assess_scope", "estimate_impact", "draft_documents"]
    assert len(seen) == 1 and seen[0].target_item_ids == ["CR-A-001-1"]
    assert "CR-A-001-4" not in {i.item_id for i in seen[0].items}
    run = outcome["run"]
    payload = state.get_result("run-1", run.state.agents["agent3"].current_result_id).result_payload
    assert {i for e in payload["estimates"] for i in e["item_ids"]} == {"CR-A-001-1"}
    assert payload["documents"] and payload["pricing"]
    a1 = state.get_result("run-1", run.state.agents["agent1"].current_result_id).result_payload
    assert "CR-A-001-4" in {i["item_id"] for i in a1["items"]}  # no loss of the pending request
    assert run.coordination.questions[0].item_ids == ["CR-A-001-4"]
    assert run.review_bundle is None
    with pytest.raises(InvalidStateTransition, match="대상이 확인되지"):
        rt.review(FinalReviewDecision(run_id="run-1", operation_id="unsafe-approve",
            expected_state_revision=run.state.state_revision, bundle={"result_ids": {}, "document_fingerprint": "0" * 64},
            reviewed_by="pm", decision="approve"))
    # Unknown is not an identity; preserve the completed estimate and do not price R4.
    rt.answer(AnswerQuestion(run_id="run-1", operation_id="unknown-target",
        expected_state_revision=run.state.state_revision, question_id="identity",
        answer="모름", disposition="unknown", answered_by="pm"))
    waiting = rt.run("run-1")
    assert waiting["status"] == "waiting" and "모름" in waiting["run"].coordination.hold_reason
    assert len(seen) == 1
    assert waiting["run"].state.agents["agent3"].current_result_id == run.state.agents["agent3"].current_result_id


@pytest.mark.parametrize("clarifier", [False, True])
def test_target_answer_reruns_agent1_before_any_estimation(setup, monkeypatch, clarifier):
    from app.core.config import settings
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", clarifier)
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    state, workers, _, _ = setup
    original = workers.agent1.run
    inputs = []
    def identify(inp):
        inputs.append(inp.model_copy(deep=True))
        out = original(inp)
        if not inp.answers:
            out.questions = [Question(question_id="identity", case_id=inp.context.case_id, stage="agent1",
                item_ids=[out.items[0].item_id], field="target_identity", text="어떤 기능인가요?",
                reason="대상 미정", blocking=True, target="pm")]
        return out
    workers.agent1.run = identify
    rt = RunSupervisorRuntime(state, workers, ActionsOnlyLlm(setup[2]._responses), setup[3])
    waiting = rt.run("run-1")
    assert waiting["status"] == "waiting_input" and not workers.agent3.llm.calls
    rt.answer(AnswerQuestion(run_id="run-1", operation_id="identify-target",
        expected_state_revision=waiting["run"].state.state_revision, question_id="identity",
        answer="상품 상세의 구매자 사진 리뷰 기능입니다", answered_by="pm"))
    result = rt.run("run-1")
    assert result["events"][0]["action"] == "analyze_request"
    assert result["status"] == "waiting_final_review", result.get("reason")
    assert len(inputs) == 2 and "대상 확인 항목: CR-A-001-1" in inputs[-1].answers[0].text
    assert len(workers.agent3.llm.calls) == 1


@pytest.mark.parametrize("clarifier", [False, True])
def test_mixed_target_http_flow_persists_partial_result_and_unknown_on_reentry(setup, monkeypatch, tmp_path, clarifier):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.api import run_supervisor_routes as routes
    from app.orchestration.local_run_store import LocalRunStore
    from app.orchestration.services import RunSupervisorServices
    path = tmp_path / "target-guard.sqlite3"
    store = LocalRunStore(path)
    store.create_run("run-1", setup[0].get_inputs("run-1"))
    local_setup = (store, *setup[1:])
    rt = _mixed_target_setup(local_setup, monkeypatch, clarifier)
    app.dependency_overrides[routes.get_services] = lambda: RunSupervisorServices(store, rt)
    headers = {"X-Actor-Member-Id": "synthetic-pm"}
    try:
        with TestClient(app) as client:
            outcome = client.post("/api/v2/runs/run-1/supervisor/execute", headers=headers,
                json={"expected_state_revision": 0})
            assert outcome.status_code == 200, outcome.text
            body = outcome.json()
            assert body["status"] == "waiting_input" and body["questions"][0]["blocking"]
            assert body["documents"] and body["review_bundle"] is None
            revision = body["state"]["state_revision"]
            stale = client.post("/api/v2/runs/run-1/supervisor/step", headers=headers,
                json={"expected_state_revision": 0})
            assert stale.status_code == 409
            answer = {"expected_state_revision": revision, "operation_id": "http-unknown",
                "question_id": "identity", "answer": "모름", "disposition": "unknown"}
            saved = client.post("/api/v2/runs/run-1/supervisor/answers", headers=headers, json=answer)
            assert saved.status_code == 200 and saved.json()["questions"][0]["disposition"] == "unknown"
            replay = client.post("/api/v2/runs/run-1/supervisor/answers", headers=headers, json=answer)
            assert replay.status_code == 200 and replay.json()["answer_replayed"] is True
            continued = client.post("/api/v2/runs/run-1/supervisor/execute", headers=headers,
                json={"expected_state_revision": saved.json()["state"]["state_revision"]})
            assert continued.status_code == 200 and continued.json()["status"] == "waiting"
            assert "모름" in continued.json()["reason"]
        # Reload the durable local test store as a new client/runtime would do.
        fresh = LocalRunStore(path).get_coordinated_run("run-1")
        assert fresh.coordination.questions[0].disposition == "unknown"
        payload = store.get_result("run-1", fresh.state.agents["agent3"].current_result_id).result_payload
        assert {i for e in payload["estimates"] for i in e["item_ids"]} == {"CR-A-001-1"}
        assert len(setup[1].agent3.llm.calls) == 1
    finally:
        app.dependency_overrides.pop(routes.get_services, None)



def test_known_target_detail_is_assumed_without_a_pm_question(setup, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", True)
    monkeypatch.setattr(settings, "supervisor_draft_mode", True)
    original = setup[1].agent1.run
    def detail(inp):
        out = original(inp)
        out.questions = [Question(question_id="photo-order", case_id=inp.context.case_id, stage="agent1",
            item_ids=[out.items[0].item_id], field="photo_order", text="사진을 어떤 순서로 표시할까요?",
            reason="정렬 미정", target="pm", blocking=False, assumption_if_unknown="업로드한 순서로 표시해요.")]
        return out
    setup[1].agent1.run = detail
    rt = RunSupervisorRuntime(setup[0], setup[1], ActionsOnlyLlm(setup[2]._responses), setup[3])
    outcome = rt.run("run-1")
    assert outcome["status"] == "waiting_final_review"
    assert outcome["run"].coordination.questions == []
    assert [a.text for a in outcome["run"].coordination.assumptions] == ["업로드한 순서로 표시해요."]


def test_as_draft_clears_hold_when_required_estimation_slot_is_resolved():
    from app.orchestration.run_coordination import CoordinationState, PMQuestion
    from app.orchestration.run_supervisor import as_draft

    resolved_req = PMQuestion(
        question_id="material", item_ids=["CR-A-001-1"], field="effort_condition_source",
        slot="effort_condition_source", stage="agent3", text="데이터 형태는?",
        status="resolved", answer="준비됨", disposition="provided", blocking=True,
    )
    before = CoordinationState(questions=[resolved_req])
    after = CoordinationState(
        questions=[resolved_req],
        hold_reason="앞선 답변으로 필수 질문이 해소되지 않았습니다. 담당자 추가 검토가 필요합니다.",
    )
    assert as_draft(before, after).hold_reason is None

    unknown_req = resolved_req.model_copy(update={"disposition": "unknown", "answer": "모름"})
    before_unknown = CoordinationState(questions=[unknown_req])
    after_unknown = CoordinationState(questions=[unknown_req], hold_reason="필수 확인 사항이 '모름'으로 남아 분석을 보류합니다.")
    assert as_draft(before_unknown, after_unknown).hold_reason is not None


def test_quote_target_unknown_holds_instead_of_duplicate_question_error(setup):
    from app.orchestration.run_coordination import AnswerQuestion
    state, workers, _, draft = setup
    decisions = ActionsOnlyLlm([
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "범위"},
        {"action": "link_quote", "args": {"quote_item_id": "CR-A-001-3", "item_ids": []}, "reason": "대상 모호"},
    ])
    rt = RunSupervisorRuntime(state, workers, decisions, draft)
    waiting = rt.run("run-1")
    assert waiting["status"] == "waiting_input"
    run = waiting["run"]
    q = run.coordination.questions[0]
    assert q.question_id == "quote-CR-A-001-3"
    rt.answer(AnswerQuestion(
        run_id="run-1", expected_state_revision=run.state.state_revision, operation_id="ans-quote-unknown",
        question_id=q.question_id, answer="모름", disposition="unknown", answered_by="pm",
    ))
    resumed = RunSupervisorRuntime(state, workers, ActionsOnlyLlm([
        {"action": "link_quote", "args": {"quote_item_id": "CR-A-001-3", "item_ids": []}, "reason": "여전히 미연결"},
    ]), draft).step("run-1")
    assert resumed["status"] == "waiting"
    assert "모름" in resumed["reason"]


def test_gate_deferred_items_only_wait_saves_hold_so_recovery_stops(setup, monkeypatch):
    # #205: 막힌 항목만 남아 대기로 끝날 때 보류 사유를 저장하지 않으면 실행이 RUNNING으로 남아
    # 백엔드 복구 작업이 30초마다 같은 대기를 다시 요청한다.
    from app.core.config import settings
    from app.orchestration.run_coordination import Assumption, SaveCoordination
    monkeypatch.setattr(settings, "supervisor_clarification_gate_enabled", True)
    state = setup[0]
    runtime(setup).step("run-1")                                     # Agent 1 항목 추출
    run = state.get_coordinated_run("run-1")
    a1 = state.get_result("run-1", run.state.agents["agent1"].current_result_id).result_payload
    item_ids = [i["item_id"] for i in a1["items"]]
    coord = run.coordination.model_copy(deep=True)
    coord.assumptions.append(Assumption(slot="gate:DEFER:item:write_permission", item_ids=item_ids, stage="agent3",
                                        kind="unasked", text="공용 연결의 쓰기 권한과 실행 주체"))
    state.save_coordination(SaveCoordination(run_id="run-1", expected_state_revision=run.state.state_revision,
                                             operation_id="seed-defer", state=coord))

    held = runtime(setup).step("run-1")
    saved = state.get_coordinated_run("run-1")
    assert held["status"] == "waiting"
    assert saved.coordination.hold_reason == held["reason"]
    assert "공용 연결의 쓰기 권한과 실행 주체" in held["reason"]
    assert not setup[2].calls                                          # 감독 모델을 부르지 않는다


def test_api_view_todos_follow_run_state(api):
    """#208: 할 일은 저장하지 않고 조회할 때 결과 상태로 계산한다."""
    headers = {"X-Actor-Member-Id": "member-1"}
    assert api.get("/api/v2/runs/run-1/supervisor", headers=headers).json()["todos"] == []
    for _ in range(6):
        current = api.get("/api/v2/runs/run-1/supervisor", headers=headers).json()
        final = api.post("/api/v2/runs/run-1/supervisor/step", headers=headers,
                         json={"expected_state_revision": current["state"]["state_revision"]}).json()
    todos = {t["todo_id"]: t for t in final["todos"]}
    assert todos["link_quote:CR-A-001-3"]["status"] == "done"
    assert todos["estimate:CR-A-001-1"]["status"] == "done"
    assert todos["attach_quote"]["status"] == todos["draft_reply"]["status"] == "done"
    assert all(t["status"] == "done" for t in final["todos"] if t["owner"] == "ai")


def _with_schedule_item(workers):
    """CR-A-001 분해 결과에 회의 일정 조율 항목(deadline/schedule)을 더한다."""
    original = workers.agent1.run

    def run(inp):
        out = original(inp)
        item = out.items[0].model_copy(update={"item_id": "CR-A-001-9", "display_no": "R9", "item_type": "deadline",
                                               "intent": "schedule", "text": "중간보고 회의 — 수요일 10시 참석 여부",
                                               "change_kind": None, "feature_candidates": []})
        return out.model_copy(update={"items": [*out.items, item]})
    workers.agent1.run = run


def test_reply_question_is_published_once_and_answer_does_not_rerun_analysis(setup):
    """#208: PM 회신 질문은 비차단이고, 답해도 분석 입력에 들어가지 않아 재산정하지 않는다."""
    from app.orchestration.todos import run_todos
    state, workers, decisions, draft = setup
    _with_schedule_item(workers)
    results = [runtime(setup).step("run-1") for _ in range(6)]
    assert results[-1]["status"] == "waiting_final_review"
    run = state.get_coordinated_run("run-1")
    reply = [q for q in run.coordination.questions if q.question_id == "reply-CR-A-001-9"]
    assert len(reply) == 1 and not reply[0].blocking and reply[0].target == "pm"
    assert reply[0].text.startswith("R9 일정 회신:")
    todo = {t.todo_id: t for t in run_todos(state, run)}["pm_reply:CR-A-001-9"]
    assert todo.status == "pending" and todo.owner == "pm"

    runtime(setup).answer(AnswerQuestion(run_id="run-1", expected_state_revision=run.state.state_revision,
        operation_id="reply-1", question_id="reply-CR-A-001-9", answer="수요일 10시 참석 가능합니다", answered_by="pm"))
    run = state.get_coordinated_run("run-1")
    assert not run.state.agents["agent3"].stale
    assert all(not a.question_id.startswith("reply-") for a in runtime(setup)._inputs(run)[1].answers)
    assert runtime(setup).step("run-1")["status"] == "waiting_final_review"
    assert len(workers.agent3.llm.calls) == 1  # 재산정 없음
    assert {t.todo_id: t for t in run_todos(state, run)}["pm_reply:CR-A-001-9"].status == "done"
    from app.api.run_supervisor_routes import view
    shown = view(state, "run-1", status="waiting_final_review")
    assert "- 중간보고 회의 — 수요일 10시 참석 여부: 수요일 10시 참석 가능합니다" in shown.documents["email"]["body"]
    assert {t.todo_id: t for t in shown.todos}["draft_reply"].status == "done"
    stored = state.get_result("run-1", run.state.agents["agent3"].current_result_id).result_payload["documents"]["email"]
    assert "회신 사항" not in stored["body"]  # 저장된 초안은 그대로, 조회 시 합성


def test_reply_questions_do_not_use_the_analysis_question_limit():
    from app.orchestration.run_coordination import PMQuestion, question_capacity, questions_within_limits
    analysis = [PMQuestion(question_id=f"q{n}", field=f"f{n}", text=f"질문 {n}") for n in range(4)]
    replies = [PMQuestion(question_id=f"reply-C-{n}", field="reply", text=f"회신 {n}", blocking=False) for n in range(3)]
    assert questions_within_limits(analysis, analysis + replies)
    assert question_capacity(replies, required=False) == 4
    assert not questions_within_limits([], analysis + [PMQuestion(question_id="q9", field="f9", text="질문 9")])


def test_reply_only_request_skips_analysis_and_builds_reply_from_pm_answer(setup):
    """#208: 회의 일정 조율만 있는 메일은 범위 분석·산정 없이 PM 회신으로 답장을 만든다."""
    from app.api.run_supervisor_routes import view
    state, workers, decisions, _ = setup
    original = workers.agent1.run

    def run(inp):
        out = original(inp)
        item = out.items[0].model_copy(update={"item_id": "CR-A-001-9", "display_no": "R1", "item_type": "deadline",
                                               "intent": "schedule", "text": "중간보고 회의 — 수요일 10시 참석 여부",
                                               "change_kind": None, "feature_candidates": []})
        return out.model_copy(update={"items": [item], "questions": []})
    workers.agent1.run = run
    assert runtime(setup).step("run-1")["action"] == "analyze_request"
    result = runtime(setup).step("run-1")
    assert result["status"] == "waiting" and result["run"].coordination.hold_reason == "회신 항목만 있어 범위 분석·산정을 생략했습니다."
    assert not decisions.calls  # 범위 분석·산정을 고르지 않는다
    run_ = state.get_coordinated_run("run-1")
    pending = view(state, "run-1", status="waiting")
    assert pending.documents["email"]["reply_missing_item_ids"] == ["CR-A-001-9"]
    runtime(setup).answer(AnswerQuestion(run_id="run-1", expected_state_revision=run_.state.state_revision,
        operation_id="reply-only", question_id="reply-CR-A-001-9", answer="참석 가능합니다", answered_by="pm"))
    shown = view(state, "run-1", status="waiting")
    assert "- 중간보고 회의 — 수요일 10시 참석 여부: 참석 가능합니다" in shown.documents["email"]["body"]
    assert [t.status for t in shown.todos] == ["done", "done"]


def test_drafting_reestimates_when_gate_blocks_an_estimated_target(setup, monkeypatch):
    """7b8ad4ed 재현: 산정 뒤 확인 게이트가 산정 대상을 막으면 저장된 산정을 버리고 다시 산정한 뒤 초안을 만든다."""
    from app.core.config import settings
    from app.orchestration.decision import Decision
    from app.orchestration.run_agent3_payload import Agent2RunOutput, Agent3RunOutput
    from app.orchestration.run_coordination import Assumption
    from schema.schemas import Agent1Output
    state, workers, _, _ = setup
    rt = runtime(setup)
    results = [rt.step("run-1") for _ in range(4)]
    assert results[-1]["action"] == "estimate_impact"
    run = state.get_coordinated_run("run-1")
    estimated = state.get_result("run-1", run.state.agents["agent3"].current_result_id).result_payload
    assert any("CR-A-001-1" in e["item_ids"] for e in estimated["estimates"])

    monkeypatch.setattr(settings, "supervisor_clarification_gate_enabled", True)
    coord = run.coordination.model_copy(deep=True)
    coord.assumptions = [Assumption(slot="gate:DEFER:item:scope", item_ids=["CR-A-001-1"], stage="agent3",
                                    kind="unasked", text="적용 범위 고객 확인 대기")]
    run = run.model_copy(update={"coordination": coord})
    _, inp = rt._inputs(run)
    a1, a2, a3 = (rt._result(run, s, m) for s, m in (
        ("agent1", Agent1Output), ("agent2", Agent2RunOutput), ("agent3", Agent3RunOutput)))
    items = [i for i in a1.items if i.item_type not in ("constraint", "deadline", "dependency") and i.item_id != "CR-A-001-1"]
    out = rt._impact(run, inp, "RC-SYNTH-2026H2-v1", a1, a2, a3, items, [],
                     Decision(action="draft_documents", args={"item_ids": [], "kind": "scope_response"}, reason="초안"))
    assert out.documents  # 예전에는 InvalidStateTransition("Re-estimate changed inputs before drafting")
    assert not any("CR-A-001-1" in e.item_ids for e in out.estimates)


def test_inquiry_only_request_goes_through_agent2_to_reply_draft(setup):
    """#208: 견적 대상 없이 기능 확인문의만 있는 메일도 Agent2 범위 확인을 거쳐 산정 없이 답장 초안까지 간다."""
    from app.api.run_supervisor_routes import view
    state, workers, _, draft = setup
    original = workers.agent1.run

    def run(inp):
        out = original(inp)
        item = next(i for i in out.items if i.item_id == "CR-A-001-1")
        item = item.model_copy(update={"intent": "confirmation", "conditional_followup": None,
                                       "text": "기존 검색 필터가 개편 후에도 유지되는지 확인 부탁드립니다"})
        return out.model_copy(update={"items": [item], "questions": []})
    workers.agent1.run = run
    scope = workers.agent2.run

    def assess(inp, focus=None):
        out = scope(inp, focus=focus)
        return out.model_copy(update={"assessments": [a.model_copy(update={"confirmation_answer": "개편 후에도 유지됩니다"})
                                                      for a in out.assessments]})
    workers.agent2.run = assess
    decisions = FakeLlm([
        {"action": "assess_scope", "args": {"item_ids": ["CR-A-001-1"]}, "reason": "범위 확인"},
        {"action": "draft_documents", "args": {"item_ids": ["CR-A-001-1"], "kind": "scope_response"}, "reason": "답장"},
    ])
    rt = lambda: RunSupervisorRuntime(state, workers, decisions, draft)  # noqa: E731
    results = [rt().step("run-1") for _ in range(4)]
    actions = [r.get("action") for r in results]
    assert actions[:3] == ["analyze_request", "assess_scope", "draft_documents"], results
    assert "estimate_impact" not in actions
    assert results[3]["status"] == "waiting_final_review"
    shown = view(state, "run-1", status="waiting_final_review")
    assert shown.documents["email"]["body"]
    assert not shown.documents["email"].get("reply_missing_item_ids")
    assert "· 답변: 개편 후에도 유지됩니다" in shown.documents["email"]["body"]  # Agent2 확인문의 답이 답장에 들어간다


def test_view_hides_reply_question_for_item_removed_by_reanalysis(setup):
    """재분석으로 회신 항목이 없어지면 이전 reply- 질문은 Backend에 남아도 화면 질문 목록에서 뺀다."""
    from app.api.run_supervisor_routes import view
    from app.orchestration.run_coordination import PMQuestion
    state, workers, _, _ = setup
    original = workers.agent1.run

    def run(inp):
        out = original(inp)
        item = out.items[0].model_copy(update={"item_id": "CR-A-001-9", "display_no": "R1", "item_type": "deadline",
                                               "intent": "schedule", "text": "회의 일정", "change_kind": None,
                                               "feature_candidates": []})
        return out.model_copy(update={"items": [item], "questions": []})
    workers.agent1.run = run
    rt = runtime(setup)
    rt.step("run-1"); rt.step("run-1")
    run_ = state.get_coordinated_run("run-1")
    coord = run_.coordination.model_copy(deep=True)
    coord.questions.append(PMQuestion(question_id="reply-CR-A-001-8", item_ids=["CR-A-001-8"], field="reply",
                                      stage="agent3", text="R2 진행 현황 회신: 이전 항목", target="pm", blocking=False))
    coord.questions.append(PMQuestion(question_id="q-other", item_ids=["CR-A-001-8"], field="f", text="분석 질문"))
    rt._save(run_, coord)
    ids = [q.question_id for q in view(state, "run-1", status="waiting").questions]
    assert "reply-CR-A-001-9" in ids and "q-other" in ids
    assert "reply-CR-A-001-8" not in ids

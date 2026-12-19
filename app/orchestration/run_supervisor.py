"""Run-backed execution of the existing orchestrator decision/tool contracts.

No authoritative local session/cache: each step reads committed results. The
legacy prototype Supervisor remains available until its UI is explicitly moved.
"""
from contextlib import nullcontext
import logging
import json
import threading
import time
from uuid import uuid4

from app.orchestration.progress import (
    RunProgressReporter, current_progress_reporter, emit_progress, progress_scope, use_progress_reporter,
)

from app.agents.agent2.orchestrator_adapter import Agent2CaseSnapshot, Agent2OrchestratorAdapter
from schema.schemas import is_scope_target
from app.agents.agent3.contracts import ProvisionalAgent3Output, WorkbookReference
from app.agents.agent3.effort_questions import FIELD_PREFIX, RATE_GRADE_PREFIX, has_unresolved_effort_questions
from app.agents.agent3.prompts import effort_standard, prompt_version_for_card
from app.kb.loader import rate_cards
from app.agents.agent3.orchestration import Agent3Orchestration, DraftDocuments, FullReestimationRequired, Reestimate
from app.agents.agent3.orchestrator_adapter import Agent3CaseSnapshot
from app.agents.agent3.workflow import WorkflowConflict, _hash, _rate_hash
from app.tools.calculation_snapshot import validate_output_pricing
from app.tools.errors import ToolInputError
from app.tools.backend_calc import BackendCalcError
from app.core.config import settings
from app.agents.base import AgentFailure
from app.orchestration.coordinated_execution import CoordinatedAgentRunner
from app.orchestration.decision import Decision, choose_action, InvalidDecision
from app.orchestration.evidence import baseline_doc_titles, parse_basis_refs
from app.orchestration.http_run_state import RunCalculationConfirmationRequired
from app.orchestration.run_agent3_payload import Agent2RunOutput, Agent3RunOutput, Agent3Source
from app.orchestration.run_coordination import (
    AnswerQuestion, FinalReviewDecision, PMQuestion, RequestFinalReview, ReviewBundle,
    SaveCoordination, payload_fingerprint,
    ReserveLlmAttempt, MAX_QUESTION_CHOICES, UNKNOWN_ANSWERS, clean_choices,
)
from app.orchestration.run_state import InvalidStateTransition, StateRevisionConflict
from app.orchestration.tool_state import SharedToolState
from schema.schemas import Agent1Output, Agent2Output, InfoGap
from app.agents.gaps import required_estimation_slot
from app.agents.target_guard import (
    analyzable_output, blocked_target_ids, ensure_target_questions, required_target, target_gaps,
)
from app.orchestration.run_coordination import analysis_answers, analysis_questions, hold_unknown_answer

log = logging.getLogger(__name__)
# 병렬 항목 검토 중 다른 쓰기와 겹친 예약 충돌만 다시 시도한다 (#109).
_RESERVE_ATTEMPTS = 5
_RESERVE_BACKOFF_SEC = 0.05


def _as(model, payload):
    return model.model_validate({k: v for k, v in payload.items() if k in model.model_fields})


def _question_key(item_ids, field):
    return tuple(sorted(item_ids)), (field or "").strip().casefold()


def _question_text_key(text):
    """Same question re-worded only by spacing/punctuation is the same question."""
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())



def with_pm_judgments(a2, pm_judgments):
    """PM이 확정한 항목별 범위 판단을 AI 범위 판단보다 우선해 영향 산정 입력으로 쓴다.

    범위 판단을 다시 하지 않고 라벨만 바꾼다. 근거는 AI가 찾은 것을 그대로 두고 판단 이유에 PM 확정을 밝힌다.
    """
    if not pm_judgments:
        return a2
    out = a2.model_copy(deep=True)
    for assessment in out.assessments:
        label = pm_judgments.get(assessment.item_id)
        if label:
            if label != assessment.label:
                assessment.rationale = f"담당자가 '{label}'으로 확정했습니다(AI 판단: {assessment.label}). {assessment.rationale}"
                assessment.label = label
                assessment.approved_change_ref = None
                if label == "unclear" and not assessment.missing_info:
                    # unclear는 missing_info 또는 질문이 있어야 입력 검증을 통과한다 (#140)
                    assessment.missing_info = ["담당자가 범위 판단을 보류했습니다. 확인 후 범위를 확정해야 합니다."]
            elif not assessment.rationale.startswith("담당자가 "):
                assessment.rationale = f"담당자가 '{label}'으로 확정했습니다(AI 판단과 동일). {assessment.rationale}"
    # 담당자가 범위를 확정한 항목만 묻던 질문(예: 항목 분리)은 그 판단으로 해결된 것으로 본다.
    # 남겨 두면 확정한 항목도 영향 산정에서 빠진다 (#140).
    decided = {i for i, label in pm_judgments.items() if label in ("in_scope", "out_of_scope")}
    for question in out.questions:
        if question.status in ("open", "answered") and question.item_ids and set(question.item_ids) <= decided:
            question.status = "resolved"
    if out.status == "NEEDS_INPUT" and not any(q.blocking and q.status == "open" for q in out.questions):
        out.status = "READY_FOR_REVIEW"
    return out


def as_draft(before, after):
    """초안 모드는 세부 조건만 가정한다. 대상 식별·필수 산정 조건은 보호한다.

    대상이 정해진 항목은 영향 산정·문서 초안까지 간다. PM 답변은 재분석 때 반영한다.
    """
    if settings.supervisor_clarification_gate_enabled:
        # Gate has already applied server safety constraints and granular blocks.
        return after.model_copy(deep=True)
    known = {q.question_id for q in before.questions}
    coord = after.model_copy(deep=True)
    # A merged material confirmation can require rerunning an earlier blocking stage.
    # Its reserved slot still represents the hard Agent 3 final-review gate.
    for q in coord.questions:
        if (q.question_id not in known and not required_estimation_slot("agent3", q.slot or q.field)
                and not required_target(q.stage, q.slot or q.field)):
            q.blocking = False
    unresolved_required = any(
        (q.status == "open" or q.disposition == "unknown")
        and (
            required_estimation_slot("agent3", q.slot or q.field)
            or required_target(q.stage, q.slot or q.field)
        )
        for q in coord.questions
    )
    if before.hold_reason is None and not unresolved_required:
        coord.hold_reason = None
    return coord


def scope_answers(answers, questions):
    """범위 판단(Agent 2)이 쓰는 답변. 초안 모드의 확인 필요 사항(비차단 질문) 답변은 영향 산정에만 반영하고
    범위 판단을 다시 하게 만들지 않는다. 영향 산정의 공수 조건·인력 등급 질문 답변도 범위 판단에는 쓰지 않는다."""
    draft_ids = {q.question_id for q in questions
                 if not q.blocking or (q.slot or q.field).startswith((FIELD_PREFIX, RATE_GRADE_PREFIX))}
    for q in questions:
        if q.bindings:
            draft_ids.discard(q.question_id)
            for b in q.bindings:
                if 'agent2' not in b.policy.affected_stages:
                    draft_ids.add(b.question_id)
    return [a for a in answers if a.question_id not in draft_ids]


def active_executions(executions) -> dict:
    """점유 기한이 남은 실행만. 기한이 지난 점유는 앞선 실행이 비정상 종료한 것이라 다음 실행이 회수한다."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    return {agent: lease for agent, lease in (executions or {}).items()
            if lease.expires_at.astimezone(timezone.utc) > now}


def answers_with_questions(answers, questions):
    """에이전트에 넘길 답변에 질문 문장·선택지·고른 선택지의 근거를 붙인다.

    에이전트는 답변을 question_id와 답 문구로만 받으므로, 무엇을 물어 무엇이 답해졌는지 알 수 없어
    같은 정보를 다르게 다시 묻게 된다. 저장된 답변은 그대로 두고 에이전트 입력에만 붙인다.
    """
    by_id = {qid: q for q in questions for qid in [q.question_id, *(b.question_id for b in q.bindings)]}
    result = []
    # History is retained in storage; only the latest answer per question is model input.
    latest = {a.question_id: a for a in answers}
    for answer in latest.values():
        q = by_id.get(answer.question_id)
        if q is None:
            result.append(answer)
            continue
        lines = [f"질문: {q.text}"]
        if q.choices:
            lines.append("선택지: " + " / ".join(q.choices))
        targets = {i for b in q.bindings if required_target(b.stage, b.slot) for i in b.item_ids}
        if required_target(q.stage, q.slot or q.field):
            targets.update(q.item_ids)
        lines.extend(f"대상 확인 항목: {item_id}" for item_id in sorted(targets))
        lines.append(f"답: {answer.text}")
        evidence = q.choice_evidence.get(answer.text) or []
        if evidence:
            lines.append("답의 근거: " + ", ".join(e.title or e.ref for e in evidence))
        if q.disposition == "unknown" or " ".join(answer.text.split()).casefold() in UNKNOWN_ANSWERS:
            lines.append("(답변자가 모른다고 답했습니다. 이 정보는 미확정입니다.)")
        destinations = list(dict.fromkeys([q.question_id, *(b.question_id for b in q.bindings)]))
        for qid in destinations:
            result.append(answer.model_copy(update={"question_id": qid, "text": "\n".join(lines)}))
    return result

class RunSupervisorRuntime:
    def __init__(self, state, agents, llm, draft_llm, *, gate_llm=None, writer_llm=None, search_llm=None):
        # Agent 1은 개별 호출과 같은 인스턴스·프롬프트를 그대로 쓴다(프롬프트 차이는 버전 파일로만 관리).
        self.state, self.agents, self.llm, self.draft_llm = state, agents, llm, draft_llm
        self.gate_llm = gate_llm or llm
        self.writer_llm = writer_llm or llm
        self.search_llm = search_llm or llm
        self.runner = CoordinatedAgentRunner(state)

    def _request(self, cls, run, **kw):
        return cls(run_id=run.state.run_id, expected_state_revision=run.state.state_revision,
                   operation_id=uuid4().hex, **kw)

    def _save(self, run, coordination):
        req = self._request(SaveCoordination, run, state=coordination)
        self.runner._write(self.state.save_coordination, req)
        return self.state.get_coordinated_run(run.state.run_id)

    def _result(self, run, stage, model):
        rid = run.state.agents[stage].current_result_id
        return _as(model, self.state.get_result(run.state.run_id, rid).result_payload) if rid else None

    def _inputs(self, run):
        original = self.state.get_inputs(run.state.run_id)
        # PM 회신 답변(reply-)은 답장 초안에만 쓴다. 분석 입력에 넣으면 답할 때마다 재산정된다 (#208)
        unique = {a.answer_id: a for a in original.agent1_input.answers + analysis_answers(run.coordination.answers)}
        answers = answers_with_questions(list(unique.values()), run.coordination.questions)
        return original, original.agent1_input.model_copy(update={"answers": answers}, deep=True)

    @staticmethod
    def _research_key(run, item_id):
        # A new result ID from another search must not reset the allowance.
        # Original Run input/baseline is immutable; new A1 or PM answers form a new scope.
        return "scope-" + _hash([run.state.run_id, run.state.agents["agent1"].current_result_id,
                                 [a.answer_id for a in analysis_answers(run.coordination.answers)], item_id])[:24]

    def _attempts(self, run, item_id):
        return run.coordination.research_attempts.get(self._research_key(run, item_id), 0)

    def _questions(self, run, outputs):
        """Reconcile saved worker questions before permitting another worker.

        This also repairs a crash after result commit but before question publish.
        """
        coord = run.coordination.model_copy(deep=True)
        known = {q.question_id for q in coord.questions}
        keys = {_question_key(q.item_ids, q.field) for q in coord.questions}
        # 에이전트가 답변 후 다른 ID·필드로 같은 질문을 다시 내도(에이전트 간 중복 포함) 같은 질문으로 본다.
        texts = {_question_text_key(q.text) for q in coord.questions}
        candidates = []

        def previous_of(qid, item_ids, field, text):
            return next((p for p in coord.questions if p.question_id == qid
                         or _question_key(p.item_ids, p.field) == _question_key(item_ids, field)
                         or _question_text_key(p.text) == _question_text_key(text)), None)

        def unresolved_hold(previous):
            # 이미 답한 필수 질문이 다시 필수로 나오면 같은 질문을 되풀이하지 않고 보류한다.
            if previous.disposition == "unknown":
                hold_unknown_answer(coord, previous)
            else:
                coord.hold_reason = "앞선 답변으로 필수 질문이 해소되지 않았습니다. 담당자 추가 검토가 필요합니다."

        for stage, output in outputs.items():
            if output is None or run.state.agents[stage].stale or run.state.agents[stage].status != "COMPLETED":
                continue
            for q in output.questions:
                # Optional A3 suggestions belong in the result/draft, not a new
                # blocking PM round after every otherwise-complete estimate.
                if stage in ("agent1", "agent3") and not q.blocking:
                    continue
                field = q.field or f"question:{q.question_id}"
                previous = previous_of(q.question_id, q.item_ids, field, q.text)
                if (previous and previous.status == "resolved" and q.blocking
                        and (output.status == "NEEDS_INPUT" or previous.disposition == "unknown")):
                    unresolved_hold(previous)
                if q.status in ("open", "answered"):
                    # 항목 분리는 Agent 1이 다시 나눠야 풀린다. agent1 질문으로 올려 답하면 Agent 1부터 다시 돈다 (#140)
                    question_stage = "agent1" if stage == "agent2" and q.field == "item_split" else stage
                    candidates.append(PMQuestion(question_id=q.question_id, item_ids=q.item_ids,
                        field=field, text=q.text, stage=question_stage, reason=q.reason, basis_refs=q.basis_refs,
                        target=q.target, choices=clean_choices(q.choices)))
            if stage == "agent2":
                for assessment in output.assessments:
                    pm_label = coord.pm_judgments.get(assessment.item_id)
                    effective_label = pm_label or assessment.label
                    if effective_label == "unclear" and not any(assessment.item_id in q.item_ids for q in output.questions):
                        candidates.append(PMQuestion(question_id=f"scope-{assessment.item_id}",
                            item_ids=[assessment.item_id], field="scope_missing", stage=stage,
                            text=" / ".join(assessment.missing_info) or "범위를 판단할 추가 정보를 확인해 주세요.",
                            reason=assessment.rationale or "계약 범위를 판단할 사실이 부족합니다.",
                            basis_refs=[f"{e.doc_id}:{e.section_id}" for e in assessment.evidence]))
            if stage == "agent3":
                for need in output.needs:
                    exhausted = any(self._attempts(run, i) >= 1 for i in need.item_ids)
                    if not need.blocking or (need.kind == "more_evidence" and not exhausted):
                        continue
                    if need.question_id and need.question_id in known:
                        continue
                    if need.kind == "missing_standard" and any(
                        q.stage == stage and set(q.item_ids) == set(need.item_ids)
                        and any(tag in q.field.casefold() for tag in ("공수", "기준", "effort", "rate", "standard"))
                        for q in candidates):
                        continue
                    field = f"need:{need.kind}:{' '.join(need.topic.split()).casefold()}"
                    qid = need.question_id or f"run-q-{_hash([need.item_ids, field])[:20]}"
                    previous = previous_of(qid, need.item_ids, field, need.topic)
                    if previous and previous.status == "resolved":
                        unresolved_hold(previous)
                    candidates.append(PMQuestion(question_id=qid, item_ids=need.item_ids,
                        field=field, text=need.topic, stage=stage,
                        reason=need.reason or "영향 산정을 진행하려면 확인이 필요합니다.",
                        target="client" if need.target == "client" else "pm",
                        choices=clean_choices(need.choices)))
        evidence_context = None
        for q in candidates:
            key, text_key = _question_key(q.item_ids, q.field), _question_text_key(q.text)
            if q.question_id in known or key in keys or text_key in texts:
                continue
            if len(analysis_questions(coord.questions)) >= 4:
                coord.hold_reason = "추가 질문 한도에 도달했습니다. 담당자 검토가 필요합니다."
                break
            if q.basis_refs:
                if evidence_context is None:  # 새 질문이 있을 때만 원문·기준선 문서 제목을 읽는다
                    request = self.state.get_inputs(run.state.run_id).agent1_input
                    evidence_context = {"message_text": request.message_text,
                                        "doc_titles": baseline_doc_titles(request.context.baseline_id)}
                q.evidence = parse_basis_refs(q.basis_refs, **evidence_context)
            coord.questions.append(q)
            known.add(q.question_id)
            keys.add(key)
            texts.add(text_key)
        return self._save(run, coord) if coord != run.coordination else run

    @staticmethod
    def _need_policy(coord):
        """Gate-effective blocking for Agent 3 needs; None keeps the legacy contract (flags off)."""
        if not settings.supervisor_clarification_gate_enabled:
            return None
        from app.orchestration.clarification_gate import effective_needs

        def policy(needs, impact, a2):
            return effective_needs(coord, needs, a3_questions=list(getattr(impact, "questions", []) or []),
                                   a2_questions=list(getattr(a2, "questions", []) or []) if a2 else [])
        return policy

    def _effective_impact(self, run, a2, a3):
        """(Agent 3 result as the Gate sees it, whether the stored copy still differs)."""
        policy = self._need_policy(run.coordination)
        if not policy or a3 is None:
            return a3, False
        from app.agents.agent3.contracts import Agent3Need
        from app.agents.agent3.orchestration import settled_status
        from app.orchestration.clarification_gate import effective_questions
        needs, audit = policy([n.model_dump() for n in a3.needs], a3, a2)
        questions, q_changed = effective_questions(run.coordination, a3.questions, stage="agent3")
        effective = a3.model_copy(deep=True)
        effective.needs = [Agent3Need.model_validate(n) for n in needs]
        effective.questions = questions
        effective.status = settled_status(effective)
        differs = bool(audit) or q_changed or effective.status != a3.status
        return (effective, True) if differs else (a3, False)

    def _exhausted_evidence_gaps(self, run, outputs):
        """Agent 2 re-investigation that found nothing becomes a Gate gap (contract evidence),
        so a more_evidence need never blocks without a decision and a release path."""
        from app.agents.gaps import make_gap_id
        a3, state = outputs.get("agent3"), run.state.agents["agent3"]
        if not a3 or state.stale or state.status != "COMPLETED":
            return []
        gaps = []
        for need in a3.needs:
            if need.kind != "more_evidence" or not need.blocking or not any(self._attempts(run, i) >= 1 for i in need.item_ids):
                continue
            gaps.append(InfoGap(gap_id=make_gap_id("agent2", need.item_ids, "scope_missing"), stage="agent2",
                item_ids=list(need.item_ids), slot="scope_missing", missing=need.topic,
                impact=need.reason or "계약 범위를 확정할 검증된 근거가 부족합니다.", blocking=True,
                resolvable_by=["docs", "pm"]))
        return gaps

    def _publish_reply_questions(self, run, a1):
        """진행 현황·일정 등 PM이 회신 내용을 줘야 하는 항목마다 비차단 질문을 한 번 게시한다 (#208)."""
        from app.orchestration.todos import reply_questions
        agent = run.state.agents["agent1"]
        if a1 is None or agent.stale or agent.status != "COMPLETED":
            return run
        new = reply_questions(a1, run.coordination.questions)
        if not new:
            return run
        coord = run.coordination.model_copy(deep=True)
        coord.questions.extend(new)
        return self._save(run, coord)

    @staticmethod
    def _clarifier_activity(project_id=None, actor_member_id=None):
        """Clarifier 선택지 후보용 진행 자료 조회기. 조회 방식이 없거나 대상이 아니거나 설정 오류면 None (계약 문서만 쓴다)."""
        from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools
        from app.integrations.work_activity.factory import build_work_activity_source
        from app.orchestration.clarifier import ActivityCandidates
        try:
            source = build_work_activity_source(settings, project_id=project_id, actor_member_id=actor_member_id)
        except WorkActivityError:
            return None
        return ActivityCandidates(WorkActivityTools(source, budget=6)) if source else None

    def _clarify(self, run, outputs, *, defer_targets=False):
        """Clarifier로 에이전트 gap을 질문·가정으로 정리한다. 새로 물을 필수 정보가 있을 때만 모델을 호출한다."""
        from app.orchestration.clarifier import Clarifier, collect_gaps
        a1 = outputs.get("agent1")
        item_text = {i.item_id: i.text for i in (a1.items if a1 else [])}
        request = None

        def run_request():
            nonlocal request
            request = request or self.state.get_inputs(run.state.run_id).agent1_input
            return request

        def evidence_context():
            current = run_request()
            context = {"message_text": current.message_text, "doc_titles": baseline_doc_titles(current.context.baseline_id)}
            if not settings.supervisor_clarification_gate_enabled:
                return context
            # Stable domain data only: result IDs/timestamps/call counters must not
            # create new evidence and reset the repeat guard.
            fields = {"agent1": ("items", "gaps"), "agent2": ("assessments", "gaps"),
                      "agent3": ("estimates", "needs", "gaps", "impact_workbook", "pricing", "work_activity")}
            analyzable_item_ids = sorted(
                i.item_id for i in (a1.items if a1 else [])
                if i.item_type not in ("constraint", "deadline", "dependency") and i.intent != "estimate_request"
            )
            context.update(analysis_goal="pre_approval_quote", defer_item_questions=defer_targets,
                analyzable_item_ids=analyzable_item_ids,
                baseline_id=current.context.baseline_id, verified_sources=[],
                subject=current.subject, pm_notes=current.pm_notes,
                thread=[m.model_dump(mode="json") for m in current.thread_context],
                recorded_assumptions=[a.model_dump(mode="json") for a in run.coordination.assumptions if a.kind in {"resolved", "unknown"}])
            for role, keys in fields.items():
                value = outputs.get(role)
                if value:
                    context[role] = value.model_dump(mode="json", include=set(keys))
                    if role == "agent3":
                        context["information_candidates"] = (value.meta.debug or {}).get("information_candidates", [])
                        from app.orchestration.clarification_gate import calculation_source, schedule_facts
                        facts = schedule_facts(value, a1)
                        if facts:
                            context["schedule_facts"] = facts
                        calculated = calculation_source(value.pricing)
                        if calculated:
                            context["verified_sources"].append(calculated)
                        workbook = value.impact_workbook
                        if workbook:
                            from app.orchestration.clarification_gate import _hash
                            context["verified_sources"].append({"ref": "workbook:" + _hash(workbook), "source": "activity",
                                "system": "workbook", "title": "업로드된 운영 자료(WBS·인력 투입 계획)",
                                "text": json.dumps(workbook, ensure_ascii=False, default=str), "verified": True})
                        activity = value.work_activity
                        if activity:
                            for issue in activity.issues:
                                context["verified_sources"].append({"ref": issue.key, "source": "activity", "system": "jira",
                                    "text": f"{issue.title} · {issue.status} · {issue.description or ''}", "verified": True})
                            for pr in activity.pull_requests:
                                context["verified_sources"].append({"ref": pr.ref, "source": "activity", "system": "github",
                                    "text": f"{pr.title} · {pr.state} · {pr.body or ''}", "verified": True})
                            for commit in activity.commits:
                                context["verified_sources"].append({"ref": commit.ref, "source": "activity", "system": "github",
                                    "text": commit.message, "verified": True})
                            if activity.unavailable_reason:
                                context["activity_lookup"] = {"status": "error", "reason": activity.unavailable_reason}
            for assessment in (outputs["agent2"].assessments if outputs.get("agent2") else []):
                for evidence in assessment.evidence:
                    if evidence.verified is True:
                        context["verified_sources"].append({"ref": f"{evidence.doc_id}:{evidence.section_id}",
                            "source": "contract", "text": evidence.quote, "verified": True})
            if settings.project_context_enabled:
                from app.orchestration.project_context import build_project_context, context_for, related_to_request
                snapshot = build_project_context(current.context.project_id, current.context.baseline_id)
                requested = [i.model_dump(mode="json") for i in (outputs["agent1"].items if outputs.get("agent1") else [])]
                context["project_context"] = context_for(snapshot, requested_items=requested,
                    activity=[s for s in context["verified_sources"] if s["source"] == "activity"],
                    related=related_to_request(snapshot, requested))
            return context

        def search(query):
            from app.tools.doc_tools import search_docs
            return search_docs(query, run_request().context.baseline_id, top_k=3)

        # 1차 초안이 나온 뒤의 재분석은 PM이 이미 본 질문·답변·판단으로 다시 산정만 한다. 새 질문을 만들지 않는다
        ask_new = not (settings.supervisor_draft_mode and run.coordination.draft_ready)
        # 진행 자료 조회를 켠 경우에만 입력을 읽어 프로젝트를 확인한다
        activity_on = (settings.work_activity_source or "none").strip().casefold() != "none"
        actor = getattr(self.state, "_actor", None)
        activity = self._clarifier_activity(run_request().context.project_id, actor_member_id=actor) if activity_on else None
        gaps = collect_gaps(run, outputs)
        if settings.supervisor_clarification_gate_enabled:
            known_gap_ids = {g.gap_id for g in gaps}
            gaps += [g for g in self._exhausted_evidence_gaps(run, outputs) if g.gap_id not in known_gap_ids]
        # Identity gaps cannot be suppressed by stale captured gaps or optional flags.
        gaps = [g for g in gaps if not required_target(g.stage, g.slot)]
        if (not defer_targets and run.state.agents["agent1"].status == "COMPLETED"
                and not run.state.agents["agent1"].stale):
            gaps.extend(target_gaps(a1))
        coord = run.coordination.model_copy(deep=True)
        parent_stage = (
            "estimate_impact"
            if outputs.get("agent3") and not run.state.agents["agent3"].stale
            else "assess_scope"
            if outputs.get("agent2")
            else "analyze_request"
            if outputs.get("agent1")
            else "accepted"
        )
        with progress_scope(
            stage_id="clarifier_gate",
            agent_id="clarifier",
            agent_execution_id=f"gate-{run.state.state_revision}",
            attempt=1,
            parent_stage_id=parent_stage,
        ):
            coord = Clarifier(
                self.llm,
                search=search,
                activity=activity,
                gate_llm=self.gate_llm,
                writer_llm=self.writer_llm,
                search_llm=self.search_llm,
            ).reconcile(
                coord, gaps,
                item_text=item_text, evidence_context=evidence_context, ask_new=ask_new)
        if settings.supervisor_draft_mode:
            coord = as_draft(run.coordination, coord)
        if any(q.blocking and q.status == "open" and required_estimation_slot("agent3", q.slot or q.field) for q in coord.questions):
            # Recover older drafts that hid the question but retained its automatic hold.
            # PM review holds and other failure reasons are not cleared here.
            if coord.hold_reason in ("투입 인력 등급을 확인한 뒤 AI 재분석을 진행해 주세요.",
                                     "추가 공수에 영향을 주는 조건을 확인한 뒤 AI 재분석을 진행해 주세요."):
                coord.hold_reason = None
        fresh = self.state.get_coordinated_run(run.state.run_id)
        if fresh.state.state_revision != run.state.state_revision:
            # 질문 작성 모델 호출은 호출 횟수를 기록하며 revision을 올린다. 그 외 변경이 있으면 충돌로 본다.
            signature = lambda r: [r.state.agents, r.coordination.questions, r.coordination.answers,
                                   r.coordination.assumptions, r.coordination.quote_links, r.coordination.hold_reason]
            if signature(fresh) != signature(run):
                raise StateRevisionConflict("질문 정리 중 실행 상태가 변경되었습니다.", run_id=run.state.run_id)
        if coord == run.coordination:
            # 모델을 불렀지만 바뀐 내용이 없으면 호출 기록이 반영된 최신 상태를 돌려준다.
            # 호출 전 상태를 돌려주면 다음 저장이 낡은 revision으로 충돌한다 (CL-DEV-017 policy_only).
            return fresh
        if fresh.state.state_revision != run.state.state_revision:
            merged = fresh.coordination.model_copy(deep=True)
            merged.questions, merged.assumptions, merged.hold_reason = coord.questions, coord.assumptions, coord.hold_reason
            merged.research_attempts = coord.research_attempts
            run, coord = fresh, merged
        return self._save(run, coord)

    def _llm_attempt_reserver(self, run_id):
        """모델 호출 1회 예약. Agent 2는 항목을 병렬로 검토하므로 예약만 잠금으로 한 번에 하나씩 보낸다 (#109).
        잠금이 없으면 여러 스레드가 같은 state_revision으로 예약해 하나만 성공하고 나머지는 충돌한다.
        모델 호출 자체는 잠금 밖에서 그대로 병렬로 실행된다. 다른 쓰기와 겹친 충돌만 잠깐 쉬고 다시 시도한다."""
        lock = threading.Lock()

        def reserve():
            operation_id = uuid4().hex
            with lock:
                for attempt in range(_RESERVE_ATTEMPTS):
                    state = self.state.get_state(run_id)
                    request = ReserveLlmAttempt(run_id=run_id, expected_state_revision=state.state_revision,
                                                operation_id=operation_id)
                    try:
                        return self.runner._write(self.state.reserve_llm_attempt, request)
                    except StateRevisionConflict:
                        if attempt == _RESERVE_ATTEMPTS - 1:
                            log.warning("모델 호출 예약 충돌이 계속됨: run_id=%s attempts=%d", run_id, _RESERVE_ATTEMPTS)
                            raise
                        time.sleep(_RESERVE_BACKOFF_SEC * (attempt + 1))
        return reserve

    def _progress_context(self, run_id: str):
        if current_progress_reporter() is not None:
            return nullcontext()
        appender = getattr(self.state, "append_progress", None)
        if not callable(appender):
            return nullcontext()
        return use_progress_reporter(
            RunProgressReporter(lambda batch: appender(run_id, batch), run_id=run_id)
        )

    def step(self, run_id, *, expected_revision=None):
        from app.core.event_log import event_context
        from app.llm.attempts import account_attempts
        with self._progress_context(run_id):
            with event_context(run_id=run_id):
                with account_attempts(self._llm_attempt_reserver(run_id)):
                    try:
                        return self._step(run_id, expected_revision=expected_revision)
                    except (AgentFailure, InvalidStateTransition):
                        run = self.state.get_coordinated_run(run_id)
                        if run.coordination.segment_llm_calls < 40 and run.coordination.llm_calls < 80:
                            raise
                        coord = run.coordination.model_copy(deep=True)
                        coord.hold_reason = ("요청 전체 모델 호출 80회 한도에 도달했습니다. 새 요청으로 검토해 주세요."
                                             if coord.llm_calls >= 80 else "연속 모델 호출 40회 한도에 도달했습니다. 결과 확인 후 명시적으로 재개해 주세요.")
                        return {"status": "waiting", "reason": coord.hold_reason, "run": self._save(run, coord)}

    def _step(self, run_id, *, expected_revision=None):
        run = self.state.get_coordinated_run(run_id)
        if expected_revision is not None and run.state.state_revision != expected_revision:
            raise StateRevisionConflict("Run changed before supervisor step", run_id=run_id,
                expected_revision=expected_revision, actual_revision=run.state.state_revision)
        if run.state.status == "COMPLETED":
            return {"status": "completed", "run": run}
        if run.state.status == "FAILED":
            return {"status": "error", "reason": "실패한 실행입니다. 원인을 확인한 뒤 다시 시도해 주세요.", "run": run}
        outputs = {stage: self._result(run, stage, model) for stage, model in (
            ("agent1", Agent1Output), ("agent2", Agent2RunOutput), ("agent3", Agent3RunOutput))}
        if run.coordination.quote_links and run.coordination.quote_source_result_id != run.state.agents["agent1"].current_result_id:
            coord = run.coordination.model_copy(deep=True)
            coord.quote_links = {}
            coord.quote_source_result_id = None
            run = self._save(run, coord)
        # Publish mandatory identity questions after independent work finishes: the
        # persistence contract intentionally pauses the entire run on a blocking question.
        # Never turn that question optional to work around the contract.
        reconcile_outputs = dict(outputs)
        if outputs["agent1"]:
            reconcile_outputs["agent1"] = analyzable_output(outputs["agent1"])
        run = (self._clarify(run, reconcile_outputs, defer_targets=True) if settings.supervisor_clarifier_enabled
               else self._questions(run, reconcile_outputs))
        run = self._publish_reply_questions(run, outputs["agent1"])
        if run.state.status in ("WAITING_INPUT", "WAITING_PM_REVIEW"):
            return {"status": "waiting_input" if run.state.status == "WAITING_INPUT" else "waiting_final_review", "run": run}
        if run.coordination.hold_reason:
            return {"status": "waiting", "reason": run.coordination.hold_reason, "run": run}
        if active_executions(run.executions):
            return {"status": "running", "run": run}
        if run.coordination.segment_steps >= 12:
            coord = run.coordination.model_copy(deep=True)
            coord.hold_reason = "연속 실행 12회 한도에 도달했습니다. 진행 내용을 확인해 주세요."
            return {"status": "waiting", "run": self._save(run, coord), "reason": coord.hold_reason}
        original, inp = self._inputs(run)
        a1, a2, a3 = (outputs[stage] for stage in ("agent1", "agent2", "agent3"))
        if not a1:
            return self._execute(run, "analyze_request", lambda: self._analyze(inp))
        blocked = blocked_target_ids(a1)
        # "Unknown" does not identify the deferred target and must not invalidate
        # the independent scope/estimate already completed for clear items.
        unknown_targets = {qid for q in run.coordination.questions
                           if (required_target(q.stage, q.slot or q.field)
                               or any(required_target(b.stage, b.slot) for b in q.bindings)) and
                           (q.disposition == "unknown" or
                            " ".join((q.answer or "").split()).casefold() in UNKNOWN_ANSWERS)
                           for qid in [q.question_id, *(b.question_id for b in q.bindings)]}
        if blocked and unknown_targets:
            inp = inp.model_copy(update={"answers": [a for a in inp.answers if a.question_id not in unknown_targets]})
        safe_a1 = analyzable_output(a1)
        if settings.supervisor_clarification_gate_enabled:
            from app.orchestration.clarification_gate import blocked_items
            blocked |= blocked_items(run.coordination)
            safe_a1 = safe_a1.model_copy(update={"items": [i for i in safe_a1.items if i.item_id not in blocked]}, deep=True)
        items = [i for i in safe_a1.items if i.item_type not in ("constraint", "deadline", "dependency")]
        # 회의 일정 조율(schedule)은 산정 조건이 아니라 PM 회신 대상이다 (#208)
        constraints = [i for i in safe_a1.items if i not in items and i.intent != "schedule"]

        def wait_for_targets():
            waiting = (self._clarify(run, outputs) if settings.supervisor_clarifier_enabled
                       else self._questions(run, outputs))
            from app.orchestration.clarification_gate import blocked_items
            still_blocked = blocked_target_ids(a1) | (blocked_items(waiting.coordination)
                if settings.supervisor_clarification_gate_enabled else set())
            if (settings.supervisor_clarification_gate_enabled and not still_blocked
                    and waiting.state.status == 'RUNNING' and not waiting.coordination.hold_reason
                    and not any(q.blocking and q.status == 'open' for q in waiting.coordination.questions)):
                # Final clarification can resolve/defer differently from the earlier
                # pass. Do not leave a run waiting on the now-obsolete blocked set.
                return {'status': 'ready', 'action': None, 'run': waiting,
                        'reason': '확인 상태가 해소되어 가능한 분석을 계속합니다.'}
            status = "waiting_input" if waiting.state.status == "WAITING_INPUT" else "waiting"
            reason = waiting.coordination.hold_reason
            if not reason:
                deferred = [a.text for a in waiting.coordination.assumptions
                            if a.slot.startswith("gate:DEFER:item:")] if not blocked_target_ids(a1) else []
                reason = (("확인이 필요한 조건이 남아 일부 항목의 분석을 보류했어요: " + " / ".join(deferred)
                           + " 확인한 뒤 AI 재분석을 눌러 주세요.") if deferred else
                          "어떤 화면·기능인지 알려주시면 이 항목을 분석할게요. 확인 전에는 산정에 포함하지 않아요.")
            if status == "waiting" and waiting.state.status in ("RUNNING", "QUEUED") \
                    and not waiting.coordination.hold_reason:
                # 보류 사유를 저장하지 않으면 실행이 RUNNING으로 남아 백엔드 복구 작업이
                # 같은 대기를 30초마다 다시 요청한다 (#205, #102와 같은 종류).
                coord = waiting.coordination.model_copy(deep=True)
                coord.hold_reason = reason
                waiting = self._save(waiting, coord)
            return {"status": status, "reason": reason, "run": waiting}

        remaining_work = [i for i in items if i.intent != "estimate_request"]
        if blocked and not remaining_work:
            if run.state.agents["agent1"].stale:
                return self._execute(run, "analyze_request", lambda: self._analyze(inp))
            return wait_for_targets()
        ids = {i.item_id for i in items}
        scope_ids = {i.item_id for i in items if is_scope_target(i)}
        assessed = {a.item_id for a in a2.assessments} if a2 else set()
        if a2:
            check = Agent2CaseSnapshot(state_revision=0, context=inp.context, message_text=inp.message_text,
                a1_result_id=run.state.agents["agent1"].current_result_id, items=items,
                constraints=constraints, answers=scope_answers(inp.answers, run.coordination.questions))
            assessed &= {i.item_id for i in items if a2.input_item_hashes.get(i.item_id) == check.item_hash(i)}
        quote_ids = {i.item_id for i in items if i.intent == "estimate_request"}
        unlinked = quote_ids - run.coordination.quote_links.keys()
        a1_current = run.state.agents["agent1"].status == "COMPLETED" and not run.state.agents["agent1"].stale
        a2_current = bool(a1_current and a2 and scope_ids <= assessed and not run.state.agents["agent2"].stale
                          and run.state.agents["agent2"].status == "COMPLETED")
        a3_current = bool(a2_current and a3 and a3.source and not run.state.agents["agent3"].stale
                          and run.state.agents["agent3"].status == "COMPLETED")
        if a3_current and a3.source:
            a3_current = not any(blocked & set(e.item_ids) for e in a3.estimates)
            a3_current = a3_current and (a3.source.rate_card_id == original.rate_card_id
                          and a3.source.calculation_context_revision == original.calculation_context_revision
                          and a3.source.rate_hash == _rate_hash(original.rate_card_id)
                          and a3.source.effort_hash == _hash(effort_standard(rate_cards()[original.rate_card_id]))
                          and a3.source.a1_result_id == run.state.agents["agent1"].current_result_id
                          and a3.source.a2_result_id == run.state.agents["agent2"].current_result_id
                          and a3.source.answer_ids == [a.answer_id for a in inp.answers]
                          and a3.source.pm_judgments == dict(run.coordination.pm_judgments)
                          and sorted(set(a3.source.conditional_item_ids)) == sorted(set(run.coordination.conditional_item_ids))
                          and a3.source.quote_links == run.coordination.quote_links)

        # The Gate decision, not the Agent's raw report, decides whether a need still blocks.
        a3_stored = a3
        stored_differs = False
        if a3_current:
            a3, stored_differs = self._effective_impact(run, a2, a3)

        evidence_retry = {
            i for i in scope_ids
            if a3_current and any(n.kind == "more_evidence" and n.blocking and i in n.item_ids for n in a3.needs)
            and self._attempts(run, i) < 1
        }
        eligible = {i for i in scope_ids if not a2_current or i not in assessed} | evidence_retry
        evidence_recheck_pending = bool(a2_current and scope_ids <= assessed and evidence_retry)

        def _hold_draft(reason):
            """초안을 열람 가능 상태로 저장하고 PM/고객 확인 후 재분석할 때까지 대기한다."""
            coord = run.coordination.model_copy(deep=True)
            coord.draft_ready = True
            coord.hold_reason = reason
            return {"status": "waiting", "reason": coord.hold_reason, "run": self._save(run, coord)}

        if a3_current and a3.documents and blocked:
            return wait_for_targets()
        if a3_current and a3.documents and not evidence_recheck_pending:
            if settings.supervisor_clarification_gate_enabled:
                from app.orchestration.clarification_gate import finalization_pending, FINAL_HOLD
                if finalization_pending(run.coordination):
                    return _hold_draft(FINAL_HOLD)
            grade_pending = has_unresolved_effort_questions(a3, RATE_GRADE_PREFIX)
            if grade_pending or has_unresolved_effort_questions(a3):
                return _hold_draft("투입 인력 등급을 확인한 뒤 AI 재분석을 진행해 주세요." if grade_pending else
                                   "추가 공수에 영향을 주는 조건을 확인한 뒤 AI 재분석을 진행해 주세요.")
        if a3_current and a3.documents and (settings.supervisor_draft_mode or not any(n.blocking for n in a3.needs)):
            try:
                self._validate_review_pricing(a3)
            except InvalidStateTransition:
                if not settings.supervisor_draft_mode:
                    raise
                # 초안 모드: 금액을 계산하지 못한 초안은 최종 검토로 넘기지 않고, PM이 할 일을 알려 주며 멈춘다
                return _hold_draft("산정 기준이 부족해 금액을 계산하지 못했습니다. "
                                   "확인 필요 사항에 답하거나 판단을 수정한 뒤 AI 재분석을 눌러 주세요.")
            if settings.supervisor_draft_mode and (
                a3.status not in ("IMPACT_DRAFT_READY", "NOT_REQUIRED")
                or any(n.blocking for n in a3.needs)
            ):
                # 초안 모드: client_input 등 차단된 확인 필요 사항이 남아 있으면 request_final_review가
                # InvalidStateTransition(Agent 3 still requires input)으로 거부하므로 초안만 열어 두고 대기한다.
                return _hold_draft("확인 필요 사항에 답하거나 판단을 수정한 뒤 AI 재분석을 눌러 주세요.")
            if stored_differs:
                # The stored draft predates a Gate decision that settled one of its needs. Backend
                # final review reads the stored needs, so re-commit the documents with them first.
                from app.orchestration.decision import agent3_document_kind
                redraft = Decision(action="draft_documents", args={"item_ids": sorted(ids),
                    "kind": agent3_document_kind(a3, policy=settings.clarification_policy_v2_enabled)},
                    reason="확인 상태가 반영된 산정으로 문서 초안을 다시 작성합니다.")
                return self._execute(run, "draft_documents", lambda: self._impact(
                    run, inp, original.rate_card_id, a1, a2, a3_stored, items, constraints, redraft), counted=True)
            if not run.coordination.draft_ready:
                ready = run.coordination.model_copy(deep=True)
                ready.draft_ready = True
                run = self._save(run, ready)
            target = ReviewBundle(result_ids={s: a.current_result_id for s, a in run.state.agents.items()},
                document_fingerprint=payload_fingerprint({k: v.model_dump(mode="json") for k, v in a3.documents.items()}))
            try:
                self.state.request_final_review(self._request(RequestFinalReview, run, bundle=target))
            except RunCalculationConfirmationRequired:
                return _hold_draft("별도 항목의 원가를 입력한 뒤 AI 재분석을 진행해 주세요.")
            return {"status": "waiting_final_review", "run": self.state.get_coordinated_run(run_id)}
        if not ids and a1_current:
            from app.orchestration.todos import reply_label
            coord = run.coordination.model_copy(deep=True)
            # 회신 항목만 있으면 범위 분석·산정 없이 PM 회신으로 답장을 만든다 (조회 시 합성, #208)
            coord.hold_reason = ("회신 항목만 있어 범위 분석·산정을 생략했습니다."
                                 if any(reply_label(i) for i in safe_a1.items) else "분석할 요청 항목이 없습니다.")
            return {"status": "waiting", "run": self._save(run, coord)}
        conditional_ids = set(run.coordination.conditional_item_ids)
        targets = {i.item_id for i in items if i.intent == "change_request" or
                   (i.intent == "confirmation" and (i.conditional_followup or i.item_id in conditional_ids))}
        targets.update(i for linked in run.coordination.quote_links.values() for i in linked)
        targets -= blocked
        allowed = {"hold"}
        if not a1_current:
            allowed.add("analyze_request")
        else:
            if eligible:
                allowed.add("assess_scope")
            if unlinked:
                allowed.add("link_quote")
            if a2_current and scope_ids <= assessed and not unlinked:
                if not a3_current:
                    allowed.add("estimate_impact") if targets else allowed.add("draft_documents")
                elif not eligible and (settings.supervisor_draft_mode or not any(n.blocking for n in a3.needs)):
                    allowed.add("draft_documents")
        if settings.clarification_policy_v2_enabled:
            from app.orchestration.clarification_gate import _hash as policy_hash
            # A committed result with identical inputs is not new investigation.
            # Persist the exact semantic state when selecting a worker; suppress
            # only repeats, not a result made stale by new answers or baseline.
            action_state = {"input": inp.model_dump(mode="json"), "rate": original.rate_card_id,
                "calculation_revision": original.calculation_context_revision,
                "scope": a2.model_dump(mode="json", exclude={"meta"}) if a2 else None,
                "impact": a3.model_dump(mode="json", exclude={"meta", "documents", "source"}) if a3 else None,
                "judgments": run.coordination.pm_judgments, "links": run.coordination.quote_links}
            action_keys = {action: "action-" + policy_hash([action, action_state])
                           for action in allowed if action != "hold"}
            allowed -= {action for action, key in action_keys.items() if run.coordination.research_attempts.get(key)}
            if allowed == {"hold"}:
                coord = run.coordination.model_copy(deep=True)
                coord.hold_reason = "새 정보나 실행 가능한 상태 변화가 없어 재호출을 보류합니다."
                return {"status": "waiting", "reason": coord.hold_reason, "run": self._save(run, coord)}
        if not a2 and not scope_ids:
            return self._execute(run, "assess_scope", lambda: Agent2RunOutput(
                context=inp.context, status="READY_FOR_REVIEW", assessments=[]))
        effective_scope = with_pm_judgments(a2, run.coordination.pm_judgments) if a2 else None
        summary = {"items": [i.model_dump(mode="json") for i in items], "message_text": inp.message_text,
            "scope": effective_scope.model_dump(mode="json") if effective_scope else None,
            "pm_judgments": dict(run.coordination.pm_judgments),
            "unconfirmed_scope_item_ids": sorted(i for i in scope_ids if i not in run.coordination.pm_judgments),
            "impact": a3.model_dump(mode="json") if a3 else None, "impact_stale": bool(a3 and not a3_current),
            "needs": [n.model_dump() for n in a3.needs] if a3_current else [],
            "conditional_item_ids": sorted(conditional_ids),
            "answers": [a.model_dump(mode="json") for a in inp.answers],
            "quote_links": run.coordination.quote_links, "answer_pending_review": bool(a2 and not a2_current)}
        coord = run.coordination.model_copy(deep=True)
        coord.segment_steps += 1
        run = self._save(run, coord)
        from app.core.event_log import emit_event
        decision_fallback = False
        parent_stage = (
            "estimate_impact"
            if a3_current
            else "assess_scope"
            if a2_current
            else "analyze_request"
            if a1_current
            else "accepted"
        )
        decision_started = time.perf_counter()
        decision_call_id = f"decision-{run.state.state_revision}"
        with progress_scope(
            stage_id="supervisor_decision",
            agent_id="supervisor",
            agent_execution_id=f"decision-{run.state.state_revision}",
            attempt=1,
            parent_stage_id=parent_stage,
        ):
            emit_progress(
                "decision_start",
                "Zipper 에이전트가 지금까지의 결과를 바탕으로 다음 작업을 판단중이에요.",
                icon_type="analysis",
                status="running",
                tool_call_id=decision_call_id,
            )
            try:
                choice = choose_action(self.llm, state_summary=summary, allowed_actions=allowed, item_ids=ids,
                    scope_item_ids=eligible, assessed_item_ids=assessed, estimate_item_ids=targets,
                    unlinked_quote_ids=unlinked, all_scope_item_ids=scope_ids)
            except (InvalidDecision, AgentFailure):
                # 모델 스키마/ToolUse 오류(예: Bedrock ModelErrorException)가 발생해도 RUNNING 상태로 방치하지 않고
                # 결정적 fallback 또는 대기(waiting) 상태로 안전하게 전환한다.
                decision_fallback = True
                emit_progress(
                    "decision_retry",
                    "Zipper 에이전트가 다음 작업 조건을 다시 검증하며 판단중이에요.",
                    icon_type="analysis",
                    status="retrying",
                    tool_call_id=decision_call_id,
                )
                if "link_quote" in allowed and len(unlinked) == 1 and len(scope_ids) == 1:
                    choice = Decision(action="link_quote",
                        args={"quote_item_id": next(iter(unlinked)), "item_ids": sorted(scope_ids)},
                        reason="유일한 견적 요청과 기능 항목을 연결합니다.")
                elif allowed == {"hold", "estimate_impact"} and not a3_current and targets:
                    choice = Decision(action="estimate_impact", args={"item_ids": sorted(targets)},
                        reason="범위 검토 및 견적 연결이 완료되어 영향 산정을 진행합니다.")
                elif allowed == {"hold", "draft_documents"}:
                    from app.orchestration.decision import agent3_document_kind
                    kind = agent3_document_kind(a3, policy=settings.clarification_policy_v2_enabled)
                    choice = Decision(action="draft_documents", args={"item_ids": sorted(ids), "kind": kind},
                        reason="산정이 완료되어 고객 전달 문서 초안을 작성합니다." if kind == "bundle"
                        else "산정 불가·미확정 범위와 사유를 알리는 초안을 작성합니다.")
                else:
                    emit_progress(
                        "decision_done",
                        "다음 작업을 자동 선택하지 못해 담당자 확인 대기로 전환했어요.",
                        icon_type="analysis",
                        status="failed",
                        tool_call_id=decision_call_id,
                        duration_ms=round((time.perf_counter() - decision_started) * 1000),
                    )
                    emit_event(
                        "decision",
                        {
                            "action": "hold",
                            "recovery_mode": "fallback_hold",
                            "draft_ready": run.coordination.draft_ready,
                            "pending_questions": len(run.coordination.questions),
                            "allowed_actions": sorted(allowed),
                            "reason": "총괄의 다음 작업 선택을 검증하지 못했습니다.",
                        },
                        run_id=run_id,
                    )
                    run = self.state.get_coordinated_run(run_id)
                    coord = run.coordination.model_copy(deep=True)
                    coord.hold_reason = "총괄의 다음 작업 선택을 검증하지 못했습니다. 진행 내용을 확인해 주세요."
                    return {"status": "waiting", "reason": coord.hold_reason, "run": self._save(run, coord)}
            emit_progress(
                "decision_done",
                "Zipper 에이전트가 다음 실행 단계를 결정했어요.",
                icon_type="analysis",
                status="completed",
                tool_call_id=decision_call_id,
                result_summary={"action": choice.action},
                duration_ms=round((time.perf_counter() - decision_started) * 1000),
            )
        emit_event(
            "decision",
            {
                "action": choice.action,
                "recovery_mode": "fallback_applied" if decision_fallback else "none",
                "draft_ready": run.coordination.draft_ready,
                "pending_questions": len(run.coordination.questions),
                "allowed_actions": sorted(allowed),
                "reason": choice.reason,
            },
            run_id=run_id,
        )
        fresh = self.state.get_coordinated_run(run_id)
        signature = lambda r: [r.state.agents, r.coordination.questions, r.coordination.quote_links,
                               r.coordination.conditional_item_ids, r.coordination.answers, r.coordination.hold_reason]
        if signature(fresh) != signature(run):
            raise StateRevisionConflict("총괄 판단 중 실행 상태가 변경되었습니다.", run_id=run_id)
        run, coord = fresh, fresh.coordination.model_copy(deep=True)
        if settings.clarification_policy_v2_enabled and choice.action in action_keys:
            coord.research_attempts[action_keys[choice.action]] = 1
            run = self._save(run, coord)
            coord = run.coordination.model_copy(deep=True)
        if choice.action == "hold":
            coord.hold_reason = choice.reason
            return {"status": "waiting", "reason": choice.reason, "run": self._save(run, coord)}
        if choice.action == "link_quote":
            qid, linked = choice.args["quote_item_id"], choice.args["item_ids"]
            if qid not in unlinked or len(linked) != len(set(linked)) or not set(linked) <= scope_ids:
                raise InvalidStateTransition("Invalid quote targets", run_id=run_id)
            if linked:
                coord.quote_links[qid] = linked
                coord.quote_source_result_id = run.state.agents["agent1"].current_result_id
            else:
                existing_q = next((q for q in coord.questions if q.question_id == f"quote-{qid}"), None)
                if existing_q is not None:
                    if existing_q.disposition == "unknown":
                        hold_unknown_answer(coord, existing_q)
                    else:
                        coord.hold_reason = "견적 대상을 확인하지 못했습니다. 담당자 검토가 필요합니다."
                    return {"status": "waiting", "reason": coord.hold_reason, "run": self._save(run, coord)}
                if len(coord.questions) >= 4:
                    coord.hold_reason = "추가 질문 한도에 도달했습니다. 견적 대상을 확인해 주세요."
                    return {"status": "waiting", "run": self._save(run, coord)}
                # 선택지는 최대 3개(+기타). 대상이 더 많으면 직접 입력으로 받는다.
                coord.questions.append(PMQuestion(question_id=f"quote-{qid}", item_ids=[qid],
                    field="quote_target", text="어떤 요청 항목의 견적인가요?",
                    reason="견적 요청이 어느 변경 요청에 대한 것인지 알아야 산정 대상을 정할 수 있습니다.",
                    choices=sorted(scope_ids) if len(scope_ids) <= MAX_QUESTION_CHOICES else []))
            return {"status": "ready" if linked else "waiting_input", "action": "link_quote", "run": self._save(run, coord)}
        if choice.action == "analyze_request":
            worker = lambda: self._analyze(inp)
        elif choice.action == "assess_scope":
            if a2_current:
                for item in choice.args["item_ids"]:
                    key = self._research_key(run, item)
                    coord.research_attempts[key] = coord.research_attempts.get(key, 0) + 1
                run = self._save(run, coord)
            worker = lambda: self._scope(run, inp, a1, a2, items, constraints, choice)
        else:
            worker = lambda: self._impact(run, inp, original.rate_card_id, a1, a2, a3_stored, items, constraints, choice)
        return self._execute(run, choice.action, worker, counted=True)

    def _execute(self, run, action, worker, *, counted=False):
        import time
        from app.core.event_log import emit_event, error_payload

        if not counted:
            coord = run.coordination.model_copy(deep=True)
            coord.segment_steps += 1
            run = self._save(run, coord)
        stage = {"analyze_request": "agent1", "assess_scope": "agent2"}.get(action, "agent3")
        is_recheck = action == "assess_scope" and bool(run.state.agents["agent2"].current_result_id)
        stage_id = "assess_scope_retry" if is_recheck else action
        execution_id = uuid4().hex
        attempt = (run.state.agents[stage].result_revision or 0) + 1
        from app.orchestration.progress import record_activity
        activity = {"analyze_request": ("Agent 1", "고객 요청을 읽고 항목으로 정리하고 있습니다"),
                    "assess_scope": ("Agent 2", "요청 범위와 계약 근거를 검토하고 있습니다"),
                    "estimate_impact": ("Agent 3", "작업과 공수를 산정하고 있습니다"),
                    "draft_documents": ("Agent 3", "고객에게 전달할 문서 초안을 작성하고 있습니다")}
        record_activity(*activity[action])
        started = time.perf_counter()
        emit_event(
            "step",
            {"phase": "start", "stage": stage, "action": action, "expected_revision": run.state.state_revision},
            run_id=run.state.run_id,
        )
        start_meta = {
            "analyze_request": ("document", "고객 요청 원문을 분석하고 있어요."),
            "assess_scope": ("compare" if is_recheck else "search",
                             "추가 근거를 바탕으로 계약 범위를 재검토하고 있어요." if is_recheck else "관련 계약 문서와 기준선 근거를 검토하고 있어요."),
            "estimate_impact": ("analysis", "조회한 이력과 기준선을 바탕으로 영향·공수를 산정하고 있어요."),
            "draft_documents": ("pen", "계약 검토 결과와 안내·합의 문서 초안을 정리하고 있어요."),
        }[action]
        with progress_scope(
            stage_id=stage_id,
            agent_id=stage,
            agent_execution_id=execution_id,
            attempt=attempt,
            recheck=is_recheck,
        ):
            emit_progress("agent_start", start_meta[1], icon_type=start_meta[0], status="running")
            try:
                receipt = self.runner.execute(run.state.run_id, stage, worker, expected_revision=run.state.state_revision)
            except BaseException as exc:
                emit_progress(
                    "agent_error",
                    f"{stage} 단계 실행 중 오류가 발생했어요.",
                    icon_type=start_meta[0],
                    status="failed",
                    duration_ms=round((time.perf_counter() - started) * 1000),
                )
                emit_event(
                    "step",
                    {
                        "phase": "error",
                        "stage": stage,
                        "action": action,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                        **error_payload(exc),
                    },
                    run_id=run.state.run_id,
                )
                raise
            emit_progress(
                "agent_done",
                f"{start_meta[1].replace('있어요.', '완료했어요.')}",
                icon_type=start_meta[0],
                status="completed",
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
        emit_event(
            "step",
            {
                "phase": "done",
                "stage": stage,
                "action": action,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            },
            run_id=run.state.run_id,
        )
        return {"status": "ready", "action": action, "receipt": receipt,
                "run": self.state.get_coordinated_run(run.state.run_id)}

    def _scope(self, run, inp, a1, a2, items, constraints, choice):
        previous = _as(Agent2Output, a2.model_dump()) if a2 else None
        if previous:
            valid = {i.item_id for i in items if is_scope_target(i)}
            previous.assessments = [a for a in previous.assessments if a.item_id in valid]
            previous.questions = [q for q in previous.questions if set(q.item_ids) <= valid]
        snap = Agent2CaseSnapshot(state_revision=0, context=inp.context, message_text=inp.message_text,
            a1_result_id=run.state.agents["agent1"].current_result_id, items=items, constraints=constraints,
            answers=scope_answers(inp.answers, run.coordination.questions), a2_result=previous,
            a2_item_hashes=a2.input_item_hashes if a2 else {})
        local = SharedToolState(snap, inp, self.state.get_inputs(run.state.run_id).rate_card_id)
        result = Agent2OrchestratorAdapter(
            local.port("agent2"), lambda _: self.agents.agent2, propagate_dlp_hold=True
        ).execute(
            inp.context.case_id, 0, uuid4().hex, choice.model_dump())
        if result.status == "error":
            raise InvalidStateTransition(result.error.message if result.error else "Agent 2 tool failed")
        return Agent2RunOutput(**local.a2.a2_result.model_dump(), input_item_hashes=local.a2.a2_item_hashes)

    def _analyze(self, inp):
        output = self.agents.agent1.run(inp)
        if output.error:
            raise AgentFailure(output.error)
        if output.context != inp.context:
            raise InvalidStateTransition("Agent 1 returned a different request context")
        guard_call_id = f"a1-guard-{uuid4().hex[:12]}"
        guard_started = time.perf_counter()
        emit_progress(
            "agent1_target_guard",
            "모호한 요청이나 추가 확인이 필요한 사항이 있는지 점검하고 있어요.",
            icon_type="document",
            status="running",
            tool_call_id=guard_call_id,
        )
        checked = ensure_target_questions(inp, output)
        emit_progress(
            "agent1_target_guard",
            f"검토할 요청 항목 {len(checked.items)}건을 추출했어요.",
            icon_type="document",
            status="completed",
            tool_call_id=guard_call_id,
            result_summary={"count": len(checked.items)},
            duration_ms=round((time.perf_counter() - guard_started) * 1000),
        )
        return checked

    def _agent3_input(self, inp, a1, a2, rate, links, a1_id, calculation_context=None, pm_judgments=None,
                      conditional_item_ids=(), blocked_ids=()):
        a1 = analyzable_output(a1)
        if blocked_ids:
            a1 = a1.model_copy(update={"items": [i for i in a1.items if i.item_id not in set(blocked_ids)]}, deep=True)
        items = [i for i in a1.items if i.item_type not in ("constraint", "deadline", "dependency")]
        constraints = [i for i in a1.items if i not in items and i.intent != "schedule"]
        ids = {i.item_id for i in items}
        a2 = a2.model_copy(deep=True)
        a2.assessments = [a for a in a2.assessments if a.item_id in ids]
        a2.questions = [q for q in a2.questions if not q.item_ids or set(q.item_ids) <= ids]
        links = {qid: targets for qid, targets in links.items() if qid in ids and set(targets) <= ids}
        conditional_set = {str(item_id) for item_id in (conditional_item_ids or ())}
        effective_conditional = sorted(
            (conditional_set & {i.item_id for i in items})
            | {i.item_id for i in items if i.intent == "confirmation" and i.conditional_followup}
        )
        result = Agent3CaseSnapshot(state_revision=0, a1_input=inp, a1_result_id=a1_id,
            items=items, constraints=constraints, a2_result=with_pm_judgments(_as(Agent2Output, a2.model_dump()), pm_judgments),
            rate_card_id=rate, answers=inp.answers, quote_links=links,
            conditional_item_ids=effective_conditional).input()
        if calculation_context is not None:
            result.workbook_source_pinned = True
            if calculation_context.workbook_document_version_id:
                result.workbook_source = WorkbookReference(
                    document_version_id=calculation_context.workbook_document_version_id,
                    sha256=calculation_context.workbook_sha256)
        return result

    def _probe_activity(self, current):
        """처음 산정할 때만 진행 자료를 조사해 고정한다. 조회 방식이 없으면 None (자료 없이 산정)."""
        from datetime import datetime, timezone
        from app.agents.agent3.activity_probe import ActivityProbe
        from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools
        from app.integrations.work_activity.factory import build_work_activity_source
        from app.integrations.work_activity.models import WorkActivitySnapshot
        from app.orchestration.progress import record_activity
        try:
            actor = getattr(self.state, "_actor", None)
            source = build_work_activity_source(settings, project_id=current.context.project_id, actor_member_id=actor)
        except WorkActivityError as err:
            return WorkActivitySnapshot.build(fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                              unavailable_reason=f"진행 자료를 조회하지 못했습니다: {err.message}")
        if source is None:
            return None
        record_activity("Agent 3", "Jira 진행 상황을 조회하고 있습니다")
        targets = [{"number": n, "text": item.text} for n, item in enumerate(current.targets(), 1)]
        return ActivityProbe(self.llm, WorkActivityTools(source), batch_size=settings.agent3_probe_batch_size).run(targets, project_id=current.context.project_id)

    def _impact(self, run, inp, rate, a1, a2, old, items, constraints, choice):
        blocked = blocked_target_ids(a1)
        if settings.supervisor_clarification_gate_enabled:
            from app.orchestration.clarification_gate import blocked_items
            blocked |= blocked_items(run.coordination)
        if set(choice.args.get("item_ids", [])) & blocked:
            raise InvalidStateTransition("대상이 확인되지 않은 항목은 산정할 수 없습니다.", run_id=run.state.run_id)
        tools = Agent3Orchestration(self.agents.agent3, draft_llm=self.draft_llm,
                                    need_policy=self._need_policy(run.coordination))
        run_inputs = self.state.get_inputs(run.state.run_id)
        current = self._agent3_input(inp, a1, a2, rate, run.coordination.quote_links,
                                     run.state.agents["agent1"].current_result_id, run_inputs.calculation_context,
                                     pm_judgments=run.coordination.pm_judgments,
                                     conditional_item_ids=run.coordination.conditional_item_ids,
                                     blocked_ids=blocked)
        # 진행 자료는 처음 산정 때 고정한 스냅샷을 재산정에서도 그대로 쓴다 (조회는 D단계 조사 단계에서 채운다)
        current.work_activity = old.work_activity if old else None
        if current.work_activity is None and choice.action == "estimate_impact":
            current.work_activity = self._probe_activity(current)
        view, previous = None, None
        context_changed = False
        if old and old.source:
            source = old.source
            previous_a1 = _as(Agent1Output, self.state.get_result(run.state.run_id, source.a1_result_id).result_payload)
            previous_a2 = _as(Agent2RunOutput, self.state.get_result(run.state.run_id, source.a2_result_id).result_payload)
            previous_inp = inp.model_copy(update={"answers": [a for a in inp.answers if a.answer_id in source.answer_ids]}, deep=True)
            previous = self._agent3_input(previous_inp, previous_a1, previous_a2, source.rate_card_id,
                                          source.quote_links, source.a1_result_id, pm_judgments=source.pm_judgments,
                                          conditional_item_ids=source.conditional_item_ids)
            previous.workbook_source_pinned = source.workbook_source_pinned
            previous.workbook_source = source.workbook_source
            previous.work_activity = old.work_activity
            context_changed = (source.rate_card_id != rate
                or source.calculation_context_revision != run_inputs.calculation_context_revision
                or previous.workbook_source_pinned != current.workbook_source_pinned
                or previous.workbook_source != current.workbook_source)
            if not context_changed and source.rate_hash == _rate_hash(rate) and source.effort_hash == _hash(effort_standard(rate_cards()[rate])):
                try:
                    view = tools.restore_result(previous, _as(ProvisionalAgent3Output, old.model_dump()).model_dump(),
                        {k: d.model_dump(mode="json") for k, d in old.documents.items()},
                        rate_hash=source.rate_hash, effort_hash=source.effort_hash)
                except WorkflowConflict:
                    # 저장된 산정을 그때의 입력으로 재구성하지 못하면(예: 산정 출처에 PM 판단이 기록되기 전 결과)
                    # 재사용하지 않고 처음부터 다시 산정한다. 실행을 실패시키지 않는다
                    view, previous = None, None
        if choice.action == "estimate_impact":
            selected = set(choice.args["item_ids"])
            if context_changed:
                selected = set(current.target_item_ids)
            if not view or selected == set(current.target_item_ids):
                if selected != set(current.target_item_ids):
                    raise InvalidStateTransition("First estimation requires all targets")
                view = tools.estimate_impact(current, previous_pricing=old.pricing if old else None)
            else:
                try:
                    view = tools.reestimate(view["session_id"], Reestimate(state_revision=view["state_revision"],
                        input=current, item_ids=choice.args["item_ids"]))
                except FullReestimationRequired:
                    # 답변·판단처럼 요청 전체에 걸린 입력이 바뀌면 일부 항목만 다시 산정할 수 없다(재분석에서 흔함).
                    # 실행을 실패시키지 않고 전체 항목을 다시 산정한다
                    view = tools.estimate_impact(current, previous_pricing=old.pricing if old else None)
        else:
            if view and previous != current:
                # 산정 뒤 입력이 바뀌었다(예: 확인 게이트가 산정한 대상 항목을 고객 확인 대기로 막음).
                # 저장된 산정은 현재 입력과 맞지 않으므로 쓰지 않고 현재 입력으로 다시 산정한 뒤 문서를 만든다
                log.warning("산정 뒤 입력이 바뀌어 다시 산정: run=%s targets %s -> %s", run.state.run_id,
                            previous.target_item_ids, current.target_item_ids)
                view = None
            if not view:
                # 재사용할 산정이 없으면(복원 실패 포함) 현재 입력으로 다시 산정한 뒤 문서를 만든다
                with progress_scope(stage_id="estimate_impact"):
                    view = tools.estimate_impact(current, previous_pricing=old.pricing if old else None)
            from app.orchestration.decision import agent3_document_kind
            view = tools.draft_documents(view["session_id"], DraftDocuments(state_revision=view["state_revision"],
                kind=agent3_document_kind(view["impact"], policy=settings.clarification_policy_v2_enabled)))
        raw = dict(view["impact"])
        raw["needs"], raw["documents"] = view["needs"], view["documents"]
        if any(n["blocking"] for n in view["needs"]):
            raw["status"] = "NEEDS_INPUT"
        raw["work_activity"] = current.work_activity.model_dump(mode="json") if current.work_activity else None
        validated = Agent3RunOutput.model_validate(raw)
        if self._need_policy(run.coordination):
            from app.agents.agent3.orchestration import settled_status
            from app.orchestration.clarification_gate import effective_questions
            relaxed_questions, q_changed = effective_questions(run.coordination, validated.questions, stage="agent3")
            if q_changed:
                validated.questions = relaxed_questions
            validated.status = settled_status(validated)
        if view.get("need_audit"):
            # The need itself stays in the result (meta.debug is not persisted); the original
            # blocking report and the Gate record that settled it go to the event log.
            from app.core.event_log import emit_event
            emit_event("clarification_need_overrides", {"overrides": view["need_audit"]}, run_id=run.state.run_id)
        validated.source = Agent3Source(a1_result_id=run.state.agents["agent1"].current_result_id,
            a2_result_id=run.state.agents["agent2"].current_result_id, answer_ids=[a.answer_id for a in inp.answers],
            rate_card_id=rate, quote_links=run.coordination.quote_links, rate_hash=_rate_hash(rate),
            effort_hash=_hash(effort_standard(rate_cards()[rate])), effort_prompt_version=prompt_version_for_card(rate_cards()[rate]),
            policy_hash=(validated.pricing.policy_hash if validated.pricing else None),
            pm_edit_id=old.source.pm_edit_id if old and old.source else None,
            calculation_context_revision=run_inputs.calculation_context_revision,
            workbook_source_pinned=current.workbook_source_pinned,
            workbook_source=current.workbook_source,
            pm_judgments=dict(run.coordination.pm_judgments),
            conditional_item_ids=sorted(set(run.coordination.conditional_item_ids)),
            activity_snapshot_hash=current.work_activity.snapshot_hash if current.work_activity else None)
        return validated

    def answer(self, request: AnswerQuestion):
        return self.state.answer_question(request)

    def run(self, run_id, *, expected_revision=None):
        """Continue automatically until a real question/review/hold or the step cap."""
        events = []
        with self._progress_context(run_id):
            for index in range(13):
                outcome = self.step(run_id, expected_revision=expected_revision if index == 0 else None)
                if outcome.get("action"):
                    events.append({"action": outcome["action"], "status": outcome["status"]})
                if outcome["status"] != "ready":
                    return {**outcome, "events": events}
        raise InvalidStateTransition("Supervisor failed to stop at its execution limit", run_id=run_id)

    @staticmethod
    def _validate_review_pricing(output):
        if settings.clarification_policy_v2_enabled:
            from app.orchestration.decision import quote_readiness
            if quote_readiness(output)["state"] in {"partial", "not_estimable"}:
                raise InvalidStateTransition("산정 불가 항목이 남아 있어 견적을 확정할 수 없습니다.")
        try:
            validate_output_pricing(output, require_confirmed=settings.calc_require_confirmed_policy)
        except (ToolInputError, BackendCalcError) as err:
            raise InvalidStateTransition(str(err)) from err

    def review(self, request: FinalReviewDecision):
        run = self.state.get_coordinated_run(request.run_id)
        if request.decision == "approve" and settings.supervisor_clarification_gate_enabled:
            from app.orchestration.clarification_gate import finalization_pending
            if finalization_pending(run.coordination):
                raise InvalidStateTransition("미확정 항목·단가·계약 판단을 먼저 확인해 주세요.", run_id=request.run_id)
        output = self._result(run, "agent3", Agent3RunOutput)
        if request.decision == "approve" and blocked_target_ids(self._result(run, "agent1", Agent1Output)):
            raise InvalidStateTransition("대상이 확인되지 않은 항목이 남아 있습니다.", run_id=request.run_id)
        if request.decision == "approve" and output:
            if has_unresolved_effort_questions(output, RATE_GRADE_PREFIX):
                raise InvalidStateTransition("투입 인력 등급을 확인하고 재산정해 주세요.", run_id=request.run_id)
            if has_unresolved_effort_questions(output):
                raise InvalidStateTransition("추가 공수 조건을 확인하고 재산정해 주세요.", run_id=request.run_id)
            self._validate_review_pricing(output)
        if output and output.source:
            original = self.state.get_inputs(request.run_id)
            if (output.source.rate_card_id != original.rate_card_id
                    or output.source.calculation_context_revision != original.calculation_context_revision
                    or output.source.rate_hash != _rate_hash(output.source.rate_card_id)
                    or output.source.effort_hash != _hash(effort_standard(rate_cards()[output.source.rate_card_id]))):
                raise InvalidStateTransition("산정 기준이 변경되었습니다. 재산정 후 검토해 주세요.", run_id=request.run_id)
        return self.state.final_review(request)

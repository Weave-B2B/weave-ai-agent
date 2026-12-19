"""Agent3 impact proposals using the same structured client as Agent1."""

from collections.abc import Callable
import time
from uuid import uuid4

from app.agents.agent3.contracts import (ProvisionalAgent3Input, ProvisionalLine,
    ProvisionalEstimate, ProvisionalAgent3Output, Agent3Need, ScheduleHint)
from app.agents.agent3.activity_effort import (
    MIN_OUTPUT_TOKENS, activity_evidence, breakdown_text, build_prediction, duplicate_activities, evidence_kinds,
    hours_per_md, review_activities,
)
from app.agents.agent3.draft import (
    Agent3ActivityImpactDraft, Agent3GradedActivityImpactDraft, ProposedActivityLine, ProposedGradedActivityLine,
    Agent3GradedImpactDraft, Agent3ImpactDraft, Agent3WbsImpactDraft, EffortPrediction, ProposedWbsLine,
)
from app.agents.agent3.effort import load_effort_rules, matches_rule as _matches_rule
from app.agents.agent3.effort_questions import RATE_GRADE_PREFIX, effort_questions
from app.agents.agent3.guards import finalize_estimates
from app.agents.agent3.prompts import (
    ACTIVITY_PROMPT_VERSION, EXTENDED_ROLE_PROMPT_VERSION, GRADED_PROMPT_VERSION, PLAN_SYSTEM, PROMPT_VERSION, build_user_prompt, load_prompt,
    PRICING_RULE, available_card_roles, prompt_version_for_card, uses_wbs_estimation,
)
from app.kb.backend_rates import GRADE_LABELS
from app.kb.loader import rate_cards
from app.agents.agent3.wbs_evidence import build_wbs_evidence
from app.agents.base import AgentFailure
from app.agents.outbound_text import guard, failure
from app.llm.client import LlmClient
from app.orchestration.preflight import preflight_a3
from app.orchestration.progress import emit_progress, progress_tool_call
from app.tools.errors import ToolInputError
from app.tools.get_schedule import get_schedule
from app.agents.gaps import gaps_from_output
from schema.schemas import Agent3Input, Agent3Output, AgentError, EffortRule, Estimate, Line, Meta, Question, Schedule


MAX_VALIDATION_RETRIES = 3


def _norm_text(value: str | None) -> str:
    return " ".join((value or "").split())


def _line_effort_signature(line) -> tuple:
    activities = getattr(line, "activities", None)
    if activities is not None:
        return ("activities", tuple((_norm_text(a.name), a.low_hours, a.base_hours, a.high_hours) for a in activities))
    if hasattr(line, "expected_quarters"):
        return ("quarters", line.low_quarters, line.expected_quarters, line.high_quarters)
    return ("legacy", getattr(line, "rule_id", ""), getattr(line, "md", None))


def _prepare_and_validate_shared_works(proposal, *, is_graded: bool) -> tuple[object, list[str], list[dict]]:
    """Expand top-level shared_works into estimate lines and detect any inline shared_work_key conflicts."""
    problems: list[str] = []
    conflicts: list[dict] = []
    shared_works = getattr(proposal, "shared_works", None) or []
    by_key: dict[str, object] = {}
    for sw in shared_works:
        if sw.key in by_key:
            problems.append(f"shared_works에 중복된 key '{sw.key}'가 있습니다. 각 공유 작업은 고유한 key로 한 번만 정의하세요.")
        else:
            by_key[sw.key] = sw

    used_keys: set[str] = set()
    updated = proposal.model_copy(deep=True)
    line_cls = ProposedGradedActivityLine if is_graded else ProposedActivityLine

    for est_idx, est in enumerate(updated.estimates):
        ref_keys = getattr(est, "shared_work_keys", None) or []
        existing_keys = {getattr(l, "shared_work_key", None) for l in est.lines if getattr(l, "shared_work_key", None)}
        for key in ref_keys:
            if key not in by_key:
                problems.append(f"estimate[{est_idx}](items={est.item_numbers})가 참조한 shared_work_keys '{key}'가 shared_works에 없습니다.")
                continue
            used_keys.add(key)
            if key in existing_keys:
                continue
            sw = by_key[key]
            payload = sw.model_dump(exclude={"key"})
            payload["shared_work_key"] = key
            payload["item_numbers"] = list(est.item_numbers)
            est.lines.append(line_cls.model_validate(payload))

    for key in by_key:
        if key not in used_keys:
            problems.append(f"shared_works에 정의된 '{key}'가 어떤 estimate.shared_work_keys에서도 참조되지 않았습니다.")

    seen_inline: dict[str, tuple[int, object]] = {}
    for est_idx, est in enumerate(updated.estimates):
        for line in est.lines:
            key = getattr(line, "shared_work_key", None)
            if not key:
                continue
            if key not in seen_inline:
                seen_inline[key] = (est_idx, line)
                continue
            first_idx, first = seen_inline[key]
            diff_fields: list[str] = []
            if _norm_text(first.task) != _norm_text(line.task):
                diff_fields.append("task")
            if first.role != line.role:
                diff_fields.append("role")
            if getattr(first, "grade", None) != getattr(line, "grade", None):
                diff_fields.append("grade")
            if _norm_text(first.assumption) != _norm_text(line.assumption):
                diff_fields.append("assumption")
            if _line_effort_signature(first) != _line_effort_signature(line):
                diff_fields.append("effort")
            if diff_fields:
                conflicts.append({
                    "key": key,
                    "fields": diff_fields,
                    "left_items": list(first.item_numbers),
                    "right_items": list(line.item_numbers),
                })
                problems.append(
                    f"shared_work_key='{key}'가 estimate[{first_idx}](items={first.item_numbers}, role={first.role})와 "
                    f"estimate[{est_idx}](items={line.item_numbers}, role={line.role})에서 불일치합니다({', '.join(diff_fields)}). "
                    "최상위 shared_works에 한 번만 정의하고 shared_work_keys로 참조하거나 모든 필드를 완전히 통일하세요."
                )
            else:
                # Normalize trivial whitespace/newline differences so _combine merges cleanly.
                line.task = first.task
                line.assumption = first.assumption

    return updated, problems, conflicts


def _retryable_rule_error(proposal, inp: Agent3Input, rules: dict) -> bool:
    """Retry an invalid rule selection without relaxing server validation."""
    targets = inp.targets()
    for estimate in proposal.estimates:
        used = set()
        for line in estimate.lines:
            if not line.item_numbers or any(n < 1 or n > len(targets) for n in line.item_numbers):
                continue
            matched = {targets[n - 1].item_id: targets[n - 1].text for n in line.item_numbers}
            rule = rules.get(line.rule_id)
            if not rule or not _matches_rule(rule, inp, matched) or rule['role'] != line.role or line.rule_id in used:
                return True
            used.add(line.rule_id)
    return False


def _retryable_non_wbs_ref_error(proposal) -> bool:
    """Retry when an LLM puts a non-WBS ID (e.g. scope chunk UUID) in evidence_refs."""
    for estimate in proposal.estimates:
        for line in estimate.lines:
            for ref in getattr(line, "evidence_refs", ()):
                if not str(ref).startswith("wbs-"):
                    return True
    return False


class LlmAgent3:
    """Return impact only. Negotiation generation requires a separate PM decision."""

    def __init__(self, llm: LlmClient, *, schedule_reader: Callable = get_schedule):
        self.llm = llm
        self.schedule_reader = schedule_reader

    def run(self, inp: Agent3Input | ProvisionalAgent3Input) -> Agent3Output:
        provisional = isinstance(inp, ProvisionalAgent3Input)
        Output = ProvisionalAgent3Output if provisional else Agent3Output
        TaskLine = ProvisionalLine if provisional else Line
        TaskEstimate = ProvisionalEstimate if provisional else Estimate
        gate = preflight_a3(inp)
        if gate:
            if gate.code == "WAITING_REVIEW":
                return Output(context=inp.context, status="WAITING_REVIEW", estimates=[])
            raise AgentFailure(AgentError(code=gate.code, message=gate.reason, stage="agent3"))
        if not inp.a2_result.meta.result_id or (not isinstance(inp, ProvisionalAgent3Input) and not inp.pm_review.review_id):
            self._invalid("upstream results must have caller-issued IDs")
        targets = inp.targets()
        if not targets:
            return Output(context=inp.context, status="NOT_REQUIRED", estimates=[])
        policy = guard(inp.context.project_id, "agent3")
        from app.tools.impact_workbook import load_workbook
        if isinstance(inp, ProvisionalAgent3Input) and inp.workbook_source_pinned:
            workbook = load_workbook(inp.context.project_id,
                expected_source=inp.workbook_source.model_dump() if inp.workbook_source else None)
        else:
            workbook = load_workbook(inp.context.project_id)
        card = rate_cards().get(inp.rate_card_id) or {}
        grade_rates = card.get("grade_rates", {})
        prompt_version = prompt_version_for_card(card)
        system = PLAN_SYSTEM if prompt_version == PROMPT_VERSION else load_prompt(prompt_version)
        from app.core.config import settings
        if settings.clarification_policy_v2_enabled:
            system += ("\n질문 후보 정책: 수정 파일 수·테스트 개수·구현 방식은 사용자가 추정할 정보가 아니다. "
                "기존 근거를 활용하고 허용된 조건은 low/base/high 시나리오로 산정하라. 변동폭만으로 필수 질문을 만들지 마라. "
                "원문 또는 기존 답변에서 정해진 조건은 재질문하지 마라. 공식 단가·계약·고객 승인과 가정 금지 정책은 추정하지 마라. "
                "질문 field는 같은 정보에 동일한 의미 슬롯을 사용하고 계산 조건·등급 후보와 중복 작성하지 마라.")
        priced_roles = available_card_roles(card)
        if priced_roles:
            # The calculator prices lines from this card; the model must not report the rate as missing.
            system += "\n금액 계산: pricing_context가 있으면 " + PRICING_RULE
        use_wbs = uses_wbs_estimation(prompt_version)
        evidence = build_wbs_evidence(workbook, [item.text for item in targets]) if use_wbs else None
        graded_schema = prompt_version == GRADED_PROMPT_VERSION or (
            prompt_version == EXTENDED_ROLE_PROMPT_VERSION and bool(grade_rates))
        schema = Agent3GradedImpactDraft if graded_schema else (
            Agent3WbsImpactDraft if use_wbs else Agent3ImpactDraft)
        by_activity = prompt_version == ACTIVITY_PROMPT_VERSION
        kinds, llm_options = {}, {}
        if by_activity:
            schema = Agent3GradedActivityImpactDraft if grade_rates else Agent3ActivityImpactDraft
            kinds = evidence_kinds(activity_evidence(getattr(inp, "work_activity", None)))
            llm_options = {"max_tokens": max(MIN_OUTPUT_TOKENS, getattr(self.llm, "max_tokens", 0))}
        if settings.clarification_policy_v2_enabled:
            from app.agents.agent3.information_needs import information_schema
            schema = information_schema(schema)
            system += ("\nquestions는 빈 배열로 두고 부족한 정보는 client_input·missing_standard로 needs에 넣지 말고 information_needs에 전달하라. "
                "needs에는 계약 근거 재조사가 필요한 more_evidence만 예외적으로 넣으라. "
                "완성된 질문 문장이나 필수/차단 판단을 만들지 마라. 공수 민감도 condition은 시나리오의 차이를 설명할 뿐 필수 질문이 아니다.")
        prompt = build_user_prompt(inp, schedule_context=workbook, prompt_version=prompt_version,
                                   wbs_evidence=evidence, grade_rates=grade_rates,
                                   available_roles=priced_roles, priced_roles=priced_roles)
        if policy:
            prompt = policy.prompt(prompt)
        schedule_data = workbook["data"] if workbook and grade_rates else {}
        people = {row["name"]: row for row in schedule_data.get("people", [])}
        owners = {row["name"]: row.get("owner") for row in schedule_data.get("tasks", [])}
        impact_call_id = uuid4().hex
        impact_started = time.perf_counter()
        emit_progress(
            "agent3_impact_llm_start",
            "조회한 이력과 기준선을 바탕으로 작업 분류와 예상 공수를 산정하고 있어요. (규모에 따라 30~60초 정도 소요될 수 있음)",
            icon_type="analysis",
            status="running",
            tool_call_id=impact_call_id,
        )
        try:
            result = self.llm.complete_structured(
                system=system, user=prompt, schema=schema, tool_name="submit_impact", **llm_options,
            )
            proposal = result.parsed
            effort_rules = None if use_wbs else load_effort_rules()
            proposal, shared_problems, shared_conflicts = _prepare_and_validate_shared_works(
                proposal, is_graded=bool(grade_rates)
            )
            first_rule_retry = effort_rules is not None and _retryable_rule_error(proposal, inp, effort_rules["rules"])
            first_assumption_retry = any(e.status == "not_estimable" for e in proposal.estimates)
            first_activity_problems = review_activities(proposal, kinds, evidence) if by_activity else []
            first_wbs_ref_retry = use_wbs and not by_activity and _retryable_non_wbs_ref_error(proposal)

            for attempt in range(MAX_VALIDATION_RETRIES):
                if attempt == 0:
                    rule_retry, assumption_retry = first_rule_retry, first_assumption_retry
                    activity_problems, wbs_ref_retry = first_activity_problems, first_wbs_ref_retry
                else:
                    # Non-shared retries remain single-attempt; only shared_work conflicts retry up to MAX_VALIDATION_RETRIES.
                    rule_retry = assumption_retry = wbs_ref_retry = False
                    activity_problems = []
                all_problems = list(shared_problems) + list(activity_problems)
                if not (rule_retry or assumption_retry or wbs_ref_retry or all_problems):
                    break
                if all_problems and not assumption_retry:
                    retry_instruction = "이전 응답의 다음 검증 오류만 고쳐 전체 결과를 다시 제출하세요. 근거 없이 시간을 바꾸지 마세요."
                elif wbs_ref_retry and not assumption_retry:
                    retry_instruction = (
                        "이전 응답의 evidence_refs에 WBS 행 ID('wbs-...')가 아닌 값(예: scope_evidence의 문서 chunk UUID)이 포함되었습니다. "
                        "evidence_refs에는 각 작업의 item_numbers에 대해 wbs_evidence.candidates에 제공된 'wbs-...' ID만 넣거나, "
                        "관련 WBS 행이 없으면 빈 배열([])을 반환하세요."
                    )
                else:
                    retry_instruction = (
                        "미산정 항목의 범위와 WBS 근거를 다시 확인하세요. 작업을 구체적으로 나눌 수 있으면 "
                        "가정과 추가 공수 범위를 함께 제안하세요. 정말 필요한 정보가 부족하면 미산정을 유지하세요."
                        if use_wbs else
                        "이전 응답에 미산정 항목 또는 중복·잘못된 공수 기준 ID가 있습니다. 제공된 rules의 키와 직군만 사용하고, "
                        "세부 조건을 합리적으로 가정해 작업 유형별 임시 기준으로 산정할 수 있는지 다시 확인하세요. "
                        "확인되지 않은 내용은 각 작업의 assumption에 명시하고 PM 확인 질문으로 남기세요. "
                        "가정으로도 규모를 판단할 수 없거나 기준이 없으면 미산정을 유지하세요. 같은 기준은 하나의 작업 행으로 합치세요."
                    )
                    if wbs_ref_retry:
                        retry_instruction += (
                            " 또한 evidence_refs에는 scope_evidence의 UUID가 아니라 wbs_evidence.candidates의 'wbs-...' ID만 넣으세요."
                        )
                if all_problems:
                    retry_instruction += "\n- " + "\n- ".join(all_problems[:12])
                if policy:
                    try:
                        retry_instruction = policy.text(retry_instruction)
                    except Exception:
                        raise failure("agent3") from None
                retry_call_id = uuid4().hex
                retry_started = time.perf_counter()
                emit_progress(
                    "agent3_impact_llm_retry",
                    "산정된 작업 내역과 WBS·활동 규칙의 정합성을 다시 검증하며 보완하고 있어요.",
                    icon_type="compare",
                    status="retrying",
                    tool_call_id=retry_call_id,

                )
                try:
                    corrected = self.llm.complete_structured(
                        system=system, user=prompt + "\n" + retry_instruction,
                        schema=schema, tool_name="submit_impact", **llm_options,
                    )
                    corrected.usage.input_tokens += result.usage.input_tokens
                    corrected.usage.output_tokens += result.usage.output_tokens
                    corrected.latency_ms += result.latency_ms
                    result = corrected
                    proposal, shared_problems, shared_conflicts = _prepare_and_validate_shared_works(
                        corrected.parsed, is_graded=bool(grade_rates)
                    )
                    emit_progress(
                        "agent3_impact_llm_retry_done",
                        "작업 내역과 기준 정합성 보완을 마쳤어요.",
                        icon_type="compare",
                        status="completed",
                        tool_call_id=retry_call_id,
                        duration_ms=round((time.perf_counter() - retry_started) * 1000),
                    )
                except AgentFailure:
                    emit_progress(
                        "agent3_impact_llm_retry_done",
                        "보완 검증이 중단되어 직전 결과를 기준으로 이어갑니다.",
                        icon_type="compare",
                        status="completed",
                        tool_call_id=retry_call_id,
                        duration_ms=round((time.perf_counter() - retry_started) * 1000),
                    )
                    break
        except BaseException:
            emit_progress(
                "agent3_impact_llm_error",
                "작업 분류 및 예상 공수 산정 중 오류가 발생했어요.",
                icon_type="analysis",
                status="failed",
                tool_call_id=impact_call_id,
                duration_ms=round((time.perf_counter() - impact_started) * 1000),
            )
            raise
        emit_progress(
            "agent3_impact_llm_done",
            "작업 분류와 예상 공수 초안 산정을 마쳤어요.",
            icon_type="analysis",
            status="completed",
            tool_call_id=impact_call_id,
            duration_ms=round((time.perf_counter() - impact_started) * 1000),
        )

        if shared_problems:
            err = AgentFailure(AgentError(
                code="OUTPUT_INVALID",
                message="; ".join(shared_problems[:5]),
                stage="agent3",
            ))
            setattr(err, "diagnostic_code", "SHARED_WORK_CONFLICT")
            setattr(err, "shared_work_conflicts", shared_conflicts)
            raise err

        def ids(numbers):
            if len(numbers) != len(set(numbers)) or any(n < 1 or n > len(targets) for n in numbers):
                self._invalid("unknown or duplicate target number")
            return [targets[n - 1].item_id for n in numbers]

        covered = [n for e in proposal.estimates for n in e.item_numbers]
        if sorted(covered) != list(range(1, len(targets) + 1)):
            self._invalid("impact must cover every selected item exactly once")
        basis = [i.item_id for i in inp.constraints]
        try:
            with progress_tool_call(
                "get_schedule",
                "계약 시작일·종료일과 변경 이력을 확인하고 있어요.",
                icon_type="calculator",
                done_message="계약 일정과 변경 이력 확인을 완료했어요.",
                error_message="계약 일정을 확인하지 못했어요. 프로젝트 일정 정보와 연결 상태를 확인해 주세요.",
            ):
                schedule = self.schedule_reader(inp.context.project_id, inp.context.baseline_as_of)
            basis.append(f"get_schedule:{inp.context.project_id}@{inp.context.baseline_as_of}")
            if schedule.get("contract_end_ref"):
                basis.append(schedule["contract_end_ref"])
        except ToolInputError:
            pass

        estimates = []
        missing_rules = []
        effort_candidates = []
        missing_grades = {}
        dropped_refs = []
        for estimate in proposal.estimates:
            item_ids = ids(estimate.item_numbers)
            lines = []
            used_rules = set()
            invalid_rule = False
            invalid_grade = False
            for line in estimate.lines:
                line_ids = ids(line.item_numbers)
                if not set(line_ids) <= set(item_ids):
                    self._invalid("task references a different estimate")
                if prompt_version in (EXTENDED_ROLE_PROMPT_VERSION, ACTIVITY_PROMPT_VERSION) and line.role not in available_card_roles(card):
                    self._invalid("task role is not registered in the selected rate card")
                extra = {"shared_work_key": line.shared_work_key} if provisional else {}
                effort_rule, assumption = None, line.assumption
                if isinstance(line, (ProposedWbsLine, ProposedActivityLine)):
                    rate_options = grade_rates.get(line.role, [])
                    proposed_grade = getattr(line, "grade", None)
                    if rate_options or proposed_grade is not None:
                        person = people.get(line.assignee or owners.get(line.extends_task), {})
                        assigned_grade = person.get("grade") if person.get("role") == line.role else None
                        if assigned_grade == "UNSPECIFIED":
                            assigned_grade = None
                        effective_grade = assigned_grade or proposed_grade
                        if effective_grade is None and len(rate_options) == 1:
                            effective_grade = rate_options[0]["grade"]
                        rate = next((row for row in rate_options if row["grade"] == effective_grade), None)
                        if rate is None or (assigned_grade and proposed_grade and assigned_grade != proposed_grade):
                            missing_grades.setdefault(line.role, set()).update(line_ids)
                            invalid_grade = True
                            continue
                        extra.update(grade=effective_grade, role_rate_id=rate["role_rate_id"])
                    if by_activity:
                        prediction, dropped = build_prediction(line, kinds, evidence, hours_per_md(card))
                        dropped_refs.extend(dropped)
                    else:
                        allowed_refs = {ref for n in line.item_numbers for ref in evidence["candidates"].get(str(n), [])}
                        if not set(line.evidence_refs) <= allowed_refs:
                            self._invalid("effort references a WBS row outside its target")
                        prediction = EffortPrediction.model_validate(
                            line.model_dump(include=set(EffortPrediction.model_fields)))
                    if prediction.expected_quarters == 0 and not any(
                            evidence["rows"][ref]["status"] == "completed" for ref in prediction.evidence_refs):
                        self._invalid("zero estimated effort needs completed work evidence")
                    md = prediction.expected_quarters / 4
                    assumption = f"{line.assumption} · 산정 근거: {line.rationale}"
                    if by_activity:
                        assumption += "\n" + breakdown_text(prediction, kinds)
                    effort_candidates.append((line_ids, line.shared_work_key, prediction))
                    if provisional:
                        extra["effort_prediction"] = prediction
                else:
                    rule = effort_rules["rules"].get(line.rule_id)
                    matched_targets = {t.item_id: t.text for t in targets if t.item_id in line_ids}
                    sample_matches = bool(rule) and _matches_rule(rule, inp, matched_targets)
                    if not sample_matches or not rule or rule["role"] != line.role or line.rule_id in used_rules:
                        invalid_rule = True
                        continue
                    used_rules.add(line.rule_id)
                    effort_rule = EffortRule(
                        kind="general_test" if rule.get("kind") == "general_test" else "matched_test",
                        id=line.rule_id,
                        version=effort_rules["version"],
                    )
                    md = rule["md"]
                if provisional and workbook and (line.assignee or line.after or line.before or line.extends_task):
                    # 이름 대조·계산은 일정 계산 단계(schedule_plan)에서 한다. 모델 제안을 그대로 보존한다.
                    extra["schedule_hint"] = ScheduleHint(assignee=line.assignee, after=line.after,
                                                          before=line.before, extends_task=line.extends_task)
                lines.append(TaskLine(**extra, task=line.task, item_ids=line_ids, role=line.role,
                                  md=md, assumption=assumption, effort_rule=effort_rule))
            if invalid_rule:
                missing_rules.extend(item_ids)
            if invalid_rule or invalid_grade:
                lines = []
            if lines and {i for line in lines for i in line.item_ids} != set(item_ids):
                self._invalid("task lines must cover every estimate item")
            estimates.append(TaskEstimate(
                item_ids=item_ids, status="not_estimable" if invalid_rule or invalid_grade else estimate.status, lines=lines,
                schedule=Schedule(business_days=None, basis=basis,
                    reason=("투입 등급을 확인해야 합니다." if invalid_grade else
                            estimate.reason or "가용 인력·선행 작업 정보가 없어 일정 영향 미산정")),
                rate_card_id=inp.rate_card_id,
            ))
        proposed_questions = proposal.questions
        if settings.clarification_policy_v2_enabled:
            from app.agents.agent3.information_needs import compatibility_questions
            proposed_questions = compatibility_questions(proposal)
        questions = [Question(
            question_id=f"{inp.context.case_id}-A3Q{n}", case_id=inp.context.case_id,
            stage="agent3", item_ids=ids(q.item_numbers), field=q.field,
            text=q.text, reason=q.reason, choices=q.choices, assumption_if_unknown=q.assumption_if_unknown,
            target=q.target, blocking=q.blocking,
        ) for n, q in enumerate(proposed_questions, 1)]
        questions.extend(effort_questions(inp.context.case_id, effort_candidates))
        from app.core.config import settings
        if settings.clarification_policy_v2_enabled:
            from app.agents.agent3.effort_questions import merge_question_candidates
            questions = merge_question_candidates(questions)
        if by_activity:
            for n, (name, numbers) in enumerate(duplicate_activities(proposal), 1):
                questions.append(Question(question_id=f"{inp.context.case_id}-A3DUP{n}", case_id=inp.context.case_id,
                    stage="agent3", item_ids=ids(numbers), field=f"duplicate_effort_{n}",
                    text=f"'{name}' 활동이 두 작업에 있습니다. 서로 다른 작업이 맞나요?",
                    reason="같은 직군·대상에 이름이 같은 활동이 있어 공수가 두 번 더해졌을 수 있습니다.", target="pm", blocking=False))
        for role, line_ids in missing_grades.items():
            questions.append(Question(question_id=f"{inp.context.case_id}-A3GRADE-{role}", case_id=inp.context.case_id,
                stage="agent3", item_ids=sorted(line_ids), field=RATE_GRADE_PREFIX + role.lower(),
                text=f"{role} 작업에는 어떤 등급의 인력이 투입되나요?",
                reason="해당 직군의 공수와 적용 단가를 결정하려면 투입 등급 확인이 필요합니다.",
                choices=[GRADE_LABELS[row["grade"]] for row in grade_rates.get(role, [])][:3], target="pm", blocking=True))
        if missing_rules:
            questions.append(Question(question_id=f"{inp.context.case_id}-A3QRULE", case_id=inp.context.case_id,
                stage="agent3", item_ids=sorted(set(missing_rules)), field="effort_rule",
                text="해당 작업에 적용할 공수 기준을 확인해주세요.",
                reason="모델이 공수 기준을 찾지 못했거나 기준 ID·직군이 잘못됐거나 중복되었습니다. 입력과 기준을 확인한 뒤 다시 실행해주세요.", target="pm", blocking=True))
        needs = [Agent3Need(kind=n.kind, item_ids=ids(n.item_numbers), topic=n.topic, reason=n.reason, choices=n.choices, assumption_if_unknown=n.assumption_if_unknown, source="agent3", target=n.target) for n in proposal.needs]
        if not provisional:
            for n, need in enumerate(needs):
                questions.append(Question(question_id=f"{inp.context.case_id}-A3NEED{n}",
                    case_id=inp.context.case_id, stage="agent3", item_ids=need.item_ids,
                    field=need.kind, text=need.topic, reason=need.reason or "잠정 산정을 위한 추가 확인", choices=need.choices,
                    assumption_if_unknown=need.assumption_if_unknown,
                    target="client" if need.kind == "client_input" else "pm", blocking=True))
        blocked_items = {i for q in questions if q.blocking and q.status == "open" for i in q.item_ids}
        if provisional:
            blocked_items.update(i for need in needs if need.blocking for i in need.item_ids)
        unresolved = [i for e in estimates if e.status == "not_estimable" for i in e.item_ids if i not in blocked_items]
        if unresolved:
            questions.append(Question(question_id=f"{inp.context.case_id}-A3QDETAIL", case_id=inp.context.case_id,
                stage="agent3", item_ids=unresolved, field="estimation_details",
                text="공수 산정을 위해 대상·규모·구현 조건을 구체화해주세요.",
                reason="요구사항 또는 작업 규모 부족으로 산정할 수 없음", target="pm", blocking=True))
        if settings.clarification_policy_v2_enabled:
            questions = merge_question_candidates(questions)
        out = Output(
            context=inp.context,
            meta=Meta(model=result.label, latency_ms=result.latency_ms, agent_version="agent3-0.1.0",
                debug={"impact_workbook": workbook, "prompt_version": prompt_version, "retried": result.retried,
                       "effort_rule_version": effort_rules["version"] if effort_rules else None,
                       "effort_rule_retry": first_rule_retry,
                       "assumption_retry": first_assumption_retry,
                       **({"activity_retry": first_activity_problems, "dropped_evidence_refs": dropped_refs,
                           "roles_not_needed": [r.model_dump() for r in proposal.roles_not_needed]} if by_activity else {}),
                       "input_tokens": result.usage.input_tokens, "output_tokens": result.usage.output_tokens}),
            status="NEEDS_INPUT" if any(q.blocking for q in questions) or any(e.status == "not_estimable" for e in estimates) or (provisional and any(n.blocking for n in needs)) else "IMPACT_DRAFT_READY",
            estimates=estimates, questions=questions, draft=None,
            **({"needs": needs, "impact_workbook": workbook} if provisional else {}),
        )
        out = finalize_estimates(out, inp.rate_card_id)
        if settings.clarification_policy_v2_enabled:
            from app.agents.agent3.information_needs import candidate_details, effort_details
            out.meta.debug = {**(out.meta.debug or {}),
                "information_candidates": candidate_details(proposal, ids) + effort_details(effort_candidates)}
        out.gaps = gaps_from_output("agent3", out)
        return out

    @staticmethod
    def _invalid(message: str):
        raise AgentFailure(AgentError(code="OUTPUT_INVALID", message=message, stage="agent3"))

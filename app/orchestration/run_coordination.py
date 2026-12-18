"""Proposed, opt-in Run coordination contract; not the deployed Backend API.

User answers and trusted orchestration writes are deliberately different DTOs.
Existing /api/v2/runs requests and schema/schemas.py remain compatible.
"""
import hashlib
import json
from datetime import datetime
from typing import Literal, Protocol

from pydantic import Field, model_validator, model_serializer

from app.orchestration.run_state import (
    CommitResultRequest, RunStateSnapshot, Stage, StartAgentRequest, StateChangeReceipt,
)
from schema.schemas import Answer, EvidenceRef, _M


def payload_fingerprint(payload: dict) -> str:
    """Only execution metadata may change without invalidating a result.

    Questions, evidence, input context and document contents remain significant.
    This intentionally errs towards a new result rather than a false no-op.
    """
    value = {k: v for k, v in payload.items() if k != "meta"}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class RunWrite(_M):
    run_id: str
    expected_state_revision: int = Field(ge=0)
    operation_id: str = Field(min_length=1)


class AcquireExecution(StartAgentRequest):
    lease_seconds: int = Field(default=600, ge=30, le=1800)
    recover_expired: bool = False


class ExecutionLease(_M):
    token: str
    expires_at: datetime
    upstream_result_ids: list[str]


class ExecutionReceipt(StateChangeReceipt):
    execution_token: str


class FencedCommit(CommitResultRequest):
    execution_token: str = Field(min_length=1)


class FinishUnchanged(RunWrite):
    agent_type: Stage
    execution_token: str = Field(min_length=1)
    target_result_id: str
    observed_payload: dict


MAX_QUESTION_CHOICES = 3
"""Concrete choices per PM question. The UI appends '기타 · 직접 입력', so at most four options show."""

MAX_QUESTIONS_PER_VERSION = 4
"""Questions of any kind per request version (the first round and every optional question)."""
MAX_OPEN_QUESTIONS = 4
MAX_REQUIRED_QUESTIONS_TOTAL = 8
"""Hard ceiling. Only a required follow-up (block_level != none) may pass the fourth question,
and only while at most four questions are open, so a later required fact never becomes an
unanswerable hold just because earlier questions used the first four slots."""


REPLY_QUESTION_PREFIX = "reply-"
"""PM 회신 질문 ID 접두사 (#208). 진행 현황·일정 등 고객 답장에 넣을 내용을 PM에게 받는 비차단 질문이다.
분석 질문이 아니므로 질문 한도·분석 입력(answers)에서 뺀다. Backend 질문 한도 규칙도 같은 접두사를 쓴다."""


def is_reply_question_id(question_id) -> bool:
    return str(question_id or "").startswith(REPLY_QUESTION_PREFIX)


def analysis_questions(questions) -> list:
    """질문 한도·Clarifier 이력에 쓰는 분석 질문 (PM 회신 질문 제외)."""
    return [q for q in questions if not is_reply_question_id(q.question_id)]


def analysis_answers(answers) -> list:
    """Agent 입력·재산정 판단에 쓰는 답변 (PM 회신 답변 제외: 답해도 분석을 다시 돌리지 않는다)."""
    return [a for a in answers if not is_reply_question_id(a.question_id)]


def required_question(question) -> bool:
    return bool(question.policy and question.policy.block_level != "none")


def question_capacity(questions, *, required: bool) -> int:
    questions = analysis_questions(questions)
    if not required:
        return max(0, MAX_QUESTIONS_PER_VERSION - len(questions))
    open_count = sum(q.status == "open" for q in questions)
    return max(0, min(MAX_OPEN_QUESTIONS - open_count, MAX_REQUIRED_QUESTIONS_TOTAL - len(questions)))


def questions_within_limits(old_questions, new_questions) -> bool:
    """Shared publish rule (AI fake store and Backend): new questions are open/unanswered;
    beyond four only required follow-ups, never more than four open or eight in total."""
    known = {q.question_id for q in old_questions}
    added = [q for q in new_questions if q.question_id not in known]
    if any(q.status != "open" or q.answer is not None for q in added):
        return False
    new_questions, added = analysis_questions(new_questions), analysis_questions(added)
    if len(new_questions) <= MAX_QUESTIONS_PER_VERSION:
        return True
    return (len(new_questions) <= MAX_REQUIRED_QUESTIONS_TOTAL
            and sum(q.status == "open" for q in new_questions) <= MAX_OPEN_QUESTIONS
            and all(required_question(q) for q in added))


_RESERVED_CHOICES = {"기타", "기타(직접입력)", "기타·직접입력", "직접입력", "모름", "모르겠어요", "unknown", "확인필요", "other"}
UNKNOWN_ANSWERS = frozenset({"모름", "모르겠어요", "unknown", "확인 필요", "현재 확인 불가"})


def clean_choices(choices) -> list[str]:
    """Trim, de-duplicate and cap model choices; '기타'/'모름' are UI controls, not choices."""
    result, seen = [], set()
    for choice in choices or []:
        text = " ".join(str(choice).split())
        key = text.casefold().replace(" ", "").replace("·", "")
        if not text or key in seen or key in {c.replace("·", "") for c in _RESERVED_CHOICES}:
            continue
        seen.add(key)
        result.append(text[:200])
        if len(result) == MAX_QUESTION_CHOICES:
            break
    return result


class QuestionAnswerEvent(_M):
    answer: str
    disposition: Literal["provided", "unknown"]
    answer_id: str | None = None
    answered_at: str | None = None
    actor_member_id: str | None = None


class QuestionHold(_M):
    reason: str
    question_ids: list[str]


class QuestionPolicy(_M):
    """Additive opt-in clarification metadata. blocking remains the pause contract."""
    version: Literal["clarification-policy/1"] = "clarification-policy/1"
    block_level: Literal["none", "item", "final_review", "run"]
    action: Literal["RESOLVE", "INVESTIGATE", "ASSUME", "IGNORE", "DEFER", "ASK"] = "ASK"
    answer_owner: Literal["pm", "client", "technical_owner", "agent", "tool"]
    information_need: str
    affected_outputs: list[Literal["scope", "effort", "pricing", "schedule", "feasibility"]] = Field(default_factory=list)
    affected_stages: list[Stage] = Field(default_factory=list)
    assumption_allowed: bool = False
    priority: int = Field(ge=0, le=100)


class QuestionBinding(_M):
    """Original answer destinations retained when several gaps share one fact."""
    question_id: str
    gap_ids: list[str] = Field(default_factory=list)
    item_ids: list[str] = Field(default_factory=list)
    slot: str
    stage: Stage
    blocking: bool
    policy: QuestionPolicy
    required: bool


class PMQuestion(_M):
    question_id: str = Field(min_length=1)
    item_ids: list[str] = Field(default_factory=list, description="Empty means a request-wide question")
    field: str = Field(min_length=1)
    text: str = Field(min_length=1)
    reason: str = ""
    basis_refs: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list, description="basis_refs를 출처 종류와 함께 구조화한 근거")
    target: Literal["pm", "client"] = "pm"
    choices: list[str] = Field(default_factory=list, max_length=8)
    allow_other: bool = True
    blocking: bool = True
    status: Literal["open", "resolved"] = "open"
    answer: str | None = None
    # unknown은 답변 접수 상태다. 확인된 답변으로 보완할 때만 별도 원자적 쓰기를 허용한다.
    disposition: Literal["provided", "unknown"] | None = None
    answer_history: list[QuestionAnswerEvent] | None = None
    stage: Stage = "agent2"
    # Clarifier가 만든 질문: 어떤 빠진 정보(gap)를 묻는지, 선택지별 근거, 답이 없을 때의 가정
    gap_ids: list[str] = Field(default_factory=list)
    slot: str | None = None
    choice_evidence: dict[str, list[EvidenceRef]] = Field(default_factory=dict)
    assumption_if_unknown: str | None = None
    policy: QuestionPolicy | None = None
    bindings: list[QuestionBinding] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def omit_absent_policy(self, handler):
        data = handler(self)
        if self.policy is None:
            data.pop("policy", None)
        if not self.bindings:
            data.pop("bindings", None)
        return data


class Assumption(_M):
    """질문하지 않고 진행하는 조건. 최종 검토에서 PM이 확인한다."""
    gap_ids: list[str] = Field(default_factory=list)
    slot: str
    item_ids: list[str] = Field(default_factory=list)
    stage: Stage
    kind: Literal["unasked", "resolved", "unknown"] = Field(
        description="unasked=필수가 아니라 묻지 않음, resolved=문서 근거로 채움, unknown=필수 정보를 PM이 '모름'으로 답해 가정으로 진행")
    text: str = Field(min_length=1)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    policy: QuestionPolicy | None = None

    @model_serializer(mode="wrap")
    def omit_absent_policy(self, handler):
        data = handler(self)
        if self.policy is None:
            data.pop("policy", None)
        return data


class CoordinationState(_M):
    contract_version: Literal["run-coordination/1"] = "run-coordination/1"
    questions: list[PMQuestion] = Field(default_factory=list)
    quote_links: dict[str, list[str]] = Field(default_factory=dict)
    quote_source_result_id: str | None = None
    research_attempts: dict[str, int] = Field(default_factory=dict)
    llm_calls: int = Field(default=0, ge=0, le=80)
    segment_llm_calls: int = Field(default=0, ge=0, le=40)
    segment_steps: int = Field(default=0, ge=0, le=12)
    answers: list[Answer] = Field(default_factory=list)
    assumptions: list[Assumption] = Field(default_factory=list)
    hold_reason: str | None = None
    question_hold: QuestionHold | None = None
    # PM이 확정한 항목별 범위 판단(항목 ID → in_scope·out_of_scope·unclear). 'AI 재분석' 때 백엔드가 채우며,
    # 영향 산정은 이 판단을 AI 범위 판단보다 우선한다(범위 판단 자체는 다시 하지 않는다)
    pm_judgments: dict[str, Literal["in_scope", "out_of_scope", "unclear"]] = Field(default_factory=dict)
    # 1차 초안(영향 산정·문서)까지 끝났는지. 끝난 뒤의 재분석은 새 질문을 만들지 않고 빠진 정보를 가정으로 기록한다
    draft_ready: bool = False
    # PM이 확인 질문(out_of_scope + verified evidence)을 별도 유상 공수·비용 산정 대상으로 전환한 항목 ID 목록
    conditional_item_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def distinct_questions(self):
        ids = [q.question_id for q in self.questions]
        keys = [(tuple(sorted(q.item_ids)), q.field.strip().casefold(),
                 q.policy.answer_owner if q.policy else q.target,
                 q.policy.information_need if q.policy else None) for q in self.questions]
        if len(ids) != len(set(ids)) or len(keys) != len(set(keys)):
            raise ValueError("question IDs and item/field keys must be unique")
        owners = {q.question_id: q.question_id for q in self.questions}
        for q in self.questions:
            for b in q.bindings:
                if owners.get(b.question_id, q.question_id) != q.question_id:
                    raise ValueError('An original question may belong to only one canonical question')
                owners[b.question_id] = q.question_id
                if (not q.policy or b.policy.answer_owner != q.policy.answer_owner
                        or not set(b.item_ids) <= set(q.item_ids) or not set(b.gap_ids) <= set(q.gap_ids)
                        or b.blocking != (b.policy.block_level in {'item', 'run'})
                        or b.required != (b.policy.block_level != 'none')):
                    raise ValueError('Invalid question binding scope/policy')
        if any(n < 0 for n in self.research_attempts.values()):
            raise ValueError("research attempts cannot be negative")
        return self


class SaveCoordination(RunWrite):
    """Trusted host only. Never use this as the public user-input request body."""
    state: CoordinationState


class AnswerQuestion(RunWrite):
    question_id: str
    answer: str = Field(min_length=1, max_length=4000)
    answered_by: str = Field(min_length=1)
    disposition: Literal["provided", "unknown"] = "provided"
    supplement: bool = False


class ReserveLlmAttempt(RunWrite):
    pass


class ResumeRun(RunWrite):
    resumed_by: str = Field(min_length=1)


class ReviewBundle(_M):
    result_ids: dict[Stage, str]
    document_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


class RequestFinalReview(RunWrite):
    bundle: ReviewBundle


class FinalReviewDecision(RunWrite):
    bundle: ReviewBundle
    reviewed_by: str = Field(min_length=1)
    decision: Literal["approve", "hold", "reject"]


class CoordinatedRun(_M):
    state: RunStateSnapshot
    coordination: CoordinationState
    executions: dict[Stage, ExecutionLease] = Field(default_factory=dict)
    review_bundle: ReviewBundle | None = None


class CoordinatedRunClient(Protocol):
    def get_inputs(self, run_id: str): ...
    def get_state(self, run_id: str) -> RunStateSnapshot: ...
    def get_result(self, run_id: str, result_id: str): ...
    def get_coordinated_run(self, run_id: str) -> CoordinatedRun: ...
    def acquire_execution(self, req: AcquireExecution) -> ExecutionReceipt: ...
    def commit_result(self, req: FencedCommit) -> StateChangeReceipt: ...
    def finish_unchanged(self, req: FinishUnchanged) -> StateChangeReceipt: ...
    def save_coordination(self, req: SaveCoordination) -> StateChangeReceipt: ...
    def answer_question(self, req: AnswerQuestion) -> StateChangeReceipt: ...
    def request_final_review(self, req: RequestFinalReview) -> StateChangeReceipt: ...
    def final_review(self, req: FinalReviewDecision) -> StateChangeReceipt: ...
    def reserve_llm_attempt(self, req: ReserveLlmAttempt) -> StateChangeReceipt: ...
    def resume_run(self, req: ResumeRun) -> StateChangeReceipt: ...


def unknown_hold_reason(question, *, legacy=False):
    suffix = ("담당자가 확인한 뒤 요청 내용을 보완해 다시 진행해 주세요." if legacy
              else "질문에 답변을 보완하면 분석을 이어갈 수 있습니다.")
    return f"필수 확인 사항이 '모름'으로 남아 분석을 보류합니다: {question.text} {suffix}"


def owns_unknown_hold(coord):
    if coord.question_hold:
        return coord.question_hold.reason == coord.hold_reason and bool(coord.question_hold.question_ids)
    return bool(coord.hold_reason) and any(q.blocking and q.disposition == "unknown" and
        coord.hold_reason in (unknown_hold_reason(q), unknown_hold_reason(q, legacy=True)) for q in coord.questions)


def hold_unknown_answer(coord, question):
    if not coord.hold_reason or owns_unknown_hold(coord):
        ids = list(coord.question_hold.question_ids) if coord.question_hold else []
        if question.question_id not in ids:
            ids.append(question.question_id)
        coord.hold_reason = coord.hold_reason or unknown_hold_reason(question)
        coord.question_hold = QuestionHold(reason=coord.hold_reason, question_ids=ids)


def reconcile_unknown_hold(coord, *, owned):
    remaining = [q for q in coord.questions if q.blocking and q.status == "resolved" and q.disposition == "unknown"]
    if owned or not coord.hold_reason:
        if not remaining:
            coord.hold_reason, coord.question_hold = None, None
        else:
            coord.hold_reason = unknown_hold_reason(remaining[0])
            coord.question_hold = QuestionHold(reason=coord.hold_reason, question_ids=[q.question_id for q in remaining])

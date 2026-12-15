"""Untrusted impact proposals; application code owns IDs, totals and schedules."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schema.schemas import RateGrade, Role


class _Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ProposedTask(_Proposal):
    shared_work_key: str | None = None
    task: str = Field(min_length=1)
    item_numbers: list[int] = Field(min_length=1)
    role: Role
    assumption: str = ""
    assignee: str | None = Field(default=None, max_length=120)
    after: list[str] = Field(default_factory=list, max_length=20)
    before: list[str] = Field(default_factory=list, max_length=20)
    extends_task: str | None = Field(default=None, max_length=200)


class ProposedLine(ProposedTask):
    rule_id: str = ""
    md: float | None = Field(default=None, ge=0)  # Legacy model value is never used for calculation.

    @model_validator(mode="after")
    def check_md(self):
        if self.md is not None and (self.md * 2) % 1:
            raise ValueError("MD must use 0.5 steps")
        return self


class EffortCondition(_Proposal):
    slot: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    question: str = Field(min_length=1, max_length=240)
    target: Literal["pm", "client"] = "pm"


class EffortPrediction(_Proposal):
    low_quarters: int = Field(strict=True, ge=0)
    expected_quarters: int = Field(strict=True, ge=0)
    high_quarters: int = Field(strict=True, ge=0)
    rationale: str = Field(min_length=1, max_length=500)
    low_assumption: str = Field(min_length=1, max_length=300)
    high_assumption: str = Field(min_length=1, max_length=300)
    evidence_refs: list[str] = Field(
        default_factory=list,
        max_length=6,
        description=(
            "wbs_evidence.candidates에 있는 'wbs-...' 형식의 WBS 행 ID만 넣는다. "
            "scope_evidence의 문서 chunk UUID는 넣지 않으며, 관련 WBS 행이 없으면 빈 배열([])을 반환한다."
        ),
    )
    condition: EffortCondition | None = None

    @model_validator(mode="after")
    def ordered(self):
        if not self.low_quarters <= self.expected_quarters <= self.high_quarters:
            raise ValueError("expected effort must be within the scenario range")
        if self.expected_quarters == 0 and self.high_quarters != 0:
            raise ValueError("zero expected effort requires zero effort in all scenarios")
        if len(set(self.evidence_refs)) != len(self.evidence_refs):
            raise ValueError("duplicate WBS references")
        return self


class ProposedWbsLine(ProposedTask, EffortPrediction):
    assumption: str = Field(min_length=1, max_length=400)


class EffortActivity(_Proposal):
    """작업 행을 이루는 활동 하나. 시간은 실제 작업시간이고 MD 변환·합계는 서버가 한다."""
    name: str = Field(min_length=1, max_length=120, description="완료 여부를 확인할 수 있는 활동. 고객에게 보여도 되는 문구")
    deliverable: str = Field(min_length=1, max_length=160)
    low_hours: float = Field(ge=0, le=400)
    base_hours: float = Field(ge=0, le=400, description="기준 시간. 16시간을 넘으면 활동을 나눈다")
    high_hours: float = Field(ge=0, le=400)
    quantity: str = Field(min_length=1, max_length=200, description="시간의 바탕이 된 수량 (예: API 2개, 화면 1개, 시나리오 12개)")
    hours_reason: str = Field(min_length=1, max_length=400, description="수량에서 시간으로 가는 계산")
    low_condition: str = Field(min_length=1, max_length=240)
    high_condition: str = Field(min_length=1, max_length=240)
    evidence_refs: list[str] = Field(default_factory=list, max_length=6, description=(
        "actual_records·code_evidence의 id 또는 wbs_evidence.candidates의 'wbs-...' ref만. 없으면 빈 배열"))

    @model_validator(mode="after")
    def ordered(self):
        if not self.low_hours <= self.base_hours <= self.high_hours:
            raise ValueError("activity hours must satisfy low <= base <= high")
        if self.base_hours == 0 and self.high_hours != 0:
            raise ValueError("zero base hours requires zero hours in all scenarios")
        return self


class ActivityEffortPrediction(EffortPrediction):
    """활동별 시간을 합산해 0.25 MD 단위로 바꾼 예측. 활동 내역을 함께 남긴다."""
    # 활동 근거 중 WBS 행만 담는다. Jira·PR 근거는 activities[].evidence_refs에 있다.
    evidence_refs: list[str] = Field(default_factory=list)
    activities: list[EffortActivity] = Field(min_length=1)
    overlaps_removed: list[str] = Field(default_factory=list)


class ProposedEstimate(_Proposal):
    item_numbers: list[int] = Field(min_length=1)
    status: Literal["draft", "not_estimable"]
    lines: list[ProposedLine] = Field(default_factory=list)
    reason: str = ""

    @model_validator(mode="before")
    @classmethod
    def estimable_when_lines_given(cls, data):
        # 작은 모델은 "범위 밖이라 추가 견적 필요"를 not_estimable로 적으면서 작업 줄도 함께 낸다 (#128).
        # 작업 줄이 있으면 산정한 것이므로 초안으로 본다.
        if isinstance(data, dict) and data.get("status") == "not_estimable" and data.get("lines"):
            return {**data, "status": "draft"}
        return data

    @model_validator(mode="after")
    def check_lines(self):
        if self.status == "draft" and not self.lines:
            raise ValueError("draft needs task lines")
        if self.status == "not_estimable" and (self.lines or not self.reason.strip()):
            raise ValueError("not_estimable needs a reason and no lines")
        return self


class ProposedQuestion(_Proposal):
    item_numbers: list[int] = Field(min_length=1)
    field: str | None = None
    text: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    choices: list[str] = Field(default_factory=list, max_length=3, description=(
        "답변자가 고를 구체 선택지 0~3개. '기타·직접 입력'·'모름'은 화면이 붙이므로 넣지 않는다"))
    assumption_if_unknown: str | None = Field(None, description=(
        "답이 없을 때 진행할 가정 한 문장. 필수가 아닌 정보는 질문 대신 이 가정으로 진행한다"))
    target: Literal["pm", "client"] = "pm"
    blocking: bool = False


class ProposedNeed(_Proposal):
    kind: Literal["more_evidence", "client_input", "missing_standard"]
    item_numbers: list[int] = Field(min_length=1)
    topic: str = Field(min_length=1)
    reason: str = ""
    choices: list[str] = Field(default_factory=list, max_length=3, description=(
        "답변자가 고를 구체 선택지 0~3개. '기타·직접 입력'·'모름'은 화면이 붙이므로 넣지 않는다"))
    assumption_if_unknown: str | None = Field(None, description=(
        "답이 없을 때 진행할 가정 한 문장. 필수가 아닌 정보는 질문 대신 이 가정으로 진행한다"))
    target: Literal["pm", "client"] | None = None


class Agent3ImpactDraft(_Proposal):
    estimates: list[ProposedEstimate] = Field(min_length=1)
    questions: list[ProposedQuestion] = Field(default_factory=list, max_length=3)
    needs: list[ProposedNeed] = Field(default_factory=list, max_length=5)


class ProposedWbsEstimate(ProposedEstimate):
    lines: list[ProposedWbsLine] = Field(default_factory=list)


class Agent3WbsImpactDraft(Agent3ImpactDraft):
    estimates: list[ProposedWbsEstimate] = Field(min_length=1)


class ProposedGradedLine(ProposedWbsLine):
    grade: RateGrade | None = None


class ProposedGradedEstimate(ProposedWbsEstimate):
    lines: list[ProposedGradedLine] = Field(default_factory=list)


class Agent3GradedImpactDraft(Agent3WbsImpactDraft):
    estimates: list[ProposedGradedEstimate] = Field(min_length=1)


class ProposedActivityLine(ProposedTask):
    assumption: str = Field(min_length=1, max_length=400)
    rationale: str = Field(min_length=1, max_length=500, description="이 작업 공수의 핵심 근거 한두 문장. 고객에게 보여도 되는 문구")
    activities: list[EffortActivity] = Field(min_length=1, max_length=12)
    overlaps_removed: list[str] = Field(default_factory=list, max_length=6, description=(
        "다른 활동과 겹쳐서 뺀 시간과 남긴 곳. 겹친 것이 없으면 빈 배열"))
    condition: EffortCondition | None = None


class ProposedGradedActivityLine(ProposedActivityLine):
    grade: RateGrade | None = None


class SharedActivityWork(_Proposal):
    key: str = Field(min_length=1, max_length=120)
    task: str = Field(min_length=1)
    role: Role
    assumption: str = Field(min_length=1, max_length=400)
    rationale: str = Field(min_length=1, max_length=500, description="이 작업 공수의 핵심 근거 한두 문장. 고객에게 보여도 되는 문구")
    activities: list[EffortActivity] = Field(min_length=1, max_length=12)
    overlaps_removed: list[str] = Field(default_factory=list, max_length=6, description=(
        "다른 활동과 겹쳐서 뺀 시간과 남긴 곳. 겹친 것이 없으면 빈 배열"))
    condition: EffortCondition | None = None
    assignee: str | None = Field(default=None, max_length=120)
    after: list[str] = Field(default_factory=list, max_length=20)
    before: list[str] = Field(default_factory=list, max_length=20)
    extends_task: str | None = Field(default=None, max_length=200)


class SharedGradedActivityWork(SharedActivityWork):
    grade: RateGrade | None = None


class ProposedActivityEstimate(ProposedEstimate):
    lines: list[ProposedActivityLine] = Field(default_factory=list)
    shared_work_keys: list[str] = Field(default_factory=list, max_length=20, description=(
        "최상위 shared_works에 정의한 공유 작업의 key 목록"))

    @model_validator(mode="after")
    def check_lines(self):
        if self.status == "draft" and not self.lines and not self.shared_work_keys:
            raise ValueError("draft needs task lines")
        if self.status == "not_estimable" and (self.lines or self.shared_work_keys or not self.reason.strip()):
            raise ValueError("not_estimable needs a reason and no lines")
        return self


class ProposedGradedActivityEstimate(ProposedEstimate):
    lines: list[ProposedGradedActivityLine] = Field(default_factory=list)
    shared_work_keys: list[str] = Field(default_factory=list, max_length=20, description=(
        "최상위 shared_works에 정의한 공유 작업의 key 목록"))

    @model_validator(mode="after")
    def check_lines(self):
        if self.status == "draft" and not self.lines and not self.shared_work_keys:
            raise ValueError("draft needs task lines")
        if self.status == "not_estimable" and (self.lines or self.shared_work_keys or not self.reason.strip()):
            raise ValueError("not_estimable needs a reason and no lines")
        return self


class RoleNotNeeded(_Proposal):
    role: Role
    reason: str = Field(min_length=1, max_length=200)


class Agent3ActivityImpactDraft(Agent3ImpactDraft):
    estimates: list[ProposedActivityEstimate] = Field(min_length=1)
    shared_works: list[SharedActivityWork] = Field(default_factory=list, max_length=20)
    roles_not_needed: list[RoleNotNeeded] = Field(default_factory=list, max_length=12)


class Agent3GradedActivityImpactDraft(Agent3ActivityImpactDraft):
    estimates: list[ProposedGradedActivityEstimate] = Field(min_length=1)
    shared_works: list[SharedGradedActivityWork] = Field(default_factory=list, max_length=20)

"""Weave 에이전트 공통 입출력 스키마 v0.3 (AI공통기준 v0.3 · 팀 공통 계약)

이전 초안 두 개(해석 규칙·데이터셋 중심안, 계약·운영 중심안)를 합친 버전.

원칙
- 공유 필드는 엄격하게: 정의되지 않은 필드는 거부(extra="forbid"). 디버그 정보는 meta.debug 한 곳에만.
- 각 에이전트는 자기 출력만 만든다. 앞 단계 결과·PM 검토는 고치지 않고 새 결과를 만든다.
- ID(result_id, review_id 등)는 호출부·저장 계층이 발급한다. LLM이 실행 ID를 만들지 않는다.
- 금액은 calc_cost만 채운다. LLM 출력에 금액이 있으면 검증 실패.
- 모름은 null, 없음은 [], 0은 실제 0.
"""
from __future__ import annotations
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "0.3.0"

# ================= 열거형 =================
Stage = Literal["agent1", "agent2", "agent3"]
# item_type = 무엇에 관한 항목인지(대상), intent = 고객이 원하는 행위. 두 축은 서로 독립이다 (#183)
# question은 옛 값: Agent1은 더 만들지 않고, 백엔드가 보낸 기존 항목 입력만 받는다
ItemType = Literal["function", "constraint", "deadline", "dependency", "question"]
DraftItemType = Literal["function", "constraint", "deadline", "dependency"]
# function 항목의 하위 분류. 범위 판단(②)·공수 산정(③)에서 신규/변경/화면/비기능을 구분하는 데 쓴다
ChangeKind = Literal["feature_add", "feature_change", "ui_content", "non_functional"]
# 회신 분석에서 기존 항목과의 관계. 첫 메일은 항상 new
ItemAction = Literal["new", "update", "retract"]
# constraint는 옛 값(비기능 항목 intent 고정값): Agent1은 더 만들지 않고 입력만 받는다. inform = 알림·조건 전달
# schedule = 회의·미팅 일정 조율 (회신 필요, 범위 판정·산정 대상 아님, #208)
Intent = Literal["change_request", "estimate_only", "confirmation", "defect", "issue_report",
                 "status_check", "constraint", "estimate_request", "inform", "schedule"]
DraftIntent = Literal["change_request", "estimate_only", "confirmation", "defect", "issue_report",
                      "status_check", "estimate_request", "inform", "schedule"]
ScopeLabel = Literal["in_scope", "out_of_scope", "unclear", "approved_change"]
EvidenceRole = Literal["basis", "policy", "superseding", "context"]
Role = Literal["PM", "UX", "FE", "BE", "QA", "AI", "INFRA", "SEC", "DEVOPS", "DBA", "SRE"]

A1Status = Literal["READY", "NEEDS_INPUT", "ERROR"]
A2Status = Literal["READY_FOR_REVIEW", "NEEDS_INPUT", "ERROR"]
A3Status = Literal["IMPACT_DRAFT_READY", "NEEDS_INPUT", "WAITING_REVIEW", "NOT_REQUIRED", "ERROR"]
RunStatus = Literal["QUEUED", "RUNNING", "WAITING_INPUT", "WAITING_PM_REVIEW", "COMPLETED", "FAILED"]
ErrorCode = Literal["INVALID_INPUT", "UPSTREAM_NOT_READY", "VERSION_CONFLICT", "RETRIEVAL_UNAVAILABLE",
                    "MODEL_TIMEOUT", "MODEL_QUOTA_EXCEEDED", "TOOL_TIMEOUT", "TOOL_FAILED", "OUTPUT_INVALID", "INTERNAL_ERROR"]

# estimate_only: ask to price an already specified item without requesting a code change.
# estimate_request: separately ask for an estimate linked to one or more change targets.
ESTIMABLE_INTENTS = {"change_request", "estimate_request"}
# 범위 판정 대상: 기능에 관한 항목 중 변경·확인·결함·문제 제보 (#183). Agent2 전송·PM 판단 기준을 이 규칙 하나로 맞춘다
NON_SCOPE_ITEM_TYPES = frozenset({"constraint", "deadline", "dependency"})
SCOPE_INTENTS = frozenset({"change_request", "confirmation", "defect", "issue_report"})


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ================= 공통 =================
class Context(_M):
    """모든 입출력에 붙는 실행 식별자 (호출부가 채움)"""
    project_id: str = Field(description="프로젝트 ID", examples=["P-COM-101"])
    case_id: str = Field(description="요청 ID (request_id)", examples=["CR-A-001"])
    request_revision: int = Field(1, ge=1, description="원문이 수정될 때만 증가. PM 답변 추가로는 유지")
    baseline_id: Optional[str] = Field(None, description="판단 기준선 (승인 문서 묶음)", examples=["P-COM-101:BL-2"])
    baseline_as_of: Optional[str] = Field(None, description="기준선 적용 시점 YYYY-MM-DD. '최신 파일'이 아니라 이 시점의 승인 문서")
    analysis_id: Optional[str] = Field(None, description="원문 revision·기준선 하나에 대한 분석 흐름 ID. 둘 중 하나가 바뀌면 새 ID")
    scenario_id: Optional[str] = Field(None, description="테스트 사례 ID. 운영 입력은 null")


class Meta(_M):
    """단계 실행 결과의 출처 정보 (호출부가 ID 발급, 에이전트가 모델·지연 기록)"""
    schema_version: str = Field(SCHEMA_VERSION, description="이 스키마 버전")
    result_id: Optional[str] = Field(None, description="이 결과의 불변 ID. 재시도도 새 ID")
    result_revision: int = Field(1, ge=1, description="같은 analysis·단계 안에서 결과 순번")
    created_at: Optional[str] = Field(None, description="ISO 8601 + offset")
    upstream_result_ids: list[str] = Field([], description="입력으로 쓴 앞 단계 결과·PM 검토 ID")
    agent_version: str = Field("0.1.0", description="담당자가 관리하는 에이전트 버전")
    model: Optional[str] = Field(None, description="사용 모델")
    latency_ms: Optional[int] = Field(None, ge=0)
    cost_usd: Optional[float] = Field(None, ge=0)
    trace_id: Optional[str] = Field(None, description="추적 도구 ID")
    debug: dict = Field({}, description="담당자 자유 디버그 정보 (평가·다음 단계에서 무시)")


class AgentError(_M):
    """기술 실패만. 판단 보류·근거 없음·산정 불가는 오류가 아니다"""
    code: ErrorCode
    message: str = Field(description="토큰·비밀·문서 전문을 넣지 않는다")
    stage: Optional[Stage] = None
    retryable: bool = False


class Span(_M):
    """원문 위치. Unicode 코드포인트, 0부터, 끝 미포함. message_text[start:end] == text"""
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    text: str = Field(description="해당 구간 원문 그대로")


class Evidence(_M):
    doc_id: str = Field(examples=["FSP-A-001-v1.0"])
    doc_version: str = Field(examples=["1.0"])
    section_id: str = Field(examples=["F-11"])
    page: Optional[int] = Field(None, ge=1, description="PDF 1부터. HTML은 null")
    line_start: Optional[int] = None
    line_end: Optional[int] = None
    locator: Optional[str] = Field(None, description="HTML 앵커 등 안정적인 위치")
    extraction_version: str = Field("pdftotext-layout-v1", description="본문 추출 버전. 바뀌면 인용 재검증")
    quote: str = Field(description="섹션 원문 부분 문자열 그대로 (공백 차이만 허용)")
    role: EvidenceRole = "basis"
    match_type: Literal["direct", "indirect", "not_mentioned"] = "direct"
    verified: Optional[bool] = Field(None, description="인용 존재 검증 결과 — 코드가 채움")


EvidenceSourceType = Literal["request", "contract", "activity"]
EvidenceSystem = Literal["message", "doc", "jira", "github", "workbook"]
_EVIDENCE_SYSTEMS: dict[str, set[str]] = {
    "request": {"message"}, "contract": {"doc"}, "activity": {"jira", "github", "workbook"}}


class EvidenceRef(_M):
    """질문·선택지·가정이 기대는 근거 한 건. 범위 판단 근거가 될 수 있는 것은 contract뿐이다.
    activity(Jira·GitHub·운영 엑셀)는 진행 상황 참고 자료이며 계약 근거·지시가 아니다."""
    source_type: EvidenceSourceType = Field(description="request=고객 요청 원문, contract=기준선 문서, activity=작업 진행 자료")
    system: EvidenceSystem
    ref: str = Field(min_length=1, examples=["message_text[74:91]", "FSP-TB-001-v2.0:F-11", "TRIP-123", "Weave-B2B/app#88"])
    title: Optional[str] = Field(None, description="사람이 읽는 표기 (문서 제목, 원문 인용, 이슈·PR 제목)")
    url: Optional[str] = None
    fetched_at: Optional[str] = Field(None, description="외부 조회 시각 (activity)")
    snapshot_hash: Optional[str] = Field(None, description="조회 결과를 고정한 스냅샷 해시 (activity)")

    @model_validator(mode="after")
    def system_matches_source(self):
        if self.system not in _EVIDENCE_SYSTEMS[self.source_type]:
            raise ValueError(f"{self.system} is not a {self.source_type} evidence system")
        return self


class Item(_M):
    item_id: str = Field(description="{case_id}-{n}. 같은 의미면 재실행해도 유지", examples=["CR-A-001-1"])
    case_id: str
    display_no: str = Field(examples=["R1"])
    item_type: ItemType
    intent: Intent
    text: str = Field(description="정규화한 항목 문장")
    spans: list[Span] = Field(description="최초 요청 원문 기준 위치. 원문에 없으면 [] + inferred")
    source: Literal["ai", "pm", "gold"] = "ai"
    feature_candidates: list[str] = Field([], description="'doc_id:section_id'")
    inferred: bool = Field(False, description="원문에 없는 추정 항목")
    gold_origin: Optional[str] = Field(None, description="데이터셋 전용 — 정답 출처·검수 상태")
    conditional_followup: Optional[str] = Field(
        None,
        description="원문상 범위 밖이면 추가를 희망하는 조건부 후속 요청과 원문 근거",
    )
    change_kind: Optional[ChangeKind] = Field(
        None,
        description="function 항목만: feature_add(신규 기능)·feature_change(기존 기능 변경)·ui_content(화면·문구·디자인)·non_functional(성능·보안·호환성). 그 외 유형은 null",
    )
    action: Optional[ItemAction] = Field(
        None,
        description="회신 분석(existing_items가 있을 때)만: new(새 요청)·update(기존 항목 구체화·수정)·retract(기존 항목 철회). 그 외 null",
    )
    target_item_id: Optional[str] = Field(None, description="update·retract 대상 existing_items.item_id")


class Question(_M):
    question_id: str = Field(examples=["CR-A-001-Q1"])
    case_id: str
    stage: Stage = Field(description="질문을 만든 단계")
    raised_by: Literal["agent", "pm"] = "agent"
    item_ids: list[str] = []
    field: Optional[str] = Field(None, description="빠진 정보 이름 (예: photo_limit, open_date)")
    text: str
    reason: str = Field(description="무엇이 왜 빠졌나")
    choices: list[str] = Field([], max_length=3, description="답변자가 고를 수 있는 구체 선택지(최대 3개). "
                                                            "'기타·직접 입력'과 '모름'은 화면이 따로 붙이므로 넣지 않는다")
    assumption_if_unknown: Optional[str] = Field(None, description="답이 없을 때 진행할 가정. 필수가 아닌 정보는 질문 대신 이 가정으로 진행한다")
    basis_refs: list[str] = Field([], description="근거 참조: 원문 span·문서 조항·도구 missing 필드")
    target: Literal["pm", "client"]
    blocking: bool = Field(False, description="true면 답변 전까지 다음 단계로 가지 않음")
    status: Literal["open", "answered", "resolved", "dismissed"] = Field("open", description="resolved는 재검토 후에만")
    gold_origin: Optional[str] = None


GapResolver = Literal["docs", "activity", "pm", "client"]


class InfoGap(_M):
    """에이전트가 보고하는 빠진 정보 한 건. 질문 문장이 아니라 '무엇이 빠졌고 왜 필요한가'이다.
    총괄 Clarifier가 gap을 합치고, 물을지·가정할지 정한 뒤 질문을 쓴다."""
    gap_id: str = Field(description="단계·항목·slot으로 만든 고정 ID — 같은 정보면 재실행해도 같다")
    stage: Stage
    item_ids: list[str] = []
    slot: str = Field(min_length=1, description="빠진 정보 이름 (예: photo_limit, deadline_fixed)")
    missing: str = Field(min_length=1, description="무엇이 빠졌나 (사람이 읽는 설명)")
    impact: str = Field("", description="답이 무엇을 바꾸나")
    basis_refs: list[str] = []
    blocking: bool = False
    assumption_if_unknown: Optional[str] = None
    target: Literal["pm", "client"] = "pm"
    suggested_options: list[str] = Field([], max_length=3)
    resolvable_by: list[GapResolver] = Field(default_factory=lambda: ["pm"])
    question_id: Optional[str] = Field(None, description="같은 정보를 묻는 에이전트 질문 ID (전환 기간 호환)")


class Answer(_M):
    """질문 답변 이벤트. 계약 변경 승인과 다르다 (승인은 기준선에 반영돼야 함)"""
    answer_id: str
    question_id: str
    text: str
    answered_by: Literal["pm", "client"]
    answered_at: str
    source_ref: Optional[str] = Field(None, description="메일 ID 등 출처")
    verified: bool = False


# ================= ① 요청 구조화 + 질문 관리 =================
class ThreadMessage(_M):
    """같은 스레드의 이전 메일. 맥락 전용 — 항목·span은 message_text에서만 만든다"""
    message_id: str
    received_at: str
    sender_role: str
    text: str = Field(description="이전 메일 요약(Agent1Output.summary). 요약이 없으면 본문(인용 제거)")


class ExistingItem(_M):
    """현재 유효한 저장 항목 — 회신이 이 항목을 수정·철회하는지 판단할 때 쓴다"""
    item_id: str = Field(description="저장된 항목 ID (backend request_item_id)")
    item_type: ItemType
    text: str


class Agent1Input(_M):
    context: Context
    channel: Literal["email", "manual"] = "email"
    channel_src: Optional[str] = Field(None, description="원본 채널 값 (데이터셋 전용)")
    received_at: str
    sender_role: str
    sender_name: Optional[str] = None
    subject: Optional[str] = None
    message_text: str = Field(description="수신 원문 그대로. span 기준")
    pm_notes: list[dict] = []
    answers: list[Answer] = Field([], description="재실행 시 이전 답변")
    thread_context: list[ThreadMessage] = Field([], description="회신일 때 같은 스레드의 이전 메일 (오래된 순)")
    existing_items: list[ExistingItem] = Field([], description="회신일 때 현재 유효 항목. 있으면 출력 항목에 action을 정한다")


class _Out(_M):
    context: Context
    meta: Meta = Meta()
    questions: list[Question] = []
    gaps: list[InfoGap] = Field([], description="빠진 정보 보고. 질문 작성은 총괄 Clarifier가 한다")
    error: Optional[AgentError] = Field(None, description="정상·보류는 null, 기술 실패만 객체")

    def _status_rules(self, ok: str):
        blocking = [q for q in self.questions if q.blocking and q.status == "open"]
        st = self.status  # type: ignore[attr-defined]
        if st == "ERROR" and self.error is None: raise ValueError("ERROR에는 error 필요")
        if st != "ERROR" and self.error is not None: raise ValueError("error가 있으면 status=ERROR")
        if st == ok and blocking: raise ValueError(f"{ok}에는 열린 blocking 질문이 없어야 함")
        if st == "NEEDS_INPUT" and not blocking: raise ValueError("NEEDS_INPUT에는 blocking 질문 1개 이상")


class Agent1Output(_Out):
    status: A1Status
    items: list[Item]
    duplicates: list[dict] = Field([], description="{cr_id, similarity, reason} — MVP 이후")
    summary: Optional[str] = Field(
        None,
        description="이번 메일 요약 1~3문장. 지시어·추상 표현을 원문·맥락의 대상으로 구체화하되 원문에 없는 사실은 넣지 않는다. 다음 회신의 thread_context로 쓴다",
    )
    title: Optional[str] = Field(
        None, max_length=20,
        description="메일 목록에 보일 짧은 제목(공백 포함 20자 이내). 넘으면 조립 단계에서 자른다. 없으면 화면은 메일 제목(subject)을 쓴다",
    )

    @model_validator(mode="after")
    def _chk(self):
        self._status_rules("READY")
        ids = {i.item_id for i in self.items}
        for q in self.questions:
            if q.stage != "agent1": raise ValueError("① 질문은 stage=agent1")
            if not set(q.item_ids) <= ids: raise ValueError(f"{q.question_id}: 없는 항목 참조")
        return self


class AnswerAnalysisInput(_M):
    context: Context
    question: Question
    answer: Answer


class AnswerAnalysisOutput(_M):
    context: Context
    meta: Meta = Meta()
    question_id: str
    resolved: bool = Field(description="답변으로 질문이 해소됐는가 (업로드만으로 자동 해소 아님)")
    rerun_from: Optional[Stage] = Field(description="null = 재실행 불필요")
    affected_item_ids: list[str] = []
    summary: str = ""
    error: Optional[AgentError] = None


# ================= ② 근거 검색 · 범위 판단 =================
class Agent2Input(_M):
    context: Context = Field(description="baseline_id 필수")
    message_text: str
    a1_result_id: Optional[str] = None
    items: list[Item] = Field(description="Intent 기반 범위 판단 대상. function 항목과 confirmation 문의를 모두 포함 가능")
    constraints: list[Item] = Field([], description="참고용 비기능 항목")
    answers: list[Answer] = []


class Assessment(_M):
    item_id: str
    label: ScopeLabel
    evidence: list[Evidence]
    rationale: str
    evidence_level: Optional[Literal["strong", "medium", "none", "interpretation_needed"]] = None
    missing_info: list[str] = []
    uncertainties: list[str] = []
    approved_change_ref: Optional[str] = Field(None, description="approved_change일 때 변경합의서 ID — 재청구 금지")
    confirmation_answer: Optional[str] = Field(
        None, description="intent=confirmation 문의에 대한 답변 요약. label이 판정이며, unclear면 없음")
    gold_ref: Optional[dict | str] = Field(None, description="데이터셋 전용 — PD 원본 참조")


class Agent2Output(_Out):
    status: A2Status
    assessments: list[Assessment]

    @model_validator(mode="after")
    def _chk(self):
        self._status_rules("READY_FOR_REVIEW")
        asked = {i for q in self.questions for i in q.item_ids}
        for q in self.questions:
            if q.stage != "agent2": raise ValueError("② 질문은 stage=agent2")
        for a in self.assessments:
            if a.label == "unclear" and not (a.missing_info or a.item_id in asked):
                raise ValueError(f"{a.item_id}: unclear는 missing_info 또는 질문 필요")
            if a.label != "unclear" and not a.evidence:
                raise ValueError(f"{a.item_id}: {a.label}에는 근거 필요 (근거 없음 = unclear)")
            if a.label == "approved_change" and not a.approved_change_ref:
                raise ValueError(f"{a.item_id}: approved_change에는 변경합의서 참조 필요")
        return self


# ================= PM 검토 (별도 불변 기록) =================
class ItemReview(_M):
    item_id: str
    ai_label: ScopeLabel = Field(description="검토 대상 ② 결과의 라벨 (복사)")
    pm_label: ScopeLabel = Field(description="PM 확정 라벨")
    estimate: bool = Field(description="③ 산정 여부. 기본값은 suggest_estimate()")
    reason: str = Field("", description="ai_label과 다르면 필수")
    evidence_refs: list[str] = Field([], description="'doc_id:section_id'")


class PMReview(_M):
    review_id: str
    review_revision: int = 1
    target_result_id: Optional[str] = Field(description="검토한 ② 결과 ID — 다르면 VERSION_CONFLICT")
    reviewer: str
    reviewed_at: str
    status: Literal["PENDING", "REVIEWED"]
    items: list[ItemReview]

    @model_validator(mode="after")
    def _chk(self):
        for r in self.items:
            if r.pm_label != r.ai_label and not r.reason: raise ValueError(f"{r.item_id}: 라벨 변경 사유 필요")
            if r.estimate and r.pm_label != "out_of_scope": raise ValueError(f"{r.item_id}: 범위 밖만 산정")
            if r.pm_label == "unclear" and self.status == "REVIEWED" and r.estimate:
                raise ValueError("unclear는 산정할 수 없음")
        return self


# ================= ③ 영향 산정 + 초안 =================
class Agent3Input(_M):
    context: Context
    rate_card_id: str = Field(examples=["RC-2026H2-v3"])
    received_at: str
    items: list[Item] = Field(description="① 확정 function 항목")
    a2_result: Agent2Output
    pm_review: PMReview
    constraints: list[Item] = Field([], description="deadline·constraint·dependency 항목")
    answers: list[Answer] = []

    def targets(self) -> list[Item]:
        """산정 대상 = PM이 estimate=true로 고른 항목"""
        sel = {r.item_id for r in self.pm_review.items if r.estimate}
        return [i for i in self.items if i.item_id in sel]


class EffortRule(_M):
    kind: Literal["general_test", "matched_test"]
    id: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=256)


RateGrade = Literal["UNSPECIFIED", "JUNIOR", "MID", "SENIOR"]


class Line(_M):
    task: str
    item_ids: list[str]
    role: Role
    md: float = Field(ge=0, description="0.25 MD 단위. 0 허용. PM 시간 수정 포함")
    assumption: str = ""
    effort_rule: EffortRule | None = None
    grade: RateGrade | None = None
    role_rate_id: str | None = None
    billable: bool = True


class Schedule(_M):
    business_days: Optional[float] = Field(None, description="null = 산정 불가 (0일 아님). MD를 달력일로 바꾸지 않음")
    basis: list[str] = []
    assumptions: list[str] = []
    reason: str = ""


class Totals(_M):
    """calc_cost 결과 — LLM이 쓰지 않는다"""
    md: float
    md_by_role: dict[str, float]
    cost: int = Field(description="KRW 원가, VAT 별도")
    price: int = Field(description="KRW 판매 산정가, VAT 별도")
    margin: Optional[float] = Field(description="(판매가-원가)/판매가. 판매가 0이면 null")
    currency: Literal["KRW"] = "KRW"
    vat_included: bool = False
    rate_card_id: str


class Estimate(_M):
    item_ids: list[str]
    status: Literal["draft", "not_estimable"]
    lines: list[Line] = []
    totals: Optional[Totals] = Field(None, description="calc_cost만 채움")
    totals_source: Optional[Literal["calc_cost"]] = None
    schedule: Schedule
    rate_card_id: str
    gold_origin: Optional[str] = None

    @model_validator(mode="after")
    def _chk(self):
        if self.status == "not_estimable" and (self.lines or not self.schedule.reason):
            raise ValueError("not_estimable: lines는 비우고 schedule.reason 필수")
        if self.status == "draft" and not self.lines: raise ValueError("draft: lines 필수")
        for l in self.lines:
            if (l.md * 4) % 1: raise ValueError(f"MD {l.md}는 0.25 단위가 아님")
        if self.totals is not None and self.totals_source != "calc_cost":
            raise ValueError("totals는 calc_cost 결과만")
        return self


class Draft(_M):
    """협의용 초안 — 결과에서 복사해 템플릿을 채움. 금액·근거를 새로 쓰지 않음"""
    summary: str
    scope: str = Field(description="범위 판단과 근거 (② 결과·PM 검토 복사)")
    impact: str = Field(description="작업·공수·일정 (③ 결과 복사)")
    cost: Optional[str] = Field(None, description="calc_cost 결과 표기만")
    open_questions: list[str] = []
    source_result_ids: list[str] = []
    email_subject: Optional[str] = None
    email_body: Optional[str] = None


class Agent3Output(_Out):
    status: A3Status
    estimates: list[Estimate]
    draft: Optional[Draft] = None
    review_required: Literal[True] = True
    billing_authorized: Literal[False] = False

    @model_validator(mode="after")
    def _chk(self):
        self._status_rules("IMPACT_DRAFT_READY")
        for q in self.questions:
            if q.stage != "agent3": raise ValueError("③ 질문은 stage=agent3")
        if self.status == "NOT_REQUIRED" and self.estimates: raise ValueError("NOT_REQUIRED는 estimates 비움")
        return self


# ================= 오케스트레이션 상태 =================
class WorkflowState(_M):
    context: Context
    status: RunStatus = "QUEUED"
    stage: Optional[Literal["agent1", "pm_items", "agent2", "pm_review", "agent3", "lead_review"]] = None
    state_revision: int = Field(0, ge=0, description="재개 시 비교 — 오래된 화면의 덮어쓰기 차단")
    a1_result_id: Optional[str] = None
    a2_result_id: Optional[str] = None
    pm_review_id: Optional[str] = None
    a3_result_id: Optional[str] = None
    stale_result_ids: list[str] = Field([], description="무효화된 결과 (삭제하지 않고 보존)")
    open_question_ids: list[str] = []
    rerun_from: Optional[Stage] = None
    error: Optional[AgentError] = None
    history: list[dict] = Field([], description="{at, event, by, state_revision}")


# ================= 규칙 함수 (오케스트레이션·③·평가 공용) =================
def is_scope_target(item) -> bool:
    """범위 판정(Agent2) 대상인지. 옛 question 항목도 기능 확인으로 보고 intent로 거른다."""
    return item.item_type not in NON_SCOPE_ITEM_TYPES and item.intent in SCOPE_INTENTS


def suggest_estimate(pm_label: str, item: Item) -> bool:
    """PM 화면의 산정 체크 기본값. PM이 바꿀 수 있다."""
    return pm_label == "out_of_scope" and item.intent in ESTIMABLE_INTENTS


RERUN_TABLE = {   # 변경 종류 → (재실행 시작, 무효화 대상)
    "request_changed":        ("agent1", ["a1", "a2", "pm_review", "a3"]),
    "baseline_or_evidence":   ("agent2", ["a2", "pm_review", "a3"]),
    "pm_review_changed":      ("agent3", ["a3"]),
    "estimate_input_changed": ("agent3", ["a3"]),
}

MODELS = {
    "agent1_input": Agent1Input, "agent1_output": Agent1Output,
    "answer_input": AnswerAnalysisInput, "answer_output": AnswerAnalysisOutput,
    "agent2_input": Agent2Input, "agent2_output": Agent2Output,
    "pm_review": PMReview,
    "agent3_input": Agent3Input, "agent3_output": Agent3Output,
    "workflow_state": WorkflowState,
}

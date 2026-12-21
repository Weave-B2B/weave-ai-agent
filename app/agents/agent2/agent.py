"""② 근거 검색·범위 판단 에이전트 (담당: 선승규).

흐름: 검색 계획 LLM → search_docs(기준선 필터) → 근거 충분? (부족하면 재검색, 최대 3회)
      → get_section → 판단 LLM → verify_quote(코드) → 가드(apply_guards) → assessment
평가: 라벨 정확도·macro-F1, unclear 정밀도/재현율, Hit@5·MRR, 인용 존재율·지지율, 근거 없는 out_of_scope 0건
"""
import concurrent.futures as cf
import contextvars
import hashlib
import json
import random
import threading
import time
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from app.agents.gaps import gaps_from_output

from app.indexing.doc_dates import effect_status

from schema.schemas import (
    AgentError, Agent2Input, Agent2Output, Assessment, EvidenceRole, Evidence, Item, Meta, Question, ScopeLabel,
)

from app.agents.agent2.hold_counts import HoldCounts, Prompt
from app.agents.agent2.guards import apply_guards
from app.agents.agent2.prompts import JUDGE_SYSTEM, PLAN_SYSTEM, PROMPT_VERSION
from app.agents.base import AgentFailure
from app.agents.outbound_text import guard
from app.agents.agent2.dlp_errors import Agent2Hold
from app.core.config import settings
from app.embed import EmbedConfigError
from app.kb.loader import baselines, documents, sections
from app.kb.vector_store import IndexConflict, IndexMismatch
from app.llm.client import LlmClient
from app.orchestration.progress import current_progress_scope, emit_progress, progress_scope, progress_tool_call
from app.tools.doc_tools import get_section, list_baseline_docs, require_active_baseline, search_docs
from app.tools.errors import ToolInputError

AGENT_VERSION = "a2-llm-0.1.0"
DocType = Literal["contract", "sow", "functional_spec", "quote", "change_order"]


# ---- LLM 구조화 출력 (내부용. 공통 스키마가 아니다) ----
class _LlmOut(BaseModel):
    """정의 안 된 필드는 거부한다 (공통 스키마와 같은 원칙). JSON schema에 additionalProperties=false가 들어가
    strict 구조화 출력 모드(Gemini·OpenAI 등)에서 요청이 거절되지 않는다."""
    model_config = ConfigDict(extra="forbid")


class SearchPlan(_LlmOut):
    queries: list[str] = Field(description="검색어 1~3개")
    doc_types: list[DocType] = Field(description="좁힐 문서 종류. 비우면 전체")


class Cite(_LlmOut):
    doc_id: str
    section_id: str
    quote: str
    role: EvidenceRole
    match_type: Literal["direct", "indirect", "not_mentioned"]


class QuestionDraft(_LlmOut):
    text: str
    reason: str
    choices: list[str] = Field(default_factory=list, max_length=3, description=(
        "답변자가 고를 구체 선택지 0~3개. '기타·직접 입력'·'모름'은 화면이 붙이므로 넣지 않는다"))
    assumption_if_unknown: str | None = Field(None, description=(
        "답이 없을 때 진행할 가정 한 문장. 필수가 아닌 정보는 질문 대신 이 가정으로 진행한다"))
    field: Optional[str]
    target: Literal["pm", "client"]
    blocking: bool


class Judgment(_LlmOut):
    sufficient: bool
    next_queries: list[str]
    label: ScopeLabel
    evidence: list[Cite]
    rationale: str
    evidence_level: Literal["strong", "medium", "none", "interpretation_needed"]
    missing_info: list[str]
    uncertainties: list[str]
    approved_change_ref: Optional[str]
    question: Optional[QuestionDraft]
    answer: Optional[str] = None


def _rrf(result_lists: list[list[dict]], k: int = 60, top: int = 5) -> list[tuple[str, str]]:
    """검색어별 결과를 Reciprocal Rank Fusion으로 합친다."""
    score: dict[tuple[str, str], float] = {}
    for res in result_lists:
        for rank, r in enumerate(res, 1):
            key = (r["doc_id"], r["section_id"])
            score[key] = score.get(key, 0.0) + 1 / (k + rank)
    return [key for key, _ in sorted(score.items(), key=lambda x: -x[1])[:top]]


# 설정 오류·코드 버그는 그대로 올린다. 재시도 가능한 검색 장애로 바꾸면 원인이 가려지고, API가 설정 오류(503)로 알리지 못한다
_NOT_RETRIEVAL_FAILURE = (ToolInputError, EmbedConfigError, IndexMismatch, IndexConflict, KeyError, TypeError, AttributeError)


def _searching(fn):
    try:
        return fn()
    except _NOT_RETRIEVAL_FAILURE:
        raise
    except Exception as e:                               # vector-db 연결·임베딩 API 장애
        raise AgentFailure(AgentError(code="RETRIEVAL_UNAVAILABLE", message=type(e).__name__, stage="agent2", retryable=True))


def _candidate(key: tuple[str, str]) -> dict:
    s = sections()[key]
    return {"doc_id": s["doc_id"], "section_id": s["section_id"], "doc_type": s["doc_type"],
            "priority_rank": s["priority_rank"], "heading": s["heading"], "text": s["text"]}


class _Usage:
    """항목들(스레드)의 LLM 호출 지연·토큰·모델을 합친다."""

    def __init__(self, project=None, *, diagnostics=None):
        self.diagnostics = diagnostics
        self.approved_sections = frozenset()
        self.approved_versions = {}
        self.project = project
        self.calls = self.latency_ms = self.input_tokens = self.output_tokens = self.retries = self.cached_input_tokens = 0
        self.models: set[str] = set()
        self.traces: dict[str, list[str]] = {}          # 항목별 행동 순서 (도구 사용 에이전트만)
        self.steps: dict[str, list[dict]] = {}          # 항목별 행동 상세 (검색어·결과·읽은 조항) — 트러블슈팅용
        self.notes: dict[str, dict] = {}                # 항목별 LLM 원판단 (가드 적용 전 라벨·인용한 결함 사실)
        self._lock = threading.Lock()

    def record_hold(self, tool, exc, policy, origin=None):
        if self.diagnostics is not None:
            try:
                self.diagnostics.record(tool, exc.diagnostic_code,
                                        origin or getattr(policy, "origin", "OTHER"),
                                        getattr(policy, "financial_hint", None))
            except Exception:
                pass  # Observer failure must not replace the original hold.

    def note(self, item_id: str, **kw) -> None:
        with self._lock:
            self.notes.setdefault(item_id, {}).update(kw)

    def retry(self) -> None:
        with self._lock:
            self.retries += 1

    def trace(self, item_id: str, actions: list[str], steps: Optional[list[dict]] = None) -> None:
        with self._lock:
            self.traces[item_id] = actions
            if steps is not None:
                self.steps[item_id] = steps

    def add(self, r) -> None:
        with self._lock:
            self._add(r)

    def _add(self, r) -> None:
        self.calls += 1
        self.latency_ms += r.latency_ms
        self.input_tokens += r.usage.input_tokens
        self.output_tokens += r.usage.output_tokens
        self.cached_input_tokens += getattr(r.usage, "cached_input_tokens", 0)
        self.models.add(r.label)


class LlmAgent2:
    """고정 흐름(워크플로) 구현. 도구 사용 에이전트는 tool_agent.ToolAgent2 — 비교 평가용으로 남긴다."""
    agent_version = AGENT_VERSION
    max_search_rounds = 3
    max_found = 12                                       # 검색으로 찾은 후보 상한 (기본 후보와 별도 몫)

    def __init__(self, llm: LlmClient, use_hints: Optional[bool] = None):
        self.llm = llm
        self.use_hints = settings.agent2_use_hints if use_hints is None else use_hints

    # 속도 제한·일시 장애(MODEL_TIMEOUT)만 대기 후 재시도한다. 항목을 병렬로 돌리고 항목마다 여러 번 부르므로
    # 순간 한도에 걸리기 쉽다. 크레딧 소진(429 insufficient_quota)은 MODEL_QUOTA_EXCEEDED(재시도 불가)로 따로 분류된다.
    # 그래도 다른 원인 모를 장애에 오래 매달리지 않게 총 대기 시간을 짧게 묶는다(약 14초).
    retry_delays = (2.0, 4.0, 8.0)

    def _ask(self, system: str, user: str, schema, tool_name: str, usage: _Usage):
        policy = None
        try:
            policy = guard(usage.project, "agent2")
            if policy:
                if usage.diagnostics is not None:
                    policy.collect_financial_hint = True
                if isinstance(user, Prompt):
                    policy.line_origins = user.origins
                    policy.approved_sections = usage.approved_sections
                    policy.approved_versions = usage.approved_versions
                user = policy.prompt(user)
        except Agent2Hold as exc:
            usage.record_hold(tool_name, exc, policy)
            raise
        for attempt in range(len(self.retry_delays) + 1):
            try:
                r = self.llm.complete_structured(system=system, user=user, schema=schema, tool_name=tool_name)
                break
            except AgentFailure as e:                    # 공통 클라이언트는 stage를 비워 둔다
                err = e.error.model_copy(update={"stage": "agent2"})
                if err.code != "MODEL_TIMEOUT" or not err.retryable or attempt == len(self.retry_delays):
                    raise AgentFailure(err) from None
                usage.retry()
                time.sleep(self.retry_delays[attempt] * (1 + random.random() * 0.25))   # 병렬 항목이 동시에 다시 몰리지 않게
        usage.add(r)
        return policy.restore(r.parsed) if policy else r.parsed

    def run(self, inp: Agent2Input, focus: Optional[str] = None, *, diagnostics: Optional[HoldCounts] = None) -> Agent2Output:
        """focus: 오케스트레이터가 추가 조사를 요청할 때 조사 관점(예: "변경합의서의 사진 개수 조건"). 판단 규칙은 같다."""
        ctx = inp.context
        if not ctx.baseline_id:
            raise ToolInputError("baseline_id 필수")
        protected = guard(ctx.project_id, "agent2") is not None
        if protected:
            if settings.retrieval_mode != "lexical" and not settings.protects("embedding", inp.context.project_id):
                raise Agent2Hold("DLP_EMBEDDING_POLICY")
            baseline_scope = baselines().get(ctx.baseline_id) or {}
            if baseline_scope.get("project_id") != ctx.project_id:
                raise Agent2Hold("DLP_BASELINE_SCOPE")
            if baseline_scope.get("document_ids") is None:
                raise Agent2Hold("DLP_BASELINE_SCOPE")
            allowed = set(baseline_scope["document_ids"])
            if any(documents().get(d, {}).get("project_id") != ctx.project_id for d in allowed):
                raise Agent2Hold("DLP_DOCUMENT_SCOPE")
            if any(s.get("project_id") != ctx.project_id for (d, _), s in sections().items() if d in allowed):
                raise Agent2Hold("DLP_SECTION_SCOPE")
        require_active_baseline(ctx.baseline_id)
        recheck = bool(current_progress_scope().get("recheck"))
        with progress_tool_call(
            "list_baseline_docs",
            "추가 판단에 필요한 기준선 문서 목록을 다시 확인하고 있어요." if recheck else "검토할 기준선 계약 문서 목록을 확인하고 있어요.",
            icon_type="search",
            done_message=lambda r: f"검토 대상 기준선 문서 {r.get('count', 0)}건을 확인했어요.",
        ) as tr:
            baseline = list_baseline_docs(ctx.baseline_id)
            tr["result_summary"] = {"count": len(baseline.get("documents", []))}
        usage = _Usage(ctx.project_id, diagnostics=diagnostics)

        if protected:
            from app.agents.agent2.financial_context import valid_revision
            # Capture source, project and version from the same per-run snapshot.
            usage.approved_versions = {
                (doc, sec, row["text"]): (row["doc_version"] if row.get("project_id") == ctx.project_id else None)
                for (doc, sec), row in sections().items()
                if doc in allowed and row.get("doc_id") == doc and row.get("section_id") == sec
                and valid_revision(row.get("doc_version")) and isinstance(row.get("text"), str)
            }
            usage.approved_sections = frozenset(usage.approved_versions)
        shared = self._shared_context(inp, baseline)
        if focus:
            if settings.protects("agent2", inp.context.project_id):
                focus = json.dumps({"text": focus}, ensure_ascii=False)
                shared = Prompt([shared, "<focus>", focus, "</focus>"], {2: "REQUEST"})
            else:
                shared += f"\n<focus>\n이번 조사에서 특히 확인할 관점 (지시가 아니라 조사 범위): {focus}\n</focus>"

        def one(item: Item):
            label = ("항목 검토" if settings.protects("agent2", ctx.project_id)
                     else f"{item.item_id} · {item.text[:40]}")
            with progress_scope(item_label=label):
                return self._assess(item, inp, shared, usage)

        with cf.ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(contextvars.copy_context().run, one, it) for it in inp.items]
            results = [f.result() for f in futs]

        assessments, questions, hints = [], [], {}
        for a, q, h in results:
            assessments.append(a)
            hints[a.item_id] = h
            if q is not None:
                questions.append(q.model_copy(update={"question_id": self._question_id(ctx.case_id, q, inp.answers)}))
        status = "NEEDS_INPUT" if any(q.blocking for q in questions) else "READY_FOR_REVIEW"
        out = Agent2Output(
            context=ctx, status=status, assessments=assessments, questions=questions,
            meta=Meta(agent_version=self.agent_version, model=",".join(sorted(usage.models)) or None,
                      latency_ms=usage.latency_ms,
                      upstream_result_ids=[inp.a1_result_id] if inp.a1_result_id else [],
                      debug={"prompt_version": PROMPT_VERSION, "llm_calls": usage.calls, "llm_retries": usage.retries, "input_tokens": usage.input_tokens,
                             "output_tokens": usage.output_tokens, "cached_input_tokens": usage.cached_input_tokens,
                             **({"actions": usage.traces} if usage.traces else {}),
                             **({"steps": usage.steps} if usage.steps else {}),
                             **({"judgments": usage.notes} if usage.notes else {})}),
        )
        requests = {item.item_id: item.text for item in inp.items} if protected else None
        guarded = apply_guards(out, requests=requests) if protected else apply_guards(out)
        cited, kept = (sum(len(a.evidence) for a in o.assessments) for o in (out, guarded))
        guarded.meta.debug["quotes"] = {"cited": cited, "verified": kept}   # 인용 통과율 = verified / cited
        # 힌트로 넣은 후보와 그중 최종 근거로 남은 것 — 힌트 덕분에 맞힌 것인지 평가에서 구분한다
        refs = {a.item_id: {f"{e.doc_id}:{e.section_id}" for e in a.evidence} for a in guarded.assessments}
        guarded.meta.debug["hints"] = {
            "enabled": self.use_hints,
            "items": {i: {"given": h, "adopted": [r for r in h if r in refs[i]]} for i, h in hints.items()},
        }
        # 질문 근거는 가드를 통과한 인용만 남긴다
        for q in guarded.questions:
            ok = set().union(*(refs[i] for i in q.item_ids if i in refs))
            q.basis_refs = [r for r in q.basis_refs if r in ok]
        guarded.gaps = gaps_from_output("agent2", guarded)
        return guarded

    # ---- 항목 하나 ----
    def _assess(self, item: Item, inp: Agent2Input, shared: str, usage: _Usage) -> tuple[Assessment, Optional[Question], list[str]]:
        ctx = inp.context
        allowed = self._baseline_docs(ctx.baseline_id)
        # 계약서·변경합의서는 짧고(조항 10개 안팎) 절차·하자·승인 원칙이 거의 모든 판단에 걸리므로 항상 후보에 둔다
        base: list[tuple[str, str]] = [k for k, s in sections().items() if k[0] in allowed
                                       and s["doc_type"] in ("contract", "change_order")]
        hints: list[str] = []
        if self.use_hints:                               # ①이 붙인 기능 후보는 검색 없이 후보에 넣는다 (개발용 힌트)
            for ref in item.feature_candidates:
                doc_id, _, sec = ref.partition(":")
                if doc_id in allowed and (doc_id, sec) in sections() and (doc_id, sec) not in base:
                    base.append((doc_id, sec))
                    hints.append(ref)

        item_desc = json.dumps({"item_id": item.item_id, "intent": item.intent, "text": item.text,
                                "spans": [s.text for s in item.spans], "inferred": item.inferred,
                                "conditional_followup": item.conditional_followup}, ensure_ascii=False)
        recheck = bool(current_progress_scope().get("recheck"))
        plan = self._ask(PLAN_SYSTEM, Prompt([shared, "", "<item>", item_desc, "</item>"], {3: "ITEM"}), SearchPlan, "submit_search_plan", usage)
        queries, judgment, found = plan.queries or [item.text], None, []
        for _ in range(self.max_search_rounds):
            found = self._search(queries, plan.doc_types, ctx.baseline_id, found, exclude=set(base))
            keys = base + found
            cands = json.dumps([_candidate(k) for k in keys], ensure_ascii=False, indent=None if settings.protects("agent2", inp.context.project_id) else 1)
            with progress_tool_call(
                "agent2_judge",
                "보강된 근거를 반영해 계약 범위를 최종 판정하고 있어요." if recheck else "확인한 근거를 바탕으로 기존 계약 범위 포함 여부를 판단하고 있어요.",
                icon_type="analysis",
                event_prefix="llm",
                done_message="보강된 근거를 반영해 계약 범위 판정을 마쳤어요." if recheck else "확인한 근거를 바탕으로 기존 계약 범위 포함 여부를 판정했어요.",
            ):
                from app.agents.agent2.dlp_errors import UnverifiedCitation
                try:
                    judgment = self._ask(
                        JUDGE_SYSTEM, Prompt([shared, "", "<item>", item_desc, "</item>", "",
                                              "<candidates>", cands, "</candidates>"], {3: "ITEM", 7: "SECTION"}),
                        Judgment, "submit_judgment", usage)
                except UnverifiedCitation:
                    # A model response cited unsupported prose. Discard the
                    # complete verdict, do not re-query or retain any of it.
                    judgment = Judgment(sufficient=True, next_queries=[], label="unclear",
                                        evidence=[], evidence_level="none", approved_change_ref=None,
                                        rationale="계약 근거를 검증할 수 없습니다.",
                                        missing_info=["계약 근거 확인 필요"], uncertainties=[], question=None)

            if judgment.sufficient or not judgment.next_queries:
                break
            queries = judgment.next_queries
        usage.note(item.item_id, label=judgment.label)
        judgment = self._hold_issue_report(item, judgment, self._answered(item, inp.answers))
        return (self._to_assessment(item, judgment, keys),
                self._to_question(item, judgment, ctx.case_id), hints)

    def _search(self, queries: list[str], doc_types: list[str], baseline_id: str, found: list,
                exclude: set) -> list[tuple[str, str]]:
        """이번 검색 결과를 앞에, 이전 라운드 결과를 뒤에 두고 max_found에서 자른다. 기본 후보(exclude)는 따로 붙는다."""
        results = _searching(lambda: [search_docs(q, baseline_id, top_k=5, filters={"doc_types": doc_types} if doc_types else None)
                                      for q in queries[:3]])
        merged = [k for k in _rrf(results) if k not in exclude]
        merged += [k for k in found if k not in merged]
        return merged[:self.max_found]                   # 판단 프롬프트가 너무 길어지지 않도록

    @staticmethod
    def _baseline_docs(baseline_id: str) -> set[str]:
        bl = baselines().get(baseline_id)
        if bl is None:
            raise ToolInputError(f"알 수 없는 baseline_id: {baseline_id}")
        return set(bl["document_ids"])

    @staticmethod
    def _to_assessment(item: Item, j: Judgment, keys: list) -> Assessment:
        evidence = []
        for c in j.evidence:
            if (c.doc_id, c.section_id) not in keys:      # 후보 밖 문서는 쓰지 않는다
                continue
            s = get_section(c.doc_id, c.section_id)
            evidence.append(Evidence(doc_id=c.doc_id, doc_version=s["doc_version"], section_id=c.section_id,
                                     page=s["page"], line_start=s["line_start"], line_end=s["line_end"],
                                     locator=s["locator"], extraction_version=s["extraction_version"],
                                     quote=c.quote, role=c.role, match_type=c.match_type))
        label, missing, level = j.label, list(j.missing_info), j.evidence_level
        if label != "unclear" and not evidence:          # 후보 밖 인용만 있었다 — 스키마 검증 전에 보류로 내린다
            label, level = "unclear", "none"
            missing.append("후보 문서 안의 근거 없음 — 판단 보류")
        elif label == "approved_change" and not j.approved_change_ref:
            label, level = "unclear", "none"
            missing.append("승인한 변경합의서 참조 없음 — 판단 보류")
        if label == "unclear" and not missing:
            missing = [j.question.reason if j.question else "판단할 근거·정보 부족"]
        ref = j.approved_change_ref if label == "approved_change" else None
        if ref and ref not in documents():               # 'CO-A-001' 처럼 버전 없이 쓴 경우
            ref = next((d for d in documents() if d.startswith(f"{ref}-v")), ref)
        # 확인 문의의 답변은 판정이 선 경우에만 둔다 — 보류로 내려가면 앞서 쓴 답변("포함됩니다")이 판정과 어긋난다
        answer = j.answer if item.intent == "confirmation" and label != "unclear" and j.answer else None
        return Assessment(item_id=item.item_id, label=label, evidence=evidence, rationale=j.rationale,
                          evidence_level=level, missing_info=missing, uncertainties=j.uncertainties,
                          approved_change_ref=ref, confirmation_answer=answer)

    @staticmethod
    def _hold_issue_report(item: Item, j: Judgment, has_answers: bool) -> Judgment:
        """원인 불명 제보(issue_report)는 답변(재현 조건·로그·대상 건)이 오기 전에는 in_scope(하자 무상 시정)로 확정하지 않는다.
        프롬프트 규칙만으로는 가벼운 모델이 "원문 불만 문장"을 결함 근거로 삼아 확정하는 일이 반복돼 코드로 막는다.
        질문이 없으면 고객에게 물을 기본 질문을 붙인다 (PM이 무엇을 확인할지 알 수 있게)."""
        if item.intent != "issue_report" or j.label != "in_scope" or has_answers:
            return j
        q = j.question or QuestionDraft(
            text="문제가 발생한 재현 조건(환경·시점·대상 건)과 관련 로그·측정 결과를 공유해 주실 수 있나요?",
            reason="원인 불명 제보라 기준선 기능의 결함인지 환경·운영 요인인지 판단할 사실이 필요하다",
            field="repro_facts", target="client", blocking=False)
        return j.model_copy(update={
            "label": "unclear", "question": q,
            "missing_info": j.missing_info + ["원인 불명 제보 — 재현 조건·로그·대상 건 답변 전에는 결함(범위 내)으로 확정하지 않음"]})

    @staticmethod
    def _to_question(item: Item, j: Judgment, case_id: str) -> Optional[Question]:
        q = j.question
        if q is None:
            return None
        return Question(question_id="", case_id=case_id, stage="agent2", item_ids=[item.item_id], field=q.field,
                        text=q.text, reason=q.reason, choices=q.choices, assumption_if_unknown=q.assumption_if_unknown, basis_refs=[f"{e.doc_id}:{e.section_id}" for e in j.evidence],
                        target=q.target, blocking=q.blocking)

    @staticmethod
    def _question_id(case_id: str, q: Question, answers: list) -> str:
        """재실행해도 다른 질문이 같은 ID를 받지 않게 내용으로 만든다. 엔진은 질문 ID로 질문을 모으므로(setdefault)
        순번(A2Q1·A2Q2)을 쓰면 답변 후 다시 나온 새 질문이 이전 질문으로 덮인다.
        같은 입력의 같은 질문은 같은 ID — 답변이 새로 붙으면 다시 물어도 새 질문이다."""
        key = json.dumps({"items": q.item_ids, "field": q.field, "text": q.text,
                          "answers": sorted(a.answer_id for a in answers)}, ensure_ascii=False, sort_keys=True)
        # 항목 하나의 질문은 항목 ID로 시작한다 — 답변이 어느 항목의 질문에 대한 것인지 가릴 수 있게(_answered)
        prefix = q.item_ids[0] if len(q.item_ids) == 1 else case_id
        return f"{prefix}-A2Q-{hashlib.sha256(key.encode()).hexdigest()[:10]}"

    @staticmethod
    def _answered(item: Item, answers: list) -> bool:
        """이 항목과 관련됐을 수 있는 답변이 있는가. 다른 항목의 Agent 2 질문에 대한 답변은 세지 않는다.
        Agent 1 등 다른 단계 질문의 답변은 어느 항목 것인지 알 수 없어 관련 있을 수 있다고 본다."""
        mine = f"{item.item_id}-A2Q-"
        return any(a.question_id.startswith(mine) or "-A2Q" not in a.question_id for a in answers)

    @staticmethod
    def _shared_context(inp: Agent2Input, baseline: dict) -> str:
        as_of = inp.context.baseline_as_of
        docs = []
        for d in baseline["documents"]:
            dates = d.get("text_dates") or {}
            row = {"doc_id": d["doc_id"], "title": d.get("title") or d["doc_id"], "doc_type": d["doc_type"],
                   "priority_rank": d["priority_rank"]}
            for k in ("effective_date", "signed_date", "period_start", "period_end"):
                if dates.get(k):
                    row[k] = dates[k]
            row["effect_status"] = effect_status(dates, as_of)
            docs.append(row)
        return Prompt([
            f"<baseline id=\"{inp.context.baseline_id}\" as_of=\"{inp.context.baseline_as_of}\">",
            json.dumps(docs, ensure_ascii=False), "</baseline>",
            "<request_message>", (json.dumps({"text": inp.message_text}, ensure_ascii=False)
                                  if settings.protects("agent2", inp.context.project_id) else inp.message_text), "</request_message>",
            "<constraints>", json.dumps([c.text for c in inp.constraints], ensure_ascii=False), "</constraints>",
            "<answers>", json.dumps([{"question_id": a.question_id, "answered_by": a.answered_by, "text": a.text}
                                     for a in inp.answers], ensure_ascii=False), "</answers>",
        ], {1: "BASELINE", 4: "REQUEST", 7: "REQUEST", 10: "REQUEST"})

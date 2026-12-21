"""② 도구 사용 에이전트: LLM이 매 턴 다음 행동(도구 호출 또는 최종 판단)을 고른다.

    관찰(항목·기준선·지금까지의 도구 결과) → LLM이 행동 선택 → 코드가 도구 실행 → 결과를 관찰에 추가 → 반복
    LLM이 submit_judgment를 고르면 끝난다. max_steps를 넘기면 도구 없이 최종 판단만 요청한다.

LLM이 고르는 것: 어떤 도구를, 어떤 인자로, 몇 번, 언제 끝낼지.
코드가 강제하는 것 (LLM이 건너뛸 수 없음):
  - 도구는 이 실행의 기준선 문서만 보여 준다 (baseline_id는 LLM 인자가 아니다)
  - 근거로 쓸 수 있는 것은 이 실행에서 실제로 본 섹션뿐이다
  - 최종 판단은 기존과 같은 가드(인용 검증·근거 없음 → unclear)를 거친다
공통 클라이언트는 한 번에 구조화 출력 하나만 지원하므로, 행동 선택을 구조화 출력(AgentStep)으로 받는다.
"""
import json
from typing import Literal, Optional

from pydantic import Field
from schema.schemas import Agent2Input, Assessment, Item, Question

from app.agents.agent2.hold_counts import Prompt
from app.agents.agent2.agent import DocType, Judgment, LlmAgent2, _LlmOut, _searching, _Usage
from app.agents.agent2.guards import find_exclusion_phrase
from app.core.config import settings
from app.agents.agent2.prompts import AGENT_SYSTEM, FINAL_SYSTEM, MULTI_ACTION_NOTE, READ_BATCH_NOTE
from app.kb.loader import documents, sections
from app.orchestration.progress import (
    current_progress_scope, emit_progress, format_doc_display_name, format_doc_type_label, progress_tool_call,
)
from app.tools.doc_review import compare_values, extract_values, find_same_items
from app.tools.doc_tools import get_section, search_docs
from app.tools.errors import ToolInputError

AGENT_VERSION = "a2-agent-0.1.0"
Action = Literal["search_docs", "get_section", "find_same_items", "compare_values", "submit_judgment"]


class AgentStep(_LlmOut):
    """LLM이 고르는 다음 행동 하나. action에 맞는 인자만 채운다."""
    thought: str = Field(description="이 행동을 고른 이유 한두 문장")
    action: Action
    query: Optional[str] = Field(None, description="search_docs: 검색어")
    doc_types: list[DocType] = Field([], description="search_docs: 좁힐 문서 종류. 비우면 전체")
    doc_id: Optional[str] = Field(None, description="get_section·find_same_items: 문서 ID")
    section_id: Optional[str] = Field(None, description="get_section·find_same_items: 섹션 ID")
    section_refs: list[str] = Field([], description="get_section 묶음 읽기: \"doc_id:section_id\" 여러 개 (허용될 때만)")
    refs: list[str] = Field([], description="compare_values: 비교할 읽은 섹션 \"doc_id:section_id\" 2개 이상")
    judgment: Optional[Judgment] = Field(None, description="submit_judgment: 최종 판단")


class ActionCall(_LlmOut):
    """여러 행동 모드(#149)의 도구 호출 하나. action에 맞는 인자만 채운다."""
    action: Action
    query: Optional[str] = Field(None, description="search_docs: 검색어")
    doc_types: list[DocType] = Field([], description="search_docs: 좁힐 문서 종류. 비우면 전체")
    doc_id: Optional[str] = Field(None, description="get_section·find_same_items: 문서 ID")
    section_id: Optional[str] = Field(None, description="get_section·find_same_items: 섹션 ID")
    section_refs: list[str] = Field([], description="get_section 묶음 읽기: \"doc_id:section_id\" 여러 개 (허용될 때만)")
    refs: list[str] = Field([], description="compare_values: 비교할 읽은 섹션 \"doc_id:section_id\" 2개 이상")
    judgment: Optional[Judgment] = Field(None, description="submit_judgment: 최종 판단 (목록의 첫 번째일 때만)")


class AgentSteps(_LlmOut):
    """LLM이 고르는 다음 행동 목록 (#149). 위에서부터 차례로 실행한다."""
    thought: str = Field(description="이 행동들을 고른 이유 한두 문장")
    actions: list[ActionCall] = Field(description="차례로 실행할 도구 호출. submit_judgment는 첫 번째(유일한) 행동으로만")


class ToolAgent2(LlmAgent2):
    agent_version = AGENT_VERSION
    max_steps = 8                                        # 항목당 도구 호출 상한 (비용·지연 울타리)
    snippet_chars = 160                                  # 검색 결과는 앞부분만 보여 주고 전문은 get_section으로
    max_actions = 4                                      # 여러 행동 모드에서 한 응답에 실행하는 호출 수 상한 (#149)

    @property
    def multi_action(self) -> bool:
        return bool(settings.agent2_multi_action)

    @property
    def read_batch(self) -> int:                         # 묶음 읽기 상한 (#144). 1이면 기존처럼 한 개씩
        return max(1, settings.agent2_read_batch)

    def _system(self, base: str) -> str:
        """판단 규칙(프롬프트 버전 파일) + 켜진 실험 설정에 맞는 도구 사용 안내. 항목 내내 같아 캐시 앞부분이 유지된다."""
        notes = []
        if self.read_batch > 1 and READ_BATCH_NOTE:
            notes.append(READ_BATCH_NOTE.replace("{n}", str(self.read_batch)))
        if self.multi_action and MULTI_ACTION_NOTE:
            notes.append(MULTI_ACTION_NOTE.replace("{n}", str(self.max_actions)))
        return base + ("\n" + "\n".join(notes) if notes else "")

    def _assess(self, item: Item, inp: Agent2Input, shared: str, usage: _Usage) -> tuple[Assessment, Optional[Question], list[str]]:
        ctx = inp.context
        allowed = self._baseline_docs(ctx.baseline_id)
        hints = [r for r in item.feature_candidates if r.partition(":")[0] in allowed] if self.use_hints else []
        item_desc = json.dumps({"item_id": item.item_id, "intent": item.intent, "text": item.text,
                                "spans": [s.text for s in item.spans], "inferred": item.inferred,
                                "conditional_followup": item.conditional_followup, "feature_hints": hints}, ensure_ascii=False)
        seen: list[tuple[str, str]] = []                 # 이번 실행에서 실제로 본 섹션 = 근거로 쓸 수 있는 범위
        read: dict[tuple[str, str], dict] = {}           # get_section으로 읽은 전문 — 관찰에 한 번만 싣는다
        history: list[dict] = []
        judgment: Optional[Judgment] = None
        index = self._contract_index(allowed)
        # 변경합의서 '변경 대상' 조항은 항목마다 처음부터 읽은 상태로 시작한다 — 검색 요약만 보고 넘어가
        # 범위 밖 판단이 미확인 보류로 내려가던 문제(CR-06)를 막는다. 승인 내용 확인을 LLM 선택에 맡기지 않는다.
        self._preload_change_orders(allowed, seen, read)

        def observe(steps_left: int) -> str:
            return self._observation(shared, item_desc, index, read, history, steps_left)

        pushed_back = False
        recheck = bool(current_progress_scope().get("recheck"))
        for n in range(self.max_steps):
            start_msg = (
                "추가 근거와 기존 판단을 대조하며 다음 조사를 결정하고 있어요." if recheck
                else ("항목 내용과 계약 문서 목록을 읽고 조사 계획을 세우고 있어요." if n == 0
                      else "확인한 조항을 바탕으로 추가 조사 또는 범위 판정을 진행하고 있어요.")
            )
            with progress_tool_call(
                "agent2_step",
                start_msg,
                icon_type="analysis",
                event_prefix="llm",
                done_message="확인한 근거와 다음 조사 항목을 정리했어요.",
            ) as tr:
                if self.multi_action:
                    multi = self._ask(self._system(AGENT_SYSTEM), observe(self.max_steps - n), AgentSteps, "choose_next_actions", usage)
                    thought, calls = multi.thought, multi.actions[:self.max_actions]
                else:
                    step = self._ask(self._system(AGENT_SYSTEM), observe(self.max_steps - n), AgentStep, "choose_next_action", usage)
                    thought, calls = step.thought, [step]
                if any(c.action == "submit_judgment" and c.judgment is not None for c in calls):
                    tr["message"] = (
                        "보강된 근거를 반영해 계약 범위를 최종 판정했어요." if recheck
                        else "확인한 근거를 바탕으로 기존 계약 범위 포함 여부를 판정했어요."
                    )
                else:
                    tr["message"] = "추가로 확인할 계약 근거 항목을 정했어요."
            for i, call in enumerate(calls):
                if call.action == "submit_judgment" and call.judgment is not None:
                    if i > 0:                            # 앞 호출 결과를 보지 않고 낸 판단은 받지 않는다 (#149)
                        history.append({"action": "submit_judgment", "result": {"rejected": "앞 도구 결과를 본 뒤 제출해야 한다"}})
                        break
                    gaps = [] if pushed_back or n == self.max_steps - 1 else self._precheck(item, hints, seen, read, allowed, call.judgment)
                    if gaps:                             # 제출 전 점검 — 한 번만 되돌려 빠진 조사를 하게 한다
                        pushed_back = True
                        emit_progress(
                            "agent2_precheck_retry",
                            "기존 범위 판단 결과를 추가 근거로 재검토하고 있어요." if recheck else "빠진 계약서·과업지시서·변경합의서 조항이 없는지 다시 확인하고 있어요.",
                            icon_type="compare",
                            status="retrying",
                        )
                        history.append({"action": "submit_judgment", "result": {"rejected": "제출 전 확인 필요", "gaps": gaps}})
                        break
                    judgment = call.judgment
                    history.append({"action": "submit_judgment"})
                    break
                obs = self._run_tool(call, ctx.baseline_id, allowed, seen, read)
                if call.action in {"search_docs", "find_same_items"} and settings.protects("agent2", usage.project):
                    self._check_excerpts(obs, allowed, usage, "choose_next_actions" if self.multi_action
                                         else "choose_next_action")
                history.append({**({"thought": thought} if i == 0 else {}), "action": call.action,
                                "args": call.model_dump(include={"query", "doc_types", "doc_id", "section_id", "section_refs"},
                                                        exclude_none=True),
                                "result": obs})
            if judgment is not None:
                break
        if judgment is None:                             # 상한 도달 — 본 것만으로 판단을 강제한다
            with progress_tool_call(
                "agent2_final_judge",
                "보강된 근거를 반영해 계약 범위를 최종 판정하고 있어요." if recheck else "확인한 근거를 바탕으로 기존 계약 범위 포함 여부를 판단하고 있어요.",
                icon_type="analysis",
                event_prefix="llm",
                done_message="보강된 근거를 반영해 계약 범위 판정을 마쳤어요." if recheck else "확인한 근거를 바탕으로 계약 범위 판정을 마쳤어요.",
            ):
                judgment = self._ask(self._system(FINAL_SYSTEM), observe(0), Judgment, "submit_judgment", usage)
        # 되돌림은 한 번뿐이라 그대로 다시 제출하거나 상한까지 미루면 점검을 피할 수 있다 — 최종 판단에서 항상 다시 확인한다
        judgment = self._hold_unchecked_out_of_scope(judgment, read, allowed)

        usage.trace(item.item_id, [h["action"] for h in history], [self._step_brief(h) for h in history])
        usage.note(item.item_id, label=judgment.label)
        judgment = self._hold_issue_report(item, judgment, self._answered(item, inp.answers))
        return (self._to_assessment(item, judgment, seen),
                self._to_question(item, judgment, ctx.case_id), hints)

    # ---- 도구 실행 (울타리는 여기) ----
    def _read_many(self, refs: list[str], allowed: set[str], seen: list, read: dict) -> dict:
        """섹션 읽기. 한 개(기존과 같은 결과) 또는 묶음(상한 read_batch, #144). 전문은 <read_sections>에 싣는다."""
        keys = [tuple(r.split(":", 1)) for r in refs if ":" in r]
        if not keys:
            return {"error": "doc_id·section_id 필요"}
        if len(keys) > self.read_batch:
            return {"error": f"한 번에 최대 {self.read_batch}개 섹션까지 읽을 수 있다"}
        recheck = bool(current_progress_scope().get("recheck"))
        first_doc, first_sec = keys[0]
        doc_label, doc_badge = format_doc_display_name(documents().get(first_doc), first_doc)
        sec_heading = sections().get((first_doc, first_sec), {}).get("heading") or first_sec
        start_msg = (
            f"{doc_label}의 '{sec_heading}' 조항을 다시 대조하고 있어요."
            if recheck
            else f"{doc_label}의 '{sec_heading}' 조항 원문을 확인하고 있어요."
        )
        out, notes, errors = [], [], []
        with progress_tool_call(
            "get_section",
            start_msg,
            icon_type="document",
            args_summary={"document_name": doc_badge, "section_name": sec_heading},
            done_message=lambda r: f"{doc_label} 조항 {r.get('count', 1)}건 원문을 확인했어요.",
        ) as tr:
            for key in keys:
                if key[0] not in allowed:                # 다른 프로젝트·기준선 밖 문서는 열어 주지 않는다
                    errors.append(f"{key[0]}는 이 기준선 문서가 아님")
                    continue
                if key in read:
                    notes.append(f"{key[0]}:{key[1]} 이미 읽음")
                    continue
                try:
                    s = get_section(*key)
                except ToolInputError as e:
                    errors.append(str(e))
                    continue
                self._see(seen, key)
                meta = sections()[key]
                read[key] = {"doc_id": key[0], "section_id": key[1], "doc_type": meta["doc_type"],
                             "priority_rank": meta["priority_rank"], "heading": meta["heading"], "text": s["text"]}
                out.append(read[key])
            tr["result_summary"] = {"count": len(out) or len(keys), "document_name": doc_badge, "section_name": sec_heading}
        if len(keys) == 1:                               # 기존과 같은 모양
            if errors:
                return {"error": errors[0]}
            if notes:
                return {"note": "이미 읽음 — <read_sections> 참조"}
            return {"read": f"{out[0]['doc_id']}:{out[0]['section_id']}", "heading": out[0]["heading"]}
        result: dict = {"read": [f"{r['doc_id']}:{r['section_id']}" for r in out],
                        "headings": [r["heading"] for r in out]}
        if notes:
            result["note"] = notes
        if errors:
            result["error"] = errors
        return result

    @staticmethod
    def _check_excerpts(obs, allowed, usage, tool):
        """Inspect the local source before accepting a truncated tool result."""
        from app.agents.agent2.dlp_errors import Agent2Hold, inspection_error
        from app.agents.outbound_text import guard

        policy = None
        try:
            for row in obs.get("results", []):
                if "snippet" not in row:
                    continue
                key = row["doc_id"], row["section_id"]
                source = sections().get(key)
                if (key[0] not in allowed or not source
                        or source.get("project_id") != usage.project
                        or not source["text"].startswith(row["snippet"])):
                    raise Agent2Hold("DLP_SECTION_SCOPE")
                ref = (*key, source["text"])
                version = getattr(usage, "approved_versions", {}).get(ref)
                from app.agents.agent2.financial_context import check_provenance, same_revision, valid_row
                check_provenance(row, usage.project, version)
                if (not version or ref not in usage.approved_sections
                        or source.get("doc_id") != key[0] or source.get("section_id") != key[1]
                        or not same_revision(source.get("doc_version"), version)):
                    raise Agent2Hold("DLP_SECTION_SCOPE")
                from app.agents.agent2.financial_context import check_related_pay
                check_related_pay(source, source["text"])
                check_related_pay(row, source["text"])
                if source["text"] == row["snippet"]:
                    continue  # The whole field goes through the normal prompt guard.
                if policy is None:
                    policy = guard(usage.project, "agent2")
                    policy.collect_financial_hint = usage.diagnostics is not None
                bound = valid_row(row, "snippet")
                protected = policy.text(source["text"], evidence=True, _slot="clipped", bound=bound)
                # A cut through a protected span could expose a partial token.
                if protected != source["text"]:
                    row["snippet"] = "[PRIVATE]"
        except Exception as exc:
            failure = exc if isinstance(exc, Agent2Hold) else inspection_error(exc)
            usage.record_hold(tool, failure, policy, "SECTION")
            raise failure from None

    def _run_tool(self, step: "AgentStep | ActionCall", baseline_id: str, allowed: set[str], seen: list, read: dict) -> dict:
        try:
            if step.action == "search_docs":
                if not step.query:
                    return {"error": "query 필요"}
                recheck = bool(current_progress_scope().get("recheck"))
                target_doc_labels = list(dict.fromkeys(
                    format_doc_type_label(dt) for dt in (step.doc_types or [])
                ))
                scope_doc_text = "·".join(target_doc_labels) if target_doc_labels else "계약 문서"
                start_msg = (
                    f"{scope_doc_text}에서 '{step.query}' 관련 근거를 추가로 검색하고 있어요."
                    if recheck
                    else f"{scope_doc_text}에서 '{step.query}'를 검색하고 있어요."
                )
                found_doc_labels: list[str] = []
                with progress_tool_call(
                    "search_docs",
                    start_msg,
                    icon_type="search",
                    args_summary={
                        "query": step.query,
                        **({"document_name": scope_doc_text} if target_doc_labels else {}),
                    },
                    done_message=lambda r: (
                        (
                            f"{(r.get('document_name') or '계약 문서')}에서 추가 근거 {r.get('count', 0)}건을 발견했어요."
                            if recheck
                            else f"{(r.get('document_name') or '계약 문서')}에서 관련 조항 {r.get('count', 0)}건을 발견했어요."
                        )
                        if (r.get("count") or 0) > 0
                        else (f"추가 검색에서 일치 조항이 없어 다른 조건으로 확인하고 있어요." if recheck else f"'{step.query}' 조건으로는 일치하는 조항이 없어 다른 키워드로 찾고 있어요.")
                    ),
                ) as tr:
                    res = _searching(lambda: search_docs(step.query, baseline_id, top_k=5,
                                                         filters={"doc_types": step.doc_types} if step.doc_types else None))
                    all_docs = documents()
                    found_doc_labels = list(dict.fromkeys(
                        format_doc_display_name(all_docs.get(r["doc_id"]), r["doc_id"])[0]
                        for r in res
                    ))
                    found_doc_text = "·".join(found_doc_labels[:2]) if found_doc_labels else scope_doc_text
                    tr["result_summary"] = {
                        "count": len(res),
                        **({"document_name": found_doc_text} if found_doc_labels else {}),
                    }
                for r in res:
                    self._see(seen, (r["doc_id"], r["section_id"]))
                return {"results": [{"doc_id": r["doc_id"], "section_id": r["section_id"],
                                     "heading": sections()[(r["doc_id"], r["section_id"])]["heading"],
                                     # 이미 읽은 섹션은 snippet을 다시 싣지 않는다
                                     **({"read": True} if (r["doc_id"], r["section_id"]) in read
                                        else {"snippet": r["text"][:self.snippet_chars]})} for r in res]}
            if step.action == "compare_values":
                with progress_tool_call(
                    "compare_values",
                    "계약서와 과업지시서·변경합의서 조항을 비교하고 있어요.",
                    icon_type="compare",
                    done_message="문서 간 조항과 조건 비교를 마쳤어요.",
                ):
                    return self._compare(step.refs, read)
            if step.action == "get_section" and step.section_refs:
                return self._read_many(step.section_refs, allowed, seen, read)
            if not step.doc_id or not step.section_id:
                return {"error": "doc_id·section_id 필요"}
            if step.doc_id not in allowed:               # 다른 프로젝트·기준선 밖 문서는 열어 주지 않는다
                return {"error": f"{step.doc_id}는 이 기준선 문서가 아님"}
            if step.action == "get_section":
                return self._read_many([f"{step.doc_id}:{step.section_id}"], allowed, seen, read)
            if step.action == "find_same_items":
                with progress_tool_call(
                    "find_same_items",
                    "다른 기준선 문서에서 같은 기능·조항을 비교 탐색하고 있어요.",
                    icon_type="compare",
                    done_message="유사 조항 탐색을 마쳤어요.",
                ):
                    return self._find_same((step.doc_id, step.section_id), allowed, seen, read)
            return {"error": "judgment 없이 submit_judgment"}
        except ToolInputError as e:                      # 잘못된 섹션 ID 등 — 에이전트가 고칠 수 있게 결과로 돌려준다
            return {"error": str(e)}

    def _find_same(self, key: tuple[str, str], allowed: set[str], seen: list, read: dict) -> dict:
        """읽은 섹션과 같은 내용을 다른 기준선 문서에서 찾는다 (조항 코드 일치 + 어휘 겹침).
        같은 기능이 SOW·명세·견적에서 다르게 적힌 것을 놓치지 않게 한다. 찾은 섹션은 검색 결과처럼 근거 후보가 된다."""
        if key not in read:
            return {"error": "먼저 get_section으로 읽은 섹션만 기준으로 찾을 수 있다"}
        docs: dict[str, dict] = {}
        for (doc_id, section_id), s in sections().items():
            if doc_id in allowed and doc_id != key[0]:
                docs.setdefault(doc_id, {"document_id": doc_id, "version_no": 1, "items": []})["items"].append(
                    {"item_id": section_id, "code": None, "heading": s["heading"], "text": s["text"]})
        base = read[key]
        hits = find_same_items(f"{base['heading']} {base['text']}", list(docs.values()), top_k=5)
        out = []
        for h in hits:
            k = (h["document_id"], h["key"].split("#", 1)[1])
            self._see(seen, k)
            out.append({"doc_id": k[0], "section_id": k[1], "doc_type": sections()[k]["doc_type"], "heading": sections()[k]["heading"],
                        "score": h["score"], **({"read": True} if k in read else {"snippet": h["snippet"][:self.snippet_chars]})})
        return {"results": out} if out else {"results": [], "note": "다른 문서에서 같은 내용을 찾지 못함"}

    @staticmethod
    def _compare(refs: list[str], read: dict) -> dict:
        """읽은 섹션들의 금액·날짜·기간·수량·비율. 섹션마다 값을 보여 주고, 첫 섹션과 다른 값을 짝지어 알려 준다.
        값이 다르다고 바로 충돌은 아니다(다른 항목의 값일 수 있음) — 판단은 원문을 보고 한다."""
        keys = [tuple(r.split(":", 1)) for r in refs if ":" in r]
        if len(keys) < 2:
            return {"error": "refs에 읽은 섹션 \"doc_id:section_id\"를 2개 이상"}
        missing = [f"{d}:{s}" for d, s in keys if (d, s) not in read]
        if missing:
            return {"error": f"먼저 get_section으로 읽어야 한다: {missing}"}
        values = {f"{d}:{s}": [{"kind": v["kind"], "raw": v["raw"], "context": v["context"]} for v in extract_values(read[(d, s)]["text"])][:12]
                  for d, s in keys}
        first = keys[0]
        diffs = {f"{first[0]}:{first[1]} → {d}:{s}": compare_values(read[first]["text"], read[(d, s)]["text"])[:8] for d, s in keys[1:]}
        return {"values": values, "differences": diffs}

    @staticmethod
    def _see(seen: list, key: tuple[str, str]) -> None:
        if key not in seen:
            seen.append(key)

    @staticmethod
    def _precheck(item: Item, hints: list[str], seen: list, read: dict, allowed: set[str],
                  judgment: Optional[Judgment] = None) -> list[str]:
        """프롬프트로는 지켜지지 않던 조사 누락을 코드가 잡는다 (평가 트레이스에서 반복 확인된 누락)."""
        gaps = []
        unseen = [h for h in hints if tuple(h.split(":", 1)) not in seen]
        if unseen:
            gaps.append(f"①이 준 기능 후보 {unseen}를 아직 보지 않았다. get_section으로 읽고 판단에 반영하라")
        if item.intent == "defect":
            defect = [k for k, s in sections().items() if k[0] in allowed and s["doc_type"] == "contract"
                      and "하자" in s["heading"]]
            if defect and not any(k in read for k in defect):
                gaps.append(f"결함(defect) 항목인데 계약서 하자 조항 {[f'{d}:{c}' for d, c in defect]}을 읽지 않았다")
        if judgment is not None and judgment.label == "out_of_scope":
            unread = ToolAgent2._unread_change_orders(read, allowed)
            if unread:
                gaps.append("범위 밖으로 판단하기 전에 이 기준선의 변경합의서마다 무엇을 승인했는지 확인하라. "
                            f"아직 읽지 않은 변경합의서의 변경 대상 조항: {unread}")
        if judgment is not None and judgment.label == "in_scope":
            evidence = getattr(judgment, "evidence", None) or []
            contradiction = next(
                (find_exclusion_phrase(c.quote) for c in evidence
                 if c.role == "basis" and c.match_type != "not_mentioned" and find_exclusion_phrase(c.quote)),
                None,
            )
            if contradiction:
                gaps.append(
                    f"인용한 근거에 부정·제외 표현('{contradiction}')이 포함되어 있는데 in_scope로 판단했습니다. "
                    "기능·지역 제외 조건이면 out_of_scope로, 해석이 모호하면 unclear로 다시 판단하세요."
                )
        return gaps

    @staticmethod
    def _change_order_targets(allowed: set[str]) -> list[tuple[str, str]]:
        """기준선의 변경합의서마다 '변경 대상' 조항(없으면 첫 섹션) 하나."""
        out = []
        for doc_id in sorted({k[0] for k, s in sections().items() if k[0] in allowed and s["doc_type"] == "change_order"}):
            secs = [k for k in sections() if k[0] == doc_id]
            out.append(next((k for k in secs if "변경 대상" in sections()[k]["heading"]), secs[0]))
        return out

    def _preload_change_orders(self, allowed: set[str], seen: list, read: dict) -> None:
        for key in self._change_order_targets(allowed):
            if key in read:
                continue
            try:
                s = get_section(*key)
            except ToolInputError:
                continue
            self._see(seen, key)
            meta = sections()[key]
            read[key] = {"doc_id": key[0], "section_id": key[1], "doc_type": meta["doc_type"],
                         "priority_rank": meta["priority_rank"], "heading": meta["heading"], "text": s["text"]}

    @staticmethod
    def _unread_change_orders(read: dict, allowed: set[str]) -> list[str]:
        """최초 범위에서 제외(OUT)된 기능도 이후 변경합의서로 승인됐을 수 있다 — 확인 없이 범위 밖이면 이중 청구 위험.
        변경합의서가 여럿이면 다른 기능을 승인한 문서만 읽고 넘어갈 수 있어, 문서마다 '변경 대상' 조항을 확인한다.
        항목 시작 시 미리 읽으므로 보통 비어 있다 — 조항 읽기에 실패한 경우를 위한 안전장치로 남긴다."""
        unread = []
        for target in ToolAgent2._change_order_targets(allowed):
            if any(k in read for k in sections() if k[0] == target[0]):
                continue
            unread.append(f"{target[0]}:{target[1]} {sections()[target]['heading']}")
        return unread

    @staticmethod
    def _hold_unchecked_out_of_scope(j: Judgment, read: dict, allowed: set[str]) -> Judgment:
        """변경합의서를 읽지 않은 범위 밖 판단은 경로(되돌림 후 재제출·단계 상한 강제 판단·마지막 단계 제출)와 상관없이 보류로 내린다."""
        if j.label != "out_of_scope":
            return j
        unread = ToolAgent2._unread_change_orders(read, allowed)
        if not unread:
            return j
        return j.model_copy(update={
            "label": "unclear",
            "missing_info": j.missing_info + [f"변경합의서 승인 여부 미확인 — 범위 밖으로 확정하기 전에 확인 필요: {unread}"]})

    @staticmethod
    def _step_brief(h: dict) -> dict:
        """행동 하나를 짧게: 검색어와 결과 순위(via 포함), 읽은 조항, 오류. 원문은 넣지 않는다."""
        out = {"action": h["action"], **h.get("args", {})}
        r = h.get("result") or {}
        if "results" in r:
            out["hits"] = [f"{x['doc_id']}:{x['section_id']}" + ("*" if x.get("read") else "") for x in r["results"]]
        if "differences" in r:
            out["differences"] = sum(len(v) for v in r["differences"].values())
        for k in ("read", "note", "error", "rejected", "gaps"):
            if k in r:
                out[k] = r[k]
        return out

    @staticmethod
    def _contract_index(allowed: set[str]) -> list[dict]:
        """계약서·변경합의서 조항 목록(제목만). 하자·우선순위·변경 승인 조항을 놓치지 않게 첫 관찰부터 보여 준다.
        목록에 있다고 근거로 쓸 수 있는 것은 아니다 — 인용하려면 get_section으로 읽어야 한다."""
        return [{"doc_id": s["doc_id"], "section_id": s["section_id"], "doc_type": s["doc_type"], "heading": s["heading"]}
                for (d, _), s in sections().items() if d in allowed and s["doc_type"] in ("contract", "change_order")]

    @staticmethod
    def _observation(shared: str, item_desc: str, index: list[dict], read: dict, history: list[dict],
                     steps_left: int) -> str:
        dump = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
        head = [shared, "", "<item>", item_desc, "</item>", "", "<contract_sections>", dump(index), "</contract_sections>", ""]
        body = ["<read_sections>", dump(list(read.values())), "</read_sections>", "", "<history>", dump(history), "</history>"]
        return Prompt(head + body + [f"<steps_left>{steps_left}</steps_left>"],
                      {3: "ITEM", 7: "SECTION", 11: "SECTION", 15: "HISTORY"})

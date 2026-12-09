"""LangGraph workflow nodes for the Change Request AI Chatbot."""

from __future__ import annotations

from typing import Any

from app.agents.chat.citations import verify_and_build_citations
from app.agents.chat.prompts import ANSWER_SYSTEM, ROUTE_SYSTEM
from app.agents.chat.retriever import retrieve_baseline_documents
from app.agents.chat.schemas import (
    AnswerDraft,
    ChatAnalysisContext,
    RouteDecision,
)
from app.agents.chat.state import ChatState
from app.llm.base import LlmClient

MAX_HISTORY_TURNS = 8
MAX_HISTORY_CHARS = 4000
MAX_ORIGINAL_TEXT_CHARS = 4000
MAX_ESTIMATE_LINES = 30


def _format_history(history: list[dict[str, str]]) -> str:
    if not history:
        return "(이전 대화 없음)"
    recent = history[-MAX_HISTORY_TURNS:]
    lines: list[str] = []
    total = 0
    for msg in recent:
        role_label = "사용자" if msg.get("role") == "user" else "AI"
        content = (msg.get("content") or "").strip()
        if not content:
            continue
        line = f"- {role_label}: {content[:800]}"
        if total + len(line) > MAX_HISTORY_CHARS:
            break
        lines.append(line)
        total += len(line)
    return "\n".join(lines) if lines else "(이전 대화 없음)"


def _format_context(ctx: ChatAnalysisContext, state: ChatState) -> str:
    parts: list[str] = []
    parts.append(
        f"[변경 요청 기본 정보]\n"
        f"- CR 번호: {ctx.cr_number or '미지정'}\n"
        f"- 제목: {ctx.title or '미지정'}\n"
        f"- 진행 상태: {ctx.progress_status or '미지정'}\n"
        f"- 검토 버전: {ctx.review_version_no if ctx.review_version_no is not None else '없음'} (상태: {ctx.review_status or '없음'})\n"
        f"- 기준선 버전: {ctx.baseline_version_no if ctx.baseline_version_no is not None else '없음'} (ID: {state.get('baseline_id') or '없음'})\n"
        f"- 분석 실행 상태: Run={ctx.analysis_run_status or '없음'}, 항목분해={ctx.decomposition_status or '없음'}, "
        f"범위분석={ctx.scope_analysis_status or '없음'}, 영향산정={ctx.impact_analysis_status or '없음'}"
    )

    if ctx.original_text:
        orig = ctx.original_text.strip()
        if len(orig) > MAX_ORIGINAL_TEXT_CHARS:
            orig = orig[:MAX_ORIGINAL_TEXT_CHARS] + f"\n...(원문 {len(orig)}자 중 {MAX_ORIGINAL_TEXT_CHARS}자만 포함, 이하 생략됨)"
        parts.append(f"[변경 요청 원문]\n{orig}")

    if ctx.items:
        item_lines: list[str] = ["[요청 항목별 AI 범위 분석 및 PM 확정 판단]"]
        for idx, item in enumerate(ctx.items, 1):
            ev_texts = []
            for ev in item.ai_evidences:
                title = ev.document_title or ev.doc_id or "문서"
                page = f" {ev.page}쪽" if ev.page is not None else ""
                quote = f' "{ev.quote[:240]}"' if ev.quote else ""
                ev_texts.append(f"({title}{page}{quote})")
            ev_summary = "; ".join(ev_texts) if ev_texts else "없음"
            item_lines.append(
                f"{idx}. item_id={item.request_item_id} | 유형={item.item_type or '-'} | 내용={item.content}\n"
                f"   - AI 범위판단: {item.ai_scope_label or '미완료'} (근거수준: {item.ai_evidence_level or '-'})"
                f" | 사유: {item.ai_rationale or '없음'}\n"
                f"   - AI 인용근거: {ev_summary}\n"
                f"   - PM 확정판단: {item.pm_scope_status or '미확정'} | 사유: {item.pm_judgment_reason or '없음'}"
            )
        parts.append("\n".join(item_lines))
    else:
        parts.append("[요청 항목] 아직 추출/등록된 요청 항목이 없습니다.")

    if ctx.estimate and (ctx.estimate.total_md is not None or ctx.estimate.lines):
        est = ctx.estimate
        est_lines = [
            f"[공수 및 견적 결과]\n"
            f"- 총 공수(MD): {est.total_md if est.total_md is not None else '미산정'}\n"
            f"- 직무별 MD: {est.md_by_role or {}}\n"
            f"- 통화: {est.currency or '미지정'} | 공급가액: {est.supply_amount} | VAT 포함: {est.total_with_vat}"
        ]
        if est.total_cost is not None or est.margin is not None:
            est_lines.append(f"- 내부원가: {est.total_cost} | 마진율: {est.margin}")
        if est.estimation_basis_notes:
            est_lines.append(f"- 산정 기준: {est.estimation_basis_notes}")
        total_lines = len(est.lines)
        for line in est.lines[:MAX_ESTIMATE_LINES]:
            est_lines.append(
                f"  * line_id={line.estimate_line_id} | item_id={line.request_item_id} | "
                f"직무={line.job_role_code} | 작업={line.task} | MD={line.estimated_md} | "
                f"청구={line.billable} | 상태={line.estimate_status} | 가정={line.assumptions or '없음'}"
            )
        if total_lines > MAX_ESTIMATE_LINES:
            est_lines.append(f"  ...(전체 {total_lines}건 중 {MAX_ESTIMATE_LINES}건만 포함, 나머지 생략됨)")
        parts.append("\n".join(est_lines))
    else:
        parts.append("[공수 및 견적 결과] 아직 산정된 공수·견적 정보가 없습니다.")

    return "\n\n".join(parts)


def prepare_context_node(state: ChatState) -> dict[str, Any]:
    history_text = _format_history(state.get("conversation_history") or [])
    ctx = state["analysis_context"]
    context_text = _format_context(ctx, state)
    return {
        "history_text": history_text,
        "context_text": context_text,
        "retrieved_documents": [],
        "citations": [],
    }


def make_route_node(llm: LlmClient):
    def route_and_resolve_node(state: ChatState) -> dict[str, Any]:
        user_prompt = (
            f"[최근 대화 이력]\n{state['history_text']}\n\n"
            f"[변경 요청 컨텍스트]\n{state['context_text']}\n\n"
            f"[현재 사용자 질문]\n{state['question']}"
        )
        res = llm.complete_structured(
            system=ROUTE_SYSTEM,
            user=user_prompt,
            schema=RouteDecision,
            tool_name="route_chat_question",
            max_tokens=512,
        )
        decision = res.parsed
        return {
            "resolved_question": decision.resolved_question or state["question"],
            "route": decision.route,
            "search_queries": list(decision.search_queries),
            "doc_types": list(decision.doc_types),
        }

    return route_and_resolve_node


def retrieve_documents_node(state: ChatState) -> dict[str, Any]:
    queries = state.get("search_queries") or [state.get("resolved_question") or state["question"]]
    docs, warning = retrieve_baseline_documents(
        project_id=state["project_id"],
        baseline_id=state.get("baseline_id"),
        queries=queries,
        doc_types=state.get("doc_types") or None,
    )
    return {
        "retrieved_documents": docs,
        "retrieval_warning": warning,
        "used_document_search": True,
    }


def make_generate_answer_node(llm: LlmClient):
    def generate_answer_node(state: ChatState) -> dict[str, Any]:
        retrieved = state.get("retrieved_documents") or []
        if retrieved:
            doc_blocks = []
            for d in retrieved:
                doc_blocks.append(
                    f"- doc_id={d['doc_id']} | section_id={d['section_id']} | 문서={d['document_title']} "
                    f"(v{d.get('document_version_no') or '-'}, {d.get('page') or '-'}쪽) | 제목={d.get('heading') or '-'}\n"
                    f"  원문:\n{d['text']}"
                )
            docs_text = "\n\n".join(doc_blocks)
        else:
            docs_text = state.get("retrieval_warning") or "(추가 문서 검색 미실행)"

        user_prompt = (
            f"[최근 대화 이력]\n{state['history_text']}\n\n"
            f"[변경 요청 분석 컨텍스트]\n{state['context_text']}\n\n"
            f"[추가 검색된 문서]\n{docs_text}\n\n"
            f"[해석된 질문]\n{state.get('resolved_question') or state['question']}"
        )
        res = llm.complete_structured(
            system=ANSWER_SYSTEM,
            user=user_prompt,
            schema=AnswerDraft,
            tool_name="submit_chat_answer",
            max_tokens=2048,
        )
        draft = res.parsed
        return {
            "answer": draft.answer,
            "has_sufficient_evidence": draft.has_sufficient_evidence,
            "draft_document_citations": list(draft.document_citations),
            "draft_context_citations": list(draft.context_citations),
            "used_analysis": state.get("route") in ("ANALYSIS_QA", "COMBINED_QA"),
            "used_document_search": bool(state.get("used_document_search", False)),
        }

    return generate_answer_node


def verify_citations_node(state: ChatState) -> dict[str, Any]:
    ver = verify_and_build_citations(
        doc_drafts=state.get("draft_document_citations") or [],
        ctx_drafts=state.get("draft_context_citations") or [],
        retrieved_documents=state.get("retrieved_documents") or [],
        analysis_context=state["analysis_context"],
    )
    route = state.get("route")
    llm_sufficient = bool(state.get("has_sufficient_evidence", False))
    answer = state.get("answer") or ""

    if route == "DOCUMENT_QA":
        # Document Q&A requires at least one quote verified against retrieved baseline docs.
        if ver.verified_doc_count == 0:
            warning = state.get("retrieval_warning")
            fallback_msg = (
                "관련 계약 문서를 확인해 봤지만, 현재 검색된 근거에서는 질문하신 내용에 딱 맞는 "
                "검증된 조항을 찾지 못했어요.\n\n확인된 문서만으로는 확정적으로 말씀드리기 어렵고, "
                "추가 합의서나 별도 요구사항 명세가 있다면 함께 확인해 보시는 것이 좋아요."
            )
            if warning:
                fallback_msg = f"{fallback_msg}\n\n({warning})"
            return {
                "answer": fallback_msg,
                "citations": ver.citations,
                "grounding_status": "INSUFFICIENT_EVIDENCE",
            }
        grounding = "GROUNDED" if llm_sufficient else "INSUFFICIENT_EVIDENCE"
        return {"citations": ver.citations, "grounding_status": grounding}

    if route == "COMBINED_QA":
        if ver.verified_doc_count == 0 and ver.rejected_doc_count > 0:
            notice = "\n\n※ 참고로, 추가로 참조한 계약 문서는 원문 확인이 완료되지 않아 근거에서 제외했어요. 정확한 조항은 원본 문서를 함께 확인해 주세요."
            return {
                "answer": answer + notice,
                "citations": ver.citations,
                "grounding_status": "INSUFFICIENT_EVIDENCE",
            }
        if ver.verified_doc_count == 0 and ver.verified_context_count == 0:
            return {"citations": ver.citations, "grounding_status": "INSUFFICIENT_EVIDENCE"}
        grounding = "GROUNDED" if llm_sufficient else "INSUFFICIENT_EVIDENCE"
        return {"citations": ver.citations, "grounding_status": grounding}

    # ANALYSIS_QA: verify context existence separately from document quotes.
    ctx = state["analysis_context"]
    has_any_context = bool(ctx.original_text or ctx.items or ctx.estimate)
    if not has_any_context or (not llm_sufficient and ver.verified_context_count == 0):
        return {"citations": ver.citations, "grounding_status": "INSUFFICIENT_EVIDENCE"}
    return {
        "citations": ver.citations,
        "grounding_status": "GROUNDED" if llm_sufficient else "INSUFFICIENT_EVIDENCE",
    }


def handle_out_of_scope_node(state: ChatState) -> dict[str, Any]:
    cr_label = state["analysis_context"].cr_number or "현재 변경 요청"
    return {
        "answer": (
            f"지금은 **{cr_label}**의 핵심 내용, 계약 범위 판단 이유, 담당자 확정 판단, 예상 공수·견적, "
            f"그리고 연결된 계약 문서 내용을 쉽게 풀어서 설명해 드릴 수 있어요.\n\n"
            f"데이터를 직접 수정하거나 이 변경 요청과 관련 없는 작업은 아직 지원하지 않아요."
        ),
        "citations": [],
        "used_analysis": False,
        "used_document_search": False,
        "grounding_status": "OUT_OF_SCOPE",
    }

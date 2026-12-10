"""LangGraph workflow nodes for the Multi-source Zipper AI Chatbot."""

from __future__ import annotations

import concurrent.futures as cf
import json
from typing import Any

from app.agents.chat.citations import verify_and_build_citations
from app.agents.chat.jira_executor import run_jira_investigation
from app.agents.chat.prompts import ANSWER_SYSTEM, PLANNER_SYSTEM
from app.agents.chat.retriever import retrieve_baseline_documents
from app.agents.chat.schemas import (
    AnswerDraft,
    ChatAnalysisContext,
    ChatPresentation,
    ChatRoute,
    PresentationType,
    QueryPlan,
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


def _derive_legacy_route(sources: list[str], out_of_scope: bool) -> ChatRoute:
    if out_of_scope or not sources:
        return "OUT_OF_SCOPE"
    s = set(sources)
    if "jira" in s and "document" not in s and "analysis" not in s:
        return "JIRA_QA"
    if "document" in s and ("analysis" in s or "jira" in s):
        return "COMBINED_QA"
    if "jira" in s:
        return "COMBINED_QA"
    if "document" in s:
        return "DOCUMENT_QA"
    return "ANALYSIS_QA"


def prepare_context_node(state: ChatState) -> dict[str, Any]:
    history_text = _format_history(state.get("conversation_history") or [])
    ctx = state["analysis_context"]
    context_text = _format_context(ctx, state)
    return {
        "history_text": history_text,
        "context_text": context_text,
        "retrieved_documents": [],
        "jira_issues": [],
        "jira_worklogs": [],
        "jira_changelogs": [],
        "jira_related": [],
        "jira_calc_results": {},
        "jira_tool_logs": [],
        "jira_status": "empty",
        "jira_partial_failures": [],
        "jira_truncated": False,
        "citations": [],
        "presentation": [],
    }


def make_plan_query_node(llm: LlmClient):
    def plan_query_node(state: ChatState) -> dict[str, Any]:
        user_prompt = (
            f"[최근 대화 이력]\n{state['history_text']}\n\n"
            f"[변경 요청 컨텍스트]\n{state['context_text']}\n\n"
            f"[현재 사용자 질문]\n{state['question']}"
        )
        plan = llm.complete_structured(
            system=PLANNER_SYSTEM,
            user=user_prompt,
            schema=QueryPlan,
            tool_name="plan_chat_query",
            max_tokens=640,
        ).parsed
        sources = list(dict.fromkeys(plan.required_sources))
        route = _derive_legacy_route(sources, plan.out_of_scope)
        return {
            "resolved_question": plan.resolved_question or state["question"],
            "required_sources": sources,
            "intent": plan.intent,
            "out_of_scope": plan.out_of_scope,
            "route": route,
            "search_queries": list(plan.doc_queries),
            "doc_types": list(plan.doc_types),
            "initial_jira_tools": list(plan.initial_jira_tools),
        }

    return plan_query_node


def make_execute_sources_node(llm: LlmClient, jira_source_override=None):
    def execute_sources_node(state: ChatState) -> dict[str, Any]:
        sources = set(state.get("required_sources") or [])
        need_doc = "document" in sources
        need_jira = "jira" in sources

        updates: dict[str, Any] = {}

        def _run_doc():
            queries = state.get("search_queries") or [state.get("resolved_question") or state["question"]]
            return retrieve_baseline_documents(
                project_id=state["project_id"],
                baseline_id=state.get("baseline_id"),
                queries=queries,
                doc_types=state.get("doc_types") or None,
            )

        def _run_jira():
            return run_jira_investigation(
                project_id=state["project_id"],
                actor_member_id=state.get("actor_member_id"),
                resolved_question=state.get("resolved_question") or state["question"],
                initial_tools=state.get("initial_jira_tools") or [],
                llm=llm,
                source_override=jira_source_override,
            )

        if need_doc and need_jira:
            with cf.ThreadPoolExecutor(max_workers=2) as pool:
                doc_fut = pool.submit(_run_doc)
                jira_fut = pool.submit(_run_jira)
                docs, warning = doc_fut.result()
                jira_res = jira_fut.result()
        elif need_doc:
            docs, warning = _run_doc()
            jira_res = None
        elif need_jira:
            docs, warning = [], None
            jira_res = _run_jira()
        else:
            docs, warning = [], None
            jira_res = None

        if need_doc:
            updates["retrieved_documents"] = docs
            updates["retrieval_warning"] = warning
            updates["used_document_search"] = True

        if jira_res is not None:
            jira_status = jira_res.get("status") or ("unavailable" if jira_res.get("unavailable_reason") else "ok")
            updates["jira_status"] = jira_status
            updates["jira_unavailable_reason"] = jira_res.get("unavailable_reason")
            updates["jira_issues"] = jira_res.get("issues") or []
            updates["jira_worklogs"] = jira_res.get("worklogs") or []
            updates["jira_changelogs"] = jira_res.get("changelogs") or []
            updates["jira_related"] = jira_res.get("related") or []
            updates["jira_calc_results"] = jira_res.get("calc_results") or {}
            updates["jira_tool_logs"] = jira_res.get("tool_logs") or []
            updates["jira_partial_failures"] = jira_res.get("partial_failures") or []
            updates["jira_truncated"] = bool(jira_res.get("truncated", False))
            updates["used_jira"] = jira_status not in ("unavailable", "error")

        return updates

    return execute_sources_node


def _format_jira_for_prompt(state: ChatState) -> str:
    jira_status = state.get("jira_status") or "empty"
    if state.get("jira_unavailable_reason") or jira_status in ("unavailable", "error"):
        reason = state.get("jira_unavailable_reason") or "Jira 조회 중 오류가 발생했습니다."
        return f"(Jira 조회 실패/불가 [{jira_status}]: {reason} — 확인되지 않은 개발 현황을 추측하지 마세요.)"
    issues = state.get("jira_issues") or []
    related_list = state.get("jira_related") or []
    if not issues and not related_list and not (state.get("jira_calc_results") or {}):
        return "(조회된 관련 Jira 작업이 없습니다.)"

    blocks: list[str] = []
    if jira_status == "partial":
        partial_notes: list[str] = []
        if state.get("jira_truncated"):
            partial_notes.append("조회 상한에 도달하여 전체 프로젝트가 아닌 일부 이슈/기록만 포함됨")
        if state.get("jira_partial_failures"):
            partial_notes.append(f"일부 도구 조회 실패 {len(state['jira_partial_failures'])}건 존재")
        if partial_notes:
            blocks.append("[Jira 조회 범위 제한 안내]\n- " + "\n- ".join(partial_notes))
    if issues:
        issue_lines = []
        for i in issues[:15]:
            issue_lines.append(
                f"- {i.get('key')} | {i.get('title')} | 상태={i.get('status')}({i.get('status_category')}) | "
                f"담당자={i.get('assignee') or '미배정'} | 유형={i.get('issue_type') or '-'} | "
                f"업데이트={i.get('updated_at') or '-'} | 예상={i.get('original_estimate_hours')}h | "
                f"잔여={i.get('remaining_estimate_hours')}h | 기록={i.get('time_spent_hours')}h"
            )
            if i.get("description"):
                issue_lines.append(f"  설명: {str(i['description'])[:400]}")
        blocks.append("[조회된 Jira 이슈]\n" + "\n".join(issue_lines))

    worklogs = state.get("jira_worklogs") or []
    if worklogs:
        wl_lines = [
            f"- {w.get('issue_key')} | 작업자={w.get('author') or '미지정'} | {w.get('time_spent_hours')}h | 시작={w.get('started_at') or '-'}"
            for w in worklogs[:20]
        ]
        blocks.append("[Jira Worklog 기록]\n" + "\n".join(wl_lines))

    changelogs = state.get("jira_changelogs") or []
    if changelogs:
        cl_lines = [
            f"- {c.get('issue_key')} | {c.get('created_at')} | {c.get('field')}: {c.get('from_value')} -> {c.get('to_value')} ({c.get('author') or '-'})"
            for c in changelogs[:20]
        ]
        blocks.append("[Jira 변경 이력]\n" + "\n".join(cl_lines))

    if related_list:
        rel_lines: list[str] = []
        for rel in related_list:
            root_key = rel.get("issue_key") or "-"
            parent = rel.get("parent")
            if isinstance(parent, dict) and parent.get("key"):
                rel_lines.append(
                    f"- {root_key}의 상위(parent): {parent.get('key')} | {parent.get('title')} | 상태={parent.get('status')}"
                )
            for sub in (rel.get("subtasks") or [])[:15]:
                if isinstance(sub, dict) and sub.get("key"):
                    rel_lines.append(
                        f"- {root_key}의 하위(subtask): {sub.get('key')} | {sub.get('title')} | 상태={sub.get('status')}"
                    )
            for lnk in (rel.get("links") or [])[:15]:
                if not isinstance(lnk, dict):
                    continue
                li = lnk.get("issue") or {}
                if isinstance(li, dict) and li.get("key"):
                    rel_lines.append(
                        f"- {root_key}의 관계({lnk.get('relation') or 'related'}): {li.get('key')} | {li.get('title')} | 상태={li.get('status')}"
                    )
        if rel_lines:
            blocks.append("[Jira 연관·선행·후행·차단 관계]\n" + "\n".join(rel_lines))

    calc = state.get("jira_calc_results") or {}
    if calc:
        blocks.append("[결정론적 집계 결과]\n" + json.dumps(calc, ensure_ascii=False))

    return "\n\n".join(blocks)


def make_generate_answer_node(llm: LlmClient):
    def generate_answer_node(state: ChatState) -> dict[str, Any]:
        retrieved = state.get("retrieved_documents") or []
        if retrieved:
            doc_blocks = [
                f"- doc_id={d['doc_id']} | section_id={d['section_id']} | 문서={d['document_title']} "
                f"(v{d.get('document_version_no') or '-'}, {d.get('page') or '-'}쪽) | 제목={d.get('heading') or '-'}\n"
                f"  원문:\n{d['text']}"
                for d in retrieved
            ]
            docs_text = "\n\n".join(doc_blocks)
        else:
            docs_text = state.get("retrieval_warning") or "(추가 문서 검색 미실행)"

        jira_text = _format_jira_for_prompt(state) if "jira" in (state.get("required_sources") or []) else "(Jira 조회 미실행)"

        user_prompt = (
            f"[최근 대화 이력]\n{state['history_text']}\n\n"
            f"[변경 요청 분석 컨텍스트]\n{state['context_text']}\n\n"
            f"[추가 검색된 문서]\n{docs_text}\n\n"
            f"[Jira 작업 및 집계 결과]\n{jira_text}\n\n"
            f"[해석된 질문]\n{state.get('resolved_question') or state['question']}"
        )
        draft = llm.complete_structured(
            system=ANSWER_SYSTEM,
            user=user_prompt,
            schema=AnswerDraft,
            tool_name="submit_chat_answer",
            max_tokens=2048,
        ).parsed
        sources = set(state.get("required_sources") or [])
        return {
            "answer": draft.answer,
            "has_sufficient_evidence": draft.has_sufficient_evidence,
            "draft_document_citations": list(draft.document_citations),
            "draft_context_citations": list(draft.context_citations),
            "draft_jira_issue_keys": list(draft.jira_issue_keys),
            "requested_visualizations": list(draft.requested_visualizations),
            "used_analysis": "analysis" in sources,
            "used_document_search": bool(state.get("used_document_search", False)),
            "used_jira": bool(state.get("used_jira", False)),
        }

    return generate_answer_node


def _build_presentation(
    requested: list[PresentationType],
    issues: list[dict[str, Any]],
    calc: dict[str, Any],
) -> list[ChatPresentation]:
    """Assemble verified visualization payloads strictly from retrieved/calculated data (never LLM numbers)."""
    out: list[ChatPresentation] = []
    seen: set[str] = set()
    for ptype in requested:
        if ptype in seen:
            continue
        if ptype == "issue_progress" and isinstance(calc.get("progress"), dict) and calc["progress"].get("total", 0) > 0:
            seen.add(ptype)
            out.append(ChatPresentation(type="issue_progress", data=calc["progress"]))
        elif ptype == "issue_table" and issues:
            seen.add(ptype)
            rows = [
                {
                    "key": i.get("key"),
                    "title": i.get("title"),
                    "assignee": i.get("assignee") or "미배정",
                    "status": i.get("status"),
                    "statusCategory": i.get("status_category"),
                    "url": i.get("url"),
                }
                for i in issues[:12]
            ]
            out.append(ChatPresentation(type="issue_table", data={"issues": rows, "total": len(issues)}))
        elif ptype == "effort_summary" and isinstance(calc.get("effort"), dict):
            seen.add(ptype)
            out.append(ChatPresentation(type="effort_summary", data=calc["effort"]))
        elif ptype == "effort_breakdown" and isinstance(calc.get("effort"), dict) and (
            calc["effort"].get("by_assignee") or calc["effort"].get("by_component")
        ):
            seen.add(ptype)
            out.append(
                ChatPresentation(
                    type="effort_breakdown",
                    data={
                        "byAssignee": calc["effort"].get("by_assignee") or {},
                        "byComponent": calc["effort"].get("by_component") or {},
                        "hoursPerMd": calc["effort"].get("hours_per_md", 8.0),
                        "hasWorklogs": calc["effort"].get("has_worklogs", False),
                    },
                )
            )
        elif ptype == "issue_timeline" and isinstance(calc.get("cycle_time"), dict) and calc["cycle_time"].get("hasChangelog"):
            seen.add(ptype)
            out.append(ChatPresentation(type="issue_timeline", data=calc["cycle_time"]))
    return out


def verify_citations_node(state: ChatState) -> dict[str, Any]:
    ver = verify_and_build_citations(
        doc_drafts=state.get("draft_document_citations") or [],
        ctx_drafts=state.get("draft_context_citations") or [],
        jira_issue_keys=state.get("draft_jira_issue_keys") or [],
        retrieved_documents=state.get("retrieved_documents") or [],
        retrieved_jira_issues=state.get("jira_issues") or [],
        retrieved_worklogs=state.get("jira_worklogs") or [],
        retrieved_changelogs=state.get("jira_changelogs") or [],
        analysis_context=state["analysis_context"],
    )
    presentation = _build_presentation(
        state.get("requested_visualizations") or [],
        state.get("jira_issues") or [],
        state.get("jira_calc_results") or {},
    )

    sources = set(state.get("required_sources") or [])
    llm_sufficient = bool(state.get("has_sufficient_evidence", False))
    jira_status = state.get("jira_status") or "empty"

    if "document" in sources and "jira" not in sources and "analysis" not in sources:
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
                "presentation": presentation,
                "grounding_status": "INSUFFICIENT_EVIDENCE",
            }
        return {
            "citations": ver.citations,
            "presentation": presentation,
            "grounding_status": "GROUNDED" if llm_sufficient else "INSUFFICIENT_EVIDENCE",
        }

    if "document" in sources and ver.verified_doc_count == 0:
        warning = state.get("retrieval_warning")
        jira_note = ""
        if "jira" in sources and jira_status in ("unavailable", "error"):
            jira_note = "\n\n(또한 Jira 조회에 실패해 개발 현황은 확인하지 못했어요.)"
            presentation = []
        if ver.verified_context_count > 0 or ver.verified_jira_count > 0:
            safe_msg = (
                "기존 분석 결과나 Jira 작업 현황에서 확인된 내용은 있지만, 추가로 확인하려던 계약·요구사항 문서에서는 "
                "원문으로 검증된 조항을 찾지 못했어요.\n\n계약서 관련 판단은 원본 문서를 직접 확인해 주시는 것이 안전해요."
                + jira_note
            )
        else:
            safe_msg = (
                "관련 자료를 함께 확인해 봤지만, 원문으로 검증된 계약 조항을 찾지 못해 "
                "확정적으로 답변할 수 없어요.\n\n원본 계약서와 추가 합의서를 직접 확인해 주세요."
                + jira_note
            )
        if warning:
            safe_msg = f"{safe_msg}\n\n({warning})"
        return {
            "answer": safe_msg,
            "citations": ver.citations,
            "presentation": presentation,
            "grounding_status": "INSUFFICIENT_EVIDENCE",
        }

    if "jira" in sources and jira_status in ("unavailable", "error"):
        if "analysis" not in sources and "document" not in sources:
            reason = state.get("jira_unavailable_reason") or "Jira 작업 조회에 실패해 현재 개발 현황을 확인할 수 없어요."
            return {
                "answer": f"Jira 연동 정보를 확인하는 중 문제가 생겨 현재 개발 현황을 안내해 드릴 수 없어요.\n\n({reason})",
                "citations": ver.citations,
                "presentation": [],
                "grounding_status": "INSUFFICIENT_EVIDENCE",
            }
        # Combined query where document/analysis succeeded, but Jira failed: mark insufficient and drop Jira visuals
        return {
            "citations": ver.citations,
            "presentation": [],
            "grounding_status": "INSUFFICIENT_EVIDENCE",
        }

    if "jira" in sources and not (state.get("jira_issues") or []) and "analysis" not in sources and "document" not in sources:
        return {
            "citations": ver.citations,
            "presentation": [],
            "grounding_status": "INSUFFICIENT_EVIDENCE",
        }

    return {
        "citations": ver.citations,
        "presentation": presentation,
        "grounding_status": "GROUNDED" if llm_sufficient else "INSUFFICIENT_EVIDENCE",
    }


def handle_out_of_scope_node(state: ChatState) -> dict[str, Any]:
    cr_label = state["analysis_context"].cr_number or "현재 변경 요청"
    return {
        "answer": (
            f"지금은 **{cr_label}**의 핵심 내용, 계약 범위 판단 이유, 담당자 확정 판단, 예상 공수·견적, "
            f"연결된 계약 문서, 그리고 Jira 작업 진행 현황을 쉽게 풀어서 설명해 드릴 수 있어요.\n\n"
            f"데이터나 Jira 이슈를 직접 수정하거나 이 변경 요청과 관련 없는 작업은 아직 지원하지 않아요."
        ),
        "citations": [],
        "presentation": [],
        "used_analysis": False,
        "used_document_search": False,
        "used_jira": False,
        "grounding_status": "OUT_OF_SCOPE",
    }

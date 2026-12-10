"""LangGraph workflow nodes for the Multi-source Zipper AI Chatbot."""

from __future__ import annotations

import concurrent.futures as cf
import json
from typing import Any

from app.agents.chat.citations import verify_and_build_citations
from app.agents.chat.github_executor import run_github_investigation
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
from app.integrations.work_activity.activity_analytics import (
    calculate_feature_effort,
    compare_jira_github_status,
    get_feature_activity_summary,
)
from app.integrations.work_activity.models import Commit, JiraIssue, JiraWorklog, PullRequest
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
    if s == {"github"}:
        return "GITHUB_QA"
    if "jira" in s and "document" not in s and "analysis" not in s and "github" not in s:
        return "JIRA_QA"
    if "document" in s and ("analysis" in s or "jira" in s or "github" in s):
        return "COMBINED_QA"
    if "jira" in s or "github" in s:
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
        "github_repos": [],
        "github_prs": [],
        "github_commits": [],
        "github_files": {},
        "github_reviews": {},
        "github_calc_results": {},
        "github_tool_logs": [],
        "github_status": "empty",
        "github_partial_failures": [],
        "github_truncated": False,
        "combined_calc_results": {},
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
            "initial_github_tools": list(plan.initial_github_tools),
        }

    return plan_query_node


def make_execute_sources_node(llm: LlmClient, jira_source_override=None):
    def execute_sources_node(state: ChatState) -> dict[str, Any]:
        sources = set(state.get("required_sources") or [])
        need_doc = "document" in sources
        need_jira = "jira" in sources
        need_github = "github" in sources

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

        def _run_github():
            return run_github_investigation(
                project_id=state["project_id"],
                actor_member_id=state.get("actor_member_id"),
                resolved_question=state.get("resolved_question") or state["question"],
                initial_tools=state.get("initial_github_tools") or [],
                llm=llm,
                source_override=jira_source_override,
            )

        docs, warning = [], None
        jira_res = None
        github_res = None

        tasks = {}
        active_count = sum([need_doc, need_jira, need_github])
        if active_count > 1:
            with cf.ThreadPoolExecutor(max_workers=active_count) as pool:
                if need_doc:
                    tasks["doc"] = pool.submit(_run_doc)
                if need_jira:
                    tasks["jira"] = pool.submit(_run_jira)
                if need_github:
                    tasks["github"] = pool.submit(_run_github)
                if "doc" in tasks:
                    docs, warning = tasks["doc"].result()
                if "jira" in tasks:
                    jira_res = tasks["jira"].result()
                if "github" in tasks:
                    github_res = tasks["github"].result()
        else:
            if need_doc:
                docs, warning = _run_doc()
            elif need_jira:
                jira_res = _run_jira()
            elif need_github:
                github_res = _run_github()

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

        if github_res is not None:
            gh_status = github_res.get("github_status") or (
                "unavailable" if github_res.get("github_unavailable_reason") else "ok"
            )
            updates["github_status"] = gh_status
            updates["github_unavailable_reason"] = github_res.get("github_unavailable_reason")
            updates["github_repos"] = github_res.get("github_repos") or []
            updates["github_prs"] = github_res.get("github_prs") or []
            updates["github_commits"] = github_res.get("github_commits") or []
            updates["github_files"] = github_res.get("github_files") or {}
            updates["github_reviews"] = github_res.get("github_reviews") or {}
            updates["github_calc_results"] = github_res.get("github_calc_results") or {}
            updates["github_tool_logs"] = github_res.get("github_tool_logs") or []
            updates["github_partial_failures"] = github_res.get("github_partial_failures") or []
            updates["github_truncated"] = bool(github_res.get("github_truncated", False))
            updates["used_github"] = gh_status not in ("unavailable", "error")

        # Jira + GitHub 통합 분석 계산 (중복 API 호출 없이 조회된 데이터 재사용)
        j_issues = [JiraIssue.model_validate(i) for i in updates.get("jira_issues", [])]
        j_worklogs = [JiraWorklog.model_validate(w) for w in updates.get("jira_worklogs", [])]
        g_prs = [PullRequest.model_validate(p) for p in updates.get("github_prs", [])]
        g_commits = [Commit.model_validate(c) for c in updates.get("github_commits", [])]
        if j_issues or g_prs or g_commits:
            combined: dict[str, Any] = {
                "feature_summary": get_feature_activity_summary(
                    issues=j_issues,
                    pull_requests=g_prs,
                    commits=g_commits,
                    worklogs=j_worklogs,
                    truncated=bool(updates.get("jira_truncated") or updates.get("github_truncated")),
                )
            }
            if j_issues and g_prs:
                combined["status_comparison"] = compare_jira_github_status(j_issues, g_prs)
            if j_issues and (j_worklogs or g_prs):
                combined["feature_effort"] = calculate_feature_effort(
                    j_issues, j_worklogs, pull_requests=g_prs, commits=g_commits,
                    query_complete=not bool(updates.get("jira_truncated") or updates.get("github_truncated")),
                )
            updates["combined_calc_results"] = combined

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
                        f"- {root_key}의 관계({lnk.get('relation_type') or lnk.get('relation') or 'related'}): {li.get('key')} | {li.get('title')} | 상태={li.get('status')}"
                    )
        if rel_lines:
            blocks.append("[Jira 연관·선행·후행·차단 관계]\n" + "\n".join(rel_lines))

    calc = state.get("jira_calc_results") or {}
    if calc:
        blocks.append("[결정론적 집계 결과]\n" + json.dumps(calc, ensure_ascii=False))

    return "\n\n".join(blocks)


def _format_github_for_prompt(state: ChatState) -> str:
    gh_status = state.get("github_status") or "empty"
    if state.get("github_unavailable_reason") or gh_status in ("unavailable", "error"):
        reason = state.get("github_unavailable_reason") or "GitHub 조회 중 오류가 발생했습니다."
        return f"(GitHub 조회 실패/불가 [{gh_status}]: {reason} — 확인되지 않은 개발 현황을 추측하지 마세요.)"
    repos = state.get("github_repos") or []
    prs = state.get("github_prs") or []
    commits = state.get("github_commits") or []
    calc = state.get("github_calc_results") or {}
    if not repos and not prs and not commits and not calc:
        return "(조회된 관련 GitHub 개발 활동이 없습니다.)"

    blocks: list[str] = []
    if gh_status == "partial":
        notes: list[str] = []
        if state.get("github_truncated"):
            notes.append("조회 상한 또는 페이지네이션으로 인해 일부 PR/Commit만 포함됨")
        if state.get("github_partial_failures"):
            notes.append(f"일부 도구 조회 실패 {len(state['github_partial_failures'])}건 존재")
        if notes:
            blocks.append("[GitHub 조회 범위 제한 안내]\n- " + "\n- ".join(notes))

    if repos:
        repo_lines = [f"- {r.get('full_name')} (기본 브랜치={r.get('default_branch') or '-'}, URL={r.get('url') or '-'})" for r in repos]
        blocks.append("[연결된 GitHub 저장소]\n" + "\n".join(repo_lines))

    if prs:
        pr_lines = []
        for p in prs[:15]:
            ref = f"{p.get('repo')}#{p.get('number')}"
            pr_lines.append(
                f"- {ref} | {p.get('title')} | 상태={p.get('state')} | 작성자={p.get('author') or '-'} | "
                f"생성={p.get('created_at') or '-'} | 병합={p.get('merged_at') or '-'} | "
                f"이슈키={p.get('issue_keys') or []} | +{p.get('additions') or 0}/-{p.get('deletions') or 0}"
            )
            if p.get("changed_files"):
                pr_lines.append(f"  변경 파일: {', '.join(p['changed_files'][:15])}")
        blocks.append("[조회된 GitHub PR]\n" + "\n".join(pr_lines))

    if commits:
        c_lines = [
            f"- {c.get('repo')}@{str(c.get('sha') or '')[:12]} | {c.get('message')} | "
            f"작성자={c.get('author_login') or c.get('author') or '-'} | 작성일={c.get('authored_at') or c.get('committed_at') or '-'}"
            for c in commits[:20]
        ]
        blocks.append("[조회된 GitHub Commit]\n" + "\n".join(c_lines))

    if calc:
        blocks.append("[GitHub 결정론적 집계 결과]\n" + json.dumps(calc, ensure_ascii=False))
    combined = state.get("combined_calc_results") or {}
    if combined:
        blocks.append("[Jira·GitHub 통합 분석 결과]\n" + json.dumps(combined, ensure_ascii=False))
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

        sources = set(state.get("required_sources") or [])
        jira_text = _format_jira_for_prompt(state) if "jira" in sources else "(Jira 조회 미실행)"
        github_text = _format_github_for_prompt(state) if "github" in sources else "(GitHub 조회 미실행)"

        user_prompt = (
            f"[최근 대화 이력]\n{state['history_text']}\n\n"
            f"[변경 요청 분석 컨텍스트]\n{state['context_text']}\n\n"
            f"[추가 검색된 문서]\n{docs_text}\n\n"
            f"[Jira 작업 및 집계 결과]\n{jira_text}\n\n"
            f"[GitHub 개발 활동 및 집계 결과]\n{github_text}\n\n"
            f"[해석된 질문]\n{state.get('resolved_question') or state['question']}"
        )
        draft = llm.complete_structured(
            system=ANSWER_SYSTEM,
            user=user_prompt,
            schema=AnswerDraft,
            tool_name="submit_chat_answer",
            max_tokens=2048,
        ).parsed
        return {
            "answer": draft.answer,
            "has_sufficient_evidence": draft.has_sufficient_evidence,
            "draft_document_citations": list(draft.document_citations),
            "draft_context_citations": list(draft.context_citations),
            "draft_jira_issue_keys": list(draft.jira_issue_keys),
            "draft_github_pr_refs": list(draft.github_pr_refs),
            "draft_github_commit_refs": list(draft.github_commit_refs),
            "requested_visualizations": list(draft.requested_visualizations),
            "used_analysis": "analysis" in sources,
            "used_document_search": bool(state.get("used_document_search", False)),
            "used_jira": bool(state.get("used_jira", False)),
            "used_github": bool(state.get("used_github", False)),
        }

    return generate_answer_node


def _build_presentation(
    requested: list[PresentationType],
    issues: list[dict[str, Any]],
    calc: dict[str, Any],
    *,
    prs: list[dict[str, Any]] | None = None,
    commits: list[dict[str, Any]] | None = None,
    gh_calc: dict[str, Any] | None = None,
    combined_calc: dict[str, Any] | None = None,
    gh_truncated: bool = False,
) -> list[ChatPresentation]:
    """Assemble verified visualization payloads strictly from retrieved/calculated data (never LLM numbers)."""
    out: list[ChatPresentation] = []
    seen: set[str] = set()
    prs = prs or []
    commits = commits or []
    gh_calc = gh_calc or {}
    combined_calc = combined_calc or {}
    dev_act = gh_calc.get("development_activity") or {}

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
        elif ptype == "github_activity_summary" and (prs or commits or dev_act):
            seen.add(ptype)
            out.append(ChatPresentation(
                type="github_activity_summary",
                data={
                    "repositoryCount": len({p.get("repo") for p in prs if p.get("repo")} | {c.get("repo") for c in commits if c.get("repo")}),
                    "pullRequestCount": len(prs),
                    "mergedCount": sum(1 for p in prs if p.get("state") == "merged"),
                    "openCount": sum(1 for p in prs if p.get("state") in ("open", "draft")),
                    "closedCount": sum(1 for p in prs if p.get("state") == "closed"),
                    "commitCount": len(commits),
                    "contributorCount": dev_act.get("contributor_count", 0),
                    "activeDaysCount": dev_act.get("active_days_count", 0),
                    "truncated": gh_truncated,
                },
            ))
        elif ptype == "github_pr_table" and prs:
            seen.add(ptype)
            rows = [
                {
                    "ref": f"{p.get('repo')}#{p.get('number')}",
                    "repo": p.get("repo"),
                    "number": p.get("number"),
                    "title": p.get("title"),
                    "state": p.get("state"),
                    "author": p.get("author") or "-",
                    "mergedAt": p.get("merged_at"),
                    "createdAt": p.get("created_at"),
                    "issueKeys": p.get("issue_keys") or [],
                    "url": p.get("url"),
                }
                for p in prs[:12]
            ]
            out.append(ChatPresentation(type="github_pr_table", data={"pullRequests": rows, "total": len(prs), "truncated": gh_truncated}))
        elif ptype == "github_pr_progress" and prs:
            seen.add(ptype)
            by_repo: dict[str, dict[str, int]] = {}
            for p in prs:
                r = p.get("repo") or "unknown"
                entry = by_repo.setdefault(r, {"merged": 0, "open": 0, "closed": 0})
                if p.get("state") == "merged":
                    entry["merged"] += 1
                elif p.get("state") in ("open", "draft"):
                    entry["open"] += 1
                else:
                    entry["closed"] += 1
            out.append(ChatPresentation(type="github_pr_progress", data={
                "total": len(prs),
                "merged": sum(1 for p in prs if p.get("state") == "merged"),
                "open": sum(1 for p in prs if p.get("state") in ("open", "draft")),
                "closed": sum(1 for p in prs if p.get("state") == "closed"),
                "byRepository": by_repo,
                "truncated": gh_truncated,
            }))
        elif ptype == "github_commit_timeline" and commits:
            seen.add(ptype)
            out.append(ChatPresentation(type="github_commit_timeline", data={
                "commits": [
                    {
                        "ref": f"{c.get('repo')}@{str(c.get('sha') or '')[:12]}",
                        "message": c.get("message"),
                        "author": c.get("author_login") or c.get("author") or "-",
                        "authoredAt": c.get("authored_at") or c.get("committed_at"),
                        "url": c.get("url"),
                    }
                    for c in commits[:15]
                ],
                "total": len(commits),
                "truncated": gh_truncated,
            }))
        elif ptype == "github_change_footprint" and isinstance(gh_calc.get("change_footprint"), dict):
            seen.add(ptype)
            fp = gh_calc["change_footprint"]
            out.append(ChatPresentation(type="github_change_footprint", data={
                "repositories": fp.get("repositories") or [],
                "changedFileCount": fp.get("changed_file_count", 0),
                "additions": fp.get("additions", 0),
                "deletions": fp.get("deletions", 0),
                "workAreas": fp.get("work_areas") or {},
                "modules": fp.get("modules") or {},
            }))
        elif ptype == "github_contributor_activity" and dev_act.get("by_author"):
            seen.add(ptype)
            out.append(ChatPresentation(type="github_contributor_activity", data={
                "contributors": dev_act["by_author"],
                "activeDaysCount": dev_act.get("active_days_count", 0),
            }))
        elif ptype == "combined_feature_activity" and isinstance(combined_calc.get("feature_summary"), dict):
            seen.add(ptype)
            out.append(ChatPresentation(type="combined_feature_activity", data=combined_calc["feature_summary"]))
    return out


def verify_citations_node(state: ChatState) -> dict[str, Any]:
    ver = verify_and_build_citations(
        doc_drafts=state.get("draft_document_citations") or [],
        ctx_drafts=state.get("draft_context_citations") or [],
        jira_issue_keys=state.get("draft_jira_issue_keys") or [],
        github_pr_refs=state.get("draft_github_pr_refs") or [],
        github_commit_refs=state.get("draft_github_commit_refs") or [],
        retrieved_documents=state.get("retrieved_documents") or [],
        retrieved_jira_issues=state.get("jira_issues") or [],
        retrieved_worklogs=state.get("jira_worklogs") or [],
        retrieved_changelogs=state.get("jira_changelogs") or [],
        retrieved_github_prs=state.get("github_prs") or [],
        retrieved_github_commits=state.get("github_commits") or [],
        retrieved_github_reviews=state.get("github_reviews") or {},
        analysis_context=state["analysis_context"],
    )
    presentation = _build_presentation(
        state.get("requested_visualizations") or [],
        state.get("jira_issues") or [],
        state.get("jira_calc_results") or {},
        prs=state.get("github_prs") or [],
        commits=state.get("github_commits") or [],
        gh_calc=state.get("github_calc_results") or {},
        combined_calc=state.get("combined_calc_results") or {},
        gh_truncated=bool(state.get("github_truncated", False)),
    )

    sources = set(state.get("required_sources") or [])
    llm_sufficient = bool(state.get("has_sufficient_evidence", False))
    jira_status = state.get("jira_status") or "empty"
    gh_status = state.get("github_status") or "empty"

    if "document" in sources and "jira" not in sources and "github" not in sources and "analysis" not in sources:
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

    if "github" in sources and gh_status in ("unavailable", "error"):
        if "analysis" not in sources and "document" not in sources and "jira" not in sources:
            reason = state.get("github_unavailable_reason") or "GitHub 저장소 조회에 실패해 개발 활동을 확인할 수 없어요."
            return {
                "answer": f"GitHub 연동 정보를 확인하는 중 문제가 생겨 개발 활동을 안내해 드릴 수 없어요.\n\n({reason})",
                "citations": ver.citations,
                "presentation": [],
                "grounding_status": "INSUFFICIENT_EVIDENCE",
            }
        # 다른 출처가 성공한 복합 질의에서는 확인된 출처 근거는 유지하되 INSUFFICIENT_EVIDENCE로 표시
        return {
            "citations": ver.citations,
            "presentation": [p for p in presentation if not p.type.startswith("github_") and p.type != "combined_feature_activity"],
            "grounding_status": "INSUFFICIENT_EVIDENCE",
        }

    if "jira" in sources and not (state.get("jira_issues") or []) and "analysis" not in sources and "document" not in sources and "github" not in sources:
        return {
            "citations": ver.citations,
            "presentation": [],
            "grounding_status": "INSUFFICIENT_EVIDENCE",
        }

    if "github" in sources and not (state.get("github_repos") or state.get("github_prs") or state.get("github_commits")) and "analysis" not in sources and "document" not in sources and "jira" not in sources:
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
            f"연결된 계약 문서, 그리고 Jira·GitHub 개발 진행 현황을 쉽게 풀어서 설명해 드릴 수 있어요.\n\n"
            f"데이터나 Jira·GitHub 상태를 직접 수정하거나 이 변경 요청과 관련 없는 작업은 아직 지원하지 않아요."
        ),
        "citations": [],
        "presentation": [],
        "used_analysis": False,
        "used_document_search": False,
        "used_jira": False,
        "used_github": False,
        "grounding_status": "OUT_OF_SCOPE",
    }

"""LangGraph StateGraph workflow for Multi-source Zipper AI Chatbot."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.agents.chat.nodes import (
    handle_out_of_scope_node,
    make_execute_sources_node,
    make_generate_answer_node,
    make_plan_query_node,
    prepare_context_node,
    verify_citations_node,
)
from app.agents.chat.schemas import ChatAnswerRequest, ChatAnswerResponse
from app.agents.chat.state import ChatState
from app.llm.base import LlmClient


def _plan_edge(state: ChatState) -> str:
    if state.get("out_of_scope") or not state.get("required_sources"):
        return "out_of_scope"
    sources = set(state.get("required_sources") or [])
    if "document" in sources or "jira" in sources or "github" in sources:
        return "execute_sources"
    return "answer_only"


def build_chat_graph(llm: LlmClient, jira_source_override=None):
    """Compile the LangGraph StateGraph for Multi-source read-only change request Q&A."""
    graph = StateGraph(ChatState)
    graph.add_node("prepare_context", prepare_context_node)
    graph.add_node("plan_query", make_plan_query_node(llm))
    graph.add_node("execute_sources", make_execute_sources_node(llm, jira_source_override=jira_source_override))
    graph.add_node("generate_answer", make_generate_answer_node(llm))
    graph.add_node("verify_citations", verify_citations_node)
    graph.add_node("handle_out_of_scope", handle_out_of_scope_node)

    graph.add_edge(START, "prepare_context")
    graph.add_edge("prepare_context", "plan_query")
    graph.add_conditional_edges(
        "plan_query",
        _plan_edge,
        {
            "out_of_scope": "handle_out_of_scope",
            "execute_sources": "execute_sources",
            "answer_only": "generate_answer",
        },
    )
    graph.add_edge("execute_sources", "generate_answer")
    graph.add_edge("generate_answer", "verify_citations")
    graph.add_edge("verify_citations", END)
    graph.add_edge("handle_out_of_scope", END)
    return graph.compile()


def run_chat_workflow(request: ChatAnswerRequest, llm: LlmClient, jira_source_override=None) -> ChatAnswerResponse:
    """Execute the compiled LangGraph workflow and return a validated response."""
    compiled = build_chat_graph(llm, jira_source_override=jira_source_override)
    initial_state: ChatState = {
        "project_id": request.project_id,
        "change_request_id": request.change_request_id,
        "review_version_id": request.review_version_id,
        "baseline_id": request.baseline_id,
        "actor_member_id": request.actor_member_id,
        "question": request.question,
        "conversation_history": [m.model_dump() for m in request.conversation_history],
        "analysis_context": request.analysis_context,
    }
    final_state = compiled.invoke(initial_state)
    return ChatAnswerResponse(
        answer=final_state["answer"],
        route=final_state.get("route", "ANALYSIS_QA"),
        resolved_question=final_state.get("resolved_question", request.question),
        citations=final_state.get("citations", []),
        presentation=final_state.get("presentation", []),
        required_sources=list(final_state.get("required_sources") or []),
        used_analysis=bool(final_state.get("used_analysis", False)),
        used_document_search=bool(final_state.get("used_document_search", False)),
        used_jira=bool(final_state.get("used_jira", False)),
        used_github=bool(final_state.get("used_github", False)),
        grounding_status=final_state.get("grounding_status", "GROUNDED"),
    )

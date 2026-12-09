"""LangGraph StateGraph workflow for Change Request AI Chatbot."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.agents.chat.nodes import (
    handle_out_of_scope_node,
    make_generate_answer_node,
    make_route_node,
    prepare_context_node,
    retrieve_documents_node,
    verify_citations_node,
)
from app.agents.chat.schemas import ChatAnswerRequest, ChatAnswerResponse
from app.agents.chat.state import ChatState
from app.llm.base import LlmClient


def _route_edge(state: ChatState) -> str:
    route = state.get("route")
    if route == "OUT_OF_SCOPE":
        return "out_of_scope"
    if route in ("DOCUMENT_QA", "COMBINED_QA"):
        return "retrieve"
    return "answer"


def build_chat_graph(llm: LlmClient):
    """Compile the LangGraph StateGraph for read-only change request Q&A."""
    graph = StateGraph(ChatState)
    graph.add_node("prepare_context", prepare_context_node)
    graph.add_node("route_and_resolve", make_route_node(llm))
    graph.add_node("retrieve_documents", retrieve_documents_node)
    graph.add_node("generate_answer", make_generate_answer_node(llm))
    graph.add_node("verify_citations", verify_citations_node)
    graph.add_node("handle_out_of_scope", handle_out_of_scope_node)

    graph.add_edge(START, "prepare_context")
    graph.add_edge("prepare_context", "route_and_resolve")
    graph.add_conditional_edges(
        "route_and_resolve",
        _route_edge,
        {
            "out_of_scope": "handle_out_of_scope",
            "retrieve": "retrieve_documents",
            "answer": "generate_answer",
        },
    )
    graph.add_edge("retrieve_documents", "generate_answer")
    graph.add_edge("generate_answer", "verify_citations")
    graph.add_edge("verify_citations", END)
    graph.add_edge("handle_out_of_scope", END)
    return graph.compile()


def run_chat_workflow(request: ChatAnswerRequest, llm: LlmClient) -> ChatAnswerResponse:
    """Execute the compiled LangGraph workflow and return a validated response."""
    compiled = build_chat_graph(llm)
    initial_state: ChatState = {
        "project_id": request.project_id,
        "change_request_id": request.change_request_id,
        "review_version_id": request.review_version_id,
        "baseline_id": request.baseline_id,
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
        used_analysis=bool(final_state.get("used_analysis", False)),
        used_document_search=bool(final_state.get("used_document_search", False)),
        grounding_status=final_state.get("grounding_status", "GROUNDED"),
    )

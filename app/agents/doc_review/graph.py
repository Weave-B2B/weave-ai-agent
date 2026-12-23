"""문서 검토 에이전트의 LangGraph 엔진 (#249 시범).

기본 엔진(DocReviewAgent.run)과 같은 단계 메서드를 노드로 쓴다. 판단·울타리 규칙은 그대로이고 실행 흐름만 그래프로 표현한다.

    prepare → decide → act ─┬─ finished ────────────────→ finalize → END
                 ↑          ├─ 단계 한도 → final_extract → finalize
                 └──────────┴─ 계속

DOC_REVIEW_ENGINE=langgraph 일 때만 쓰인다. 노드 단위로 나뉘어 있어 콜백(Langfuse 등)에 단계별 추적이 남는다.
"""
from __future__ import annotations

from typing import Any, Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.doc_review.agent import DocReviewAgent, DocReviewInput, DocReviewResult


class _State(TypedDict, total=False):
    inp: DocReviewInput
    ctx: dict                 # 실행 상태 (기본 엔진과 같은 구조, 노드가 제자리에서 갱신)
    thought: str
    calls: list
    result: DocReviewResult


class DocReviewGraphAgent(DocReviewAgent):
    """DocReviewAgent와 같은 입력·출력. run()만 LangGraph로 실행한다."""

    engine = "langgraph"

    def __init__(self, llm, callbacks: Optional[list[Any]] = None):
        super().__init__(llm)
        if callbacks is None:
            from app.core.config import settings
            from app.core.tracing_langfuse import langfuse_callbacks
            callbacks = langfuse_callbacks(settings)
        self.callbacks = list(callbacks)
        self._graph = self._build()

    def _build(self):
        g = StateGraph(_State)
        g.add_node("prepare", lambda s: {"ctx": self._prepare(s["inp"])})
        g.add_node("decide", self._node_decide)
        g.add_node("act", self._node_act)
        g.add_node("final_extract", self._node_final_extract)
        g.add_node("finalize", lambda s: {"result": self._finalize(s["ctx"])})
        g.add_edge(START, "prepare")
        g.add_edge("prepare", "decide")
        g.add_edge("decide", "act")
        g.add_conditional_edges("act", self._route, {"decide": "decide", "final_extract": "final_extract", "finalize": "finalize"})
        g.add_edge("final_extract", "finalize")
        g.add_edge("finalize", END)
        return g.compile()

    def _node_decide(self, s: _State) -> dict:
        thought, calls = self._decide(s["ctx"])
        return {"thought": thought, "calls": calls}

    def _node_act(self, s: _State) -> dict:
        self._act(s["ctx"], s["thought"], s["calls"])
        return {"ctx": s["ctx"]}

    def _node_final_extract(self, s: _State) -> dict:
        self._final_extract(s["ctx"])
        return {"ctx": s["ctx"]}

    def _route(self, s: _State) -> str:
        ctx = s["ctx"]
        if ctx["finished"]:
            return "finalize"
        if ctx["step"] >= self.max_steps:
            return "final_extract"
        return "decide"

    def run(self, inp: DocReviewInput) -> DocReviewResult:
        # 한 바퀴 = decide·act 두 노드. 기본 재귀 한도(25)로는 40단계를 못 돈다
        config = {"recursion_limit": 2 * self.max_steps + 10, "run_name": "doc_review",
                  "callbacks": self.callbacks, "metadata": {"engine": self.engine}}
        try:
            out = self._graph.invoke({"inp": inp}, config=config)
        finally:
            from app.core.tracing_langfuse import flush
            flush(self.callbacks)
        return out["result"]

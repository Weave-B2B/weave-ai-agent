"""문서 검토 에이전트 (#91) — 문서 버전 비교 + AI 다중 문서 검토. 정책: 2026-11-27 정책 5·6."""
from app.agents.doc_review.agent import DocReviewAgent, DocReviewInput, DocReviewResult, Finding


def build_doc_review_agent(llm, engine: str | None = None) -> DocReviewAgent:
    """설정(DOC_REVIEW_ENGINE)에 맞는 엔진을 만든다. langgraph는 쓸 때만 불러온다 (#249)."""
    from app.core.config import settings

    engine = (engine or settings.doc_review_engine or "classic").strip().lower()
    if engine == "classic":
        return DocReviewAgent(llm)
    if engine == "langgraph":
        from app.agents.doc_review.graph import DocReviewGraphAgent
        return DocReviewGraphAgent(llm)
    raise ValueError(f"알 수 없는 DOC_REVIEW_ENGINE: {engine}")


def build_doc_review_llm(settings):
    """설정(DOC_REVIEW_LLM)에 맞는 모델 클라이언트. langchain은 쓸 때만 불러온다 (#249)."""
    mode = (settings.doc_review_llm or "native").strip().lower()
    if mode == "native":
        from app.llm.factory import build_llm
        return build_llm(settings)
    if mode == "langchain":
        from app.llm.langchain_llm import build_langchain_llm
        return build_langchain_llm(settings)
    raise ValueError(f"알 수 없는 DOC_REVIEW_LLM: {mode}")


__all__ = ["DocReviewAgent", "DocReviewInput", "DocReviewResult", "Finding", "build_doc_review_agent", "build_doc_review_llm"]

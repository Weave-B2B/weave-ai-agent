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


__all__ = ["DocReviewAgent", "DocReviewInput", "DocReviewResult", "Finding", "build_doc_review_agent"]

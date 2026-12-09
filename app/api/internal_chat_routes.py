"""Internal synchronous Chat API (Backend -> AI Agent)."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Optional

from fastapi import APIRouter, Header, HTTPException

from app.agents.base import AgentFailure
from app.agents.chat.schemas import ChatAnswerRequest, ChatAnswerResponse
from app.agents.chat.workflow import run_chat_workflow
from app.api.internal_analysis_routes import _require_token
from app.core.config import settings
from app.llm.factory import LlmConfigError, build_llm

log = logging.getLogger(__name__)
router = APIRouter(prefix="/internal/v1", tags=["Internal (Backend → AI)"])


@lru_cache(maxsize=1)
def get_chat_llm():
    return build_llm(settings)


@router.post("/chat/answer", response_model=ChatAnswerResponse, response_model_by_alias=True)
def answer_chat(req: ChatAnswerRequest, x_internal_token: Optional[str] = Header(None)) -> ChatAnswerResponse:
    _require_token(x_internal_token)
    try:
        return run_chat_workflow(req, get_chat_llm())
    except LlmConfigError as exc:
        raise HTTPException(503, f"챗봇 LLM 설정 오류: {exc}") from None
    except AgentFailure as exc:
        log.warning("[chat] LLM 호출 실패: %s", exc)
        raise HTTPException(502, "챗봇 응답 생성에 실패했습니다.") from None

"""백엔드 → AI 수집 메일 의도 분류 (동기). backend가 메일로 CR을 만든 직후 호출한다.

실패하면 5xx를 돌려준다. backend는 실패를 '검토 필요'로 처리해 수집을 막지 않는다.
인증: 내부 토큰(X-Internal-Token = BACKEND_INTERNAL_TOKEN).
"""
import logging
from functools import lru_cache
from typing import Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import ValidationError

from app.agents.base import AgentFailure
from app.agents.mail_intent import MailIntentInput, MailIntentOutput, classify
from app.api.internal_analysis_routes import _require_token
from app.core.config import settings
from app.llm.factory import LlmConfigError, build_llm

log = logging.getLogger(__name__)
router = APIRouter(prefix="/internal/v1", tags=["Internal (Backend → AI)"])


@lru_cache
def get_llm():
    model = settings.mail_intent_model or settings.llm_model
    return build_llm(settings.model_copy(update={"llm_model": model}))


@router.post("/mail-intents", response_model=MailIntentOutput, response_model_by_alias=True)
def classify_mail(inp: MailIntentInput, x_internal_token: Optional[str] = Header(None)) -> MailIntentOutput:
    _require_token(x_internal_token)
    try:
        return classify(inp, get_llm(), min_confidence=settings.mail_intent_min_confidence,
                        max_body_chars=settings.mail_intent_max_body_chars,
                        max_tokens=settings.mail_intent_max_tokens)
    except LlmConfigError as exc:
        raise HTTPException(503, f"메일 분류 설정 오류: {exc}") from None
    except (AgentFailure, ValidationError) as exc:
        log.warning("[mail-intent] 분류 실패: %s", exc)
        raise HTTPException(502, "메일 분류 실패") from None

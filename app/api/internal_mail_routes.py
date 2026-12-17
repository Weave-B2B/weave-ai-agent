"""백엔드 → AI 수집 메일 의도 분류 (동기). backend가 메일로 CR을 만든 직후 호출한다.

정책 보류나 분류 장애는 검토 필요 결과로 반환한다.
인증: 내부 토큰(X-Internal-Token = BACKEND_INTERNAL_TOKEN).
"""
from typing import Optional
from functools import lru_cache

from fastapi import APIRouter, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import ValidationError

from app.agents.base import AgentFailure
from app.agents.mail_dlp import MailHold
from app.agents.mail_intent import CompanyMailInput, CompanyMailOutput, MailIntentInput, MailIntentOutput, classify
from app.api.internal_analysis_routes import _require_token
from app.core.config import settings
from app.integrations.mail_ner import NerUnavailable
from app.llm.mail_responses import classify_protected
from app.llm.factory import LlmConfigError, build_llm


class MailRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def validated(request):
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "INVALID_MAIL_INPUT") from None

        return validated


router = APIRouter(prefix="/internal/v1", tags=["Internal (Backend → AI)"], route_class=MailRoute)


@lru_cache
def get_llm():
    model = settings.mail_intent_model or settings.llm_model
    return build_llm(settings.model_copy(update={"llm_model": model}))


@router.post("/mail-intents", response_model=MailIntentOutput, response_model_by_alias=True)
def classify_mail(inp: MailIntentInput, x_internal_token: Optional[str] = Header(None)) -> MailIntentOutput:
    _require_token(x_internal_token)
    if not settings.dlp_enabled:
        try:
            return classify(inp, get_llm(), min_confidence=settings.mail_intent_min_confidence,
                            max_body_chars=settings.mail_intent_max_body_chars,
                            max_tokens=settings.mail_intent_max_tokens).model_copy(
                                update={"masking_status": "OFF"})
        except LlmConfigError:
            raise HTTPException(503, "MAIL_CLASSIFICATION_CONFIG_ERROR") from None
        except (AgentFailure, ValidationError):
            raise HTTPException(502, "MAIL_CLASSIFICATION_UNAVAILABLE") from None
    return _protected(inp)


@router.post("/mail-intents/company-policy", response_model=CompanyMailOutput, response_model_by_alias=True)
def classify_company_mail(inp: CompanyMailInput, x_internal_token: Optional[str] = Header(None)):
    _require_token(x_internal_token)
    # Never route a tenant permission through the legacy unprotected demo path.
    if inp.policy_mode == "BLOCK" or not settings.dlp_enabled:
        reason = "COMPANY_POLICY_BLOCKED" if inp.policy_mode == "BLOCK" else "DLP_REQUIRED"
        return CompanyMailOutput(intent="OTHER", confidence=0, reason=reason,
                                review_required=True, model="mail-dlp", masking_status="HELD")
    return _protected(inp)


def _protected(inp: MailIntentInput) -> MailIntentOutput:
    try:
        return classify_protected(inp, settings)
    except MailHold as exc:
        reason = str(exc)
    except NerUnavailable:
        reason = "NER_UNAVAILABLE"
    except Exception:
        reason = "MAIL_CLASSIFICATION_UNAVAILABLE"
    masking_status = ("UNKNOWN" if reason in {"OUTPUT_INVALID", "MAIL_CLASSIFICATION_UNAVAILABLE"}
                      else "HELD")
    return CompanyMailOutput(intent="OTHER", confidence=0, reason=reason,
                            review_required=True, model="mail-dlp", masking_status=masking_status)

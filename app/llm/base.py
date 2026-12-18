"""Provider-independent structured LLM client contracts and behavior."""

from __future__ import annotations

import json
import logging
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Generic, Protocol, TypeVar

import httpx
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    ConnectionClosedError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.base import AgentFailure
from schema.schemas import AgentError

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


class Usage(BaseModel):
    """Token counts returned by an LLM provider."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0   # input_tokens 중 프롬프트 캐시로 처리된 토큰 (제공자가 알려 줄 때만, #144)


class RawResponse(BaseModel):
    """Unvalidated provider output and usage metadata."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    payload: dict[str, Any] | str | None
    usage: Usage = Field(default_factory=Usage)
    stop_reason: str | None = None


class LlmResult(BaseModel, Generic[T]):
    """Validated structured output and request metadata."""

    parsed: T
    usage: Usage
    latency_ms: int
    provider: str
    model_id: str
    retried: bool

    @property
    def label(self) -> str:
        """Return the provider and model identifier for output metadata."""
        return f"{self.provider}:{self.model_id}"


class LlmClient(Protocol):
    """Common interface for provider-independent structured completions."""

    def complete_structured(
        self,
        *,
        system: str,
        user: str,
        schema: type[T],
        tool_name: str = "submit",
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> LlmResult[T]:
        """Return a schema-validated completion from the selected provider."""
        ...


class StructuredLlm(ABC):
    """Shared validation, retry, timing, and error mapping for providers."""

    def __init__(
        self,
        *,
        provider: str,
        model_id: str,
        max_tokens: int = 4096,
        temperature: float = 0.0,
    ) -> None:
        self.provider = provider
        self.model_id = model_id
        self.max_tokens = max_tokens
        self.temperature = temperature

    @abstractmethod
    def _call(
        self,
        *,
        system: str,
        user: str,
        schema: type[BaseModel],
        tool_name: str,
        max_tokens: int,
        temperature: float,
    ) -> RawResponse:
        """Send one provider request and return its unvalidated response."""

    def complete_structured(
        self,
        *,
        system: str,
        user: str,
        schema: type[T],
        tool_name: str = "submit",
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> LlmResult[T]:
        """Validate one structured completion, retrying invalid output once."""
        selected_max_tokens = self.max_tokens if max_tokens is None else max_tokens
        selected_temperature = self.temperature if temperature is None else temperature
        started = time.perf_counter()
        usage = Usage()
        retry_user = user
        retried = False

        for attempt in range(2):
            from app.core.event_log import emit_event, error_payload, truncate_payload
            from app.llm.attempts import before_attempt

            attempt_started = time.perf_counter()
            system_payload = truncate_payload(system) if attempt == 0 else None
            # 예약은 모델 호출이 아니다 — 한도·상태 충돌·취소는 그대로 올려 보내 실행 상태 처리에 맡긴다 (#133)
            before_attempt()
            try:
                raw = self._call(
                    system=system,
                    user=retry_user,
                    schema=schema,
                    tool_name=tool_name,
                    max_tokens=selected_max_tokens,
                    temperature=selected_temperature,
                )
            except AgentFailure as exc:
                emit_event(
                    "llm",
                    {
                        "provider": self.provider,
                        "model_id": self.model_id,
                        "schema_name": schema.__name__,
                        "tool_name": tool_name,
                        "retry_index": attempt,
                        "status": "error",
                        "duration_ms": round((time.perf_counter() - attempt_started) * 1000, 2),
                        "system": system_payload,
                        "user": truncate_payload(retry_user),
                        **error_payload(exc),
                    },
                )
                raise
            except Exception as exc:
                will_retry_tool_format = attempt == 0 and _is_tool_format_error(exc)
                emit_event(
                    "llm",
                    {
                        "provider": self.provider,
                        "model_id": self.model_id,
                        "schema_name": schema.__name__,
                        "tool_name": tool_name,
                        "retry_index": attempt,
                        "status": "tool_format_error" if will_retry_tool_format else "error",
                        "duration_ms": round((time.perf_counter() - attempt_started) * 1000, 2),
                        "system": system_payload,
                        "user": truncate_payload(retry_user),
                        **error_payload(exc),
                    },
                )
                if will_retry_tool_format:
                    # 모델이 도구 호출 형식을 깨뜨려 Bedrock이 거절했다. 스키마 불일치와 같은 출력 문제라 1회 다시 시도한다 (#130)
                    log.warning("도구 호출 형식 오류로 다시 시도: %s", exc)
                    retried = True
                    retry_user = f"{user}\n이전 응답이 도구 호출 형식에 맞지 않았다. {tool_name} 도구 인자로 스키마에 맞는 JSON 하나만 출력하라."
                    continue
                raise _agent_failure(exc) from None

            usage = Usage(
                input_tokens=usage.input_tokens + raw.usage.input_tokens,
                output_tokens=usage.output_tokens + raw.usage.output_tokens,
                cached_input_tokens=usage.cached_input_tokens + raw.usage.cached_input_tokens,
            )
            try:
                parsed = _parse_payload(raw.payload, schema)
            except (ValidationError, json.JSONDecodeError, TypeError, ValueError) as exc:
                emit_event(
                    "llm",
                    {
                        "provider": self.provider,
                        "model_id": self.model_id,
                        "schema_name": schema.__name__,
                        "tool_name": tool_name,
                        "retry_index": attempt,
                        "status": "parse_error",
                        "duration_ms": round((time.perf_counter() - attempt_started) * 1000, 2),
                        "input_tokens": raw.usage.input_tokens,
                        "output_tokens": raw.usage.output_tokens,
                        "system": system_payload,
                        "user": truncate_payload(retry_user),
                        "output": truncate_payload(raw.payload),
                        **error_payload(exc),
                    },
                )
                if attempt == 0:
                    retried = True
                    retry_user = f"{user}\n이전 응답이 스키마에 맞지 않았다: {_validation_summary(exc)}"
                    continue
                error = AgentError(
                    code="OUTPUT_INVALID",
                    message="structured response did not match the requested schema",
                    stage=None,
                    retryable=True,
                )
                raise AgentFailure(error) from None

            emit_event(
                "llm",
                {
                    "provider": self.provider,
                    "model_id": self.model_id,
                    "schema_name": schema.__name__,
                    "tool_name": tool_name,
                    "retry_index": attempt,
                    "retried": retried,
                    "status": "ok",
                    "duration_ms": round((time.perf_counter() - attempt_started) * 1000, 2),
                    "input_tokens": raw.usage.input_tokens,
                    "output_tokens": raw.usage.output_tokens,
                    "system": system_payload,
                    "user": truncate_payload(retry_user),
                    "output": truncate_payload(raw.payload),
                },
            )

            return LlmResult[T](
                parsed=parsed,
                usage=usage,
                latency_ms=max(0, int((time.perf_counter() - started) * 1000)),
                provider=self.provider,
                model_id=self.model_id,
                retried=retried,
            )

        raise AssertionError("unreachable")


def _parse_payload(payload: dict[str, Any] | str | None, schema: type[T]) -> T:
    """Parse provider JSON text and validate it with the requested model."""
    if payload is None:
        raise ValueError("empty response")
    if isinstance(payload, str):
        text = payload.strip()
        match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
        if match:
            text = match.group(1)
        payload = json.loads(text)
    if not isinstance(payload, dict):
        raise TypeError("structured response must be an object")
    return schema.model_validate(payload)


def _validation_summary(error: Exception) -> str:
    """Describe schema errors using paths, error types and our own validator rules (never input values)."""
    if isinstance(error, ValidationError):
        parts = [
            f"{'.'.join(str(part) for part in item['loc']) or '$'}:{item['type']}"
            + (f" ({item['msg'].removeprefix('Value error, ')})" if item["type"] == "value_error" else "")
            for item in error.errors(include_input=False, include_url=False)
        ]
    elif isinstance(error, json.JSONDecodeError):
        parts = ["$:json_invalid"]
    else:
        parts = ["$:invalid_payload"]
    return "; ".join(parts[:10])


def _is_tool_format_error(error: Exception) -> bool:
    """Bedrock이 모델의 깨진 도구 호출 출력을 거절한 경우 (ModelErrorException: invalid sequence as part of ToolUse)."""
    if not isinstance(error, ClientError):
        return False
    err = error.response.get("Error", {})
    message = str(err.get("Message", ""))
    return err.get("Code") == "ModelErrorException" and "ToolUse" in message and "invalid sequence" in message


def _provider_error_code(error: httpx.HTTPStatusError) -> str:
    """OpenAI 형식 오류 본문의 error.code (예: insufficient_quota, rate_limit_exceeded). 없으면 빈 값."""
    try:
        body = error.response.json()
    except Exception:  # noqa: BLE001 — 본문이 JSON이 아니면 코드 없이 분류한다
        return ""
    err = body.get("error") if isinstance(body, dict) else None
    return str(err.get("code") or err.get("type") or "") if isinstance(err, dict) else ""


def _agent_failure(error: Exception) -> AgentFailure:
    """Map provider exceptions to safe shared agent errors."""
    error_code = "INTERNAL_ERROR"
    retryable = False
    reason = "provider request failed"
    provider_code = ""

    if isinstance(error, (httpx.TimeoutException, ReadTimeoutError, ConnectTimeoutError)):
        error_code, retryable, reason = "MODEL_TIMEOUT", True, "request timed out"
    elif isinstance(error, (httpx.TransportError, EndpointConnectionError, ConnectionClosedError)):
        error_code, retryable, reason = "MODEL_TIMEOUT", True, "connection failed"
    elif isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        provider_code = _provider_error_code(error)
        if status == 429 and provider_code == "insufficient_quota":
            # 크레딧·사용 한도 소진: 기다려도 풀리지 않으므로 재시도하지 않는다
            error_code, retryable, reason = "MODEL_QUOTA_EXCEEDED", False, "provider quota exhausted"
        elif status in {408, 429} or status >= 500:
            error_code, retryable, reason = "MODEL_TIMEOUT", True, "provider temporarily unavailable"
        else:
            reason = "provider rejected the request"
    elif isinstance(error, ClientError):
        service_code = error.response.get("Error", {}).get("Code", "")
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        if service_code in {
            "ModelTimeoutException",
            "ThrottlingException",
            "ServiceUnavailableException",
            "ModelNotReadyException",
        } or status in {408, 429} or status >= 500:
            error_code, retryable, reason = "MODEL_TIMEOUT", True, "provider temporarily unavailable"
        elif service_code in {
            "AccessDeniedException",
            "ValidationException",
            "ResourceNotFoundException",
        }:
            reason = "provider rejected the request"

    # 사용자·저장소에는 일반 사유만 남기므로, 원래 예외(Bedrock 오류 코드·메시지)는 로그로 남긴다 (#128)
    detail = str(error)
    if isinstance(error, ClientError):
        err = error.response.get("Error", {})
        detail = f"{err.get('Code', '')}: {err.get('Message', '')}"
    elif provider_code:
        detail = f"{provider_code}: {detail}"
    log.warning("모델 호출 실패: %s (%s) code=%s detail=%s", type(error).__name__, reason, error_code,
                detail[:500], exc_info=error)
    return AgentFailure(
        AgentError(
            code=error_code,
            message=f"{type(error).__name__}: {reason}",
            stage=None,
            retryable=retryable,
        )
    )

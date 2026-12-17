"""Provider selection and configuration validation for LLM clients."""

from __future__ import annotations

import json
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any

import httpx
from botocore.exceptions import ClientError

from app.core.config import Settings
from app.llm.base import LlmClient
from app.llm.bedrock import BedrockLlm
from app.llm.fake import FakeLlm
from app.llm.local import LocalLlm
from app.llm.openai_responses import OpenAIResponsesLlm
from app.llm.ollama import OllamaLlm


class LlmConfigError(ValueError):
    """Raised when a selected provider is missing required configuration."""


ROLE_MODEL_FIELDS = {
    "agent1": "agent1_model",
    "agent2": "agent2_model",
    "agent3": "agent3_model",
    "supervisor": "supervisor_model",
    "clarifier_gate": "clarifier_gate_model",
    "clarifier_writer": "clarifier_writer_model",
    "clarifier_search": "clarifier_search_model",
}


def role_model_name(settings: Settings, role: str) -> str:
    """Return the configured model ID for a role, falling back to the default model."""
    field = ROLE_MODEL_FIELDS.get(role)
    override = (getattr(settings, field, "") or "").strip() if field else ""
    if override:
        return override
    if settings.llm_provider == "ollama":
        return (settings.ollama_model or settings.llm_model or "").strip()
    if settings.llm_provider == "fake":
        return (settings.llm_model or "fake").strip()
    return (settings.llm_model or "").strip()


def resolved_role_models(settings: Settings) -> dict[str, str]:
    """Return the active provider:model label per runtime role for startup/run diagnostics."""
    return {role: f"{settings.llm_provider}:{role_model_name(settings, role)}" for role in ROLE_MODEL_FIELDS}


def build_llm_for_role(settings: Settings, role: str) -> LlmClient:
    """Build an LLM client with an optional per-role model override."""
    field = ROLE_MODEL_FIELDS.get(role)
    override = (getattr(settings, field, "") or "").strip() if field else ""
    if not override:
        from app.llm import client as llm_client
        return llm_client.build_llm(settings)
    if settings.llm_provider == "ollama":
        return build_llm(settings.model_copy(update={"ollama_model": override}))
    return build_llm(settings.model_copy(update={"llm_model": override}))


def build_llm(settings: Settings) -> LlmClient:
    """Create the configured provider without silently switching providers."""
    provider = settings.llm_provider
    if provider == "fake":
        return FakeLlm(
            responses=_fake_responses(settings.llm_fake_responses),
            model_id=settings.llm_model or "fake",
            max_tokens=settings.llm_max_tokens,
            temperature=settings.llm_temperature,
        )
    if provider == "openai":
        if not settings.llm_model or not settings.llm_api_key:
            raise LlmConfigError("OpenAI requires LLM_MODEL and LLM_API_KEY")
        return OpenAIResponsesLlm(model_id=settings.llm_model, api_key=settings.llm_api_key,
            read_timeout_sec=settings.llm_read_timeout_sec, connect_timeout_sec=settings.llm_connect_timeout_sec,
            max_tokens=settings.llm_max_tokens, temperature=settings.llm_temperature)
    if provider == "local":
        if settings.llm_local_json_mode not in {"prompt", "schema"}:
            raise LlmConfigError("Invalid setting: LLM_LOCAL_JSON_MODE")
        missing = [
            name
            for name, value in (
                ("LLM_BASE_URL", settings.llm_base_url),
                ("LLM_MODEL", settings.llm_model),
            )
            if not value
        ]
        if missing:
            raise LlmConfigError(f"Missing required setting(s): {', '.join(missing)}")
        return LocalLlm(
            base_url=settings.llm_base_url,
            model_id=settings.llm_model,
            api_key=settings.gemini_api_key if urlsplit(settings.llm_base_url).hostname == "generativelanguage.googleapis.com" else settings.llm_api_key,
            json_mode=settings.llm_local_json_mode,
            read_timeout_sec=settings.llm_read_timeout_sec,
            connect_timeout_sec=settings.llm_connect_timeout_sec,
            max_tokens=settings.llm_max_tokens,
            temperature=settings.llm_temperature,
        )
    if provider == "ollama":
        base_url = settings.ollama_base_url or settings.llm_base_url
        model_id = settings.ollama_model or settings.llm_model
        missing = [
            name
            for name, value in (
                ("OLLAMA_BASE_URL or LLM_BASE_URL", base_url),
                ("OLLAMA_MODEL or LLM_MODEL", model_id),
            )
            if not value
        ]
        if missing:
            raise LlmConfigError(f"Missing required setting(s): {', '.join(missing)}")
        return OllamaLlm(
            base_url=base_url,
            model_id=model_id,
            read_timeout_sec=settings.ollama_read_timeout_sec,
            connect_timeout_sec=settings.ollama_connect_timeout_sec,
            num_predict=settings.ollama_num_predict,
            keep_alive=settings.ollama_keep_alive,
            max_tokens=settings.llm_max_tokens,
            temperature=settings.llm_temperature,
        )
    if provider == "bedrock":
        missing = [
            name
            for name, value in (
                ("LLM_MODEL", settings.llm_model),
                ("AWS_REGION", settings.aws_region),
            )
            if not value
        ]
        if missing:
            raise LlmConfigError(f"Missing required setting(s): {', '.join(missing)}")
        return BedrockLlm(
            model_id=settings.llm_model,
            region_name=settings.aws_region,
            read_timeout_sec=settings.llm_read_timeout_sec,
            connect_timeout_sec=settings.llm_connect_timeout_sec,
            max_tokens=settings.llm_max_tokens,
            temperature=settings.llm_temperature,
        )
    raise ValueError("Unknown LLM_PROVIDER")


def _fake_responses(path: str | None) -> list[dict[str, Any] | str | Exception]:
    """Load optional offline fake responses from a JSON file."""
    if not path:
        return []
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise LlmConfigError("Could not load LLM_FAKE_RESPONSES") from None
    if not isinstance(rows, list):
        raise LlmConfigError("LLM_FAKE_RESPONSES must contain a JSON list")

    responses: list[dict[str, Any] | str | Exception] = []
    for row in rows:
        if isinstance(row, dict) and set(row) == {"error"} and isinstance(row["error"], str):
            responses.append(_fake_error(row["error"]))
        elif isinstance(row, (dict, str)):
            responses.append(row)
        else:
            raise LlmConfigError("LLM_FAKE_RESPONSES contains an unsupported response")
    return responses


def _fake_error(name: str) -> Exception:
    """Create a safe provider exception for a configured fake failure."""
    if name == "timeout":
        return httpx.ReadTimeout("fake timeout")
    if name == "throttle":
        return ClientError(
            {"Error": {"Code": "ThrottlingException", "Message": "fake throttle"}},
            "Converse",
        )
    if name == "auth":
        return ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "fake auth"}},
            "Converse",
        )
    raise LlmConfigError("LLM_FAKE_RESPONSES contains an unsupported error")

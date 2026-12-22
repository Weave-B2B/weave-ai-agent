"""LangChain 채팅 모델을 기존 LLM 계약(StructuredLlm)으로 감싼다 (#249 시범).

요청 한 번(_call)만 LangChain이 맡고, 스키마 검증·1회 재시도·이벤트 기록·오류 변환은 StructuredLlm 그대로 쓴다.
그래서 에이전트 쪽 코드는 바뀌지 않는다. LangGraph 노드 안에서 부르면 그래프 콜백(Langfuse 등)에 생성 단계로 기록된다.

필요 패키지(requirements-langchain.txt): openai → langchain-openai · bedrock → langchain-aws. 쓸 때만 불러온다.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from app.llm.base import RawResponse, StructuredLlm, Usage


def _tool_spec(schema: type[BaseModel], tool_name: str) -> dict:
    from langchain_core.utils.function_calling import convert_to_openai_tool

    spec = convert_to_openai_tool(schema)
    spec["function"]["name"] = tool_name
    return spec


def _usage(message: Any) -> Usage:
    meta = getattr(message, "usage_metadata", None) or {}
    details = meta.get("input_token_details") or {}
    return Usage(input_tokens=meta.get("input_tokens", 0) or 0, output_tokens=meta.get("output_tokens", 0) or 0,
                 cached_input_tokens=details.get("cache_read", 0) or 0)


class LangChainLlm(StructuredLlm):
    """chat_model: LangChain BaseChatModel. 도구 하나를 강제로 부르게 해서 그 인자를 구조화 출력으로 쓴다."""

    def __init__(self, chat_model: Any, *, provider: str, model_id: str, max_tokens: int = 4096, temperature: float = 0.0) -> None:
        super().__init__(provider=f"langchain-{provider}", model_id=model_id, max_tokens=max_tokens, temperature=temperature)
        self.chat_model = chat_model

    def _call(self, *, system: str, user: str, schema: type[BaseModel], tool_name: str, max_tokens: int,
              temperature: float) -> RawResponse:
        from langchain_core.messages import HumanMessage, SystemMessage

        model = self.chat_model.bind_tools([_tool_spec(schema, tool_name)], tool_choice=tool_name)
        message = model.invoke([SystemMessage(content=system), HumanMessage(content=user)],
                               config={"run_name": tool_name, "metadata": {"schema": schema.__name__}})
        calls = [c for c in (getattr(message, "tool_calls", None) or []) if c.get("name") == tool_name]
        payload: dict | str | None = calls[0]["args"] if calls else (message.content if isinstance(message.content, str) else None)
        stop = (getattr(message, "response_metadata", None) or {}).get("stop_reason") or \
               (getattr(message, "response_metadata", None) or {}).get("finish_reason")
        return RawResponse(payload=payload, usage=_usage(message), stop_reason=stop)


def build_langchain_llm(settings: Any) -> LangChainLlm:
    """LLM_PROVIDER(openai·bedrock)에 맞는 LangChain 모델을 만든다. 키 값은 설정에서만 읽는다."""
    provider = settings.llm_provider
    common = {"max_tokens": settings.llm_max_tokens, "temperature": settings.llm_temperature}
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        if not settings.llm_model or not settings.llm_api_key:
            raise ValueError("OpenAI requires LLM_MODEL and LLM_API_KEY")
        chat = ChatOpenAI(model=settings.llm_model, api_key=settings.llm_api_key, use_responses_api=True,
                          timeout=settings.llm_read_timeout_sec, max_retries=0, **common)
    elif provider == "bedrock":
        from langchain_aws import ChatBedrockConverse

        if not settings.llm_model or not settings.aws_region:
            raise ValueError("Bedrock requires LLM_MODEL and AWS_REGION")
        chat = ChatBedrockConverse(model=settings.llm_model, region_name=settings.aws_region, **common)
    else:
        raise ValueError(f"LangChain 시범은 openai·bedrock만 지원: {provider}")
    return LangChainLlm(chat, provider=provider, model_id=settings.llm_model, **common)

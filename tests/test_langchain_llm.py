"""LangChain 어댑터 (#249) — 기존 LLM 계약(검증·재시도·토큰 집계)을 그대로 지키는지 확인."""
import pytest

pytest.importorskip("langchain_core")

from langchain_core.messages import AIMessage
from pydantic import BaseModel

from app.agents.doc_review import DocReviewInput
from app.agents.doc_review.graph import DocReviewGraphAgent
from app.llm.langchain_llm import LangChainLlm
from eval.doc_review.dataset import load_cases, materialize


class _Out(BaseModel):
    answer: str


class _FakeChat:
    """bind_tools·invoke만 흉내 낸다. 받은 도구 이름으로 tool_call을 돌려준다."""

    def __init__(self, args_list, usage=None):
        self.args_list = list(args_list)
        self.usage = usage or {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12, "input_token_details": {"cache_read": 4}}
        self.tools, self.messages = [], []

    def bind_tools(self, tools, tool_choice=None):
        self.tools.append((tools, tool_choice))
        return self

    def invoke(self, messages, config=None):
        self.messages.append(messages)
        name = self.tools[-1][1]
        return AIMessage(content="", tool_calls=[{"name": name, "args": self.args_list.pop(0), "id": "t1"}], usage_metadata=self.usage)


def _llm(args_list):
    chat = _FakeChat(args_list)
    return LangChainLlm(chat, provider="openai", model_id="m"), chat


def test_parses_tool_args_and_counts_usage():
    llm, chat = _llm([{"answer": "ok"}])
    r = llm.complete_structured(system="s", user="u", schema=_Out, tool_name="submit")
    assert r.parsed.answer == "ok" and r.label == "langchain-openai:m"
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.cached_input_tokens) == (10, 2, 4)
    assert chat.tools[0][1] == "submit" and chat.tools[0][0][0]["function"]["name"] == "submit"


def test_invalid_args_retry_once_like_native_clients():
    llm, chat = _llm([{"wrong": 1}, {"answer": "ok"}])
    r = llm.complete_structured(system="s", user="u", schema=_Out, tool_name="submit")
    assert r.parsed.answer == "ok" and r.retried and len(chat.messages) == 2
    assert r.usage.input_tokens == 20


def test_graph_engine_runs_with_langchain_llm(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "doc_review_multi_action", False)
    case = next(c for c in load_cases() if c["id"] == "M08")
    inp = DocReviewInput(as_of=case["as_of"], documents=materialize(case))
    keys = [f"{d['document_id']}@v{d['version_no']}#{i['item_id']}" for d in inp.documents for i in d["items"]]
    llm, _ = _llm([{"thought": "모두 확인", "action": "mark_checked", "keys": keys, "codes": []},
                   {"thought": "끝", "action": "finish", "keys": [], "codes": []}])
    result = DocReviewGraphAgent(llm).run(inp)
    assert result.unchecked == [] and result.usage["calls"] == 2
    assert result.usage["models"] == ["langchain-openai:m"] and result.usage["engine"] == "langgraph"

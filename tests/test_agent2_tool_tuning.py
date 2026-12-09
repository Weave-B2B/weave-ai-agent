"""② 도구 보완 (#144): verify_quote 제거 · 묶음 읽기 · 같은 항목 찾기 조건부(a2-v6) · 캐시 토큰 기록."""
import json
import typing

import httpx
import pytest
from pydantic import BaseModel, ConfigDict
from schema.schemas import Agent2Input

from app.agents.agent2 import prompts
from app.agents.agent2.tool_agent import Action, AgentStep, ToolAgent2
from app.core.config import settings
from app.kb.loader import sections
from app.llm.openai_responses import OpenAIResponsesLlm
from test_agent2 import GOLD, INPUTS
from test_agent2_tool_agent import ScriptLLM, _judgment

BL = "P-COM-101:BL-2"


@pytest.fixture
def tuning(monkeypatch):
    def set_(read_batch=1):
        monkeypatch.setattr(settings, "agent2_read_batch", read_batch)
    return set_


def _agent():
    return ToolAgent2(ScriptLLM(GOLD["CR-A-001"]))


def _refs():
    a = GOLD["CR-A-001"]["assessments"][0]
    return [f'{e["doc_id"]}:{e["section_id"]}' for e in a["evidence"]][:2]


def test_verify_quote_is_not_an_agent_action():
    assert "verify_quote" not in typing.get_args(Action)
    assert "verify_quote" not in prompts.load_prompts("a2-v5")["AGENT_SYSTEM"]


def test_batch_read_is_rejected_above_limit(tuning):
    tuning(read_batch=1)
    agent = _agent()
    allowed = agent._baseline_docs(BL)
    res = agent._run_tool(AgentStep(thought="", action="get_section", section_refs=_refs()), BL, allowed, [], {})
    assert "최대 1개" in res["error"]


def test_batch_read_reads_several_sections_in_one_step(tuning):
    tuning(read_batch=3)
    agent = _agent()
    allowed = agent._baseline_docs(BL)
    seen, read = [], {}
    res = agent._run_tool(AgentStep(thought="", action="get_section", section_refs=_refs()), BL, allowed, seen, read)
    assert res["read"] == _refs()
    assert len(read) == 2 and all(tuple(r.split(":", 1)) in seen for r in _refs())
    # 다시 읽으면 이미 읽음으로 알리고, 기준선 밖 문서는 열지 않는다
    again = agent._run_tool(AgentStep(thought="", action="get_section",
                                      section_refs=[_refs()[0], "FSP-B-001-v1.0:F-01"]), BL, allowed, seen, read)
    assert again["read"] == [] and again["note"] and "기준선 문서가 아님" in again["error"][0]


def test_single_read_keeps_previous_result_shape(tuning):
    tuning(read_batch=3)
    agent = _agent()
    ref = _refs()[0].split(":", 1)
    res = agent._run_tool(AgentStep(thought="", action="get_section", doc_id=ref[0], section_id=ref[1]),
                          BL, agent._baseline_docs(BL), [], {})
    assert res == {"read": _refs()[0], "heading": sections()[tuple(ref)]["heading"]}


def test_system_prompt_adds_notes_only_when_enabled(tuning):
    tuning(read_batch=1)
    agent = _agent()
    assert agent._system("BASE") == "BASE"
    tuning(read_batch=3)
    if prompts.READ_BATCH_NOTE:
        assert "최대 3개" in agent._system("BASE")


def test_defaults_are_v6_with_batch_3():
    assert prompts.DEFAULT_PROMPT_VERSION in ("a2-v6", "a2-v7")     # a2-v7은 v6 판단 지침 + 여러 행동 안내 (#149)
    assert type(settings).model_fields["agent2_read_batch"].default == 3


def test_prompt_versions_v5_v6():
    v5, v6 = prompts.load_prompts("a2-v5"), prompts.load_prompts("a2-v6")
    assert "{n}" in v5["READ_BATCH_NOTE"] and "{n}" in v6["READ_BATCH_NOTE"]
    assert "생략한다" in v6["AGENT_SYSTEM"] and "생략한다" not in v5["AGENT_SYSTEM"]
    assert prompts.load_prompts("a2-v4")["READ_BATCH_NOTE"] == ""     # 이전 버전은 선택 파일 없음


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


@pytest.mark.parametrize("usage, cached", [
    ({"input_tokens": 100, "output_tokens": 4, "input_tokens_details": {"cached_tokens": 64}}, 64),
    ({"input_tokens": 100, "output_tokens": 4}, 0),
])
def test_openai_cached_input_tokens_are_recorded(usage, cached):
    def handler(request):
        return httpx.Response(200, json={"status": "completed", "output": [{"type": "message",
                              "content": [{"type": "output_text", "text": json.dumps({"text": "ok"})}]}], "usage": usage})
    llm = OpenAIResponsesLlm(model_id="gpt-6-luna", api_key="test-openai-key",
                             client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert llm.complete_structured(system="s", user="u", schema=_Reply).usage.cached_input_tokens == cached
    llm.client.close()


def test_agent2_debug_records_cached_tokens():
    out = ToolAgent2(ScriptLLM(GOLD["CR-A-001"])).run(Agent2Input.model_validate(INPUTS["CR-A-001"]))
    assert out.meta.debug["cached_input_tokens"] == 0

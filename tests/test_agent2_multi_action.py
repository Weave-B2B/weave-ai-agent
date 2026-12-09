"""② Agent 2 한 단계 여러 행동 (#149)."""
import pytest
from schema.schemas import Agent2Input

from app.agents.agent2 import prompts
from app.agents.agent2.tool_agent import ActionCall, AgentStep, AgentSteps, ToolAgent2
from app.core.config import settings
from test_agent2 import GOLD, INPUTS
from test_agent2_tool_agent import ScriptLLM, _judgment


@pytest.fixture
def multi(monkeypatch):
    monkeypatch.setattr(settings, "agent2_multi_action", True)


def _batched(llm: ScriptLLM):
    """기본 스크립트(검색 → 읽기들 → 제출)를 한 응답에 '검색+읽기들', 다음 응답에 '제출'로 묶는다."""
    def script(item_id, n):
        steps, k = [], 0
        while True:
            s = llm.default(item_id, k)
            if s.action == "submit_judgment":
                break
            steps.append(s)
            k += 1
        calls = [ActionCall(**s.model_dump(exclude={"thought"})) for s in steps]
        if n == 0:
            return AgentSteps(thought="검색과 읽기를 한 번에", actions=calls)
        a = llm.by_item[item_id]
        return AgentSteps(thought="충분", actions=[ActionCall(action="submit_judgment", judgment=_judgment(a, llm.qs.get(item_id)))])
    return script


def test_multi_action_judges_each_item_in_two_calls(multi):
    gold = GOLD["CR-A-001"]
    llm = ScriptLLM(gold)
    llm.script = _batched(llm)
    out = ToolAgent2(llm).run(Agent2Input.model_validate(INPUTS["CR-A-001"]))
    assert {a.item_id: a.label for a in out.assessments} == {a["item_id"]: a["label"] for a in gold["assessments"]}
    per_item = {i: sum(1 for c in llm.calls if c[0] == i) for i in llm.by_item}
    assert all(n == 2 for n in per_item.values())                  # 행동 여러 개 + 제출 = 호출 2번
    actions = out.meta.debug["actions"]
    assert all(a[0] == "search_docs" and a[-1] == "submit_judgment" for a in actions.values())


def test_submit_after_other_calls_in_same_list_is_rejected(multi):
    gold = GOLD["CR-A-001"]
    llm = ScriptLLM(gold)
    a0 = gold["assessments"][0]
    sub = ActionCall(action="submit_judgment", judgment=_judgment(a0, llm.qs.get(a0["item_id"])))
    first = _batched(llm)

    def script(item_id, n):
        if n == 0:                                     # 검색 뒤에 제출을 붙이면 제출은 실행되지 않는다 (상한 4개 안에서)
            s = first(item_id, 0)
            return AgentSteps(thought=s.thought, actions=s.actions[:1] + [sub.model_copy(update={"judgment": _judgment(
                llm.by_item[item_id], llm.qs.get(item_id))})])
        return first(item_id, 1)
    llm.script = script
    out = ToolAgent2(llm).run(Agent2Input.model_validate(INPUTS["CR-A-001"]))
    steps = out.meta.debug["steps"][a0["item_id"]]
    assert any(s.get("rejected") == "앞 도구 결과를 본 뒤 제출해야 한다" for s in steps)
    assert out.meta.debug["actions"][a0["item_id"]][-1] == "submit_judgment"


def test_defaults_are_a2_v7_with_multi_action():
    assert type(settings).model_fields["agent2_multi_action"].default is True
    assert prompts.DEFAULT_PROMPT_VERSION == "a2-v7"


def test_single_action_mode_keeps_previous_system_prompt():
    agent = ToolAgent2(ScriptLLM(GOLD["CR-A-001"]))
    assert "한 단계에 여러 행동" not in agent._system("BASE")


def test_multi_action_note_only_in_v7(multi):
    v7 = prompts.load_prompts("a2-v7")
    assert "{n}" in v7["MULTI_ACTION_NOTE"] and prompts.load_prompts("a2-v6")["MULTI_ACTION_NOTE"] == ""
    assert v7["AGENT_SYSTEM"] == prompts.load_prompts("a2-v6")["AGENT_SYSTEM"]     # 판단 지침은 v6과 같다
    if prompts.MULTI_ACTION_NOTE:
        assert "최대 4개" in ToolAgent2(ScriptLLM(GOLD["CR-A-001"]))._system("BASE")

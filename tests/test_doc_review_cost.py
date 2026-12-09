"""문서 검토 에이전트 비용 개선 (#148): 한 단계 여러 행동 · 읽기 상한 · 캐시 토큰 기록. (캐시 친화 관찰 순서는 비교 후 제거)"""
import pytest

from app.agents.doc_review import DocReviewAgent, prompts
from app.core.config import settings
from app.llm.fake import FakeLlm
from test_doc_review_agent import _case, _keys


@pytest.fixture
def cost(monkeypatch):
    def set_(multi=False, cap=6):
        monkeypatch.setattr(settings, "doc_review_multi_action", multi)
        monkeypatch.setattr(settings, "doc_review_read_cap", cap)
    set_()
    return set_


def test_defaults_are_multi_action_and_read_cap_15():
    fields = type(settings).model_fields
    assert fields["doc_review_multi_action"].default is True and fields["doc_review_read_cap"].default == 15
    assert prompts.DEFAULT_PROMPT_VERSION == "dr-v5"


def test_single_action_mode_keeps_previous_system_prompt(cost):
    assert DocReviewAgent(FakeLlm([]))._system() == prompts.AGENT_SYSTEM


def test_multi_action_runs_several_actions_in_one_call(cost):
    cost(multi=True)
    _, inp = _case("M08")
    keys = _keys(inp)
    llm = FakeLlm([{"thought": "읽고 닫고 끝", "actions": [
        {"action": "read_items", "keys": keys[:2]},
        {"action": "mark_checked", "keys": keys},
        {"action": "finish"}]}])
    result = DocReviewAgent(llm).run(inp)
    assert len(llm.calls) == 1 and result.unchecked == []
    assert [h["action"] for h in result.trace] == ["read_items", "mark_checked", "finish"]
    assert "thought" in result.trace[0] and "thought" not in result.trace[1]
    assert result.usage["calls"] == 1 and result.usage["settings"]["multi_action"] is True


def test_multi_action_finish_rejected_stops_the_rest_of_the_list(cost):
    cost(multi=True)
    _, inp = _case("M08")
    keys = _keys(inp)
    llm = FakeLlm([{"thought": "너무 이른 끝", "actions": [{"action": "finish"}, {"action": "mark_checked", "keys": keys}]},
                   {"thought": "닫고 끝", "actions": [{"action": "mark_checked", "keys": keys}, {"action": "finish"}]}])
    result = DocReviewAgent(llm).run(inp)
    assert len(llm.calls) == 2 and "rejected" in result.trace[0]["result"] and result.unchecked == []


def test_read_cap_limits_and_reports_skipped(cost):
    _, inp = _case("M08")
    keys = _keys(inp)
    for cap, expect in ((6, 6), (15, 15)):
        cost(cap=cap)
        llm = FakeLlm([{"thought": "많이 읽기", "action": "read_items", "keys": keys[:20], "codes": []},
                       {"thought": "닫기", "action": "mark_checked", "keys": keys, "codes": []},
                       {"thought": "끝", "action": "finish", "keys": [], "codes": []}])
        result = DocReviewAgent(llm).run(inp)
        r = result.trace[0]["result"]
        assert len(r["read"]) == expect and r["skipped"] == keys[expect:20]


def test_system_notes_only_when_enabled(cost):
    cost(multi=True, cap=15)
    system = DocReviewAgent(FakeLlm([]))._system()
    if prompts.MULTI_ACTION_NOTE:
        assert "최대 6개" in system and "최대 15개" in system
    v3 = prompts.load_prompts("dr-v3")
    assert v3["AGENT_SYSTEM"] == prompts.load_prompts("dr-v1")["AGENT_SYSTEM"]     # 판단 지침은 dr-v1과 같다
    assert "{n}" in v3["MULTI_ACTION_NOTE"] and "{n}" in v3["READ_CAP_NOTE"]
    assert prompts.load_prompts("dr-v1")["MULTI_ACTION_NOTE"] == ""


def test_usage_records_cached_tokens(cost):
    _, inp = _case("M08")
    llm = FakeLlm([{"thought": "끝", "action": "finish", "keys": [], "codes": []}] * 3)
    result = DocReviewAgent(llm).run(inp)
    assert "cached_input_tokens" in result.usage and result.usage["settings"] == {"multi_action": False, "read_cap": 6}

"""문서 검토 에이전트 프롬프트 버전 관리 (#146)."""
import pytest

from app.agents.doc_review import DocReviewAgent, prompts
from app.llm.fake import FakeLlm
from test_doc_review_agent import _case


@pytest.fixture(autouse=True)
def _single_action(monkeypatch):
    """이 파일의 행동 스크립트는 한 단계 한 행동 형식이다 (기본값은 여러 행동, #148)."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "doc_review_multi_action", False)
    monkeypatch.setattr(settings, "doc_review_read_cap", 6)



def test_default_version_and_listing():
    assert prompts.DEFAULT_PROMPT_VERSION == "dr-v5"
    assert {"dr-v1", "dr-v2", "dr-v3", "dr-v4", "dr-v5"} <= set(prompts.available_prompt_versions())


def test_env_selects_version(monkeypatch):
    monkeypatch.setenv("DOC_REVIEW_PROMPT_VERSION", "dr-v1")
    assert prompts.configured_prompt_version() == "dr-v1"


def test_unknown_version_raises_with_available_list():
    with pytest.raises(ValueError, match="dr-v1"):
        prompts.load_prompts("dr-none")


def test_dr_v1_keeps_agent_rules():
    p = prompts.load_prompts("dr-v1")
    assert p["AGENT_SYSTEM"].startswith("너는 SI 프로젝트 문서 검토자다")
    assert "단계 한도에 도달했다" in p["FINAL_SYSTEM"]


def test_result_records_prompt_version():
    _, inp = _case("V06")
    llm = FakeLlm([{"thought": "끝", "action": "finish", "keys": [], "codes": []}] * 4)
    result = DocReviewAgent(llm).run(inp)
    assert result.usage["prompt_version"] == prompts.PROMPT_VERSION


def test_dr_v5_adds_superseding_rule_without_eval_values():
    """dr-v5 (#155): 효력 있는 변경합의서가 바꾼 값은 불일치가 아니고, 효력 없는 변경합의서는 EFFECT_APPROVAL.
    평가 사례의 실제 값(날짜·금액)을 예시로 쓰지 않는다 — 정답이 프롬프트에 새지 않게."""
    v3, v5 = prompts.load_prompts("dr-v3")["AGENT_SYSTEM"], prompts.load_prompts("dr-v5")["AGENT_SYSTEM"]
    assert "바뀌기 전 값" in v5 and "EFFECT_APPROVAL을 보고한다" in v5 and "바뀌기 전 값" not in v3
    assert not any(v in v5 for v in ("11-23", "11-24", "1,200,000", "CO-02"))
    assert prompts.load_prompts("dr-v5")["MULTI_ACTION_NOTE"] == prompts.load_prompts("dr-v3")["MULTI_ACTION_NOTE"]

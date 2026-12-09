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
    assert prompts.DEFAULT_PROMPT_VERSION == "dr-v3"
    assert {"dr-v1", "dr-v2", "dr-v3"} <= set(prompts.available_prompt_versions())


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

"""Agent 2 프롬프트 버전 관리 (#142)."""

import pytest

from app.agents.agent2 import prompts


def test_default_version_is_a2_v3_and_all_versions_listed():
    assert prompts.DEFAULT_PROMPT_VERSION == "a2-v3"
    assert {"a2-v1", "a2-v2", "a2-v3"} <= set(prompts.available_prompt_versions())


def test_env_selects_version(monkeypatch):
    monkeypatch.setenv("AGENT2_PROMPT_VERSION", "a2-v1")
    assert prompts.configured_prompt_version() == "a2-v1"


def test_unknown_version_raises_with_available_list():
    with pytest.raises(ValueError, match="a2-v1"):
        prompts.load_prompts("a2-none")


def test_agent_prompts_reuse_judge_rules_without_search_sufficiency():
    p = prompts.load_prompts("a2-v1")
    assert "\n검색 충분성\n" in p["JUDGE_SYSTEM"]
    assert "\n검색 충분성\n" not in p["JUDGE_RULES"]
    assert p["AGENT_SYSTEM"].endswith(p["JUDGE_RULES"])
    assert p["FINAL_SYSTEM"].endswith(p["JUDGE_RULES"])
    assert p["AGENT_SYSTEM"].startswith("너는 요청 항목 하나의 계약 범위를 판단하기 위해")
    assert p["FINAL_SYSTEM"].startswith("조사 단계 상한에 도달했다.")


def test_module_constants_match_loaded_version():
    p = prompts.load_prompts(prompts.PROMPT_VERSION)
    assert prompts.PLAN_SYSTEM == p["PLAN_SYSTEM"]
    assert prompts.JUDGE_SYSTEM == p["JUDGE_SYSTEM"]
    assert prompts.AGENT_SYSTEM == p["AGENT_SYSTEM"]
    assert prompts.FINAL_SYSTEM == p["FINAL_SYSTEM"]


def test_v3_adds_approved_change_rule_to_all_judging_prompts():
    p = prompts.load_prompts("a2-v3")
    rule = "작업 진행 단계·완료 여부는 기준선 문서로 알 수 없는 정보"
    assert all(rule in p[k] for k in ("JUDGE_SYSTEM", "AGENT_SYSTEM", "FINAL_SYSTEM"))
    assert rule not in prompts.load_prompts("a2-v1")["JUDGE_SYSTEM"]

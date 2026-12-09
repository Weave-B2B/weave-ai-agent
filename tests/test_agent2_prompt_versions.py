"""Agent 2 프롬프트 버전 관리 (#142)."""

import pytest

from app.agents.agent2 import prompts


def test_default_version_is_a2_v7_and_all_versions_listed():
    assert prompts.DEFAULT_PROMPT_VERSION == "a2-v7"
    assert {"a2-v1", "a2-v2", "a2-v3", "a2-v4", "a2-v5", "a2-v6", "a2-v7"} <= set(prompts.available_prompt_versions())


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


def test_v4_forbids_internal_ids_in_customer_answer():
    rule = "answer는 고객에게 그대로 보인다"
    assert rule in prompts.load_prompts("a2-v4")["AGENT_SYSTEM"]
    assert rule not in prompts.load_prompts("a2-v3")["AGENT_SYSTEM"]


def test_internal_id_detector_for_answer_metric():
    import sys
    sys.argv = ["x"]
    from eval.run_eval import INTERNAL_ID
    assert INTERNAL_ID.search("「FSP-B-001-v1.0」의 F-06")
    assert INTERNAL_ID.search("P-COM-101:BL-2 기준선")
    assert not INTERNAL_ID.search("기능명세서의 '주문 목록 CSV 내보내기' 항목, 계약서 제9조")


def test_hard_set_inputs_are_valid_and_have_no_feature_hints():
    import json
    from pathlib import Path
    from schema.schemas import Agent2Input
    base = Path(__file__).resolve().parents[1] / "eval" / "dataset" / "agent2" / "hard"
    inputs = [json.loads(l) for l in (base / "input.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    golds = [json.loads(l) for l in (base / "gold.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(inputs) == len(golds) == 18
    for inp in inputs:
        parsed = Agent2Input.model_validate(inp)
        assert all(not item.feature_candidates for item in parsed.items)
        for item in parsed.items:
            assert all(inp["message_text"][s.start:s.end] == s.text for s in item.spans)

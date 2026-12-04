"""Exercise the WBS prompt and effort proposal path with offline structured outputs."""

import copy
import json

import pytest
from pydantic import ValidationError

from app.agents.agent3 import agent, prompts
from app.agents.agent3.draft import ProposedWbsLine
from app.agents.agent3.orchestration import Agent3Orchestration, Recalculate
from app.agents.agent3.wbs_evidence import build_wbs_evidence
from app.agents.base import AgentFailure
from app.core.config import settings
from app.llm.fake import FakeLlm
from app.orchestration import run_supervisor
from app.tools.fixture_calculation import FixtureCalcClient, _fixtures
from test_run_supervisor import a3_payload, setup as supervisor_setup
from test_agent3_agent import a3_input
from test_agent3_orchestration import provisional


@pytest.fixture
def wbs_version(monkeypatch):
    for module in (prompts, agent):
        monkeypatch.setattr(module, "PROMPT_VERSION", prompts.WBS_PROMPT_VERSION)
        monkeypatch.setattr(module, "PLAN_SYSTEM", prompts.load_prompt(prompts.WBS_PROMPT_VERSION))

    template = next(value for value in _fixtures().values() if value.get("pricing"))

    def reply(_client, request, _calendar):
        # Offline server response: copy a valid response shape and echo the MD received.
        result = copy.deepcopy(template)
        lines = request["lines"]
        md = sum(line["md"] for line in lines)
        result["pricing"].update(total_md=str(md), total_hours=str(md * 8), lines=[dict(line) for line in lines])
        result["totals"]["md"] = md
        return result

    monkeypatch.setattr(FixtureCalcClient, "_lookup", reply)


@pytest.fixture
def workbook():
    return {
        "source": {"documentVersionId": "workbook-version-1"},
        "data": {
            "calendar": {"start_date": "2026-11-25"},
            "people": [{"name": "담당자", "role": "BE"}],
            "tasks": [{"name": "리뷰 API 사진", "owner": "담당자", "remaining_hours": 11, "predecessors": []}],
            "estimates": [
                {"task": "리뷰 API 사진", "basis": "progress", "progress": 0.5, "remaining_hours": 11, "row": 12},
                {"task": "리뷰 검색", "basis": "done", "progress": 1, "remaining_hours": 0, "row": 13},
                {"task": "알림 처리", "basis": "direct", "remaining_hours": 5, "row": 14},
            ],
        },
    }


def propose(**overrides):
    return {
        "task": "리뷰 API 변경", "role": "BE", "item_numbers": [1], "assumption": "기존 저장소 재사용",
        "low_quarters": 3, "expected_quarters": 5, "high_quarters": 6,
        "low_assumption": "기존 경로 재사용", "high_assumption": "회귀 테스트 추가",
        "rationale": "응답 필드와 테스트만 수정", **overrides,
    }


def payload(*lines):
    return {"estimates": [{"item_numbers": [1], "status": "draft", "lines": list(lines)}]}


def test_loader_selects_env_then_dotenv_and_rejects_unknown_versions(tmp_path, monkeypatch):
    monkeypatch.setattr(prompts, "REPOSITORY_ROOT", tmp_path)
    monkeypatch.delenv("AGENT3_PROMPT_VERSION", raising=False)
    assert prompts.configured_prompt_version() == prompts.LEGACY_PROMPT_VERSION
    (tmp_path / ".env").write_text(f"AGENT3_PROMPT_VERSION={prompts.WBS_PROMPT_VERSION}\n")
    assert "wbs_evidence" in prompts.load_prompt()
    monkeypatch.setenv("AGENT3_PROMPT_VERSION", prompts.LEGACY_PROMPT_VERSION)
    assert "rule_id" in prompts.load_prompt()
    with pytest.raises(ValueError, match="Unknown Agent 3 prompt version"):
        prompts.load_prompt("../agent1/prompts/a1-draft-v4")


def test_wbs_evidence_keeps_provenance_and_limits_each_target(workbook):
    evidence = build_wbs_evidence(workbook, ["리뷰 API 변경", "알림 처리 추가", "환율 조회"])
    assert evidence["document_version_id"] == "workbook-version-1"
    assert evidence["candidates"] == {"1": ["wbs-1", "wbs-2"], "2": ["wbs-3"], "3": []}
    assert evidence["rows"]["wbs-1"]["basis"] == "progress"
    assert evidence["rows"]["wbs-1"]["remaining_hours"] == 11
    assert evidence["rows"]["wbs-2"]["remaining_hours"] is None
    assert evidence["rows"]["wbs-2"]["row"] == 13
    assert evidence["rows"]["wbs-3"]["basis"] == "direct"


def test_model_estimates_quarter_md_without_workbook(a3_input, wbs_version, monkeypatch):
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: None)
    model = FakeLlm([payload(propose())])
    output = agent.LlmAgent3(model).run(a3_input)
    prompt = json.loads(model.calls[0]["user"])
    assert prompt["wbs_evidence"]["status"] == "unavailable"
    assert "test_effort_rules" not in prompt
    assert output.estimates[0].lines[0].md == 1.25
    assert output.estimates[0].lines[0].effort_rule is None
    assert output.estimates[0].totals.md == 1.25
    assert "응답 필드와 테스트만 수정" in output.estimates[0].lines[0].assumption


def test_pricing_receives_new_effort_and_pm_edits_in_quarters(provisional, wbs_version, workbook, monkeypatch):
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: workbook)
    tools = Agent3Orchestration(agent.LlmAgent3(FakeLlm([payload(propose(evidence_refs=["wbs-1"]))])))
    view = tools.estimate_impact(provisional)
    assert view["impact"]["estimates"][0]["lines"][0]["effort_prediction"]["evidence_refs"] == ["wbs-1"]
    assert float(view["impact"]["pricing"]["total_md"]) == 1.25
    monkeypatch.setattr("app.tools.impact_workbook.current_source", lambda *_: workbook["source"])
    newer = tools.recalculate(view["session_id"], Recalculate(
        state_revision=view["state_revision"], edits=[{"work_id": "0:0", "md": 1.75}], reason="PM 검토"))
    assert float(newer["impact"]["pricing"]["total_md"]) == 1.75
    assert newer["impact"]["estimates"][0]["lines"][0]["effort_prediction"]["expected_quarters"] == 5


def test_unknown_wbs_ref_cannot_be_used_for_pricing(a3_input, wbs_version, workbook, monkeypatch):
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: workbook)
    with pytest.raises(AgentFailure, match="WBS row outside its target"):
        agent.LlmAgent3(FakeLlm([payload(propose(evidence_refs=["wbs-3"]))])).run(a3_input)


def test_non_wbs_evidence_ref_triggers_retry_and_recovers(a3_input, wbs_version, workbook, monkeypatch):
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: workbook)
    llm = FakeLlm([
        payload(propose(evidence_refs=["684ee490-8684-4622-a401-13dc994f9761"])),
        payload(propose(evidence_refs=["wbs-1"])),
    ])
    output = agent.LlmAgent3(llm).run(a3_input)
    assert len(llm.calls) == 2
    assert "scope_evidence의 문서 chunk UUID" in llm.calls[1]["user"]
    assert output.estimates[0].lines[0].md == 1.25


@pytest.mark.parametrize("fields", [{"expected_quarters": 5.5}, {"expected_quarters": 7}, {"expected_quarters": "5"}])
def test_invalid_effort_quarters_are_rejected(fields):
    with pytest.raises(ValidationError):
        ProposedWbsLine.model_validate(propose(**fields))


def test_shared_uncertainty_routes_one_question_and_keeps_tentative_pricing(provisional, wbs_version, monkeypatch):
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: None)
    condition = {"slot": "legacy_sort", "question": "기존 정렬 방식도 변경하나요?", "target": "pm"}
    tools = Agent3Orchestration(agent.LlmAgent3(FakeLlm([payload(
        propose(low_quarters=4, expected_quarters=5, high_quarters=7, condition=condition),
        propose(task="회귀 테스트", role="QA", low_quarters=3, expected_quarters=4, high_quarters=6, condition=condition),
    )])))
    view = tools.estimate_impact(provisional)
    gaps = view["impact"]["gaps"]
    assert len(gaps) == 1
    assert gaps[0]["slot"] == "effort_condition_legacy_sort" and gaps[0]["blocking"]
    assert float(view["impact"]["pricing"]["total_md"]) == 2.25
    assert view["phase"] == "WAITING_INPUT" and not view["can_final_review"]


def test_supervisor_keeps_uncertain_wbs_pricing_out_of_final_review(supervisor_setup, wbs_version, monkeypatch):
    state, workers, decisions, writer = supervisor_setup
    monkeypatch.setattr(settings, "supervisor_clarifier_enabled", True)
    monkeypatch.setattr("app.tools.impact_workbook.load_workbook", lambda *_args, **_kwargs: None)
    workers.agent3 = agent.LlmAgent3(FakeLlm([
        payload(propose(high_quarters=12, condition={"slot": "legacy_sort", "question": "기존 정렬 방식도 변경하나요?"})),
    ]))
    runtime = run_supervisor.RunSupervisorRuntime(state, workers, decisions, writer)
    outcome = runtime.run("run-1")
    assert outcome["status"] == "waiting_input"
    run = outcome["run"]
    assert run.review_bundle is None
    assert len(run.coordination.questions) == 1
    result = state.get_result("run-1", run.state.agents["agent3"].current_result_id).result_payload
    assert result["source"]["effort_prompt_version"] == prompts.WBS_PROMPT_VERSION
    assert result["pricing"] and not result["documents"]

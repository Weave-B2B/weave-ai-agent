"""활동별 시간 산정(a3-wbs-v4): 합산·근거 확인·중복 점검·고객 문서 분리."""
import json

import pytest

from activity_payload import activity, payload, propose
from app.agents.agent3 import agent
from app.agents.agent3.activity_effort import BREAKDOWN_MARK, MIN_OUTPUT_TOKENS, activity_evidence, customer_assumption
from app.agents.agent3.contracts import ProvisionalLine
from app.agents.agent3.draft import ActivityEffortPrediction
from app.agents.agent3.orchestration import Agent3Orchestration
from app.integrations.work_activity.models import JiraIssue, PullRequest, WorkActivitySnapshot
from app.llm.fake import FakeLlm
from test_agent3_agent import a3_input  # noqa: F401
from test_agent3_graded_rates import graded_card  # noqa: F401
from test_agent3_orchestration import provisional  # noqa: F401


@pytest.fixture(autouse=True)
def priced(graded_card, monkeypatch):  # noqa: F811
    def price(lines, rate_card_id, **_kwargs):
        md = sum(line["md"] for line in lines)
        return {"md": md, "md_by_role": {"BE": md}, "price": 1000, "cost": 500, "margin": 0.5, "rate_card_id": rate_card_id}
    monkeypatch.setattr("app.agents.agent3.guards.calc_cost", price)
    return graded_card


def line(**fields):
    return propose(grade="MID", **fields)


def run(inp, *responses):
    model = FakeLlm(list(responses))
    return agent.LlmAgent3(model).run(inp), model


def snapshot():
    issue = lambda key, **f: JiraIssue(key=key, title="추천 조건 변경", **{"status": "완료", "status_category": "done", **f})
    pull = lambda number, **f: PullRequest(repo="org/app", number=number, title="추천", **{"state": "merged", "changed_files": ["a.py"], **f})
    return WorkActivitySnapshot.build(fetched_at="2026-12-12T00:00:00", issues=[
        issue("TP-1", time_spent_hours=7), issue("TP-2"),
        issue("TP-3", status="진행 중", status_category="in_progress", time_spent_hours=3),
        issue("TP-4", status="취소", time_spent_hours=5),
    ], pull_requests=[pull(1), pull(2, state="closed"), pull(3, changed_files=[])])


@pytest.mark.parametrize("hours,md", [([10], 1.25), ([0.5], 0.25), ([2, 2.5, 3], 1.0), ([3], 0.5), ([16, 16, 8], 5.0)])
def test_activity_hours_are_summed_then_converted_once(a3_input, hours, md):  # noqa: F811
    rows = [activity(name=f"활동 {n}", low_hours=h, base_hours=h, high_hours=h) for n, h in enumerate(hours)]
    output, model = run(a3_input, payload(line(activities=rows)))
    assert output.estimates[0].lines[0].md == md
    assert len(model.calls) == 1


def test_hours_per_md_comes_from_the_rate_card(a3_input, priced):  # noqa: F811
    priced["hours_per_md"] = "4"
    output, _ = run(a3_input, payload(line(activities=[activity(low_hours=4, base_hours=4, high_hours=4)])))
    assert output.estimates[0].lines[0].md == 1


def test_only_recorded_hours_of_done_work_and_real_changes_become_evidence():
    evidence = activity_evidence(snapshot())
    assert [(r["id"], r["spent_hours"]) for r in evidence["actual_records"]] == [("jira-TP-1", 7)]
    assert [r["id"] for r in evidence["code_evidence"]] == ["pr-org/app#1"]
    assert activity_evidence(None) == {"actual_records": [], "code_evidence": []}


def test_evidence_reaches_the_prompt_and_basis_is_decided_by_server(provisional, monkeypatch):  # noqa: F811
    provisional.work_activity = snapshot()
    output, model = run(provisional, payload(line(activities=[
        activity(evidence_refs=["jira-TP-1"]), activity(name="화면 확인", evidence_refs=["pr-org/app#1"]), activity(name="문서")])))
    sent = json.loads(model.calls[0]["user"])
    assert sent["actual_records"][0]["id"] == "jira-TP-1" and sent["available_roles"] == ["BE"]
    result = output.estimates[0].lines[0]
    assert "실적: " in result.assumption and "코드: " in result.assumption and "가정: " in result.assumption
    assert result.effort_prediction.activities[0].evidence_refs == ["jira-TP-1"]
    restored = ProvisionalLine.model_validate(json.loads(result.model_dump_json()))
    assert isinstance(restored.effort_prediction, ActivityEffortPrediction) and restored == result


def test_unknown_evidence_is_retried_then_dropped_to_assumption(a3_input):  # noqa: F811
    bad = payload(line(activities=[activity(evidence_refs=["jira-NOPE-1"])]))
    output, model = run(a3_input, bad, bad)
    assert len(model.calls) == 2 and "제공되지 않은 근거 id" in model.calls[1]["user"]
    assert output.meta.debug["dropped_evidence_refs"] == ["jira-NOPE-1"]
    assert "jira-NOPE-1" not in output.estimates[0].lines[0].assumption and "가정: " in output.estimates[0].lines[0].assumption


def test_oversized_activity_is_split_on_retry(a3_input):  # noqa: F811
    split = [activity(name=n, low_hours=8, base_hours=10, high_hours=12) for n in ("저장 구조", "승인 API")]
    output, model = run(a3_input, payload(line(activities=[activity(low_hours=10, base_hours=20, high_hours=30)])),
                        payload(line(activities=split)))
    assert "16시간을 넘습니다" in model.calls[1]["user"]
    assert output.estimates[0].lines[0].md == 2.5


def test_duplicate_activity_is_retried_and_left_to_pm_if_it_remains(a3_input):  # noqa: F811
    twice = payload(line(), line(task="다른 작업", activities=[activity(name="응답 필드  수정")]))
    output, model = run(a3_input, twice, twice)
    assert "두 번 잡혔습니다" in model.calls[1]["user"]
    question = next(q for q in output.questions if q.field == "duplicate_effort_1")
    assert question.target == "pm" and not question.blocking
    fixed, _ = run(a3_input, twice, payload(line(overlaps_removed=["다른 작업의 필드 수정 10h"])))
    assert not fixed.questions and "중복 제외: 다른 작업의 필드 수정 10h" in fixed.estimates[0].lines[0].assumption


def test_zero_hours_needs_completed_work(a3_input):  # noqa: F811
    with pytest.raises(Exception, match="completed work evidence"):
        run(a3_input, payload(line(activities=[activity(low_hours=0, base_hours=0, high_hours=0)])))


def test_output_limit_is_raised_only_for_this_call(a3_input, monkeypatch):  # noqa: F811
    model, limits = FakeLlm([payload(line())]), []
    original = model._call
    monkeypatch.setattr(model, "_call", lambda **kw: limits.append(kw["max_tokens"]) or original(**kw))
    agent.LlmAgent3(model).run(a3_input)
    assert limits == [MIN_OUTPUT_TOKENS] and model.max_tokens == 4096


def test_breakdown_is_for_pm_and_not_for_customer_documents(provisional):  # noqa: F811
    view = {"input": provisional, "deferred": []}
    output, _ = run(provisional, payload(line()))
    text = output.estimates[0].lines[0].assumption
    assert BREAKDOWN_MARK in text and "PM 검토 필요" in text and "10h(6~12h)" in text
    assert customer_assumption(text) == "기존 추천 API를 재사용 · 산정 근거: 응답 필드와 테스트만 수정"
    facts = Agent3Orchestration._facts({**view, "impact": output})
    assert BREAKDOWN_MARK not in facts and "기존 추천 API를 재사용" in facts


def _two_target_provisional(provisional):
    two = provisional.model_copy(deep=True)
    second = two.items[0].model_copy(update={"item_id": f"{two.context.case_id}-ITEM2", "text": "PR 생성 기능 추가"})
    two.items = [two.items[0], second]
    two.target_item_ids = [two.items[0].item_id, second.item_id]
    two.a2_result = two.a2_result.model_copy(update={"assessments": [
        two.a2_result.assessments[0],
        two.a2_result.assessments[0].model_copy(update={"item_id": second.item_id}),
    ]})
    return two


def test_shared_works_single_definition_expands_and_merges_without_conflict(provisional):  # noqa: F811
    two = _two_target_provisional(provisional)
    body = {
        "estimates": [
            {"item_numbers": [1], "status": "draft", "reason": "r1", "lines": [], "shared_work_keys": ["gh-auth"]},
            {"item_numbers": [2], "status": "draft", "reason": "r2", "lines": [], "shared_work_keys": ["gh-auth"]},
        ],
        "shared_works": [{**{k: v for k, v in line().items() if k != "item_numbers"}, "key": "gh-auth"}],
        "questions": [], "needs": [], "roles_not_needed": [],
    }
    output, model = run(two, body)
    assert len(model.calls) == 1
    assert len(output.estimates[0].lines) == 1
    assert output.estimates[0].lines[0].shared_work_key == "gh-auth"


def test_inline_shared_work_whitespace_difference_normalizes_without_retry(provisional):  # noqa: F811
    two = _two_target_provisional(provisional)
    line1 = line(item_numbers=[1], shared_work_key="gh-auth", task="공통 인증   구현", assumption="기존  저장소 재사용")
    line2 = line(item_numbers=[2], shared_work_key="gh-auth", task="공통 인증 구현", assumption="기존 저장소\n재사용")
    body = {
        "estimates": [
            {"item_numbers": [1], "status": "draft", "reason": "r1", "lines": [line1]},
            {"item_numbers": [2], "status": "draft", "reason": "r2", "lines": [line2]},
        ],
        "questions": [], "needs": [], "roles_not_needed": [],
    }
    output, model = run(two, body)
    assert len(model.calls) == 1
    assert len(output.estimates[0].lines) == 1


def test_shared_work_conflict_retries_with_diff_and_recovers(provisional):  # noqa: F811
    two = _two_target_provisional(provisional)
    bad = {
        "estimates": [
            {"item_numbers": [1], "status": "draft", "reason": "r1",
             "lines": [line(item_numbers=[1], shared_work_key="gh-auth", activities=[activity(base_hours=8)])]},
            {"item_numbers": [2], "status": "draft", "reason": "r2",
             "lines": [line(item_numbers=[2], shared_work_key="gh-auth", activities=[activity(base_hours=12)])]},
        ],
        "questions": [], "needs": [], "roles_not_needed": [],
    }
    good = {
        "estimates": [
            {"item_numbers": [1], "status": "draft", "reason": "r1", "lines": [], "shared_work_keys": ["gh-auth"]},
            {"item_numbers": [2], "status": "draft", "reason": "r2", "lines": [], "shared_work_keys": ["gh-auth"]},
        ],
        "shared_works": [{**{k: v for k, v in line().items() if k != "item_numbers"}, "key": "gh-auth"}],
        "questions": [], "needs": [], "roles_not_needed": [],
    }
    output, model = run(two, bad, bad, good)
    assert len(model.calls) == 3
    assert "shared_work_key='gh-auth'" in model.calls[1]["user"] and "effort" in model.calls[1]["user"]
    assert output.estimates[0].lines[0].shared_work_key == "gh-auth"


def test_shared_work_conflict_exhausted_emits_diagnostic_code_and_structural_errors(provisional):  # noqa: F811
    from app.agents.base import AgentFailure
    from app.orchestration.failure_diagnostics import failure_diagnostic
    two = _two_target_provisional(provisional)
    bad = {
        "estimates": [
            {"item_numbers": [1], "status": "draft", "reason": "r1",
             "lines": [line(item_numbers=[1], shared_work_key="gh-auth", assumption="고객 비밀 원문 가정 A")]},
            {"item_numbers": [2], "status": "draft", "reason": "r2",
             "lines": [line(item_numbers=[2], shared_work_key="gh-auth", assumption="다른 가정 B")]},
        ],
        "questions": [], "needs": [], "roles_not_needed": [],
    }
    with pytest.raises(AgentFailure) as exc_info:
        run(two, bad, bad, bad, bad)
    err = exc_info.value
    assert getattr(err, "diagnostic_code", None) == "SHARED_WORK_CONFLICT"
    diag = failure_diagnostic(err)
    assert diag["messagePolicy"] == "STRUCTURAL_ONLY"
    assert {"type": "shared_work_conflict", "location": ["shared_works", "[key]", "assumption"]} in diag["validationErrors"]
    assert "고객 비밀 원문" not in str(diag) and "gh-auth" not in str(diag["validationErrors"])

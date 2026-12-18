"""Customer email prose: retry once with the rejection reason, then fall back to the safe template."""
import copy
import json

import pytest

from test_agent3_agent import a3_input, a3_payload  # noqa: F401
from test_agent3_orchestration import documents, provisional  # noqa: F401
from app.agents.agent3.agent import LlmAgent3
from app.agents.agent3.orchestration import Agent3Orchestration
from app.agents.agent3.workflow import FAKE_EMAIL, FACTS_MARKER, narrative_violation
from app.agents.base import AgentFailure
from app.llm.fake import FakeLlm
from schema.schemas import AgentError

BAD = {"narrative": f"안녕하세요.\n\n{FACTS_MARKER}\n\n일정은 확정되었습니다. 감사합니다."}
GOOD = {"narrative": f"안녕하세요.\n\n{FACTS_MARKER}\n\n검토 후 회신 부탁드립니다. 감사합니다."}


def _tools(a3_payload, draft):
    tools = Agent3Orchestration(LlmAgent3(FakeLlm([copy.deepcopy(a3_payload) for _ in range(5)])), draft_llm=FakeLlm(draft))
    tools.narrative_retry_delay = 0
    return tools


def _failure(code="MODEL_TIMEOUT", retryable=True):
    return AgentFailure(AgentError(code=code, message="request timed out", retryable=retryable))


def test_rejected_prose_is_retried_once_with_the_reason(a3_payload, provisional):
    tools = _tools(a3_payload, [BAD, GOOD])
    view = documents(tools, tools.estimate_impact(provisional))
    assert "검토 후 회신 부탁드립니다" in view["documents"]["email"]["body"]
    assert view["documents"]["email"]["model"] != "server-template"
    calls = tools.draft_llm.calls
    assert len(calls) == 2 and "확정" in json.loads(calls[1]["user"])["previous_rejection"]


def test_repeated_rejection_falls_back_to_safe_template(a3_payload, provisional):
    tools = _tools(a3_payload, [BAD, BAD])
    view = documents(tools, tools.estimate_impact(provisional))
    email = view["documents"]["email"]
    assert email["model"] == "server-template"
    assert email["body"].startswith(FAKE_EMAIL["narrative"].split(FACTS_MARKER)[0])
    assert FACTS_MARKER not in email["body"] and "5,150,000원" in email["body"]


@pytest.mark.parametrize("text", [
    "추가 작업은 아직 확정되지 않았습니다.", "협의 전에는 일정이 확정된 것은 아닙니다.",
    "현재는 미확정 상태입니다.", "결과를 보장하지 않습니다."])
def test_negated_commitment_wording_is_allowed(text):
    assert narrative_violation(f"안녕하세요.\n\n{FACTS_MARKER}\n\n{text}") is None


@pytest.mark.parametrize("text", [
    "일정이 확정되었습니다.", "품질을 보장합니다.", "합의되었습니다.", "비용은 3원입니다.", "원가 기준입니다."])
def test_commitments_and_numbers_are_still_rejected(text):
    assert narrative_violation(f"안녕하세요.\n\n{FACTS_MARKER}\n\n{text}")


def test_fallback_template_itself_passes_the_check():
    assert narrative_violation(FAKE_EMAIL["narrative"]) is None


def test_timeout_is_retried_once_then_uses_model_prose(a3_payload, provisional):
    """#208: 문안 호출 시간 초과로 Run 전체가 실패하지 않는다."""
    tools = _tools(a3_payload, [_failure(), GOOD])
    email = documents(tools, tools.estimate_impact(provisional))["documents"]["email"]
    assert "검토 후 회신 부탁드립니다" in email["body"] and email["model"] != "server-template"


def test_repeated_timeout_falls_back_to_safe_template(a3_payload, provisional):
    tools = _tools(a3_payload, [_failure(), _failure()])
    email = documents(tools, tools.estimate_impact(provisional))["documents"]["email"]
    assert email["model"] == "server-template" and "5,150,000원" in email["body"]


def test_non_retryable_failure_still_fails(a3_payload, provisional):
    tools = _tools(a3_payload, [_failure("INTERNAL_ERROR", retryable=False)])
    with pytest.raises(AgentFailure):
        documents(tools, tools.estimate_impact(provisional))

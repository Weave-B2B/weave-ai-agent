"""#128: 모델 호출 실패 원인과 스키마 재시도 안내."""
import pytest
from botocore.exceptions import ClientError
from pydantic import BaseModel, model_validator

from app.agents.base import AgentFailure
from app.llm.attempts import account_attempts
from app.orchestration.run_state import InvalidStateTransition, RunCancelled, StateRevisionConflict
from app.llm.base import RawResponse, StructuredLlm


class Rule(BaseModel):
    n: int

    @model_validator(mode="after")
    def positive(self):
        if self.n <= 0:
            raise ValueError("n must be positive")
        return self


class Scripted(StructuredLlm):
    def __init__(self, outputs):
        super().__init__(provider="fake", model_id="fake", max_tokens=100, temperature=0)
        self.outputs, self.users = list(outputs), []

    def _call(self, *, system, user, schema, tool_name, max_tokens, temperature):
        self.users.append(user)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return RawResponse(payload=out)


def test_schema_retry_tells_the_broken_rule_without_input_values():
    llm = Scripted([{"n": -7}, {"n": 3}])
    assert llm.complete_structured(system="s", user="u", schema=Rule).parsed.n == 3
    assert "n must be positive" in llm.users[1] and "-7" not in llm.users[1]


def test_provider_error_detail_is_not_logged_or_exposed(caplog):
    error = ClientError({"Error": {"Code": "ModelErrorException", "Message": "Model produced invalid sequence"},
                         "ResponseMetadata": {"HTTPStatusCode": 424}}, "Converse")
    with caplog.at_level("WARNING", logger="app.llm.base"), pytest.raises(AgentFailure) as raised:
        Scripted([error]).complete_structured(system="s", user="u", schema=Rule)
    assert "invalid sequence" not in raised.value.error.message
    record = next(r for r in caplog.records if "모델 호출 실패" in r.getMessage())
    assert "ClientError" in record.getMessage() and not record.exc_info
    assert "invalid sequence" not in caplog.text



def _tool_format_error(message="Model produced invalid sequence as part of ToolUse. Please refer to the guide."):
    return ClientError({"Error": {"Code": "ModelErrorException", "Message": message},
                        "ResponseMetadata": {"HTTPStatusCode": 424}}, "Converse")


def test_broken_tool_use_output_is_retried_once_with_a_format_hint():
    """#130: Bedrock이 깨진 도구 호출 출력을 거절하면 스키마 오류처럼 한 번 더 시도한다."""
    llm = Scripted([_tool_format_error(), {"n": 2}])
    assert llm.complete_structured(system="s", user="u", schema=Rule, tool_name="submit_items").parsed.n == 2
    assert len(llm.users) == 2 and "submit_items" in llm.users[1] and "도구 호출 형식" in llm.users[1]


def test_broken_tool_use_output_twice_still_fails():
    with pytest.raises(AgentFailure):
        Scripted([_tool_format_error(), _tool_format_error()]).complete_structured(system="s", user="u", schema=Rule)


def test_other_model_errors_are_not_retried():
    llm = Scripted([_tool_format_error("Model returned an error"), {"n": 2}])
    with pytest.raises(AgentFailure):
        llm.complete_structured(system="s", user="u", schema=Rule)
    assert len(llm.users) == 1


@pytest.mark.parametrize("error", [
    InvalidStateTransition("모델 호출 한도에 도달했습니다(구간 40회 / 요청 80회).", run_id="run-1"),
    StateRevisionConflict("stale", run_id="run-1", expected_revision=1, actual_revision=2),
    RunCancelled("deleted", run_id="run-1"),
])
def test_reservation_errors_are_not_reported_as_model_failures(error, caplog):
    """#133: 호출 예약 단계 오류는 모델 실패(AgentFailure)로 바꾸지 않고 그대로 올린다."""
    def reserve():
        raise error
    llm = Scripted([{"n": 1}])
    with caplog.at_level("WARNING", logger="app.llm.base"), account_attempts(reserve), pytest.raises(type(error)):
        llm.complete_structured(system="s", user="u", schema=Rule)
    assert llm.users == [] and not any("모델 호출 실패" in r.getMessage() for r in caplog.records)

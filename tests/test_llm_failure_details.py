"""#128: 모델 호출 실패 원인과 스키마 재시도 안내."""
import pytest
from botocore.exceptions import ClientError
from pydantic import BaseModel, model_validator

from app.agents.base import AgentFailure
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


def test_provider_error_detail_is_logged_but_not_exposed(caplog):
    error = ClientError({"Error": {"Code": "ModelErrorException", "Message": "Model produced invalid sequence"},
                         "ResponseMetadata": {"HTTPStatusCode": 424}}, "Converse")
    with caplog.at_level("WARNING", logger="app.llm.base"), pytest.raises(AgentFailure) as raised:
        Scripted([error]).complete_structured(system="s", user="u", schema=Rule)
    assert "invalid sequence" not in raised.value.error.message
    record = next(r for r in caplog.records if "모델 호출 실패" in r.getMessage())
    assert "ModelErrorException: Model produced invalid sequence" in record.getMessage() and record.exc_info


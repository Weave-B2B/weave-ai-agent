import json

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from app.orchestration.failure_diagnostics import failure_diagnostic
from app.orchestration.coordinated_execution import CoordinatedAgentRunner
from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient


def test_never_serializes_secrets_documents_locals_or_exception_body():
    secret = "sk-private-test-key"
    document = "PRIVATE_CUSTOMER_CONTRACT"
    try:
        try:
            raise ValueError(f"{secret} {document} https://user:password@example.invalid/?token=abc")
        except ValueError as cause:
            raise RuntimeError(document) from cause
    except RuntimeError as error:
        result = failure_diagnostic(error)
    raw = json.dumps(result)
    assert all(value not in raw for value in (secret, document, "password", "token=abc"))
    assert result["exceptionChain"] == ["RuntimeError", "ValueError"]
    assert result["rootCauseType"] == "ValueError"
    assert result["frames"][-1]["function"] == "test_never_serializes_secrets_documents_locals_or_exception_body"
    assert all(not f["file"].startswith("/") for f in result["frames"])


def test_validation_errors_keep_codes_without_inputs_or_dynamic_customer_keys():
    class Output(BaseModel):
        lines: dict[str, int]
    try:
        Output(lines={"CustomerSecret123": "private contract"})
    except ValidationError as error:
        result = failure_diagnostic(error)
    assert result["validationErrors"] == [{"type": "int_parsing", "location": ["lines", "[field]"]}]
    assert "private contract" not in json.dumps(result)
    assert "CustomerSecret123" not in json.dumps(result)


def test_http_error_preserves_status_not_response_body():
    error = httpx.HTTPStatusError("Bearer private", request=httpx.Request("GET", "https://private.invalid"),
                                  response=httpx.Response(429, text="private body"))
    # httpx HTTPStatusError exposes the status on response, not directly.
    result = failure_diagnostic(error)
    assert "private" not in json.dumps(result)
    assert result["httpStatus"] == 429


def test_failure_is_persisted_and_capture_failure_keeps_original_error(monkeypatch):
    client = FakeCoordinatedRunStateClient()
    client.create_run("run")
    def fail():
        raise ValueError("secret-input")
    runner = CoordinatedAgentRunner(client)
    with pytest.raises(ValueError):
        runner.execute("run", "agent1", fail)
    result_id = next(e["result_id"] for e in client.history("run") if e["event"] == "result_committed")
    error = client.get_result("run", result_id).result_payload["error"]
    assert error["diagnostic"]["rootCauseType"] == "ValueError"
    assert "secret-input" not in json.dumps(error)
    client.create_run("other")
    def broken_capture(error):
        raise RuntimeError("diagnostic failure")
    monkeypatch.setattr("app.orchestration.coordinated_execution.failure_diagnostic", broken_capture)
    with pytest.raises(ValueError, match="secret-input"):
        runner.execute("other", "agent1", fail)
    assert client.get_state("other").agents["agent1"].status == "FAILED"

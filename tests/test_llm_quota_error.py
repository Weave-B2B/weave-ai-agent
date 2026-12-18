"""429를 크레딧 소진과 순간 한도 초과로 구분한다."""
import httpx
import pytest

from app.llm.base import _agent_failure


def _429(body):
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    response = httpx.Response(429, json=body, request=request) if body is not None else httpx.Response(429, text="busy", request=request)
    return httpx.HTTPStatusError("Client error '429 Too Many Requests'", request=request, response=response)


def test_insufficient_quota_is_not_retryable(caplog):
    failure = _agent_failure(_429({"error": {"code": "insufficient_quota", "type": "insufficient_quota"}}))
    assert failure.error.code == "MODEL_QUOTA_EXCEEDED" and failure.error.retryable is False
    assert "insufficient_quota" in caplog.text  # 로그에서 원인을 바로 구분한다


@pytest.mark.parametrize("body", [{"error": {"code": "rate_limit_exceeded"}}, None, {"unexpected": 1}])
def test_other_429_stays_retryable_timeout(body):
    failure = _agent_failure(_429(body))
    assert failure.error.code == "MODEL_TIMEOUT" and failure.error.retryable is True

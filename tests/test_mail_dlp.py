import json
import logging
import ssl
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import internal_mail_routes as route
from app.core.config import settings
from app.integrations import mail_ner
from app.llm import mail_responses as delivery

PROJECT = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"


@pytest.fixture
def boundary(monkeypatch):
    calls, detections = [], []
    for key, value in {
        "backend_internal_token": "synthetic-token",
        "dlp_enabled": True,
        "llm_provider": "openai",
        "mail_intent_model": delivery.MODEL,
        "llm_api_key": "synthetic-key",
        "dlp_mail_projects": PROJECT,
        "dlp_private_terms": json.dumps({PROJECT: ["테스트사전", "테스트사전코드"]}),
    }.items():
        monkeypatch.setattr(settings, key, value)

    def detect(value, **kwargs):
        detections.append(value)
        offset = value.find("홍길동")
        return [(offset, offset + 3, "PERSON")] if offset >= 0 else []

    monkeypatch.setattr(delivery, "detect", detect)
    original = delivery.classify_protected

    def send(request):
        calls.append(json.loads(request.content))
        output = {"intent": "CHANGE_REQUEST", "confidence": 0.95, "reason": "기능 추가"}
        if len(calls) == 1 and calls[-1]["input"].startswith('{"subject": "retry"'):
            output = {"invalid": True}
        return httpx.Response(200, json={"status": "completed", "output": [
            {"content": [{"type": "output_text", "text": json.dumps(output)}]}
        ]})

    monkeypatch.setattr(route, "classify_protected",
                        lambda inp, cfg: original(inp, cfg, transport=httpx.MockTransport(send)))
    app = FastAPI()
    app.include_router(route.router)
    return TestClient(app), calls, detections


def post(client, **fields):
    return client.post("/internal/v1/mail-intents", json={"body": "기능 추가", **fields},
                       headers={"X-Internal-Token": "synthetic-token"})


def test_wire_payload(boundary, caplog):
    client, calls, ner = boundary
    with caplog.at_level(logging.DEBUG):
        response = post(client, projectId=PROJECT, subject="테스트사전코드",
                        body="😀홍길동\r\n다운로드 추가 test@example.test 010-0000-0000",
                        sender="SENDER_MARKER", threadSummary="THREAD_MARKER")
    assert response.json()["reviewRequired"] is False
    assert response.json()["maskingStatus"] == "MASKED"
    assert len(calls) == 1 and calls[0]["store"] is False
    assert json.loads(calls[0]["input"]) == {
        "subject": "[PRIVATE]", "body": "😀[PERSON]\n다운로드 추가 [EMAIL] [PHONE]",
    }
    for marker in ("홍길동", "SENDER_MARKER", "THREAD_MARKER", PROJECT, "테스트사전코드"):
        assert marker not in str(calls) and marker not in caplog.text
    assert all("SENDER_MARKER" not in value and "THREAD_MARKER" not in value for value in ner)


@pytest.mark.parametrize("project", [None, "wrong", OTHER])
def test_policy_rejects_before_detection(boundary, project):
    client, calls, ner = boundary
    assert post(client, projectId=project).json()["reviewRequired"]
    assert calls == ner == []


@pytest.mark.parametrize("body", ["대외비 내용", "password: synthetic", "계약금액: 100원",
                                  "기능 추가\n> 인용", "가" * 6001])
def test_risk_holds(boundary, body):
    client, calls, ner = boundary
    assert post(client, projectId=PROJECT, body=body).json()["reviewRequired"]
    assert calls == ner == []


def test_retry_uses_same_mask(boundary):
    client, calls, _ = boundary
    assert post(client, projectId=PROJECT, subject="retry", body="홍길동에게 기능 추가").status_code == 200
    assert len(calls) == 2
    assert calls[1]["input"] == calls[0]["input"] + delivery.RETRY
    assert "홍길동" not in str(calls)


def test_bad_input_does_not_echo(boundary):
    client, calls, ner = boundary
    response = post(client, projectId=PROJECT, body={"raw": "WIRE_MARKER"})
    assert response.status_code == 422 and "WIRE_MARKER" not in response.text
    assert calls == ner == []


def test_tls_failure_blocks(boundary, monkeypatch):
    client, calls, _ = boundary
    monkeypatch.setattr(delivery, "detect", mail_ner.detect)

    def fail(*args, **kwargs):
        raise ssl.SSLError("WIRE_MARKER")

    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", fail)
    response = post(client, projectId=PROJECT)
    assert response.json()["reason"] == "NER_UNAVAILABLE"
    assert "WIRE_MARKER" not in response.text and calls == []


@pytest.mark.parametrize("override", [{"id": "wrong"}, {"revision": "wrong"},
    {"spans": [[-1, 1, "PERSON"]]}, {"spans": [[0, 2, "PERSON"], [1, 2, "PERSON"]]},
    {"spans": [[0, 6, "PERSON"]]}, {"spans": [[0, 1, "UNKNOWN"]]}])
def test_ner_rejects_invalid_response(override):
    data = {"id": "nonce", "revision": mail_ner.REV, "spans": []} | override
    with pytest.raises(ValueError):
        mail_ner.validate(json.dumps(data).encode(), "nonce", "테스트")


def test_mutated_wire_is_blocked(boundary, monkeypatch):
    client, calls, _ = boundary
    original = httpx.Client.post

    def mutated(self, url, *args, **kwargs):
        if url == delivery.URL:
            kwargs["json"]["input"] = "UNAPPROVED"
        return original(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "post", mutated)
    assert post(client, projectId=PROJECT).json()["reason"] == "DISPATCH_DENIED"
    assert calls == []


def test_concurrent_projects(boundary, monkeypatch):
    client, calls, _ = boundary
    monkeypatch.setattr(settings, "dlp_mail_projects", f"{PROJECT},{OTHER}")
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PROJECT: ["테스트사전코드"], OTHER: []}))
    with ThreadPoolExecutor() as workers:
        results = list(workers.map(lambda pid: post(client, projectId=pid, subject="테스트사전코드"),
                                   (PROJECT, OTHER)))
    assert all(not result.json()["reviewRequired"] for result in results)
    assert {json.loads(call["input"])["subject"] for call in calls} == {"[PRIVATE]", "테스트사전코드"}


def test_missing_dictionary(boundary, monkeypatch):
    client, calls, ner = boundary
    monkeypatch.setattr(settings, "dlp_private_terms", "{}")
    assert post(client, projectId=PROJECT).json()["reviewRequired"]
    assert calls == ner == []


def test_wrong_destination(boundary, monkeypatch):
    client, calls, _ = boundary
    monkeypatch.setattr(delivery, "URL", "https://example.test/v1/responses")
    assert post(client, projectId=PROJECT).json()["reason"] == "DISPATCH_DENIED"
    assert calls == []


@pytest.mark.parametrize("failure", [TimeoutError("WIRE_MARKER"), OSError("WIRE_MARKER")])
def test_ner_connection_failure(boundary, monkeypatch, caplog, failure):
    client, calls, _ = boundary
    monkeypatch.setattr(delivery, "detect", mail_ner.detect)
    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", lambda *a, **kw: None)
    monkeypatch.setattr(ssl.SSLContext, "load_cert_chain", lambda *a, **kw: None)

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(mail_ner.http.client, "HTTPSConnection", fail)
    response = post(client, projectId=PROJECT)
    assert response.json()["reason"] == "NER_UNAVAILABLE"
    assert calls == [] and "WIRE_MARKER" not in response.text + caplog.text

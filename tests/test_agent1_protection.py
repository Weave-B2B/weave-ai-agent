import json
import re
from pathlib import Path
from uuid import UUID

import pytest

from app.agents.agent1 import protection
from app.agents.agent1.agent import LlmAgent1, check_spans
from app.agents.base import AgentFailure
from app.api import agent1_routes, internal_analysis_routes
from app.core.config import settings
from app.integrations.mail_ner import NerUnavailable
from app.llm.fake import FakeLlm
from schema.schemas import Agent1Input

PROJECT = "00000000-0000-4000-8000-000000000078"
STAMP = "2026-12-17T09:00:00+09:00"
CASES = json.loads((Path(__file__).parent / "fixtures/zipper_span_cases.json").read_text())


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "dlp_agent1_enabled", True)
    monkeypatch.setattr(settings, "dlp_agent1_projects", PROJECT)
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PROJECT: ["비밀표식"]}))
    monkeypatch.setattr(protection, "detect", lambda text, **kw: [
        (*m.span(), "PERSON") for m in re.finditer("홍길동", text)])


def request_data(text, **fields):
    return Agent1Input(context={"project_id": PROJECT, "case_id": "CR-78"},
                       sender_role="고객", received_at=STAMP, message_text=text, **fields)


def draft(quote):
    return {"items": [{"item_type": "function", "intent": "change_request",
                       "text": "검색 기능 수정", "quotes": [quote]}],
            "questions": [{"item_numbers": [1], "text": "적용 범위는?", "reason": "범위 확인",
                           "target": "pm", "quote": quote}]}


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case"])
def test_evidence(case, monkeypatch):
    inp = request_data(case["original"])
    monkeypatch.setattr(protection, "detect", lambda text, **kw:
                        case["nerSpans"] if text == case["normalized"] else [])
    llm = FakeLlm([draft(case["modelQuote"])])
    out = LlmAgent1(llm).run(inp)
    assert case["masked"] in llm.calls[0]["user"]
    assert check_spans(inp, out) == []
    item = out.items[0]
    if case["ambiguous"]:
        assert item.inferred and not item.spans and not out.questions[0].basis_refs
    else:
        start, end = case["expectedOriginalRange"]
        assert [(s.start, s.end) for s in item.spans] == [(start, end)]
        assert out.questions[0].basis_refs == [f"message_text[{start}:{end}]"]


def test_worker_retry_and_context(monkeypatch, caplog):
    inp = request_data("홍길동 검색 추가\r\n감사합니다.\r\n홍길동 드림",
        subject="비밀표식", pm_notes=[{"비밀표식": ["test@example.test"]}],
        answers=[dict(answer_id="a", question_id="비밀표식", text="네", answered_by="pm", answered_at=STAMP)],
        thread_context=[dict(message_id="m", received_at=STAMP, sender_role="홍길동", text="010-0000-0000")],
        existing_items=[dict(item_id="i", item_type="function", text="비밀표식 기능")])
    original = inp.model_dump()
    llm = FakeLlm([{}, draft("[PERSON] 검색 추가")])
    monkeypatch.setattr(agent1_routes, "get_agent1", lambda: LlmAgent1(llm))
    reports = []
    monkeypatch.setattr(internal_analysis_routes, "_report", lambda *args: reports.append(args))
    internal_analysis_routes.run_decomposition(UUID(PROJECT), inp)
    assert len(llm.calls) == 2
    for call in llm.calls:
        assert "[PHONE]" in call["user"] and "[EMAIL]" in call["user"]
        assert "[PRIVATE]" in call["user"] and "드림" not in call["user"]
        for marker in ("홍길동", "비밀표식", "010-0000-0000", "test@example.test"):
            assert marker not in str(call) and marker not in caplog.text
    assert reports[0][2] is None
    assert reports[0][1]["items"][0]["spans"][0]["text"] == "홍길동 검색 추가"
    assert inp.model_dump() == original


@pytest.mark.parametrize("reason", ["certificate", "dictionary", "project", "risk"])
def test_hold_without_dispatch(monkeypatch, reason):
    if reason == "certificate":
        def broken(*args, **kw):
            raise NerUnavailable("비밀표식")
        monkeypatch.setattr(protection, "detect", broken)
    elif reason == "dictionary":
        monkeypatch.setattr(settings, "dlp_private_terms", "{}")
    elif reason == "project":
        monkeypatch.setattr(settings, "dlp_mail_projects", PROJECT)
        monkeypatch.setattr(settings, "dlp_agent1_projects", "")
    llm = FakeLlm([])
    with pytest.raises(AgentFailure) as failure:
        LlmAgent1(llm).run(request_data("검색 추가", channel="manual",
            pm_notes=[{"내용": "계좌번호: 000-000-000000" if reason == "risk" else "비밀표식"}]))
    assert failure.value.error.code == "UPSTREAM_NOT_READY"
    assert not failure.value.error.retryable and "비밀표식" not in str(failure.value)
    assert not llm.calls


def test_overlaps_literal_tokens_and_partial_quotes(monkeypatch):
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PROJECT: ["길동"]}))
    inp = request_data("홍길동 검색 [PERSON] 유지", channel="manual")
    safe, evidence = protection.protect_input(inp, settings)
    assert safe.message_text == "[PRIVATE] 검색 [PERSON] 유지"
    assert evidence.locate("PRIVATE] 검색") is None
    assert evidence.locate("[PRIV") is None
    assert evidence.locate("[PERSON] 유지") == (7, 18)


def test_final_http_and_retry(monkeypatch):
    import httpx
    from app.llm.openai_responses import OpenAIResponsesLlm

    sent = []

    def respond(req):
        sent.append(json.loads(req.content))
        result = {} if len(sent) == 1 else draft("[PERSON] 검색 필터 수정")
        return httpx.Response(200, json={"status": "completed", "output": [{"content": [
            {"type": "output_text", "text": json.dumps(result)}]}]})

    inp = request_data("홍길동 검색 필터 수정\n예산 300만원\ntest@example.test",
                       channel="manual", subject="비밀표식")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        llm = OpenAIResponsesLlm(model_id="synthetic", api_key="test", client=client)
        monkeypatch.setattr(agent1_routes, "get_agent1", lambda: LlmAgent1(llm))
        out = agent1_routes.itemize(inp)
    assert out.items[0].spans[0].text == "홍길동 검색 필터 수정"
    assert len(sent) == 2
    for body in sent:
        assert not body["store"]
        for token in ("[PERSON]", "[AMOUNT_1]", "[EMAIL]", "[PRIVATE]"):
            assert token in body["input"]
        for marker in ("홍길동", "300만원", "test@example.test", "비밀표식"):
            assert marker not in json.dumps(body, ensure_ascii=False)


def test_ambiguous_item_does_not_invalidate_unique_item():
    inp = request_data("홍길동 수정. 홍길동 수정. 검색 기능 추가")
    payload = draft("[PERSON] 수정")
    payload["items"].append(draft("검색 기능 추가")["items"][0])
    out = LlmAgent1(FakeLlm([payload])).run(inp)
    assert out.items[0].inferred and not out.items[0].spans
    assert out.items[1].spans[0].text == "검색 기능 추가"
    assert not check_spans(inp, out)


def test_held_worker_sends_only_failure(monkeypatch):
    llm = FakeLlm([])
    monkeypatch.setattr(agent1_routes, "get_agent1", lambda: LlmAgent1(llm))
    reports = []
    monkeypatch.setattr(internal_analysis_routes, "_report", lambda *args: reports.append(args))
    internal_analysis_routes.run_decomposition(UUID(PROJECT), request_data("계좌번호: 000-000-000000"))
    assert not llm.calls
    assert reports == [(UUID(PROJECT), None, ("UPSTREAM_NOT_READY", False))]

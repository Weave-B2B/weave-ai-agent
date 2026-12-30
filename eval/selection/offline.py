"""오프라인 검증용 가짜 제공자. 실제 통신·키·비용이 없다. 테스트와 비용 점검에서 함께 쓴다."""
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace
from unittest.mock import patch
import json
import threading
import time

from eval.clarifier import weave_candidate as w

_request = ContextVar("offline_request", default=None)


@contextmanager
def offline_provider():
    """가짜 제공자가 어떤 스키마로 답해야 하는지 알 수 있게 요청 인자를 잠시 넘겨준다."""
    original = w.PreflightCeilingClient.complete_structured
    def passing(self, **kw):
        token = _request.set(kw)
        try:
            return original(self, **kw)
        finally:
            _request.reset(token)
    with patch.object(w.PreflightCeilingClient, "complete_structured", passing):
        yield


class FakeProvider:
    """bad: 형식이 틀린 답을 줄 도구, endless: Agent 2가 끝까지 검색만 함, timeout_on: 시간 초과를 낼 도구 또는 호출 번호,
    items: Agent 1이 나눌 기능 항목 수, answers: {도구: 응답 dict 또는 함수}, delay: 호출당 지연(초)."""
    single_attempt = True

    def __init__(self, *, bad=(), endless=False, timeout_on=None, http_error=None, items=1, answers=None, delay=0,
                 usage=(5000, 300)):
        self.bad, self.endless, self.timeout_on, self.http_error = set(bad), endless, timeout_on, http_error
        self.items, self.answers, self.delay, self.usage = items, dict(answers or {}), delay, usage
        self.script = w.E2EScriptedClient([])
        self.tools, self.requests, self.lock, self.active, self.peak = [], [], threading.Lock(), 0, 0

    def _answer(self, name, kw, number):
        if name in self.bad:
            return {"bad": 1}
        if name in self.answers:
            value = self.answers[name]
            return value(kw) if callable(value) else value
        if self.endless and name == "choose_next_actions":
            return {"thought": "더 찾기", "actions": [{"action": "search_docs", "query": f"계약 범위 {number}", "doc_types": []}]}
        if name == "submit_items" and self.items > 1:
            return {"items": [{"item_type": "function", "intent": "change_request", "text": f"기능 {i + 1} 변경",
                               "quotes": [], "inferred": False} for i in range(self.items)], "questions": []}
        return self.script.complete_structured(**kw).parsed.model_dump(mode="json")

    def post(self, url, *, headers=None, json=None):
        import httpx
        kw = _request.get()
        name = kw["tool_name"]
        with self.lock:
            self.tools.append(name)
            self.requests.append(json)
            number = len(self.tools)
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            if self.timeout_on in (name, number):
                raise httpx.ReadTimeout("offline timeout")
            if self.http_error and self.http_error[0] in (name, number):
                code = self.http_error[1]
                request = httpx.Request("POST", url)
                return httpx.Response(code, request=request, json={"error": {"message": "offline error"}})
            text = _dump(self._answer(name, kw, number))
        finally:
            with self.lock:
                self.active -= 1
        body = {"model": json["model"], "service_tier": "default", "status": "completed",
                "output": [{"content": [{"type": "output_text", "text": text}]}],
                "usage": {"input_tokens": self.usage[0], "output_tokens": self.usage[1]}}
        return SimpleNamespace(status_code=200, headers={}, json=lambda: body, raise_for_status=lambda: None)


def _dump(value):
    return json.dumps(value, ensure_ascii=False)

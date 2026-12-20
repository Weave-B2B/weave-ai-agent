"""Optional evidence for one exact synthetic mail fixture. No message logging."""
import json
from contextvars import Context
from hashlib import sha256
from time import monotonic
from uuid import uuid4

from app.agents.mail_dlp import MailHold
from app.agents.mail_intent import CompanyMailInput
from app.core.event_log import emit_event

SUBJECT = "보고서 다운로드 기능 추가 요청"
BODY = ("홍길동 과장에게 문의해 주세요. 보고서 다운로드 기능을 추가해 주세요. "
        "test@example.test 010-0000-0000 테스트사전코드")
EXPECTED = ("[PERSON] 과장에게 문의해 주세요. 보고서 다운로드 기능을 추가해 주세요. "
            "[EMAIL] [PHONE] [PRIVATE]")


def select_probe(inp, settings, *, injected):
    if getattr(settings, "dlp_mail_probe_enabled", False) is not True:
        return None
    if not isinstance(inp, CompanyMailInput) or inp.subject != SUBJECT or inp.body != BODY:
        return None
    if (not settings.dlp_enabled or inp.policy_mode not in ("PROJECT", "ALLOW")
            or sha256(inp.project_id.encode()).hexdigest() != settings.dlp_pilot_sha256):
        return None  # Preserve existing policy outside the opted-in pilot.
    return MailProbe(injected, inp.policy_mode)


class MailProbe:
    """A distinct instance per matching request. Only fixed enums, booleans and counts."""

    def __init__(self, injected, mode):
        self.run = uuid4().hex
        self.transport = "injected" if injected else "default"
        self.mode = "project" if mode == "PROJECT" else "allow"
        self.attempt = 0
        self.started = monotonic()

    def _emit(self, phase, **fields):
        # Keep incoming trace headers out of the synthetic evidence envelope.
        Context().run(emit_event, "mail_dlp_probe", {
            "phase": phase, "transport": self.transport, "policy": self.mode,
            "elapsed_ms": int((monotonic() - self.started) * 1000), **fields,
        }, run_id=self.run, operation_id="synthetic_mail", attempt=self.attempt)

    def check_input(self, actual, suffix):
        # Runs after the production guard has checked the complete request.
        self.attempt += 1
        expected = json.dumps({"subject": SUBJECT, "body": EXPECTED}, ensure_ascii=False) + suffix
        if actual.get("input") != expected or actual.get("store") is not False:
            self._emit("rejected")
            raise MailHold("DISPATCH_DENIED")
        self._emit("checked", exact_masked_input=True, store_off=True)

    def response(self, response):
        # HTTPX response hooks run before reading the response body.
        self._emit("response", status=response.status_code)

    def validated(self, result):
        self._emit("validated", change_request=result.intent == "CHANGE_REQUEST",
                   review_required=result.review_required)

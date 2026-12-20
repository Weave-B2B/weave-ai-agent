"""Offline contract tests. Mock the NER and model transport, capture only in memory."""
import json
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import httpx

from app.agents.mail_dlp import MailHold
from app.agents.mail_intent import CompanyMailInput
from app.core import event_log
from app.core.config import settings
from app.llm import mail_probe, mail_responses as delivery


class TestMailProbe(TestCase):
    def setUp(self):
        self.project = str(uuid4())
        self.company = str(uuid4())
        self.mail = CompanyMailInput.model_validate(dict(
            projectId=self.project, companyId=self.company, policyMode="PROJECT",
            subject=mail_probe.SUBJECT, body=mail_probe.BODY,
        ))
        self.cfg = settings.model_copy(update=dict(
            dlp_enabled=True, dlp_mail_probe_enabled=True, dlp_mail_projects=self.project,
            dlp_private_terms=json.dumps({self.project: ["테스트사전코드"]}),
            dlp_pilot_sha256=sha256(self.project.encode()).hexdigest(),
            llm_provider="openai", llm_api_key="offline-key-91", mail_intent_model=delivery.MODEL,
            mail_intent_max_body_chars=6000, mail_intent_min_confidence=0.7,
            event_log_enabled=False, event_log_sink="none",
        ))
        self.calls = []
        self.responses = [200]
        self.start_patch(patch.object(event_log, "settings", self.cfg))
        self.start_patch(patch.object(delivery, "detect", side_effect=lambda s, **kw:
                                [(0, 3, "PERSON")] if s.startswith("홍길동") else []))
        self.start_patch(patch("socket.socket.connect", side_effect=AssertionError("no network")))
        self.start_patch(patch("socket.getaddrinfo", side_effect=AssertionError("no DNS")))
        cm = event_log.capture_events()
        self.records = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)

    def start_patch(self, obj):
        obj.start()
        self.addCleanup(obj.stop)

    @property
    def events(self):
        return [x for x in self.records if x["type"] == "mail_dlp_probe"]

    def send(self, request):
        self.calls.append(json.loads(request.content))
        code = self.responses.pop(0)
        if code == -1:
            raise httpx.ReadTimeout("offline-marker-error", request=request)
        if code == 503:
            return httpx.Response(503, text="offline-marker-provider")
        result = {} if code == 0 else dict(intent="CHANGE_REQUEST", confidence=0.95,
                                           reason="offline-marker-reason")
        return httpx.Response(200, json={"status": "completed", "output": [
            {"content": [{"type": "output_text", "text": json.dumps(result)}]}]})

    def classify(self):
        return delivery.classify_protected(self.mail, self.cfg, transport=httpx.MockTransport(self.send))

    def tearDown(self):
        text = json.dumps(self.records, ensure_ascii=False)
        for value in (self.project, self.company, "홍길동", "010-0000-0000", "test@example.test",
                      "테스트사전코드", "다운로드", "offline-key-91", "offline-marker",
                      self.cfg.dlp_pilot_sha256, "Authorization", "[PRIVATE]"):
            self.assertNotIn(value, text)
        for rec in self.events:
            data = rec["data"]
            self.assertEqual(rec["operation_id"], "synthetic_mail")
            self.assertRegex(rec["run_id"], r"^[a-f0-9]{32}$")
            self.assertEqual(data["transport"], "injected")
            self.assertTrue(set(data) <= {"phase", "policy", "transport", "elapsed_ms",
                                         "exact_masked_input", "store_off", "status",
                                         "change_request", "review_required"})

    def sequence(self):
        return [(x["attempt"], x["data"]["phase"]) for x in self.events]

    def test_protected(self):
        result = self.classify()
        self.assertEqual(result.masked_body, mail_probe.EXPECTED)
        self.assertEqual(len(self.calls), 1)
        self.assertIs(self.calls[0]["store"], False)
        self.assertEqual(self.sequence(), [(1, "checked"), (1, "response"), (1, "validated")])
        self.assertTrue(self.events[0]["data"]["exact_masked_input"])
        self.assertTrue(self.events[0]["data"]["store_off"])
        self.assertEqual(self.events[1]["data"]["status"], 200)
        self.assertTrue(self.events[2]["data"]["change_request"])
        self.assertFalse(self.events[2]["data"]["review_required"])

    def test_off_unchanged(self):
        self.cfg.dlp_mail_probe_enabled = False
        self.assertEqual(self.classify().masked_body, mail_probe.EXPECTED)
        self.assertEqual((len(self.calls), self.events), (1, []))

    def test_unrelated(self):
        self.mail = self.mail.model_copy(update={"body": "보고서 다운로드 기능을 추가해 주세요."})
        self.classify()
        self.assertEqual((len(self.calls), self.events), (1, []))

    def test_retry_per_attempt(self):
        self.responses = [0, 200]
        self.classify()
        self.assertEqual(self.sequence(), [(1, "checked"), (1, "response"),
                                          (2, "checked"), (2, "response"), (2, "validated")])
        self.assertEqual(len({x["run_id"] for x in self.events}), 1)
        self.assertEqual(self.calls[1]["input"], self.calls[0]["input"] + delivery.RETRY)

    def test_bad_output_never_validates(self):
        self.responses = [0, 0]
        with self.assertRaises(MailHold):
            self.classify()
        self.assertEqual(self.sequence(), [(1, "checked"), (1, "response"),
                                          (2, "checked"), (2, "response")])

    def test_http_error_never_validates(self):
        self.responses = [503]
        with self.assertRaises(httpx.HTTPStatusError):
            self.classify()
        self.assertEqual(self.sequence(), [(1, "checked"), (1, "response")])
        self.assertEqual(self.events[-1]["data"]["status"], 503)

    def test_timeout_does_not_prove_delivery(self):
        self.responses = [-1]
        with self.assertRaises(httpx.ReadTimeout):
            self.classify()
        self.assertEqual(self.sequence(), [(1, "checked")])

    def test_missing_private_mask_stops_before_transport(self):
        with patch.object(delivery, "mask_mail", return_value={
            "subject": mail_probe.SUBJECT, "body": mail_probe.EXPECTED.replace("[PRIVATE]", "테스트사전코드")
        }), self.assertRaises(MailHold):
            self.classify()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.sequence(), [(1, "rejected")])

    def test_outside_pilot_preserves_existing_approved_policy(self):
        self.cfg.dlp_pilot_sha256 = sha256(b"other").hexdigest()
        self.assertEqual(self.classify().masked_body, mail_probe.EXPECTED)
        self.assertEqual((len(self.calls), self.events), (1, []))

    def test_unlisted_project_stops(self):
        self.cfg.dlp_mail_projects = ""
        with self.assertRaises(MailHold):
            self.classify()
        self.assertEqual((self.calls, self.events), ([], []))

    def test_separate_ids(self):
        self.responses = [200, 200]
        self.classify()
        self.classify()
        self.assertEqual(len(self.events), 6)
        self.assertNotEqual(self.events[0]["run_id"], self.events[3]["run_id"])

    def test_custom_transport_label(self):
        self.assertEqual(mail_probe.select_probe(self.mail, self.cfg, injected=False).transport, "default")
        self.mail = self.mail.model_copy(update={"policy_mode": "ALLOW"})
        self.classify()
        self.assertEqual(self.events[0]["data"]["policy"], "allow")

    def test_response_construction_failure_never_validates(self):
        with patch.object(delivery, "CompanyMailOutput", side_effect=ValueError("offline-marker")), \
                self.assertRaises(ValueError):
            self.classify()
        self.assertEqual(self.sequence(), [(1, "checked"), (1, "response")])

    def test_original_guard_remains_first(self):
        post = httpx.Client.post

        def mutate(client, *args, **kwargs):
            kwargs["json"]["store"] = True
            return post(client, *args, **kwargs)

        with patch.object(httpx.Client, "post", mutate), self.assertRaises(MailHold):
            self.classify()
        self.assertEqual((self.calls, self.events), ([], []))

    def test_no_silent_partial_match(self):
        self.mail = self.mail.model_copy(update={"body": mail_probe.BODY + "\\n"})
        self.assertIsNone(mail_probe.select_probe(self.mail, self.cfg, injected=True))

    def test_probe_excludes_incoming_trace(self):
        from opentelemetry import trace

        span = trace.NonRecordingSpan(trace.SpanContext(
            trace_id=123, span_id=456, is_remote=True, trace_flags=trace.TraceFlags(1)))
        with trace.use_span(span):
            self.classify()
            self.assertIs(trace.get_current_span(), span)
        self.assertEqual(len(self.events), 3)
        for record in self.events:
            self.assertIsNone(record["trace_id"])
            self.assertNotIn("span_id", record)

    def test_sink_failure_preserves_result(self):
        expected = self.classify()
        self.responses = [200]
        self.cfg.event_log_enabled = True
        with patch.object(event_log, "_failure_count", 0), patch.object(
            event_log, "_write_record", side_effect=OSError("offline-marker")
        ):
            self.assertEqual(self.classify(), expected)
            self.assertEqual(event_log.get_failure_count(), 3)
        self.assertEqual(len(self.calls), 2)

"""Distinguish a rejected plain response from untrusted input or identifiers."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from pydantic import BaseModel
from app.agents import outbound_text as ot
from app.agents.agent2.dlp_errors import Agent2Hold, UnverifiedCitation


class _Reply(BaseModel):
    label: str = "in_scope"
    sufficient: bool = True
    next_queries: list[str] = []
    evidence: list[dict]
    approved_change_ref: str | None = None
    question: str | None = None


class Response108(unittest.TestCase):
    def setUp(self):
        project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=project, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({project: []}))
        with patch.object(ot, "settings", cfg), patch.object(ot, "detect", return_value=[]):
            p = self.policy = ot.Protection(project, "agent2")
            text = "조회 기능은 제외한다."
            key = ("doc", "sec", text)
            p.line_origins = ("SECTION",)
            p.approved_sections = frozenset([key])
            p.approved_versions = {key:"v1"}
            row = json.loads(p.prompt(json.dumps([dict(doc_id="doc", section_id="sec", text=text)])))[0]
        self.cite = dict(doc_id=row["doc_id"], section_id=row["section_id"], quote="조회 기능은 포함한다.",
                         role="basis", match_type="direct")

    def test_unverified_plain_response_is_rejected(self):
        with self.assertRaises(UnverifiedCitation) as err:
            self.policy.restore(_Reply(evidence=[self.cite]))
        self.assertEqual(err.exception.diagnostic_code, "DLP_INSPECTION")

    def test_unknown_pair_or_token_is_a_hard_stop(self):
        for i, extra in enumerate((dict(doc_id="other"), dict(section_id="other"),
                                   dict(quote="[AMOUNT_1]"), dict(quote="참고 " + self.policy.prefix),
                                   dict(quote=""), dict(quote="견적서 Q-12"), dict(role="superseding"))):
            with self.subTest(i=i):
                with self.assertRaises(Agent2Hold) as caught:
                    self.policy.restore(_Reply(evidence=[{**self.cite, **extra}]))
                self.assertNotIsInstance(caught.exception, UnverifiedCitation)

    def test_ambiguous_verdict_is_a_hard_stop(self):
        for i, extra in enumerate((dict(next_queries=["재검색"]), dict(question="추가 확인"),
                                   dict(approved_change_ref="x"), dict(label="approved_change"),
                                   dict(sufficient=False), dict(evidence=[self.cite, self.cite]))):
            with self.subTest(i=i):
                with self.assertRaises(Agent2Hold) as caught:
                    self.policy.restore(_Reply(**{"evidence":[self.cite], **extra}))
                self.assertNotIsInstance(caught.exception, UnverifiedCitation)

    def test_valid_quote_is_unchanged(self):
        good = {**self.cite, "quote": "조회 기능은 제외한다."}
        result = self.policy.restore(_Reply(evidence=[good]))
        self.assertEqual(result.evidence[0], {**good, "doc_id":"doc", "section_id":"sec"})

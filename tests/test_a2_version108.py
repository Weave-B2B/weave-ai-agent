"""Deny ambiguous approval snapshots before invoking a provider."""
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import json
import unittest

from app.agents import outbound_text as ot
from app.agents.agent2 import tool_agent
from app.agents.agent2.dlp_errors import Agent2Hold

_INVALID = (1, "   ", "v1\n", " v1", True, False, ["v1"], {"version": "v1"}, 1.0, -1, 0, "", None)
_TEXT = "원가 열람 권한을 확인한다. 승인 전에는 제공하지 않는다."


class Version108(unittest.TestCase):
    def setUp(self):
        self.project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=self.project, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({self.project: []}), protects=lambda *a: True)
        for k, val in (("settings", cfg), ("detect", lambda *a, **kw: [])):
            change = patch.object(ot, k, val)
            change.start()
            self.addCleanup(change.stop)
        self.ref = ("doc", "sec", _TEXT)

    def send(self, kind, version, *, overrides=None):
        p = ot.Protection(self.project, "agent2")
        p.approved_sections = frozenset([self.ref])
        p.approved_versions = {self.ref: version}
        row = dict(doc_id="doc", section_id="sec")
        row.update(overrides or {})
        if kind == "cut":
            row["snippet"] = _TEXT[:4]
            source = dict(project_id=self.project, doc_id="doc", section_id="sec",
                          doc_version=version, text=_TEXT)
            usage = SimpleNamespace(project=self.project, diagnostics=None,
                                    approved_versions=p.approved_versions, approved_sections=p.approved_sections,
                                    record_hold=lambda *a: None)
            with patch.object(tool_agent, "sections", return_value={self.ref[:2]: source}):
                tool_agent.ToolAgent2._check_excerpts(dict(results=[row]), {"doc"}, usage, "search_docs")
            return row["snippet"]
        if kind == "history":
            row["snippet"] = _TEXT
            p.line_origins = ("OTHER", "HISTORY", "OTHER")
            payload = [dict(action="search_docs", result=dict(results=[row]))]
            return p.prompt("<history>\n" + json.dumps(payload) + "\n</history>")
        p.line_origins = ("SECTION",)
        return p.prompt(json.dumps([dict(row, text=_TEXT)]))

    def test_invalid_snapshot_is_not_authority(self):
        for kind in ("body", "history", "cut"):
            for i, version in enumerate(_INVALID):
                with self.subTest(kind=kind, index=i), self.assertRaises(Agent2Hold) as held:
                    self.send(kind, version)
                self.assertEqual(held.exception.diagnostic_code, "DLP_SECTION_SCOPE")

    def test_value_equality_is_not_version_identity(self):
        for kind in ("body", "history", "cut"):
            for value in (True, 1.0, "1"):
                with self.subTest(kind=kind, value_type=type(value).__name__), self.assertRaises(Agent2Hold) as held:
                    self.send(kind, 1, overrides={"doc_version": value})
                self.assertEqual(held.exception.diagnostic_code, "DLP_SECTION_SCOPE")

    def test_current_valid_binding_keeps_the_restriction(self):
        for kind in ("body", "history", "cut"):
            value = self.send(kind, "v1")
            self.assertIn("[PRIVATE]", value)
            self.assertNotIn("원가", value)
            if kind != "cut":
                self.assertIn("승인 전에는 제공하지 않는다.", value)

    def test_explicit_revision_requires_exact_type_and_value(self):
        for kind in ("body", "history", "cut"):
            self.assertIn("[PRIVATE]", self.send(kind, "1", overrides={"doc_version": "1"}))
            for bad in (1, True, 1.0, "old", None, " 1"):
                with self.subTest(kind=kind, revision=type(bad).__name__), self.assertRaises(Agent2Hold) as held:
                    self.send(kind, "1", overrides={"doc_version": bad})
                self.assertEqual(held.exception.diagnostic_code, "DLP_SECTION_SCOPE")

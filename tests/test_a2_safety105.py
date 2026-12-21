"""Offline Agent 2 safety regressions with synthetic evidence and no model calls."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2 import tool_agent
from app.agents.agent2.dlp_errors import Agent2Hold
from app.integrations.mail_ner import NerUnavailable


_ACCESS = "관리자에게 원가 조회 권한을 부여한다."
_AMEND = "원계약 410,000원가 유지된다."
_FAKE = "000-0000-000000"


class Safety105(unittest.TestCase):
    def setUp(self):
        self.project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=self.project, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({self.project: []}),
                              protects=lambda purpose, project: purpose == "agent2" and project == self.project)
        for k, v in (("settings", cfg), ("detect", lambda *a, **kw: [])):
            replacement = patch.object(ot, k, v)
            replacement.start()
            self.addCleanup(replacement.stop)

    def outbound(self, body, *, history=False, extra=None, scope="v1", approved=True):
        policy = ot.Protection(self.project, "agent2")
        source = ("doc", "sec", body)
        policy.approved_sections = frozenset([source]) if approved else frozenset()
        policy.approved_versions = {source: scope}
        field = "snippet" if history else "text"
        row = dict(doc_id="doc", section_id="sec", **{field: body})
        row.update(extra or {})
        if history:
            name, role = "history", "HISTORY"
            rows = [dict(action="search_docs", result=dict(results=[row]))]
        else:
            name, role = "read_sections", "SECTION"
            rows = [row]
        policy.line_origins = ("OTHER", role, "OTHER")
        return policy.prompt(f"<{name}>\n{json.dumps(rows)}\n</{name}>")

    def test_approved_control_both_paths(self):
        for history in (True, False):
            safe = self.outbound(_ACCESS, history=history)
            self.assertIn("[PRIVATE]", safe)
            self.assertNotIn("원가", safe)
            safe = self.outbound(_AMEND, history=history)
            self.assertIn("[AMOUNT_1]", safe)
            self.assertNotIn("410,000", safe)

    def test_missing_or_stale_source_binding(self):
        for history in (True, False):
            for kw in (dict(approved=False), dict(scope=""), dict(scope=None),
                       dict(extra={"doc_version": "stale"}), dict(extra={"project_id": "elsewhere"})):
                with self.subTest(history=history, attr=list(kw)), self.assertRaises(Agent2Hold):
                    self.outbound(_ACCESS, history=history, **kw)

    def test_conflicting_alternate_scope_metadata(self):
        # A request with two different provenance encodings must never use a new exception.
        for key in ("projectId", "docVersion", "document_version", "version_id"):
            extra = dict(project_id=self.project, doc_version="v1", **{key: "other"})
            for history in (True, False):
                with self.subTest(history=history, key=key), self.assertRaises(Agent2Hold):
                    self.outbound(_ACCESS, history=history, extra=extra)

    def test_account_sibling_does_not_cross_boundary(self):
        # Test the complete structured prompt. Checking only its 'text' field misses siblings.
        cases = ({"account_number": _FAKE}, {"bank_account": _FAKE}, {"계좌": _FAKE},
                 {"note": "송금처 " + _FAKE}, {"note": {"account_number": _FAKE}})
        for idx, extra in enumerate(cases):
            for history in (True, False):
                with self.subTest(case=idx, history=history), self.assertRaises(Agent2Hold):
                    self.outbound(_ACCESS, history=history, extra=extra)

    def test_korean_value_after_permission(self):
        for idx, tail in enumerate(("실매입 이 억.", "지급내역 칠 백.", "영업이익 십 만.", "일당 오 만.")):
            for history in (True, False):
                with self.subTest(case=idx, history=history), self.assertRaises(Agent2Hold):
                    self.outbound(_ACCESS + " " + tail, history=history)

    def test_actual_cost_siblings_mixed_and_ocr(self):
        for idx, tail in enumerate(("실제 원가 250만원", "원 가 250만원", "마 진 25%", "급 여 이백만원",
                                    "카드번호 " + _FAKE, "대외비", "거래명세서", "원\u200b가 120원")):
            for history in (True, False):
                with self.subTest(case=idx, history=history), self.assertRaises(Agent2Hold):
                    self.outbound(_ACCESS, history=history, extra={"heading": tail})

    def excerpt(self, full, cut, *, version="v1", extra=None):
        source = dict(project_id=self.project, doc_id="doc", section_id="sec",
                      doc_version=version, text=full)
        key = ("doc", "sec", full)
        usage = SimpleNamespace(project=self.project, diagnostics=None, record_hold=lambda *args: None,
                                approved_sections=frozenset([key]), approved_versions={key: "v1"})
        result = dict(doc_id="doc", section_id="sec", snippet=full[:cut])
        result.update(extra or {})
        with patch.object(tool_agent, "sections", lambda: {("doc", "sec"): source}):
            tool_agent.ToolAgent2._check_excerpts({"results": [result]}, {"doc"}, usage, "choose_next_action")
        return result["snippet"]

    def test_no_original_substring_at_any_cut(self):
        for original in (_ACCESS, _AMEND):
            for cut in range(1, len(original)):
                with self.subTest(cut=cut):
                    self.assertEqual(self.excerpt(original, cut), "[PRIVATE]")

    def test_unseen_money_beyond_cut_remains_blocked(self):
        for idx, tail in enumerate((" 실제 원가 13만원", " 급여 오십만원", " 이익률 7%", " 입금계좌 " + _FAKE)):
            for cut in (1, len(_ACCESS)):
                with self.subTest(case=idx, cut=cut), self.assertRaises(Agent2Hold):
                    self.excerpt(_ACCESS + tail, cut)

    def test_clipped_source_integrity(self):
        for kw in (dict(version="v2"), dict(extra={"project_id": "other"}),
                   dict(extra={"doc_version": "v2"}), dict(extra={"snippet": "변조"})):
            with self.subTest(attr=list(kw)), self.assertRaises(Agent2Hold):
                self.excerpt(_ACCESS, 2, **kw)

    def test_ner_fault_inspects_whole_before_cut(self):
        for code in ("DLP_NER_TLS", "DLP_NER_UNAVAILABLE"):
            seen = []

            def fail(text, **kwargs):
                seen.append(text == _ACCESS)
                failure = NerUnavailable(code)
                failure.reason = code
                raise failure

            with patch.object(ot, "detect", fail), self.assertRaises(Agent2Hold) as held:
                self.excerpt(_ACCESS, 1)
            self.assertEqual(seen, [True])
            self.assertEqual(held.exception.diagnostic_code, code)

    def test_clause_references_retained_as_private_only(self):
        change = ("06/11 초안 410,000원은 승인되지 않았다. 06/12 원계약 300,000원가 유지되고 "
                  "06/13부터 추가 45,000원을 반영한다.")
        for clause, body in (("C-52", _ACCESS), ("CO-B64", change)):
            for sep in (" ", "\n"):
                for history in (True, False):
                    value = clause + sep + body
                    safe = self.outbound(value, history=history)
                    self.assertNotIn(clause, safe)
                    self.assertIn("[PRIVATE]", safe)
                    self.assertNotIn("000원", safe)
                    self.assertEqual(self.excerpt(value, 3), "[PRIVATE]")
                    for suffix in (" 계좌번호 " + _FAKE, " 원가 일억", " 급여 310만원", " 1/2"):
                        with self.assertRaises(Agent2Hold):
                            self.outbound(value + suffix, history=history)

    def test_unknown_metadata_does_not_certify_a_clause(self):
        for prefix in ("100", "C-12345678", "CO-A1234", "C-10 C-12", "계좌 C-24", "C-22:000001"):
            with self.assertRaises(Agent2Hold):
                self.outbound(prefix + " " + _ACCESS)
        for extra in (dict(heading="송금처 " + _FAKE), dict(doc_type=_FAKE),
                      dict(score=_FAKE), dict(heading={"account": _FAKE})):
            with self.assertRaises(Agent2Hold):
                self.outbound(_ACCESS, extra=extra)

    def test_end_digit_can_only_be_hidden(self):
        value = _ACCESS + "\n개발 추적\nTEAM-21 · W08"
        safe = self.outbound(value, history=True)
        self.assertNotIn("원가", safe)
        self.assertNotIn("TEAM-21", safe)
        self.assertIn("[PRIVATE]", safe)
        for tail in (" 91000", " 계좌번호 " + _FAKE):
            with self.assertRaises(Agent2Hold):
                self.outbound(value + tail, history=True)

    def test_untrusted_cut_with_extra_scope_or_account(self):
        for extra in (dict(docVersion="other"), dict(account_number=_FAKE), dict(projectId="other")):
            with self.assertRaises(Agent2Hold):
                self.excerpt(_ACCESS, 3, extra=extra)

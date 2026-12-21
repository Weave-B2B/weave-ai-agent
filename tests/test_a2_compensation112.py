"""Offline, synthetic Agent 2 controls for mixed payroll and citation metadata."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2 import agent, tool_agent
from app.agents.agent2.dlp_errors import Agent2Hold
from app.agents.agent2.financial_context import valid_row

_ACCESS = "원가 조회 권한을 확인한다."
_AMEND = ("03/01 초안 830,000원은 승인되지 않았다. 03/06 원계약 700,000원가 유지되고 "
          "03/08부터 추가 80,000원을 반영한다.")
_PAY = ("상여금은 기본급의 절반이다.", "야간 수당은 기본급의 두 배다.")
_ROUTES = ("section", "search_docs", "find_same_items")
_VERSION = "12345678-abcd-4abc-abcd-abcdefabcdef"
_NORMAL = "조회 기능을 지원한다."


class MixedFinancial112(unittest.TestCase):
    def setUp(self):
        self.project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=self.project, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({self.project: []}), protects=lambda *a: True)
        for key, value in (("settings", cfg), ("detect", lambda *a, **kw: [])):
            change = patch.object(ot, key, value)
            change.start()
            self.addCleanup(change.stop)

    def send(self, body, route, *, version="v1", **fields):
        p = ot.Protection(self.project, "agent2")
        ref = ("d", "s", body)
        p.approved_versions = {ref: version}
        p.approved_sections = frozenset(p.approved_versions)
        row = dict(doc_id="d", section_id="s", project_id=self.project, doc_version=version)
        row.update(fields)
        if route == "section":
            p.line_origins = ("SECTION",)
            wire = p.prompt(json.dumps([dict(row, text=body)]))
            return p, json.loads(wire)[0]
        if route == "cut":
            usage = SimpleNamespace(project=self.project, approved_versions=p.approved_versions,
                                    approved_sections=p.approved_sections, diagnostics=None,
                                    record_hold=lambda *a: None)
            with patch.object(tool_agent, "sections", return_value={ref[:2]: dict(row, text=body)}):
                tool_agent.ToolAgent2._check_excerpts(
                    dict(results=[dict(row, snippet=body[:10])]), {"d"}, usage, "search_docs")
            return p, row
        p.line_origins = ("OTHER", "HISTORY", "OTHER")
        packet = [dict(action=route, result=dict(results=[dict(row, snippet=body)]))]
        wire = p.prompt("<history>\n" + json.dumps(packet) + "\n</history>")
        return p, json.loads(wire.splitlines()[1])[0]["result"]["results"][0]

    def blocked(self, body, route, reason="DLP_FINANCIAL_REVIEW", **fields):
        sink = Mock()
        with self.assertRaises(Agent2Hold) as caught:
            sink(self.send(body, route, **fields))
        self.assertIs(type(caught.exception), Agent2Hold)
        self.assertEqual(caught.exception.diagnostic_code, reason)
        sink.assert_not_called()

    def test_mixed_pay_before_dispatch(self):
        for prefix in (_ACCESS, _AMEND):
            for clause in _PAY:
                for route in _ROUTES:
                    with self.subTest(prefix=prefix == _AMEND, clause=_PAY.index(clause), route=route):
                        self.blocked(prefix + " " + clause, route)

    def test_cut_uses_unclipped_text(self):
        for prefix in (_ACCESS, _AMEND):
            for clause in _PAY:
                self.blocked(prefix + " " + clause, "cut")

    def test_ordinary_text_keeps_useful_terms(self):
        for route in _ROUTES:
            for body in (_ACCESS, _AMEND):
                _, row = self.send(body, route)
                value = row["text" if route == "section" else "snippet"]
                self.assertNotIn("원가", value)
                self.assertNotIn("000원", value)
                self.assertIn("승인되지 않았다." if body == _AMEND else "조회 권한", value)
            self.send("조회 기반을 개선한다.", route)
            self.send(_ACCESS + " Sewage management is in scope.", route)

    def test_numeric_and_word_controls(self):
        for suffix in ("상여금은 기본급의 50%이다.", "야간 수 당은 기 본 급의 두 배다.",
                       "상여금은 기본급의 삼 분의 일이다.", "노무비는 반액으로 정한다.",
                       "Compensation is half of the base monthly wage.", "위약금은 계약대금의 절반이다."):
            for route in _ROUTES:
                self.blocked(_ACCESS + " " + suffix, route)
        for clause in _PAY:
            self.blocked(clause, "section")
            self.blocked(_NORMAL, "section", heading=clause)

    def test_matching_metadata_is_only_for_citation(self):
        for extra in (dict(heading="서비스 제공기간 2026-12-21"), dict(heading="계약 2026.12.21"),
                      dict(version=_VERSION), dict(version=_VERSION, heading="계약 2028-02-29")):
            with self.subTest(fields=tuple(extra)):
                p, row = self.send(_NORMAL, "section", **extra)
                self.assertNotIn(_VERSION, json.dumps(row))
                cite = agent.Cite(doc_id=row["doc_id"], section_id=row["section_id"], quote=_NORMAL,
                                  role="basis", match_type="direct")
                restored = p.restore(cite)
                self.assertEqual((restored.doc_id, restored.section_id, restored.quote), ("d", "s", _NORMAL))
                with self.assertRaises(Agent2Hold) as wrong:
                    p.restore(cite.model_copy(update={"section_id": p.alias("other")}))
                self.assertIs(type(wrong.exception), Agent2Hold)
                self.assertEqual(wrong.exception.diagnostic_code, "DLP_INSPECTION")
                self.blocked(_ACCESS, "section", **extra)

    def test_metadata_guards_and_scope_stay_strict(self):
        row = dict(doc_id="d", section_id="s", text=_NORMAL)
        for title in ("기한 2026-02-29", "조건 2026-13-31", "식별자 12345678",
                      "일정 2026-12-21 12345678", "입금 2026-12-21"):
            self.assertFalse(valid_row(dict(row, heading=title), "text", citation=True))
        self.assertFalse(valid_row(dict(row, doc_version="12345678"), "text", citation=True))
        for route in _ROUTES:
            self.blocked(_NORMAL, route, reason="DLP_SECTION_SCOPE", version=_VERSION, doc_version="other")
            self.blocked(_NORMAL, route, reason="DLP_SECTION_SCOPE", version=_VERSION, project_id="other")

    def test_same_section_compensation(self):
        for route in (*_ROUTES, "cut"):
            for heading, body in (
                ("상여금 산정 기준", "기준액의 절반이다."),
                ("Bonus", "One third of the standard amount."),
                ("기본급", "해당 항목은 전월의 두 배로 정한다."),
            ):
                with self.subTest(route=route, case=len(heading)):
                    self.blocked(body, route, heading=heading)
        for route in _ROUTES:
            self.blocked("The bonus equals one third of annual earnings.", route)
            self.blocked("기준액의 절반이다.", route, heading="상여금",
                         project_id="other", reason="DLP_SECTION_SCOPE")

    def test_nonfinancial_metadata_regression(self):
        for route in _ROUTES:
            for text in ("상여금 메뉴 화면을 개선한다. 개발 추적 UI-42",
                         "상여금 메뉴 화면을 개선한다. QA 일정 2026-12-21",
                         "Please double-check the list of profitable projects."):
                with self.subTest(route=route, case=len(text)):
                    _, row = self.send(text, route)
                    value = row["text" if route == "section" else "snippet"]
                    self.assertNotIn("UI-42", value)
                    if route == "section" or text.startswith("Please"):
                        self.assertIn(text.split(". ")[0], value)
                    else:
                        # The existing excerpt guard still hides dangling numbers.
                        self.assertEqual(value, "[PRIVATE]")
            for extra in ("개발 추적 UI-42 300", "QA 일정 2026-02-29", "지급액 400",
                          "개발 추적 UI-42 절반", "일정 2026-12-21 50%", "일정 2026-12-21원"):
                self.blocked("상여금 메뉴 화면을 개선한다. " + extra, route)

    def test_separate_sections_do_not_share_flags(self):
        first, second = "기능을 조회한다.", "기존 크기의 절반으로 표시한다."
        p = ot.Protection(self.project, "agent2")
        p.approved_versions = {("d", "a", first): "v1", ("d", "b", second): "v1"}
        p.approved_sections = frozenset(p.approved_versions)
        p.line_origins = ("SECTION",)
        rows = [dict(doc_id="d", section_id="a", heading="상여금 메뉴", text=first),
                dict(doc_id="d", section_id="b", heading="창 크기", text=second)]
        self.assertEqual(len(json.loads(p.prompt(json.dumps(rows)))), 2)

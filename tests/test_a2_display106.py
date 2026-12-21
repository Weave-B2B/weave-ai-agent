"""An interface feature may reference an evidence card and the empty state.
All checks use invented text, a mock detector and offline structured prompts.
"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2 import tool_agent
from app.agents.agent2.dlp_errors import Agent2Hold
from app.integrations.mail_ner import NerUnavailable

_LABEL = "## 화면 근거 카드 [QA-F42]\n"
_BODY = ("| 기능 | 근거 카드 |\n"
         "| 동작 | 문서 출처를 카드에 표시한다. 처리 상태의 미확인을 성공이나 0으로 간주하지 않는다. |\n"
         "| 제한 | 원가 열람 권한을 확인한다. 승인 전에는 제공하지 않는다. |")
_CASE = _LABEL + _BODY


class Display106(unittest.TestCase):
    def setUp(self):
        self.p = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=self.p, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({self.p: []}), protects=lambda *a: True)
        self.detector = lambda *a, **k: []
        for key, val in (("settings", cfg), ("detect", lambda *a, **k: self.detector(*a, **k))):
            change = patch.object(ot, key, val)
            change.start()
            self.addCleanup(change.stop)

    def send(self, body, kind, *, scope=True, terms=None):
        source = ("doc", "sec", body)
        refs = frozenset([source])
        versions = {source: "v1"} if scope else {}
        row = {"doc_id": "doc", "section_id": "sec"}
        if kind == "cut":
            row["snippet"] = body[:20]
            usage = SimpleNamespace(project=self.p, diagnostics=None, record_hold=lambda *args: None,
                                    approved_sections=refs, approved_versions=versions)
            full = dict(doc_id="doc", section_id="sec", doc_version="v1", project_id=self.p, text=body)
            with patch.object(tool_agent, "sections", lambda: {("doc", "sec"): full}):
                tool_agent.ToolAgent2._check_excerpts({"results": [row]}, {"doc"}, usage, "choose_next_action")
            return row["snippet"]
        policy = ot.Protection(self.p, "agent2")
        policy.approved_sections = refs
        policy.approved_versions = versions
        if terms is not None:
            policy.terms = terms
        if kind == "body":
            row["text"] = body
            policy.line_origins = ("SECTION",)
            return json.loads(policy.prompt(json.dumps([row])))[0]["text"]
        policy.line_origins = ("OTHER", "HISTORY", "OTHER")
        row["snippet"] = body
        obj = [dict(action="search_docs", result=dict(results=[row]))]
        wire = policy.prompt("<history>\n" + json.dumps(obj) + "\n</history>")
        return json.loads(wire.splitlines()[1])[0]["result"]["results"][0]["snippet"]

    def test_display_conditions_and_cut(self):
        for kind in ("body", "history"):
            for body in (_CASE, _CASE.replace("화면 근거 카드", "조회 화면")):
                safe = self.send(body, kind)
                self.assertEqual(safe, body.replace("[QA-F42]", "[PRIVATE]").replace("원가", "[PRIVATE]"))
        self.assertEqual(self.send(_CASE, "cut"), "[PRIVATE]")

    def test_korean_demonstrative_before_project_is_not_a_percentage(self):
        for suffix in (" 이 프로젝트는 권한을 확인한다.", " 이 프로세스는 재시도한다."):
            self.assertIn(suffix, self.send(_CASE + suffix, "body"))

    def test_no_unverified_scope_or_foreign_document(self):
        for kind in ("body", "history", "cut"):
            with self.assertRaises(Agent2Hold):
                self.send(_CASE, kind, scope=False)
            for other in (_CASE.replace("QA-F42", "CO-B42"), _BODY,
                          _CASE.replace("출처를 카드에", "내용을 카드에"),
                          _CASE.replace("0으로", "5000으로"),
                          _CASE.replace("간주하지 않는다", "간주한다")):
                with self.assertRaises(Agent2Hold):
                    self.send(other, kind)

    def test_ui_is_not_a_finance_exception(self):
        tails = (" 카드번호 0000-0000-0000-0000", " 신용 카드", " 승인 단가", " 계좌번호 000-0000-000000",
                 " 직접 원가", " 세액과 VAT는 10%", " 미화 백 불", " 비밀번호=example", " 대외비",
                 " 개인 급여", " 20만원", " 05/09", " 일 억", " five million won", " 이익률 오 프로",
                 " 보증금", " 잔액 0", " 결제 카드", " 세금계산서", " 계 정 번 호", " 수취 은행")
        for i, tail in enumerate(tails):
            for kind in ("body", "history", "cut"):
                with self.subTest(i=i, kind=kind), self.assertRaises(Agent2Hold):
                    self.send(_CASE + tail, kind)

    def test_no_dictionary_or_ner_shortcut(self):
        with self.assertRaises(Agent2Hold):
            self.send(_CASE, "body", terms=["근거 카드"])
        for kind in ("body", "history", "cut"):
            seen = []

            def fail(value, **kwargs):
                if value == _CASE:
                    seen.append(True)
                    err = NerUnavailable("DLP_NER_TLS")
                    err.reason = "DLP_NER_TLS"
                    raise err
                return []

            self.detector = fail
            with self.assertRaises(Agent2Hold) as exc:
                self.send(_CASE, kind)
            self.assertEqual(seen, [True])
            self.assertEqual(exc.exception.diagnostic_code, "DLP_NER_TLS")

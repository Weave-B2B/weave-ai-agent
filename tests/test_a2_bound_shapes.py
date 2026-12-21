"""Synthetic controls for final protected copies. No transport."""
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2.agent import Cite
from app.agents.agent2.dlp_errors import Agent2Hold
from app.agents.agent2.financial_context import protect_context
from app.agents.mail_dlp import MailHold


class BoundShapes(unittest.TestCase):
    def setUp(self):
        self.project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=self.project, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({self.project: []}))
        for key, value in (("settings", cfg), ("detect", lambda *a, **k: [])):
            change = patch.object(ot, key, value)
            change.start()
            self.addCleanup(change.stop)

    def copy(self, body, extra=None, version="v2", history=False):
        p = ot.Protection(self.project, "agent2")
        ref = ("private-doc", "private-sec", body)
        p.approved_sections = frozenset({ref})
        p.approved_versions = {ref: version}
        row = dict(doc_id=ref[0], section_id=ref[1], doc_version="v2", **(extra or {}))
        row["snippet" if history else "text"] = body
        if history:
            p.line_origins = ("OTHER", "HISTORY", "OTHER")
            packet = [dict(action="search_docs", result=dict(results=[row]))]
            wire = p.prompt("<history>\n" + json.dumps(packet) + "\n</history>")
            safe = json.loads(wire.splitlines()[1])[0]["result"]["results"][0]
        else:
            p.line_origins = ("SECTION",)
            wire = p.prompt(json.dumps([row]))
            safe = json.loads(wire)[0]
        self.assertNotIn("private-doc", wire)
        self.assertNotIn("private-sec", wire)
        return p, safe

    def test_quote_belongs_to_one_transmitted_row(self):
        body = "견적서 Q-37 검색 기능을 포함한다."
        p, row = self.copy(body)
        other, _ = self.copy(body)
        ev = Cite(doc_id=row["doc_id"], section_id=row["section_id"], quote=row["text"],
                  role="basis", match_type="direct")
        self.assertNotIn("Q-37", ev.quote)
        self.assertEqual(p.restore(ev).quote, body)
        for policy, candidate in ((other, ev), (p, ev.model_copy(update={"section_id": "wrong"})),
                                  (p, ev.model_copy(update={"quote": ev.quote + " 추가"}))):
            with self.assertRaises(Agent2Hold):
                policy.restore(candidate)

    def test_feature_headers_preserve_negative_condition(self):
        source = ("## 조회 제한 [QA-F32]\n### 수정 제한 [QA-F33]\n"
                  "원가 열람 권한을 검증한다. 승인 전에는 제공하지 않는다.")
        for history in (False, True):
            _, row = self.copy(source, history=history)
            value = row["snippet" if history else "text"]
            self.assertEqual(value.count("[PRIVATE]"), 3)
            self.assertNotIn("QA-F", value)
            self.assertIn("승인 전에는 제공하지 않는다.", value)

    def test_article_header(self):
        body = "## 제17조 접근 제한 (C-49)\n원가 열람 권한을 확인한다."
        self.assertEqual(self.copy(body)[1]["text"],
                         "## 제17조 접근 제한 [PRIVATE]\n[PRIVATE] 열람 권한을 확인한다.")

    def test_amendment_header(self):
        data = ("## 변경 범위 [CO-D39]\n03/02 초안 680,000원은 승인되지 않았다. "
                "03/03 원계약 510,000원가 유지되고 03/04부터 추가 40,000원을 반영한다.")
        for history in (True, False):
            _, row = self.copy(data, history=history)
            safe = row["snippet" if history else "text"]
            self.assertIn("승인되지 않았다.", safe)
            self.assertIn("유지되고", safe)
            self.assertNotIn("CO-D39", safe)
            self.assertNotIn("000원", safe)
            self.assertEqual(safe.count("[AMOUNT_"), 3)

    def test_payment_article(self):
        source = ("## 제9조 계약 대금 및 청구 (C-28)\n공급가액 200,000원.\n"
                  "착수금 20% 40,000원 M1 설계 승인\n중도금 30% 60,000원 M2 검수 완료\n"
                  "잔금 50% 100,000원 M3 인수 완료")
        safe = self.copy(source)[1]["text"]
        self.assertNotIn("C-28", safe)
        self.assertNotIn("000원", safe)
        self.assertIn("M2 검수 완료", safe)
        self.assertEqual(safe.count("[AMOUNT_"), 4)
        for bad in ("(C-12345678)", "(C-28", "(C-28) 급여", "C-28)"):
            with self.assertRaises(Agent2Hold):
                self.copy(source.replace("(C-28)", bad))

    def test_header_cannot_authorize_risk(self):
        body = "## 관리 기능 [QP-F15]\n원가 열람 권한을 확인한다."
        for tail in (" 계좌번호 123456789012", " 급 여", " 마진 6%", " 기밀문서",
                     " 이백만원", " 배분 01/02", " 추가 [QP-F15]", " 세금계산서"):
            with self.assertRaises(Agent2Hold):
                self.copy(body + tail)
        for extra in ({"account": "123456789012"}, {"meta": {"card": "1234"}},
                      {"project_id": "unknown"}):
            with self.assertRaises(Agent2Hold):
                self.copy(body, extra=extra)
        with self.assertRaises(Agent2Hold):
            self.copy(body, version="stale")

    def test_changes_cannot_hide_ratios_or_accounts(self):
        source = ("## 수정 내역 [CO-L42]\n03/02 초안 680,000원은 승인되지 않았다. "
                  "03/03 원계약 510,000원가 유지되고 03/04부터 추가 40,000원을 반영한다.")
        for bad in (" 배분 04/17", " 일억 원", " 30%", " 급 여", " 손익 기밀",
                    " 카드번호 1234567812345678", " 계 좌 번 호 123456789012",
                    " 세금계산서", " 거래명세서", " 지급액 0"):
            with self.assertRaises(Agent2Hold):
                self.copy(source + bad, history=True)
        for bad in ("비율 03/03", "02/31", "3/3", "03/03%", "03 / 03"):
            with self.assertRaises(Agent2Hold):
                self.copy(source.replace("03/03", bad))

    def test_dictionary_and_detection_on_original(self):
        source = "## 제7조 관리 (C-22)\n원가 조회 권한을 검증한다."
        with self.assertRaises(MailHold):
            protect_context(source, ["C-22"], lambda _: [])
        seen = []
        with self.assertRaises(MailHold):
            protect_context(source, [], lambda x: seen.append(x) or [(0, 1, "PERSON")])
        self.assertEqual(seen, [source])
        with patch.object(ot, "detect", side_effect=RuntimeError("tls")):
            with self.assertRaises(Agent2Hold):
                self.copy(source)

    def test_incomplete_metadata_is_not_an_identifier(self):
        for code in ("[QA-F25", "[QA-F20000]", "[QA- F31]", "[QA-F31] 12%", "[QA-300000]"):
            with self.assertRaises(Agent2Hold):
                self.copy("## 조회 " + code + "\n원가 열람 권한을 확인한다.")

    def test_cost_allocation_distinction(self):
        body = ("## 제16조 비용 분담 (C-71)\n사용료는 고객 부담이며, "
                "설계 인건비와 구분한다. 면제 조건은 별도 확인한다.")
        _, row = self.copy(body)
        self.assertNotIn("인건비", row["text"])
        self.assertIn("고객 부담이며", row["text"])
        self.assertIn("구분한다.", row["text"])
        self.assertIn("면제 조건", row["text"])
        for value in (" 설계 인건비", " 급여", " 일억 원", " 마진", " 세금계산서",
                      " 사백 만원", " 300만원", " 비율 02/03", " 단가 미정", " 기밀"):
            with self.assertRaises(Agent2Hold):
                self.copy(body + value)
        for altered in ("인건비를 지급한다", "인건비와 구분하지 않는다", "인건비와 구분한"):
            with self.assertRaises(Agent2Hold):
                self.copy(body.replace("인건비와 구분한다.", altered))

    def test_non_numeric_payment_gate(self):
        body = ("## 별첨 3 납품 조건\n### 최종 검수 [Z-Q28]\n"
                "| 단계 | 산출물 | 조건 |\n| 확인 | M5 인수확인서 | 잔금 청구 조건 |")
        safe = self.copy(body)[1]["text"]
        self.assertNotIn("Z-Q28", safe)
        self.assertIn("M5 인수확인서", safe)
        self.assertIn("잔금 청구 조건", safe)
        for suffix in (" 마진", " 추가 5%", " 12/04", " 계좌번호 000000000000",
                       " 일억 원", " 급여 일만원", " 잔금 3,400원", " 지급액", " 1/2"):
            with self.assertRaises(Agent2Hold):
                self.copy(body + suffix)

    def test_guessed_private_fragment_cannot_be_cited(self):
        body = "## 제7조 접근 (C-86)\n원가 열람 권한을 확인한다. 보고서는 제외한다."
        p, row = self.copy(body)
        ev = Cite(doc_id=row["doc_id"], section_id=row["section_id"], quote="보고서는 제외한다.",
                  role="basis", match_type="direct")
        self.assertEqual(p.restore(ev).quote, ev.quote)
        self.assertEqual(p.restore(ev).doc_id, "private-doc")
        for quoted in ("원가 열람 권한", "[PRIVATE] 열람 권한", "보고서는 포함한다."):
            with self.assertRaises(Agent2Hold):
                p.restore(ev.model_copy(update={"quote": quoted}))

    def test_snippet_cannot_authorize_a_citation(self):
        p, row = self.copy("## 조회 [QA-F33]\n원가 조회 권한을 검증한다.", history=True)
        ev = Cite(doc_id=row["doc_id"], section_id=row["section_id"], quote="권한을 검증한다.",
                  role="basis", match_type="direct")
        with self.assertRaises(Agent2Hold):
            p.restore(ev)

    def test_distinction_mixed_amount_and_partials(self):
        source = "## 제6조 비용 (C-87)\n서비스료는 사용자 부담이고, 운영 인건비와 구분한다."
        self.assertIn("사용자 부담이고", self.copy(source)[1]["text"])
        for bad in (" 인 건 비", " 일 억 원", " 계좌 123456789012", " 12%", " 15/16", " 개인 급료"):
            with self.assertRaises(Agent2Hold):
                self.copy(source + bad)

    def test_duplicate_header_without_structure(self):
        source = "## 제5조 비용 (C-61)\n## 제6조 비용 (C-62)\n"
        with self.assertRaises(Agent2Hold):
            self.copy(source + "비용은 회사 부담이며, 설계 인건비와 구분한다.")

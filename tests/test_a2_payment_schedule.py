"""Synthetic schedule regressions, with the actual outbound guard and a stub NER."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2.dlp_errors import Agent2Hold
from app.agents.mail_dlp import MailHold
from app.integrations.mail_ner import NerUnavailable


ROWS = ("착수금 20% 2,000,000원 M1 계획서 승인",
        "중도금 30% 3,000,000원 M4 설계 서면 승인(계획 04/14)",
        "잔금 50% 5,000,000원 M6 인수 완료")
SCHEDULE = "\n".join(ROWS)


class PaymentSchedule(unittest.TestCase):
    def setUp(self):
        self.project = str(uuid4())
        config = SimpleNamespace(dlp_agent2_projects=self.project, dlp_agent3_projects=self.project,
                                 dlp_private_terms=json.dumps({self.project: []}), dlp_ner_tls_dir="")
        stub = patch.object(ot, "settings", config)
        stub.start()
        self.addCleanup(stub.stop)

    def policy(self, purpose="agent2"):
        policy = ot.Protection(self.project, purpose)
        policy.detect = lambda text: []
        return policy

    def render(self, text, field="text", approved=True, origin="SECTION", policy=None):
        policy = policy or self.policy()
        policy.approved_sections = frozenset({("doc", "sec", text)}) if approved else frozenset()
        policy.approved_versions = {k: "v1" for k in policy.approved_sections}
        policy.line_origins = (origin,)
        row = {"doc_id": "doc", "section_id": "sec", field: text}
        return json.loads(policy.prompt(json.dumps([row])))[0][field]

    def test_table_and_conditions(self):
        for line in (SCHEDULE, " | ".join(ROWS), " ".join(ROWS), SCHEDULE.replace(" ", "\n", 4)):
            expected = line
            for i, value in enumerate(("2,000,000원", "3,000,000원", "5,000,000원"), 1):
                expected = expected.replace(value, f"[AMOUNT_{i}]")
            self.assertEqual(self.render(line), expected)

    def test_includes_contract_total(self):
        safe = self.render("공급가액 10,000,000원.\n" + SCHEDULE)
        self.assertEqual(safe.count("[AMOUNT_"), 4)
        self.assertNotIn("000", safe)

    def test_must_be_complete_and_approved(self):
        policy = self.policy()
        self.render(SCHEDULE, policy=policy)
        for kw in ({"field": "snippet"}, {"field": "heading"}, {"origin": "HISTORY"},
                   {"origin": "REQUEST"}, {"approved": False}):
            with self.subTest(kw=kw), self.assertRaises(Agent2Hold):
                self.render(SCHEDULE, policy=policy, **kw)

    def test_untyped_or_inconsistent_numbers(self):
        for original, replacement in (("M1", "M7"), ("M4", "M1"), ("M4", "M14"),
                                      ("M4", "J4"), ("M4", "Ｍ４"), ("30%", "31%"),
                                      ("04/14", "02/30"), ("계획", "수수료"),
                                      ("2,000,000원", "2,000,000"), ("잔금", "잔 금"),
                                      ("중도금", "입금"), ("인수 완료", "인수 완료 70000"),
                                      ("M6", "M6 640000"), ("서면", "[AMOUNT_1] 서면")):
            with self.subTest(replacement=replacement), self.assertRaises(Agent2Hold):
                self.render(SCHEDULE.replace(original, replacement))

    def test_risky_siblings(self):
        for prefix in ("계좌번호 120-400-570012", "마진 17%", "인 건 비", "원가", "급여",
                       "기밀문서", "API Key: synthetic", "월별 700000", "비율 31%",
                       "보상비 일 원", "영업비밀 700,000원", "---", "기타 문장", "잔금 30~60만원", "수수료 1,00원", "대외비", "거래명세서"):
            with self.subTest(prefix=prefix), self.assertRaises(Agent2Hold):
                self.render(prefix + "\n" + SCHEDULE)

    def test_ner_original_and_tls(self):
        for code in ("DLP_NER_UNAVAILABLE", "DLP_NER_TLS"):
            p = self.policy()
            seen = []

            def fail(text):
                if text == SCHEDULE:
                    seen.append(True)
                    error = NerUnavailable(code)
                    error.reason = code
                    raise error
                return []

            p.detect = fail
            with self.assertRaises(Agent2Hold) as err:
                self.render(SCHEDULE, policy=p)
            self.assertEqual(err.exception.diagnostic_code, code)
            self.assertEqual(seen, [True])

    def test_dictionary_and_ner_overlap(self):
        p = self.policy()
        p.terms = ["M4"]
        with self.assertRaises(Agent2Hold):
            self.render(SCHEDULE, policy=p)
        p = self.policy()
        p.detect = lambda text: [(0, 3, "PERSON")] if text == SCHEDULE else []
        with self.assertRaises(Agent2Hold):
            self.render(SCHEDULE, policy=p)

    def test_no_agent3_or_request_exception(self):
        for purpose in ("agent2", "agent3"):
            with self.assertRaises(MailHold):
                self.policy(purpose).text(SCHEDULE)

    def test_markdown_header_and_totals(self):
        header = "| 단계 | 비율 | 공급가액 | 청구 선행 조건 |\n| --- | --- | --- | --- |"
        table = "\n".join("| " + " | ".join(row.split(" ", 3)) + " |" for row in ROWS)
        data = "공급가액 10,000,000원, 부가세 1,000,000원, 합계 11,000,000원.\n" + header + "\n" + table
        safe = self.render(data)
        self.assertEqual(safe.count("[AMOUNT_"), 6)
        self.assertIn("M4 설계 서면 승인(계획 04/14)", safe)
        self.assertNotIn(",000", safe)
        for prefix in ("사내 기밀", "계좌 10,000원", "매입가 5000원", "구매비 오 원", "입금처 11/12"):
            with self.assertRaises(Agent2Hold):
                self.render(prefix + " " + data)

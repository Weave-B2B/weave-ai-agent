"""Schedule layout regressions on synthetic, deliberately unidentifiable data."""
import unittest

from app.agents.agent2.payment_schedule import mask_schedule, schedule_shape
from app.agents.mail_dlp import MailHold

TABLE = (
    "| 단계 | 비율 | 공급가액 | 청구 선행 조건 |\n"
    "|:----|-----:|:------:|-----------------|\n"
    "| 착수금 | 20% | 20,000원 | M1 계획서 승인 |\n"
    "| 중도금 | 30% | 30,000원 | M3 MVP 후보 서면 승인(계획 04/14) |\n"
    "| 잔금 | 50% | 50,000원 | M7 인수확인서 및 인계 |"
)
INTRO = "제8조 계약대금 및 청구\nC-81\n공급가액 100,000원,\n부가세 10,000원, 합계 110,000원.\n"


class ScheduleStructures(unittest.TestCase):
    def test_approved_article_locators_and_alignment(self):
        for data in (TABLE, INTRO + TABLE, "C-23\n" + TABLE, TABLE.replace("|", " ")):
            self.assertEqual(schedule_shape(data), "MATCH")
            seen = []
            safe = mask_schedule(data, [], lambda value: seen.append(value) or [])
            self.assertEqual(seen, [data])
            self.assertNotIn("C-", safe)
            self.assertNotIn("000원", safe)
            self.assertEqual(safe.count("[AMOUNT_"), 6 if data.startswith("제") else 3)
            self.assertIn("M3 MVP 후보 서면 승인(계획 04/14)", safe)
            if "C-" in data:
                self.assertEqual(safe.count("[PRIVATE]"), 1)

    def test_wrapped_korean_cells(self):
        text = TABLE.replace("청구 선행 조건", "청구   선행\n조건").replace("M3 MVP 후보", "M 3  MVP\n후보")
        self.assertEqual(mask_schedule(text, [], lambda _: []).count("[AMOUNT_"), 3)

    def test_reject_untyped_component(self):
        for first, other in (
            ("C-81", "C-81999"), ("C-81", "계좌 1012345678"), ("계약대금", "급여"),
            ("제8조", "제8조 99"), ("M3", "M31"), ("----", "99----"),
            ("계획 04/14", "비율 01/02"), ("인수확인서", "원가"),
            ("C-81", "C-81 원가 45만원"), ("30%", "40%"),
            ("공급가액 100,000원", "공급가액 100,000"), ("서면", "개인 마진"),
        ):
            text = (INTRO + TABLE).replace(first, other)
            self.assertNotEqual(schedule_shape(text), "MATCH")
            self.assertIsNone(mask_schedule(text, [], lambda _: []))

    def test_inspect_original_locator(self):
        text = INTRO + TABLE
        self.assertIsNone(mask_schedule(text, ["C-81"], lambda _: []))
        with self.assertRaises(MailHold):
            mask_schedule(text, [], lambda t: [(0, 2, "PERSON")] if t == text else [])
        with self.assertRaises(RuntimeError):
            mask_schedule(text, [], lambda _: (_ for _ in ()).throw(RuntimeError("TLS")))

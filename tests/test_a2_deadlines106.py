"""Synthetic milestone table, including adversarial mixed-value controls."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2.dlp_errors import Agent2Hold
from app.agents.agent2 import tool_agent


_TABLE = """| 구분 | 기능 |
| --- | --- |
| 업무 | 승인 범위에서 단가 기준을 검토한다. |
| 조건 | 검토 기한을 확인한다. 03/12 UI/UX 및 04/20 QA 마감 일정에 맞춰 작업 계획을 검토한다. 공수와 금액을 검토한다. |
| 제한 | 승인 전에는 제공하지 않는다. |
| 권한 | 원가 열람 권한을 확인한다. |
| 개발 추적 | UI-45 · W03 |"""


class Deadline106(unittest.TestCase):
    def setUp(self):
        self.project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=self.project, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({self.project: []}), protects=lambda *a: True)
        for key, obj in (("settings", cfg), ("detect", lambda *a, **kw: [])):
            change = patch.object(ot, key, obj)
            change.start()
            self.addCleanup(change.stop)

    def send(self, text, cut=False, stale=False):
        ref = ("doc", "sec", text)
        p = ot.Protection(self.project, "agent2")
        p.approved_sections = frozenset({ref})
        p.approved_versions = {ref: "old" if stale else "v2"}
        row = dict(doc_id="doc", section_id="sec", doc_version="v2")
        if cut:
            usage = SimpleNamespace(project=self.project, approved_sections=p.approved_sections,
                                    approved_versions=p.approved_versions, diagnostics=None,
                                    record_hold=lambda *args: None)
            source = dict(row, project_id=self.project, text=text)
            row["snippet"] = text[:36]
            with patch.object(tool_agent, "sections", return_value={ref[:2]: source}):
                tool_agent.ToolAgent2._check_excerpts(dict(results=[row]), {"doc"}, usage, "search_docs")
            return row["snippet"]
        p.line_origins = ("SECTION",)
        return json.loads(p.prompt(json.dumps([dict(row, text=text)])))[0]["text"]

    def test_bound_deadlines(self):
        safe = self.send(_TABLE)
        for part in ("03/12 UI/UX", "04/20 QA", "승인 전에는 제공하지 않는다.", "공수와 금액을 검토한다."):
            self.assertIn(part, safe)
        for part in ("원가", "UI-45"):
            self.assertNotIn(part, safe)
        self.assertEqual(self.send(_TABLE, cut=True), "[PRIVATE]")

    def test_invalid_or_financial(self):
        variants = [_TABLE.replace("03/12", value) for value in ("03/32", "04/31", "05/30", "03/12%", "2/3")]
        variants += [_TABLE.replace("UI/UX", "USD/EUR"), _TABLE.replace("마감", "배분"),
                     _TABLE.replace("단가 기준", "단가 백만 원"), _TABLE.replace("일정", "금리")]
        variants += [_TABLE.replace("승인 전", value + " 승인 전") for value in
                     ("원가", "세액 10%", "수수료", "계좌번호", "마진", "급여", "오 프로", "five dollars",
                      "일억", "십만", "계좌 123456789", "기밀 문서", "금액은 삼천", "카드번호", "단가: 700")]
        for cut in (True, False):
            with self.assertRaises(Agent2Hold):
                self.send(_TABLE, cut, stale=True)
            for i, body in enumerate(variants):
                with self.subTest(i=i, cut=cut), self.assertRaises(Agent2Hold):
                    self.send(body, cut)

    def test_mixed_table_is_not_a_release_rule(self):
        for value in ("이익률과 판매가 및 세액", "VAT 적용률", "카드 결제", "분할 비율",
                      "비공개 단가", "적용 환율", "대금", "수익률", "원가 조회 권한을 확인한다.",
                      "profit", "ten bucks", "commission", "보상금", "기본급", "연봉", "예산", "기밀", "수익 배당", "세전 이익", "영업 손실", "통장 명의"):
            for cut in (True, False):
                with self.subTest(cut=cut), self.assertRaises(Agent2Hold):
                    self.send(_TABLE.replace("승인 전", value + " 승인 전"), cut)

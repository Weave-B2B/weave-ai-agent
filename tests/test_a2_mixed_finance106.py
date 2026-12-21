"""Synthetic regressions for full-section exceptions. No external calls."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2.dlp_errors import Agent2Hold

_HEADERS = (
    "## 제15조 사용료 비용 분담 (C-15)\n사용료는 구매자 부담이며, 설계 인건비와 구분한다.",
    "## 별첨 1 인수 심사\n### 인수 검수 [XX-Q05]\n"
    "| 단계 | 확인 | 조건 |\n| 인수 | M3 인수확인서 | 잔금 청구 조건 |",
    "## 제20조 접근 통제 (C-20)\n원가 열람 권한을 검증한다.",
)
_WORD_VALUES = (
    "총 공사대금은 미화 백 불.", "매입대금: five million won.", "연이율 오 프로.",
    "은행 계정번호는 일이삼사오육칠팔구영.", "대출 비중은 삼 할.", "성과급 백.",
)


class MixedFinance106(unittest.TestCase):
    def setUp(self):
        self.project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=self.project, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({self.project: []}))
        for key, value in (("settings", cfg), ("detect", lambda *a, **k: [])):
            change = patch.object(ot, key, value)
            change.start()
            self.addCleanup(change.stop)

    def outbound(self, body, history):
        policy = ot.Protection(self.project, "agent2")
        ref = ("d", "s", body)
        policy.approved_sections = frozenset({ref})
        policy.approved_versions = {ref: "v2"}
        row = dict(doc_id="d", section_id="s", doc_version="v2")
        if history:
            row["snippet"] = body
            policy.line_origins = ("OTHER", "HISTORY", "OTHER")
            packet = [dict(action="search_docs", result=dict(results=[row]))]
            return policy.prompt("<history>\n" + json.dumps(packet) + "\n</history>")
        row["text"] = body
        policy.line_origins = ("SECTION",)
        return policy.prompt(json.dumps([row]))

    def test_nonfinancial_controls(self):
        for i, header in enumerate(_HEADERS):
            for history in (True, False):
                with self.subTest(header=i, history=history):
                    self.assertIn("[PRIVATE]", self.outbound(header, history))

    def test_no_mixed_value_exemption(self):
        for i, header in enumerate(_HEADERS):
            for history in (True, False):
                for j, suffix in enumerate(_WORD_VALUES):
                    with self.subTest(i=i, j=j, history=history), self.assertRaises(Agent2Hold):
                        self.outbound(header + " " + suffix, history)

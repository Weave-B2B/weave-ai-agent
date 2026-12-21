"""No response is needed to reject an invalid request in all three modes."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2 import agent, tool_agent
from app.agents.agent2.dlp_errors import Agent2Hold
from app.agents.agent2.hold_counts import Prompt

_BAD = """| 구분 | 기능 |
| --- | --- |
| 업무 | 승인 범위에서 단가 기준은 서른 원이다. |
| 조건 | 계획을 검토한다. 03/12 UI/UX 및 04/20 QA 마감 일정에 맞춰 공수와 금액을 검토한다. |
| 제한 | 승인 전에는 제공하지 않는다. |
| 권한 | 원가 열람 권한을 확인한다. |
| 개발 추적 | UI-45 · W03 |"""


class EarlyWire107(unittest.TestCase):
    def exercise(self, mode):
        project = str(uuid4())
        settings = SimpleNamespace(dlp_agent2_projects=project, dlp_ner_tls_dir="",
                                   dlp_private_terms=json.dumps({project: []}), protects=lambda *a: True)
        cases = [
            (_BAD, {}, "DLP_FINANCIAL_REVIEW"),
            ("조회 기능을 포함한다.", {"doc_version": "old"}, "DLP_SECTION_SCOPE"),
            ("조회 기능을 포함한다.", {"project_id": "other"}, "DLP_SECTION_SCOPE"),
            ("조회 기능을 포함한다.", {"projectId": "other"}, "DLP_SECTION_SCOPE"),
        ]
        for i, (body, override, code) in enumerate(cases):
            with self.subTest(i=i), patch.object(ot, "settings", settings), patch.object(ot, "detect", return_value=[]):
                row = dict(doc_id="doc", section_id="sec", doc_version="v2", text=body)
                row.update(override)
                usage = agent._Usage(project)
                usage.approved_versions = {("doc", "sec", body): "v2"}
                usage.approved_sections = frozenset(usage.approved_versions)
                complete = Mock(side_effect=AssertionError("blocked before model"))
                model = SimpleNamespace(complete_structured=complete)
                if mode == "fixed":
                    schema, name = agent.Judgment, "submit_judgment"
                    runner = agent.LlmAgent2(model, use_hints=False)
                    prompt = Prompt(["<candidates>", json.dumps([row]), "</candidates>"], {1:"SECTION"})
                else:
                    schema, name = ((tool_agent.AgentStep, "choose_next_action") if mode == "single" else
                                    (tool_agent.AgentSteps, "choose_next_actions"))
                    runner = tool_agent.ToolAgent2(model, use_hints=False)
                    prompt = runner._observation("조회", "요청", [], {0: row}, [], 1)
                with self.assertRaises(Agent2Hold) as caught:
                    runner._ask("", prompt, schema, name, usage)
                complete.assert_not_called()
                self.assertEqual(caught.exception.diagnostic_code, code)

    def test_fixed(self):
        self.exercise("fixed")

    def test_single(self):
        self.exercise("single")

    def test_multi(self):
        self.exercise("multi")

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

_ACCESS = "원가 조회 권한을 확인한다."
_AMEND = ("03/01 초안 830,000원은 승인되지 않았다. 03/06 원계약 700,000원가 유지되고 "
          "03/08부터 추가 80,000원을 반영한다.")
_PAY = ("상여금은 기본급의 절반이다.", "야간 수당은 기본급의 두 배다.")


class CompensationWire112(unittest.TestCase):
    def exercise(self, mode):
        project = str(uuid4())
        settings = SimpleNamespace(dlp_agent2_projects=project, dlp_ner_tls_dir="",
                                   dlp_private_terms=json.dumps({project: []}), protects=lambda *a: True)
        cases = [base + " " + pay for base in (_ACCESS, _AMEND) for pay in _PAY]
        vectors = [({}, body) for body in cases]
        vectors.extend([
            ({"heading": "상여금 산정 기준"}, "기준액의 절반이다."),
            ({"heading": "Bonus"}, "One third of the standard amount."),
            ({}, "The bonus equals one third of annual earnings."),
        ])
        for i, (extra, body) in enumerate(vectors):
            with self.subTest(i=i), patch.object(ot, "settings", settings), patch.object(ot, "detect", return_value=[]):
                row = dict(doc_id="doc", section_id="sec", doc_version="v2", text=body, **extra)
                usage = agent._Usage(project)
                usage.approved_versions = {("doc", "sec", body): "v2"}
                usage.approved_sections = frozenset(usage.approved_versions)
                complete = Mock(side_effect=AssertionError("blocked before model"))
                model = SimpleNamespace(complete_structured=complete)
                if mode == "fixed":
                    schema, name = agent.Judgment, "submit_judgment"
                    runner = agent.LlmAgent2(model, use_hints=False)
                    prompt = Prompt(["<candidates>", json.dumps([row]), "</candidates>"], {1: "SECTION"})
                else:
                    schema, name = ((tool_agent.AgentStep, "choose_next_action") if mode == "single" else
                                    (tool_agent.AgentSteps, "choose_next_actions"))
                    runner = tool_agent.ToolAgent2(model, use_hints=False)
                    prompt = runner._observation("조회", "요청", [], {0: row}, [], 1)
                with self.assertRaises(Agent2Hold) as caught:
                    runner._ask("", prompt, schema, name, usage)
                complete.assert_not_called()
                self.assertIs(type(caught.exception), Agent2Hold)
                self.assertEqual(caught.exception.diagnostic_code, "DLP_FINANCIAL_REVIEW")

    def test_fixed(self):
        self.exercise("fixed")

    def test_single(self):
        self.exercise("single")

    def test_multi(self):
        self.exercise("multi")

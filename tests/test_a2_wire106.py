"""Round-trip the protected request through real Agent 2 response schemas."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2 import agent, tool_agent
from app.agents.agent2.dlp_errors import Agent2Hold
from app.agents.agent2.hold_counts import Prompt


class Wire106(unittest.TestCase):
    def exercise(self, mode):
        project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=project, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({project: []}), protects=lambda *a: True)
        sentence = "승인 전에는 제공하지 않는다."
        body = "견적서 Q-84 안내 synthetic@example.invalid " + sentence
        rows = [dict(doc_id="internal-document", section_id=key, doc_version="v2", text=text)
                for key, text in (("internal-first", body), ("internal-second", "검색을 지원한다."))]
        usage = agent._Usage(project)
        usage.approved_versions = {(r["doc_id"], r["section_id"], r["text"]): "v2" for r in rows}
        usage.approved_sections = frozenset(usage.approved_versions)
        if mode == "fixed":
            tag, schema, name = "candidates", agent.Judgment, "submit_judgment"
            prompt = Prompt(["<candidates>", json.dumps(rows), "</candidates>"], {1: "SECTION"})
        else:
            tag = "read_sections"
            schema, name = ((tool_agent.AgentStep, "choose_next_action") if mode == "single" else
                            (tool_agent.AgentSteps, "choose_next_actions"))
            prompt = tool_agent.ToolAgent2._observation("검토", "요청", [], dict(enumerate(rows)), [], 1)

        def respond(*, user, schema, **kwargs):
            for secret in ("internal-document", "internal-first", "internal-second", "Q-84", "synthetic@"):
                self.assertNotIn(secret, user)
            row, other = json.loads(user.split("<" + tag + ">\n")[1].splitlines()[0])
            safe = row["text"]
            self.assertIn(sentence, safe)
            self.assertIn("[EMAIL]", safe)
            alias = safe.split()[1]
            quote = {"wrong": sentence, "invented": "승인 전에는 제공한다.", "token": "[EMAIL]",
                     "partial": "견적서 " + alias[:-1], "ok": sentence, "ref": "견적서 " + alias}[case]
            cite = dict(doc_id=row["doc_id"], section_id=(other if case == "wrong" else row)["section_id"],
                        role="basis", match_type="direct", quote=quote)
            result = dict(sufficient=True, next_queries=[], label="unclear", evidence=[cite],
                          rationale="검토", evidence_level="medium", missing_info=[], uncertainties=[],
                          approved_change_ref=None, question=None)
            action = dict(action="submit_judgment", judgment=result)
            if mode == "single":
                result = dict(thought="검토", **action)
            elif mode == "multi":
                result = dict(thought="검토", actions=[action])
            return SimpleNamespace(parsed=schema.model_validate(result), latency_ms=0, label="mock",
                                   usage=SimpleNamespace(input_tokens=0, output_tokens=0))

        cls = agent.LlmAgent2 if mode == "fixed" else tool_agent.ToolAgent2
        runner = cls(SimpleNamespace(complete_structured=respond), use_hints=False)
        with patch.object(ot, "settings", cfg), patch.object(ot, "detect", return_value=[]):
            for case in ("ok", "ref", "wrong", "invented", "token", "partial"):
                with self.subTest(case=case):
                    if case not in ("ok", "ref"):
                        with self.assertRaises(Agent2Hold) as held:
                            runner._ask("", prompt, schema, name, usage)
                        self.assertEqual(held.exception.diagnostic_code, "DLP_INSPECTION")
                        continue
                    result = runner._ask("", prompt, schema, name, usage)
                    if mode == "multi":
                        result = result.actions[0]
                    if mode != "fixed":
                        result = result.judgment
                    citation, = result.evidence
                    self.assertIsInstance(citation, agent.Cite)
                    self.assertEqual((citation.doc_id, citation.section_id), ("internal-document", "internal-first"))
                    self.assertEqual(citation.quote, sentence if case == "ok" else "견적서 Q-84")

    def test_fixed(self):
        self.exercise("fixed")

    def test_single(self):
        self.exercise("single")

    def test_multi(self):
        self.exercise("multi")

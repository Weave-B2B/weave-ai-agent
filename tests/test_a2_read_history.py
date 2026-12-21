"""Synthetic regression suite for Agent 2's outbound read history."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2.dlp_errors import Agent2Hold
from app.agents.agent2.hold_counts import Prompt
from app.integrations.mail_ner import NerUnavailable

DOC, SEC = "docsynthetic", "paragraphd"
REF = f"{DOC}:{SEC}"
QUOTE = "보고서 엑셀 다운로드 기능은 제외한다."


class ReadHistory(unittest.TestCase):
    def setUp(self):
        self.a, self.b = str(uuid4()), str(uuid4())
        config = SimpleNamespace(dlp_agent2_projects=f"{self.a},{self.b}",
                                 dlp_agent3_projects=f"{self.a},{self.b}",
                                 dlp_private_terms=json.dumps({self.a: [], self.b: []}),
                                 dlp_ner_tls_dir="")
        for key, value in (("settings", config), ("detect", lambda *a, **k: [])):
            override = patch.object(ot, key, value)
            override.start()
            self.addCleanup(override.stop)

    def render(self, refs, pairs=((DOC, SEC),), *, project=None, note=None,
               diagnostics=False, origin="HISTORY", approved=True, action="get_section",
               policy=None, section_origin="SECTION", extra=()):
        rows = [dict(doc_id=d, section_id=s, text=QUOTE) for d, s in pairs]
        args = (dict(doc_id=pairs[0][0], section_id=pairs[0][1]) if len(pairs) == 1
                else dict(section_refs=[f"{d}:{s}" for d, s in pairs]))
        result = dict(read=refs)
        if note is not None:
            result["note"] = note
        history = [dict(action=action, args=args, result=result)]
        msg = Prompt(["<read_sections>", json.dumps(rows), "</read_sections>", "",
                      "<history>", json.dumps(history), "</history>"],
                     {1: section_origin, 5: origin})
        p = policy or ot.Protection(project or self.a, "agent2")
        p.line_origins = msg.origins
        p.collect_financial_hint = diagnostics
        p.approved_sections = frozenset((d, s, QUOTE if approved else "다른 내용") for d, s in (*pairs,*extra))
        wire = p.prompt(msg)
        for pair in pairs:
            for marker in pair:
                self.assertFalse(marker in wire)
        data = json.loads(wire.splitlines()[1])
        event = json.loads(wire.splitlines()[5])[0]
        self.assertTrue(all(v["text"] == QUOTE for v in data))
        return data, event

    def test_request_local(self):
        aliases = []
        for project, diag in [(self.a, False), (self.b, False), (self.a, True)]:
            rows, event = self.render([REF], project=project, diagnostics=diag)
            d, s = rows[0]["doc_id"], rows[0]["section_id"]
            self.assertTrue(d != s and d.startswith("ref") and s.startswith("ref"))
            self.assertEqual(event["args"], dict(doc_id=d, section_id=s))
            self.assertEqual(event["result"]["read"], [f"{d}:{s}"])
            aliases.append((d,s))
        self.assertTrue(all(len(set(column)) == 3 for column in zip(*aliases)))

    def test_batch_order(self):
        pairs = ((DOC, SEC), ("docother","paragraphe"))
        rows, event = self.render([f"{d}:{s}" for d,s in reversed(pairs)],pairs)
        refs = [r["doc_id"]+":"+r["section_id"] for r in rows]
        self.assertEqual(event["args"]["section_refs"],refs)
        self.assertEqual(event["result"]["read"],refs[::-1])

    def test_scalar_and_uuid(self):
        for d,s in [(DOC, SEC), (str(uuid4()), SEC), (str(uuid4()), str(uuid4()))]:
            rows, event = self.render(d+":"+s,((d,s),))
            self.assertEqual(event["result"]["read"],rows[0]["doc_id"]+":"+rows[0]["section_id"])

    def test_ambiguous_pair(self):
        with self.assertRaises(Agent2Hold):
            self.render(["alpha:beta:charlie"],(("alpha:beta","charlie"),("alpha","beta:charlie")))

    def test_cross_pair(self):
        with self.assertRaises(Agent2Hold):
            self.render([DOC+":paragraphe"], ((DOC,SEC),("docother","paragraphe")))

    def test_prior_project(self):
        self.render([REF])
        with self.assertRaises(Agent2Hold):
            self.render([REF],(("docother","paragraphe"),),project=self.b)

    def test_not_read(self):
        with self.assertRaises(Agent2Hold):
            self.render(["docother:other"],extra=(("docother","other"),))

    def test_read_without_approval(self):
        with self.assertRaises(Agent2Hold):
            self.render([REF],approved=False)

    def test_untrusted_heading(self):
        with self.assertRaises(Agent2Hold):
            self.render([REF],section_origin="REQUEST")

    def test_untrusted_history(self):
        with self.assertRaises(Agent2Hold):
            self.render([REF],origin="REQUEST")

    def test_wrong_action(self):
        with self.assertRaises(Agent2Hold):
            self.render([REF],action="search_docs")

    def test_neighbor_hold(self):
        with self.assertRaises(Agent2Hold) as e:
            self.render([REF],note="인건비 437만원")
        self.assertEqual(e.exception.diagnostic_code,"DLP_FINANCIAL_REVIEW")

    def test_inside_read_hold(self):
        with self.assertRaises(Agent2Hold) as e:
            self.render([REF+" 원가"])
        self.assertEqual(e.exception.diagnostic_code,"DLP_FINANCIAL_REVIEW")

    def test_neighbor_redaction(self):
        _, event = self.render([REF],note="문의처 synthetic@example.test")
        self.assertIn("[EMAIL]",event["result"]["note"])
        self.assertNotIn("synthetic@",event["result"]["note"])

    def test_ner_failure_inside_read(self):
        for code in ("DLP_NER_UNAVAILABLE","DLP_NER_TLS"):
            p = ot.Protection(self.a,"agent2")
            def fail(text):
                if text == REF:
                    error = NerUnavailable(code)
                    error.reason = code
                    raise error
                return []
            p.detect = fail
            with self.assertRaises(Agent2Hold) as e:
                self.render([REF],policy=p)
            self.assertEqual(e.exception.diagnostic_code,code)

    def test_no_global_read_alias(self):
        for purpose in ("agent2","agent3"):
            policy = ot.Protection(self.a,purpose)
            policy.line_origins = ("REQUEST",)
            data = dict(read=["보고서 조회"],note="검색 요청")
            self.assertEqual(json.loads(policy.prompt(json.dumps(data))),data)

    def test_bad_shapes(self):
        for i, refs in enumerate([[DOC],[DOC+":"],[":"+SEC],[REF+":extra"],["unseen:other"],
                                  [REF,"unseen:other"], [None],[[REF]], [REF+"\u200b"], {}, None,
                                  [REF+" trailing"],[REF+"\n원가"],[REF+" 인건비"]]):
            with self.subTest(index=i), self.assertRaises(Agent2Hold):
                self.render(refs)

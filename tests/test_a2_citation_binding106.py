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


class EvidenceBinding(unittest.TestCase):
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


    @staticmethod
    def cite(row, quote):
        return Cite(doc_id=row["doc_id"], section_id=row["section_id"], quote=quote,
                    role="basis", match_type="direct")

    def test_safe_body_with_nonfinancial_ratio_heading(self):
        body = "조회 기능을 포함한다."
        for heading in ("분석 성공 비율", None):
            with self.subTest(heading=heading):
                p, row = self.copy(body, extra={"heading": heading})
                self.assertEqual(p.restore(self.cite(row,body)).quote, body)

    def test_mismatched_scope_never_eligible(self):
        body = "조회 기능을 포함한다."
        for extra in ({"project_id":"someone-else"}, {"docVersion":"other"},
                      {"document_version_id":"other"}, {"projectId":"other"}):
            with self.subTest(field=list(extra)), self.assertRaises(Agent2Hold):
                p, row = self.copy(body,extra=extra)
                p.restore(self.cite(row,body))
        with self.assertRaises(Agent2Hold):
            p, row = self.copy(body,version="stale")
            p.restore(self.cite(row,body))

    def test_unindexed_masking_tokens_and_fragments_must_not_be_evidence(self):
        cases = (("이메일 fake@example.invalid 기준을 적용한다.", "[EMAIL]", "MAIL"),
                 ("전화 010-0000-0000 기준을 적용한다.", "[PHONE]", "PHON"))
        for text, token, part in cases:
            p, row = self.copy(text)
            self.assertIn(token, row["text"])
            for quote in (part, token+" 기준을 적용한다."):
                with self.subTest(kind=token), self.assertRaises(Agent2Hold):
                    p.restore(self.cite(row,quote))
            valid="기준을 적용한다."
            self.assertEqual(p.restore(self.cite(row,valid)).quote, valid)

    def test_partial_and_detached_q_aliases_must_not_restore(self):
        original = "견적서 Q-37 검색 기능을 포함한다."
        p, row = self.copy(original)
        safe = row["text"]
        self.assertNotIn("Q-37", safe)
        alias = safe.split()[1]
        self.assertTrue(alias.startswith(p.prefix) and alias.endswith("_"))
        good = self.cite(row, safe)
        self.assertEqual(p.restore(good).quote, original)
        exact = self.cite(row, "견적서 " + alias)
        self.assertEqual(p.restore(exact).quote, "견적서 Q-37")
        for idx, quote in enumerate((alias, alias + " 검색 기능을 포함한다.", "견적서 " + alias[:-1],
                                      "견적서 " + alias[:-2], alias[1:] + " 검색 기능을 포함한다.",
                                      "견적서 Q-37", "견적서 " + alias + " 제공")):
            with self.subTest(idx=idx), self.assertRaises(Agent2Hold):
                p.restore(self.cite(row,quote))
        for key in ("doc_id","section_id"):
            with self.subTest(key=key), self.assertRaises(Agent2Hold):
                p.restore(good.model_copy(update={key:"other"}))
        other,_ = self.copy(original)
        with self.assertRaises(Agent2Hold):
            other.restore(good)

    def test_ner_placeholders_are_not_evidence(self):
        label = "표본이름"
        source = label + " 항목은 별도 검토한다."
        with patch.object(ot, "detect", lambda text, **kw: [(0,len(label),"PERSON")] if text == source else []):
            p,row = self.copy(source)
        self.assertIn("[PERSON]", row["text"])
        for quote in ("[PERSON] 항목은 별도 검토한다.","SON]", "PERS"):
            with self.assertRaises(Agent2Hold):
                p.restore(self.cite(row, quote))
        self.assertEqual(p.restore(self.cite(row, "별도 검토한다.")).quote, "별도 검토한다.")

    def test_private_marker_and_amount_are_not_citations(self):
        source = "원계약 410,000원가 유지된다."
        p,row = self.copy(source)
        self.assertIn("[AMOUNT_1]", row["text"])
        for quote in ("[AMOUNT_1]", "원계약 [AMOUNT_1]가 유지된다.", "AMOUNT", "1]가 유지된다."):
            with self.assertRaises(Agent2Hold):
                p.restore(self.cite(row,quote))
        p,row = self.copy("원가 열람 권한을 확인한다.")
        self.assertIn("[PRIVATE]", row["text"])
        for quote in ("[PRIVATE]", "PRIVATE", "VATE] 열람 권한"):
            with self.assertRaises(Agent2Hold):
                p.restore(self.cite(row,quote))

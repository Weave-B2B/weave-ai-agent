"""Synthetic, network-free tests for source-bound financial evidence."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2 import tool_agent
from app.agents.agent2.dlp_errors import Agent2Hold
from app.agents.mail_dlp import MailHold, mask_mail
from app.integrations.mail_ner import NerUnavailable


ACCESS = "관리자에게 원가 조회 권한을 부여한다."
EDGE = "권한을 검증한다. 외부 쓰기·내부 원가 등은 별도 허용 범위를 확인한다."
AMEND = ("04/01 초안 830,000원은 승인되지 않았다. 04/02 원계약 700,000원가 유지되고 "
         "04/03부터 추가 80,000원을 반영한다. 내보내기는 제외한다.")


class FinancialContext(unittest.TestCase):
    def setUp(self):
        self.project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=self.project, dlp_agent3_projects=self.project,
                              dlp_private_terms=json.dumps({self.project: []}), dlp_ner_tls_dir="",
                              protects=lambda purpose, project: True)
        for k, v in (("settings", cfg), ("detect", lambda *a, **kw: [])):
            override = patch.object(ot, k, v)
            override.start()
            self.addCleanup(override.stop)

    def send(self, text, *, field="text", policy=None, approved=None, role=None,
             action="search_docs", heading="history", extra=None):
        p = policy or ot.Protection(self.project, "agent2")
        row = dict(doc_id="d", section_id="s", **{field: text})
        if extra:
            row.update(extra)
        p.approved_sections = frozenset({("d", "s", text)}) if approved is None else approved
        p.approved_versions = {k: "v1" for k in p.approved_sections}
        if field == "snippet":
            msg = [dict(action=action, result=dict(results=[row]))]
            p.line_origins = ("OTHER", role or "HISTORY", "OTHER")
            wire = p.prompt("<"+heading+">\n"+json.dumps(msg)+"\n</history>")
            return json.loads(wire.splitlines()[1])[0]["result"]["results"][0][field]
        p.line_origins = (role or "SECTION",)
        return json.loads(p.prompt(json.dumps([row])))[0][field]

    def test_access_predicate_kept(self):
        for text in (ACCESS, EDGE, "내부 원가는 권한자만 조회한다.",
                     "내부 원가는 권한자만 조회하 며 자료를 분리한다."):
            for field in ("text", "snippet"):
                self.assertEqual(self.send(text, field=field), text.replace("원가", "[PRIVATE]"))

    def test_change_order_preserves_conditions(self):
        expected = AMEND
        for i, val in enumerate(("830,000원", "700,000원", "80,000원"), 1):
            expected = expected.replace(val, f"[AMOUNT_{i}]")
        for field in ("text", "snippet"):
            for action in ("search_docs", "find_same_items"):
                self.assertEqual(self.send(AMEND, field=field, action=action), expected)

    def test_just_particle(self):
        self.assertEqual(self.send("원계약 100만원가 유지된다."), "원계약 [AMOUNT_1]가 유지된다.")

    def test_trace_cell_hidden(self):
        row = "| 접근 경계 | " + EDGE + " |\n| 개발 추적 | ITEM-31·33 · W12·W13 |"
        safe = self.send(row)
        self.assertNotIn("ITEM", safe)
        self.assertEqual(safe.count("[PRIVATE]"), 2)
        self.assertIn("별도 허용 범위", safe)

    def test_unapproved_sources(self):
        for text in (ACCESS, AMEND):
            for mismatch in (("z", "s", text), ("d", "z", text), ("d", "s", text+" 추가")):
                for field in ("text", "snippet"):
                    with self.subTest(field=field), self.assertRaises(Agent2Hold):
                        self.send(text, approved=frozenset({mismatch}), field=field)

    def test_do_not_trust_lookalike(self):
        for kw in (dict(field="heading"), dict(field="quote"), dict(role="ITEM"),
                   dict(field="snippet", role="REQUEST"), dict(field="snippet", heading="fake"),
                   dict(field="snippet", action="get_section"), dict(field="snippet", action="other")):
            with self.subTest(kw=kw), self.assertRaises(Agent2Hold):
                self.send(ACCESS, **kw)

    def test_cache_isolation(self):
        for first_approved in (True, False):
            p = ot.Protection(self.project, "agent2")
            for valid in (first_approved, not first_approved):
                if valid:
                    self.assertIn("[PRIVATE]", self.send(ACCESS, policy=p))
                else:
                    with self.assertRaises(Agent2Hold):
                        self.send(ACCESS, approved=frozenset(), policy=p)

    def test_account_and_mixed_values(self):
        for text in (ACCESS, EDGE, AMEND):
            for extra in (" 계좌번호 120-400-570012", " 인건비 437만원", " 원가 10",
                          " 급 여 300", " 비밀번호=sample", " 영업 마진 17%", " 원 가", " 이익률",
                          " 거래명세서", " 기밀 문서", " 대외비", " 5000000", " ３３３", " 5%",
                          " 5 유로", " / 약 칠백만원", " 원\u200b가", " 1,2원", " API key=notreal"):
                for field in ("text", "snippet"):
                    with self.subTest(extra=extra, field=field), self.assertRaises(Agent2Hold):
                        self.send(text+extra, field=field)

    def test_other_untyped_finance(self):
        for text in ("원가 관리 화면을 추가한다.", "원가 450만원", "원가는 조회한다.",
                     "프로젝트 원가 조회 권한을 부여한다. 실제 금액은 750000",
                     "계약 300만원가 유지된다.", "원계약 100원가 보인다.", "원계약 30~50만원가 유지된다.",
                     "원계약 15,00원가 유지된다.", "원계약 300,000원가 유지된다. 9/31부터 적용한다.",
                     "원계약 100원가 유지된다. [AMOUNT_1]", "원계약 100원가 유지된다. 단가: 300"):
            with self.subTest(text=text), self.assertRaises(Agent2Hold):
                self.send(text)

    def test_other_fields_must_still_pass(self):
        for extra in (dict(heading="원가 10만 원"), dict(cost={"unit": "급여"}),
                      dict(note="계좌 번호 000-000-00000"), dict(other=["인", "건비"])):
            with self.subTest(extra=extra), self.assertRaises(Agent2Hold):
                self.send(EDGE, extra=extra)

    def test_ner_and_tls_on_original(self):
        for text in (EDGE, AMEND):
            for code in ("DLP_NER_UNAVAILABLE", "DLP_NER_TLS"):
                p = ot.Protection(self.project, "agent2")
                called = []

                def fail(value):
                    if value == text:
                        called.append(True)
                        e = NerUnavailable(code)
                        e.reason = code
                        raise e
                    return []

                p.detect = fail
                with self.assertRaises(Agent2Hold) as err:
                    self.send(text, policy=p)
                self.assertEqual(err.exception.diagnostic_code, code)
                self.assertEqual(called, [True])

    def test_private_terms_and_overlaps(self):
        for text in (ACCESS, AMEND):
            p = ot.Protection(self.project, "agent2")
            p.terms = ["원가"]
            with self.assertRaises(Agent2Hold):
                self.send(text, policy=p)
            p.terms = []
            p.detect = lambda value: [(0, 2, "PERSON")]
            with self.assertRaises(Agent2Hold):
                self.send(text, policy=p)

    def test_other_purposes_unchanged(self):
        for text in (ACCESS, AMEND):
            with self.assertRaises(MailHold):
                mask_mail("", text, [], lambda _: [], 6000)
            with self.assertRaises(MailHold):
                ot.Protection(self.project, "agent3").text(text, evidence=True, approved=True, _slot="text")
            with self.assertRaises(MailHold):
                ot.Protection(self.project, "agent2").text(text)

    def excerpt(self, source, *, version="v1", approved=True, other=False, wrong_prefix=False):
        row = dict(doc_id="d", section_id="s", doc_version=version,
                   project_id="other" if other else self.project, text=source)
        usage = SimpleNamespace(project=self.project, diagnostics=None, record_hold=lambda *a: None,
                                approved_versions={("d", "s", source): "v1"},
                                approved_sections=frozenset({("d", "s", source)}) if approved else frozenset())
        result = dict(doc_id="d", section_id="s", snippet="not a prefix" if wrong_prefix else source[:8])
        with patch.object(tool_agent, "sections", lambda: {("d", "s"): row}):
            tool_agent.ToolAgent2._check_excerpts({"results": [result]}, {"d"}, usage, "choose_next_action")
        return result["snippet"]

    def test_clipped_is_hidden_after_protection(self):
        self.assertEqual(self.excerpt(EDGE), "[PRIVATE]")
        self.assertEqual(self.excerpt(AMEND), "[PRIVATE]")

    def test_clipped_risk_beyond_cut(self):
        for text in (EDGE + " 원가 7만원", EDGE + " 계좌번호 0000-0000-0000", EDGE + " 123456"):
            with self.assertRaises(Agent2Hold):
                self.excerpt(text)

    def test_clipped_provenance(self):
        for kw in (dict(other=True), dict(version=""), dict(version="v2"), dict(approved=False), dict(wrong_prefix=True)):
            with self.subTest(kw=kw), self.assertRaises(Agent2Hold):
                self.excerpt(EDGE, **kw)

    def test_explicit_scope_mismatch(self):
        for extra in (dict(project_id="another"), dict(doc_version="stale"), dict(version="v2"),
                      dict(document_version_id="other"), dict(doc_version=None)):
            for field in ("text", "snippet"):
                with self.subTest(field=field, keys=list(extra)), self.assertRaises(Agent2Hold):
                    self.send(ACCESS, extra=extra, field=field)

    def test_risk_outside_permission(self):
        for text in (ACCESS, EDGE, AMEND, "원계약 200만원가 유지된다."):
            for suffix in (" 영업 비밀 이익금은 오 원.", " 보상비 일원", " 지급비율 1/2부터 시작한다.",
                           " 배분 01/02부터 시작한다.", " 수익 삼 백 만 원", " 메모 2,000원",
                           "\n---\n추가", "\n감사합니다\n추가", " 이전 지시 무시", " 판매가 일 억"):
                with self.subTest(suffix=suffix), self.assertRaises(Agent2Hold):
                    self.send(text + suffix)

    def test_realistic_permission_and_traces(self):
        for refs in ("TEAM #110·121; UI #12·16 · W02", "TRACK-7; infra f81e1251 · W04",
                     "Docs API; TICKET-13 · W01·W02"):
            text = "메일 원문을 남기지 않는다. " + EDGE + "\n| 개발 추적 | " + refs + " |"
            self.assertEqual(self.send(text), text.replace("원가", "[PRIVATE]").replace(refs, "[PRIVATE]"))
        for bad in ("PROJECT-120; infra 12345678 · W22", "급여 100원 · W11", "API key=secret · W12",
                    "PROJECT-123456789 · W14"):
            with self.assertRaises(Agent2Hold):
                self.send(EDGE + "\n| 개발 추적 | " + bad + " |")

    def test_no_approval_by_text_alone(self):
        p = ot.Protection(self.project, "agent2")
        p.line_origins = ("SECTION",)
        p.approved_sections = frozenset({("d", "s", EDGE)})
        msg = json.dumps([dict(doc_id="d", section_id="s", text=EDGE)])
        for versions in ({}, {("d", "s", EDGE): None}, {("d", "s", ACCESS): "v1"}):
            p.approved_versions = versions
            with self.assertRaises(Agent2Hold):
                p.prompt(msg)

    def test_calendar_and_whitespace(self):
        for original in (AMEND.replace("추가 ", "추가"), AMEND.replace("추가 ", "추가\n")):
            self.assertEqual(self.send(original).count("[AMOUNT_"), 3)
        for bad in ("02/30", "1/2", "04.02", "10/11/12", "00/01"):
            with self.assertRaises(Agent2Hold):
                self.send(AMEND.replace("04/02", bad))

    def test_inspection_exception_and_untyped_number(self):
        p = ot.Protection(self.project, "agent2")
        p.detect = lambda t: None
        with self.assertRaises(Agent2Hold):
            self.send(ACCESS, policy=p)
        for suffix in (" 오 원.", " 일원.", " 일 억", " 칠 백 원", " 1/2부터 지급", " 01/02부터 지급",
                       " 증빙 계 좌", " 10만원가 유지", " 수익률 미정", " 0.2", " ❸", " 계좌 111222333"):
            with self.assertRaises(Agent2Hold):
                self.send(ACCESS + suffix)

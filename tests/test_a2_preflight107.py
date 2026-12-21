"""Offline checks against model-input construction. All examples are invented."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from app.agents import outbound_text as ot
from app.agents.agent2 import tool_agent
from app.agents.agent2.dlp_errors import Agent2Hold
from app.integrations.mail_ner import NerUnavailable

_TABLE = """| 구분 | 기능 |
| --- | --- |
| 업무 | 승인 범위에서 단가 기준을 검토한다. |
| 일정 | 작업 계획을 검토한다. 03/12 UI/UX 및 04/20 QA 마감 일정에 맞춰 공수와 금액을 검토한다. |
| 제한 | 승인 전에는 제공하지 않는다. |
| 권한 | 원가 열람 권한을 확인한다. |
| 개발 추적 | UI-45 · W03 |"""
_BODY = "단계별 조회 기능을 제공한다."


class Preflight107(unittest.TestCase):
    def setUp(self):
        self.project = str(uuid4())
        cfg = SimpleNamespace(dlp_agent2_projects=self.project, dlp_ner_tls_dir="",
                              dlp_private_terms=json.dumps({self.project: []}), protects=lambda *a: True)
        for k, obj in (("settings", cfg), ("detect", lambda *a, **kw: [])):
            change = patch.object(ot, k, obj)
            change.start()
            self.addCleanup(change.stop)

    def send(self, body, path, *, extra=None, version="v2", prefix=None, detector=None):
        p = ot.Protection(self.project, "agent2")
        if detector:
            p.detect = detector
        key = ("d", "s", body)
        p.approved_sections = frozenset({key})
        p.approved_versions = {key: version}
        row = dict(doc_id="d", section_id="s", project_id=self.project, doc_version="v2")
        row.update(extra or {})
        if path == "body":
            row["text"] = body
            p.line_origins = ("SECTION",)
            return json.loads(p.prompt(json.dumps([row])))[0]["text"]
        row["snippet"] = body if prefix is None else prefix
        if path == "cut":
            row["snippet"] = body[:22]
            source = dict(doc_id="d", section_id="s", project_id=self.project, doc_version="v2", text=body)
            usage = SimpleNamespace(project=self.project, approved_versions=p.approved_versions,
                                    approved_sections=p.approved_sections, diagnostics=None,
                                    record_hold=lambda *a: None)
            with patch.object(tool_agent, "sections", return_value={key[:2]: source}):
                tool_agent.ToolAgent2._check_excerpts({"results": [row]}, {"d"}, usage, "search_docs")
        p.line_origins = ("OTHER", "HISTORY", "OTHER")
        packet = [dict(action="search_docs", result=dict(results=[row]))]
        wire = p.prompt("<history>\n" + json.dumps(packet) + "\n</history>")
        return json.loads(wire.splitlines()[1])[0]["result"]["results"][0]["snippet"]

    def blocked(self, *args, code=None, **kwargs):
        sink = Mock()
        with self.assertRaises(Agent2Hold) as held:
            sink(self.send(*args, **kwargs))
        sink.assert_not_called()
        if code:
            self.assertEqual(held.exception.diagnostic_code, code)

    def test_native_amount_and_rate(self):
        variants = (
            _TABLE.replace("단가 기준을 검토한다.", "단가 기준은 서른 원이다."),
            _TABLE.replace("단가 기준을 검토한다.", "단가 기준은 다섯 원이다."),
            _TABLE.replace("금액을 검토한다.", "금액을 서른 원으로 검토한다."),
            _TABLE.replace("금액을 검토한다.", "금액은 두 달러로 확정한다."),
            _TABLE.replace("금액을 검토한다.", "금액을 별도로 확정한다."),
            _TABLE.replace("단가 기준을 검토한다.", "단가 관리 목록을 변경한다."),
        )
        for path in ("body", "history", "cut"):
            for i, case in enumerate(variants):
                with self.subTest(path=path, i=i):
                    self.blocked(case, path)

    def test_values_in_other_cells(self):
        for path in ("body", "history", "cut"):
            for i, value in enumerate(("배정률은 다섯 프로다.", "배정률은 열두 프로다.", "서른원", "다 섯 원",
                                       "스물한 원", "열다섯만 원", "세 달러", "서른 원으로 합의한다.",
                                       "배정은 두 할", "다섯 퍼센트", "AMOUNT FIVE", "세금 포함", "부가세율 10%")):
                with self.subTest(path=path, i=i):
                    self.blocked(_TABLE.replace("승인 전", value + " 승인 전"), path)

    def test_writing_in_non_table_source(self):
        for path in ("body", "history", "cut"):
            for i, base in enumerate(("원가 열람 권한을 확인한다.",
                          "## 제15조 사용료 비용 분담 (C-15)\n사용료는 구매자 부담이며, 설계 인건비와 구분한다.")):
                for j, tail in enumerate((" 서른 원이다.", " 배정률은 다섯 프로다.")):
                    with self.subTest(path=path, i=i, j=j):
                        self.blocked(base + tail, path)

    def test_preserve_normal_labels_and_conditions(self):
        other = _TABLE.replace("단가 기준을 검토한다.", "승인 단가").replace("금액을 검토한다.", "금액을 보류한다.")
        for body in (_TABLE, other, other.replace("승인 전", "이 프로젝트는 승인 전")):
            for path in ("body", "history"):
                safe = self.send(body, path)
                self.assertIn("승인 전에는 제공하지 않는다.", safe)
                self.assertIn("03/12 UI/UX 및 04/20 QA", safe)
                self.assertIn("금액을 보류한다." if "보류" in body else "금액을 검토한다.", safe)
                self.assertNotIn("UI-45", safe)
                self.assertNotIn("원가", safe)
            self.assertEqual(self.send(body, "cut"), "[PRIVATE]")

    def test_mismatch_is_blocked_before_any_response(self):
        for path in ("body", "history", "cut"):
            for key in ("project_id", "doc_version", "projectId", "docVersion", "document_version_id",
                        "version_id", "version", "project-ID", "docVersionId"):
                with self.subTest(path=path, field=key):
                    self.blocked(_BODY, path, extra={key: "other"}, code="DLP_SECTION_SCOPE")
            for v in (None, "", "stale"):
                with self.subTest(path=path, reason="version"):
                    self.blocked(_BODY, path, version=v, code="DLP_SECTION_SCOPE")

    def test_snippet_prefix_is_not_full_evidence(self):
        self.assertEqual(self.send(_BODY, "history", prefix=_BODY[:6]), _BODY[:6])
        self.blocked(_BODY, "history", prefix="다른 본문", code="DLP_SECTION_SCOPE")
        self.blocked(_BODY, "history", prefix=_BODY[:6], extra={"doc_version":"stale"}, code="DLP_SECTION_SCOPE")
        self.blocked("원가 열람 권한을 확인한다. 기타 사항", "history", prefix="원가 열람 권한을 확인한다.")

    def test_ner_is_mandatory_for_full_table(self):
        for code in ("DLP_NER_TLS", "DLP_NER_TIMEOUT"):
            def fail(value):
                if value == _TABLE:
                    failure = NerUnavailable(code)
                    failure.reason = code
                    raise failure
                return []
            for path in ("body", "history"):
                self.blocked(_TABLE, path, detector=fail, code=code)

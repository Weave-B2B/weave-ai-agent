"""문서 자동 등록 판단 API (/internal/v1/document-registration-judgments)."""
import io

import pytest
from fastapi.testclient import TestClient

from app.api import internal_registration_routes as routes
from app.core.config import settings
from app.llm.fake import FakeLlm
from app.main import app
from app.registration import judge as judge_mod

TOKEN = "test-token"
ARCHIVE = [{"documentId": "d-1", "title": "TripBranch 기능명세서", "documentCode": "FSP-001",
            "documentSubtype": "FUNCTIONAL_SPEC", "latestVersionNo": 2, "latestFilename": "FSP-TB-001-v2.0.pdf"}]


def _answer(**kw):
    base = {"subtype": "FUNCTIONAL_SPEC", "subtype_confidence": "high", "title": "TripBranch 기능명세서",
            "doc_number": "FSP-TB-001", "version_label": "3.0", "effective_date": None,
            "draft_or_unapproved": False, "draft_evidence": None, "link": "new_version",
            "link_document_id": "d-1", "link_confidence": "high", "reason": "표지 문서번호가 같다"}
    return base | kw


class _Objects:
    def __init__(self, data=b"%PDF", error=None):
        self.data, self.error, self.calls = data, error, []

    def get(self, bucket, key):
        self.calls.append((bucket, key))
        if self.error:
            raise self.error
        return self.data


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "backend_internal_token", TOKEN)
    monkeypatch.setattr(routes, "get_objects", lambda: _Objects())
    monkeypatch.setattr(routes, "get_transcriber", lambda: None)
    monkeypatch.setattr(routes, "first_page_text", lambda pdf, t: ("기능명세서 FSP-TB-001 v3.0", False))
    return TestClient(app)


def _use(monkeypatch, *responses):
    llm = FakeLlm(list(responses))
    monkeypatch.setattr(routes, "get_llm", lambda: llm)
    return llm


def _post(client, **kw):
    body = {"objectKey": "projects/p/f.pdf", "filename": "명세서 최종.pdf", "archive": ARCHIVE} | kw
    return client.post("/internal/v1/document-registration-judgments", json=body, headers={"X-Internal-Token": TOKEN})


def test_token_required(client, monkeypatch):
    llm = _use(monkeypatch)
    res = client.post("/internal/v1/document-registration-judgments", json={"objectKey": "k", "filename": "a.pdf"})
    assert res.status_code == 401
    assert llm.calls == []


def test_new_version_of_existing_document(client, monkeypatch):
    llm = _use(monkeypatch, _answer())
    res = _post(client)
    assert res.status_code == 200
    body = res.json()
    assert body["subtype"] == "FUNCTIONAL_SPEC"
    assert body["link"] == "new_version" and body["linkDocumentId"] == "d-1"
    assert body["versionLabel"] == "3.0" and body["scanned"] is False
    assert len(llm.calls) == 1 and "FSP-TB-001-v2.0.pdf" in llm.calls[0]["user"]


def test_unknown_link_target_becomes_new_with_low_confidence(client, monkeypatch):
    _use(monkeypatch, _answer(link_document_id="d-999"))
    body = _post(client).json()
    assert body["link"] == "new" and body["linkDocumentId"] is None and body["linkConfidence"] == "low"


def test_new_document_drops_link_id(client, monkeypatch):
    _use(monkeypatch, _answer(link="new", link_document_id="d-1"))
    assert _post(client).json()["linkDocumentId"] is None


def test_new_subtypes_are_allowed(client, monkeypatch):
    _use(monkeypatch, _answer(subtype="CHANGE_REQUEST", link="new", link_document_id=None))
    assert _post(client).json()["subtype"] == "CHANGE_REQUEST"
    assert "CHANGE_REQUEST" in judge_mod.SYSTEM and "INSPECTION_DEFECT_RECORD" in judge_mod.SYSTEM


def test_non_pdf_is_rejected(client, monkeypatch):
    llm = _use(monkeypatch)
    assert _post(client, mimeType="application/vnd.ms-excel").status_code == 422
    assert llm.calls == []


def test_storage_failure_is_502(client, monkeypatch):
    monkeypatch.setattr(routes, "get_objects", lambda: _Objects(error=OSError("down")))
    _use(monkeypatch)
    assert _post(client).status_code == 502


def test_invalid_model_output_is_502(client, monkeypatch):
    _use(monkeypatch, {"subtype": "NOPE"}, {"subtype": "NOPE"})
    assert _post(client).status_code == 502


def _pdf(text: str | None) -> bytes:
    reportlab = pytest.importorskip("reportlab.pdfgen.canvas")
    buf = io.BytesIO()
    c = reportlab.Canvas(buf)
    if text:
        c.drawString(72, 720, text)
    c.showPage()
    c.save()
    return buf.getvalue()


def test_first_page_text_uses_text_layer():
    text, scanned = judge_mod.first_page_text(_pdf("Functional Specification FSP-TB-001 version 3.0 " * 3), None)
    assert "FSP-TB-001" in text and scanned is False


def test_first_page_text_transcribes_when_no_text_layer():
    seen = []

    def transcribe(image, page):
        seen.append((image[:4], page))
        return "전사된 표지"

    text, scanned = judge_mod.first_page_text(_pdf(None), transcribe)
    assert text == "전사된 표지" and scanned is True
    assert seen == [(b"\x89PNG", 1)]

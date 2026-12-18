import json
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.agents import outbound_text
from app.api import internal_registration_routes as routes
from app.core.config import settings
from app.embed.protection import scoped
from app.embed.providers import FakeEmbedder
from app.indexing import local_ocr, pdf_r2, pipeline
from app.indexing.objects import DirStore
from app.kb.vector_store import profile_id, text_hash
from test_baseline_recommend import setup, _post as recommend, _cand
from test_indexing import _request
from test_registration_judge import client, _answer, _post, _use

PROJECT = "00000000-0000-4000-8000-000000000081"
KEY = f"{uuid4()}/{PROJECT}/{uuid4()}"


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    for purpose in ("embedding", "pdf"):
        monkeypatch.setattr(settings, f"dlp_{purpose}_enabled", True)
        monkeypatch.setattr(settings, f"dlp_{purpose}_projects", PROJECT)
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PROJECT: ["표식회사"]}))
    monkeypatch.setattr(outbound_text, "detect", lambda *args, **kw: [])
    monkeypatch.setattr(settings, "pdf_parser", "r2")


def test_registration(client, monkeypatch):
    model = _use(monkeypatch, _answer(link="new", link_document_id=None))
    monkeypatch.setattr(routes, "get_transcriber", lambda: pytest.fail("external OCR"))
    monkeypatch.setattr(routes, "first_page_text", lambda pdf, t: ("표식회사 test@example.test", False))
    assert _post(client, objectKey=KEY).status_code == 422
    assert _post(client, projectId=PROJECT, objectKey=KEY.replace(PROJECT, str(uuid4()))).status_code == 422
    assert not model.calls
    result = _post(client, projectId=PROJECT, objectKey=KEY, filename="표식회사.pdf",
                   archive=[{"documentId": "private-doc", "title": "표식회사"}])
    assert result.status_code == 200
    assert result.json()["masking"]["counts"]["EMAIL"] == 1
    assert "[EMAIL]" in model.calls[0]["user"]
    assert not any(m in str(model.calls) for m in ("test@example.test", "표식회사", "private-doc"))


@pytest.mark.parametrize("mode", ["text", "scan", "mixed", "missing"])
def test_local_pdf_to_index(mode, tmp_path, monkeypatch):
    objects = DirStore(tmp_path)
    req = _request(fileObjectId=KEY.split("/")[-1], companyId=KEY.split("/")[0], projectId=PROJECT, objectKey=KEY)
    objects.put("src", KEY, b"synthetic", "application/pdf")
    emb = scoped(FakeEmbedder(64), PROJECT)
    rows = []
    store = SimpleNamespace(model_id=profile_id(emb), existing=lambda ids: {}, insert=rows.extend)
    monkeypatch.setattr(pdf_r2, "build_transcriber", lambda *a, **k: pytest.fail("external OCR"))
    seen = []

    def ocr(cmd, **kw):
        seen.append(cmd[0])
        if mode == "missing":
            raise FileNotFoundError
        return subprocess.CompletedProcess(cmd, 0, "표식회사 검색".encode(), b"")

    def extract(pdf, doc, reader):
        pages = [] if mode == "scan" else ["표식회사 검색"]
        if mode != "text":
            pages.append(reader(b"mock image", len(pages)+1))
        return pages, []

    def chunks(dv, pages):
        return pages, [dict(chunk_id=str(uuid4()), section_id="a", heading="계약", text=pages[-1],
                            page=1, page_end=1, line_start=1, line_end=1, start_offset=0, end_offset=7,
                            feature_id=None, scope_flag=None, extraction_version=pdf_r2.EXTRACTION_VERSION)]

    monkeypatch.setattr(local_ocr.subprocess, "run", ocr)
    monkeypatch.setattr(pdf_r2, "extract_pages", extract)
    monkeypatch.setattr(pdf_r2, "build_chunks", chunks)
    old = f"indexing/{pdf_r2.EXTRACTION_VERSION}/{PROJECT}/{req.document_version_id}/{pipeline._sha(b'synthetic')}.json"
    objects.put("result", old, b"invalid old cache", "application/json")
    result = pipeline.index_document(req, objects, emb, store, "src", "result")
    assert seen == ([] if mode == "text" else ["tesseract"])
    if mode == "missing":
        assert result.error_code == "OCR_REVIEW_REQUIRED" and not rows
        return
    assert result.status == "READY"
    again = pipeline.index_document(req, objects, emb, store, "src", "result")
    assert again.status == "READY" and len(seen) == int(mode != "text")
    chunk = json.loads(objects.get("result", result.manifest.key))["chunks"][0]
    assert chunk["masking"]["marks"] == [[3, 7, "PRIVATE"]]
    assert chunk["text"] == "표식회사 검색"
    assert rows[0][4] == chunk["embeddingInputSha256"] == text_hash("계약\n[PRIVATE] 검색")


def test_protected_recommendation(setup, monkeypatch):
    client, objects, use = setup
    monkeypatch.setattr(routes, "first_page_text", lambda *args: ("표식회사 test@example.test", False))
    model = use(*[{"documents": [], "summary": "확인 필요"} for _ in range(2)])
    candidates = [_cand(1, objectKey=KEY, title="표식회사")]
    assert recommend(client, candidates).status_code == 422
    assert not objects.calls
    res = recommend(client, candidates, projectId=PROJECT)
    assert res.status_code == 200
    assert res.json()["masking"]["status"] == "MASKED"
    assert res.json()["documents"][0]["documentVersionId"] == "v-1"
    assert model.calls and "[EMAIL]" in str(model.calls)
    assert not any(x in str(model.calls) for x in ("표식회사", "test@example.test", "v-1", KEY))


@pytest.mark.parametrize("field", ["companyId", "fileObjectId"])
def test_wrong_scope_before_storage(field):
    ids = dict(companyId=KEY.split("/")[0], fileObjectId=KEY.split("/")[-1])
    ids[field] = str(uuid4())
    req = _request(**ids, projectId=PROJECT, objectKey=KEY)
    result = pipeline.index_document(req, None, scoped(FakeEmbedder(64), PROJECT), None, "src", "result")
    assert result.error_code == "SOURCE_SCOPE"

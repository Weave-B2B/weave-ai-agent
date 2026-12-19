import json
from types import SimpleNamespace

import pytest

from app.agents import outbound_text
from app.agents.mail_dlp import MailHold
from app.core.config import settings
from app.embed.protection import scoped, revision
from app.embed.providers import FakeEmbedder
from app.kb.vector_store import build_index, build_pg_index, profile_id, text_hash
from app.tools import doc_tools

PROJECT = "00000000-0000-4000-8000-000000000080"


@pytest.fixture
def env(monkeypatch, tmp_path):
    for key, value in dict(dlp_embedding_enabled=True, dlp_embedding_projects=PROJECT,
                           dlp_private_terms=json.dumps({PROJECT: ["테스트회사"]}),
                           embed_index_path=tmp_path / "index", embed_provider="fake", embed_dim=64,
                           vector_store="local", retrieval_mode="vector").items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(outbound_text, "detect", lambda *args, **kw: [])
    calls = []
    original = FakeEmbedder.embed

    def spy(self, texts):
        calls.extend(texts)
        return original(self, texts)

    monkeypatch.setattr(FakeEmbedder, "embed", spy)
    yield calls
    doc_tools.vector_backend.cache_clear()


def row(cid, text):
    return dict(project_id=PROJECT, doc_id="doc", section_id=cid, heading="테스트회사", text=text,
                chunk_id=cid, extraction_version="v1", page=1, line_start=1, line_end=1)


def test_whole_document_and_hash(env):
    emb = scoped(FakeEmbedder(64), PROJECT)
    saved = []
    store = SimpleNamespace(model_id=profile_id(emb), existing=lambda _: {}, insert=saved.extend)
    rows = {"a": row("a", "test@example.test"), "b": row("b", "계좌번호: 000-000-000000")}
    scope = lambda s: ("doc", s["project_id"])
    with pytest.raises(MailHold):
        build_pg_index(emb, rows, store, scope)
    rows["b"]["project_id"] = "other"
    with pytest.raises(MailHold):
        build_pg_index(emb, rows, store, scope)
    assert not env and not saved
    hashes = {}
    build_pg_index(emb, {"a": rows["a"]}, store, scope, input_hashes=hashes)
    assert env == ["[PRIVATE]\n[EMAIL]"]
    assert hashes["a"] == text_hash(env[0]) == saved[0][4]


def test_local_search_and_policy_change(env, monkeypatch):
    rows = {("doc", "a"): row("a", "검색 필터 추가"), ("doc", "b"): row("b", "배송 알림")}
    monkeypatch.setattr(doc_tools, "sections", lambda: rows)
    monkeypatch.setattr(doc_tools, "_baseline", lambda _: dict(document_ids=["doc"], project_id=PROJECT))
    path = settings.embed_index_path
    build_index(FakeEmbedder(64), rows, path)
    assert not path.exists()
    from app.agents.masking_report import capture
    with capture() as report:
        results = doc_tools.search_docs("테스트회사 검색 필터 추가", "baseline")
    assert report.summary()["queryStatus"] == "MASKED"
    assert not report.summary()["examples"]
    assert results[0]["section_id"] == "a"
    assert env[-1] == "[PRIVATE] 검색 필터 추가"
    old = revision(PROJECT)
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PROJECT: ["다른회사"]}))
    assert revision(PROJECT) != old
    assert build_index(FakeEmbedder(64), rows, path)["reused"] == 0


def test_failed_provider_never_retries_plaintext(env, monkeypatch):
    sent = []

    def fail(self, texts):
        sent.extend(texts)
        raise TimeoutError

    monkeypatch.setattr(FakeEmbedder, "embed", fail)
    emb = scoped(FakeEmbedder(64), PROJECT)
    store = SimpleNamespace(model_id=profile_id(emb), existing=lambda _: {}, insert=pytest.fail)
    with pytest.raises(TimeoutError):
        build_pg_index(emb, {"a": row("a", "test@example.test")}, store, lambda s: ("doc", PROJECT))
    assert sent == ["[PRIVATE]\n[EMAIL]"]


def test_protected_vector_dictionary_ranking_stays_local(env, monkeypatch):
    names = ["은하연습팀", "하늘별본부", "라임예시부서", "샘플프로젝트팀"]
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PROJECT: names}))
    rows = {("doc", str(i)): {**row(str(i), name + " 요청"), "heading": "기능"}
            for i, name in enumerate(names)}
    monkeypatch.setattr(doc_tools, "sections", lambda: rows)
    monkeypatch.setattr(doc_tools, "_baseline", lambda _: dict(document_ids=["doc"], project_id=PROJECT))
    build_index(FakeEmbedder(64), rows, settings.embed_index_path)
    for i, name in enumerate(names):
        hits = doc_tools.search_docs(name + " 요청", "baseline", top_k=1)
        assert hits[0]["section_id"] == str(i)
    assert env and all(name not in text for name in names for text in env)

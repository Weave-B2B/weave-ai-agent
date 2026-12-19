from hashlib import sha256
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from app.api.internal_registration_routes import _policy
from app.agents.mail_dlp import MailHold
from pydantic import ValidationError

from app.agents.base import AgentFailure
from app.agents.outbound_text import guard
from app.core.config import Settings, settings
from app.embed.protection import ScopedEmbedder, scoped
from app.embed.providers import FakeEmbedder
from app.kb.vector_store import IndexConflict, build_pg_index

PILOT, OTHER = str(uuid4()), str(uuid4())
HASH = sha256(PILOT.encode()).hexdigest()


@pytest.mark.parametrize("purpose", ["agent1", "agent2", "agent3", "pdf", "embedding"])
def test_pilot_only_and_strict_default(monkeypatch, purpose):
    monkeypatch.setattr(settings, f"dlp_{purpose}_enabled", True)
    monkeypatch.setattr(settings, f"dlp_{purpose}_projects", PILOT)
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PILOT: []}))
    monkeypatch.setattr(settings, "dlp_pilot_sha256", "")
    assert settings.protects(purpose, OTHER)
    if purpose == "pdf":
        with pytest.raises(HTTPException) as exc:
            _policy(OTHER, [(f"{uuid4()}/{OTHER}/{uuid4()}", None)])
        assert exc.value.status_code == 422
    elif purpose == "embedding":
        with pytest.raises(MailHold):
            scoped(FakeEmbedder(64), OTHER)
    else:
        with pytest.raises(AgentFailure):
            guard(OTHER, purpose)
    monkeypatch.setattr(settings, "dlp_pilot_sha256", HASH)
    assert not settings.protects(purpose, OTHER)
    if purpose == "pdf":
        key = f"{uuid4()}/{PILOT}/{uuid4()}"
        assert _policy(PILOT, [(key, None)]).project == PILOT
        with pytest.raises(HTTPException):
            _policy(OTHER, [(key, None)])
        return
    if purpose == "embedding":
        assert isinstance(scoped(FakeEmbedder(64), PILOT), ScopedEmbedder)
        return
    assert guard(OTHER, purpose) is None
    assert guard(PILOT, purpose).project == PILOT
    for bad in (None, "", PILOT.replace("-", "")):
        with pytest.raises(AgentFailure):
            guard(bad, purpose)
    monkeypatch.setattr(settings, "dlp_mail_projects", PILOT)
    monkeypatch.setattr(settings, f"dlp_{purpose}_projects", "")
    with pytest.raises(AgentFailure):
        guard(PILOT, purpose)


def test_invalid_pilot():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, dlp_pilot_sha256="typo")


def test_pilot_requires_own_approval():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, dlp_pilot_sha256=HASH, dlp_agent1_enabled=True,
                 dlp_agent1_projects=OTHER, dlp_mail_projects=PILOT)


def test_embedding_isolation(monkeypatch):
    monkeypatch.setattr(settings, "dlp_embedding_enabled", True)
    monkeypatch.setattr(settings, "dlp_pilot_sha256", HASH)
    monkeypatch.setattr(settings, "dlp_embedding_projects", PILOT)
    monkeypatch.setattr(settings, "dlp_private_terms", json.dumps({PILOT: []}))
    raw = FakeEmbedder(64)
    assert scoped(raw, OTHER) is raw
    assert isinstance(scoped(raw, PILOT), ScopedEmbedder)
    rows = {"1": {"text": "synthetic", "project_id": PILOT}}
    with pytest.raises(IndexConflict):
        build_pg_index(raw, rows, None, lambda _: ("doc", OTHER))


def test_empty_protected_pg_profile_uses_only_lexical_until_ready(monkeypatch):
    from app.kb import vector_store
    from app.tools import doc_tools

    for key, value in dict(dlp_embedding_enabled=True, dlp_pilot_sha256=HASH,
                           dlp_embedding_projects=PILOT, dlp_private_terms=json.dumps({PILOT: []}),
                           embed_provider="fake", embed_dim=64, vector_store="pgvector",
                           retrieval_mode="hybrid").items():
        monkeypatch.setattr(settings, key, value)
    row = dict(project_id=PILOT, doc_id="doc", section_id="s", heading="필터", text="검색 필터",
               chunk_id="s", page=1, line_start=1, line_end=1)
    monkeypatch.setattr(doc_tools, "sections", lambda: {("doc", "s"): row})
    monkeypatch.setattr(doc_tools, "_baseline", lambda _: dict(document_ids=["doc"], project_id=PILOT))
    opened = []

    def empty_store(cfg, emb):
        assert isinstance(emb, ScopedEmbedder)
        opened.append(emb.model_id)
        raise vector_store.EmptyIndex("empty")

    monkeypatch.setattr(vector_store, "open_pg_store", empty_store)
    monkeypatch.setattr(FakeEmbedder, "embed", lambda *_: pytest.fail("unexpected dispatch"))
    assert doc_tools.search_docs("검색 필터", "b")[0]["via"] == "lexical"
    monkeypatch.setattr(settings, "retrieval_mode", "vector")
    with pytest.raises(vector_store.EmptyIndex):
        doc_tools.search_docs("검색 필터", "b")
    assert len(opened) == 2

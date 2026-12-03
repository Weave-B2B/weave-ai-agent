"""Tests for app.kb.backfill_embeddings (unit + optional pgvector integration via VECTOR_TEST_DB_URL)."""
import io
import json
import os
import sys
from unittest.mock import patch

import pytest

from app.embed.providers import FakeEmbedder
from app.kb import backfill_embeddings as bf

CHUNKS_2 = [
    {
        "chunk_id": "00000000-0000-0000-0000-000000000001",
        "document_version_id": "10000000-0000-0000-0000-000000000001",
        "project_id": "20000000-0000-0000-0000-000000000001",
        "heading": "H1",
        "text": "First chunk body",
        "extraction_version": "v1",
    },
    {
        "chunk_id": "00000000-0000-0000-0000-000000000002",
        "document_version_id": "10000000-0000-0000-0000-000000000001",
        "project_id": "20000000-0000-0000-0000-000000000001",
        "heading": "H2",
        "text": "Second chunk body",
        "extraction_version": "v1",
    },
]


def test_read_sections_validates_duplicates_empty_and_version():
    secs = bf.read_sections(io.StringIO(json.dumps(CHUNKS_2)))
    assert len(secs) == 2

    with pytest.raises(ValueError):
        bf.read_sections(io.StringIO(json.dumps([CHUNKS_2[0], CHUNKS_2[0]])))

    with pytest.raises(ValueError):
        bf.read_sections(io.StringIO(json.dumps([dict(CHUNKS_2[0], text="   ")])))

    with pytest.raises(ValueError):
        bf.read_sections(io.StringIO(json.dumps([dict(CHUNKS_2[0], extraction_version="")])))


def test_main_rejects_non_1024_or_unsupported_provider(monkeypatch):
    monkeypatch.setattr(bf.settings, "embed_provider", "fake")
    monkeypatch.setattr(bf.settings, "embed_dim", 1024)
    monkeypatch.setattr(sys, "argv", ["backfill_embeddings", "--status"])
    with pytest.raises(ValueError):
        bf.main()

    monkeypatch.setattr(bf.settings, "embed_provider", "openai")
    monkeypatch.setattr(bf.settings, "embed_dim", 512)
    with pytest.raises(ValueError):
        bf.main()


def test_pgvector_coexistence_incremental_backfill_and_conflict(monkeypatch):
    url = os.environ.get("VECTOR_TEST_DB_URL")
    if not url:
        pytest.skip("VECTOR_TEST_DB_URL not set; skipping live pgvector backfill test")

    import psycopg

    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS public.chunk_embedding")

    monkeypatch.setattr(bf.settings, "vector_store", "pgvector")
    monkeypatch.setattr(bf.settings, "vector_db_url", url)
    monkeypatch.setattr(bf.settings, "embed_dim", 1024)
    monkeypatch.setattr(bf.settings, "embed_provider", "openai")
    monkeypatch.setattr(bf.settings, "embed_model", "text-embedding-3-small")

    secs2 = bf.read_sections(io.StringIO(json.dumps(CHUNKS_2)))
    pre = bf.report(secs2, "openai:text-embedding-3-small:d1024:l2-nfc-heading-body-v1")
    assert pre["schema_ready"] is False and pre["missing"] == 2

    fake_openai = FakeEmbedder(dim=1024)
    fake_openai.model_id = "openai:text-embedding-3-small"
    with patch.object(bf, "build_embedder", return_value=fake_openai), \
         patch.object(sys, "stdin", io.StringIO(json.dumps(CHUNKS_2))), \
         patch.object(sys, "argv", ["backfill_embeddings"]):
        assert bf.main() == 0

    chunks_3 = CHUNKS_2 + [
        dict(CHUNKS_2[0], chunk_id="00000000-0000-0000-0000-000000000003", heading="H3", text="Third chunk body")
    ]
    with patch.object(bf, "build_embedder", return_value=fake_openai), \
         patch.object(sys, "stdin", io.StringIO(json.dumps(chunks_3))), \
         patch.object(sys, "argv", ["backfill_embeddings"]):
        assert bf.main() == 0

    secs3 = bf.read_sections(io.StringIO(json.dumps(chunks_3)))
    after_oai = bf.report(secs3, "openai:text-embedding-3-small:d1024:l2-nfc-heading-body-v1")
    assert after_oai["reused"] == 3 and after_oai["missing"] == 0 and after_oai["conflicts"] == 0

    monkeypatch.setattr(bf.settings, "embed_provider", "bedrock")
    monkeypatch.setattr(bf.settings, "embed_model", "amazon.titan-embed-text-v2:0")
    fake_bedrock = FakeEmbedder(dim=1024)
    fake_bedrock.model_id = "bedrock:amazon.titan-embed-text-v2:0"
    with patch.object(bf, "build_embedder", return_value=fake_bedrock), \
         patch.object(sys, "stdin", io.StringIO(json.dumps(chunks_3))), \
         patch.object(sys, "argv", ["backfill_embeddings"]):
        assert bf.main() == 0

    after_bed = bf.report(secs3, "bedrock:amazon.titan-embed-text-v2:0:d1024:l2-nfc-heading-body-v1")
    assert after_bed["reused"] == 3 and after_bed["missing"] == 0

    mutated = [dict(chunks_3[0], text="MUTATED"), chunks_3[1], chunks_3[2]]
    with patch.object(sys, "stdin", io.StringIO(json.dumps(mutated))), \
         patch.object(sys, "argv", ["backfill_embeddings", "--status"]):
        assert bf.main() == 2

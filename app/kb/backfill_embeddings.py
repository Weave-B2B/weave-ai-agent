"""Local MSA maintenance: rebuild missing vectors from existing immutable AI chunks.

Input is a JSON array exported by the infra helper from project-service's DB.
No service DB credentials, PDF extraction, backend state changes or deletes.
Run inside the AI image, using the same provider configuration as the AI worker.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from uuid import UUID

from app.core.config import settings
from app.embed.factory import build_embedder
from app.kb.vector_store import (
    EMBED_INPUT_FORMAT, build_pg_index, chunk_text, open_pg_store, text_hash,
)


def read_sections(raw):
    rows = json.load(raw)
    if not isinstance(rows, list):
        raise ValueError("Expected JSON array")
    result = {}
    for row in rows:
        cid, dv, pj = (str(UUID(str(row[k]))) for k in ("chunk_id", "document_version_id", "project_id"))
        if cid in result or not isinstance(row["text"], str) or not row["text"].strip():
            raise ValueError("Duplicate or empty chunk")
        if not row.get("extraction_version"):
            raise ValueError("AI chunk without extraction version")
        result[cid] = dict(row, chunk_id=cid, document_version_id=dv, project_id=pj)
    return result


def scope(row):
    return row["document_version_id"], row["project_id"]


def report(sections, profile):
    """Read-only coverage check; no provider credentials or schema changes needed."""
    import psycopg
    with psycopg.connect(settings.vector_db_url) as conn:
        if conn.execute("SELECT to_regclass('public.chunk_embedding')").fetchone()[0] is None:
            return {"profile": profile, "chunks": len(sections), "reused": 0,
                    "missing": len(sections), "conflicts": 0, "schema_ready": False}
        present = {}
        # Compare only source chunk IDs; orphaned historical rows do not satisfy coverage.
        ids = list(sections)
        for start in range(0, len(ids), 500):
            rows = conn.execute(
                "SELECT document_chunk_id::text, document_version_id::text, project_id::text,"
                " text_hash, extraction_version, vector_dims(embedding)"
                " FROM public.chunk_embedding WHERE embedding_profile_id = %s"
                " AND document_chunk_id = ANY(%s::uuid[])",
                (profile, ids[start:start + 500]),
            ).fetchall()
            present.update({r[0]: r[1:] for r in rows})
    conflicts = sum(
        row != (*scope(sections[cid]), text_hash(chunk_text(sections[cid])),
                sections[cid]["extraction_version"], settings.embed_dim)
        for cid, row in present.items()
    )
    return {"profile": profile, "chunks": len(sections), "reused": len(present) - conflicts,
            "missing": len(sections) - len(present), "conflicts": conflicts, "schema_ready": True}


def probe_llm():
    from pydantic import BaseModel
    from app.llm.factory import build_llm

    class Probe(BaseModel):
        ok: bool

    result = build_llm(settings).complete_structured(
        system="Return a JSON object with ok=true.", user="Connectivity check.",
        schema=Probe, max_tokens=256,
    )
    if not result.parsed.ok:
        raise RuntimeError("LLM probe failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="No external calls or writes")
    parser.add_argument("--probe", action="store_true", help="Also validate LLM and embedder using synthetic text")
    args = parser.parse_args()
    if args.status and args.probe:
        parser.error("--status and --probe cannot be combined")
    if settings.embed_provider not in ("openai", "bedrock") or settings.embed_dim != 1024:
        raise ValueError("Only OpenAI/Titan 1024-dimensional MSA profiles are supported")
    sections = read_sections(sys.stdin)
    profile = f"{settings.embed_provider}:{settings.embed_model}:d{settings.embed_dim}:{EMBED_INPUT_FORMAT}"
    if settings.dlp_embedding_enabled:
        from app.embed.protection import scoped, single_project
        if args.probe or args.status:
            parser.error("Protected backfill requires full checks. Offline status/probe not supported.")
        embedder = scoped(build_embedder(settings), single_project(sections))
        if len(sections) > 512:
            parser.error("Split by complete documents before protected backfill")
        store = open_pg_store(settings, embedder)
        result = build_pg_index(embedder, sections, store, scope)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    before = report(sections, profile)
    print(json.dumps(before, ensure_ascii=False), flush=True)
    if args.status:
        return 0 if not before["conflicts"] else 2
    if before["conflicts"]:
        raise RuntimeError("Existing profile conflicts; no overwrite")
    embedder = build_embedder(settings)
    if args.probe:
        probe_llm()
        sample = embedder.embed(["Weave local connectivity check"])
        if len(sample) != 1 or len(sample[0]) != 1024 or not all(math.isfinite(x) for x in sample[0]):
            raise RuntimeError("Embedding probe returned invalid vector")
    store = open_pg_store(settings, embedder)
    store.migrate()
    # Bounded batches, resumable after provider errors; existing matching rows are reused.
    rows = list(sections.items())
    for start in range(0, len(rows), 64):
        result = build_pg_index(embedder, dict(rows[start:start + 64]), store, scope)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    after = report(sections, profile)
    print(json.dumps(after, ensure_ascii=False), flush=True)
    if after["missing"] or after["conflicts"] or not after["schema_ready"]:
        raise RuntimeError("Coverage verification failed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # No provider responses, DSNs, credentials or document text in logs.
        print(f"Backfill failed: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1)

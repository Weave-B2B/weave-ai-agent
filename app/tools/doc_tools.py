"""문서 도구: search_docs · get_section · verify_quote · list_baseline_docs (②가 소유, ①③도 사용)."""
import logging
import math
import re
from collections import Counter
from functools import lru_cache

from app.indexing.doc_dates import extract_dates
from app.kb.loader import baselines, documents, sections, superseded_by
from app.tools.errors import BaselineSuperseded, ToolInputError
from app.tools.trace import traced

log = logging.getLogger(__name__)


def _baseline(baseline_id: str) -> dict:
    b = baselines().get(baseline_id)
    if b is None:
        raise ToolInputError(f"unknown baseline_id {baseline_id}")
    return b


def require_active_baseline(baseline_id: str) -> None:
    """새 판단은 현재 기준선으로만 한다. 폐기된 기준선이면 변경합의서로 바뀐 범위를 놓치므로 판단하지 않는다.
    검색 도구 자체는 과거 기준선도 조회할 수 있다 (재현·감사용)."""
    _baseline(baseline_id)
    latest = superseded_by(baseline_id)
    if latest:
        raise BaselineSuperseded(f"BASELINE_SUPERSEDED: {baseline_id}는 {latest}로 대체된 기준선입니다. "
                                 f"현재 기준선({latest}, as_of {baselines()[latest]['as_of']})으로 다시 요청하세요.")


@traced("list_baseline_docs")
def list_baseline_docs(baseline_id: str) -> dict:
    b = _baseline(baseline_id)
    secs = sections()
    all_docs = documents()
    docs = []
    for d in b["document_ids"]:
        doc = dict(all_docs[d])
        # 효력일 등은 문서 원문에서 판단한다 (#92 / 정책 4). 백엔드 입력값 effective_date는 그대로 둔다
        doc["text_dates"] = extract_dates(s for (doc_id, _), s in secs.items() if doc_id == d)
        docs.append(doc)
    failed_docs = [dict(all_docs[d]) for d in b.get("failed_document_ids", []) if d in all_docs]
    return {
        "baseline_id": baseline_id,
        **b,
        "documents": docs,
        "failed_documents": failed_docs,
        "baseline_document_count": b.get("baseline_document_count", len(docs) + len(failed_docs)),
        "searchable_document_count": len(docs),
    }


@traced("get_section")
def get_section(doc_id: str, section_id: str) -> dict:
    s = sections().get((doc_id, section_id))
    if s is None:
        raise ToolInputError(f"unknown section {doc_id}:{section_id}")
    return {"doc_id": doc_id, "doc_version": s["doc_version"], "section_id": section_id, "text": s["text"],
            "page": s["page"], "line_start": s["line_start"], "page_end": s["page_end"],
            "line_end": s["line_end"], "extraction_version": s["extraction_version"],
            # locator = ERD document_chunk_id 운반 ('chunk:<uuid>'). 다른 위치 참조와 구분하려 접두어를 붙인다
            "locator": s["locator"] or f"chunk:{s['chunk_id']}",
            "chunk_id": s["chunk_id"], "start_offset": s["start_offset"], "end_offset": s["end_offset"]}


_WS = re.compile(r"\s+")


@traced("verify_quote")
def verify_quote(quote: str, doc_id: str, section_id: str) -> dict:
    """quote가 섹션 원문의 부분 문자열인지 (공백 차이만 허용). 실패는 오류가 아니라 verified=False."""
    s = sections().get((doc_id, section_id))
    if s is None or not quote.strip():
        return {"verified": False, "matched_text": None}
    text = s["text"]
    chars = [(i, c) for i, c in enumerate(text) if not c.isspace()]
    flat = "".join(c for _, c in chars)
    q = _WS.sub("", quote)
    k = flat.find(q)
    if k < 0:
        return {"verified": False, "matched_text": None}
    start, end = chars[k][0], chars[k + len(q) - 1][0] + 1
    return {"verified": True, "matched_text": text[start:end]}


# ---- 검색: 어휘(문자 bigram) + 벡터(임베딩) 하이브리드. 임베딩이 꺼져 있으면 어휘만 ----
def _grams(t: str) -> Counter:
    t = _WS.sub("", t)
    return Counter(t[i:i + 2] for i in range(len(t) - 1))


def _lexical(query: str, pool: list[dict]) -> list[tuple[float, dict]]:
    n = len(pool)
    grams = {id(s): _grams(s["heading"] + " " + s["text"]) for s in pool}
    df: Counter = Counter()
    for g in grams.values():
        df.update(g.keys())
    q = _grams(query)
    scored = []
    for s in pool:
        g = grams[id(s)]
        sc = sum(math.log(1 + n / df[t]) * min(c, g[t]) for t, c in q.items() if t in g)
        if sc > 0:
            scored.append((sc / math.sqrt(sum(g.values()) + 1), s))
    scored.sort(key=lambda x: -x[0])
    return scored


@lru_cache(maxsize=8)
def vector_backend(project=None, revision=None):
    """(embedder, store) 또는 None. 설정·색인이 없으면 None → 어휘 검색만. 모델이 다르면 IndexMismatch."""
    from app.core.config import settings
    from app.embed import build_embedder
    from app.kb.vector_store import LocalVectorStore
    if settings.retrieval_mode == "lexical":
        return None
    emb = build_embedder(settings)
    if emb is None:
        return None
    path = settings.embed_index_path
    if settings.protects("embedding", project):
        from app.embed.protection import scoped
        emb = scoped(emb, project)
        path = path.with_name(path.name + "." + revision)
    if settings.vector_store == "pgvector":
        from app.kb.vector_store import open_pg_store
        store = open_pg_store(settings, emb)
        store.check(emb)
        return emb, store
    if not path.exists():
        log.warning("임베딩 색인 없음 (%s) — 어휘 검색만 사용. python -m app.kb.build_index", settings.embed_index_path)
        return None
    store = LocalVectorStore(path)
    store.check(emb)
    return emb, store


@lru_cache(maxsize=512)
def _query_vector(query: str, project=None) -> tuple[float, ...]:
    emb, _ = vector_backend(project)
    embed_query = getattr(emb, "embed_query", emb.embed)     # 질의용 임베딩을 따로 쓰는 모델(Cohere)은 그쪽으로
    return tuple(embed_query([query])[0])


def retrieval_label() -> str:
    from app.core.config import settings
    if settings.dlp_embedding_enabled:
        return settings.retrieval_mode + ":protected"
    vb = vector_backend()
    return f"{settings.retrieval_mode}:{vb[1].model_id}" if vb else "lexical-bigram-v0"


@traced("search_docs", version="hybrid-rrf-v1")
def search_docs(query: str, baseline_id: str, top_k: int = 5, filters: dict | None = None) -> list[dict]:
    """기준선의 승인 문서만 검색한다. 다른 프로젝트·기준선 밖 문서는 후보에도 오르지 않는다.
    어휘 순위와 벡터 순위를 RRF로 합친다 — 동의어처럼 글자가 안 겹치는 조항도 벡터 쪽에서 올라온다."""
    from app.core.config import settings
    b = _baseline(baseline_id)
    allowed = set(b["document_ids"])
    if filters and filters.get("doc_types"):
        allowed = {d for d in allowed if documents()[d]["doc_type"] in filters["doc_types"]}
    pool = [s for (d, _), s in sections().items() if d in allowed]
    lex = _lexical(query, pool)
    project = b.get("project_id")
    protected = settings.protects("embedding", project)
    if settings.dlp_embedding_enabled and settings.retrieval_mode != "lexical":
        from app.embed.protection import revision
        if not pool:
            return []
        if any(s.get("project_id") != project for s in pool):
            raise ToolInputError("Mixed project candidates")
        from app.kb.vector_store import EmptyIndex
        try:
            vb = vector_backend(project, revision(project)) if protected else vector_backend(project)
        except EmptyIndex:
            if not protected or settings.retrieval_mode != "hybrid":
                raise
            # Do not cache a missing profile or query the previous raw index.
            log.warning("Protected index empty. Using lexical retrieval for this request.")
            vb = None
    else:
        vb = None if settings.retrieval_mode == "lexical" else vector_backend()
    if vb is None:
        ranked = [(sc, s, "lexical") for sc, s in lex]
    else:
        _, store = vb
        by_chunk = {s["chunk_id"]: s for s in pool}
        vector = (vb[0].embed_query([query])[0] if protected
                  else list(_query_vector(query, project if settings.dlp_embedding_enabled else None)))
        vec = [(sc, by_chunk[cid]) for cid, sc in store.search(vector, set(by_chunk), top_k=max(top_k * 4, 20))]
        if settings.retrieval_mode == "vector":
            if protected:
                # Masked dictionary terms collapse to the same embedding token.
                # Re-rank only returned, authorized candidates, never the raw index.
                from app.agents.outbound_text import Protection
                folded_query = query.casefold()
                terms = {t.casefold() for t in Protection(project, "embedding").terms
                         if t.casefold() in folded_query}
                if terms:
                    def matches(hit):
                        section = hit[1]
                        text = (section["heading"] + " " + section["text"]).casefold()
                        return sum(term in text for term in terms)

                    vec.sort(key=matches, reverse=True)
            ranked = [(sc, s, "vector") for sc, s in vec]
        else:
            ranked = _rrf_fuse(lex, vec)
    return [{"doc_id": s["doc_id"], "section_id": s["section_id"], "score": round(sc, 4), "text": s["text"],
             "page": s["page"], "line_start": s["line_start"], "line_end": s["line_end"], "via": via}
            for sc, s, via in ranked[:top_k]]


def _rrf_fuse(lex: list[tuple[float, dict]], vec: list[tuple[float, dict]], k: int = 60) -> list[tuple[float, dict, str]]:
    score: dict[str, float] = {}
    sec: dict[str, dict] = {}
    via: dict[str, set] = {}
    for name, lst in (("lexical", lex), ("vector", vec)):
        for rank, (_, s) in enumerate(lst, 1):
            cid = s["chunk_id"]
            score[cid] = score.get(cid, 0.0) + 1 / (k + rank)
            sec[cid] = s
            via.setdefault(cid, set()).add(name)
    order = sorted(score, key=lambda c: -score[c])
    return [(score[c], sec[c], "both" if len(via[c]) == 2 else next(iter(via[c]))) for c in order]

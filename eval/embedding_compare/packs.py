"""임베딩 모델 비교 — 실제 분량 테스트 팩(KMS·TripBranch) (#157).

    python -m eval.embedding_compare.packs chunk                      # PDF → 운영 파서(r2) 청크 캐시
    python -m eval.embedding_compare.packs gen --pack trip|kms        # 조항별 고객 질문 생성(LLM, 1회)
    python -m eval.embedding_compare.packs run --out result.json      # 6개 모델 × 단어·벡터·하이브리드

- 문서: ~/Desktop/KMS_SI_2026_v3, ~/Desktop/TripBranch_SI_2026_v2 의 PDF (--kms-dir·--trip-dir로 변경). 저장소에 넣지 않는다.
- 청크: 운영 기본 파서(PDF_PARSER=r2)의 extract_pages → build_chunks. 페이지 전사 fallback이 생기면 멈춘다(LLM 비용·재현성).
- 조항: 청크 제목 경로의 마지막 단계에서 조항 코드(B-01, (C-02), QA-04 …)를 읽는다. 정답은 (문서 접두사, 조항 코드).
- 질의: KMS = 채점표의 고객 원문 14건(kms_queries.json) + 조항마다 LLM이 용어를 바꿔 쓴 질문(kms_gen_queries.json).
  TripBranch = 조항마다 LLM이 만든 고객 질문(trip_queries.json, 조항 문장 복사 금지).
- 검색: 운영 doc_tools의 단어 검색(_lexical)과 RRF(_rrf_fuse)를 그대로 쓰고, 벡터는 코사인 상위 40개(운영 top_k=10의 max(k*4, 20)).
- 지표: 청크 순위를 조항 순위로 접은 뒤 hit@1·hit@3·hit@5·MRR·recall@5(정답 조항 중 상위 5개 안에 든 비율).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pydantic import BaseModel  # noqa: E402

from app.core.config import ROOT, settings  # noqa: E402
from app.embed import build_embedder  # noqa: E402
from app.kb.vector_store import chunk_text, text_hash  # noqa: E402
from app.tools.doc_tools import _lexical, _rrf_fuse  # noqa: E402
from eval.embedding_compare.run import MODELS, _use  # noqa: E402

HERE = Path(__file__).resolve().parent
CACHE = ROOT / "data" / "index" / "compare"
CHUNKS = CACHE / "packs_chunks.json"
DIRS = {"kms": Path.home() / "Desktop" / "KMS_SI_2026_v3", "trip": Path.home() / "Desktop" / "TripBranch_SI_2026_v2"}
_CODE = re.compile(r"\b((?:[A-Z]{1,2})-\d{2}[A-Z]?)\b")
_LEAD_CODE = re.compile(r"^\s*([A-Z]{1,5}-(?:[A-Z]{1,3})?\d{1,3}[A-Z]?)\s")
_TAIL_CODE = re.compile(r"[\[(]([A-Z]{1,5}-(?:[A-Z]{1,3})?\d{1,3}[A-Z]?)[\])]\s*\]?\s*$")
VEC_TOP = 40
SETS = {   # 질의 세트 → (문서 팩, 파일)
    "kms": ("kms", "kms_queries.json"),             # 채점표 고객 원문 (사람이 쓴 질문)
    "kms_gen": ("kms", "kms_gen_queries.json"),     # KMS 조항별 생성 질문 (용어 바꿔 쓰기)
    "trip": ("trip", "trip_queries.json"),
}


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def clause(c: dict) -> tuple[str, str] | None:
    """(문서 접두사, 조항 코드). 제목 경로를 끝에서부터 올라가며 처음 만나는 코드를 쓴다.
    끝에 붙은 (C-01)·[CO-03] → 맨 앞 코드(C-A03, TB-F13) → 그 밖의 코드 순으로 본다. 첫 단계(문서 식별)는 보지 않는다."""
    for seg in reversed(c["heading"].split(">")[1:]):
        m = _TAIL_CODE.search(seg) or _LEAD_CODE.search(seg) or _CODE.search(seg)
        if m:
            return (nfc(c["doc_id"]).split("-")[0], m.group(1))
    return None


# ---------- chunk ----------

def cmd_chunk(a) -> int:
    from app.indexing import pdf_r2

    def no_fallback(image, page):
        raise RuntimeError(f"page {page} needs transcription fallback")

    out = {}
    for pack in ("kms", "trip"):
        d = Path(getattr(a, f"{pack}_dir") or DIRS[pack])
        out[pack] = []
        for f in sorted(d.glob("*.pdf")):
            pages, _ = pdf_r2.extract_pages(f.read_bytes(), nfc(f.stem), no_fallback)
            _, chunks = pdf_r2.build_chunks(nfc(f.stem), pages)
            out[pack] += [{"chunk_id": f"{nfc(f.stem)}:{c['section_id']}", "doc_id": nfc(f.stem),
                           "section_id": c["section_id"], "heading": c["heading"], "text": c["text"]} for c in chunks]
        print(pack, len(out[pack]), "chunks", flush=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    CHUNKS.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return 0


# ---------- gen ----------

class _Q(BaseModel):
    query: str


GEN_SYSTEM = """너는 SI 프로젝트 고객 담당자다. 주어진 계약 문서 조항을 보고, 이 조항을 찾아봐야 답할 수 있는 고객 요청이나 질문을 한국어 한두 문장으로 쓴다.
- 조항 문장을 그대로 옮기지 말고 고객이 평소 쓰는 말로 바꿔 쓴다. 조항 코드·문서 번호·조항 제목은 쓰지 않는다.
- 고객은 문서 내용을 정확히 모른다. 증상·바라는 결과·궁금한 점 위주로 쓴다."""

GEN_SYSTEM_STRICT = GEN_SYSTEM + """
- 조항에 나온 명사·용어를 되도록 다른 말로 바꾼다 (예: 검수 → 확인 테스트, 하자 → 고장). 숫자·날짜는 꼭 필요할 때만 쓴다.
- 한 가지 상황만 묻는다. 여러 질문을 이어 붙이지 않는다."""

GEN = {   # pack → (출력 파일, 프롬프트)
    "trip": ("trip_queries.json", GEN_SYSTEM),
    "kms": ("kms_gen_queries.json", GEN_SYSTEM_STRICT),
}


def grams(t: str) -> set[str]:
    t = re.sub(r"\s+", "", t)
    return {t[i:i + 2] for i in range(len(t) - 1)}


def overlap(query: str, body: str) -> float:
    """질문 글자 bigram 중 조항 본문에도 있는 비율. 높을수록 단어 검색에 유리한(쉬운) 질문."""
    q = grams(query)
    return round(len(q & grams(body)) / len(q), 3) if q else 0.0


def cmd_gen(a) -> int:
    from app.llm.factory import build_llm
    fname, system = GEN[a.pack]
    chunks = json.loads(CHUNKS.read_text(encoding="utf-8"))[a.pack]
    by: dict[tuple[str, str], list[dict]] = {}
    for c in chunks:
        k = clause(c)
        if k:
            by.setdefault(k, []).append(c)
    same_code: dict[str, list] = {}
    for doc, code in by:
        same_code.setdefault(code, []).append([doc, code])
    llm = build_llm(settings)
    out = []
    for (doc, code), cs in sorted(by.items()):
        body = "\n".join(c["text"] for c in cs)[:1500]
        r = llm.complete_structured(system=system, user=f"조항 제목: {cs[0]['heading'].rsplit('>', 1)[-1].strip(' ]')}\n\n{body}",
                                    schema=_Q, tool_name="submit_query")
        q = r.parsed.query.strip()
        # 같은 코드가 여러 문서에 있으면(FSP·SOW의 FR-01 등) 같은 기능의 조항이라 모두 정답으로 본다
        gold = sorted(same_code[code]) if a.pack == "kms" else [[doc, code]]
        out.append({"id": f"{doc}:{code}", "query": q, "gold": gold, "overlap": overlap(q, body)})
        print(out[-1]["id"], out[-1]["overlap"], q, flush=True)
    (HERE / fname).write_text(json.dumps({"source": f"{a.pack} 조항별 LLM 생성 질문", "model": settings.llm_model,
                                          "queries": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


# ---------- run ----------

def _vectors(emb, chunks: list[dict], path: Path) -> tuple[dict, float, int]:
    """청크 벡터. 같은 모델·같은 입력은 파일 캐시를 다시 쓴다."""
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if cache.get("model_id") != emb.model_id or cache.get("dim") != emb.dim:
        cache = {"model_id": emb.model_id, "dim": emb.dim, "vec": {}}
    texts = {c["chunk_id"]: chunk_text(c) for c in chunks}
    todo = [cid for cid, t in texts.items() if text_hash(t) not in cache["vec"]]
    t0 = time.time()
    if todo:
        for cid, v in zip(todo, emb.embed([texts[cid] for cid in todo])):
            cache["vec"][text_hash(texts[cid])] = [round(x, 6) for x in v]
        path.write_text(json.dumps(cache), encoding="utf-8")
    return {cid: cache["vec"][text_hash(t)] for cid, t in texts.items()}, time.time() - t0, len(todo)


def _fold(ranked: list[dict]) -> list:
    """청크 순위 → 조항 순위 (조항 코드가 없는 청크는 그 청크 자체를 한 칸으로)."""
    seen, out = set(), []
    for c in ranked:
        k = clause(c) or ("chunk", c["chunk_id"])
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _score(rows: list[tuple[list, set]]) -> dict:
    n = len(rows)
    res = {"queries": n}
    for k in (1, 3, 5):
        res[f"hit@{k}"] = round(sum(1 for r, g in rows if set(r[:k]) & g) / n, 3)
    res["mrr"] = round(sum(next((1 / i for i, x in enumerate(r, 1) if x in g), 0) for r, g in rows) / n, 3)
    res["recall@5"] = round(sum(len(set(r[:5]) & g) / len(g) for r, g in rows) / n, 3)
    return res


def _search(q: str, pool: list[dict], vec: dict | None, qv: list[float] | None, mode: str) -> list[dict]:
    lex = _lexical(q, pool)
    if mode == "lexical":
        return [s for _, s in lex]
    sims = sorted(((sum(a * b for a, b in zip(qv, vec[c["chunk_id"]])), c) for c in pool), key=lambda x: -x[0])[:VEC_TOP]
    if mode == "vector":
        return [s for _, s in sims]
    return [s for _, s, _ in _rrf_fuse(lex, sims)]


def cmd_run(a) -> int:
    packs = json.loads(CHUNKS.read_text(encoding="utf-8"))
    sets = {name: (pack, json.loads((HERE / f).read_text(encoding="utf-8"))["queries"])
            for name, (pack, f) in SETS.items() if (HERE / f).exists()}
    queries = {name: qs for name, (_, qs) in sets.items()}
    gold = {p: [{tuple(x) for x in q["gold"]} for q in qs] for p, qs in queries.items()}
    for p, qs in queries.items():                       # 정답 조항이 청크에 실제로 있는지 먼저 확인
        have = {clause(c) for c in packs[sets[p][0]]}
        missing = sorted({x for g in gold[p] for x in g} - have)
        if missing:
            raise SystemExit(f"{p}: 청크에 없는 정답 조항 {missing}")
    result = {"chunks": {p: len(v) for p, v in packs.items()}, "queries": {p: len(v) for p, v in queries.items()},
              "lexical": {}, "models": {}}
    for p in queries:
        rows = [(_fold(_search(q["query"], packs[sets[p][0]], None, None, "lexical")), g) for q, g in zip(queries[p], gold[p])]
        result["lexical"][p] = _score(rows)
    print("lexical", json.dumps(result["lexical"], ensure_ascii=False), flush=True)
    models = [tuple(m.split(":", 1)) for m in a.models] if a.models else MODELS
    for provider, model in models:
        _use(provider, model)
        emb = build_embedder(settings)
        embed_query = getattr(emb, "embed_query", emb.embed)
        res = {}
        vecs = {}
        for pk in {pack for pack, _ in sets.values()}:
            path = CACHE / f"packs_{pk}__{provider}__{model.replace(':', '_')}.json"
            vecs[pk] = _vectors(emb, packs[pk], path)
        for p in queries:
            pk = sets[p][0]
            vec, idx_sec, embedded = vecs[pk]
            t0 = time.time()
            qvs = embed_query([q["query"] for q in queries[p]])
            q_sec = time.time() - t0
            res[p] = {"index_sec": round(idx_sec, 1), "embedded": embedded, "query_sec": round(q_sec, 1)}
            for mode in ("vector", "hybrid"):
                rows = [(_fold(_search(q["query"], packs[pk], vec, qv, mode)), g)
                        for q, qv, g in zip(queries[p], qvs, gold[p])]
                res[p][mode] = _score(rows)
        result["models"][f"{provider}:{model}"] = res
        print(f"{provider}:{model}", json.dumps(res, ensure_ascii=False), flush=True)
    if a.out:
        Path(a.out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chunk")
    c.add_argument("--kms-dir")
    c.add_argument("--trip-dir")
    g = sub.add_parser("gen")
    g.add_argument("--pack", choices=sorted(GEN), required=True)
    r = sub.add_parser("run")
    r.add_argument("--models", nargs="*")
    r.add_argument("--out")
    a = ap.parse_args(argv)
    return {"chunk": cmd_chunk, "gen": cmd_gen, "run": cmd_run}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())

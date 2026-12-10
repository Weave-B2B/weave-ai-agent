"""임베딩 모델 비교 (#157). 모델마다 색인을 따로 만들고, 운영 검색 코드(search_docs)로 같은 질의를 돌려 Hit@k·MRR을 잰다.

    python -m eval.embedding_compare.run                         # 6개 모델 전부
    python -m eval.embedding_compare.run --models openai:text-embedding-3-small --out r.json

질의·정답은 eval/run_eval.py retrieval()과 같다 (Agent2 평가 세트 train·validation·test·hard, unclear 제외, 항목 문장으로 검색).
기본 세트(31개)만으로는 어휘 검색도 hit@1 0.935라 차이가 1~2문항이어서 hard(16개)를 더한다.
색인은 data/index/compare/ (git 제외)에 모델별로 두고, 바뀌지 않은 청크는 다시 임베딩하지 않는다.
API 키: openai=EMBED_API_KEY(없으면 LLM_API_KEY), gemini=GEMINI_API_KEY, bedrock=AWS 자격 증명.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.core.config import ROOT, settings  # noqa: E402
from app.embed import build_embedder  # noqa: E402
from app.kb.loader import sections  # noqa: E402
from app.kb.vector_store import build_index  # noqa: E402
from app.tools import doc_tools  # noqa: E402
from eval.run_eval import retrieval  # noqa: E402

DIM = 1024
SPLITS = ("train", "validation", "test", "hard")
MODELS = (                                      # (provider, model) — 회사별 최신 · 비교 기준
    ("openai", "text-embedding-3-small"),
    ("openai", "text-embedding-3-large"),
    ("gemini", "gemini-embedding-001"),
    ("gemini", "gemini-embedding-2"),
    ("bedrock", "amazon.titan-embed-text-v2:0"),
    ("bedrock", "global.cohere.embed-v4:0"),    # 서울 리전은 리전 간 추론 프로필로만 호출된다
)
INDEX_DIR = ROOT / "data" / "index" / "compare"


def _use(provider: str, model: str) -> None:
    settings.embed_provider = provider
    settings.embed_model = model
    settings.embed_dim = DIM
    settings.vector_store = "local"
    settings.embed_index_path = INDEX_DIR / f"{provider}__{model.replace(':', '_').replace('/', '_')}.json"
    if provider == "gemini":
        settings.embed_api_key = settings.gemini_api_key
        settings.embed_base_url = ""
    elif provider == "openai":
        settings.embed_base_url = "https://api.openai.com/v1"


def _reset() -> None:
    doc_tools.vector_backend.cache_clear()
    doc_tools._query_vector.cache_clear()


def _measure() -> dict:
    out = {}
    for mode in ("vector", "hybrid"):
        settings.retrieval_mode = mode
        _reset()
        t = time.time()
        r10 = retrieval(SPLITS, k=10)           # 첫 실행에서 질의 임베딩을 만들고 이후는 캐시
        q_sec = time.time() - t
        r1, r3, r5 = (retrieval(SPLITS, k=k) for k in (1, 3, 5))
        out[mode] = {"items": r10["items"], "hit@1": r1["hit@1"], "hit@3": r3["hit@3"], "hit@5": r5["hit@5"],
                     "hit@10": r10["hit@10"], "mrr@10": r10["mrr"], "query_sec": round(q_sec, 1)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--models", nargs="*", help="provider:model (기본: 6개 전부)")
    ap.add_argument("--out", default=None, help="결과 JSON 경로")
    a = ap.parse_args(argv)
    models = [tuple(m.split(":", 1)) for m in a.models] if a.models else MODELS
    INDEX_DIR.mkdir(parents=True, exist_ok=True)

    saved_mode = settings.retrieval_mode
    settings.retrieval_mode = "lexical"
    _reset()
    results = {"dim": DIM, "splits": SPLITS, "lexical": {k: v for k, v in _lex().items()}, "models": {}}
    for provider, model in models:
        _use(provider, model)
        emb = build_embedder(settings)
        t = time.time()
        rep = build_index(emb, sections(), settings.embed_index_path)
        idx_sec = time.time() - t
        res = {"index_sec": round(idx_sec, 1), "index": rep, **_measure()}
        results["models"][f"{provider}:{model}"] = res
        print(f"{provider}:{model}", json.dumps({m: res[m] for m in ("vector", "hybrid")}, ensure_ascii=False), flush=True)
    settings.retrieval_mode = saved_mode
    if a.out:
        Path(a.out).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def _lex() -> dict:
    r1, r3, r5, r10 = (retrieval(SPLITS, k=k) for k in (1, 3, 5, 10))
    return {"items": r10["items"], "hit@1": r1["hit@1"], "hit@3": r3["hit@3"], "hit@5": r5["hit@5"],
            "hit@10": r10["hit@10"], "mrr@10": r10["mrr"]}


if __name__ == "__main__":
    sys.exit(main())

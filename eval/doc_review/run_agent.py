"""문서 검토 에이전트(#91)를 평가셋으로 돌리고 채점한다 (실제 LLM 호출 — 비용 발생).

사용: python -m eval.doc_review.run_agent [--cases V01,M03] [--out 결과.json] [--prompt-version dr-v1] [--set base|hard|all]
LLM 설정은 .env(LLM_PROVIDER·LLM_MODEL 등)를 따른다. 엔진·모델 방식은 DOC_REVIEW_ENGINE·DOC_REVIEW_LLM (#249). 결과 파일에 후보·트레이스·토큰 사용량을 남긴다.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path


def _imports():
    """프롬프트는 import 시점에 읽으므로 --prompt-version을 정한 뒤에 불러온다."""
    global build_doc_review_agent, build_doc_review_llm, DocReviewInput, settings, load_cases, materialize, score, DATA
    from app.agents.doc_review import DocReviewInput, build_doc_review_agent, build_doc_review_llm
    from app.core.config import settings
    from eval.doc_review.dataset import DATA, load_cases, materialize
    from eval.doc_review.score import score


def to_predictions(result) -> list[dict]:
    return [{"type": f.type, "docs": f.docs, "codes": f.codes, **({"change": f.change} if f.change else {}),
             "confidence": f.confidence, "title": f.title} for f in result.findings]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--set", choices=["base", "hard", "all"], default="base", help="hard: 힌트 없는 어려운 사례 (#147)")
    ap.add_argument("--prompt-version", help="문서 검토 프롬프트 버전 (기본: DOC_REVIEW_PROMPT_VERSION 또는 dr-v1)")
    a = ap.parse_args()
    if a.prompt_version:
        os.environ["DOC_REVIEW_PROMPT_VERSION"] = a.prompt_version
    try:
        _imports()
    except ValueError as e:                              # 없는 버전
        sys.exit(str(e))
    from app.agents.doc_review.prompts import PROMPT_VERSION
    print(f"prompt_version: {PROMPT_VERSION}", flush=True)
    cases = (load_cases() if a.set in ("base", "all") else []) + \
        (load_cases(DATA / "hard" / "cases.jsonl") if a.set in ("hard", "all") else [])
    if a.cases:
        wanted = set(a.cases.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    llm = build_doc_review_llm(settings)
    print(f"engine: {settings.doc_review_engine}, llm: {settings.doc_review_llm}", flush=True)
    predictions, runs = {}, {}
    for case in cases:
        started = time.time()
        result = build_doc_review_agent(llm).run(DocReviewInput(as_of=case["as_of"], documents=materialize(case),
                                                        prior_judgments=case.get("prior_judgments", [])))
        predictions[case["id"]] = to_predictions(result)
        runs[case["id"]] = {"seconds": round(time.time() - started, 1), "usage": result.usage, "coverage": result.coverage,
                            "steps": len(result.trace), "findings": predictions[case["id"]], "trace": result.trace}
        print(f"{case['id']}: 후보 {len(predictions[case['id']])}개, 단계 {len(result.trace)}, "
              f"호출 {result.usage['calls']}, 토큰 {result.usage['input_tokens']}/{result.usage['output_tokens']}"
              f"(캐시 {result.usage.get('cached_input_tokens', 0)}), {runs[case['id']]['seconds']}s", flush=True)
    total = lambda k: sum(r["usage"].get(k, 0) for r in runs.values())
    tin = total("input_tokens")
    s = {"prompt_version": PROMPT_VERSION, "engine": settings.doc_review_engine, "llm": settings.doc_review_llm, **(next(iter(runs.values()))["usage"].get("settings", {}) if runs else {}),
         **score(cases, predictions),
         "cost": {"input_tokens": tin, "cached_input_tokens": total("cached_input_tokens"), "output_tokens": total("output_tokens"),
                  "cache_rate": round(total("cached_input_tokens") / tin, 3) if tin else None, "llm_calls": total("calls"),
                  "actions": sum(len(r["trace"]) for r in runs.values()),
                  "items_read": sum(len(h.get("result", {}).get("read", [])) for r in runs.values() for h in r["trace"]
                                    if h.get("action") == "read_items"),
                  "seconds": round(sum(r["seconds"] for r in runs.values()))}}
    print(json.dumps({k: v for k, v in s.items() if k != "cases"}, ensure_ascii=False))
    for row in s["cases"]:
        if row["missed"] or row["forbidden"] or row["extra"]:
            print(row)
    if a.out:
        Path(a.out).write_text(json.dumps({"score": s, "runs": runs}, ensure_ascii=False, indent=1), encoding="utf-8")

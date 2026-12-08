"""메일 의도 분류 eval. 설정된 LLM(.env의 LLM_PROVIDER·MAIL_INTENT_MODEL)으로 샘플을 분류해 정확도를 본다.

실행: python3 -m eval.run_mail_intent_eval
"""
import json
from collections import Counter

from app.agents.mail_intent import MailIntentInput, classify
from app.core.config import settings
from app.llm.factory import build_llm

PATH = settings.eval_dir / "mail_intent" / "samples.jsonl"


def main() -> None:
    llm = build_llm(settings.model_copy(update={"llm_model": settings.mail_intent_model or settings.llm_model}))
    rows = [json.loads(line) for line in PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    hits, review, confusion = 0, 0, Counter()
    for row in rows:
        out = classify(MailIntentInput(**{k: row[k] for k in ("subject", "body") if k in row},
                                       thread_summary=row.get("thread_summary")),
                       llm, min_confidence=settings.mail_intent_min_confidence,
                       max_body_chars=settings.mail_intent_max_body_chars, max_tokens=settings.mail_intent_max_tokens)
        ok = out.intent == row["expected"]
        hits += ok
        review += out.review_required
        confusion[(row["expected"], out.intent)] += 1
        print(f"{'O' if ok else 'X'} {row['id']} 기대={row['expected']} 결과={out.intent} "
              f"conf={out.confidence:.2f}{' (검토)' if out.review_required else ''} - {out.reason}")
    print(f"\n정확도 {hits}/{len(rows)}, 검토 필요 {review}건, 모델 {out.model}")
    # 변경요청을 놓친 건(가장 위험)
    missed = sum(n for (exp, got), n in confusion.items() if exp == "CHANGE_REQUEST" and got != exp)
    print(f"변경요청 누락 {missed}건")


if __name__ == "__main__":
    main()

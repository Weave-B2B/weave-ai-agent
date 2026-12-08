# 수집 메일 의도 분류 (#137)

backend가 Gmail 메일로 CR을 만든 직후 호출해 변경요청인지 판단한다. Agent 1 분해 전 가벼운 단계.

## API

`POST /internal/v1/mail-intents` (동기, `X-Internal-Token`)

```json
요청 {"subject": "...", "body": "...(필수)", "sender": "...", "threadSummary": "...(선택, 회신 재분류용)"}
응답 {"intent": "CHANGE_REQUEST|INQUIRY|ACKNOWLEDGEMENT|OTHER", "confidence": 0.92, "reason": "...", "reviewRequired": false, "model": "openai:gpt-6-luna"}
```

- `reviewRequired` = confidence < `MAIL_INTENT_MIN_CONFIDENCE`(기본 0.7)
- 실패: 502(모델 출력 오류) / 503(설정 오류) / 401(토큰) / 422(본문 없음). backend는 실패를 검토 필요로 처리

backend 처리: CHANGE_REQUEST·검토 불필요 → Agent 1 분해 / 그 외·검토 불필요 → DISMISSED / 검토 필요 → RECEIVED + 검토 표시

## 설정

| 환경 변수 | 기본 | 설명 |
|---|---|---|
| `MAIL_INTENT_MODEL` | (`LLM_MODEL`) | 작은 모델 권장. provider는 `LLM_PROVIDER` 공유 |
| `MAIL_INTENT_MAX_TOKENS` | 512 | |
| `MAIL_INTENT_MIN_CONFIDENCE` | 0.7 | |
| `MAIL_INTENT_MAX_BODY_CHARS` | 6000 | 본문 자르기 |

## eval

`python3 -m eval.run_mail_intent_eval` — `eval/dataset/mail_intent/samples.jsonl`(13건, 합성). 2026-12-08 gpt-6-luna 13/13

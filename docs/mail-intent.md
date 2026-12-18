# 수집 메일 의도 분류 (#137, #208)

backend가 Gmail 메일로 CR을 만든 직후 호출해 답장·처리가 필요한 메일인지 거른다. Agent 1 분해 전 가벼운 단계.
항목별 성격(변경·확인문의·일정)은 Agent 1 항목 intent가 판단한다 ([orchestration/issue-mail-reply-todos.md](orchestration/issue-mail-reply-todos.md)).

## API

`POST /internal/v1/mail-intents` (동기, `X-Internal-Token`)

```json
요청 {"subject": "...", "body": "...(필수)", "sender": "...", "threadSummary": "...(선택, 회신 재분류용)"}
응답 {"intent": "CHANGE_REQUEST|INQUIRY|SCHEDULE|ACKNOWLEDGEMENT|OTHER", "confidence": 0.92, "reason": "...", "reviewRequired": false, "model": "openai:gpt-6-luna"}
```

- `reviewRequired` = confidence < `MAIL_INTENT_MIN_CONFIDENCE`(기본 0.7)
- 실패: 502(모델 출력 오류) / 503(설정 오류) / 401(토큰) / 422(본문 없음). backend는 실패를 검토 필요로 처리

| intent | 의미 | backend 처리 (검토 불필요일 때) |
|---|---|---|
| CHANGE_REQUEST | 변경요청 (견적 요청·산출물 일정 변경 포함) | Agent 1 분해 |
| INQUIRY | 문의 (현황·사용법·범위 확인) | Agent 1 분해 (#208) |
| SCHEDULE | 회의·일정 조율 | Agent 1 분해 (#208) |
| ACKNOWLEDGEMENT | 단순 회신·확인·승인 | DISMISSED |
| OTHER | 무관 공지·광고·자동 발송 | DISMISSED |

- 섞이면 변경요청 > 문의·일정 > 단순 회신·기타. 애매하면 답장 필요 쪽 + 낮은 confidence
- 검토 필요 → RECEIVED + 검토 표시

## 설정

| 환경 변수 | 기본 | 설명 |
|---|---|---|
| `MAIL_INTENT_MODEL` | (`LLM_MODEL`) | 작은 모델 권장. provider는 `LLM_PROVIDER` 공유 |
| `MAIL_INTENT_MAX_TOKENS` | 512 | |
| `MAIL_INTENT_MIN_CONFIDENCE` | 0.7 | |
| `MAIL_INTENT_MAX_BODY_CHARS` | 6000 | 본문 자르기 |

## eval

`python3 -m eval.run_mail_intent_eval` — `eval/dataset/mail_intent/samples.jsonl`(18건, 합성). 2026-12-08 gpt-6-luna 13/13 (#208 기준 변경 후 재측정 필요). `답장 필요 누락`이 0이어야 함

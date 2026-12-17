# Agent1 item_type·intent 라벨 eval

`samples.jsonl`: 합성 메일 54건, 항목 65개. 정답 라벨은 `a1-draft-v5.txt` 규칙을 따랐고, 아직 팀 검수 전이에요.

| 필드 | 설명 |
|---|---|
| `message_text` | 메일 원문 |
| `items[].item_type` / `intent` | 정답 라벨 (새 라벨, legacy 아님) |
| `items[].quotes` | 항목 근거 원문 (원문에 정확히 1번 나와요). 예측 span과 매칭하는 데 써요 |
| `note` | 판단 근거나 어려운 사례 표시 |

라벨 분포
- item_type: function 48 · deadline 7 · constraint 5 · dependency 5
- intent: change_request 14 · confirmation 12 · inform 11 · defect·issue_report·status_check 6씩 · estimate_request·estimate_only 5씩

실행
```bash
python3 -m eval.run_agent1_label_eval --check        # 데이터 검사만
python3 -m eval.run_agent1_label_eval --runs 3 --out /tmp/a1-label.json
```
라벨별 Precision·Recall·F1과 Macro F1을 출력해요. 항목 분할이 달라 매칭되지 않은 정답은 FN, 매칭되지 않은 예측은 FP로 계산해요.

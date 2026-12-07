# 실행 이벤트 추적 가이드 (WEAVE-23)

AI 분석 실행 시 발생하는 7종 이벤트(`job`, `decision`, `step`, `question`, `state`, `llm`, `tool`)를 1줄 JSON으로 기록하고 조회하는 방법입니다.

## 1. 환경변수 설정

| 환경변수 | 기본값 | 설명 |
| :--- | :--- | :--- |
| `EVENT_LOG_ENABLED` | `true` | 이벤트 기록 활성화 여부 |
| `EVENT_LOG_SINK` | `file` | `file`(로컬 `.jsonl` 저장) / `stdout`(Docker·K8s 표준 출력) / `none` |
| `EVENT_LOG_DIR` | `logs/runs` | `file` 모드일 때 `{run_id}.jsonl` 저장 경로 |
| `EVENT_LOG_INCLUDE_LLM_PAYLOAD` | `true` | `llm` 이벤트에 프롬프트·응답 원문 포함 여부 (`dev` K8s에서는 `false` 권장) |
| `EVENT_LOG_LLM_PAYLOAD_MAX_CHARS` | `0` | `0`이면 무제한, 양수면 해당 글자 수로 자름 |

## 2. 조회 예시

### 로컬 직접 실행 (`file` 모드)
```bash
cat logs/runs/eaf7218c-28b3-42c9-93bb-b213ff98cec9.jsonl | jq .
```

### 로컬 Docker (`stdout` 모드)
```bash
docker compose logs ai-worker | jq 'select(.run_id=="eaf7218c-28b3-42c9-93bb-b213ff98cec9")'
```

### Grafana (Loki) — dev/운영 K8s
```logql
{app="weave-ai-worker"} | json | run_id="eaf7218c-28b3-42c9-93bb-b213ff98cec9"
```

- `operation_id`로 특정 요청만 필터링:
```logql
{app="weave-ai-worker"} | json | run_id="eaf7218c-28b3-42c9-93bb-b213ff98cec9" | operation_id="..."
```
- `llm` 모델 오류만 모아 보기:
```logql
{app="weave-ai-worker"} | json | type="llm" | data_status!="ok"
```

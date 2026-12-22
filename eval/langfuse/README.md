# 문서 검토 에이전트 LangGraph · LangChain · Langfuse 시범 (#249)

문서 검토 에이전트에 세 도구를 시범으로 붙였어요. 기존 실행 방식과 결과·비용을 비교한 기록이에요.
**기본값은 기존 방식 그대로**이고, 아래 설정을 줄 때만 새 방식으로 돌아요.

## 무엇을 바꿨나

| 도구 | 적용 위치 | 켜는 설정 |
|---|---|---|
| LangGraph | 실행 흐름을 그래프로 바꿨어요. `prepare → decide → act → (반복) → finalize`, 단계 한도에 닿으면 `final_extract`를 거쳐요. 판단·울타리 코드는 기존 단계 메서드를 그대로 써요. ([graph.py](../../app/agents/doc_review/graph.py)) | `DOC_REVIEW_ENGINE=langgraph` |
| LangChain | 모델 호출 한 번(`_call`)만 `ChatOpenAI`·`ChatBedrockConverse`로 바꿨어요. 스키마 검증, 1회 재시도, 이벤트 기록, 오류 처리는 기존 공통 클래스를 그대로 써요. ([langchain_llm.py](../../app/llm/langchain_llm.py)) | `DOC_REVIEW_LLM=langchain` |
| Langfuse | LangGraph 실행에 콜백을 달아 노드·LLM 호출·토큰을 기록해요. ([tracing_langfuse.py](../../app/core/tracing_langfuse.py)) | `LANGFUSE_HOST`·`LANGFUSE_PUBLIC_KEY`·`LANGFUSE_SECRET_KEY` |

- Langfuse는 **로컬 주소만 허용**해요. 검토할 문서 원문이 프롬프트에 그대로 실리기 때문이에요. 외부 주소는 `LANGFUSE_ALLOW_REMOTE=true`를 명시해야만 써요.
- Langfuse 기록에 실패해도 검토 결과에는 영향이 없어요.
- 기존 실행 코드(`DocReviewAgent.run`)는 단계 메서드로 나누기만 했어요. 동작은 같아요(기존 테스트 51개 통과).

## 실행 방법

### 1. 패키지 설치

```bash
uv pip install --python .venv/bin/python3 -r requirements.txt
```

패키지는 `requirements.txt`에 들어 있어서 도커 이미지에도 포함돼요. 기본값이 꺼짐이라 설정을 주지 않으면 동작은 바뀌지 않아요.

도커 컨테이너(AI API·워커)에서 켤 때는 `.env.msa`에 아래를 넣어요. 컨테이너 안에서는 `localhost` 대신 `host.docker.internal`로 접속해요.

```bash
DOC_REVIEW_ENGINE=langgraph
DOC_REVIEW_LLM=langchain
LANGFUSE_HOST=http://host.docker.internal:3100
LANGFUSE_PUBLIC_KEY=...   # eval/langfuse/.env의 LANGFUSE_INIT_PROJECT_PUBLIC_KEY
LANGFUSE_SECRET_KEY=...   # eval/langfuse/.env의 LANGFUSE_INIT_PROJECT_SECRET_KEY
```

### 2. 로컬 Langfuse 띄우기

```bash
cd eval/langfuse
bash setup-env.sh                              # .env를 무작위 값으로 생성 (커밋하지 않음)
docker compose -p langfuse-local up -d         # 화면: http://localhost:3100
```

- 로그인 계정: `admin@langfuse.localhost`이고, 비밀번호는 `.env`의 `LANGFUSE_INIT_USER_PASSWORD`예요.
- 밖으로 여는 포트는 화면(3100) 하나예요. 프론트 개발 서버가 3000을 쓰고 있어서 피했어요.
- 컨테이너 6개가 메모리를 약 2.2GB 써요.
- `minio/minio` 이미지는 배포가 중단됐어요. 그래서 weave MSA와 같은 `cgr.dev/chainguard/minio`를 쓰고, 버킷 폴더는 `minio-init`이 만들어요.
- 비용을 보려면 Langfuse에 모델 단가를 등록해야 해요(Settings → Models). 기본 목록에 `gpt-6-luna`가 없어요.
- 끄기: `docker compose -p langfuse-local down`(데이터 유지)

### 3. 평가 돌리기

```bash
# 기존 방식
PYTHONPATH=. python3 -m eval.doc_review.run_agent --out before.json

# 새 방식 + Langfuse 기록
set -a; . eval/langfuse/.env; set +a
LANGFUSE_HOST=http://localhost:3100 \
LANGFUSE_PUBLIC_KEY=$LANGFUSE_INIT_PROJECT_PUBLIC_KEY LANGFUSE_SECRET_KEY=$LANGFUSE_INIT_PROJECT_SECRET_KEY \
DOC_REVIEW_ENGINE=langgraph DOC_REVIEW_LLM=langchain \
PYTHONPATH=. python3 -m eval.doc_review.run_agent --out after.json
```

## 비교 결과

조건: 기본 평가셋 18개 사례, 찾아야 할 지적 16건, `gpt-6-luna`, 프롬프트 `dr-v5`, 여러 행동 모드, 한 번에 읽기 15개.
두 조합을 같은 시각에 함께 돌렸어요(2026-12-22).

### 1회차

| 항목 | 기존 방식 | LangGraph + LangChain |
|---|---:|---:|
| 찾아야 할 지적 | 16/16 | 16/16 |
| 금지 오답 | 0 | 0 |
| 미확인 표시 정확도 | 1.0 | 1.0 |
| 정답 외 추가 후보 | 1건 (V04) | 0건 |
| LLM 호출 | 64회 | 54회 |
| 입력 토큰 (캐시) | 663K (166K) | 501K (105K) |
| 출력 토큰 | 42K | 34K |
| 시간 합계 | 228초 | 210초 |
| 비용 (Luna) | 약 $0.07 | 약 $0.06 |

### 3회 평균

같은 조건으로 조합마다 3번씩 돌렸어요(2·3회차는 네 실행을 동시에).

| 항목 | 기존 방식 | LangGraph + LangChain | 차이 |
|---|---:|---:|---:|
| 찾아야 할 지적 | 16/16 (3회 모두) | 16/16 (3회 모두) | 같음 |
| 금지 오답 | 0 | 0 | 같음 |
| 정답 외 추가 후보 | 1.0건 | 0.7건 | — |
| LLM 호출 | 64.0회 (62~66) | 53.7회 (52~55) | −16% |
| 호출당 행동 수 | 1.93 | 2.34 | +21% |
| 입력 토큰 | 657K | 501K | −24% |
| 캐시 입력 토큰 | 180K | 115K | — |
| 출력 토큰 | 41K | 35K | −15% |
| 시간 합계 | 212초 | 213초 | 같음 |
| 비용 (Luna) | 약 $0.070 | 약 $0.057 | −19% |

호출 수 범위가 3회 모두 겹치지 않아서, 우연한 차이로 보기는 어려워요.

## 해석과 한계

- 두 방식은 같은 단계 코드를 써서 **판단 결과가 달라질 이유가 없어요.** FakeLlm으로 같은 행동을 넣으면 결과와 LLM이 보는 관찰이 완전히 같아요([test_doc_review_graph.py](../../tests/test_doc_review_graph.py)).
- **호출·토큰이 줄어든 원인은 LangGraph가 아니라 출력 받는 방식이에요.**
  - 기존 클라이언트는 OpenAI `json_schema strict` 구조화 출력으로 받아요.
  - LangChain 경로는 도구 호출(function call)을 강제해서 그 인자로 받아요.
  - 도구 호출 방식에서 모델이 한 번에 행동을 더 많이 골랐어요(호출당 1.93 → 2.34개).
  - 따라서 LangChain 없이 기존 클라이언트의 출력 방식만 바꿔도 같은 효과가 날 가능성이 커요. 이건 따로 확인해야 해요.
  - 도구 호출 방식은 strict가 아니어서 스키마가 어긋날 수 있어요. 어긋나면 기존 공통 클래스가 1회 다시 시도해요.
- 시간은 차이가 없어요. 호출이 줄어든 만큼 한 번의 응답이 길어졌어요.
- LangChain 경로는 OpenAI만 실제로 돌려봤어요. Bedrock(`ChatBedrockConverse`)은 코드만 있고 실행 확인은 안 했어요.
- `langgraph`를 `>=0.2,<1`에서 `>=1,<2`로 올렸어요. LangChain 1.x 패키지와 버전을 맞추기 위해서예요. 챗봇 모듈도 같은 패키지를 써요.
- Langfuse에 Luna 단가를 넣을 때 캐시 할인은 반영하지 않았어요. 화면의 비용은 실제보다 조금 높게 나와요.

## 얻은 것과 판단

- **LangGraph:** 실행 흐름이 그림과 노드 이름으로 보여요. Langfuse에서 단계별로 나뉘어 보이는 게 가장 큰 이득이에요. 성능 이득은 없어요.
- **LangChain:** 비용이 19% 줄었지만, 이건 LangChain 자체보다 도구 호출 방식 덕분으로 보여요. 기존 클라이언트로도 얻을 수 있는 이득이라, LangChain을 들이는 이유로는 약해요.
- **Langfuse:** 사례별 호출·토큰·시간·프롬프트를 화면에서 바로 볼 수 있어요. 이번 같은 비교에서 로그를 손으로 모을 필요가 줄어요. 셋 중 가장 쓸모가 커요.

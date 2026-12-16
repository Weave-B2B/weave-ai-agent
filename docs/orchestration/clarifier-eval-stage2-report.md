# Clarifier 평가 2단계 — 구현 검토 및 오프라인 검증 결과

> 공유 범위: 설계·평가 기록만 포함한 Docs-only 자료입니다. 구현·프롬프트·환경변수·평가 실행 코드는 이 PR에 포함하지 않습니다. 수치·상태는 각 평가 시점 기준이며, 발표용 읽기 순서와 최신 후속 결과는 [공유 개요](clarifier-design-evaluation-overview.md)를 참고하세요.

2026-12-16. **관련 pytest 358개, dev 20건 Smoke, 고정 A1/A2를 사용하는 부분 통합 Replay 20건을 검증했다. 실제 모델 Baseline은 아직 실행하지 않았다.** Agent 1/2 실제 모델 호출·유료 API 호출은 0회이며 운영 분석 소스·모델 설정을 변경하지 않았다. Blind는 초기 Baseline 검증 이후 구축한다.

## 1. 구현 검토와 수정

| 영역 | 확인·수정 내용 |
|---|---|
| Runner | 기본 validate-only 유지. offline-smoke/offline-replay만 CLI 제공; 모델 factory 호출 없이 명시적 downstream client 주입. 초기 입력과 미래 답변 분리, 실제 소스·스키마·fixture 해시 보존 |
| Scorer | 미검수 질문을 분모에서 빼 점수를 높이지 않도록 전체 표시 질문 분모와 N/A 유지. 다른 ID의 의미 중복은 필요 질문으로 중복 인정하지 않음. 검증된 해소만 essential 분모 제외, 누락된 충분 답변 재개 관측은 분모 유지. 빈 draft는 0 MD로 처리하지 않음; 실제 Supervisor args 정규화 |
| Budget Guard | 총액/단계/시도 상한·SQLite 원자적 예약 재검증. 사용량 누락·타임아웃·실제 모델/요금제 불일치 시 예약 보존 및 중단. 무재시도·무리다이렉트 transport 계약, Standard 강제, 유료 도구/임의 tier·미승인 요청 필드 거부 |
| 모델 주입 | RoleRouter 및 실제 OpenAI adapter 진입점 모두 역할/tool을 검사. A1/A2·미설정 역할 fallback 금지. 실제 adapter + 가짜 HTTP로 서로 다른 downstream 모델과 재시도별 예약을 검증 |
| A3 adapter | finalize_estimates no-op 우회를 제거. 기존 범위/인용 검증·공수 변환·계산 후처리와 stale workbook 검사를 실행. 계산 응답이 없는 동적 입력은 금액 미확정으로 남김 |
| 토큰 상한 | 실제 adapter 검증에서 발견한 활동별 A3 최소 출력 12,000토큰을 반영. 다른 역할은 4,096토큰, 초기 Baseline effort는 명시하지 않아 기존 기본 동작 유지 |

기존 `eval/doc_review` JSONL loader, typed schema, 기존 Clarifier/Supervisor/A3 구현, FakeCoordinatedRunStateClient, Backend가 생성한 계산 응답 fixture를 재사용했다. 계산 공식을 평가 코드에 새로 구현하거나 임의 금액으로 대신하지 않았다. 변경 전 중간 보고서는 로컬 산출물에 별도 보존했다.

## 2. 역할별 fixture 보완

roles 데이터 (`../../eval/dataset/clarifier/roles/`; 별도 보관 자료, 본 PR 미포함)에 20건의 A1Input/A1Output/A2Output, ProvisionalAgent3Input 및 Supervisor decision state를 고정했다. 생성·검증 코드 (`../../eval/clarifier/role_fixtures.py`; 별도 보관 자료, 본 PR 미포함)는 입력·출처·prompt·단가·계산 응답 해시를 검사한다. Clarifier gold action/예상 상태/미래 답변은 입력에 포함하지 않는다.

- 기존 chain 참조 7건은 원문·상류 typed 결과를 재사용했다. 나머지는 기존 isolated 입력을 typed 합성 fixture로 확장했다. 원본 상류 결과와 합성 전제는 모두 실제 모델 출력과 구별한다.
- 자료가 없는 계약은 unclear, WBS/일정은 미제공 상태로 명시했다. 모르는 사실이나 납기를 확정하지 않는다. 기존 합성 Jira 완료 작업과 과거 답변도 고정 입력에 연결했다.
- 014/020의 단가 등급 경로는 명시적인 **합성 범위 제외 문서와 합성 등급 단가표 전제**로 검증했다. 실제 계약/공식 단가/사람의 승인으로 주장하지 않는다.
- fixture 20건과 gold 20건 모두 review_needed다. 오프라인 스키마·실행 준비와 사람 검수·유료 실행 승인은 별개다. 기존 cases/inputs/review.csv는 수정하지 않았다.

role A3 단독 실행은 같은 고정 상류·의존성을 실제 A3Orchestration에 넣는다. Supervisor 단독 실행은 실제 choose_action을 사용한다. 20건 모두 typed role adapter 실행을 테스트했다.

## 3. 부분 통합 Replay

replay.py (`../../eval/clarifier/replay.py`; 별도 보관 자료, 본 PR 미포함)는 고정 A1/A2 결과를 실제 fenced commit 경로에 로드한 뒤 기존 RunSupervisorRuntime, A3Orchestration/LlmAgent3 및 legacy Clarifier를 실행한다. 상류를 다시 요청해도 변경되지 않은 입력에 한해 고정 adapter를 읽으며 모델을 생성하지 않는다. 새 답변 등으로 상류가 달라지는 continuation은 별도 snapshot 없이는 거부한다.

이번 CLI 검증의 downstream 응답은 ScriptedClient이며 **실제 모델 성능 측정이 아니다**. 별도 테스트에서는 실제 OpenAI adapter와 Budget Guard까지 가짜 HTTP 응답으로 연결하여 역할별 모델 주입·usage 정산·스키마 재시도를 확인했다. 두 경로 모두 실제 네트워크는 차단했다.

Replay는 다음 중 하나에서 종료한다: 입력 대기, 근거/확인 보류, 문서 생성 직전 경계. 고객 문서 작성 모델·외부 메일/PR 생성·최종 승인·운영 저장소는 실행하지 않는다. 따라서 전체 서비스 E2E나 최종 문서/승인 재개 성능이 아니다.

| 최종 상태 | dev 건수 |
|---|---:|
| 문서 생성 직전 경계 | 7 |
| 필수 입력 대기 | 3 |
| 근거·확인 보류 | 10 |
| 실행 오류 | 0 |

고정 응답으로 A3 4회, Supervisor 46회, 검색 계획 20회, Writer 20회의 구조화 응답 경로를 확인했다. 이는 90회의 **오프라인 대본 응답**이며 실제 API 호출/토큰 실측이 아니다. 014/020의 인력 등급 차단, 대상 불명 대기, 계약 근거 미확정, 기존 답변 재사용과 source/ID 연결을 유지했다. 목표 gold와 달라 보이는 legacy 판단은 동작을 고쳐 점수를 맞추지 않고 진단 대상으로 남겼다.

## 4. 검증 결과와 재현

- 초기 관련 테스트 223개 통과; 보완 후 최종 **358 passed, 1 warning** (기존 LangChain deprecation 경고). 실패 0건.
- 최종 eval 데이터셋/Runner 관련 73개 포함. 기존 Clarifier, Run Supervisor, Supervisor runtime/P0, A3 agent/orchestration/activity/graded rates, doc-review 회귀를 함께 실행했다.
- dev 20건 isolated Smoke **20/20 실행 성공**, 부분 Replay **20/20 실행 성공**. 이는 요청 품질의 100% 정확도를 뜻하지 않는다. 사람 검수 전이므로 정식 품질 점수를 만들지 않았다.
- factory·A1/A2/tool 차단, 실제 adapter의 가짜 HTTP 연결, 독립 역할 라우팅, 재시도별 비용 정산, 동시 예약/프로세스 재시작 후 미확인 예약 유지, tier/usage 초과 중단, stale workbook 보호 및 설정 복원을 테스트했다.
- app/, schema/, .env.example에 이번 검토로 인한 diff 없음. 운영 모델 변경·서버 교체·배포·유료 호출 없음.

```bash
/opt/anaconda3/bin/python -m eval.clarifier.dataset
/opt/anaconda3/bin/python -m pytest tests/test_clarifier_eval_dataset.py tests/test_clarifier_eval_runner.py tests/test_clarifier.py tests/test_run_supervisor.py tests/test_supervisor_runtime.py tests/test_supervisor_p0.py tests/test_agent3_activity_effort.py tests/test_agent3_agent.py tests/test_agent3_orchestration.py tests/test_agent3_graded_rates.py tests/test_doc_review_eval.py -q
/opt/anaconda3/bin/python -m eval.clarifier.run --mode offline-smoke --out /tmp/clarifier-smoke-new.json
/opt/anaconda3/bin/python -m eval.clarifier.run --mode offline-replay --out /tmp/clarifier-replay-new.json
/opt/anaconda3/bin/python -m eval.clarifier.pilot
```

기존 결과를 덮어쓰지 않으므로 재실행 시 새로운 출력 경로를 사용한다. 원본 role fixture가 바뀌면 source drift로 실패하므로 검수 없이 해시만 갱신하지 않는다.

## 5. 초기 Baseline pilot 5건 — 실행 제안, 미실행

기존 5건 구성을 유지한다. 1개 구조(현행), Luna 1개 조합, 사례별 독립 1회다. A1/A2는 고정 결과만 사용하고 유료 대상은 A3·Supervisor·legacy Writer·검색 계획이다. 신규 Gate, 상류 모델 비교, 추가 effort, LLM judge, 임의 반복은 제외한다.

| 사례 | 목적 | 오프라인 관찰한 A3 / Supervisor / 검색 / Writer 응답 수 |
|---|---|---|
| CL-DEV-CR02 | 파일 수 모름·계약 근거 부족·legacy 보류 | 0 / 4 / 1 / 1 |
| CL-DEV-003 | 명확한 필터 확인, 불필요한 산정 생략 | 0 / 1 / 1 / 1 |
| CL-DEV-009 | 대상 불명 필수 확인 | 0 / 0 / 2 / 2 |
| CL-DEV-012 | 허용된 기존 진행 사실·계약 근거의 구분 | 0 / 3 / 1 / 1 |
| CL-DEV-014 | A3 호출 및 공식 등급 미확정 차단 | 1 / 1 / 1 / 1 |

위 22개 응답 경로는 대본 실행 관측치다. 실제 모델의 질문 해소/재시도/다음 행동에 따라 호출 수는 달라진다. 현재 5건에서 정상 공수 산정 모델 표본이 충분하다고 주장하지 않는다. 일반 산정 연결은 dev 002/004의 오프라인 경로로 별도 검증했으며 실제 A3 모델 비교는 dev 확장 단계에서 수행한다.

### 비용 산정

[OpenAI 공식 요금표](https://developers.openai.com/api/docs/pricing)와 [Luna 모델 문서](https://developers.openai.com/api/docs/models/gpt-6-luna)를 2026-12-16에 확인했다. 프로젝트 모델 접근권한·현재 배포 모델/이미지는 API나 운영 환경에서 검증하지 않았다.

| 항목 | 제안/상태 |
|---|---|
| 일반 예상 단가 | Luna Standard 입력 $0.10 / 출력 $0.50 per 1M tokens; 캐시 할인 미반영 |
| 토큰 가정 | 사례당 역할 합산 입력 48,000 / 출력 6,500; 실측값 아님 |
| 환율·결제 여유 | 1 USD = 1,500원 가정, 세금·수수료·환율 여유 15%; 실제 청구 조건은 실행 전 재확인 |
| 5건 예상 API 비용 | 60.38원(세전) / 69.43원(15% 여유 포함) |
| 보수적인 ledger 차감 예상 | 159.56원: 입력 $0.25 / 출력 $1.00의 높은 예약 단가로 동일 usage를 과대 계상 |
| pilot 지출 상한 | **5,000원** — 전체 50,000원 안의 별도 단계 상한; 아직 승인/지출한 금액이 아님 |
| 실제 사용 / 예약 | **0원 / 0원**, 실제 유료 시도 0회 |

최대 비용은 단순 평균 토큰에 배수를 곱하지 않는다. Luna 공개 컨텍스트 한도 1,050,000을 입력 상계로 사용하고, 긴 입력/캐시 쓰기까지 대비한 보수 단가 입력 $0.25·출력 $1.00, 환율 1,500원·여유 15%로 매 HTTP 시도 전에 예약한다. A3 출력은 기존 요구 최소 12,000, 나머지는 4,096 토큰으로 제한한다. Standard(default) 요청과 실제 응답 tier를 확인한다. 기본값 auto는 프로젝트 설정을 따를 수 있으므로 그대로 사용하지 않는다([Responses API](https://developers.openai.com/api/reference/python/resources/responses/methods/create)).

사례별 구조화 호출 상한 A3 6 / Supervisor 8 / 검색 8 / Writer 8, 내부 스키마 재시도 최대 2시도까지 포함하면 5건 전체 **HTTP 최대 300시도**다. 가장 비싼 한 시도 예약은 473.5125원이다. 극단적인 모든 입력/출력 상한을 그대로 합치면 약 138,781.49원이므로 그 전체를 실행하도록 허용하지 않는다. **공유 ledger의 pilot 5,000원/전체 50,000원에 다음 시도 예약을 더할 수 없으면 호출 전에 중단**한다. 5건을 다 끝내지 못하더라도 자동 증액·재실행하지 않는다. 이 상한은 확인한 공급자 한도·요금 및 승인한 환율/결제 여유를 전제로 한다.

`execute_injected`도 초기 단계 5,000원·300시도·역할별 출력 cap·보수 단가를 초과하는 계획을 거부한다. 실제 Replay CLI의 네트워크는 계속 막혀 있으며 유료 Replay 연결은 활성화하지 않았다. 모델 접근권한, 실제 배포와 비교할 prompt/설정, 입력 fixture 검수, 동일 shared ledger와 실행 범위를 확인하고 별도 유료 실행 지시를 받기 전에는 호출하지 않는다. 실제 금액을 모르는 usage는 예약을 해제하지 않고 중단한다.

## 산출물과 남은 범위

상위 작업공간 `outputs/clarifier-eval-stage2-20261216/`에 다음을 저장했다.

- `pytest-final.txt`: 최종 358개 테스트 결과
- `dev20-smoke.json`, `dev20-partial-replay.json`: 실제 실행 trace·상태·입력/도구/소스/스키마 해시
- `pilot5-plan.json`: 사례·역할·토큰/시도 cap·예상/최대 비용·미승인 상태
- `budget-ledger.sqlite3`: 실제 평가 비용·예약·시도 모두 0인 공유 ledger
- `verification-summary.json`: 건수·차단 경계·소스 보존 검증 요약

기존 소스 Baseline archive는 1단계 보존본을 유지한다. 이번 결과는 고정 상류 조건의 오프라인 검증이며 실제 모델 품질 Baseline이 아니다. 독립 gold 검수, 새 답변으로 상류 입력이 바뀌는 continuation, 동적 계산 응답이 없는 금액 확정, 문서 생성/최종 승인 E2E는 이번 결과에 포함하지 않는다. **Blind는 아직 생성하지 않았으며 초기 Baseline 검증 이후 진행한다.**

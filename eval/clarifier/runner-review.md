# Runner·지표 검토 — 1단계 결과

2026-12-16. 이번 구현은 데이터 생성·로딩·검증·검수 양식까지다. 아래 유료 Runner, scorer, budget ledger는 **다음 단계 구현안**이며 아직 구현/실행하지 않았다. Clarifier, Agent 3, Supervisor, 운영 모델·설정은 변경하지 않았다.

## 평가 범위 변경 (v0.3, 2026-12-16)

Agent 1 수정 예정에 따라 Agent 1/2의 실제 모델 호출, 독립 모델 비교, 품질·안정성 평가를 모두 제외한다. 하류 평가에는 검수된 typed A1/A2 결과 fixture만 사용하고 모든 셀과 반복에서 동일 해시를 유지한다. Supervisor가 해당 단계 실행을 요청하더라도 고정 adapter를 사용하고 실제 A1/A2 LLM 호출은 fail-closed로 금지한다. fixture 부족 시 오프라인으로 보완하거나 해당 모드를 보류한다. 원본 소스의 일반 회귀 테스트는 유지한다. 상세 실행 범위는 [v0.3 모델 평가 계획](../../docs/orchestration/clarifier-model-evaluation-plan.md)을 따른다. 기존 데이터 manifest에 두 계획 문서의 원본 해시가 포함되어 있으므로 변경된 계획에 대한 source drift는 정상적으로 탐지되어야 한다. Runner 구현 단계에서 기존 검수 기록·데이터·출처 버전을 보존한 뒤 명시적 재검수 및 새 manifest 버전으로 갱신한다. 단순 해시 덮어쓰기·데이터 재생성 금지.

## 재사용 결정

| 기존 자산 | 재사용 | 보완 필요 |
|---|---|---|
| `eval/doc_review/dataset.py` | JSONL loader를 이번 단계에서 직접 사용; load/materialize 패턴 유지 | Clarifier 별 입력 투영·출처 해시·family·검수 검증 추가 완료 |
| `eval/doc_review/run_agent.py` | 다음 단계에서 사례 선택, raw trace/usage/elapsed 저장 구조 재사용 | 현재는 `.env` 모델을 바로 생성하므로 그대로 호출하지 않음. 명시 모델/역할 client, gold-free snapshot, budget wrapper 필요 |
| `eval/doc_review/score.py` | required/forbidden/extra-for-review 대응 방식을 채택 | 문서 ID·조항 exact match는 질문 의미 대응에 부적합. 사람 의미 매핑과 block/event 채점 추가 |
| `eval/run_eval.py` | 기존 A2 label accuracy, 근거 hit, quote pass 및 검색 회귀 활용 | import 시 settings/tools 로딩. 새 dataset 모듈에서는 import하지 않음. A1/A2 신규 평가 adapter는 이번 범위 제외 |
| `eval/dataset/{chain,contract_tests}` | 기존 원문·상류 fixture 참조·실패 구별 재사용 | gold는 검수 전; 실제 모델 결과/정식 정답으로 표시 금지 |
| `tests/test_clarifier.py` | StubLlm, 고정 검색, history·unknown·fallback·merge 회귀 재사용 | 현행 동작 보호용. 새로운 목표 정책 라벨과 혼동 금지 |
| `tests/conftest.py` | fixture agent/검색·외부 연동 차단 환경 재사용 | 새 평가 CLI는 테스트 fixture가 없으므로 네트워크 기본 금지와 명시 실행 모드 필요 |

## Baseline을 먼저 확보하는 순서

1. 이번 단계: 현행 commit과 실행 가능한 tracked 소스 archive, prompt/schema/requirements 해시, 작업트리 diff, 결정적 회귀 결과 보존. **실제 배포 이미지·모델 결과는 별도 미확인**으로 둔다.
2. 사용자 데이터셋 검토 및 독립 사람 라벨 검수. 부족한 의미 대응/ASK fixture 확인. 현재 draft 결과를 보고 정책을 튜닝하는 것은 dev 진단으로만 표시한다.
3. 다음 단계: 운영 코드 변경 없이 평가용 Runner·usage/budget wrapper·scorer 구현. 검수된 A1/A2 fixture와 후속 역할의 현행 client로 결정적 재생에서 기존 후속 호출 순서·상태/질문 ID가 같은지 확인한다. A1/A2 외부 호출 0건을 검증한다. 원본 commit/archive를 기존 셀 실행 소스로 고정한다.
4. 유료 호출 **전** 모델 접근·공식 단가·effort/출력 cap·환율/세금/수수료 확인, 사례·역할·호출 상한·예상/최대 비용 보고 및 실행 범위 확인. 첫 pilot 후보는 CR02/003/009/012/014의 5 dev 사례이며 확정 전 실행하지 않는다. 실패/retry/도구 후속 호출도 전체 예상에 포함한다.
5. 현행 소스·실제 현행 모델 설정으로 pilot/token baseline을 먼저 수집하고 검토한다. usage로 전체 50,000원 계획을 재산정한 뒤 다음 dev 확장/모델 비교 단계로 넘어간다. 새로운 Gate는 이 단계에 존재하지 않는다.

소스 archive만으로 유료 모델 품질 Baseline을 확보했다고 보고하지 않는다. 현재 기본 설정과 제안 모델명도 동일하다고 가정하지 않는다. 실제 provider/model·출력 한도·effort 명시 여부는 실행 trace로 확인한다. 배포 run CR-02의 원본 gap/slot/model trace는 미확보 상태다.

## Runner 계약 제안

- 모드 `isolated/role/continuation/replay`, 기본 `validate-only`. 실행할 case ID/role/model/구조/repeat를 명시하고 blind 접근은 별도 관리한다.
- 입력은 `materialize(case)`의 사본과 검수된 상류 fixture만 사용한다. 정답은 scorer/검수 exporter만 읽는다. 도구는 고정 스냅샷 재생; 외부 Jira/GitHub/메일 쓰기 금지.
- 원시 출력과 최종 표시 질문, 질문 ID/semantic ID/item/owner, action, 가정/근거, 차단 event의 대상·단계, 부분 결과·상태 전이, 이어진 답변/재개, 오류를 보존한다. 의미 대응이 불명확한 새 질문은 오답 확정 대신 검수 큐로 보낸다.
- manifest 키: case/family, role, 구조 commit+diff/hash, provider/model/effort, prompt/schema hash, 실제 정규화 입력/state/tool snapshot hash, 호출 목적/repeat ID, 실행 시간. 다른 입력끼리 안정성을 비교하지 않는다.
- 호출 단위 usage는 input/cached/output/reasoning, retry/fallback, latency와 raw trace를 저장한다. cached는 input의 부분집합, reasoning은 billed output의 부분집합인지 확인하고 이중 합산하지 않는다. 미지원 필드는 N/A.
- legacy writer의 ask/resolved를 신규 Gate 6 action 성능으로 표기하지 않는다. legacy는 최종 질문/차단/해소 결과를 gold와 비교한다. 향후 Gate action이 실제 출력될 때만 action 지표 적용한다.
- 부분 통합 replay는 고정 A1/A2 + 실제 A3/Supervisor/Clarifier 호출 범위다. 상류 gold fixture를 신규 A1/A2 결과나 전체 인입 E2E로 보고하지 않는다.

## 지표 구현 우선순위

모든 비율은 `n/N`과 N/A 이유를 함께 저장한다. 실행 실패도 전체 사례 완료율 분모에 남긴다. 모델 출력 순서/버전을 가린 사람 매핑을 사용하며 문자열 exact match만으로 의미 정답을 정하지 않는다.

| 지표 | 구현/검수 규칙 |
|---|---|
| necessity precision / strict precision | 가치 있는 essential+optional 질문 / 전체 표시 질문, strict는 essential만. 새 미등록 질문은 검수 대기 |
| essential recall | 현재 미해결 essential 중 올바른 항목·사실·답변 주체에 질문한 수 / 미해결 essential 수. 검증된 RESOLVE만 분모 제외 |
| answerability / redundancy | 답변 주체가 알고/결정 가능한지 검수. 서로 다른 ID의 의미 중복과 모름 후 불필요 반복 포함; 같은 ID 재렌더링 제외 |
| false blocking / missed protection | case와 실제 blocking 질문 분모 분리. block 대상과 시점이 gold보다 과도하거나 필수 보호를 놓쳤는지 event별 검수 |
| action accuracy / macro-F1 | 허용 집합 일치율 우선. 단일 정답/canonical 합의 부분집합만 macro-F1. 기존 구조 Gate 점수는 N/A |
| question resolution | 사전 sufficient=true 답변 중 실제 gap 해소와 올바른 단계 재개. unknown/불충분은 별도 continuation 건수 |
| 질문 수 / 무질문 성공 / coverage | 0개 사례 포함 평균·중앙값·p90; gold상 분석 가능한 항목 분모 보존. 보류를 완료로 숨기지 않음 |
| 비용 / 지연 / 실패 | 실제 호출·과금 토큰·재시도 포함 사례 총비용, p50/p95와 표본 수. 소표본 유의성 주장 금지 |
| 반복 안정성 | 동일 입력 독립 실행의 질문/행동/차단 일치율·집합 Jaccard. 양쪽 공집합은 별도 성공 건수; cache replay 제외 |
| A3 공수 안정성 | 전체/직군별 abs(x1-x2) MD와 200×abs(x1-x2)/(abs(x1)+abs(x2)). 모두 0이면 0+zero-pair 수; 미산정은 0 대체 금지 |

유효한 반복 쌍이 없으면 N/A. 안정성용 추가 유료 호출/LLM judge는 만들지 않는다. 공수 정확도 지표는 추가하지 않는다. A1 의미 매핑/F1, A2 분류/근거·안정성 지표는 이번 평가 범위에서 제외한다. 필수 질문 6개, 선택 질문 1개인 소규모 dev셋으로 모델을 확정하지 않는다.

## 비용 관리

현재 평가 유료 호출 **0회**, 사용액 **0원**, 예약 **0원**, 전체 상한 **50,000원**이다. 이 작업에서 외부 평가 API를 호출하지 않았다.

후속 v0.3 계획의 36,554원은 A1/A2 유료 호출 없이 고정 fixture를 재생하는 조건의 **세전 추정**이며 실제 단가·토큰 실측 전 견적이다. 10% 세금 예시는 약 40,209원으로 여유 약 9,791원이다. 단가와 모델 접근이 미검증이므로 지금 실행 가능한 금액으로 승인/예약하지 않는다.

Runner는 호출 전 `확정 사용액 + 진행 중 예약액 + 해당 호출 최대액 ≤ 승인된 단계 예산 ≤ 잔여 총예산`을 원자적으로 확인해야 한다. 실제 직렬 실행을 우선하고 retry/fallback마다 새 예약한다. 입력 상한과 provider output cap으로 최대 과금을 계산하고 provider 재시도를 계측한다. 사용량 미수신/모델 접근 실패/요금 미확인 시 새 호출을 중단하고 불명 예약을 해제하지 않는다. 환율·세금·수수료까지 총액에 반영한다. 공급자 dashboard 알림은 하드캡으로 간주하지 않는다.

이 제어가 구현·검증되고 실행 범위/예상 비용 보고를 마친 후 pilot을 진행한다. 이번 단계에서는 운영 비용 설정을 변경하지 않았다. 데이터셋 확인 → Runner 구현/오프라인 검증 확인 → pilot 범위·비용 확인 → 현행 Baseline 결과 확인 순서로 단계별 진행한다.

## 2026-12-16 검토·오프라인 실행 완료

위 초기 검토안과 2단계 중간 상태의 후속 결과는 [2단계 검증 보고서](../../docs/orchestration/clarifier-eval-stage2-report.md)를 기준으로 한다. 관련 pytest 358개, dev 20건 Smoke와 부분 Replay 20건이 통과했다. 역할별 typed fixture와 실제 런타임 재생을 추가하고 scorer 분모·중복·해소/재개 검수, 모델별 주입 및 예산 경계를 보완했다. 문서 생성·승인 전 경계까지 검증했으며 전체 E2E나 실제 모델 품질 측정은 아니다.

Pilot 5건은 예상 API 비용 약 60.38원(세전)/69.43원(15% 여유), 별도 단계 상한 5,000원을 제안한다. 실행 범위·단가·토큰/시도 cap·미승인 상태는 `python -m eval.clarifier.pilot`과 보고서를 따른다. 실제 평가 호출/사용액/예약은 모두 0이다. 유료 Replay는 활성화하지 않았으며 Blind도 아직 생성하지 않았다.

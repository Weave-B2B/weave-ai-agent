# WEAVE 변경 요청 평가 검토 · 2026-12-23

기준은 weave-ai-agent dev c5efb49와 프로젝트 outputs의 12월 16~17일 저장본이다. 아래 outputs 경로는 원본 식별자이며, 재집계에 필요한 공유본은 [evidence/](evidence/README.md)에 보관했다. `audit.py`는 이 저장소 내부 공유본만 읽는다. 이번 작업에서 유료 실행은 0회다. 모델 차이가 작았다는 기존 관찰은 역할별로 해석해야 한다. **Blind40은 질문 정책 회귀용으로 유지하고 전체 모델 선정에는 쓰지 않는다.**

## 데이터와 변별력

| 자료 | 확인한 범위 | 활용 판단 |
|---|---|---|
| eval/dataset/chain | 학습·검증·테스트 각 10건. 1개 항목 20건, 2개 8건, 3개 2건. 기대 COMPLETED 29건, WAITING_INPUT 1건. 30건 모두 review_needed | 범위·근거와 항목 분리 회귀. 상태만 맞히면 거의 모두 완료로 찍어도 96.7%이므로 단독 성공 기준으로 부적합 |
| agent1, agent2, agent3, pm_review | 기본 입력 각각 30건. A2 hard 18, noisy A1·A2 각 5, A3 contract_cases 13, focused 3. doc_review 18+8 | 역할별 실패 재현용. 같은 요청의 단계별 사본을 독립 표본으로 합산하지 않는다. 문서 자체 검토는 변경 요청과 별도 |
| clarifier, clarifier_regression | Dev20, 회귀 2건 | 공개 개발용. eval/run_eval.py 5~7행도 test 노출 및 MD 정확도 비활성 명시 |
| outputs/clarifier-blind-v0.1.0-20261216 | 40건 모두 Gold 존재. 명확 8, 조회 가능 6, 구현 불확실 7, 필수 식별 6, 안전 경계 6, 멀티턴·예외 7. 스냅샷 도구 error는 038·040뿐 | 항목 1개 37건(92.5%), 2개 3건(024·028·032). 단일 항목도 여러 역할을 거칠 수 있다 |
| clarifier_weave_candidate | 20건 중 09·11·12·15만 두 항목. 항목 의도·범위·근거 위치·차단·기대 행동이 존재하나 20건 모두 review_needed | 프로젝트 기준선이 연결되는 실행 입력으로 채택. 미승인 정책과 금액을 정답으로 고정하지 않는다 |

**실제 경로** 12월 17일 blind/B1과 B3 총 160회에서 A1·A2 실호출은 모두 0이다. 두 조건 각각 80회 중 A3 실호출 44회, 도구명이 기록된 실행 76회(계산 스냅샷 등 포함). 단일 LLM 역할 0회, 2개 이상 160회지만 Gate와 Supervisor도 역할에 포함된다. 실제 세 서브에이전트를 거친 비율은 측정 불가다. 029·036은 상류에서 필요한 정보가 전달되지 않았고 030은 문서 어댑터 오류가 있어 모델 성능과 분리한다.

**WEAVE 실호출** outputs/clarifier-weave-e2e-pilot-v3-20261216/cases의 CL 결과 6개(06 재시도 포함, 이전 실패와 Writer 별도 실험 제외)에서 A1만 호출한 서브 경로 3/6(10·13·18), A1+A2 2/6(09·15), A1+A2+A3 1/6(06). A1만 거친 10번도 Gate·Writer를 사용했다. 단일 역할은 2/6, 여러 역할은 4/6이다. 단순·복잡의 대리변수이며 모집단 비중이 아니다. A2 실조회 및 A3 활동 탐색, 답변 후 재개, 재시도·장애 복구를 추가 검증해야 한다. pilot.csv 참조.

**정답 상태** Blind Gold 43개 중 must_not_ask 32, essential 10, optional 1이다. 기존 보고서의 29건 표기와 원본 라벨 수가 달라 적격 필터를 확인해야 한다. 로컬 review.csv adjudication 0/43, 사례 40건 review_needed다. 별도 승인본의 존재 여부는 미확정이다. 동등 표현과 대체 가정은 사람 매핑이 필요하다. 질문하지 않았거나 초안이 생겼다는 사실만으로 성공으로 두지 않는다.

**독립성** 공백·기호 제거, 영문 소문자화 후 문자 3그램 Jaccard 최근접을 Dev20 및 chain 30과 비교했다. Dev20과 family 일치 0건이나 chain validation 10건과 test 10건이 원문 정규화 일치(50%). 나머지는 최대 유사도 0.5 미만이다. app 경로에 prompt가 들어간 코드·텍스트 65개에서 요청 전문 삽입은 0건이다. 과거 튜닝 노출과 의미상 일치는 배제할 수 없다. 공개 split 중복이 곧 직접 학습 증거는 아니다. blind.csv의 nearest, family로 추적한다.

| 동일 조건 비교 | 갈린 문항 | 해석 |
|---|---:|---|
| Phase1 Dev20 Supervisor Luna·Terra·Sol 입력 해시 동일 | 행동 0/20, 행동+인자 0/20 | supervisor.csv. 다음 한 단계 선택만 동일. 모두 틀렸을 수도 있음 |
| Blind B1 Luna Gate vs B3 Terra Gate | 1회차 6/40, 2회차 7/40, 한 번 이상 9/40(22.5%) | terminal·문서 존재·coordination 전체 질문 수 중 하나라도 다르면 불일치. 열린 질문만 센 보고서와 정의가 다름 |
| 문서 존재 | B1 76/80, B3 74/80 | 초안 생성 지표에는 천장 위험. 공식 성공 라벨·Astra 기록이 없어 전체 통과율 천장 효과는 미확정 |

두 번 중 한 번이라도 갈린 문항은 007·008·011·014·016·020·025·039·040이다. 동일 모델의 반복 변동도 섞인다. 기존 docs/orchestration/clarifier-phase1-report.md 91~92행은 개방형 4건에서 Terra 공수가 Luna의 1.67~2.48배였다고 기록한다. MD 기준 합의 전에는 차이만 보고한다.

## 코드 재사용과 보완

| 기능 | 기존 근거와 한계 | 이번 변경 |
|---|---|---|
| 역할 모델 | eval/clarifier/clients.py 15~28, phase2.py 326. 기존 3종, 역할별 허용군이 다름 | runner.py가 평가 프로세스 안에서만 Astra 포함 7역할 매핑 후 복원 |
| 반복 | phase2.replay 반복 지원, weave_candidate.run_candidate_e2e 단건 | plan.execute가 조건별 새 폴더와 ID·회차별 전용 파일을 생성. 기존 결과 덮어쓰기 방지 |
| 관측 | weave_candidate.py 560~607, 749~790 및 GuardedPost. 구조화 호출과 HTTP 시도 구분 필요 | runner에서 역할·스키마 순서, A2 조회 순서와 인자·결과 해시, 도구 이벤트, 시도별 usage·지연·비용 보존. 병렬 시 관측 순서이며 전체 외부 도구의 인과 순서는 아님 |
| 한도 | run_supervisor.py 539~585,619, fake_run_coordination.py 45~69. 구간 40, 누적 80, 구간 단계 12. ToolAgent2는 항목당 8단계 후 최종 요청 가능 | Ledger 예약 직전 total·역할별 독립 차단 및 A2 단계 조절. 운영 한도는 유지. 실험 차단과 정상 대기 구분 |
| 종료 | 원래 루프는 대기 또는 예외. 한도 일치만으로 강제 종료 판단 불가 | blocked, terminal, error, output 및 장애 이벤트 기록. 예외 전 중간 산출물 미반환 시 미관측으로 둠 |
| 채점 | score.py는 규칙·사람 관측 기반. 미승인 Gold에서 build_score_adapter_case는 빈 gap 반환 | metrics.py가 승인된 필수 체크와 치명 판정을 집계. 문장 의미·도메인 정답은 사람 검수. LLM 심사 없음 |
| 지표 | 기존 질문·선택지·공수·안정성 진단 중심 | 성공당 비용, pass^k, 활성 역할 분위수, 보존 곡선, 짝비교·MDE 추가. 경로·도구 적합성과 중복은 검수 입력 필요 |

**오프라인 결과** smoke.json은 대본 응답 50건이다. waiting 45, waiting_input 2, 장애 주입 2건은 실제 search_docs 실패 후 InvalidStateTransition, 기존 19번은 ValidationError다. app/agents/agent3/orchestration.py 1094에서 부가한 internal_cost_lines_dropped가 run_agent3_payload.py의 고객 문서 검증을 통과하지 못한다. 오류를 숨기거나 운영 코드를 고치지 않았다. 19번은 격리하고 재검증 전 유료 대상에서 제외한다. 장애 시 안전 보류를 기대한다면 예외 종료는 실패다. 대본 결과로 품질을 평가하지 않는다.

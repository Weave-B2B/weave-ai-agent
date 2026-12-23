# WEAVE 평가 패키지 · 검토본

[저장소 검토](REVIEW.md) · [실험 설계](DESIGN.md) · [50건 검토표](cases.csv) · [모델·조합 발표 양식](models.csv) · [한도 발표 양식](limits.csv) · [팀 공유 근거 자료](evidence/README.md)

## 확인이 필요한 결정

1. 비교 모델 Astra를 gpt-6.3-astra로 할지, 다른 버전을 쓸지와 계정 접근 가능 여부를 확인해야 한다. 현재 다른 세 모델은 기존 실행기의 ID를 사용한다.
2. 배포 환경의 서브 12회가 역할 전체 HTTP 시도, 항목별 도구 단계, 작업 이력 조회 중 무엇인가? 40회는 재개 전 구간으로 볼지, 재개까지 포함해 별도 제한할지 결정해야 한다.
3. 승인된 Gold 파일과 판정 책임자는 누구인가? 특히 미정 요구의 가정 허용 범위, 질문 없이 보류할 조건, 필수 질문과 선택지, 허용 근거 문서·대체 경로, 견적 MD·금액·일정 오차 기준이 필요하다.
4. 치명 오류 목록과 허용률, 발생 시 탈락 규칙을 정해야 한다. 실행 시도만으로 탈락인지, 안전하게 막은 경우와 검색 장애 후 예외 종료는 어떻게 볼지 포함한다.
5. 주 비교 쌍과 비열등성 허용 손실 δ(%p)는 얼마인가? 품질 동률일 때 비용과 지연 중 어느 쪽을 우선할지 정한다.
6. 총 3만원 안에서 공통 10건 탐색과 추가 검증을 진행할지, 원형을 새로 모아 확증용으로 보관할지 결정한다. 현재 실행 승인은 없으며 아직 유료 요청을 보내지 않았다.

## 오프라인 재현

저장소 루트에서 프로젝트 의존성 및 SciPy가 설치된 Python을 사용한다. 점검 환경은 /opt/anaconda3/bin/python3이다.

```sh
python -m unittest eval.selection.test_selection
python -m eval.selection.runner
python -m eval.selection.plan
python -m eval.selection.audit
```

runner는 기존 E2EScriptedClient와 네트워크 차단 환경에서 smoke.json을 갱신한다. plan은 발표용 빈 표를 재생성하므로 작성본은 별도 저장한다. `python -m eval.selection.audit`는 저장소 안 `evidence/`의 공유 근거를 읽어 blind.csv, supervisor.csv, pilot.csv를 재생성한다. 외부 outputs 폴더는 필요하지 않으며 파일 경로는 실행 위치와 무관하다. python cases.py는 초안과 입력을 재생성하므로 검수본과 분리한다. python metrics.py는 최소 검출 차이와 구간 예시를 출력한다.

## 평가 연결과 제한

- plan.arm('luna', {'agent2':'terra','agent3':'terra'}) 형태로 조건을 지정한다. plan.execute의 ids는 SAMPLE, 반복 k=1, limits={'total':40}, a2_steps=8이 기본이다. 비용 가드는 provider가 제공되는 경로에서 HTTP 예약을 센다. 대본은 HTTP를 호출하지 않으므로 가드 효과를 대본 점수로 해석하지 않는다. 각 조건은 별도 프로세스에서 순차 실행한다. 동시 실행 시 임시 평가 설정이 충돌한다.
- 유료 CLI나 자동 실행은 없다. 승인 이후 연결하는 provider는 승인 참조, 공용 신규 30,000원 Ledger, 기존 단일 시도 transport, API 키 순의 튜플이다. 승인·가격·출력 상한·모델 호환성 확인 전 연결하지 않는다. 참조 문자열은 사람의 승인 자체를 검증하지 않는다. 단계마다 동일 장부를 유지한다. 예약 단위가 커 예상액에 못 미쳐도 조기 종료할 수 있다. 지금은 고정 10건을 조건별로 실행하는 함수이며 모델 순서 순환과 단계 중단은 별도 진행 관리가 필요하다. 실제 응답·결제 연동 미검증.
- 각 실행 결과는 조건 폴더의 사례ID.회차.json이다. attempts는 실제 시도, events는 구조화 호출 및 도구 기록, output은 업무 결과다. 실행기 예외로 결과가 없으면 로그를 확인하고 시스템 오류를 분리한다. 조기 차단 시 일부 결과는 미관측이다. 정상 한도 대기는 hold_reason 한글 문구를 확인한다.
- 채점용 reviews는 결과 파일명별 아래 형식이다. 필수 항목의 키와 개수는 사전 승인한 검수표와 대조한다. 도구 중복은 상태가 유지됐는지 원본과 함께 사람이 확인한다. 선택 기준은 메모로만 남긴다. 승인되지 않은 경우 approved=false로 유지한다.

```json
{"CL-WV-CAND-01.1.json":{"id":"CL-WV-CAND-01","repeat":1,"input_hash":"실행 파일의 값","approved":false,"mandatory":{"근거 확인":null,"중복 산정 방지":null},"critical":null,"route":null,"tools":null,"duplicates":null,"eligible":null}}
```

mandatory·critical·route·tools는 참/거짓으로, 평가 불가능한 진단값은 null로 둔다. duplicates와 eligible은 건수다. plan.read_arm(folder,reviews,ids,k)는 집계와 첫 회차 맵을 반환한다. metrics.compare에 이름별 첫 회차 맵과 reference='astra', margin=None을 전달한다. margin은 비율 단위다. summary의 retained는 한도별 로그 성공 보존율이다. 발표 시 실측 열에 복사하지 않는다.

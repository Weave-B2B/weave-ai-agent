# WEAVE 모델·호출 한도 평가

역할별 모델과 호출 한도를 고르기 위한 평가 코드와 데이터다. 발표자료의 모델 선정 장표를 바꾸는 데 쓴다. 결과는 [팀 공유 문서](../../docs/orchestration/model-and-limit-selection-20261226.md)에 있다.

## 먼저 볼 문서

1. [DESIGN.md](DESIGN.md): 데이터 구분, 역할별 평가, 한도, 비용, 실행 순서
2. [supervisor_review.md](supervisor_review.md): Supervisor 상태 12건과 정답 초안. 검토할 문서
3. [REVIEW.md](REVIEW.md): 기존 평가를 검토한 결과와 이번에 고친 문제

## 유료 실행 전에 정할 것

1. 정답 초안 승인: Supervisor 12건, Agent 1~3 각 10건, Gate 12건, 질문 작성 10건은 완료([answers.json](answers.json)). 남은 것은 50건 기준표([cases.csv](cases.csv))
2. 치명 오류: 네 가지로 정했고 탈락 없이 건수만 표시한다([review.py](review.py)의 C-04)
3. 비열등성 허용 손실. 정하지 않으면 차이와 구간만 보고한다
4. 품질이 비슷할 때 비용과 지연 중 무엇을 먼저 볼지
5. 운영 클러스터의 실제 모델 설정과 계정의 gpt-6.3-astra 사용 가능 여부

## 파일

| 파일 | 내용 |
|---|---|
| [runner.py](runner.py), [safety.py](safety.py) | 한 건 실행, 한도와 예산, 중단 이유와 중간 결과 보존 |
| [plan.py](plan.py) | 전체 흐름, 역할별, 탐색 실행 묶음과 최종 후보 고정 |
| [split.py](split.py), [split.csv](split.csv) | 개발용·최종 확인용·회귀 구분 |
| [states.py](states.py), [supervisor_states.json](supervisor_states.json) | Supervisor 상태 12건과 역할 분리 실행 |
| [roles.py](roles.py), [roles.csv](roles.csv) | 역할별 입력과 반복 횟수 |
| [answers.json](answers.json), [role_metrics.py](role_metrics.py) | 정답 초안과 역할별 채점 |
| [limit_report.py](limit_report.py) | 호출 한도 결과표. 과거 작업 조회 점수는 3차 검수표가 승인돼야 계산 |
| [probe.py](probe.py), [activity.json](activity.json) | Agent 3 탐색과 합성 진행 자료 |
| [limits.py](limits.py) | 어떤 한도를 실행할지 고르는 규칙 |
| [cost.py](cost.py), [cost.csv](cost.csv), [sizes.json](sizes.json) | 단계별 비용 추정 |
| [metrics.py](metrics.py) | 전체 흐름 지표, 짝비교, 신뢰구간 |
| [offline.py](offline.py) | 시험용 가짜 제공자 |
| [cases.csv](cases.csv), [inputs.jsonl](inputs.jsonl), [mail.json](mail.json) | 50건 기준표, 실행 입력, 긴 메일 |
| [smoke.json](smoke.json) | 대본 50건 실행 기록 |
| [review.py](review.py) | 정답 검수표(xlsx) 만들기와 읽기. 모델 출력은 넣지 않음 |
| [report.py](report.py) | 실행 결과를 발표용 표(records.csv, summary.csv)로 정리 |
| [models.csv](models.csv), [limits.csv](limits.csv) | 발표용 빈 양식 |
| [evidence/](evidence/README.md) | 12월 16~17일 실행의 공유 근거 |

## 오프라인 확인

저장소 루트에서 실행한다. 네트워크와 유료 호출은 없다. 준비물은 두 가지다.

- SciPy
- 금액 계산기: 현재 서비스인 `weave-msa`의 change-service 시험용 클래스를 컴파일하고, 그 실행 경로를 적은 파일을 `WEAVE_CALC_CLASSPATH_FILE`로 지정한다. 옛 `weave-backend` 계산기는 역할 5개만 받고 "잠정" 표시를 더 붙여 거절한다. 계산기가 없거나 옛것이면 관련 시험은 건너뛰고, 상태 생성과 유료 실행은 시작 전에 멈춘다. `weave-msa`의 `calculationFixtureClasspath` 작업은 Gradle 9.6에서 실패하므로, 12월 24일 실행에서는 사본에 같은 일을 하는 작업을 추가해 만들었다.

```sh
python -m unittest eval.selection.test_selection eval.selection.test_runner eval.selection.test_roles
python -m eval.selection.runner   # smoke.json
python -m eval.selection.states   # supervisor_states.json
python -m eval.selection.tables   # supervisor_review.md, roles.csv
python -m eval.selection.cost     # sizes.json, cost.csv
python -m eval.selection.split    # split.csv
python -m eval.selection.audit    # 과거 실행 재집계
```

`plan`은 models.csv와 limits.csv를 빈 양식으로 다시 만들고, `tables`는 supervisor_review.md를 덮어쓴다. 검토 내용을 적은 뒤에는 다시 실행하지 않는다.

## 유료 실행 방식

코드가 바뀌면 저장된 결과를 다시 쓰지 않으므로, 첫 유료 실행 전에 브랜치를 최신 dev에 맞추고 평가가 끝날 때까지 운영 코드를 고정한다.

실제 제공자를 만드는 코드와 명령은 일부러 넣지 않았다. 승인 뒤 (승인 번호, 장부, 전송 객체, API 키)를 묶어 `plan.execute`, `execute_role`, `execute_probe`에 넘긴다. 모든 단계가 장부 하나를 함께 쓰고, 단계를 시작할 때 `open_stage(이름, 금액, keep_krw=뒤 단계 몫)`을 부른다. 조건마다 새 폴더를 쓰고 한 번에 한 프로세스만 실행한다.

실행이 멈추면 폴더의 `arm.json`에 이유와 남은 사례가 적힌다. 시간 초과로 청구 여부를 모르는 금액은 쓴 것으로 계속 잡아 두며, 사용자가 승인해야 이어서 실행할 수 있다.

전체 흐름 채점에는 사람이 적은 판정이 필요하다. 결과 파일 이름별로 아래처럼 적고, 확정 전에는 `approved`를 `false`로 둔다.

```json
{"CL-WV-CAND-01.1.json":{"id":"CL-WV-CAND-01","repeat":1,"input_hash":"실행 파일의 값","approved":false,"mandatory":{"근거 확인":null},"critical":null,"route":null,"tools":null,"duplicates":null,"eligible":null}}
```

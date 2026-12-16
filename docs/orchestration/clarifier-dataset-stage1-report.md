# Clarifier 평가 1단계 결과 — 데이터셋·라벨 초안

2026-12-16. **dev 20건과 정보 단위 정답 초안 28개를 구성했다. 독립 사람 검수·blind 확보·실제 모델 Baseline은 남아 있다.** 이번 단계의 유료 평가 호출은 0회, 사용액은 0원이다. 사용자의 단계별 검토 요청에 따라 Runner 구현·모델 비교로 진행하지 않았다.

## 산출물

- [데이터셋·라벨링 기준 및 20건 검토 목록](../../eval/dataset/clarifier/README.md)
- [정답 초안](../../eval/dataset/clarifier/cases.jsonl), [입력 스냅샷](../../eval/dataset/clarifier/snapshots/inputs.jsonl), [출처·해시 manifest](../../eval/dataset/clarifier/manifest.json)
- [독립 검수 입력 양식](../../eval/dataset/clarifier/review.csv): PM/기획 및 AI/개발의 라벨·이유·검수자·합의 기록은 현재 빈칸
- [Runner·평가지표·예산 제어 검토](../../eval/clarifier/runner-review.md)
- 데이터 생성기, 기존 JSONL loader를 재사용한 입력 투영/무결성 검사, [신규 테스트](../../tests/test_clarifier_eval_dataset.py)

기존 chain 원문 7건, focused 계약 fixture 3건, Clarifier 테스트 패턴과 합성 Jira 데이터를 재사용했다. 원본 데이터/평가 코드/기존 테스트를 수정하지 않았다. 기존 상류 gold는 검수 전 fixture로 표시하고 실제 모델 출력으로 사용하지 않았다. 신규 의존성도 추가하지 않았다.

## 데이터·라벨 상태

| 항목 | 결과 |
|---|---|
| dev / family / gold 정보 단위 | 20 / 17 / 28 |
| 질문 금지 / 선택 / 필수 | 21 / 1 / 6개 정보 단위 |
| 주 유형 | 명확 3, 조회 3, 구현 불확실성 3, 필수 대상·의도 3, 안전 경계 3, multi-turn·예외 5 |
| 사람 검수 승인 | 0건 — 모든 라벨 `review_needed` |
| 독립 blind | 0/40건 — 기존 공개 test를 blind로 재분류하지 않음 |
| 공수 실측 정확도 | 비활성; 기존 숫자를 정답으로 승격하지 않음 |

CR-02는 계획에 기록된 원문과 목표 동작을 이용한 dev 사례다. 운영 당시 gap/모델 응답을 복구한 Baseline이 아니다. 동일 원문·표현 변형·multi-turn은 같은 family로 관리한다. 필수 대상과 공식 단가를 보호하고, 질문 금지와 최종 확정 보류를 별도 라벨로 표현했다.

현재 입력은 Clarifier 고정 gap 평가용 fixture다. 7건은 기존 chain의 typed A1/A2 입력·출력 참조를 함께 제공한다. 나머지 합성/테스트 파생 사례에는 전체 A1/A2/A3 실행용 context·기준선·공식 단가·WBS·Supervisor state를 모두 구성하지 않았다. 따라서 **20건 전체의 역할별 모델 비교나 통합 replay 실행 준비가 완료됐다고 볼 수 없다**. Runner 단계에서 평가 모드별 typed fixture와 입력 해시를 보완·검증해야 한다.

## Baseline 보존과 검증

현행 소스 commit: `d7e186054f6d74f28e4e5e54c445ef8eb5b5ce4b` (`dev`). 런타임 소스 diff는 비어 있다.

별도 로컬 보존 위치: 상위 작업공간의 `outputs/clarifier-eval-stage1-20261216/` (이 저장소/PR에는 archive를 포함하지 않음). 다른 환경에서는 위 commit으로 `git archive`를 실행해 tracked 소스를 복원할 수 있다.

- `baseline-d7e186054f6d.tar`: tracked 소스 archive, SHA-256 `d0ab98b7583014a7116fdbdf3542da93a7908dbfe13adf0d9fd1ce688c2cca4a`
- `baseline-manifest.json`: 소스 250개·prompt/스키마/requirements 해시, Python·주요 패키지 버전, 회귀 명령·결과, 미확인 런타임 항목, 비용 상태
- `runtime-source.diff`: 현행 런타임 변경 없음
- 두 원본 계획 문서 사본: 시작 시 untracked였던 파일을 별도 보존; 원본은 수정하지 않음

archive의 Clarifier와 requirements가 작업 소스와 byte 단위로 동일함을 확인했다. 배포 이미지, 유효한 운영 flag, 실제 provider/model/effort는 미확인이다. `.env`·키를 읽거나 복사하지 않았다. 소스/회귀 Baseline 보존과 실제 모델 품질 Baseline은 구별한다. 실제 모델 질문·usage·품질 점수는 아직 없다.

검증 환경: `/opt/anaconda3/bin/python` (Python 3.13.9). 기본 `python3`에는 pytest/pydantic이 없어 기존 설치 환경을 사용했다.

| 검증 | 결과 |
|---|---|
| 기존 Clarifier·Supervisor·A3 activity·doc-review 테스트 | 180 passed, 1 dependency deprecation warning |
| 신규 dataset 테스트 + 기존 doc-review 재사용 테스트 | 19 passed — 신규 14개 + 기존 5개 |
| 생성 재현 / 출처·데이터 해시 / 6개 유형 / family | 통과 |
| 기존 InfoGap 스키마 호환 / 원문 무변경 재사용 | 통과 |
| gold·예상 상태·미래 답변의 초기 모델 입력 제외 | 통과 |
| 검색 성공 후 빈 결과 vs 검색 실패 구별 | 통과 |
| 미검수·동일인 검수의 정식 채점 거부 | 통과 |
| 중복 ID·잘못된 action/항목·family 누수·가정 누락·스냅샷 변조 거부 | 통과 |
| 검수 입력이 있는 review.csv 재생성·덮어쓰기 거부 | 통과 |

기존 테스트 5개는 두 실행에 공통이므로 총 검증 사례를 중복 합산하지 않는다. 전체 194개 고유 테스트가 통과했다. 테스트는 fixture 기반 회귀·무결성 검증이며 모델의 분석 품질을 입증하지 않는다.

재현 명령:

```bash
/opt/anaconda3/bin/python -m eval.clarifier.dataset
/opt/anaconda3/bin/python -m pytest tests/test_clarifier_eval_dataset.py tests/test_doc_review_eval.py -q
```

## 이번 단계에서 확인할 사항과 다음 단계

우선 dev 라벨의 질문 필요성·차단 단계·답변 주체·허용 가정을 검토한다. 특히 005 기술 재현, 014 단가 보호, 018 혼합 항목의 부분 진행, 019 고객 권한 정책을 확인한다. 독립 PM/기획·AI/개발 검수 및 신규 blind 관리 담당도 필요하다. 동의되지 않은 라벨은 초안 상태를 유지한다.

다음 단계는 평가용 Runner·scorer·예산 제어 구현 및 오프라인 검증이다. 실제 분석 로직·운영 모델은 계속 고정한다. 그 결과 확인 후 유료 Baseline pilot의 모델·사례·역할·최대 호출량·예상/최대 비용을 별도로 보고한다. 전체 상한은 세금·환율·수수료·재시도 포함 50,000원이며, 현재 확정 사용액/예약액은 모두 0원이다. 계획서의 42,882원은 미검증 가정 추정치로 남겨두었다.

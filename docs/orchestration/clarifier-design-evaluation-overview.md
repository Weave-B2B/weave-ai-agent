# Clarifier·Supervisor 개선 설계와 평가 결과 공유

이 자료는 발표 장표와 팀 검토를 위한 **문서만의 공유본**이다. 기준 브랜치는 원격 dev `482112adf38c`(2026-12-16 확인)이며, 개선 구현은 다른 작업 공간에서 계속 검증 중이다. 이 문서 PR에 운영 코드·프롬프트·환경변수·평가 실행 코드·원시 데이터·예산 DB를 포함하지 않는다.

각 보고서의 결과·모델·예산·검증 범위는 **작성 당시의 소스 및 데이터 버전**에 해당한다. 과거 계획의 “미실행”, 초기 보고서의 “완료”, 후속 보고서의 “보류”를 한 시점의 상태로 합치지 않는다. 사람 독립 정답 검수는 미완료이며 아래 품질 수치는 잠정 진단이다.

## 1. 발표에서 전달할 핵심

1. **문제:** 기술적 추정·계약 판단을 사용자에게 떠넘기거나, 이미 확인한 정보를 되묻고 전체 분석을 멈추는 질문이 있었다. Slack 가져오기 방식처럼 고객이 실제로 정해야 하는 질문까지 없애는 것은 목표가 아니다.
2. **구조:** When to ask → What to ask → How to ask를 분리한다. 하위 에이전트는 부족 정보와 영향을 전달하고, Gate는 조사·가정·해소·보류·질문을 선택하며, Writer는 확정 ASK의 문장·선택지만 만든다.
3. **1차 결과:** 모델 상향만으로 불필요 질문·차단 문제가 해결되지 않았다. 구조 개선 효과와 모델 변경 효과를 분리할 필요가 있다.
4. **2차 결과:** 같은 Luna·같은 고정 입력의 Dev 비교에서 질문과 잘못된 차단이 줄었다. 다만 비용·지연이 늘었고, 고객 결정 사항을 가정으로 넘기는 실패 후보도 남았다.
5. **Writer 후속:** 선택지 0개 퇴행을 수정했다. 고정 ASK에서 업무 결정 후보와 예/아니요를 확인했으며, 자료가 없는 공식 등급은 임의 생성하지 않았다.
6. **검증의 경계:** 고정 A1/A2 이후 하류 평가다. 전체 서비스 품질·공수 정확도·최종 운영 모델 확정·Blind 통과를 뜻하지 않는다.

## 2. 제안 구조

```mermaid
flowchart LR
    A[하위 에이전트의 부족 정보·영향] --> B[Gate: 질문 필요성·우선순위]
    C[원문·기존 답변·계약·WBS·작업 근거] --> B
    B --> D[해소·조사·가정·제외·보류]
    B -->|확정 ASK| E[Writer: 쉬운 문장·답변 후보]
    E --> F[Validator: 의도·근거·선택지 검증]
    F --> G[질문창·답변 저장]
    G --> H[영향받는 단계만 재분석]
    H --> B
    S[Supervisor: 허용 행동·상태·반복 Guard] -. 조율 .-> B
    S -. 조율 .-> H
```

- Gate 행동은 `RESOLVE / INVESTIGATE / ASSUME / IGNORE / DEFER / ASK`다.
- 차단은 행동과 별도로 `none / item / final_review / run`을 판단한다. 독립 항목은 진행하고 금액·계약 등 미확정 결과는 최종 확정하지 않는다.
- 질문은 최대 4개이며 0개도 가능하다. 후보의 중요도·답변 가능성·조사 및 가정 가능성·결과 영향을 고려한다.
- Supervisor는 동일 상태 재호출을 억제하고, 산정 불가/공식 기준 미확정 상태를 정상 견적·협상 문서로 확정하지 않게 한다.

구현 코드가 이 PR에 포함되거나 dev에 적용됐다는 뜻은 아니다. 상세는 설계 문서와 평가 시점별 보고서를 따른다.

## 3. 동일 모델 구조 비교에서 확인한 값

출처: [Phase2 보고서 §18.2](clarifier-phase2-report.md#182-세-구조-비교-v7-luna-dev20-동일-조건). source-v7, Luna, effort=None, 동일 Dev20·고정 A1/A2, 구조별 1회다.

| 항목 | 기존 구조 | 정책 V2만 | Gate 포함 개선 구조 |
|---|---:|---:|---:|
| 열린 질문 수 | 20 | 18 | 6 |
| 필수 질문 의도 유지(잠정 gold 6개) | 5/6 | 6/6 | 6/6 |
| 불필요 질문(잠정 판정) | 15/20 | 12/18 | 0/6 |
| 잘못된 차단(잠정 판정) | 4 | 2 | 0 |
| 정상 실행 종료 | 20/20 | 19/20 | 20/20 |
| 문서 초안 생성 | 14/20 | 15/20 | 16/20 |
| 비용 | 88.78원 | 107.19원 | 139.37원 |
| 사례 지연 p50 | 15.3초 | 18.3초 | 20.9초 |

**질문 감소만으로 성공을 선언하지 않는다.** 독립 검수 전 수치이며, 최종 승인 완료율이 아니다. CL-DEV-006 문서 단계 오류, 정책 V2의 일정 계산 오류, Slack 전체 Replay의 가져오기 방식 ASSUME 등 실패도 보고서에 남아 있다. 다른 effort·소스·입력의 결과를 이 표에 합산하지 않는다.

## 4. Writer 선택지 보완과 모델 후보

[Writer 후속 보고서](clarifier-writer-choice-regression-report.md)는 기존 고정 ASK 6개 × 2모델 + 합성 보완 2개 × 2모델, 총 16회만 평가했다.

- 기존 Dev ASK 중 선택지 있는 질문: 두 모델 모두 기존 0/6 → 수정 후 1/6(비회원 결제 허용 확인의 예/아니요).
- 합성 보완: 두 모델 모두 메시지 선택/채널 자동 수집 2개 후보 및 합의서 존재 확인 예/아니요를 출력했다.
- 선택지가 적합하지 않은 5개 Dev ASK는 자유 입력을 유지했다. Gate가 그 질문을 물어야 했는지의 평가와 Writer의 표현 평가는 구분한다.
- 후속 비용은 장부 정산 **23.012020원**이다. 누적 정산·보존 예약·가용 금액은 해당 보고서 작성 시점 값이며, 과거 보고서 잔액과 합산하지 않는다.

[Phase2 §18.7](clarifier-phase2-report.md#187-모델-선택-근거)의 잠정 후보는 Agent3 Luna, Supervisor Luna, Gate Terra(대안 Sol), Writer Luna다. **확정 모델 조합이 아니며**, 위의 동일 모델 구조 비교는 이 혼합 조합의 성능 측정이 아니다. Agent1/2는 실제 호출·모델 변경 평가에서 제외했고 Search는 Luna 고정이다.

## 5. 포함 문서와 읽는 순서

| 문서 | 내용 / 장표 활용 |
|---|---|
| [공유 개요](clarifier-design-evaluation-overview.md) | 발표 흐름, 핵심 구조, 같은 모델 비교 수치, 한계와 자료 안내 |
| [개선 설계](clarifier-improvement-plan.md) | When/What/How, Gate 6행동, 차단 수준, 질문 가치·UX, 반복 억제, 수용 기준 |
| [역할별 모델 평가 계획](clarifier-model-evaluation-plan.md) | A1/A2 제외, 역할별 모델·고정 입력, Dev/Blind 분리, 예산과 비교 원칙 |
| [Runner·오프라인 초기 검증](clarifier-eval-stage2-report.md) | Runner/Scorer/Budget Guard, 역할 fixture, 오프라인 Dev20·부분 Replay20의 검증 범위 |
| [Baseline Pilot 5건](clarifier-baseline-pilot-report.md) | 초기 Baseline 실측, 호출·토큰·비용, 오류 복구와 예산 장부 보존 |
| [Phase1 결과](clarifier-phase1-report.md) | 기존 구조의 역할별 모델 비교·Baseline, 모델 상향의 한계 |
| [Phase2 오프라인 검증](clarifier-phase2-offline-report.md) | 구조 개선 후 결정적 회귀 R01~R12와 BE/FE 연결 확인의 초기 범위 |
| [Phase2 결과](clarifier-phase2-report.md) | v5~v7 이력, 동일 모델 세 구조 비교, Supervisor·Gate 역할, 실패 사례·모델 후보·비용/지연 |
| [Phase2 미완료·검수 사항](clarifier-phase2-handoff.md) | 모델 미확정, Blind 전 조건, Slack 정책 등 사람 판단이 필요한 사항 |
| [Writer 선택지 후속](clarifier-writer-choice-regression-report.md) | 선택지 퇴행 원인·수정, 16회 모델 검증, AI→BE→FE·답변 저장 자동 검증 |
| [외부 기술문서 검색 설계](external-tech-doc-search-design.md) | 공식 문서 조회의 책임·허용 범위·근거 경계. **설계만이며 미구현** |

원격 dev에 이미 있는 [선행 작업 활동 계획](clarifier-work-activity-plan.md), [오케스트레이션 설계](orchestration-design.md), [Supervisor 계약](run-supervisor-integration-contract.md), [데이터셋 1단계](clarifier-dataset-stage1-report.md)도 함께 참고한다. 변경하지 않은 문서는 이번 diff에 넣지 않는다.

## 6. PR과 배포의 관계

원격 dev의 `.github/workflows/ci-cd.yml`은 `docs/**` 또는 Markdown 파일만 바뀌면 `code=false`로 판정한다. PR 및 dev merge의 경로 검사·시크릿 검사는 실행되지만 이미지 job은 건너뛰어 빌드·기동·ECR 푸시가 실행되지 않는다. 브랜치·커밋 규칙 검사는 별도로 실행된다.

이 PR은 workflow·Docker·인프라·환경설정을 바꾸지 않는다. 다만 `workflow_dispatch` 수동 실행은 항상 code=true이므로 Docs-only 자동 경로 필터와 다르다. CI 정책이 나중에 바뀌면 재확인한다. 이 설명은 설정 정적 검토이며, PR 생성·병합·배포를 실행해 확인한 기록은 아니다.

## 7. 발표 시 반드시 붙일 한계

- Dev·Blind의 사람 독립 정답 검수 미완료, 정식 품질 인증 아님.
- Blind40 최종 비교 및 최종 모델 조합 확정은 이 자료의 완료 결과에 포함하지 않음.
- Agent3 모델 간 MD 차이를 공수 정확도나 동일 모델 반복 안정성으로 해석하지 않음.
- A1/A2 고정 결과 이후 부분 통합 평가이며 전체 운영 E2E와 구별함.
- Writer 후속은 화면 테스트를 생략했고, Docker·실제 격리 BE·FE 서버 렌더링 자동 테스트로 확인함. 앞선 Phase2 화면 검증 이력과 섞지 않음.
- 원시 응답·도구 Snapshot·Blind 데이터·예산 DB·로컬 파일은 별도 보관. 이 PR에는 보고서·설계 Markdown만 포함함.

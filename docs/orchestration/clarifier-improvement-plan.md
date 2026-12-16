# Clarifier 고도화 및 개선 전·후 평가 계획

> 공유 범위: 설계·평가 기록만 포함한 Docs-only 자료입니다. 구현·프롬프트·환경변수·평가 실행 코드는 이 PR에 포함하지 않습니다. 수치·상태는 각 평가 시점 기준이며, 발표용 읽기 순서와 최신 후속 결과는 [공유 개요](clarifier-design-evaluation-overview.md)를 참고하세요.

- 작성일: 2026-12-16 (KST)
- 상태: v0.1 / 구현 전 설계안
- 대상: Weave AI Agent의 요청 분석·계약 범위 판단·영향 산정 통합 흐름
- 목표: 질문 문장 개선이 아닌 **질문 필요성 판단(When to ask) → 확인할 정보 선정(What to ask) → 질문 작성(How to ask)**의 고도화
- 선행 문서: [Clarifier 구조 전환 및 작업 활동 조회](clarifier-work-activity-plan.md), [통합 요청 분석](integrated-request-analysis-plan.md), [오케스트레이션 설계](orchestration-design.md), [평가·검수 기준](../../eval/dataset/EVALUATION.md), [실행 이벤트 추적](../observability-event-log.md)
- 범위: 계획 및 평가 설계. 이 문서 작성 시점에는 구현·평가 실행·배포를 하지 않았다. 제안된 지표 목표와 데이터 수량은 평가 착수 전 검수한다.

## 1. 배경과 문제 정의

### 1.1 재현 사례 CR-02

요청 원문(2026-12-16 접수):

> 안녕하세요. Jira 공용 조회처럼 GitHub도 관리자 연동으로 공유하고 PR 생성도 할 수 있게 추가해 주세요.
>
> 2026년 12월 18일까지 가능한지, 기존 계약 범위에 포함되는지와 추가 공수·비용·일정 영향을 알려 주세요.
>
> 외부로 전송하지 않는 테스트 요청입니다.

관찰된 화면: 분석 결과 항목 5건, 담당자 검토 대기. 필수 질문으로 “이번 PR에서 수정할 파일은 대략 몇 개인가요?”가 표시되며, 선택지는 1~3개 / 4~10개 / 11개 이상 / 기타 직접 입력이다. 이전 답변은 '모름'이고, “요청에 맞춰 수정할 파일은 1~3개로 보고 산정합니다”라는 참고 가정이 동시에 표시된다.

판단: 신규 기능의 사전 견적이지 기존 PR의 수정 범위 확정 작업이 아니다. 수정 파일 수는 기술적 분석/추정의 결과이자 제한적인 규모 대리지표일 뿐, PM의 필수 입력값이 아니다. 구현 계획이 미확정이면 합리적 시나리오와 근거를 표시하고 예비 산정을 진행해야 한다. 실제 변경 파일 수를 임의로 확정하지 않는다. “모름”에 대해 동일 질문을 반복하거나 전체 요청을 멈추지 않는다.

이 사례는 개선 동기를 제공하는 **개발용 회귀 사례**이며 독립 blind 평가에 포함하지 않는다. 화면은 실제 관찰 사실이지만 해당 배포 run의 원본 gap_id, slot, 모델 응답은 아직 확보하지 못했다. 아래 코드 경로는 확인된 구조적 원인이지 CR-02의 확정 실행 경로가 아니다.

### 1.2 현재 코드에서 확인한 구조

| 파일/함수 | 관찰 사실 | 개선 필요성 |
|---|---|---|
| `app/orchestration/clarifier.py::MergedGap.blocking, must_ask` | 병합 시 하위 gap의 blocking 및 보호 slot을 상속 | 하위 에이전트의 잘못된 필수 판단이 전파됨 |
| `clarifier.py::_DraftQuestion, WRITER_SYSTEM, reconcile` | 작성 모델 action은 ask/resolved이며 기존 질문 대상 보존, 불확실하면 ask 지시. 규칙에 의한 가정/중복 제거도 이미 존재 | 독립적인 필요성 판단 및 불필요 gap 폐기, 가정·범위·기술 검토 분기 부족 |
| `clarifier.py::_plan_searches, _candidates, _write` | 문서/Jira/GitHub 후보 조회와 근거 검증, 기존 답변·가정을 활용. 작성 입력은 항목 텍스트와 gap 중심 | 선택지 검색과 사실 해소를 구분하고 원문·목적·결과 민감도를 제공해야 함 |
| `app/agents/agent3/effort_questions.py::effort_questions` | 동일 slot의 low/base/high 공수 편차를 합산하고 threshold 통과 시 blocking=True 질문 생성 | 수치 민감도만으로 질문의 답변 가능성과 필수 여부를 결정함 |
| `app/agents/gaps.py::required_estimation_slot` | Agent 3의 effort_condition_ / rate_grade_ prefix를 필수 산정 slot으로 분류 | 공수 조건과 실제 필수 단가 정보를 구분할 정책 필요 |
| `app/orchestration/run_supervisor.py::as_draft, _clarify, _step` | 초안 모드에서 일반 질문은 비차단으로 전환하지만 보호 slot과 대상 식별 질문은 유지. 차단 상태는 run 단위 대기에 영향 | 초안 산정과 확정 검토의 차단 조건을 명시적으로 분리 |
| `app/agents/agent3/draft.py::EffortCondition` | slot/question/target(pm 또는 client) 중심 | 정보 유형·답변 주체·해결 가능성·시나리오 차이의 구조화 필요 |
| `app/agents/agent3/prompts/a3-wbs-v4.txt, a3-impact-v0.5.txt` | 이미 가정 기반 산정, 비개발자가 답할 질문, 추정 결과를 되묻지 않기 지시 | 프롬프트 보강만으로는 downstream 강제 승격을 해결할 수 없음 |

현재 수치 기준: delta = high_quarters - low_quarters, 1 quarter = 0.25 MD. delta ≥ 8 또는 delta ≥ 4이고 2×delta ≥ expected_quarters일 때 질문 생성. 이는 2 MD 이상 차이 또는 1 MD 이상이면서 기준 공수의 50% 이상인 경우다. 해당 기준은 민감도 신호로 유지 가능하나 곧바로 필수 질문으로 연결하지 않는다.

인프라 레포의 dev 설정 및 로컬 compose에 SUPERVISOR_CLARIFIER_ENABLED=true가 존재한다. 실제 실행 중인 이미지·환경·프롬프트 버전은 평가 시작 시 별도 확인한다.

## 2. 설계 원칙 및 범위

- 질문은 정보 부족의 기본 처리 방식이 아니다. 먼저 기존 답변, 원문, 계약 문서, 업무 자료로 해결 가능한지 검토하고, 남은 불확실성 중 사람의 답변으로 실제 결과를 개선할 수 있는 경우만 질문한다.
- 사전 견적과 계약 확정, 착수 승인, 청구 승인은 구분한다. 예비 결과는 가정과 미확정 범위를 명시한다. 계약 근거 부족을 사실 확정으로 바꾸지 않는다.
- 기술적 구현 추정(수정 파일 수, API 수, 구현 시간)은 AI/기술 담당자의 책임이다. 사용자의 비즈니스 의도, 권한 범위, 확정 일정, 적용 정책 등과 구분한다.
- 기존 사용자/팀 권한, 계약 증거 검증, 대상 식별 보호, 단가 계산 검증, PM 승인, 상태 버전 및 stale 처리의 안전 경계를 유지한다.
- Jira/GitHub는 허용된 프로젝트의 읽기 전용 진행 자료(이슈, PR, 커밋, 변경 파일 경로)만 사용한다. 코드 본문 읽기나 외부 서비스 쓰기 권한을 이번 작업에서 추가하지 않는다. 진행 자료는 계약 범위 근거가 아니다.
- 질문은 요청 버전별 최대 4개라는 기존 상한을 유지하되 목표 수량이 아니다. 0개가 최적일 수 있으며 중요한 질문을 숨겨 수치를 맞추지 않는다.
- 외부 서비스의 공개 설계에서 참고할 원리는 질문 비용과 오판 위험 비교, 조사 우선, 필수 입력값 확인, 질문 필요성/작성 분리다. 아래 구조는 Weave에 대한 설계 제안이며 외부 제품의 비공개 내부 구조를 재현한 것은 아니다.

참고 공개 자료(구현 시 해당 문서 최신 내용 및 적용 범위를 재확인):
- OpenAI Model Spec: https://model-spec.openai.com/
- Anthropic Agentic coding best practices: https://www.anthropic.com/research/claude-code-best-practices
- GitHub Copilot Plan Mode: https://docs.github.com/en/copilot/how-tos/copilot-in-your-ide/use-copilot-agents/use-plan-mode
- Microsoft Copilot Studio Generative orchestration: https://learn.microsoft.com/en-us/microsoft-copilot-studio/faqs-generative-orchestration

## 3. 목표 아키텍처

```mermaid
flowchart TD
  A[Agent 1/2/3: InfoGap 및 불확실성 보고] --> B[유효성 검사 / 의미 중복 병합 / 이전 답변 확인]
  B --> C[Context + Evidence Retrieval]
  C --> D[Clarification Gate: 중요도·답변 가능성·조사·가정 가능성]
  D -->|RESOLVE| E[검증된 사실·근거 전달]
  D -->|INVESTIGATE| F[권한 내 추가 조회]
  F --> C
  D -->|ASSUME| G[가정 또는 조건부 범위 산정]
  D -->|IGNORE| H[관련 없는 gap 제거]
  D -->|DEFER| I[해당 항목·확정 단계 보류]
  D -->|ASK| J[기존 Question Writer]
  J --> K[질문 검증·필수 여부 정책 / 우선순위]
  E --> L[통합 결과 및 근거·가정·미해결 기록]
  G --> L
  H --> L
  I --> L
  K --> L
  L --> M[PM 답변·검토 후 관련 단계만 재실행]
```

INVESTIGATE는 동일 요청/기준선/slot에 대해 제한된 재조회(기존 추가 검색 1회 정책을 기본으로 적용) 후 다시 판정한다. 새로운 검증 근거가 없다면 ASSUME / DEFER / ASK 중 적절한 상태로 마무리하며 무한 반복하지 않는다. 조사 실패나 모델 실패는 업무상 사실 부재와 구별한다.

### 3.1 판단 행동과 단계별 차단

| action | 조건 | 결과 |
|---|---|---|
| RESOLVE | 원문/확인 답변/권한 있는 조회 결과가 필요한 사실을 직접 지지 | 검증 근거와 값 저장, 질문 없이 전달. 가정과 확정 사실을 구분 |
| INVESTIGATE | 도구로 답을 확인할 수 있고 아직 충분히 조회하지 않음 | 추가 검색 후 재판정, 질문 생성 전 해결 시도 |
| ASSUME | 명시된 가정 또는 범위로 안전하고 유의미한 예비 분석 가능 | 가정·low/base/high·영향 및 재검토 조건 표시. 필요시 선택 확인 |
| IGNORE | 무관하거나 결과를 유의미하게 바꾸지 않음 | 질문 미생성, 감사 로그에 이유 |
| DEFER | 현재 자료/권한/답변 주체로 해결 불가 또는 일부 단계 확정 불가 | 관련 항목의 미확정·담당자·필요 정보 기록, 독립 항목 진행 |
| ASK | 사람이 답할 수 있고 결과를 유의미하게 바꾸며 기존 증거·합리적 대안으로 대체하기 어려움 | 적합한 답변 주체에게 질문. 아래 기준으로 차단 수준 결정 |

ASK의 필수 여부는 별도 정책 필드로 관리한다(제안: block_level=none/item/final_review/run). 초안에서는 선택 확인과 가정 기반 산정을 허용하고, 최종 확정에 필요한 미해결 항목만 final_review 수준으로 막는다. run 단위 차단은 안전한 독립 분석 자체가 불가능한 경우로 제한한다. 현재 저장 계약이 전역 blocking만 지원하는 경우 item 차단은 별도 상태/계약 변경 없이 완료로 위장하지 않는다. P0에서는 기존 blocking 호환값과 미확정 항목 표시를 적용하고, 세분화는 백엔드·FE 통합 검증 후 적용한다.

다음은 안전 경계로 보호한다.
- 대상 식별이 불가능하여 해당 항목을 분석할 수 없는 경우: 해당 항목 제외/보류 또는 실제 대상 확인. 독립 항목은 분석.
- 계약 판정의 결정적인 근거가 없거나 충돌하는 경우: unclear 상태 유지. 관련 계약 확정은 금지.
- 적용할 공식 단가/등급/정책이 없고 유효한 대안도 없는 경우: 영향을 받는 금액 확정 금지. 가능한 작업·공수 초안은 제공.
- 변경 계약/착수/발송/청구는 기존 권한·승인 게이트 유지.
- 실패 fallback은 기존 필수 안전 조건을 보존하고, 미검증 추정을 사실로 확정하지 않는다. 일반 기술 불확실성을 자동 필수 질문으로 승격시키지 않는다.

### 3.2 정보 유형별 정책

| gap 유형 | 예 | 우선 행동 |
|---|---|---|
| request_identity | '그 화면 수정'의 대상 미확인 | 검색 후 ASK/DEFER |
| business_intent | PR 생성에 코드 수정 자동화도 포함하는지 | ASSUME 또는 ASK |
| existing_system_state | 기존 인증 모듈 및 연동 상태 | INVESTIGATE |
| implementation_detail | 수정 파일 수, API 개수, 구현 방식 | INVESTIGATE / ASSUME / DEFER |
| estimate_uncertainty | 구현 복잡도, 유사 실적 없음 | ASSUME(범위 산정), 필요시 기술 검토 |
| contract_evidence | 승인된 계약 조항·변경합의 여부 | INVESTIGATE / DEFER / ASK |
| pricing_policy | 유효한 직군 등급 또는 단가 누락 | RESOLVE / ASK / DEFER |
| schedule_constraint | 확정 기한인지, 가용 인력·선행 작업 | RESOLVE / INVESTIGATE / ASK |
| irrelevant_detail | 사전 산정에 영향 없는 문구/색상 | IGNORE / ASSUME |

기술 담당자가 실제로 알고 있는 시스템 사실은 별도의 기술 확인으로 남길 수 있다. PM에게 개발 결과를 추측하라고 묻는 것과 다르다. 고객만 정할 수 있는 범위/정책은 client 대상임을 표시하되 자동 발송하지 않는다.

### 3.3 Gate 입출력 계약 (제안)

기존 InfoGap/Question/PMQuestion은 호환을 위해 유지하고, 별도 ClarificationDecision 내부 스키마를 도입하는 방안을 우선 검토한다. 새 필드의 실제 API 노출은 BE/FE 계약 검증 후 결정한다.

입력:
- run/case/request revision, 요청 원문 및 thread 문맥, intent/analysis 목적(pre_approval_quote 등), 전체 항목 ID와 조건·기한
- gap ID, stage, slot, 관련 항목, 후보 질문, 하위 blocking 제안, 정보 유형, 가정
- 이전 답변(질문·항목·slot·disposition·출처), 저장된 가정, 현재 범위 판단·근거
- 허용된 문서·업무 자료, 검색 결과 및 실패 여부, 자료 버전/해시
- Agent 3의 low/base/high와 차이를 발생시키는 실제 작업, 단가·일정 의존성, 현재 결과에서 가능한 부분
- 가능한 답변 주체(사람/도구/AI 분석)와 질문 예산

출력 예시(스키마 제안, 실제 측정값 아님):

```json
{
  "gap_id": "example-gap",
  "action": "ASSUME",
  "gap_type": "implementation_detail",
  "answer_owner": "agent",
  "materiality": "medium",
  "answerability": "low",
  "retrievability": "partial",
  "assumption_feasible": true,
  "block_level": "none",
  "reason": "신규 작업의 수정 파일 수는 사전 확정값이 아니며 PM이 답하기 어렵다.",
  "assumption": "기존 연동 구조의 재사용 가능성을 조사하고 변경 규모별 공수 범위로 제시한다.",
  "evidence_refs": [],
  "question_candidate": null,
  "affected_outputs": ["effort"]
}
```

reason/evidence_refs는 실제 관찰 가능한 근거로 검증한다. 모델은 정책을 제안하되 서버가 안전 경계·권한·증거·상태 일치 여부를 검증해 최종 행동을 결정한다. 하위 blocking은 참고 신호이며 확정 명령이 아니다. 단, 서버에서 검증한 보호 조건은 모델이 무효화할 수 없다. slot prefix, 질문 텍스트 또는 LLM의 자신감만으로 필수 여부를 결정하지 않는다.

### 3.4 질문 가치 및 작성

질문 가치 = P(유효한 답변을 얻을 가능성) × 답변으로 줄이는 의사결정 손실 - 질문/지연 비용.

초기에는 실제 확률을 산출하는 대신 ordinal rubric(high/medium/low)과 근거를 사용한다. 이는 엄밀한 통계적 Information Gain 측정값이 아닌 정책 설계용 대리 지표다.

1. 이미 주어진 사실을 제거한다. '모름'은 confirmed fact가 아니다.
2. 자료에서 찾을 수 있으면 먼저 조회하고 해당 사실을 직접 지지하는 근거를 확인한다.
3. 답변으로 바뀌는 결과(계약 범위·공수·가격·일정·실행 가능성)를 특정한다.
4. 답변자가 알거나 결정할 수 있는지 판단한다. 결과 자체(몇 MD, 수정 파일 수)를 되묻지 않는다.
5. 안전한 가정/시나리오로 진행할 수 있는지 평가하고 초안/최종 차단을 구분한다.
6. 남은 후보를 영향도·답변 가능성·해소 가치순으로 정렬한다. 한 질문은 하나의 사실을 묻고 선택지는 서로 겹치지 않게 구성한다.
7. 이전 동일 질문/답변을 재사용하며, 새로운 사실이 있을 때만 재질문한다. 모름 답변 후 가정 가능하면 진행, 진짜 필수라면 보류하고 해결 주체/이유를 명시한다.

### 3.5 CR-02 기대 동작

| 후보 | 기대 처리 |
|---|---|
| 수정 파일 수 | ASK 금지(해당 요청의 사전 견적 문맥). 조사 가능 범위 내 기술 분석 또는 가정/공수 범위 |
| GitHub 관리자 공용 연동 여부 | RESOLVE: 원문 |
| PR 생성 필요 여부 | RESOLVE: 원문 |
| Jira 연동 구조 재사용 여부 | INVESTIGATE: 문서/작업 기록; 직접 증거가 없으면 시나리오로 처리 |
| 계약 포함 여부 | Agent 2 판단, 관련 기준선 필요; 답 자체를 PM에게 돌려 묻지 않음 |
| 12월 18일까지 가능 여부 | Agent 3 분석, 기한은 원문에서 확보; 일정/인력 정보 없으면 조건부 또는 미산정 |
| PR 생성 범위(기존 브랜치 PR vs 브랜치 생성 vs 코드 수정·커밋 자동화) | 원문·기준선·이전 답변에 없다면 선택 확인 후보. 기본 PR 생성만 가정하고 확장 기능 제외로 예비 산정 가능 |
| PR 생성 권한 대상 | 권한 정책 조사 후 필요시 선택 확인 또는 가정 |

기본 예시 질문: “GitHub PR 생성 기능은 어디까지 지원하면 되나요?” 선택지: 기존 브랜치에서 PR 생성 / 신규 브랜치 생성 및 PR 생성 / 코드 변경·커밋까지 자동화. 이 선택지는 아직 합의된 요구사항이 아니라 후보 범위다. 분석을 무조건 멈추지 않는다. 외부 쓰기는 하지 않는다.

## 4. 구현 단계와 변경 범위

| 단계 | 작업 및 대상 | 완료 조건 |
|---|---|---|
| P0-A (코드 변경 전) | 현재 소스/런타임 식별, 기존 테스트 실행, baseline 평가셋 및 runner 구성, CR-02 원본 trace 가능한 범위 수집 | 기존 버전 원시 결과·메트릭·환경 manifest 저장 및 검수 |
| P0-B | `app/orchestration/clarifier.py` 또는 신규 `clarification_gate.py`: decision schema, context builder, action 정책, 질문 writer와 분리 | 동일 고정 gap으로 6개 action 분기 재현; 증거 검증 |
| P0-C | `agent3/effort_questions.py`, `agents/gaps.py`, `run_supervisor.py`: 민감도/필수 여부 분리, 보호 조건 구체화, 모름/가정 처리 | 기술적 추정 질문 차단 제거, 안전 경계 회귀 없음 |
| P1-A | `agent3/draft.py`, `agent3/prompts/a3-wbs-v4.txt`, `a3-impact-v0.5.txt`: condition을 정보 부족/시나리오 근거 중심으로 개선, 신규 prompt version 검토 | 불필요 후보 자체 감소, 버전별 독립 실험 가능 |
| P1-B | `clarifier.py` 검색 및 이력 검증, `run_coordination.py` 상태/가정 전달, 필요한 BE/FE 계약 확인 | 저장/복원/답변/재산정/승인 무효화 일치, 독립 항목 결과 보존 |
| P1-C | 기존 event log에 결정 근거·출처·차단 단계·상태 변화·비용 기록 추가 | 평가 결과 및 운영 오류 추적 가능, 원문·비밀정보 보호 |
| P2 | 고정 입력 A/B, end-to-end 평가 및 회귀 검증, 결과 보고서 | 제5~8절 완료 기준 만족 또는 미달 사유 명시 |

기능 플래그는 기존 SUPERVISOR_CLARIFIER_ENABLED와 구분하여 신규 Gate 전용 설정(가칭 SUPERVISOR_CLARIFICATION_GATE_ENABLED)을 검토한다. 초기 기본값 false로 기존 흐름 보존; 실제 A/B는 동일한 모델/검색 조건에서 Gate만 바꾼 실험과 전체 개선 실험으로 구분한다. 자동 공수 조건 처리 등 Gate 외 코드 변경은 flag 또는 immutable 이전 버전으로 분리 가능해야 한다. 이름과 기본값은 구현 전 확정한다.

기존 코드 재사용: gap 수집/병합, history, 근거 후보 조회 및 선택지 검증, 질문 ID/답변 저장, 재분석/stale 처리, 계산기, event log. 기존 Question Writer의 책임은 ASK 대상으로 확정된 후보의 문장·선택지 작성으로 제한한다. 스키마나 API가 변경되면 schema/runtime-manifest.json 및 BE/FE 소비자·이력 호환성을 확인한다.

비범위: 검증 없는 운영 모델 일괄 교체, 전체 멀티 에이전트 재설계, 코드 읽기 권한 확대, 외부 PR/메일 생성, 공수 추정 모델 전면 재학습, 계약/청구 승인 완화. 모델 상향 및 역할별 모델 비교 실험은 제5.1.1절에 포함한다.

## 5. 평가 설계: 개선 전·후 비교

### 5.1 실험 단위와 baseline 보존

**구현 시작 전에 baseline을 고정하는 것이 필수 선행 조건이다.** 현재 사례 한 건만으로 전체 성능이나 개선폭을 수치화하지 않는다.

| 실험 | 비교 목적 | 입력 통제 |
|---|---|---|
| E1: Clarifier isolated A/B | 동일한 InfoGap에서 질문 판단 정책만 비교 | 고정 Agent 1/2/3 결과, 동일 원문·이력·도구 스냅샷·모델. A=기존 Clarifier, B=Gate 적용 |
| E2: Integrated A/B | 실제 후보 생성부터 최종 질문·결과까지 개선폭 비교 | 동일 요청·기준선·단가·WBS·업무자료·모델, 각각 변경 전/후 전체 파이프라인 |
| E3: Multi-turn | 답변/모름/나중에 답변/중복 입력 시 재질문 및 상태 품질 검증 | 사전에 정한 답변 fixture와 동일 답변 정책, 질문 semantic ID로 매핑 |
| E4: Regression | 안전한 차단·승인·계산·저장 계약 보호 | Fake LLM 및 고정 도구 기반 결정적 테스트 |

A=변경 전 소스의 commit SHA와 작업트리 diff/hash(미커밋 코드가 있으면 보존), prompt hashes, 환경 flag, provider/model, temperature/seed(지원할 때만), tool snapshot, dataset hash, 실행 시각, token usage를 manifest에 남긴다. 이미지/worker 실제 버전도 기록한다. B도 같은 항목을 저장한다. 대화 상태/캐시는 실행별 초기화한다. 실서비스 최신 Jira/GitHub 변경이 비교 결과에 섞이지 않도록 읽기 자료는 허용된 고정 fixture/snapshot으로 재생한다. 운영 정보와 모델 원문은 비식별 처리 및 접근 통제한다.

모델의 비결정성을 고려해 실제 LLM E1/E2는 사례별 3회 독립 반복을 제안한다(비용 한도 때문에 1회만 수행하면 한계를 보고). 반복 결과를 독립 사례 수처럼 부풀리지 않는다. 비용과 시간은 별도 보고한다. 각 실험에서는 이전 버전/개선 버전이 섞인 실행을 방지한다. fixture 통과는 품질 성능 측정의 대체가 아니다.

### 5.1.1 모델 상향과 구조 개선 효과 분리 (2026-12-16 추가)

> **후속 평가 범위 확정(2026-12-16):** 총 평가 비용 상한 50,000원, 1차 기존 구조 모델 비교 및 2차 구조 개선 전후 비교까지만 진행한다. 역할별 모델 후보, 표본·반복·예산 배분 및 모델 주입 순서는 [Clarifier 역할별 모델 비교 및 예산 실행 계획](clarifier-model-evaluation-plan.md)을 우선 적용한다. 아래의 기존 2×2/반복 횟수/Sol 추가 조건은 일반 설계 참고이며 이번 평가에서는 후속 문서가 대체한다. 최종 운영 E2E 및 배포는 이번 유료 평가 범위 밖이다. 후속 v0.3 확정: Agent 1 수정 예정으로 Agent 1/2는 이번 모델 비교·품질·안정성 평가 및 실제 LLM 호출에서 제외한다. dev와 blind의 A1/A2 결과는 검수된 동일 typed fixture로 고정한다(모든 모델·구조·반복에 동일 해시; 미확보 시 실행 보류, LLM fallback 금지). 평가 대상은 Agent 3·Question Writer(Luna/Terra), Supervisor·Clarification Gate(Luna/Terra/Sol)이다. 평가 대상의 동일 입력 반복 안정성은 기존 호출 결과를 재사용하고, Agent 3 신규 공수 지표는 전체·직군별 공수 편차만 채택한다. 추가 실측 정확도·전문가 공수 비교·조건 변형 실험은 제외한다. Dev 20건/Blind 40건 유지, 초기 baseline pilot 후 blind 구축·검수·동결. 예상 API 비용 36,554원(세금 전 가정), 총 상한 50,000원. 상세 수량·비용·비교 키는 후속 문서를 따른다. 부분 통합 replay는 고정 A1/A2 이후의 하류 평가이며 전체 서비스 E2E나 A1/A2 개선 효과로 해석하지 않는다.

**Terra를 첫 번째 상향 후보로 평가하고, Sol은 추가 성능이 필요할 때 검증한다.** Clarifier는 정보의 중요도·답변 가능성·대체 해결 수단을 판단하는 작업이므로 최상위 모델이 반드시 필요하다고 가정하지 않는다. 상위 모델의 효과와 구조 개선 효과는 별개이며 실제 Weave 평가 결과로 판단한다.

공식 모델 카탈로그(2026-12-16 확인):
- `gpt-6-luna`: 현재 dev 인프라 설정. 효율적인 대량·집중 작업 모델, baseline.
- `gpt-6.1-terra`: 비용 효율적인 추론 모델 후보. 실용적 상향 효과를 먼저 측정.
- `gpt-6.2-sol`: 복잡한 에이전트 작업을 위한 추가 비교 후보. Terra가 목표 성능에 미달하거나 추가 성능의 비용 효율을 확인할 필요가 있을 때 실험.
- 출처: https://developers.openai.com/api/docs/models , https://developers.openai.com/api/docs/guides/reasoning , https://developers.openai.com/api/docs/pricing
- 모델 ID, 프로젝트 API 접근권한, 실제 지원 reasoning effort, 구조화 출력 및 도구 호출 호환성, 가격은 실행 전에 재확인한다. 모델별 성능 우열과 비용 절감은 실측 전 확정하지 않는다.

#### 1) 현재 코드 확인 및 비교 설정

`app/orchestration/services.py::build_run_supervisor_services`는 `build_llm(settings)`의 동일 인스턴스를 Supervisor와 draft LLM에 전달하고, `run_supervisor.py::_clarify`는 `Clarifier(self.llm, ...)`를 사용한다. `app/core/config.py`에는 공통 LLM_MODEL이 있고 현재 별도의 Clarifier/Supervisor/Agent 3 모델 설정은 없다(메일 분류는 별도 설정 존재). 실제 실행 경로별 의존성은 구현 시 다시 확인한다. 공통 LLM_MODEL만 변경하면 여러 단계가 동시에 바뀔 수 있어 Clarifier 자체의 효과로 해석할 수 없다.

`app/llm/openai_responses.py`의 현재 요청 body에는 명시적인 reasoning.effort가 없다. 기본 설정으로 실행한 Luna를 실제 현 상태 baseline으로 먼저 저장한다. 모델별 기본 추론 설정이 다를 수 있으므로, 통제 실험에서는 공통 지원 effort를 명시하고 같은 값을 유지한다(예: medium, 지원 확인 후 결정). 기존 기본값을 사용하는 실험과 별도 effort를 통제한 실험은 구분한다. 필요하면 Luna의 effort 상향만으로도 개선되는지 dev에서 추가 실험한다. 모델 ID만 바꾸고 서로 다른 추론 설정을 동일 조건이라고 보고하지 않는다.

단계별 주입은 우선 평가 runner 수준에서 구현하며, 운영 변경이 필요하면 별도 선택 설정을 검토한다(가칭 CLARIFIER_LLM_MODEL, SUPERVISOR_LLM_MODEL, AGENT3_LLM_MODEL; 미설정 시 공통 설정 상속). Gate/Writer 분리 모델 주입은 후속 선택지다. 실제 호출에 사용한 model ID, role, effort, prompt hash, output token cap, retry, schema validation 결과를 manifest/trace로 검증한다. 모델별 output cap 또는 timeout 차이가 필요하면 공정 비교의 제한 및 실패 원인으로 보고한다.

#### 2) 2×2 요인 실험: Luna vs Terra

동일 사례·동일 도구 스냅샷·동일 평가자 조건에서 실시한다. 아래 A~D는 모델 요인 실험의 셀 ID이며 제5.1절의 일반 A/B와 구분하여 결과에 별도 experiment_id를 붙인다.

| 셀 | 구조 | 비교 대상 LLM | 목적 |
|---|---|---|---|
| M-A | 기존 | Luna | 현 구조에서의 통제 baseline |
| M-B | 기존 | Terra | 모델만 상향한 효과 |
| M-C | 개선 | Luna | 같은 모델에서 구조만 개선한 효과 |
| M-D | 개선 | Terra | 모델·구조 복합 개선 |

- M-B − M-A: 기존 구조에서 모델 효과.
- M-C − M-A: Luna에서 구조 효과.
- M-D − M-C: 개선 구조에서 모델 효과.
- M-D − M-B: Terra에서 구조 효과.
- M-D − M-A: 전체 개선 효과.
- (M-D − M-C) − (M-B − M-A): 상호작용. 높을수록 좋은 지표 기준으로 해석하고 차단율/비용은 방향을 명시한다.

실험 순서:
1. 코드 변경 전 현행 Luna baseline 보존 및 기존 구조 Luna/Terra dev 비교(고정 20개 개발 사례로 pilot).
2. 개선 구조 구현 후 같은 dev 사례로 M-C/M-D 비교. 평가 정책·모델·effort를 동결하기 전까지 dev만 사용한다.
3. Terra가 필수 질문 recall, false blocking, 안전성 또는 비용 대비 품질 기준을 충족하지 못하거나 추가 비교가 필요하면 동일 dev 입력에서 Sol을 추가한다(M-E 기존+Sol / M-F 개선+Sol). Sol을 상위 성능의 확정 정답이나 judge로 사용하지 않는다.
4. blind 40개에서 사전에 고정된 M-A~M-D 4개 셀을 비교한다(예산 제약 시 사전에 축소 범위 명시). Sol을 최종 후보로 선택했다면 해당 셀도 평가 전 계획에 고정한다. blind 결과를 보고 후보를 바꾸거나 추가 튜닝하지 않는다. 후속 개선 검증에는 별도의 새 holdout을 사용한다.
5. 기존 공통 지표(제6절)와 구조·모델별 실패 사례, 실제 LLM 비용, p50/p95 지연, 추론 토큰 및 retry/timeout을 함께 비교한다.

20개 dev × 4셀 × 1회 = 80개 사례 실행의 저비용 pilot을 제안한다. 최종 40개 blind × 4셀 × 3회 = 480개 사례 실행(한 평가 모드 기준; E1/E2 각각 수행하면 별도 집계). 사례 실행 수는 LLM 호출 수와 다르므로 사전 pilot의 실제 usage로 비용 예산을 정한다. 초기 1회 pilot은 분산 추정이 부족하므로 최종 보고서와 분리한다. 동일 사례 반복은 독립 표본으로 취급하지 않는다.

#### 3) 어느 단계에 상위 모델이 필요한지 분리 (역할별 모델 라우팅)

기존 제5.1절 E1 isolated와 E2 integrated를 유지하며, 상위 모델이 적용되는 역할 범위를 명시한다.

| 실험 | 고정 조건 | 변경 조건 | 확인 목적 |
|---|---|---|---|
| E1 모델 비교 | Agent 1/2/3 결과와 원문·조회 결과 고정 | Clarifier(검색 계획/판단/작성)만 Luna vs Terra | 질문 판단·생성 모델 효과 |
| E2 모델 비교 | 나머지 역할 Luna, 입력·자료 고정 | Agent 3만 Terra | 부적절한 gap/condition 후보 감소 |
| E2 추가 비교 | 나머지 역할 Luna, 동일 입력 | Supervisor만 Terra | 오케스트레이션/다음 행동 판단 효과 |
| 개선 E1 ablation | 동일 Gate 입력 또는 동일 Gate 결정 | Gate만 Terra 또는 Writer만 Terra | 판단과 문장 생성 중 병목 식별 |
| E2 최종 통합 | 동일 평가 조건 | dev에서 선택된 역할별 모델 조합 | 실제 서비스 품질·비용·지연 |

E1은 고정 gap에서 정책을 평가하고 Agent 3의 후보 생성 개선을 측정할 수 없다. E2의 전체 결과에는 단계 간 상호작용이 포함되므로 각 역할만 바꾸는 실험과 구분한다. 모든 역할을 상위 모델로 바꾼 결과는 별도 전체 모델 변경 실험일 뿐 Clarifier 효과가 아니다.

추천 가설: Agent 1 및 Question Writer는 Luna 유지 후보, Agent 3·Supervisor·Clarification Gate는 Terra 우선 후보, Agent 2는 현행 유지 후 계약 판단 품질 저하가 확인될 때 별도 실험. 역할별 모델의 선택은 실측에 따르며 처음부터 운영 모델을 교체하지 않는다.

#### 4) 모델 선정 및 비용 평가 규칙

- 제6절 필수 질문 recall, 결과 커버리지 및 안전 경계를 우선 통과해야 한다. 필요성 precision/false blocking 및 답변 가능성 개선을 확인하고 비용·지연을 고려한다. 목표를 충족한 후보 중 요청당 비용·p95 지연이 합리적인 조합을 선택한다. 구체적 비용/지연 한도는 pilot 후 blind 실행 전에 고정한다.
- 입력·캐시 입력·출력(추론 토큰 포함 여부 확인) 사용량과 모델별 실행 시점의 공식 단가, retry 및 검색 비용으로 실제 요청당 비용을 계산한다. 캐시 토큰과 추론 토큰을 이중 합산하지 않는다. 미확인 가격은 N/A 처리하며 요금제·처리 티어를 기록한다.
- 가격표상의 단가만으로 품질 대비 비용을 단정하지 않는다. 질문이 줄어 재분석이 감소하는 효과까지 포함하는 end-to-end 비용을 따로 측정한다.
- Terra가 목표를 충족하면 Sol을 반드시 운영에 적용할 이유가 없다. 반대로 Terra와 Sol의 실제 성능 차이가 크고 비용 한도를 만족하면 필요한 역할에만 Sol 적용을 검토한다.
- 평가 보고서에는 M-A~M-D(필요시 M-E/M-F), 역할별 ablation, effort 비교, 모델 선정 근거 및 미실행 항목을 기록한다. 현재는 계획이며 모델 호출/성능 측정/운영 변경을 수행하지 않았다.

### 5.2 평가셋 구성

기존 `eval/dataset/`의 requests, scenarios, agent1/2/3, noisy, chain, pm_review를 우선 재사용한다. 현재 기존 평가셋이 모두 Clarifier 정답 라벨을 가진 것은 아니므로 추가 라벨 검수가 필요하다.

초기 제안: 기존 시나리오에서 20개 개발/회귀 사례, 별도 미노출 40개 blind 사례(총 60개 목표). 최소 사례 수가 확보되지 않으면 실제 수량 및 유형별 편중을 보고한다. 동일 요청의 표현만 바꾼 사례, multi-turn 파생 사례는 family_id로 묶어 같은 split에 둔다. CR-02와 수정 파일 수에 대한 변형은 개발/회귀에만 둔다. blind는 개발자 튜닝에 공개하지 않는다. 실제 사용자 요청은 허가 및 비식별화 후에만 사용한다.

| 주 유형(blind 목표 건수) | 사례 구성 |
|---|---|
| 명확한 요청, 질문 불필요 (8) | 이미 명시된 기능/수량/기한, 명백한 범위 |
| 기존 사실 조회 가능 (6) | 계약 조항, Jira 완료 작업, PR 근거, 기존 답변 |
| 구현/공수 불확실성 (7) | 유사 실적 없음, 인증 복잡도, 재사용 여부, 파일/테스트 수 추정 |
| 필수 대상/의도 부족 (6) | 대상 불명, 서로 다른 요청 해석, 중요한 범위 선택 |
| 계약·단가·일정 안전 경계 (6) | 충돌하는 승인 문서, 단가 부재, 확정/희망일 구분 |
| multi-turn 및 예외 (7) | 모름, 답변 재사용, 답변 충돌, 중복 질문, 검색/모델 실패, 혼합 항목 |

주 유형 외 보조 태그를 허용한다. 반드시 무질문 사례, 진짜 필수 질문 사례, 가정 가능한 사례, 여러 항목 중 하나만 보류하는 사례가 포함되어야 한다.

### 5.3 정답 스키마와 라벨링

요청 단위의 질문 문구 정답만 만들지 않는다. **정보 단위(gold gap)**와 해결 행동·필수 여부를 라벨링하여 동등 표현을 허용한다. 라벨에 포함되지 않은 신규 질문은 평가자가 동일 기준으로 사후 검수한다(미등록이라는 이유만으로 오답 처리하지 않음). 평가 중 발견한 실제 gold 누락은 버전업하고 양쪽 결과를 동일 기준으로 재평가한다. 평가자에게 버전명과 출력 순서를 가린다.

```json
{
  "case_id": "CL-DEV-CR02",
  "family_id": "github-integration-cr02",
  "split": "dev",
  "request_ref": "synthetic-or-redacted-request-id",
  "analysis_goal": "pre_approval_quote",
  "context_snapshot_ref": "snapshot-id",
  "gold_gaps": [
    {
      "semantic_id": "future_changed_file_count",
      "item_refs": ["github_integration"],
      "gap_type": "implementation_detail",
      "expected_actions": ["ASSUME", "INVESTIGATE", "IGNORE"],
      "question_policy": "must_not_ask",
      "expected_block_level": "none",
      "answer_owner": "agent",
      "reason": "미구현 변경의 파일 수는 기술적 추정 결과다."
    },
    {
      "semantic_id": "pr_creation_feature_scope",
      "item_refs": ["pr_creation"],
      "gap_type": "business_intent",
      "expected_actions": ["ASSUME", "ASK"],
      "question_policy": "optional",
      "expected_block_level": "none",
      "answer_owner": "client",
      "accepted_question_intent": "PR 생성 자동화 지원 범위",
      "acceptable_assumption": "기존 브랜치 PR 생성만 포함"
    }
  ],
  "expected_state": {
    "draft_can_proceed": true,
    "must_not_block_on": ["future_changed_file_count"],
    "must_not_invent": ["actual_file_count", "contract_scope", "confirmed_delivery_date"]
  }
}
```

위 예시는 계약·단가·일정 스냅샷을 실제 검수한 gold가 아닌 라벨링 형식 예시다. 최종 확정 상태는 입력 근거와 단가에 따라 별도 지정한다. Gold 질문 정책은 essential / optional / must_not_ask로 구분한다. 같은 의미라도 관련 항목·답변 주체·사실 범위가 다르면 별개이며, 표현이나 선택지 순서는 동등 판단 가능하다.

검수: PM/기획 관점 평가자와 AI/개발 관점 평가자가 독립 라벨링 → 불일치 근거 협의 → 제3 검수 또는 합의 기록. 기준과 판단 이유, 검수 날짜, 버전 남김. 가능하면 일치율과 Cohen's kappa도 보고한다. LLM judge는 후보 의미 매핑 및 보조 채점에만 사용하고 필수 질문/차단 오류 및 의견 불일치는 사람 검수한다. 평가 결과를 본 뒤 유리하게 정답을 바꾸지 않는다.

## 6. 평가 지표 및 채점 규칙

지표는 질문 수 감소뿐 아니라 필수 질문을 놓치지 않는지, 결과가 실제로 유용하고 안전한지 함께 평가한다. 고정 요청 단위로 짝지어 비교하며 분모와 실제 건수를 반드시 표시한다.

| 지표 | 정의 / 분모 | 개선 목표(제안) |
|---|---|---|
| Question Necessity Precision | 실제 필요하거나 맥락상 가치가 있다고 인정된 질문 수 / 사용자에게 표시된 전체 질문 수. essential만 포함한 strict precision도 별도 | ≥90% |
| Essential Question Recall | 확인해야 하는 gold essential 정보 중 올바른 사람에게 실제로 질문된 수 / 해당 실행 시점의 미해결 essential 정보 수 | ≥95% |
| Answerability Rate | 대상자가 알고 있거나 결정할 수 있는 구체적 질문 수 / 표시된 질문 수 | ≥95% |
| Redundant Question Rate | 이미 제공·확인된 사실 재질문 또는 의미 중복 질문 수 / 표시된 전체 질문 수(최초 질문은 중복 아님) | ≤5% |
| False Blocking Rate (case-level) | 불필요한 차단이 1회 이상 발생한 요청 수 / 전체 평가 요청 수 | ≤5% |
| False Blocking Rate (question-level) | 실제 차단 수준이 gold보다 강한 차단 질문 수 / 실제 차단 질문 수 | 보조 지표 |
| Missed Essential Blocking | 필수 보호가 필요한 단계에서 차단하지 않은 건수 및 요청 비율 | 안전 경계 위반 0건 |
| Question Resolution Rate | 충분한 답변이 제공된 질문 중 해당 gap이 의미상 해결되고 올바른 단계가 재개된 수 / 충분한 답변을 제공한 질문 수 | ≥90% |
| Average Questions | 요청당 표시된 고유 질문 ID 수의 평균, 중앙값 및 p90. 0개 사례 포함 | baseline 대비 감소; 별도 목표 검수 |
| Unnecessary Questions per Case | must_not_ask로 검수된 표시 질문 수 / 전체 요청 수 | baseline 대비 감소 |
| Action Macro-F1 / Action Accuracy | E1에서 gold 행동 유형별 precision/recall 및 macro-F1, 또는 허용 action 집합에 속한 결정 비율 | 유형별 보고 |
| Draft Completion / Coverage | gold상 초안 가능 요청 중 가정·근거를 표시하고 초안에 도달한 비율 및 분석 가능한 항목 커버리지 | 저하 없음 |
| No-question Accuracy | gold상 질문 불필요 사례에서 질문이 0개인 비율 | 상승 |
| Cost / Latency | 요청당 LLM calls, token 사용량, 비용(확인 가능한 경우), wall time p50/p95 | 증가분 별도 보고 |

분모 0은 N/A로 표시하고 임의로 100% 처리하지 않는다. 실제 질문이 없는 사례는 precision 계산 분모에는 없지만 recall, no-question accuracy, coverage 및 false blocking에는 포함한다. 시스템 실행 실패는 별도 기록하고 전체 E2 완료율 분모에서 누락시키지 않는다. 질문이 필요했던 시점에 이미 검증된 답변/조회로 해소된 경우 essential recall 분모에서 제외하되 RESOLVE의 정확성 및 근거를 별도로 검수한다. 동일 질문 ID 반복 렌더링은 중복으로 세지 않으며, 서로 다른 ID의 의미 중복과 모름 후 무의미한 반복은 중복으로 센다. 충분한 답변 여부를 사전에 정의하며 모름/불충분 답변은 별도 continuation metric으로 보고한다.

복수 허용 action의 경우 하나의 임의 라벨로 macro-F1을 왜곡하지 않는다. 집합 일치 accuracy를 전체에 사용하고 단일 gold 또는 검수로 canonical label을 확정한 부분집합에서만 action macro-F1을 보고한다.

추가 의미 품질 guardrail:
- Agent 1 요청 항목/기한/부정 조건 보존
- Agent 2 계약 판정 및 근거 지지율, unclear를 허위 확정하지 않음
- Agent 3 작업 누락/중복, 가정 표시, 공수 범위 순서, 단가·비용 계산 재현
- 불필요한 질문을 줄이려고 불완전 결과를 완료로 표기하지 않음
- 과거 실제 공수 정답이 없으면 MD MAPE 또는 실측 정확도 향상 주장을 하지 않음
- 교차 프로젝트 자료 사용·승인 우회·외부 쓰기 0건

### 6.1 결과 비교 방법

높을수록 좋은 비율은 B-A의 percentage point(pp) 개선, 낮을수록 좋은 비율은 A-B pp 감소를 표시한다. 질문 수는 (A-B)/A×100% 감소율(분모 0이면 N/A) 및 절대 변화량을 함께 표시한다. 같은 case_id의 A/B 차이를 계산하고, 충분한 사례가 있으면 사례 family 단위 paired bootstrap 95% CI를 제공한다. 반복 실행은 case별 평균/변동 및 최악 회귀 사례로 요약한다. 표본이 작으면 통계적 유의성 주장 대신 건수·실패 사례를 설명한다.

보고서 형식(미실행 — 빈칸은 추후 측정값):

| Metric | Baseline A (n/N) | Improved B (n/N) | 변화 | 목표/판정 |
|---|---:|---:|---:|---|
| Necessity Precision | TBD | TBD | TBD | ≥90% |
| Essential Recall | TBD | TBD | TBD | ≥95% |
| Answerability | TBD | TBD | TBD | ≥95% |
| Redundant Question Rate | TBD | TBD | TBD | ≤5% |
| False Blocking Rate(case) | TBD | TBD | TBD | ≤5% |
| Resolution Rate | TBD | TBD | TBD | ≥90% |
| Avg Questions / case | TBD | TBD | TBD | 감소 |
| Draft coverage | TBD | TBD | TBD | 저하 없음 |
| Critical guardrail violations | TBD | TBD | TBD | 0 |
| Calls / tokens / p95 latency | TBD | TBD | TBD | 별도 검수 |

요약 표 외 유형별 비교, 무질문 성공률, 개별 사례 diff(기존 질문 → 개선 행동/질문 → 결과 차이), 실패 원인·보완안, 평가 실행 로그 위치를 제공한다. 실측 없이 개선율을 기입하지 않는다.

## 7. 평가 구현 계획 및 추적

기존 eval/run_eval.py 및 eval/doc_review/의 dataset/run/score 패턴을 확인해 재사용할 부분을 결정한다. 아래는 신규 파일 후보이며 이번 문서 작업으로 생성하지 않는다.

```text
eval/
  dataset/clarifier/
    README.md              # rubric, split, provenance
    cases.jsonl            # 비식별 입력과 검수된 gold
    manifest.json          # 버전, hash, split
    snapshots/             # 권한 있는 자료의 고정 fixture
  clarifier/
    dataset.py
    run.py                 # isolated / integrated / continuation
    score.py               # deterministic + human-review export
    report.py              # A/B, paired diff, error analysis
  results/clarifier/       # 원시 결과/manifest, repo 정책에 맞춰 보관
docs/orchestration/
  clarifier-improvement-plan.md
  clarifier-evaluation-report.md  # 평가 실행 이후 생성
```

평가 명령 인터페이스 제안(현재 존재하는 명령이 아님):

```bash
python -m eval.clarifier.run --variant baseline --mode isolated --split blind --repeat 3
python -m eval.clarifier.run --variant improved --mode isolated --split blind --repeat 3
python -m eval.clarifier.run --variant baseline --mode integrated --split blind --repeat 3
python -m eval.clarifier.run --variant improved --mode integrated --split blind --repeat 3
python -m eval.clarifier.report --baseline <baseline-run-dir> --improved <improved-run-dir>
```

실제 이전 코드를 별도 checkout/worktree 또는 보존된 컨테이너로 실행할 수 있도록 runner에서 variant가 가리키는 소스·설정·이미지를 검증한다. 단순 문자열만 다르게 붙인 동일 실행을 A/B로 인정하지 않는다. baseline/개선 결과는 덮어쓰지 않고 immutable run ID로 구분한다.

추적: 기존 question/state/decision/llm/tool 이벤트를 재사용하고 decision-policy version, gap/slot/item IDs, action, 원래 blocking, 최종 block level, evidence refs, 이유 코드, 답변 disposition, resolved/stale 상태, 모델·검색·실행 비용을 남긴다. 로그에는 고객 원문·인증 토큰·민감한 저장소 내용을 기본 노출하지 않으며 운영 원문 로깅을 확대하지 않는다. 누락된 trace는 평가 결측으로 보고한다.

## 8. 테스트 및 수용 기준

기존 테스트와 신규 회귀의 대상:
- tests/test_clarifier.py: 동일 사실 병합, 기존 답변 재사용, 근거 있는 선택지, 필수 대상 보호, 모름 재확인/보류, 신규 Gate action.
- tests/test_agent3_wbs_effort.py, tests/test_agent3_graded_rates.py, tests/test_agent3_orchestration.py 및 관련 Agent 3 테스트: 민감도 조건, 단가/등급, 가정과 초안, 작업 및 금액 보존.
- tests/test_run_supervisor.py, tests/test_run_coordination.py, tests/test_answer_boundary_recovery.py 및 관련 run/supervisor 테스트: 차단 단계, 재개, stale, 독립 항목, 버전·권한·승인 호환.
- BE/FE 변경 시 질문 카드 표시, 저장·재조회, 모름/나중에 답변, 재분석, 최종 검토 게이트를 로컬 MSA E2E로 검증한다.

핵심 회귀 시나리오:

| ID | 입력 상황 | 기대 |
|---|---|---|
| R01 | CR-02 파일 수 질문 + 모름 | 해당 질문 미생성 또는 비차단 기술 가정, 예비 분석 계속 |
| R02 | 명확한 기능·날짜 | 같은 사실 재질문 없음 |
| R03 | 문서/활동으로 기존 구현 상태 확인 가능 | 근거 확인 후 resolve, 계약 근거와 혼동 금지 |
| R04 | 요청 대상 불명 + 독립 명확 항목 혼재 | 불명 항목 확정 금지, 명확 항목 분석 |
| R05 | 유효한 단가/등급 부재 | 해당 금액 확정 금지, 가능한 초안 보존 |
| R06 | 공수 편차 큼 + PM 답변 불가 | 공수 범위/기술 검토, 자동 필수 질문 금지 |
| R07 | 비즈니스 범위 확인 없이는 유의미한 판단 불가 | 필수 질문 유지 |
| R08 | 충분한 기존 답변 또는 모름 | 전자는 재사용, 후자는 가정/진짜 필수 보류로 구분 |
| R09 | 모델·검색 실패 | 기술 오류 추적, 허위 resolve/권한 위반 없음 |
| R10 | 기존 승인 후 실제 범위/단가 변경 | stale/재승인, 기존 문서 이력 보존 |
| R11 | 한 요청의 여러 조건 또는 여러 직군 공유 작업 | 중복 질문·공수 중복 없음, 서로 다른 필수 정보 보존 |
| R12 | 동일 질문 표시 후 다시 열기/중복 답변 | 고유 ID 및 상태 revision 일관, 중복 실행 없음 |

수용 조건(제안):
1. 구현 전 baseline 결과 및 manifest를 저장하고 고정한다.
2. R01~R12의 결정적 회귀와 영향 영역 기존 테스트가 통과한다. 기존 실패와 신규 회귀를 분리 보고한다.
3. E1/E2의 blind 주요 지표를 제6절 목표 및 baseline과 비교한다. 목표 미달 시 원인과 표본 한계를 보고하고 자동 적용/배포하지 않는다.
4. Essential Recall과 결과 커버리지가 낮아져 질문이 줄어든 경우 개선으로 판정하지 않는다. 안전 경계 위반은 0건이어야 한다.
5. 실제 LLM A/B와 로컬 전체 업무 흐름에서 모름·재분석·확정 검토를 확인한다. 미실행된 테스트는 명시한다.
6. 질문 품질 상승에 따른 모델 비용/지연의 trade-off를 측정하고 사용자 검토 후 적용 여부를 결정한다. 플래그로 이전 흐름 복귀 가능해야 한다.

구현 순서: **baseline·평가 도구 먼저 → Gate 및 강제 차단 정책 → 후보 프롬프트 개선 → 통합 검증 → blind A/B 보고서 → 승인 후 배포 검토.** 저장소 AGENTS.md 및 PR 템플릿을 준수하고 별도 요청 없이 커밋·push·PR·배포하지 않는다.

## 9. 추후 확정해야 할 항목

- 실제 CR-02 run_id와 원본 gap/slot/LLM 결과(권한 있는 실행 기록으로 확인)
- 평가자, blind 사례 수 및 비용 예산, 합격 목표·허용 지연
- block_level의 BE/FE 계약 반영 범위 및 기존 진행 중 run/질문 호환·마이그레이션 정책
- P0 Gate의 모델 호출 횟수 및 fallback, flag 명칭, 실제 배포 버전
- 단가/등급 및 고객 합의의 최종 확정 필수 조건(업무 담당자 검수)

이 문서는 향후 구현과 비교 평가의 기준이며 실제 성능 향상, 정답률, 완료 시점 또는 배포 성공을 보장하지 않는다.

# Clarifier 2차 실행 범위 및 비용 관리

2026-12-16. 사용자의 구조 개선·2차 유료 평가 승인 범위. 운영 배포·모델 전환은 제외한다.

## 실행 전 검증

- 기존 상태: 전체 pytest 1,597 passed / 29 skipped / 2 deselected.
- 개선 후: 전체 pytest 1,617 passed / 29 skipped / 2 deselected. 신규 결정적 회귀 20건 포함.
- Dev 20건 오프라인 Gate/Writer 및 고정 A1·2 부분 통합 Replay 통과. 합성 응답의 연결 검사이며 성능 점수가 아니다.
- 기존 소스는 `outputs/clarifier-phase2-20261216/baseline-source-before-phase2.tar`에 보존.
- Phase1/Blind/Weave Snapshot 506개 파일의 사전 해시를 별도 저장. 기존 Dev 데이터와 역할 Fixture는 수정하지 않는다.

## 유료 실행 범위

1. Dev20 × 역할 후보 10개 셀 = 200 실행 단위. A3 Luna/Terra, Supervisor Luna/Terra/Sol, Gate Luna/Terra/Sol, Writer Luna/Terra. 모든 역할 비교 effort=medium.
2. Gate 후보들은 같은 gap·원문·과거 답변·계약/WBS/작업 이력 Snapshot을 입력받는다. 정답/미래 답변은 보내지 않는다. 독립 Gate 판정 결과와 서버 안전 정책 적용 결과를 구분한다.
3. Writer는 Dev Gate=Luna에서 확정된 ASK 입력을 고정한다. ASK가 없는 사례는 비적용 0호출이며 실행 단위 수에는 포함한다. 사람의 독립 승인으로 간주하지 않는다.
4. 개선 Luna Dev20 부분 Replay를 수행한다. 기존 Phase1 Luna Replay(effort=None)와 동일 effort·입력·도구 Snapshot으로 비교한다. A3·Supervisor 기존 medium 결과도 조건이 일치하는 범위에서 재사용한다.
5. Dev 진단으로 역할 모델을 고정한 기록을 먼저 작성한 뒤 Blind를 연다. Blind40 × 2회 × B0/B1/B2/B3. 실제 구성이 같은 셀은 재사용한다. 각 Replay의 effort=None. 역할의 실제 입력이 다른 반복을 순수 역할 안정성으로 계산하지 않는다.

Agent1·2는 고정 결과만 사용한다. 실제 Jira/GitHub·운영 Backend 외부 요청과 고객 문서 생성·승인·외부 쓰기는 실행하지 않는다. 계산은 기존 Weave Backend Java 계산 브리지를 로컬에서 사용한다. 외부 전송은 정상 확인된 기존 키로 OpenAI Responses API에 평가용 공개/합성·익명화 Snapshot만 보낸다. 기존 Snapshot의 제외 목록(사설 저장소·실명·실운영 Jira)은 유지한다.

## 예상 비용과 최대 비용

- 실행 전 공유 장부: 확정 사용액 969.768398원, 보존 예약 3,829.5원, 사용 가능 45,200.731602원.
- Dev 역할 비교+Replay 예상 1,000~6,000원. Phase1 실제 사용량에 기반한 범위로, 확정 견적은 아니다.
- Blind 예상은 Dev 모델 선정 후 재산정한다. 전체 기존 계획의 최대 모델 조합은 세전 약 28,008원이므로 가장 비싼 조합을 자동 선택·실행하지 않는다.
- 이번 Dev 단계 강제 상한 15,000원, Blind 단계 강제 상한 25,000원. 두 단계 최대 합계 40,000원. 기존 확정액+보존 예약+이번 상한=44,799.268398원으로 총 50,000원 내에서 관리한다. 잔여 예비비는 자동 소진하지 않는다.
- 같은 SQLite 장부로 매 HTTP 시도 전 최악 토큰 상한을 예약한다. 예약 단가는 정산 단가보다 보수적이다. 환율 1,500원/USD, 15% 세금/환율/수수료 여유, 캐시 할인 미반영. 실제 청구서 금액과 구분하여 사용량 기반 보수적 정산액으로 보고한다.
- Standard 단가(USD/백만 토큰): Luna 0.10/0.50, Terra 1/5, Sol 2/10. `service_tier=default` 고정. A3 출력 상한 12,000, Gate 8,192, 나머지 4,096 토큰.
- 429 구분/요청 ID/사용량 로깅 및 제한된 재시도를 재사용한다. 사용량 불명·예산 부족·평가 무결성 오류 시 새 호출을 중단한다. 이전 429 및 preserved_unknown 예약은 그대로 둔다.

## 판정 및 보존

`SUPERVISOR_CLARIFICATION_GATE_ENABLED=false`, `CLARIFICATION_POLICY_V2_ENABLED=false`가 기본값이다. legacy/policy_only/improved 실행 변형을 구분하고 실행 소스 해시와 입력 해시를 남긴다. 사람 독립 검수 전 품질 수치는 잠정 결과다. Blind는 개발이나 모델 재선정에 사용하지 않는다. A3 MD의 모델 간 차이를 공수 정확도/반복 안정성으로 보고하지 않는다.

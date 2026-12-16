# Clarifier 2차 인수인계 (Blind 실행 전 남은 일)

> 공유 범위: 설계·평가 기록만 포함한 Docs-only 자료입니다. 구현·프롬프트·환경변수·평가 실행 코드는 이 PR에 포함하지 않습니다. 수치·상태는 각 평가 시점 기준이며, 발표용 읽기 순서와 최신 후속 결과는 [공유 개요](clarifier-design-evaluation-overview.md)를 참고하세요.

작성일: 2026-12-16 (v7 후속 검토 반영) · 결과 보고서: [clarifier-phase2-report.md](clarifier-phase2-report.md) §18

운영 배포, 운영 모델 전환, commit/push/PR은 하지 않았다. 모든 변경은 각 저장소 `dev` 작업 트리에 커밋되지 않은 상태로 있다. `model-lock.json`은 작성하지 않았고, 추천 모델 조합은 잠정 후보다.

## 1. 현재 버전과 결과 위치

| 항목 | 값 |
|---|---|
| 평가 기준 소스 | `outputs/clarifier-phase2-20261216/source-v7.json`, `improved-source-v7.tar` (structure_hash `01933182…`) |
| 현재 저장소 | v7.2 = v7 + 일정 계산 KeyError 수정(v7.1) + CL-DEV-006 A안(Agent1 a1-draft-v5 기본값, 조립 정규화). 유료 결과 없음, 단위 테스트와 오프라인 연결 확인만 |
| v7 결과 | 역할 단위 `paid-v7/{agent3,supervisor,gate,writer}` (v6에서 해시 검증 재사용), 세 구조 Dev Replay `paid-v7/dev-replay/`, 회귀 `paid-v7-regression/` |
| 비교 | `v7-comparison.json` (`compare-v7.py`) |
| 보존(합산 금지) | `paid-v3`~`paid-v6`, 폐기 초안 `paid-v6-draft-rejected` (유료 호출 0) |
| 공유 장부 | `outputs/clarifier-eval-stage2-20261216/budget-ledger.sqlite3` (새 장부 생성·상한 변경 없음) |
| 실행 키 | `weave-infra/.env.msa`의 `LLM_API_KEY` (키 값·지문 비공개). 평가 프로세스에만 주입하고, Read Timeout 180초는 평가 스크립트에서만 지정 |

## 2. Blind를 열기 전 필수 조건

| 조건 | 상태 |
|---|---|
| Dev 역할 비교 | 완료 (v5 역할 200 단위, v7에서 재사용 검증) |
| 세 구조 동일 조건 비교 | 완료 (v7 Luna Dev20 + 회귀 2건, 보고서 §18.2·§18.5) |
| 구조 결함 보완 | v7: `_clarify` 낡은 revision 수정. v7.1: 일정 계산 수정(미평가). CL-DEV-006은 A안으로 결정해 v7.2에 반영(§18.8). 정답 재라벨(CR-A-008-1, CR-B-008-1)과 Dev 데이터 새 버전은 **미결정**. 운영 설정 4곳은 v5로 변경(미배포) |
| 회귀 | AI 1,686 passed, 29 skipped. MSA·FE는 v4 이후 다시 실행하지 않음 |
| Project Context | 실제 문서로 생성·사용 확인(§18.4). 통합 여부와 운영 서명자 마스킹은 **미결정**. 플래그 off |
| 제품 정책 결정 | Slack 가져오기 방식처럼 고객 결정 사항을 좁은 가정으로 진행해도 되는지 결정 필요(§18.5) |
| 모델 조합 | `model-lock.json` **미작성**. 잠정 후보: A3 Luna, Supervisor Luna, Gate Terra(대안 Sol), Writer Luna |
| 소스 고정 | Blind 직전 v7.2 이후 소스를 tar+해시로 재고정. v7.2에서 Dev Replay를 다시 할지 결정 필요 |
| 사람 독립 검수 | **Dev·Blind·회귀 모두 미승인.** `review.csv` 비어 있음 |
| 예산 | Dev 단계 7,931.00/15,000원(남은 7,069.00). Blind 상한 25,000원 |

## 3. 사람 검수 우선 항목

1. CL-DEV-008: 세 모델 모두 승인 문서로 RESOLVE, gold는 final_review
2. 회귀 `shared_admin_connection`: 6개 조건 모두 ASK, gold는 RESOLVE. gold가 틀렸을 수 있음
3. 회귀 `slack_import_mode`: Gate 단위는 ASK(item), 전체 흐름은 ASSUME, 제품은 ASK(final_review)
4. 잘못 제거됐을 수 있는 질문: CL-DEV-013 알림 방향, CL-DEV-019 열람 범위
5. Writer 문장(`writer-v5-human-review.csv`). 검증기가 정상 문장을 보정한 2건

## 4. 주의

- v3~v7 결과를 합치지 말 것.
- 실패 사례만 골라 재실행하지 말 것. v7 policy_only CL-DEV-012 오류는 재시도하지 않고 미완료로 집계했다.
- Replay 요청에는 실행마다 새로 만들어지는 결과 ID가 들어가 요청 해시 재사용이 불가능하다. 소스가 바뀌면 Replay는 다시 실행해야 한다. 역할 단위와 Gate 단위는 해시 검증으로 재사용할 수 있다.
- `preserved_unknown` 8,118.88원은 0원 정산하지 않는다. 현재 정산 4,611.39원, 남은 금액 37,269.73원.
- Sol 시도는 1회 예약이 약 7,528원이라 Timeout 1건만으로 Dev 잔여 한도 대부분을 묶을 수 있다.

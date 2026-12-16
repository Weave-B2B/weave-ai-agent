# 작업 상세의 관리자 오류 진단

## 목표 및 구현 계획

일반 사용자의 실패 안내는 유지하면서, 회사 관리자(OWNER/ADMIN/COMPANY_ADMIN)가
작업 상세에서 오류 종류와 발생 코드 위치를 확인한다.

1. AI: 도구 실패를 기존 fenced commit으로 저장할 때 구조화 진단을 함께 기록한다.
2. MSA change-service: 프로젝트 접근 및 관리자 권한을 검증한 별도 조회 API를 제공한다.
3. FE: 작업 상세의 `개발자 진단 펼치기`를 누를 때만 조회한다. 재시도 이전 실패도 표시한다.
4. 검증: 실패 저장·원본 예외 보존, 민감정보 제외, 관리자/멤버 및 다른 프로젝트 접근,
   일반 상태 응답 비노출, 구버전 기록, 실패 기록 표시를 확인한다.

## API 및 저장 계약

`GET /api/v1/projects/{projectId}/change-requests/{requestId}/orchestrations/diagnostics`

- 인증된 회사 역할과 프로젝트 조회 권한을 모두 확인한다. PM 역할만으로는 조회하지 못한다.
- `Cache-Control: no-store`. runId와 최근 실패 결과 20개(최신순)를 반환한다.
- 기존 run_result JSON의 `error.diagnostic`에 저장하므로 DB 마이그레이션은 없다.
- 진단은 schemaVersion=1 / messagePolicy=STRUCTURAL_ONLY인 경우만 노출한다.
- 일반 상태 응답이나 FE 공용 러너/세션 캐시에 진단을 넣지 않는다.
- 진단 생성 자체가 실패해도 원래 도구 예외와 FAILED 저장을 유지한다.

## 표시할 정보 및 정보 보호

진단 ID·발생 시각·설정된 provider/model·예외/근본 예외 종류·외부 HTTP 상태·스키마 오류
종류·코드 경로/함수/줄 번호를 남긴다. 스택은 코드 위치만 표시한다.

원본 예외 문자열, Pydantic 입력/ctx/msg, HTTP body, URL, 지역 변수, 소스 코드 행은
저장하지 않는다. 자유로운 예외 문자열에서 고객 문서와 비밀값을 완벽히 제거할 수 없으므로,
오류 종류별 안전한 메시지를 생성한다. 검증 경로는 정해진 스키마 필드와 숫자 인덱스만
유지하고 동적 키는 `[field]`로 가린다. 따라서 임의 원본 오류 메시지는 운영 로그로 확인한다.

## 적용 범위와 한계

AI 도구 실행에서 포착한 예외부터 적용한다. 기능 적용 전 실패에는 코드/단계/저장 시각만
있으며 상세 원인을 복원하지 않는다. 프로세스 강제 종료, OOM, DB 커밋 실패, 큐 수신 실패는
진단 결과를 저장하지 못할 수 있으므로 Loki/Pod 로그가 필요하다.

AI API/worker는 같은 코드로 반영하고, MSA change-service 및 FE를 함께 배포해야 한다.
이 작업은 로컬 별도 worktree에 구현하며 원격 push·병합·운영 배포는 포함하지 않는다.

## 이번 검증 결과 (2026-12-15)

- AI: `test_failure_diagnostics.py`, `test_run_*.py`, `test_supervisor_*.py` — 190 통과, 20 건너뜀.
- FE: 진단·오케스트레이션·상태 전이·워크플로 API — 57 통과. TypeScript 및 Vite 프로덕션 빌드 통과.
- MSA: shared-lib/change-service 전체 Java 소스와 대상 테스트를 JDK 25로 오프라인 컴파일.
  JUnit Platform으로 진단 서비스·HTTP 라우트·기존 Bridge 테스트 37 통과.
  HTTP 테스트는 일반 멤버 403 및 관리자 응답의 no-store를 검증한다.
- Gradle 실행은 파일 잠금 소켓 권한 때문에 시작하지 못했다. Gradle 전체 검증 통과를 의미하지 않는다.
- 신규 Vite 포트 listen EPERM 및 Docker 소켓 접근 제한 때문에 수정 코드의 브라우저·DB/큐 통합
  E2E는 미실행이다. 운영에서 실패한 과거 실행의 상세 진단을 복원하거나 장애 원인을 확정한 것은 아니다.

배포 후에는 신규 가상 요청을 실패시키고 관리자 조회, 멤버 403, 재시도 전후 기록 유지,
새로고침 후 진단 재조회, 일반 상태 응답 비노출을 실제 환경에서 확인해야 한다.

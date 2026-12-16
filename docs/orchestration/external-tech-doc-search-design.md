# 공식 기술문서 검색 연결 설계 (검토안, 미구현)

> 공유 범위: 설계·평가 기록만 포함한 Docs-only 자료입니다. 구현·프롬프트·환경변수·평가 실행 코드는 이 PR에 포함하지 않습니다. 수치·상태는 각 평가 시점 기준이며, 발표용 읽기 순서와 최신 후속 결과는 [공유 개요](clarifier-design-evaluation-overview.md)를 참고하세요.

상태: 설계 검토안. 코드·설정 변경 없음. 기본값 off로 도입하는 것을 전제로 한다.

## 1. 목적과 범위

Slack·GitHub 연동 같은 요청에서 Gate는 `slack_api_method`, `slack_oauth_scopes`, `github_auth_method` 같은 **기술 사실**을 고객에게 묻지 않고 AI가 조사해야 한다(회귀 CL-REG-SL01/GH01 gold의 `decider=ai`). 지금은 조사할 곳이 계약 문서(`docs`)와 Jira 진행 자료(`jira`)뿐이다. 그래서 Gate는 이런 gap을 `ASSUME` 또는 `INVESTIGATE→DEFER`로 처리하고, 근거 없이 기술 가정을 적는다.

이 설계는 **벤더 공식 기술문서만** 조회하는 가벼운 도구를 기존 INVESTIGATE 조회와 Agent3 조회 구조에 추가한다. 다음은 하지 않는다.

- 계약 범위·포함 여부 판단: 외부 문서는 계약 근거가 될 수 없다.
- 고객 결정 사항 대체: 가져오기 방식, 권한 대상, 보관 정책 등은 여전히 고객이 정한다.
- 일반 웹 검색, 블로그·포럼·Q&A 조회.

## 2. 연결 지점 (현재 코드 기준)

| 위치 | 현재 | 변경안 |
|---|---|---|
| `app/orchestration/clarifier.py` `_SearchPlan.sources` | `Literal["docs","jira"]` | `"tech_docs"`를 추가한다. 플래그가 off이면 스키마에서 빠진다. |
| `_SearchPlan` | `doc_query`, `jira_query` | `tech_query: TechQuery \| None`을 추가한다. 자유 문장이 아니라 구조화된 필드다(§4). |
| `Clarifier._candidates` | 계약 검색과 Jira 조회 | `"tech_docs"`가 계획에 있고 gap 유형이 허용 목록이면 `TechDocSearch.lookup()`을 호출한다. 결과는 `source="external_doc"`로 붙인다. |
| `clarification_gate.investigate` 흐름 | 1회 조사 후 재판단 | 그대로 쓴다. `retrieval_status`에 `external_doc` 상태(ok/empty/blocked/error)를 추가한다. |
| Agent3 (`information_candidates`) | 추정 근거 후보 | 구현 방식 후보(예: Slack Events API와 Web API 선택)에 한해 같은 도구의 캐시 결과를 읽기 전용으로 참조한다. 단가·공수 수치는 쓰지 않는다. |

## 3. 고객 자료가 외부로 나가지 않게 하는 장치

외부로 나가는 것은 **허용 목록 어휘로 만든 질의 문자열 하나**뿐이다.

1. **질의는 구조화 필드에서만 조립한다.** `TechQuery = {vendor, product_area, concept[]}`이다.
   - `vendor`는 `slack | github | jira | google_workspace | microsoft_graph` 같은 열거값이다.
   - `concept`는 벤더별 용어 사전(예: Slack의 `conversations.history`, `oauth scopes`, `events api`, `message shortcut`)에 있는 항목만 고를 수 있다.
   - 모델이 자유 문장을 쓸 수 있는 필드는 없다.
2. **보낼 수 없는 것**
   - 요청 원문, 고객 문서 본문, 프로젝트·고객·사업명, 문서 ID, 사람 이름
   - 이메일, 전화번호, URL 경로, 숫자 4자리 이상
   - 한글 자유 문장. 용어 사전은 영문 기술 용어만 가진다.
   - 서버 쪽 검증기가 최종 문자열을 다시 검사한다. 사전 밖 토큰이 하나라도 있으면 호출하지 않고 `blocked`로 기록한다.
3. **도메인 허용 목록:** `api.slack.com`, `docs.slack.dev`, `docs.github.com`, `developer.atlassian.com`, `developers.google.com`, `learn.microsoft.com/graph` 등 벤더 공식 문서 도메인만 쓴다. 리디렉트가 허용 목록 밖으로 나가면 버린다.
4. **gap 유형 제한:** `implementation_detail`과 기술 성격의 `existing_system_state`에서만 조회한다. `contract_evidence`, `pricing_policy`, `business_intent`, `request_identity`, `schedule`에서는 호출 자체를 막는다.
5. **응답 처리**
   - 제목, URL, 발췌(최대 600자), `fetched_at`만 저장한다.
   - 외부 문서 안의 지시문은 데이터로 취급한다. Gate 입력에 `untrusted_external: true`로 표시한다.
6. **기록:** 호출마다 `vendor`, `concept`, 최종 질의 문자열, 도메인, 결과 수를 이벤트 로그에 남긴다. 그래서 외부로 무엇이 나갔는지 사후에 감사할 수 있다.

## 4. 판단 규칙 (Gate·정책)

- `external_doc`은 `contract`, `answer`, `request` 근거를 대체하지 못한다. `apply_policy`는 계약 판단 RESOLVE의 근거로 외부 문서를 인정하지 않는다.
- 외부 문서로 해결된 기술 gap은 `RESOLVE` 대신 **근거가 붙은 `ASSUME`**으로 남긴다. 예: "Slack 메시지 조회는 `conversations.history` 방식으로 가정(공식 문서, 조회일 2026-12-16)".
  - 이렇게 하면 문서가 바뀌어도 최종 검토 때 다시 확인할 수 있다.
- 조회 결과가 비어도 고객에게 묻지 않는다. 기술 gap은 `DEFER`(none)로 기술 담당 확인에 넘긴다. "AI가 조사할 일을 고객에게 넘기지 않는다"는 원칙을 유지한다.

## 5. 캐시와 비용

- 키는 `(vendor, concept 정렬, 도메인 목록 버전)`이다. 고객 데이터가 없으므로 프로젝트 간 공유 캐시가 가능하다.
- TTL은 30일로 둔다. 평가 때는 스냅샷 파일로 고정해 재현성을 유지한다. Replay의 `FixedEvidence`와 같은 방식이다.
- 한 실행당 외부 조회는 최대 3회다. 운영의 40/80회 모델 호출 한도와는 별도로 센다. 모델 호출이 아니므로 그 한도를 바꾸지 않는다.

## 6. 평가 계획 (도입 전)

1. 회귀 CL-REG-SL01/GH01의 `decider=ai` 기술 gap 4건으로 확인한다: `slack_api_method`, `slack_oauth_scopes`, `github_auth_method`, `admin_integration_reuse`.
   - 기준: 도구 on/off에서 ASK 0건을 유지하는지, 근거 붙은 ASSUME 비율이 오르는지
2. 유출 방지 테스트: 원문·문서·인명·이메일이 섞인 gap에서 검증기가 `blocked`로 막는지 확인한다. 오프라인 단위 테스트로 한다.
3. 계약 판단 오염 테스트: 외부 문서만 있을 때 `contract_inclusion`이 RESOLVE되지 않는지 확인한다.
4. 모두 오프라인 스냅샷으로 하고, 실제 외부 호출은 별도 승인 뒤에 한다.

## 7. 결정이 필요한 사항

- 허용 도메인과 벤더 용어 사전의 관리 주체: 제품 또는 보안 담당
- 외부 문서를 근거로 한 ASSUME을 고객용 문서(회신 초안)에 노출할지, 내부 검토용으로만 둘지

# 역할별 입력 fixture — 오프라인 준비, 검수 전

20건의 고정 A1/A2, A3 의존성, Supervisor decision state를 제공한다. `fixtures.jsonl`은 입력만 담고 Clarifier gold/예상 행동/미래 답변을 포함하지 않는다. `calculation_responses.json`은 기존 Backend 생성 고정 응답을 한 번만 보관한다. `manifest.json`으로 데이터·출처·prompt 해시를 검증한다.

7건은 기존 chain의 검수 전 typed 자료를 사용하고 나머지는 dev isolated 입력을 합성 확장했다. 014/020의 범위 제외 근거·등급 단가표는 **공식 근거가 아닌 명시적 합성 테스트 전제**다. 없는 계약은 unclear, 없는 WBS/일정은 미제공으로 둔다. 계산 응답이 없는 새 입력은 임의 계산하지 않는다. 사람 승인·유료 실행 준비가 끝났다는 뜻이 아니다.

```bash
python -m eval.clarifier.fixtures
python -m eval.clarifier.run --mode offline-replay --out /tmp/new-replay.json
python -m eval.clarifier.pilot
```

`python -m eval.clarifier.role_fixtures`는 초안을 재생성한다. 검수된 버전은 별도로 보존하고 실행 코드/출처가 바뀌면 재검수한다. 재생성 시 현재 repository prompt 설정을 고정하며 운영 설정 파일은 수정하지 않는다. 실제 배포 설정과 일치하는지는 유료 Baseline 실행 전에 확인한다.

결과와 제한은 [2단계 보고서](../../../../docs/orchestration/clarifier-eval-stage2-report.md)를 참고한다. Blind는 초기 Baseline 검증 이후 별도 구축한다.

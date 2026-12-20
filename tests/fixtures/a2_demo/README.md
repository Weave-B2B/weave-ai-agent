# Agent 2 합성 시연 회귀

팀이 만든 가상 사례만 JSON 한 파일에 한 건씩 추가한다. 실제 메일, 고객명, 계약 원문, 단가, 식별자, 접속 정보는 넣지 않는다. synthetic 표시는 자동 익명화를 제공하지 않는다. 파일명에는 일련번호만 권장한다.

example.json을 복사해 request에 추가 요청, section에 합성 절 전체, quote에 인용할 연속 구간을 쓴다. expected는 in_scope 또는 out_of_scope로 지정한다. 판단 전 차단을 기대하면 hold로 두고 quote는 빈 문자열로 지정한다. 합성 조항의 직접적인 포함·제외 문형을 대상으로 한다. 정상 사례는 올바른 판단과 반대 판단을 모두 실행한다. 검색 계획은 모의 호출이고 실제 모델과 검색 품질을 평가하지 않는다.

네트워크가 차단된 기존 Python 시험 환경에서 python -B -m pytest -q --tb=no tests/test_a2_demo_matrix.py 를 실행한다. 기존 보고서 시연 및 고정 금융 게이트는 별도로 유지한다.

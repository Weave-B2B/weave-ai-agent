"""#128: 작업 줄을 낸 산정 불가 응답은 초안으로 읽는다."""
import pytest

from app.agents.agent3.draft import ProposedEstimate


def test_not_estimable_with_task_lines_is_read_as_a_draft():
    line = {"task": "카카오 로그인", "item_numbers": [1], "role": "FE", "assumption": "", "rule_id": "general_fe_medium"}
    estimate = ProposedEstimate.model_validate({"item_numbers": [1], "status": "not_estimable", "lines": [line],
                                                "reason": "계약 제외 기능이라 추가 견적 필요"})
    assert estimate.status == "draft" and len(estimate.lines) == 1


def test_not_estimable_without_reason_or_lines_is_still_rejected():
    with pytest.raises(ValueError):
        ProposedEstimate.model_validate({"item_numbers": [1], "status": "not_estimable", "lines": []})

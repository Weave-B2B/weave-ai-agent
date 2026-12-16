"""범위 판정 대상 공용 규칙 (#183): item_type(대상)과 intent(행위)를 함께 본다."""
import pytest

from app.orchestration.workflow_rules import constraints_of, scope_items_of
from schema.schemas import Item, is_scope_target


def _item(item_type: str, intent: str) -> Item:
    return Item(item_id=f"C-{item_type}-{intent}", case_id="C", display_no="R1", item_type=item_type,
                intent=intent, text="항목", spans=[], source="ai", inferred=True)


@pytest.mark.parametrize("item_type,intent,expected", [
    ("function", "change_request", True),
    ("function", "confirmation", True),
    ("function", "defect", True),
    ("function", "issue_report", True),
    ("question", "confirmation", True),          # 옛 형식 기능 확인 항목
    ("function", "inform", False),
    ("function", "estimate_request", False),
    ("function", "status_check", False),
    ("function", "estimate_only", False),
    ("deadline", "confirmation", False),          # 일정 문의는 회신만 필요
    ("dependency", "confirmation", False),
    ("constraint", "inform", False),
    ("deadline", "constraint", False),            # 옛 형식
])
def test_is_scope_target(item_type, intent, expected):
    assert is_scope_target(_item(item_type, intent)) is expected


def test_engine_flow_keeps_inquiry_intents_for_function_items_only():
    items = [_item("function", "status_check"), _item("function", "estimate_only"),
             _item("deadline", "status_check"), _item("function", "inform"), _item("deadline", "confirmation")]
    assert [i.item_id for i in scope_items_of(items)] == ["C-function-status_check", "C-function-estimate_only"]
    assert [i.item_id for i in constraints_of(items)] == ["C-deadline-status_check", "C-deadline-confirmation"]

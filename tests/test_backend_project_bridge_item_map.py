from app.orchestration.backend_project_bridge import _build_item_id_map


class _Conn:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, *_args):
        return self

    def fetchall(self):
        return self._rows


# 한 번에 저장돼 created_at이 같으면 DB 순서는 UUID 순서가 된다 (CR-02 실데이터: 필터·일정·번역)
DB = [("b29b", "function", "검색 필터", 0, 0), ("d5a5", "deadline", "요청 일정", 0, 0), ("fdad", "dependency", "영문 번역", 0, 0)]


def test_r_ids_follow_text_not_storage_order():
    a1 = [
        {"item_id": "R1", "text": "검색 필터", "item_type": "function"},
        {"item_id": "R2", "text": "영문 번역", "item_type": "dependency"},
        {"item_id": "R3", "text": "요청 일정", "item_type": "deadline"},
    ]
    m = _build_item_id_map(_Conn(DB), "rv", a1)
    assert (m["R1"], m["R2"], m["R3"]) == ("b29b", "fdad", "d5a5")


def test_unmatched_items_are_not_linked_by_type_or_position():
    a1 = [
        {"item_id": "CR-1", "text": "검색 필터 범위", "item_type": "confirmation", "display_no": "R1"},
        {"item_id": "CR-2", "text": "영문 번역 주체", "item_type": "confirmation", "display_no": "R2"},
    ]
    m = _build_item_id_map(_Conn(DB), "rv", a1)
    assert "CR-1" not in m and "CR-2" not in m and "R2" not in m


def test_exact_ids_still_map():
    a1 = [{"item_id": "fdad", "text": "x", "item_type": "y"}]
    assert _build_item_id_map(_Conn(DB), "rv", a1)["fdad"] == "fdad"


def test_same_type_items_are_not_swapped_when_text_differs():
    db = [("a1", "function", "목록 정렬", 0, 0), ("a2", "function", "목록 필터", 0, 0)]
    a1 = [{"item_id": "X-1", "text": "목록 필터 추가", "item_type": "function"},
          {"item_id": "X-2", "text": "목록 정렬 변경", "item_type": "function"}]
    assert _build_item_id_map(_Conn(db), "rv", a1).get("X-1") is None


def test_item_added_after_storage_is_left_unlinked():
    a1 = [{"item_id": "CR-1", "text": "검색 필터", "item_type": "function"},
          {"item_id": "CR-4", "text": "새 항목", "item_type": "function"}]
    m = _build_item_id_map(_Conn(DB), "rv", a1)
    assert m["CR-1"] == "b29b" and "CR-4" not in m


def test_deleted_item_does_not_shift_others():
    a1 = [{"item_id": "CR-2", "text": "영문 번역", "item_type": "dependency"},
          {"item_id": "CR-3", "text": "요청 일정", "item_type": "deadline"}]
    m = _build_item_id_map(_Conn(DB), "rv", a1)
    assert (m["CR-2"], m["CR-3"]) == ("fdad", "d5a5")


def test_storage_order_reversed_keeps_links():
    a1 = [{"item_id": "CR-1", "text": "검색 필터", "item_type": "x"},
          {"item_id": "CR-2", "text": "영문 번역", "item_type": "x"},
          {"item_id": "CR-3", "text": "요청 일정", "item_type": "x"}]
    m = _build_item_id_map(_Conn(list(reversed(DB))), "rv", a1)
    assert (m["CR-1"], m["CR-2"], m["CR-3"]) == ("b29b", "fdad", "d5a5")


def test_ai_item_insert_keeps_agent1_order_in_created_at():
    import inspect
    from app.orchestration import backend_project_bridge as bridge
    src = inspect.getsource(bridge)
    assert "now() + (%s * interval '1 microsecond')" in src

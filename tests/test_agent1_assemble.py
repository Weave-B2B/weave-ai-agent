import re
from datetime import date

import pytest

from conftest import EVAL, jl, split_rows
from app.agents.agent1.assemble import (
    assemble,
    infer_month_end_deadline,
    locate_quote,
    normalize_explicit_estimate_items,
    normalize_optional_function_text,
    normalize_estimate_request_text,
    normalize_confirmation_items,
)
from app.agents.agent1.draft import Agent1Draft, DraftItem, DraftQuestion
from app.tools.errors import ToolInputError
from schema.schemas import Agent1Input, Agent1Output


def _input(message_text: str = "기능을 추가해주세요.") -> Agent1Input:
    """Create a small valid Agent1 request for deterministic assembler tests."""
    return Agent1Input.model_validate(
        {
            "context": {
                "project_id": "P-TEST",
                "case_id": "CASE-TEST",
                "request_revision": 1,
                "baseline_id": "BASELINE-TEST",
                "analysis_id": "ANALYSIS-TEST",
            },
            "received_at": "2026-10-28T09:00:00+09:00",
            "sender_role": "고객",
            "message_text": message_text,
        }
    )


def _item(
    text: str,
    quote: str = "기능",
    *,
    item_type: str = "function",
    intent: str = "change_request",
    inferred: bool = False,
) -> DraftItem:
    """Build one internal item draft for focused tests."""
    return DraftItem(
        item_type=item_type,
        intent=intent,
        text=text,
        quotes=[quote] if quote else [],
        inferred=inferred,
    )


def test_month_end_deadline_text_is_deterministic() -> None:
    assert infer_month_end_deadline(
        "월말 정산 때문에 급합니다.", reference_date=date(2026, 11, 2)
    ) == "월말 정산 일정상 2026-11-30까지 약 28일 이내 수정 요청으로 추정됩니다."
    assert infer_month_end_deadline("다음 주까지 검토", reference_date=date(2026, 11, 2)) == "다음 주까지 검토"


def test_month_end_deadline_uses_received_date_without_changing_source_span() -> None:
    inp = Agent1Input.model_validate(
        {
            "context": {"project_id": "P-TEST", "case_id": "CASE-DEADLINE", "request_revision": 1,
                         "baseline_id": "BASELINE-TEST", "analysis_id": "ANALYSIS-DEADLINE"},
            "received_at": "2026-11-02T09:00:00+09:00",
            "sender_role": "고객",
            "message_text": "월말 정산 때문에 급합니다.",
        }
    )
    draft = Agent1Draft(items=[_item("월말 정산 때문에 급합니다", "월말 정산 때문에 급합니다", item_type="deadline")])

    output, _ = assemble(inp, draft, feature_search=None)

    assert output.items[0].text == "월말 정산 일정상 2026-11-30까지 약 28일 이내 수정 요청으로 추정됩니다."
    assert output.items[0].spans[0].text == "월말 정산 때문에 급합니다"


def test_explicit_estimate_request_is_item_not_confirmation_question() -> None:
    inp = _input("상세페이지에 구매자 별점과 후기 기능을 추가해주세요. 견적도 부탁드립니다.")
    draft = Agent1Draft(
        items=[_item("상품 리뷰 기능 추가", "상세페이지에 구매자 별점과 후기 기능을 추가해주세요", item_type="function")],
        questions=[
            DraftQuestion(
                item_numbers=[1],
                field="estimate_scope",
                text="상품 리뷰 기능에 대한 구체적 견적 범위 확인",
                reason="원문에 견적 요청이 있으나 세부 항목 확인이 필요합니다.",
                target="pm",
                blocking=True,
                quote="견적도 부탁드립니다",
            )
        ],
    )

    normalized = normalize_explicit_estimate_items(inp, draft)
    output, _ = assemble(inp, normalized, feature_search=None)

    assert any(item.item_type == "function" and item.intent == "estimate_request" for item in output.items)
    assert output.questions == []
    legacy, _ = assemble(inp, normalized, feature_search=None, legacy_item_types=True)
    assert any(item.item_type == "question" and item.intent == "estimate_request" for item in legacy.items)


def test_confirmation_request_is_not_normalized_as_change_request() -> None:
    inp = _input(
        "상품 검색할 때 가격을 1만원~3만원으로 좁히고 브랜드도 동시에 고를 수 있게 되는 거죠? "
        "QA에서 같이 확인하려고요."
    )
    draft = Agent1Draft(
        items=[_item("가격 범위 및 브랜드 동시 선택 필터 기능", "상품 검색할 때 가격을 1만원~3만원으로")],
    )

    normalized = normalize_confirmation_items(inp, draft)
    output, _ = assemble(inp, normalized, feature_search=None)

    assert len(output.items) == 1
    assert output.items[0].item_type == "function"   # 대상(기능)은 그대로, 의도만 확인 (#183)
    assert output.items[0].intent == "confirmation"
    assert output.items[0].change_kind is None
    assert output.items[0].text == "가격 범위 및 브랜드 동시 선택 필터 기능"   # 의도만 바꾸고 LLM 문구는 덮어쓰지 않는다
    assert output.questions == []


def test_confirmation_draft_keeps_target_type() -> None:
    inp = _input("이 기능이 현재 검색 화면에서도 적용 가능한지 확인 부탁드립니다. 오픈 일정 조정이 필요한지도 확인 부탁드립니다.")
    draft = Agent1Draft(
        items=[
            DraftItem(
                item_type="function",
                intent="change_request",
                text="검색 화면 적용 가능 여부",
                quotes=["이 기능이 현재 검색 화면에서도 적용 가능한지 확인 부탁드립니다"],
                change_kind="feature_change",
            ),
            DraftItem(
                item_type="deadline",
                intent="inform",
                text="오픈 일정 — 조정 필요 여부 확인",
                quotes=["오픈 일정 조정이 필요한지도 확인 부탁드립니다"],
            ),
        ]
    )

    output, _ = assemble(inp, draft, feature_search=None)

    assert [(i.item_type, i.intent, i.change_kind) for i in output.items] == [
        ("function", "confirmation", None),
        ("deadline", "inform", None),     # 알림은 확인으로 바꾸지 않는다
    ]


def test_legacy_item_types_keep_backend_shape() -> None:
    inp = _input("필터 유지 확인 부탁드립니다. 리뷰 기능 추가해주세요. 원고는 저희가 드릴지 확인 부탁드립니다. 오픈은 12월 1일 기준입니다.")
    draft = Agent1Draft(
        items=[
            DraftItem(item_type="function", intent="confirmation", text="필터 유지 확인", quotes=["필터 유지 확인 부탁드립니다"]),
            DraftItem(item_type="function", intent="change_request", text="리뷰 기능 추가",
                      quotes=["리뷰 기능 추가해주세요"], change_kind="feature_add"),
            DraftItem(item_type="dependency", intent="confirmation", text="원고 제공 주체 확인",
                      quotes=["원고는 저희가 드릴지 확인 부탁드립니다"]),
            DraftItem(item_type="deadline", intent="inform", text="오픈 일정 — 12월 1일 기준", quotes=["오픈은 12월 1일 기준입니다"]),
            DraftItem(item_type="function", intent="status_check", text="리뷰 기능 진행 현황", inferred=True),
        ]
    )

    new, _ = assemble(inp, draft, feature_search=None)
    legacy, _ = assemble(inp, draft, feature_search=None, legacy_item_types=True)

    assert [(i.item_type, i.intent) for i in new.items] == [
        ("function", "confirmation"), ("function", "change_request"), ("dependency", "confirmation"), ("deadline", "inform"),
        ("function", "status_check"),
    ]
    assert [(i.item_type, i.intent) for i in legacy.items] == [
        ("question", "confirmation"), ("function", "change_request"), ("dependency", "constraint"), ("deadline", "constraint"),
        ("function", "status_check"),   # 옛 출력도 function
    ]


def test_estimate_request_text_is_kept_short() -> None:
    assert normalize_estimate_request_text(
        "상품 리뷰 기능 추가에 대한 구체적 견적 요청",
        "estimate_request",
    ) == "견적 요청"
    assert normalize_estimate_request_text("일반 요청", "change_request") == "일반 요청"


def test_optional_function_marker_is_rendered_as_explicit_selection() -> None:
    assert normalize_optional_function_text(
        "상품 리뷰 기능 추가 — 별점, 후기 텍스트, 사진 최대 3장(가능)"
    ) == "상품 리뷰 기능 추가 — 별점, 후기 텍스트, 사진 최대 3장(선택 사항)"
    assert normalize_optional_function_text(
        "상품 리뷰 기능 추가 — 사진 최대 3장(선택)"
    ) == "상품 리뷰 기능 추가 — 사진 최대 3장(선택 사항)"


def test_locate_quote_exact_whitespace_missing_and_empty() -> None:
    assert locate_quote("요청: 기능 추가", " 기능 ", taken=[]) == (4, 6)
    assert locate_quote("기능   추가", "기능 추가", taken=[]) == (0, 7)
    assert locate_quote("원문에 없음", "다른 내용", taken=[]) is None
    assert locate_quote("원문", " \t ", taken=[]) is None
    source = "이모지 😀와 한글 요청"
    start, end = locate_quote(source, "😀와 한글", taken=[]) or (-1, -1)
    assert source[start:end] == "😀와 한글"


def test_locate_quote_avoids_taken_occurrences_then_falls_back_to_first() -> None:
    assert locate_quote("같은 구절, 같은 구절", "같은 구절", taken=[(0, 5)]) == (7, 12)
    assert locate_quote(
        "같은 구절, 같은 구절",
        "같은 구절",
        taken=[(0, 5), (7, 12)],
    ) == (0, 5)


def test_item_ids_spans_order_unlocated_quotes_and_inferred_items() -> None:
    inp = _input("첫 부분 그리고 마지막")
    draft = Agent1Draft(
        items=[
            _item("두 구간을 포함하는 기능", "첫 부분"),
            DraftItem(
                item_type="function",
                intent="change_request",
                text="원문 근거가 없는 항목",
                quotes=["존재하지 않는 구절"],
            ),
            _item("명시적으로 추정한 항목", "첫 부분", inferred=True),
        ]
    )

    output, report = assemble(inp, draft, feature_search=None)

    assert [(item.item_id, item.display_no) for item in output.items] == [
        ("CASE-TEST-1", "R1"),
        ("CASE-TEST-2", "R2"),
        ("CASE-TEST-3", "R3"),
    ]
    assert [(span.start, span.end, span.text) for span in output.items[0].spans] == [(0, 4, "첫 부분")]
    assert output.items[1].inferred is True and output.items[1].spans == []
    assert output.items[2].inferred is True and output.items[2].spans == []
    assert report.unlocated_quotes == 1
    assert report.ungrounded_items == ["CASE-TEST-2"]


def test_disjoint_quotes_and_conflicting_intents_are_assembled() -> None:
    inp = _input("처음 요청, 나중 요청 그리고 일정은 금요일까지")
    draft = Agent1Draft(
        items=[
            DraftItem(
                item_type="function",
                intent="change_request",
                text="두 가지 기능 요청",
                quotes=["처음 요청", "나중 요청"],
            ),
            _item(
                "일정 변경",
                "일정은 금요일까지",
                item_type="deadline",
                intent="change_request",
            ),
            _item(
                "기능에 제약 의도가 지정된 항목",
                "처음 요청",
                item_type="function",
                intent="estimate_request",
            ),
        ]
    )

    output, report = assemble(inp, draft, feature_search=None)

    assert [span.text for span in output.items[0].spans] == ["처음 요청", "나중 요청"]
    assert [span.start for span in output.items[0].spans] == sorted(
        span.start for span in output.items[0].spans
    )
    assert output.items[1].intent == "change_request"   # 일정 변경 요청은 그대로 둔다 (#183)
    assert output.items[2].intent == "estimate_request"
    assert report.warnings == []


def test_questions_map_ids_basis_refs_merge_and_drop_unmapped_nonblocking() -> None:
    inp = _input("기능의 사진 수량을 알려주세요.")
    draft = Agent1Draft(
        items=[_item("사진 기능", "기능")],
        questions=[
            DraftQuestion(
                item_numbers=[1, 0, 2],
                field="photo_limit",
                text="사진 수량은 몇 개인가요?",
                reason="수량이 없습니다.",
                target="client",
                quote="사진 수량",
            ),
            DraftQuestion(
                item_numbers=[1],
                field="photo_limit",
                text="중복 질문",
                reason="같은 필드입니다.",
                target="pm",
                blocking=True,
            ),
            DraftQuestion(
                text="연결된 항목이 없는 질문",
                reason="질문에 대상이 없습니다.",
                target="pm",
            ),
        ],
    )

    output, report = assemble(inp, draft, feature_search=None)

    assert len(output.questions) == 1
    question = output.questions[0]
    assert question.question_id == "CASE-TEST-A1Q1"
    assert question.item_ids == ["CASE-TEST-1"]
    assert question.basis_refs == [f"message_text[{inp.message_text.index('사진 수량')}:{inp.message_text.index('사진 수량') + len('사진 수량')}]"]
    assert question.blocking is True
    assert question.status == "open"
    assert question.stage == "agent1"
    assert question.raised_by == "agent"
    assert output.status == "NEEDS_INPUT"
    assert report.dropped_questions == 1
    assert report.warnings == [
        "question item number out of range",
        "question item number out of range",
    ]


def test_blocking_question_without_items_is_kept_for_ambiguous_request() -> None:
    inp = _input("그거 전에 말씀드린 대로 바꿔주세요.")
    draft = Agent1Draft(
        items=[],
        questions=[
            DraftQuestion(
                text="변경할 기능과 원하는 동작을 알려주세요.",
                reason="대상이 원문에 없습니다.",
                target="pm",
                blocking=True,
                quote="그거 전에 말씀드린 대로",
            )
        ],
    )

    output, _ = assemble(inp, draft, feature_search=None)

    assert output.status == "NEEDS_INPUT"
    assert output.items == []
    assert output.questions[0].item_ids == []
    assert output.questions[0].basis_refs == [
        f"message_text[0:{len('그거 전에 말씀드린 대로')}]"
    ]


def test_questions_merge_then_limit_to_three_with_blocking_priority() -> None:
    questions = [
        DraftQuestion(
            item_numbers=[1],
            field=f"field-{index}",
            text=f"질문 {index}",
            reason="이유",
            target="pm",
        )
        for index in range(1, 5)
    ]
    questions.append(
        DraftQuestion(
            item_numbers=[1],
            field="field-5",
            text="차단 질문",
            reason="확인이 필요합니다.",
            target="pm",
            blocking=True,
        )
    )
    questions.append(
        DraftQuestion(
            item_numbers=[1],
            field="field-1",
            text="중복 질문은 첫 질문을 유지",
            reason="중복입니다.",
            target="client",
            blocking=True,
        )
    )

    output, report = assemble(
        _input("기능 추가"),
        Agent1Draft(items=[_item("기능")], questions=questions),
        feature_search=None,
    )

    assert len(output.questions) == 3
    assert [question.field for question in output.questions] == ["field-1", "field-5", "field-2"]
    assert output.questions[0].text == "질문 1"
    assert output.questions[0].blocking is True
    assert output.status == "NEEDS_INPUT"
    assert report.truncated_questions == 2


def test_empty_items_without_questions_is_ready_and_assembly_is_deterministic() -> None:
    inp = _input("안녕하세요. 일정 공유드립니다.")
    draft = Agent1Draft(items=[])

    first, first_report = assemble(inp, draft, feature_search=None)
    second, second_report = assemble(inp, draft, feature_search=None)

    assert first.status == "READY"
    assert first.items == []
    assert first.model_dump() == second.model_dump()
    assert first_report == second_report


def test_feature_candidates_only_for_function_items_and_at_most_three() -> None:
    calls: list[tuple[str, str]] = []

    def search(text: str, baseline_id: str) -> list[str]:
        calls.append((text, baseline_id))
        return ["DOC:A", "DOC:B", "DOC:C", "DOC:D"]

    inp = _input()
    draft = Agent1Draft(
        items=[
            _item("기능", "기능"),
            _item("제약", "기능", item_type="constraint", intent="inform"),
            _item("확인", "기능", item_type="function", intent="confirmation"),
        ]
    )

    output, _ = assemble(inp, draft, feature_search=search)

    assert calls == [("기능", "BASELINE-TEST")]
    assert output.items[0].feature_candidates == ["DOC:A", "DOC:B", "DOC:C"]
    assert output.items[1].feature_candidates == []
    assert output.items[2].feature_candidates == []


def test_feature_search_is_not_called_without_baseline_id() -> None:
    called = False

    def search(text: str, baseline_id: str) -> list[str]:
        nonlocal called
        called = True
        return []

    input_data = _input().model_dump()
    input_data["context"]["baseline_id"] = None
    output, _ = assemble(
        Agent1Input.model_validate(input_data),
        Agent1Draft(items=[_item("기능")]),
        feature_search=search,
    )

    assert called is False
    assert output.items[0].feature_candidates == []


def test_feature_search_input_error_propagates_unchanged() -> None:
    failure = ToolInputError("invalid baseline")

    def search(_text: str, _baseline_id: str) -> list[str]:
        raise failure

    with pytest.raises(ToolInputError) as caught:
        assemble(
            _input(),
            Agent1Draft(items=[_item("기능")]),
            feature_search=search,
        )

    assert caught.value is failure


def _new_shape(item_type: str, intent: str) -> tuple[str, str]:
    """옛 형식 gold(question·intent constraint)를 새 item_type·intent로 바꾼다 (#183)."""
    return ("function" if item_type == "question" else item_type,
            "inform" if intent == "constraint" else intent)


def _draft_from_gold(gold: dict, message_text: str) -> Agent1Draft:
    """Convert one gold result to source quotes for the assembler round-trip test."""
    item_ids = [item["item_id"] for item in gold["items"]]
    draft_items = [
        {
            "item_type": _new_shape(item["item_type"], item["intent"])[0],
            "intent": _new_shape(item["item_type"], item["intent"])[1],
            "text": item["text"],
            "quotes": [span["text"] for span in item["spans"]],
            "inferred": item.get("inferred", False),
        }
        for item in gold["items"]
    ]
    draft_questions = []
    for question in gold["questions"]:
        item_numbers = [
            item_ids.index(item_id) + 1
            for item_id in question["item_ids"]
            if item_id in item_ids
        ]
        quote = None
        for basis_ref in question["basis_refs"]:
            match = re.fullmatch(r"message_text\[(\d+):(\d+)\]", basis_ref)
            if match:
                quote = message_text[int(match.group(1)):int(match.group(2))]
                break
        draft_questions.append(
            {
                "item_numbers": item_numbers,
                "field": question["field"],
                "text": question["text"],
                "reason": question["reason"],
                "target": question["target"],
                "blocking": question["blocking"],
                "quote": quote,
            }
        )
    return Agent1Draft(items=draft_items, questions=draft_questions)


def test_dataset_agent1_gold_round_trip() -> None:
    """Validate IDs, spans, status, and item fields against all 30 gold cases."""
    inputs = {
        row["context"]["case_id"]: row
        for row in split_rows("agent1", "input")
    }
    gold_rows = split_rows("agent1", "gold")
    assert len(gold_rows) == 30
    for gold in gold_rows:
        inp = Agent1Input.model_validate(inputs[gold["context"]["case_id"]])
        draft = _draft_from_gold(gold, inp.message_text)

        assembled, _ = assemble(inp, draft, feature_search=None)
        expected = Agent1Output.model_validate(gold)

        assert assembled.status == expected.status
        assert [
            (
                item.item_id,
                item.display_no,
                item.item_type,
                item.intent,
                item.text,
                [span.model_dump() for span in item.spans],
            )
            for item in assembled.items
        ] == [
            (
                item.item_id,
                item.display_no,
                *_new_shape(item.item_type, item.intent),
                item.text,
                [span.model_dump() for span in item.spans],
            )
            for item in expected.items
        ], gold["context"]["case_id"]
        assert [
            question.model_dump(exclude={"question_id", "case_id"})
            for question in assembled.questions
        ] == [
            question.model_dump(exclude={"question_id", "case_id"})
            for question in expected.questions
        ], gold["context"]["case_id"]


def test_focused_ambiguous_question_round_trip() -> None:
    """Keep the blocking item-less question from the focused contract case."""
    rows = jl(EVAL / "contract_tests" / "focused.jsonl")
    focused = next(row for row in rows if row["fixture_id"] == "A1-AMBIGUOUS")
    inp = Agent1Input.model_validate(focused["input"])
    expected = Agent1Output.model_validate(focused["expected_output"])
    draft = _draft_from_gold(expected.model_dump(), inp.message_text)

    assembled, _ = assemble(inp, draft, feature_search=None)

    assert assembled.status == expected.status == "NEEDS_INPUT"
    assert len(assembled.questions) == 1
    assert assembled.questions[0].stage == expected.questions[0].stage
    assert assembled.questions[0].blocking == expected.questions[0].blocking
    assert assembled.questions[0].item_ids == expected.questions[0].item_ids == []


def test_change_kind_is_kept_for_function_and_dropped_for_other_types() -> None:
    message = "리뷰 기능을 추가해주세요. 월말까지 필요합니다."
    draft = Agent1Draft(
        items=[
            DraftItem(item_type="function", intent="change_request", text="리뷰 기능 추가",
                      quotes=["리뷰 기능을 추가해주세요."], change_kind="feature_add"),
            DraftItem(item_type="constraint", intent="inform", text="월말까지 필요",
                      quotes=["월말까지 필요합니다."], change_kind="feature_change"),
        ]
    )

    output, report = assemble(_input(message), draft, feature_search=None)

    assert [item.change_kind for item in output.items] == ["feature_add", None]
    assert "CASE-TEST-2: change_kind dropped for constraint/inform" in report.warnings


@pytest.mark.parametrize("source", ["그때 회의 때 말씀드린 화면을 바꿔주세요.", "지난번에 말한 기능이요."])
def test_unnamed_source_target_is_not_replaced_by_invented_normalized_name(source):
    out, _ = assemble(_input(source), Agent1Draft(items=[_item("로그인 화면 변경", source)]), feature_search=None)
    assert out.status == "NEEDS_INPUT"
    assert len(out.questions) == 1
    assert out.questions[0].field == "target_identity" and out.questions[0].blocking
    assert out.questions[0].item_ids == [out.items[0].item_id]
    assert out.questions[0].assumption_if_unknown is None


def test_named_target_with_unspecified_detail_does_not_trigger_identity_question():
    source = "회의 때 말씀드린 로그인 화면의 정렬을 바꿔주세요."
    out, _ = assemble(_input(source), Agent1Draft(items=[_item("로그인 화면 정렬 변경", source)]), feature_search=None)
    assert out.status == "READY" and out.questions == []


@pytest.mark.parametrize("answer, blocked", [("모름", True), ("예", True), ("알아서 해주세요", True),
                                             ("로그인 화면", False)])
def test_source_target_requires_a_concrete_answer(answer, blocked):
    from schema.schemas import Answer
    source = "그때 회의 때 말씀드린 화면을 바꿔주세요."
    inp = _input(source)
    draft = Agent1Draft(items=[_item("화면 변경", source)])
    first, _ = assemble(inp, draft, feature_search=None)
    inp.answers = [Answer(answer_id="a", question_id=first.questions[0].question_id,
        text=answer, answered_by="pm", answered_at="2026-12-10T12:00:00+09:00")]
    out, _ = assemble(inp, draft, feature_search=None)
    assert bool(out.questions) is blocked


def test_unknown_target_is_mapped_only_to_its_source_item_in_mixed_mail():
    source = "상품 리뷰 기능을 추가해주세요. 그때 회의 때 말씀드린 화면도 바꿔주세요."
    draft = Agent1Draft(items=[_item("상품 리뷰 기능 추가", "상품 리뷰 기능을 추가해주세요."),
                              _item("화면 변경", "그때 회의 때 말씀드린 화면도 바꿔주세요.")])
    out, _ = assemble(_input(source), draft, feature_search=None)
    assert len(out.questions) == 1 and out.questions[0].item_ids == [out.items[1].item_id]


def test_latest_unknown_target_answer_does_not_reuse_an_older_concrete_answer():
    from schema.schemas import Answer
    source = "그때 회의 때 말씀드린 화면을 바꿔주세요."
    inp, draft = _input(source), Agent1Draft(items=[_item("화면 변경", source)])
    first, _ = assemble(inp, draft, feature_search=None)
    inp.answers = [Answer(answer_id=str(n), question_id=first.questions[0].question_id,
        text=text, answered_by="pm", answered_at="2026-12-10T12:00:00+09:00")
        for n, text in enumerate(["로그인 화면", "모름"])]
    out, _ = assemble(inp, draft, feature_search=None)
    assert out.questions and out.questions[0].blocking



def test_omitted_ambiguous_source_is_not_silently_accepted_as_complete():
    source = "상품 리뷰를 추가해주세요. 그때 회의 때 말씀드린 화면도 바꿔주세요."
    out, _ = assemble(_input(source), Agent1Draft(items=[_item("상품 리뷰 추가", "상품 리뷰를 추가해주세요.")]),
                      feature_search=None)
    assert out.status == "NEEDS_INPUT" and out.questions[0].blocking
    assert out.questions[0].field == "target_identity" and out.questions[0].item_ids == []


def test_agent1_v5_prompt_keeps_policy_a_for_price_inquiries_about_changes() -> None:
    """2026-12-16 정책 A (CL-DEV-006): 변경의 가격·영향 문의는 승인 전이어도 change_request + 견적 항목,
    승인 아님·비용 검토만은 constraint/inform, estimate_only는 기존 범위 가격 문의에만 쓴다."""
    from app.agents.agent1.prompts import load_prompt
    v5 = load_prompt("a1-draft-v5")
    assert "승인·진행 요청이 아니어도 그 변경 대상을 function/change_request로" in v5
    assert "변경의 가격 문의에는 쓰지 않는다" in v5
    assert "constraint 항목(intent=inform)" in v5


def test_agent1_v6_prompt_adds_schedule_intent_for_meeting_coordination() -> None:
    """#208: 회신이 필요한 회의 일정 조율은 deadline/schedule 항목, 산출물 일정은 schedule이 아니다."""
    from app.agents.agent1.prompts import DEFAULT_PROMPT_VERSION, load_prompt
    v6 = load_prompt("a1-draft-v6")
    assert DEFAULT_PROMPT_VERSION == "a1-draft-v6"
    assert "  - schedule: 회의·미팅·방문·보고·검수 일정" in v6
    assert "산출물 일정은 schedule이 아니다" in v6
    assert "회신이 필요한 회의·미팅 일정 조율은 요청이다" in v6
    assert "요청이 아닌 메일(인사·일정 공유)은 items=[]" not in v6


def test_schedule_item_keeps_text_and_drops_change_kind() -> None:
    source = "월말 보고 회의를 수요일 10시에 하려는데 참석 가능하신지 회신 부탁드립니다."
    draft = Agent1Draft(items=[DraftItem(item_type="deadline", intent="schedule",
                                         text="월말 보고 회의 — 수요일 10시 참석 가능 여부",
                                         quotes=[source], change_kind="feature_add")])
    out, report = assemble(_input(source), draft, feature_search=None)
    item = out.items[0]
    assert (item.item_type, item.intent) == ("deadline", "schedule")
    assert item.text == "월말 보고 회의 — 수요일 10시 참석 가능 여부"   # 월말 마감 계산으로 바꾸지 않음
    assert item.change_kind is None and report.warnings


def test_schedule_item_is_not_scope_target_or_confirmation() -> None:
    from schema.schemas import is_scope_target
    source = "다음 주 회의 일정 확인해 주세요."
    draft = Agent1Draft(items=[_item("정기 회의 — 다음 주 일정 확인", source, item_type="deadline", intent="schedule")])
    out, _ = assemble(_input(source), draft, feature_search=None)
    assert out.items[0].intent == "schedule"   # 확인 표현이 있어도 confirmation으로 바꾸지 않음
    assert not is_scope_target(out.items[0])

"""Deterministically assemble an Agent1 draft into its shared output schema."""

import calendar
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from pydantic import ValidationError

from app.agents.agent1.protection import Evidence
from app.agents.agent1.draft import Agent1Draft, DraftItem
from app.agents.base import AgentFailure
from schema.schemas import Agent1Input, Agent1Output, AgentError, Item, Question, Span
from app.agents.gaps import gaps_from_output
from app.agents.target_guard import ensure_target_questions


@dataclass
class AssembleReport:
    """Summarize deterministic assembly decisions without source text."""

    unlocated_quotes: int = 0
    ungrounded_items: list[str] = field(default_factory=list)
    dropped_questions: int = 0
    truncated_questions: int = 0
    warnings: list[str] = field(default_factory=list)


FeatureSearch = Callable[[str, str], list[str]]


def normalize_optional_function_text(text: str) -> str:
    """Render optional request wording consistently without turning it into a requirement."""
    normalized = text.replace("(가능)", "(선택 사항)")
    normalized = normalized.replace("(선택)", "(선택 사항)")
    normalized = normalized.replace(" 가능하게", " 선택 사항으로")
    normalized = normalized.replace(" 가능하면", " 선택 사항으로")
    return normalized


def explicit_estimate_phrase(text: str) -> str | None:
    """Return the explicit estimate phrase found in source text, if any."""
    for phrase in ("견적 요청", "견적 부탁", "견적도 부탁", "견적", "비용 산출"):
        if phrase in text:
            return phrase
    return None


def normalize_estimate_request_text(text: str, intent: str) -> str:
    """Keep explicit estimate requests short regardless of LLM draft wording."""
    if intent == "estimate_request":
        return "견적 요청"
    return text


CONFIRMATION_MARKERS = (
    "되는 거죠",
    "맞나요",
    "맞죠",
    "확인 부탁",
    "확인해 주세요",
    "확인해주세요",
    "가능한가요",
    "가능한 건가요",
    "확인하려고요",
)

CONDITIONAL_FOLLOWUP_MARKERS = (
    "포함인지 확인",
    "안 되면 추가",
    "범위 밖이면 추가",
    "없으면 추가",
)


# 확인 표현이 있으면 confirmation으로 바꿀 수 있는 의도 (결함·견적·알림은 그대로)
CONFIRMABLE_INTENTS = frozenset({"change_request", "confirmation", "status_check", "estimate_only"})
# 기능을 바꾸지 않는 기능 항목 의도: change_kind·기능 후보를 붙이지 않고, 옛 출력 형식에서는 question으로 내보낸다
# (옛 v4에서 question이던 확인·견적 항목과 새 알림·일정 조율 항목. status_check·estimate_only는 옛 출력도 function)
NON_CHANGE_INTENTS = frozenset({"confirmation", "estimate_request", "inform", "schedule"})


def to_legacy_item(item: Item) -> Item:
    """백엔드·화면이 intent를 저장하기 전까지 쓰는 옛 출력 형식 (#183).

    기능 확인·견적·알림 항목은 question, 일정·조건·의존 항목의 intent는 constraint로 내보낸다.
    """
    if item.item_type == "function" and item.intent in NON_CHANGE_INTENTS:
        return item.model_copy(update={"item_type": "question", "change_kind": None, "feature_candidates": []})
    if item.item_type in {"deadline", "constraint", "dependency"} and item.intent != "constraint":
        return item.model_copy(update={"intent": "constraint"})
    return item


def is_confirmation_request(text: str) -> bool:
    """Recognize questions asking to confirm existing behavior or scope."""
    return any(marker in text for marker in CONFIRMATION_MARKERS)


def normalize_confirmation_items(inp: Agent1Input, draft: Agent1Draft) -> Agent1Draft:
    """Normalize only confirmation evidence instead of converting every item in a mixed email."""
    if not is_confirmation_request(inp.message_text):
        return draft.model_copy(deep=True)

    normalized = draft.model_copy(deep=True)
    for item in normalized.items:
        if item.intent in {"defect", "issue_report"}:
            continue
        if item.intent == "estimate_request":
            continue

        evidence_parts = [item.text, *item.quotes]
        evidence = " ".join(part for part in evidence_parts if part)
        item_is_confirmation = is_confirmation_request(evidence)

        if not item_is_confirmation and len(normalized.items) == 1:
            item_is_confirmation = True

        if item_is_confirmation and item.intent in CONFIRMABLE_INTENTS:
            # item_type(대상)은 그대로 두고 intent만 확인으로 맞춘다. 문구는 LLM 결과를 유지한다(#183).
            item.intent = "confirmation"
            item.change_kind = None
            if any(marker in inp.message_text for marker in CONDITIONAL_FOLLOWUP_MARKERS):
                item.conditional_followup = inp.message_text.strip()

    filtered_questions = []
    for question in normalized.questions:
        question_text = " ".join(
            part for part in (
                question.text,
                question.reason,
                question.field or "",
                question.quote or "",
            ) if part
        )
        if not is_confirmation_request(question_text):
            filtered_questions.append(question)
    normalized.questions = filtered_questions
    return normalized


def normalize_explicit_estimate_items(inp: Agent1Input, draft: Agent1Draft) -> Agent1Draft:
    """Convert an explicit estimate request from a question draft into a request item."""
    estimate_phrase = explicit_estimate_phrase(inp.message_text)
    normalized = draft.model_copy(deep=True)
    if estimate_phrase is None:
        return normalized

    if not any(item.intent == "estimate_request" for item in normalized.items):
        start = inp.message_text.find(estimate_phrase)
        quote = inp.message_text[start:] if start >= 0 else estimate_phrase
        normalized.items.append(
            DraftItem(
                item_type="function",
                intent="estimate_request",
                text="견적 요청",
                quotes=[quote],
                inferred=False,
            )
        )

    filtered_questions = []
    for question in normalized.questions:
        question_text = " ".join(
            part for part in (
                question.text,
                question.reason,
                question.field or "",
                question.quote or "",
            ) if part
        )
        if explicit_estimate_phrase(question_text) is None:
            filtered_questions.append(question)
    normalized.questions = filtered_questions
    return normalized


def infer_month_end_deadline(text: str, reference_date: date | None = None) -> str:
    """Add a safe, deterministic month-end deadline to recognized urgency text."""
    if not any(marker in text for marker in ("월말", "말일", "당월", "월말 정산")):
        return text

    current_date = reference_date or date.today()
    month_end = current_date.replace(day=calendar.monthrange(current_date.year, current_date.month)[1])
    days_until_month_end = max(0, (month_end - current_date).days)
    return (
        f"월말 정산 일정상 {month_end.isoformat()}까지 약 {days_until_month_end}일 이내 "
        "수정 요청으로 추정됩니다."
    )


def locate_quote(
    message_text: str,
    quote: str,
    *,
    taken: list[tuple[int, int]],
) -> tuple[int, int] | None:
    """Find an exact or whitespace-insensitive quote without fuzzy matching."""
    normalized_quote = quote.strip()
    if not normalized_quote:
        return None

    candidates = _exact_matches(message_text, normalized_quote)
    if not candidates:
        candidates = _whitespace_matches(message_text, normalized_quote)
    if not candidates:
        return None
    return next(
        (
            candidate
            for candidate in candidates
            if not any(_overlaps(candidate, used) for used in taken)
        ),
        candidates[0],
    )


TITLE_MAX_LENGTH = 20


def _title(raw: str | None) -> str | None:
    """목록용 제목: 공백을 한 칸으로 줄이고 공백 포함 20자를 넘으면 자른다. 비면 None."""
    text = " ".join((raw or "").split())
    return text[:TITLE_MAX_LENGTH].rstrip() or None


def assemble(
    inp: Agent1Input,
    draft: Agent1Draft,
    *,
    feature_search: FeatureSearch | None,
    reference_date: date | None = None,
    legacy_item_types: bool = False,
    evidence: Evidence | None = None,
) -> tuple[Agent1Output, AssembleReport]:
    """Build and validate Agent1Output using only input and structured draft."""
    report = AssembleReport()
    draft = normalize_explicit_estimate_items(inp, draft)
    draft = normalize_confirmation_items(inp, draft)
    if reference_date is None:
        try:
            reference_date = date.fromisoformat(inp.received_at.strip()[:10])
        except (TypeError, ValueError):
            reference_date = date.today()
    items: list[Item] = []
    taken: list[tuple[int, int]] = []
    case_id = inp.context.case_id

    for number, draft_item in enumerate(draft.items, start=1):
        item_id = f"{case_id}-{number}"
        inferred = draft_item.inferred
        spans: list[Span] = []
        if not inferred:
            for quote in draft_item.quotes:
                location = (evidence.locate(quote) if evidence else
                            locate_quote(inp.message_text, quote, taken=taken))
                if location is None:
                    report.unlocated_quotes += 1
                    continue
                start, end = location
                spans.append(
                    Span(
                        start=start,
                        end=end,
                        text=(evidence.original if evidence else inp.message_text)[start:end],
                    )
                )
            spans.sort(key=lambda span: span.start)
            if not spans:
                inferred = True
                report.ungrounded_items.append(item_id)
            taken.extend((span.start, span.end) for span in spans)

        intent = draft_item.intent

        change_kind = None
        if draft_item.item_type == "function" and intent not in NON_CHANGE_INTENTS:
            change_kind = draft_item.change_kind
        elif draft_item.change_kind is not None:
            report.warnings.append(f"{item_id}: change_kind dropped for {draft_item.item_type}/{intent}")

        if draft_item.item_type == "deadline" and intent != "schedule":  # 회의 일정은 월말 마감 계산 대상 아님
            item_text = infer_month_end_deadline(draft_item.text, reference_date)
        elif draft_item.item_type == "function":
            item_text = normalize_optional_function_text(draft_item.text)
        else:
            item_text = normalize_estimate_request_text(draft_item.text, intent)

        feature_candidates: list[str] = []
        if (
            draft_item.item_type == "function"
            and intent not in NON_CHANGE_INTENTS
            and feature_search is not None
            and inp.context.baseline_id is not None
        ):
            feature_candidates = feature_search(
                draft_item.text,
                inp.context.baseline_id,
            )[:3]

        action, target_item_id = _resolve_action(inp, draft_item, item_id, report)

        items.append(
            Item(
                item_id=item_id,
                case_id=case_id,
                display_no=f"R{number}",
                item_type=draft_item.item_type,
                intent=intent,
                text=item_text,
                spans=spans,
                source="ai",
                feature_candidates=feature_candidates,
                inferred=inferred,
                conditional_followup=(
                    draft_item.conditional_followup
                    or next(
                        (
                            quote
                            for quote in draft_item.quotes
                            if any(marker in quote for marker in CONDITIONAL_FOLLOWUP_MARKERS)
                        ),
                        None,
                    )
                ),
                change_kind=change_kind,
                action=action,
                target_item_id=target_item_id,
            )
        )

    if legacy_item_types:
        items = [to_legacy_item(item) for item in items]
    questions = _assemble_questions(inp, draft, items, report, evidence)
    status = "NEEDS_INPUT" if any(q.blocking and q.status == "open" for q in questions) else "READY"
    payload = {
        "context": inp.context.model_dump(),
        "questions": [question.model_dump() for question in questions],
        "error": None,
        "status": status,
        "items": [item.model_dump() for item in items],
        "duplicates": [],
        "summary": (draft.summary or "").strip() or None,
        "title": _title(draft.title),
    }
    try:
        output = ensure_target_questions(inp, Agent1Output.model_validate(payload))
        output.gaps = gaps_from_output("agent1", output)
        return output, report
    except ValidationError as exc:
        paths = [
            ".".join(str(part) for part in error["loc"]) or "$"
            for error in exc.errors(include_input=False, include_url=False)
        ]
        raise _assembly_failure(paths) from None


def _resolve_action(inp: Agent1Input, draft_item, item_id: str, report: AssembleReport) -> tuple[str | None, str | None]:
    """회신 분석의 action·대상 번호를 검증한다. 첫 메일(기존 항목 없음)은 null, 번호가 틀리면 new로 내린다."""
    if not inp.existing_items:
        return None, None
    if draft_item.action == "new":
        return "new", None
    number = draft_item.target_item_no
    if number is None or not 1 <= number <= len(inp.existing_items):
        report.warnings.append(f"{item_id}: {draft_item.action} target invalid, treated as new")
        return "new", None
    return draft_item.action, inp.existing_items[number - 1].item_id


def _assemble_questions(
    inp: Agent1Input,
    draft: Agent1Draft,
    items: list[Item],
    report: AssembleReport,
    evidence: Evidence | None = None,
) -> list[Question]:
    """Map, merge, limit, and validate draft questions."""
    case_id = inp.context.case_id
    item_ids = [item.item_id for item in items]
    merged: list[dict[str, Any]] = []
    merged_by_key: dict[tuple[str | None, tuple[str, ...]], dict[str, Any]] = {}

    for draft_question in draft.questions:
        mapped_item_ids: list[str] = []
        for number in draft_question.item_numbers:
            if 1 <= number <= len(item_ids):
                mapped_id = item_ids[number - 1]
                if mapped_id not in mapped_item_ids:
                    mapped_item_ids.append(mapped_id)
            else:
                report.warnings.append("question item number out of range")

        if not mapped_item_ids and not draft_question.blocking:
            report.dropped_questions += 1
            continue

        basis_refs: list[str] = []
        if draft_question.quote is not None:
            location = (evidence.locate(draft_question.quote) if evidence else
                        locate_quote(inp.message_text, draft_question.quote, taken=[]))
            if location is not None:
                basis_refs.append(f"message_text[{location[0]}:{location[1]}]")
            else:
                report.unlocated_quotes += 1

        key = (draft_question.field, tuple(mapped_item_ids))
        existing = merged_by_key.get(key)
        if existing is not None:
            existing["blocking"] = existing["blocking"] or draft_question.blocking
            continue

        question_data = {
            "case_id": case_id,
            "stage": "agent1",
            "raised_by": "agent",
            "item_ids": mapped_item_ids,
            "field": draft_question.field,
            "text": draft_question.text,
            "reason": draft_question.reason,
            "choices": draft_question.choices,
            "assumption_if_unknown": draft_question.assumption_if_unknown,
            "basis_refs": basis_refs,
            "target": draft_question.target,
            "blocking": draft_question.blocking,
            "status": "open",
        }
        merged_by_key[key] = question_data
        merged.append(question_data)

    if len(merged) > 3:
        selected = sorted(
            enumerate(merged),
            key=lambda entry: (not entry[1]["blocking"], entry[0]),
        )[:3]
        report.truncated_questions = len(merged) - len(selected)
        merged = [question for _, question in selected]

    return [
        Question(question_id=f"{case_id}-A1Q{number}", **question_data)
        for number, question_data in enumerate(merged, start=1)
    ]


def _exact_matches(text: str, quote: str) -> list[tuple[int, int]]:
    """Return all exact quote matches, including overlapping occurrences."""
    matches: list[tuple[int, int]] = []
    start = 0
    while True:
        index = text.find(quote, start)
        if index < 0:
            return matches
        matches.append((index, index + len(quote)))
        start = index + 1


def _whitespace_matches(text: str, quote: str) -> list[tuple[int, int]]:
    """Map whitespace-insensitive matches back to original string offsets."""
    source_chars = [(index, char) for index, char in enumerate(text) if not char.isspace()]
    source_flat = "".join(char for _, char in source_chars)
    quote_flat = "".join(char for char in quote if not char.isspace())
    if not quote_flat:
        return []

    matches: list[tuple[int, int]] = []
    start = 0
    while True:
        index = source_flat.find(quote_flat, start)
        if index < 0:
            return matches
        last_index = index + len(quote_flat) - 1
        matches.append((source_chars[index][0], source_chars[last_index][0] + 1))
        start = index + 1


def _overlaps(first: tuple[int, int], second: tuple[int, int]) -> bool:
    """Return whether two half-open source ranges overlap."""
    return first[0] < second[1] and second[0] < first[1]


def _assembly_failure(paths: list[str]) -> AgentFailure:
    """Create a safe retryable assembly error containing field paths only."""
    return AgentFailure(
        AgentError(
            code="OUTPUT_INVALID",
            message=f"Agent1 output validation failed: {', '.join(paths[:10])}",
            stage="agent1",
            retryable=True,
        )
    )

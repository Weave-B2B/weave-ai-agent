"""User-visible activity for local prototype cases and production run progress."""
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import logging
from threading import Event, Lock, Thread
import time
from typing import Callable, Optional
from uuid import uuid4

from app.tools.trace import tool_activity

log = logging.getLogger(__name__)

_DOC_TYPE_LABELS = {
    "contract": "계약서",
    "sow": "과업지시서(SOW)",
    "functional_spec": "기능명세서",
    "quote": "견적서",
    "change_order": "변경합의서",
    "approval_evidence": "승인 근거 문서",
    "other": "참고 문서",
}


def format_doc_type_label(doc_type: Optional[str]) -> str:
    return _DOC_TYPE_LABELS.get((doc_type or "").strip().lower(), "계약 문서")


def _looks_like_doc_code(value: str) -> bool:
    import re
    s = (value or "").strip()
    if not s:
        return True
    if re.fullmatch(r"[0-9a-fA-F-]{32,36}", s):
        return True
    return bool(re.fullmatch(r"[A-Za-z]{2,6}(?:-[A-Za-z0-9.]+)+", s))


def format_doc_display_name(doc_meta: Optional[dict], fallback_id: str = "") -> tuple[str, str]:
    """Return (short_prose_label, badge_document_name) using Korean doc type when title is a code/UUID."""
    doc_type_label = format_doc_type_label((doc_meta or {}).get("doc_type"))
    title = " ".join(str((doc_meta or {}).get("title") or "").split())
    if not title or _looks_like_doc_code(title):
        badge = f"{doc_type_label} ({title})" if title and title != doc_type_label else doc_type_label
        return doc_type_label, badge
    if doc_type_label != "계약 문서" and doc_type_label not in title:
        return title, f"{doc_type_label} · {title}"
    return title, title

_current = ContextVar("supervisor_progress", default=None)
_parent = ContextVar("supervisor_progress_parent", default=None)
_TOOLS = {
    "list_baseline_docs": ("문서 목록 확인", "기준선의 문서 목록을 확인하고 있습니다"),
    "search_docs": ("계약 문서 검색", "계약 문서에서 관련 조항을 검색하고 있습니다"),
    "get_section": ("조항 원문 확인", "관련 조항의 원문을 확인하고 있습니다"),
    "verify_quote": ("인용 검증", "인용과 원문이 일치하는지 확인하고 있습니다"),
    "get_schedule": ("계약 일정 조회", "계약 일정과 변경 이력을 조회하고 있습니다"),
    "calc_cost": ("금액 계산", "공수와 단가를 적용해 금액을 계산하고 있습니다"),
}

_reporter: ContextVar[Optional["RunProgressReporter"]] = ContextVar("run_progress_reporter", default=None)
_scope: ContextVar[dict] = ContextVar("run_progress_scope", default={})

_ALLOWED_ARGS_KEYS = frozenset({
    "query", "document_name", "section_name", "issue_key", "repository",
    "pr_number", "item_label", "stage_label", "scope_label", "parent_stage_id",
})
_ALLOWED_RESULT_KEYS = frozenset({
    "count", "document_name", "section_name", "issue_key", "repository",
    "pr_number", "verified", "matched_count", "action", "md", "amount",
    "attempt", "item_label", "parent_stage_id",
})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _truncate_text(value: object, max_len: int = 80) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


def _sanitize_summary(raw: Optional[dict], allowed_keys: frozenset[str]) -> Optional[dict]:
    if not isinstance(raw, dict) or not raw:
        return None
    out = {}
    for key, val in raw.items():
        if key not in allowed_keys or val is None:
            continue
        if isinstance(val, bool):
            out[key] = val
        elif isinstance(val, (int, float)):
            out[key] = val
        else:
            limit = 100 if key in ("document_name", "section_name", "repository") else 80
            cleaned = _truncate_text(val, limit)
            if cleaned:
                out[key] = cleaned
    return out or None


class RunProgressReporter:
    """Thread-safe, non-blocking buffered emitter for AI orchestration progress events."""

    def __init__(
        self,
        sender: Optional[Callable[[list[dict]], None]],
        *,
        run_id: str,
        flush_interval: float = 0.35,
        max_batch: int = 50,
    ) -> None:
        self._sender = sender
        self._run_id = str(run_id)
        self._flush_interval = max(0.05, float(flush_interval))
        self._max_batch = max(1, int(max_batch))
        self._lock = Lock()
        self._buffer: list[dict] = []
        self._seq = 0
        self._stop = Event()
        self._wake = Event()
        self._closed = False
        self._thread: Optional[Thread] = None
        if sender is not None:
            self._thread = Thread(target=self._loop, name=f"run-progress-{self._run_id[:8]}", daemon=True)
            self._thread.start()

    @property
    def run_id(self) -> str:
        return self._run_id

    def next_sequence(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def enqueue(self, event: dict) -> None:
        if self._sender is None:
            return
        should_wake = False
        with self._lock:
            if self._closed:
                return
            self._buffer.append(event)
            if len(self._buffer) >= self._max_batch:
                should_wake = True
        if should_wake:
            self._wake.set()

    def _drain(self) -> list[dict]:
        with self._lock:
            if not self._buffer:
                return []
            batch = list(self._buffer)
            self._buffer.clear()
            return batch

    def _send_safe(self, batch: list[dict]) -> None:
        if not batch or self._sender is None:
            return
        for idx in range(0, len(batch), self._max_batch):
            chunk = batch[idx : idx + self._max_batch]
            try:
                self._sender(chunk)
            except Exception:
                log.debug("진행 이벤트 배치 전송 생략(run=%s count=%d)", self._run_id, len(chunk), exc_info=True)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=self._flush_interval)
            self._wake.clear()
            batch = self._drain()
            if batch:
                self._send_safe(batch)

    def flush(self) -> None:
        batch = self._drain()
        if batch:
            self._send_safe(batch)

    def close(self, timeout: float = 1.5) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._stop.set()
        self._wake.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self.flush()


def current_progress_reporter() -> Optional[RunProgressReporter]:
    return _reporter.get()


def current_progress_scope() -> dict:
    return dict(_scope.get())


@contextmanager
def use_progress_reporter(reporter: Optional[RunProgressReporter]):
    token = _reporter.set(reporter)
    try:
        yield reporter
    finally:
        _reporter.reset(token)
        if reporter is not None:
            reporter.close()


@contextmanager
def progress_scope(**updates):
    prev = _scope.get()
    merged = {**prev, **{k: v for k, v in updates.items() if v is not None}}
    token = _scope.set(merged)
    try:
        yield merged
    finally:
        _scope.reset(token)


def emit_progress(
    event_type: str,
    message: str,
    *,
    icon_type: str = "analysis",
    status: str = "running",
    tool_name: Optional[str] = None,
    tool_call_id: Optional[str] = None,
    args_summary: Optional[dict] = None,
    result_summary: Optional[dict] = None,
    duration_ms: Optional[int] = None,
    stage_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    agent_execution_id: Optional[str] = None,
    attempt: Optional[int] = None,
) -> Optional[dict]:
    reporter = _reporter.get()
    if reporter is None:
        return None
    scope = _scope.get()
    resolved_stage = stage_id or scope.get("stage_id") or "accepted"
    resolved_agent = agent_id or scope.get("agent_id") or "supervisor"
    resolved_exec = agent_execution_id or scope.get("agent_execution_id")
    resolved_attempt = int(attempt if attempt is not None else scope.get("attempt") or 1)
    item_label = scope.get("item_label")
    parent_stage_id = scope.get("parent_stage_id")

    merged_args = dict(args_summary or {})
    if item_label and "item_label" not in merged_args:
        merged_args["item_label"] = item_label
    if parent_stage_id and "parent_stage_id" not in merged_args:
        merged_args["parent_stage_id"] = parent_stage_id

    merged_res = dict(result_summary or {})
    if parent_stage_id and "parent_stage_id" not in merged_res and not merged_args.get("parent_stage_id"):
        merged_res["parent_stage_id"] = parent_stage_id

    event = {
        "event_id": uuid4().hex,
        "run_id": reporter.run_id,
        "stage_id": str(resolved_stage),
        "agent_id": str(resolved_agent),
        "agent_execution_id": str(resolved_exec) if resolved_exec else None,
        "attempt": resolved_attempt,
        "tool_call_id": str(tool_call_id) if tool_call_id else None,
        "event_type": str(event_type),
        "icon_type": str(icon_type),
        "tool_name": str(tool_name) if tool_name else None,
        "status": str(status),
        "sequence": reporter.next_sequence(),
        "occurred_at": _now_iso(),
        "args_summary": _sanitize_summary(merged_args, _ALLOWED_ARGS_KEYS),
        "result_summary": _sanitize_summary(merged_res, _ALLOWED_RESULT_KEYS),
        "message": _truncate_text(message, 300),
        "duration_ms": int(round(duration_ms)) if duration_ms is not None else None,
    }
    reporter.enqueue(event)
    return event


@contextmanager
def progress_tool_call(
    tool_name: str,
    start_message: str,
    *,
    icon_type: str = "search",
    args_summary: Optional[dict] = None,
    done_message: Optional[str | Callable[[dict], str]] = None,
    done_icon_type: Optional[str] = None,
    error_message: Optional[str] = None,
    event_prefix: str = "tool",
):
    """Emit paired tool_start / tool_done / tool_error events sharing tool_call_id."""
    call_id = uuid4().hex
    started = time.perf_counter()
    emit_progress(
        f"{event_prefix}_start",
        start_message,
        icon_type=icon_type,
        status="running",
        tool_name=tool_name,
        tool_call_id=call_id,
        args_summary=args_summary,
    )
    outcome: dict = {"result_summary": None, "message": None, "icon_type": done_icon_type or icon_type}
    try:
        yield outcome
    except BaseException:
        duration_ms = round((time.perf_counter() - started) * 1000)
        emit_progress(
            f"{event_prefix}_error",
            error_message or f"{tool_name} 조회·처리 중 오류가 발생했어요.",
            icon_type=icon_type,
            status="failed",
            tool_name=tool_name,
            tool_call_id=call_id,
            args_summary=args_summary,
            duration_ms=duration_ms,
        )
        raise
    else:
        duration_ms = round((time.perf_counter() - started) * 1000)
        res_summary = outcome.get("result_summary")
        if callable(done_message):
            msg = done_message(res_summary or {})
        else:
            msg = outcome.get("message") or done_message or start_message
        emit_progress(
            f"{event_prefix}_done",
            msg,
            icon_type=outcome.get("icon_type") or icon_type,
            status="completed",
            tool_name=tool_name,
            tool_call_id=call_id,
            args_summary=args_summary,
            result_summary=res_summary,
            duration_ms=duration_ms,
        )


class CaseProgress:
    def __init__(self, events=()):
        self._lock = Lock()
        self._events = deque(events, maxlen=200)
        self._seq = self._events[-1]["seq"] if self._events else 0

    def _record(self, **fields):
        with self._lock:
            self._seq += 1
            self._events.append({"seq": self._seq, **fields})
            return self._seq

    def start(self, agent, title):
        _parent.set(self._record(kind="step", agent=agent, title=title))

    def after(self, seq=0):
        with self._lock:
            return [event for event in self._events if event["seq"] > seq]

    def _tool_event(self, name, phase, result=None):
        parent = _parent.get()
        if parent is None or name not in _TOOLS:
            return
        label, title = _TOOLS[name]
        detail = {"kind": "tool", "parent_seq": parent, "tool": name, "phase": phase}
        if phase == "start":
            self._record(**detail, label=label, title=title)
        elif phase == "done":
            self._record(**detail, matches=len(result) if name == "search_docs" else None)
        elif phase == "error":
            self._record(**detail)

    @contextmanager
    def capture(self):
        progress_token = _current.set(self)
        parent_token = _parent.set(None)
        tool_token = tool_activity.set(self._tool_event)
        try:
            yield
        finally:
            tool_activity.reset(tool_token)
            _parent.reset(parent_token)
            _current.reset(progress_token)


def record_activity(agent, title):
    progress = _current.get()
    if progress is not None:
        progress.start(agent, title)

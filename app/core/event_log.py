"""실행 이벤트 추적 로거 (WEAVE-23).

- 7종 이벤트(job, decision, step, question, state, llm, tool)를 1줄 JSON으로 기록한다.
- 로컬 직접 실행은 파일(JSONL), Docker·K8s는 stdout으로 출력해 Alloy→Loki에서 바로 조회한다.
- 기록 실패(디스크 오류, 직렬화 예외 등)가 발생해도 본 분석 흐름을 절대 중단시키지 않는다.
"""
from __future__ import annotations

import itertools
import json
import re
import sys
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.core.config import settings

SCHEMA_VERSION = "1"

event_run_id: ContextVar[str | None] = ContextVar("event_run_id", default=None)
event_operation_id: ContextVar[str | None] = ContextVar("event_operation_id", default=None)
event_attempt: ContextVar[int] = ContextVar("event_attempt", default=1)

_seq_counter = itertools.count(1)
_write_lock = threading.Lock()
_failure_count = 0
_test_sinks: list[Callable[[dict[str, Any]], None]] = []

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def get_failure_count() -> int:
    """테스트·모니터링용: 이벤트 기록 중 삼킨 예외 횟수를 반환한다."""
    return _failure_count


def reset_failure_count() -> None:
    global _failure_count
    _failure_count = 0


@contextmanager
def event_context(
    *,
    run_id: str | None = None,
    operation_id: str | None = None,
    attempt: int | None = None,
):
    """현재 실행 컨텍스트(ContextVar)에 run_id, operation_id, attempt를 바인딩한다."""
    tokens: list[tuple[ContextVar, Any]] = []
    if run_id is not None:
        tokens.append((event_run_id, event_run_id.set(run_id)))
    if operation_id is not None:
        tokens.append((event_operation_id, event_operation_id.set(operation_id)))
    if attempt is not None:
        tokens.append((event_attempt, event_attempt.set(attempt)))
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


@contextmanager
def capture_events():
    """테스트용: 컨텍스트 동안 발행되는 모든 이벤트를 리스트로 수집한다."""
    captured: list[dict[str, Any]] = []

    def _sink(record: dict[str, Any]) -> None:
        captured.append(record)

    with _write_lock:
        _test_sinks.append(_sink)
    try:
        yield captured
    finally:
        with _write_lock:
            if _sink in _test_sinks:
                _test_sinks.remove(_sink)


def _current_otel_ids() -> tuple[str | None, str | None]:
    try:
        from opentelemetry import trace  # type: ignore

        span = trace.get_current_span()
        if span is None:
            return None, None
        ctx = span.get_span_context()
        if ctx is None or not ctx.is_valid:
            return None, None
        return format(ctx.trace_id, "032x"), format(ctx.span_id, "016x")
    except Exception:
        return None, None


def error_payload(exc: BaseException) -> dict[str, Any]:
    """상위 계층에서 메시지를 추상화하더라도 원본 예외 타입과 메시지를 보존한다."""
    payload: dict[str, Any] = {
        "raw_error_type": type(exc).__name__,
        "raw_message": str(exc),
    }
    err_obj = getattr(exc, "error", None)
    if err_obj is not None:
        code = getattr(err_obj, "code", None)
        msg = getattr(err_obj, "message", None)
        if code is not None:
            payload["error_code"] = str(code)
        if msg is not None:
            payload["error_detail"] = str(msg)
    for attr in ("code", "stage", "status_code"):
        val = getattr(exc, attr, None)
        if val is not None and attr not in payload:
            payload[attr] = val
    return payload


def truncate_payload(value: Any, max_chars: int | None = None) -> Any:
    """llm 원문 토글 및 길이 제한 정책에 따라 payload를 정리한다."""
    if not settings.event_log_include_llm_payload:
        return None
    if value is None:
        return None
    limit = settings.event_log_llm_payload_max_chars if max_chars is None else max_chars
    if limit <= 0:
        return value
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return value
    return f"{text[:limit]}... [truncated, total={len(text)}]"


def _safe_run_filename(run_id: str | None) -> str:
    if not run_id:
        return "unscoped.jsonl"
    cleaned = _SAFE_FILENAME_RE.sub("_", run_id.strip())
    return f"{cleaned or 'unscoped'}.jsonl"


def _write_record(record: dict[str, Any]) -> None:
    line = json.dumps(record, ensure_ascii=False, default=str)
    sink = settings.event_log_sink
    if sink == "none":
        return
    if sink == "stdout":
        with _write_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()
        return
    # file sink
    log_dir = Path(settings.event_log_dir)
    target = log_dir / _safe_run_filename(record.get("run_id"))
    with _write_lock:
        log_dir.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fp:
            fp.write(line + "\n")


def emit_event(
    event_type: str,
    data: dict[str, Any] | None = None,
    *,
    run_id: str | None = None,
    operation_id: str | None = None,
    attempt: int | None = None,
) -> None:
    """실행 이벤트를 1줄 JSON으로 기록한다. 실패해도 예외를 전파하지 않는다."""
    global _failure_count
    try:
        resolved_run_id = run_id if run_id is not None else event_run_id.get()
        resolved_op_id = operation_id if operation_id is not None else event_operation_id.get()
        resolved_attempt = attempt if attempt is not None else event_attempt.get()
        trace_id, span_id = _current_otel_ids()

        record: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "type": event_type,
            "ts": datetime.now(timezone.utc).isoformat(),
            "seq": next(_seq_counter),
            "attempt": resolved_attempt,
            "run_id": resolved_run_id,
            "operation_id": resolved_op_id,
            "trace_id": trace_id,
            "data": data or {},
        }
        if span_id is not None:
            record["span_id"] = span_id

        with _write_lock:
            sinks = list(_test_sinks)
        for test_sink in sinks:
            test_sink(record)

        if not settings.event_log_enabled:
            return

        _write_record(record)
    except Exception:
        _failure_count += 1

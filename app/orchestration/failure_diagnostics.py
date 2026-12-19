"""Persist structural diagnostics, never exception inputs, response bodies or locals.

Free-form exception messages (notably Pydantic/HTTP errors) often contain customer
documents and credentials. Use typed summaries and stack locations instead.
"""
import re
import traceback
from datetime import datetime, timezone
from uuid import uuid4

from app.core.config import settings

_SCHEMA_FIELDS = frozenset("items estimates lines totals pricing role grade md amount status context meta result_id item_id rate_card_id plan_detail work_activity source error needs documents quantity unit unit_price hours days cost description target_item_ids response output input".split())


def _identifier(value, fallback="unknown"):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_./:<>=-]{1,180}", value) else fallback


def failure_diagnostic(error: Exception) -> dict:
    chain, seen = [], set()
    cause = error
    while cause is not None and id(cause) not in seen and len(chain) < 6:
        seen.add(id(cause))
        chain.append(cause)
        cause = cause.__cause__ or (None if cause.__suppress_context__ else cause.__context__)
    root = chain[-1]
    status = getattr(root, "status_code", None)
    if status is None:
        status = getattr(getattr(root, "response", None), "status_code", None)
    http_status = status if type(status) is int and 100 <= status <= 599 else None
    message = "입력값 보호를 위해 원본 예외 메시지는 표시하지 않습니다. 예외 종류와 발생 위치를 확인해 주세요."
    from app.agents.agent2.dlp_errors import Agent2Hold, MESSAGES
    if isinstance(error, Agent2Hold) and error.diagnostic_code in MESSAGES:
        message = f"[{error.diagnostic_code}] {MESSAGES[error.diagnostic_code]}"
    validation = []
    # Pydantic's str(error) and msg/input/ctx can contain whole documents. Keep
    # only the error code and schema location, excluding dynamic dictionary keys.
    from pydantic import ValidationError
    if isinstance(root, ValidationError):
        message = "구조화된 데이터의 스키마 검증에 실패했습니다."
        for entry in root.errors(include_url=False, include_context=False, include_input=False)[:20]:
            location = [x if type(x) is int else x if x in _SCHEMA_FIELDS else "[field]" for x in entry["loc"][:12]]
            validation.append({"type": _identifier(entry["type"]), "location": location})
    elif http_status is not None:
        message = f"외부 API 요청이 HTTP {http_status} 오류로 실패했습니다."
    shared_conflicts = getattr(error, "shared_work_conflicts", None) or getattr(root, "shared_work_conflicts", None)
    agent_err_code = getattr(error, "diagnostic_code", None) or getattr(getattr(error, "error", None), "code", None)
    if agent_err_code == "SHARED_WORK_CONFLICT" or shared_conflicts:
        message = "공유 작업(shared_work_key) 정의 또는 필드 값이 일치하지 않습니다."
        for conflict in (shared_conflicts or [])[:20]:
            for field in conflict.get("fields", [])[:12]:
                validation.append({"type": "shared_work_conflict", "location": ["shared_works", "[key]", _identifier(field)]})
    frames = []
    # No source lines, absolute host paths, locals, request/response content.
    for frame in traceback.extract_tb(root.__traceback__)[-20:]:
        path = frame.filename.replace("\\", "/")
        relative = next((path.split(marker, 1)[1] for marker in ("/app/", "/schema/") if marker in path), None)
        filename = ("app/" if "/app/" in path else "schema/") + relative if relative else path.rsplit("/", 1)[-1]
        frames.append({"file": _identifier(filename), "function": _identifier(frame.name), "line": frame.lineno})
    return {
        "schemaVersion": 1, "diagnosticId": uuid4().hex,
        "occurredAt": datetime.now(timezone.utc).isoformat(),
        "provider": _identifier(settings.llm_provider), "model": _identifier(settings.llm_model),
        "exceptionType": _identifier(type(error).__name__),
        "rootCauseType": _identifier(type(root).__name__), "message": message,
        "httpStatus": http_status, "exceptionChain": [_identifier(type(e).__name__) for e in chain],
        "validationErrors": validation, "frames": frames,
        "messagePolicy": "STRUCTURAL_ONLY",
    }

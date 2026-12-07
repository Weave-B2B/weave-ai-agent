"""도구 호출 로그: result_id·도구·입출력 해시·시각·성공 여부 (EVALUATION.md '도구 출처').

'totals_source=calc_cost' 문자열만으로는 실제 호출을 증명할 수 없으므로 호출을 기록한다.
프롬프트 전문·개인정보는 남기지 않고 해시만 남긴다.
"""
import functools
import hashlib
import json
import time
from contextvars import ContextVar

from app.core.event_log import emit_event, error_payload

current_result_id: ContextVar[str | None] = ContextVar("current_result_id", default=None)
tool_activity: ContextVar = ContextVar("tool_activity", default=None)


def _h(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]


def traced(name: str, version: str = "1"):
    def deco(fn):
        @functools.wraps(fn)
        def wrap(*a, **kw):
            started = time.perf_counter()
            rec: dict = {
                "result_id": current_result_id.get(),
                "tool": name,
                "version": version,
                "in": _h([a, kw]),
                "ok": False,
            }
            activity = tool_activity.get()
            if activity is not None:
                activity(name, "start")
            try:
                out = fn(*a, **kw)
                rec["out"], rec["ok"] = _h(out), True
                if activity is not None:
                    activity(name, "done", out)
                return out
            except BaseException as exc:
                rec.update(error_payload(exc))
                raise
            finally:
                rec["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
                emit_event("tool", rec)
                if activity is not None and not rec["ok"]:
                    activity(name, "error")
        return wrap
    return deco

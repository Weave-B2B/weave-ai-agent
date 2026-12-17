"""Role-routed clients and provider-attempt accounting, evaluation only.

No credentials, runtime settings or network client are created on import.
The caller must supply a transport and an approved, verified pricing/cap plan.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import threading
from time import monotonic, perf_counter, sleep

from .budget import BudgetStop, token_cost

MODELS = {"luna": "gpt-6-luna", "terra": "gpt-6.1-terra", "sol": "gpt-6.2-sol"}
CANDIDATES = {"agent3": {"luna", "terra"}, "supervisor": set(MODELS),
              "gate": set(MODELS), "writer": {"luna", "terra"}, "search": {"luna"}}
E2E_CANDIDATES = {**CANDIDATES, "agent1": set(MODELS), "agent2": set(MODELS)}
TOOL_ROLES = {"plan_evidence_search": "search", "write_pm_questions": "writer",
              "choose_next_action": "supervisor", "submit_impact": "agent3",
              "decide_clarification": "gate", "write_confirmed_questions": "writer"}
ROLE_ALLOWED_TOOLS = {
    "agent1": {"submit_items"},
    "agent2": {"submit_search_plan", "choose_next_action", "choose_next_actions", "submit_judgment"},
    "agent3": {"submit_impact", "choose_activity_lookup"},
    "supervisor": {"choose_next_action"},
    "gate": {"decide_clarification"},
    "writer": {"write_pm_questions", "write_confirmed_questions"},
    "search": {"plan_evidence_search"},
}


class SingleAttemptTransport:
    """Explicit future-use transport: redirects, implicit retries and env proxies off.

    Construction does not send HTTP. No CLI constructs this transport or reads a key.
    Test doubles must declare single_attempt=True and never perform real I/O.
    """
    single_attempt = True

    def __init__(self):
        import httpx
        self.client = httpx.Client(transport=httpx.HTTPTransport(retries=0),
                                   follow_redirects=False, trust_env=False, timeout=50)

    def post(self, url, **kw):
        if url != "https://api.openai.com/v1/responses":
            raise BudgetStop("transport endpoint outside pilot")
        from .dependencies import provider_attempt
        with provider_attempt():
            return self.client.post(url, **kw)

    def close(self):
        self.client.close()


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class RoleRouter:
    """Existing Clarifier uses one llm; route each known tool to a distinct client."""
    def __init__(self, clients):
        self.clients = dict(clients)
        if not set(self.clients) <= set(CANDIDATES):
            raise ValueError("unsupported or excluded role")

    def complete_structured(self, **kwargs):
        role = TOOL_ROLES.get(kwargs.get("tool_name"))
        if role not in self.clients:
            raise BudgetStop("unconfigured evaluation tool; no fallback")
        return self.clients[role].complete_structured(**kwargs)


@dataclass(frozen=True)
class AttemptPlan:
    stage: str
    role: str
    model: str
    stage_krw: str
    max_attempts: int
    input_ceiling: int
    output_ceiling: int
    input_usd: str
    output_usd: str
    fx: str
    multiplier: str
    effort: str | None = None
    settle_input_usd: str | None = None
    settle_output_usd: str | None = None
    allow_upstream: bool = False

    def __post_init__(self):
        from decimal import Decimal
        allowed_roles = E2E_CANDIDATES if self.allow_upstream else CANDIDATES
        if self.role not in allowed_roles or self.model not in allowed_roles[self.role]:
            raise ValueError("role/model excluded")
        if any(type(v) is not int or v <= 0 for v in
               (self.max_attempts, self.input_ceiling, self.output_ceiling)):
            raise ValueError("verified positive limits required")
        if self.effort not in {None, "none", "low", "medium", "high", "xhigh", "max"}:
            raise ValueError("unknown effort")
        self.reserve_cost(self.input_ceiling, self.output_ceiling)
        si = self.settle_input_usd if self.settle_input_usd is not None else self.input_usd
        so = self.settle_output_usd if self.settle_output_usd is not None else self.output_usd
        self.settle_cost(self.input_ceiling, self.output_ceiling)
        if Decimal(str(si)) > Decimal(str(self.input_usd)) or Decimal(str(so)) > Decimal(str(self.output_usd)):
            raise ValueError("settlement rate cannot exceed reservation rate")

    def cost(self, i, o):
        return token_cost(i, o, input_usd=self.input_usd, output_usd=self.output_usd,
                          fx=self.fx, multiplier=self.multiplier)

    def reserve_cost(self, i, o):
        return self.cost(i, o)

    def settle_cost(self, i, o):
        return token_cost(
            i, o,
            input_usd=self.settle_input_usd if self.settle_input_usd is not None else self.input_usd,
            output_usd=self.settle_output_usd if self.settle_output_usd is not None else self.output_usd,
            fx=self.fx,
            multiplier=self.multiplier,
        )


_QUOTA_CODES = {"insufficient_quota", "billing_hard_limit_reached", "usage_limit_reached", "billing_not_active"}
_QUOTA_TYPES = {"insufficient_quota", "billing_limit_exceeded"}
_QUOTA_PHRASES = (
    "insufficient quota",
    "exceeded your current quota",
    "billing hard limit",
    "spending limit",
    "credit balance",
)


def _parse_reset_duration(raw):
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    total = 0.0
    matched = False
    for value, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", text):
        matched = True
        num = float(value)
        if unit == "ms":
            total += num / 1000.0
        elif unit == "s":
            total += num
        elif unit == "m":
            total += num * 60.0
        elif unit == "h":
            total += num * 3600.0
    return total if matched else None


def _extract_http_diagnostics(response):
    """Extract non-secret response metadata/error details. Never reads request auth headers."""
    status_code = getattr(response, "status_code", None)
    raw_headers = getattr(response, "headers", None) or {}
    headers = {str(k).lower(): str(v) for k, v in raw_headers.items()}
    request_id = headers.get("x-request-id") or headers.get("request-id")
    retry_after = headers.get("retry-after")
    ratelimit = {k: v for k, v in headers.items() if k.startswith("x-ratelimit-")}
    diag = {
        "status_code": status_code,
        "request_id": request_id,
        "retry_after": retry_after,
        "ratelimit": ratelimit,
        "error_code": None,
        "error_type": None,
        "error_message": None,
        "has_usage": False,
    }
    if status_code is not None and status_code >= 400:
        body = None
        try:
            body = response.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            diag["has_usage"] = isinstance(body.get("usage"), dict) and bool(body.get("usage"))
            err = body.get("error") if isinstance(body.get("error"), dict) else {}
            diag["error_code"] = err.get("code") or body.get("code")
            diag["error_type"] = err.get("type") or body.get("type")
            msg = err.get("message") or body.get("message")
            if msg is not None:
                diag["error_message"] = str(msg)[:500]
            if not diag["request_id"]:
                diag["request_id"] = err.get("request_id") or body.get("request_id")
        else:
            raw_text = getattr(response, "text", None)
            if isinstance(raw_text, str) and raw_text.strip():
                diag["error_message"] = raw_text.strip()[:300]
    return diag


def _classify_http_error(status_code, diag):
    code = (diag.get("error_code") or "").strip().lower()
    etype = (diag.get("error_type") or "").strip().lower()
    msg = (diag.get("error_message") or "").strip().lower()
    if code in _QUOTA_CODES or etype in _QUOTA_TYPES or any(p in msg for p in _QUOTA_PHRASES):
        return "QUOTA_EXHAUSTED"
    if status_code == 429:
        return "TRANSIENT_RATE_LIMIT"
    if status_code in {500, 502, 503, 504}:
        return "TRANSIENT_SERVER_ERROR"
    return "NON_RETRYABLE_HTTP_ERROR"


class RatePacer:
    """Thread-safe per-model inter-call pacing and header-driven cooldown."""

    def __init__(self, min_intervals=None, *, sleeper=sleep, clock=monotonic, max_proactive_wait_sec=15.0):
        self.min_intervals = dict(min_intervals or {})
        self.sleeper = sleeper
        self.clock = clock
        self.max_proactive_wait_sec = float(max_proactive_wait_sec)
        self._lock = threading.Lock()
        self._next_allowed = {}

    def before_call(self, model_key):
        with self._lock:
            now = self.clock()
            target = self._next_allowed.get(model_key, now)
            wait = max(0.0, target - now)
        if wait > 0:
            self.sleeper(wait)
        with self._lock:
            interval = float(self.min_intervals.get(model_key, 0.0))
            if interval > 0:
                self._next_allowed[model_key] = max(self._next_allowed.get(model_key, 0.0), self.clock() + interval)

    def after_response(self, model_key, diag):
        rl = diag.get("ratelimit") or {}
        waits = []
        rem_req = rl.get("x-ratelimit-remaining-requests")
        if rem_req is not None:
            try:
                if int(rem_req) <= 1:
                    parsed = _parse_reset_duration(rl.get("x-ratelimit-reset-requests"))
                    if parsed is not None:
                        waits.append(parsed)
            except ValueError:
                pass
        rem_tok = rl.get("x-ratelimit-remaining-tokens")
        if rem_tok is not None:
            try:
                if int(rem_tok) < 12000:
                    parsed = _parse_reset_duration(rl.get("x-ratelimit-reset-tokens"))
                    if parsed is not None:
                        waits.append(parsed)
            except ValueError:
                pass
        if waits:
            delay = min(self.max_proactive_wait_sec, max(waits))
            if delay > 0:
                with self._lock:
                    self._next_allowed[model_key] = max(self._next_allowed.get(model_key, 0.0), self.clock() + delay)

    def on_rate_limit(self, model_key, delay_sec):
        with self._lock:
            self._next_allowed[model_key] = max(self._next_allowed.get(model_key, 0.0), self.clock() + max(0.0, float(delay_sec)))


class SavedResponseTransport:
    """Offline no-network transport replaying previously recorded OpenAI responses."""

    single_attempt = True

    def __init__(self, attempts):
        self.calls = 0
        self._by_hash = {}
        self._ordered = []
        for row in attempts:
            if isinstance(row, dict) and row.get("status") == "ok" and isinstance(row.get("response"), dict):
                self._ordered.append(row["response"])
                if row.get("request_hash"):
                    self._by_hash.setdefault(row["request_hash"], []).append(row["response"])

    def post(self, url, *, headers=None, json=None):
        self.calls += 1
        req_hash = digest(json)
        data = None
        if self._by_hash.get(req_hash):
            data = self._by_hash[req_hash].pop(0)
        elif len(self._ordered) >= self.calls:
            data = self._ordered[self.calls - 1]
        if data is None:
            raise BudgetStop(f"no saved provider response for request_hash={req_hash}")
        from types import SimpleNamespace
        return SimpleNamespace(status_code=200, headers={}, json=lambda d=data: d, raise_for_status=lambda: None)


class GuardedPost:
    """Inject into OpenAIResponsesLlm(client=...). Accounts at HTTP attempt boundary.

    input_ceiling MUST be a verified provider upper bound for all accepted inputs
    (e.g. model context limit); a heuristic token estimate is not a hard bound.
    Use a no-retry, no-redirect transport, no other paid tools. The ledger keeps
    unknown reservations even on failure or process crash. Never log headers.
    """
    def __init__(self, transport, ledger, plan, traces, *, approved=False,
                 pacer=None, max_rate_limit_retries=0, backoff_base_sec=5.0,
                 max_backoff_sec=65.0, sleeper=sleep):
        self.transport, self.ledger, self.plan, self.traces = transport, ledger, plan, traces
        self.approved = approved
        self.failed = False
        self.pacer = pacer
        self.max_rate_limit_retries = int(max_rate_limit_retries)
        self.backoff_base_sec = float(backoff_base_sec)
        self.max_backoff_sec = float(max_backoff_sec)
        self.sleeper = sleeper

    def _finish_trace(self, row, started):
        row["latency_ms"] = round((perf_counter() - started) * 1000)
        if hasattr(self.traces, "finish"):
            self.traces.finish(row)

    def post(self, url, *, headers, json):
        p = self.plan
        if not self.approved or self.failed:
            raise BudgetStop("paid attempt not approved or previous attempt failed")
        if getattr(self.transport, "single_attempt", False) is not True:
            self.failed = True
            raise BudgetStop("explicit no-retry/no-redirect transport required")
        if url != "https://api.openai.com/v1/responses" or json.get("model") != MODELS[p.model]:
            self.failed = True
            raise BudgetStop("unexpected endpoint/model")
        if json.get("store") is not False or json.get("tools") or json.get("stream"):
            self.failed = True
            raise BudgetStop("unexpected request capabilities")
        allowed = {"model", "instructions", "input", "store", "max_output_tokens", "text", "reasoning"}
        if not set(json) <= allowed:
            self.failed = True
            raise BudgetStop("unapproved request field or processing tier")
        cap = json.get("max_output_tokens")
        if type(cap) is not int or not 0 < cap <= p.output_ceiling:
            self.failed = True
            raise BudgetStop("output cap not approved")
        body = dict(json)
        # Omission means project-configured 'auto', which could be a costly tier.
        body["service_tier"] = "default"
        if p.effort is not None:
            body["reasoning"] = {"effort": p.effort}
        elif "reasoning" in body:
            self.failed = True
            raise BudgetStop("unexpected reasoning setting")
        # Validate serializability BEFORE reserving, so malformed requests cannot
        # strand a reservation outside the attempt's try/finally.
        request_hash = digest(body)
        maximum = p.reserve_cost(p.input_ceiling, cap)

        for attempt_idx in range(self.max_rate_limit_retries + 1):
            if self.pacer is not None:
                self.pacer.before_call(p.model)
            try:
                key = self.ledger.reserve(stage=p.stage, role=p.role, maximum=maximum,
                                          stage_krw=p.stage_krw, max_attempts=p.max_attempts,
                                          allow_upstream=p.allow_upstream)
            except Exception:
                self.failed = True
                raise
            row = {"attempt_id": key, "role": p.role, "model": MODELS[p.model],
                   "effort": p.effort, "request": body, "request_hash": request_hash,
                   "reserved_micro_krw": maximum, "retry_attempt": attempt_idx,
                   "pricing_rates": {
                       "reserve_input_usd": p.input_usd, "reserve_output_usd": p.output_usd,
                       "settle_input_usd": p.settle_input_usd or p.input_usd,
                       "settle_output_usd": p.settle_output_usd or p.output_usd,
                       "fx": p.fx, "multiplier": p.multiplier,
                   }}
            self.traces.append(row)
            started = perf_counter()
            settled = False
            finished = False
            try:
                response = self.transport.post(url, headers=headers, json=body)
                diag = _extract_http_diagnostics(response)
                status_code = diag.get("status_code")
                if status_code is not None and status_code >= 400:
                    classification = _classify_http_error(status_code, diag)
                    row["http_error"] = diag
                    row["error_classification"] = classification
                    if not diag.get("has_usage"):
                        self.ledger.settle(key, 0)
                        settled = True
                        row["cost_micro_krw"] = 0
                    if classification == "QUOTA_EXHAUSTED":
                        self.failed = True
                        self.ledger.stop()
                        row["status"] = "error"
                        raise BudgetStop(
                            f"provider quota/limit exhausted (status={status_code}, "
                            f"code={diag.get('error_code')}, type={diag.get('error_type')}, "
                            f"request_id={diag.get('request_id')})"
                        )
                    if classification in {"TRANSIENT_RATE_LIMIT", "TRANSIENT_SERVER_ERROR"} and settled:
                        row["status"] = "rate_limited" if status_code == 429 else "transient_http_error"
                        if attempt_idx < self.max_rate_limit_retries:
                            retry_after = _parse_reset_duration(diag.get("retry_after")) or 0.0
                            reset_req = _parse_reset_duration((diag.get("ratelimit") or {}).get("x-ratelimit-reset-requests")) or 0.0
                            reset_tok = _parse_reset_duration((diag.get("ratelimit") or {}).get("x-ratelimit-reset-tokens")) or 0.0
                            exp_delay = min(self.max_backoff_sec, self.backoff_base_sec * (2 ** attempt_idx))
                            delay = min(self.max_backoff_sec, max(exp_delay, retry_after, reset_req, reset_tok))
                            row["retry_delay_sec"] = round(delay, 3)
                            self._finish_trace(row, started)
                            finished = True
                            if self.pacer is not None:
                                self.pacer.on_rate_limit(p.model, delay)
                            self.sleeper(delay)
                            continue
                    if settled and classification == "NON_RETRYABLE_HTTP_ERROR":
                        self.ledger.stop()
                    response.raise_for_status()
                response.raise_for_status()
                if diag.get("ratelimit") or diag.get("request_id"):
                    row["http_meta"] = {"request_id": diag.get("request_id"), "ratelimit": diag.get("ratelimit")}
                if self.pacer is not None:
                    self.pacer.after_response(p.model, diag)
                data = response.json()
                row["response"] = data
                if data.get("model") != MODELS[p.model]:
                    raise BudgetStop("actual model not confirmed")
                if data.get("service_tier") != "default":
                    raise BudgetStop("actual standard processing tier not confirmed")
                usage = data["usage"]
                i, o = usage["input_tokens"], usage["output_tokens"]
                actual = p.settle_cost(i, o)
                cached = (usage.get("input_tokens_details") or {}).get("cached_tokens")
                reasoning = (usage.get("output_tokens_details") or {}).get("reasoning_tokens")
                for v, bound in ((cached, i), (reasoning, o)):
                    if v is not None and (type(v) is not int or not 0 <= v <= bound):
                        raise BudgetStop("invalid usage details")
                row.update(usage={"input_tokens": i, "output_tokens": o,
                                  "cached_input_tokens": cached, "reasoning_tokens": reasoning},
                           cost_micro_krw=actual)
                self.ledger.settle(key, actual)
                settled = True
                if i > p.input_ceiling or o > cap:
                    self.ledger.unknown(key)
                    raise BudgetStop("provider token bound exceeded")
                row["status"] = "ok"
                return response
            except BaseException as exc:
                self.failed = True
                if not settled:
                    self.ledger.unknown(key)
                row.setdefault("status", "error")
                row["error_type"] = type(exc).__name__
                raise
            finally:
                if not finished:
                    self._finish_trace(row, started)


def build_client(*, transport, ledger, plan, traces, api_key, approved=False,
                 pacer=None, max_rate_limit_retries=0, backoff_base_sec=5.0,
                 max_backoff_sec=65.0, sleeper=sleep):
    """Explicit injection only; does not create an unguarded HTTP client."""
    from app.llm.openai_responses import OpenAIResponsesLlm
    guard = GuardedPost(
        transport, ledger, plan, traces, approved=approved,
        pacer=pacer, max_rate_limit_retries=max_rate_limit_retries,
        backoff_base_sec=backoff_base_sec, max_backoff_sec=max_backoff_sec, sleeper=sleeper,
    )
    class BoundClient(OpenAIResponsesLlm):
        def complete_structured(self, **kwargs):
            tool_name = kwargs.get("tool_name")
            allowed = ROLE_ALLOWED_TOOLS.get(plan.role, set())
            is_allowed = (plan.allow_upstream and plan.role in {"agent1", "agent2"} and tool_name in allowed) or (
                TOOL_ROLES.get(tool_name) == plan.role
            )
            if not is_allowed:
                guard.failed = True
                raise BudgetStop("tool does not belong to approved role; upstream calls forbidden")
            return super().complete_structured(**kwargs)
    return BoundClient(model_id=MODELS[plan.model], api_key=api_key,
                       client=guard, max_tokens=plan.output_ceiling), guard

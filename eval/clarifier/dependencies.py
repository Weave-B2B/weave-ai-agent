"""Serial, process-local frozen dependency scope; never changes files/settings.

Replay uses the existing quote guards and calculation finalizers. Calculator
misses stay missing; generated model amounts are never accepted or computed here.
"""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
import atexit
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
from unittest.mock import patch
from contextvars import ContextVar

from .run import FixtureUnavailable

DEFAULT_CALC_CLASSPATH_FILE = Path(__file__).resolve().parents[3] / "weave-backend" / "build" / "calculation-fixture-classpath.txt"


class BackendBridgeCalculator:
    """Thread-safe persistent bridge to weave-backend's compiled Java PricingCalculator."""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._cache_path = None
        self._cache = {}
        atexit.register(self.close)

    @staticmethod
    def _java_bin():
        java_home = os.environ.get("JAVA_HOME")
        if java_home:
            candidate = Path(java_home) / "bin" / "java"
            if candidate.exists():
                return str(candidate)
        return shutil.which("java") or "/usr/bin/java"

    @staticmethod
    def _classpath_file():
        env_path = os.environ.get("WEAVE_CALC_CLASSPATH_FILE")
        return Path(env_path) if env_path else DEFAULT_CALC_CLASSPATH_FILE

    def is_available(self):
        cp_file = self._classpath_file()
        java_bin = self._java_bin()
        return cp_file.exists() and bool(java_bin and Path(java_bin).exists())

    def set_cache_path(self, path):
        if path is None:
            return
        p = Path(path)
        with self._lock:
            self._cache_path = p
            if p.exists():
                try:
                    loaded = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        self._cache.update(loaded.get("responses") if isinstance(loaded.get("responses"), dict) else loaded)
                except Exception:
                    pass

    def _ensure_proc(self):
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        cp = self._classpath_file().read_text(encoding="utf-8").strip()
        self._proc = subprocess.Popen(
            [self._java_bin(), "-cp", cp, "com.weave.estimate.calc.CalculationFixtureBridge"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        return self._proc

    def calculate(self, key, request, calendar):
        with self._lock:
            if key in self._cache:
                return deepcopy(self._cache[key])
            canonical = deepcopy(request)
            canonical["lines"] = [{**line, "key": f"L{n + 1}"} for n, line in enumerate(canonical["lines"])]
            payload = json.dumps({"request": canonical, "calendar": calendar}, ensure_ascii=False)
            for _ in range(2):
                proc = self._ensure_proc()
                try:
                    proc.stdin.write(payload + "\n")
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    if not line:
                        raise EOFError("CalculationFixtureBridge closed stdout")
                    parsed = json.loads(line)
                    break
                except Exception:
                    self._terminate_unlocked()
            else:
                raise RuntimeError("CalculationFixtureBridge failed to respond")
            self._cache[key] = parsed
            if self._cache_path is not None:
                self._cache_path.parent.mkdir(parents=True, exist_ok=True)
                self._cache_path.write_text(
                    json.dumps({"producer": "weave-backend CalculationFixtureBridge", "responses": self._cache},
                               ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            return deepcopy(parsed)

    def _terminate_unlocked(self):
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def close(self):
        with self._lock:
            self._terminate_unlocked()


_BACKEND_BRIDGE = BackendBridgeCalculator()


def configure_calc_cache(path):
    _BACKEND_BRIDGE.set_cache_path(path)

_PROVIDER_ATTEMPT = ContextVar("clarifier_provider_attempt", default=False)


@contextmanager
def provider_attempt():
    token = _PROVIDER_ATTEMPT.set(True)
    try:
        yield
    finally:
        _PROVIDER_ATTEMPT.reset(token)


@contextmanager
def provider_only_network():
    """Only the explicit no-retry provider transport can open a connection."""
    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex
    def permitted(method):
        def call(*a, **kw):
            if not _PROVIDER_ATTEMPT.get():
                raise FixtureUnavailable("network outside guarded provider attempt")
            return method(*a, **kw)
        return call
    with patch.object(socket.socket, "connect", permitted(connect)), patch.object(socket.socket, "connect_ex", permitted(connect_ex)):
        yield


@contextmanager
def no_network():
    def denied(*a, **kw):
        raise FixtureUnavailable("network is disabled in offline evaluation")
    with patch.object(socket.socket, "connect", denied), patch.object(socket.socket, "connect_ex", denied):
        yield


@contextmanager
def frozen_dependencies(fixture, events):
    from app.core.config import settings
    from app.kb import loader
    from app.agents.agent2 import guards
    from app.agents.agent3 import agent, prompts, effort, workflow, orchestration
    from app.orchestration import preflight, run_supervisor
    from app.tools import impact_workbook, doc_tools, calc_cost, calc_pricing, fixture_calculation, backend_calc
    from app.tools.backend_calc import BackendCalcError
    from app.tools.errors import ToolInputError
    from .dataset import sha256

    version = fixture["prompt_version"]
    if sha256(prompts.PROMPT_DIR / f"{version}.txt") != fixture["prompt_sha256"]:
        raise FixtureUnavailable("A3 prompt drift")
    raw = fixture["agent3_input"]
    cards = {raw["rate_card_id"]: fixture["rate_card"]}
    checks = {(r["doc_id"], r["section_id"], r["quote"]): r["verified"] for r in fixture["quote_checks"]}
    def verify(quote, doc_id, section_id):
        key = (doc_id, section_id, quote)
        if key not in checks:
            raise FixtureUnavailable("unrecorded quote verification")
        return {"verified": checks[key]}

    class Calculator(fixture_calculation.FixtureCalcClient):
        def _request(self, body):
            card = cards.get(self.rate_card_id)
            if card is None:
                raise ToolInputError(f"unknown rate_card_id {self.rate_card_id}")
            rows = body.get("lines")
            if not isinstance(rows, list) or any(not isinstance(x, dict) or x.get("role") is None or x.get("md") is None
                                                 or isinstance(x.get("md"), bool) for x in rows):
                raise ToolInputError("lines require role and numeric md")
            policy_cfg = fixture["calc_policy"]
            rates = deepcopy(card.get("rates") or {})
            for role_rows in (card.get("grade_rates") or {}).values():
                for row in role_rows:
                    rr_id = row.get("role_rate_id")
                    if rr_id:
                        rates[rr_id] = {k: v for k, v in row.items() if k not in ("role_rate_id", "grade")}
            lines = []
            for n, x in enumerate(rows):
                item = {"key": x.get("key") or f"L{n + 1}", "role": x["role"], "md": x["md"]}
                if "billable" in x:
                    item["billable"] = x["billable"]
                if x.get("role_rate_id"):
                    item["role_rate_id"] = x["role_rate_id"]
                lines.append(item)
            return {
                "rate_card": {"id": self.rate_card_id, "hours_per_md": card.get("hours_per_md"), "rates": rates},
                "lines": lines,
                "adjustments": body.get("adjustments") or {"expenses_state": "NOT_ENTERED"},
                "policy": {key: policy_cfg[key] for key in ("status", "hours_per_md", "vat", "contingency") if key in policy_cfg},
                "previous": body.get("previous"),
            }

        def _lookup(self, request, calendar):
            key = fixture_calculation.fixture_key(request, calendar)
            if key in fixture["calculation_responses"]:
                events.append({"tool": "calculator_snapshot", "input_hash": key, "status": "ok"})
                return fixture_calculation.replay_response(request, calendar, fixture["calculation_responses"])
            if _BACKEND_BRIDGE.is_available():
                bridge_resp = _BACKEND_BRIDGE.calculate(key, request, calendar)
                fixture["calculation_responses"][key] = deepcopy(bridge_resp)
                events.append({"tool": "calculator_backend_bridge", "input_hash": key, "status": "ok"})
                return fixture_calculation.replay_response(request, calendar, fixture["calculation_responses"])
            events.append({"tool": "calculator_snapshot", "input_hash": key, "status": "missing"})
            return fixture_calculation.replay_response(request, calendar, fixture["calculation_responses"])

        def labor_totals(self, body):
            try:
                return super().labor_totals(body)
            except BackendCalcError:
                # A fixture miss is an evaluation dependency shortage, never a
                # fabricated amount. The existing finalizer creates a question.
                return {"status": "NEEDS_INPUT", "missing": ["evaluation_calculation_snapshot"], "totals": None}

    def calculator(card_id):
        if card_id not in cards:
            raise ToolInputError("unrecorded evaluation rate card")
        return Calculator(card_id)

    def policy(card=None):
        if prompts.uses_wbs_estimation(version):
            return {"mode": "wbs", "prompt_version": version, "system": prompts.load_prompt(version)}
        return deepcopy(fixture["effort_rules"])

    def workbook_source(project_id):
        if project_id != raw["context"]["project_id"]:
            raise FixtureUnavailable("workbook project outside snapshot")
        return deepcopy((fixture["workbook"] or {}).get("source"))

    def workbook_reader(project_id, *, expected_source=None):
        source = workbook_source(project_id) or {}
        if expected_source is not None and (source.get("documentVersionId") != expected_source.get("document_version_id")
                                             or source.get("sha256") != expected_source.get("sha256")):
            raise impact_workbook.ImpactWorkbookChanged("pinned workbook differs from frozen snapshot")
        return deepcopy(fixture["workbook"])

    with ExitStack() as stack:
        # Always restore every process-local override, including on exceptions.
        for key, value in {"supervisor_clarifier_enabled": True, "supervisor_draft_mode": True,
                           "event_log_enabled": False, "work_activity_source": "fake"}.items():
            stack.enter_context(patch.object(settings, key, value))
        for module in (loader, preflight, guards, agent, workflow, orchestration, run_supervisor):
            for name, value in {"baselines": fixture["baselines"], "documents": fixture["documents"], "rate_cards": cards}.items():
                if hasattr(module, name):
                    stack.enter_context(patch.object(module, name, lambda v=value: deepcopy(v)))
        stack.enter_context(patch.object(loader, "calc_policy", lambda: deepcopy(fixture["calc_policy"])))
        stack.enter_context(patch.object(preflight, "superseded_by", lambda k: fixture["superseded_baselines"].get(k)))
        stack.enter_context(patch.object(guards, "verify_quote", verify))
        stack.enter_context(patch.object(doc_tools, "verify_quote", verify))
        for module in (agent, effort):
            stack.enter_context(patch.object(module, "load_effort_rules", lambda: deepcopy(fixture["effort_rules"])))
        for module in (agent, run_supervisor, workflow):
            if hasattr(module, "prompt_version_for_card"):
                stack.enter_context(patch.object(module, "prompt_version_for_card", lambda _: version))
        # agent.PLAN_SYSTEM may have been imported under another .env prompt.
        stack.enter_context(patch.object(agent, "PLAN_SYSTEM", prompts.load_prompt(version)))
        stack.enter_context(patch.object(agent, "PROMPT_VERSION", version))
        for module in (run_supervisor, orchestration):
            stack.enter_context(patch.object(module, "effort_standard", policy))
        stack.enter_context(patch.object(impact_workbook, "load_workbook", workbook_reader))
        stack.enter_context(patch.object(impact_workbook, "current_source", workbook_source))
        stack.enter_context(patch.object(calc_cost, "calculation_client", calculator))
        stack.enter_context(patch.object(calc_pricing, "calculation_client", calculator))
        # Snapshot validation imports this factory at call time. Use the same
        # Backend Java-backed calculator, never a bypass or live service call.
        stack.enter_context(patch.object(backend_calc, "calculation_client", calculator))
        yield

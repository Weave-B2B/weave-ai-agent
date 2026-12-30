"""유료 실행 안전장치. 이 파일을 불러오는 것만으로는 네트워크 연결이나 키 조회가 일어나지 않는다.

eval/clarifier의 공용 장부와 클라이언트는 고치지 않고, 이 평가에 필요한 차이만 여기서 덧붙인다.
"""
from contextvars import ContextVar
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from uuid import uuid4
import json
import os
import sqlite3
import threading

from app.orchestration.run_state import InvalidStateTransition
from eval.clarifier.budget import BudgetStop, Ledger, micro_krw
from eval.clarifier.clients import SingleAttemptTransport, digest

ROOT = Path(__file__).resolve().parents[2]
PRODUCTION_READ_TIMEOUT_SEC = 180   # app/core/config.py llm_read_timeout_sec 기본값과 같다
CAP_KRW = 35000                      # 전체 상한. 2026-12-24 사용자 승인으로 30,000원에서 올림
PARALLEL_ITEMS = 4                  # app/agents/agent2/agent.py ThreadPoolExecutor(max_workers=4)
current_role = ContextVar("selection_role", default=None)


class Reached(BaseException):
    """평가할 지점까지 왔다. 운영의 except Exception에 잡히지 않도록 BaseException을 쓴다."""


class ExperimentCap(InvalidStateTransition):
    """실험용 호출 제한. 운영의 40회 한도와 같은 위치에서 같은 종류의 예외로 올라간다."""


class Limits:
    """역할별·전체 호출 제한. 모델 호출 직전(admit)에 막아 운영 한도와 같은 경로를 타게 한다."""

    def __init__(self, ledger, limits, known_roles=()):
        self.ledger, self.limits = ledger, dict(limits)
        self.count, self.admitted = {}, {}
        self.blocked, self.refused = [], []
        self.lock = threading.Lock()
        if any(k not in {*known_roles, "total"} or type(v) is not int or v < 1 for k, v in self.limits.items()):
            raise ValueError(limits)

    def __getattr__(self, name):
        return getattr(self.ledger, name)

    def _over(self, counter, role):
        return next((k for k in ("total", role) if counter.get(k, 0) >= self.limits.get(k, float("inf"))), None)

    @staticmethod
    def _add(counter, role):
        for key in ("total", role):
            counter[key] = counter.get(key, 0) + 1

    def admit(self, role):
        with self.lock:
            over = self._over(self.admitted, role)
            if over:
                self.blocked.append(over)
                raise ExperimentCap(f"실험용 호출 제한({over})에 도달했습니다.")
            self._add(self.admitted, role)

    def reserve(self, **kw):
        with self.lock:
            over = self._over(self.count, kw["role"])
            if over:                                    # admit을 거치지 않은 호출에 대한 두 번째 방어선
                self.blocked.append(over)
                raise BudgetStop("experiment cap " + over)
            try:
                key = self.ledger.reserve(**kw)
            except BudgetStop as exc:
                self.refused.append(str(exc))
                raise
            self._add(self.count, kw["role"])
            return key


class ConcurrentLedger(Ledger):
    """Agent 2의 항목 병렬 검토를 위해 동시 예약을 허용한다.

    진행 중인 예약도 전액 사용액에 넣으므로 동시에 여러 건이 나가도 총액 상한을 넘지 않는다.
    미확정(unknown)이 하나라도 있으면 기존 장부와 똑같이 새 호출을 거절한다.
    """

    def __init__(self, path, *, total_krw=CAP_KRW, max_in_flight=PARALLEL_ITEMS):
        super().__init__(path, total_krw=total_krw)
        if not 1 <= max_in_flight <= PARALLEL_ITEMS:
            raise ValueError("max_in_flight")
        self.max_in_flight = max_in_flight
        self.stage, self.stage_krw, self.keep = "selection", total_krw, 0

    def open_stage(self, name, krw, *, keep_krw=0):
        """승인받은 단계 하나를 연다. keep_krw는 뒤 단계 몫이라 이 단계에서 쓸 수 없는 금액이다."""
        if not name or not 0 < krw <= self.cap / 1e6 or keep_krw < 0:
            raise BudgetStop("invalid stage approval")
        self.stage, self.stage_krw, self.keep = name, krw, micro_krw(keep_krw) if keep_krw else 0
        return self

    def reserve(self, *, stage, role, maximum, stage_krw, max_attempts, allow_upstream=False):
        if not allow_upstream and role in {"agent1", "agent2"}:
            raise BudgetStop("upstream model calls excluded")
        if not stage or not role or type(maximum) is not int or maximum <= 0 or type(max_attempts) is not int or max_attempts < 1:
            raise BudgetStop("invalid reservation or approval")
        limit = micro_krw(stage_krw)
        if not 0 < limit <= self.cap:
            raise BudgetStop("invalid stage approval")
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO stage_limits VALUES(?,?,?)", (stage, limit, max_attempts))
            if db.execute("SELECT cap,max_attempts FROM stage_limits WHERE stage=?", (stage,)).fetchone() != (limit, max_attempts):
                raise BudgetStop("stage approval cannot change")
            stopped = db.execute("SELECT stopped FROM config").fetchone()[0]
            unknown = db.execute("SELECT COUNT(*) FROM attempts WHERE status='unknown'").fetchone()[0]
            in_flight = db.execute("SELECT COUNT(*) FROM attempts WHERE status='reserved'").fetchone()[0]
            count = db.execute("SELECT COUNT(*) FROM attempts WHERE stage=?", (stage,)).fetchone()[0]
            if stopped or unknown:
                raise BudgetStop("unsettled/unknown attempt; stop new calls")
            if in_flight >= self.max_in_flight:
                raise BudgetStop("too many attempts in flight")
            if count >= max_attempts or self._used(db) + maximum > self.cap - self.keep \
                    or self._used(db, stage) + maximum > limit:
                raise BudgetStop("approved stage/call/total budget exceeded")
            key = uuid4().hex
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,NULL,'reserved')", (key, stage, role, maximum))
        return key

    def halted(self):
        with self.tx() as db:
            return bool(db.execute("SELECT stopped FROM config").fetchone()[0]
                        or db.execute("SELECT COUNT(*) FROM attempts WHERE status='unknown'").fetchone()[0])


def raise_cap(path, krw, *, approval_ref, reason):
    """사용자가 승인한 경우에만 기존 장부의 전체 상한을 올린다. 호출 기록과 단계별 상한은 그대로 두고 근거를 남긴다."""
    if not approval_ref or not reason:
        raise BudgetStop("cap change requires approval_ref and reason")
    if not Path(path).exists():
        raise BudgetStop("existing ledger required")
    new = micro_krw(krw)
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        db.execute("BEGIN IMMEDIATE")
        old, stopped = db.execute("SELECT cap, stopped FROM config").fetchone()
        open_calls = db.execute("SELECT COUNT(*) FROM attempts WHERE status IN ('reserved', 'unknown')").fetchone()[0]
        if stopped or open_calls:
            raise BudgetStop("settle or recover open attempts first")
        if not old < new <= micro_krw(CAP_KRW):
            raise BudgetStop("cap can only be raised up to CAP_KRW")
        db.execute("CREATE TABLE IF NOT EXISTS cap_events (created_at TEXT, old_cap INTEGER, new_cap INTEGER, approval_ref TEXT, reason TEXT)")
        db.execute("INSERT INTO cap_events VALUES(?,?,?,?,?)", (datetime.now(timezone.utc).isoformat(), old, new, approval_ref, reason))
        db.execute("UPDATE config SET cap=?", (new,))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def preserve_unconfirmed(ledger, *, stage, approval_ref, reason):
    """사용자 승인 뒤에만 재개한다. 미확정 금액은 해제하지 않고 전액 사용한 것으로 계속 둔다.

    프로세스가 호출 도중 죽어 'reserved'로 남은 건도 청구 여부를 알 수 없으므로 미확정으로 바꿔 보존한다.
    """
    if not approval_ref or not reason:
        raise BudgetStop("recovery requires approval_ref and reason")
    with ledger.tx() as db:
        stuck = [r[0] for r in db.execute("SELECT id FROM attempts WHERE stage=? AND status='reserved'", (stage,))]
    for key in stuck:
        ledger.unknown(key)
    return ledger.approve_preserved_recovery(stage=stage, approval_ref=approval_ref, reason=reason)


class EvalTransport(SingleAttemptTransport):
    """승인된 실행에서만 만든다. 읽기 제한 시간을 운영 기본값에 맞춘 단일 시도 전송."""

    def __init__(self, read_timeout_sec=PRODUCTION_READ_TIMEOUT_SEC, connect_timeout_sec=5):
        import httpx
        self.client = httpx.Client(transport=httpx.HTTPTransport(retries=0), follow_redirects=False, trust_env=False,
                                   timeout=httpx.Timeout(read_timeout_sec, connect=connect_timeout_sec))


class TimedTransport:
    """제공자 호출의 시각과 응답 구조(완료 여부, 항목 종류, phase, 글자 수)만 기록한다. 요청·응답 내용은 저장하지 않는다."""
    single_attempt = True

    def __init__(self, inner):
        if getattr(inner, "single_attempt", False) is not True:
            raise BudgetStop("single_attempt inner transport required")
        self.inner, self.intervals, self.shapes = inner, [], []

    def post(self, *args, **kw):
        started = perf_counter()
        try:
            response = self.inner.post(*args, **kw)
            self.shapes.append(_shape(response))
            return response
        finally:
            self.intervals.append((started, perf_counter()))


def _shape(response):
    """본 답 앞에 중간 설명이 별도 항목으로 오는지 확인하기 위한 기록. 실패해도 실행에 영향을 주지 않는다."""
    try:
        data = response.json()
        return {"role": current_role.get(), "status": data.get("status"), "incomplete": (data.get("incomplete_details") or {}).get("reason"),
                "items": [{"type": x.get("type"), "phase": x.get("phase"),
                           "chars": sum(len(p.get("text") or "") for p in x.get("content") or [])} for x in data.get("output") or []]}
    except Exception:
        return None


def latency(intervals, wall_ms, mode):
    """운영 지연으로 읽지 않도록 항목을 나눈다. 검색·DB·Backend 왕복은 평가 환경에서 로컬로 대체돼 있다."""
    total = sum(b - a for a, b in intervals)
    busy, end = 0.0, float("-inf")
    for a, b in sorted(intervals):
        busy += max(0.0, b - max(a, end))
        end = max(end, b)
    return {"mode": mode, "wall_ms": wall_ms, "provider_sum_ms": round(total * 1000),
            "provider_busy_ms": round(busy * 1000), "local_ms": max(0, wall_ms - round(busy * 1000)),
            "max_parallel": max((sum(a <= t < b for a, b in intervals) for t, _ in intervals), default=0),
            "production_comparable": False}


def require_calculator():
    """금액 계산기(weave-backend의 Java)가 없으면 실행 전에 멈춘다.

    없어도 오류가 나지 않고 금액만 빠지면서 '단가를 알려주세요' 질문이 모델 입력에 섞이므로, 결과가 조용히 달라진다.
    """
    from eval.clarifier.dependencies import _BACKEND_BRIDGE, BackendBridgeCalculator
    if not _BACKEND_BRIDGE.is_available():
        raise RuntimeError("금액 계산기가 없습니다. weave-msa 계산기를 만들고 WEAVE_CALC_CLASSPATH_FILE로 지정하세요(README의 준비 참고).")
    path = _BACKEND_BRIDGE._classpath_file()
    if path in _CHECKED:
        return
    # 옛 weave-backend 계산기는 5개 역할만 받고 '잠정' 표시를 더 붙인다. 본 실행의 저장값에 섞이지 않게 따로 띄워 확인한다.
    probe = BackendBridgeCalculator()
    try:
        answer = probe.calculate("check", _probe_request(), {"daily_effective_hours": None, "workdays": [1, 2, 3, 4, 5], "holidays": []})
    finally:
        probe.close()
    if answer.get("status") != "OK" or (answer.get("pricing") or {}).get("provisional"):
        raise RuntimeError(f"금액 계산기가 현재 서비스(weave-msa)와 다릅니다: {answer.get('error') or '잠정 표시가 붙음'}")
    _CHECKED.add(path)


_CHECKED = set()


def _probe_request():
    """산정에 쓸 수 있는 모든 역할을 한 줄씩 넣은 요청."""
    from typing import get_args
    from schema.schemas import Role
    rate = {"cost": 100000, "price": 200000, "unit": "KRW/MD", "currency": "KRW", "vat_included": False}
    roles = get_args(Role)
    return {"rate_card": {"id": "RC-CHECK", "hours_per_md": "8", "rates": {r: rate for r in roles}},
            "lines": [{"key": r, "role": r, "md": 1} for r in roles], "adjustments": {"expenses_state": "CONFIRMED_NONE"},
            "policy": {"status": "SYNTHETIC", "hours_per_md": "8"}, "previous": None}


def code_hash():
    """프롬프트·코드가 바뀌면 이전 결과를 재사용하지 않는다."""
    h = sha256()
    for folder in ("app/agents", "app/orchestration", "app/llm", "app/tools", "schema"):
        for path in sorted((ROOT / folder).rglob("*")):
            if path.is_file() and path.suffix in {".py", ".txt", ".md", ".json"}:
                h.update(str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def prompt_versions():
    """실제로 불러온 프롬프트 버전. Agent 3은 단가표로 정해지며 평가 단가표는 확장 직군이 있어 활동별 산정판을 쓴다."""
    from app.agents.agent1 import prompts as a1
    from app.agents.agent2 import prompts as a2
    from app.agents.agent3 import prompts as a3
    return {"agent1": a1.PROMPT_VERSION, "agent2": a2.PROMPT_VERSION, "agent3": a3.prompt_version_for_card({"rates": {"DEVOPS": {}}})}


def require_current_prompts():
    """배포는 버전을 고정하지 않고 코드 기본값을 쓴다. 다른 버전이 올라와 있으면 유료 실행 전에 멈춘다."""
    from app.agents.agent1 import prompts as a1
    from app.agents.agent2 import prompts as a2
    from app.agents.agent3 import prompts as a3
    expected = {"agent1": a1.DEFAULT_PROMPT_VERSION, "agent2": a2.DEFAULT_PROMPT_VERSION, "agent3": a3.ACTIVITY_PROMPT_VERSION}
    if prompt_versions() != expected:
        raise RuntimeError(f"프롬프트 버전이 배포 기준과 다릅니다. 지금 {prompt_versions()}, 기준 {expected}")


def calculator_hash():
    """금액 계산기 판. 계산기가 다르면 모델이 받는 자료도 달라지므로 이전 결과를 재사용하지 않는다."""
    from eval.clarifier.dependencies import _BACKEND_BRIDGE
    path, h = _BACKEND_BRIDGE._classpath_file(), sha256()
    for folder in path.read_text().strip().split(os.pathsep) if path.exists() else ():
        for item in sorted(Path(folder).glob("com/weave/estimate/calc/*.class")):
            h.update(item.name.encode() + b"\0" + item.read_bytes())
    return h.hexdigest()


class ResultStore:
    """같은 입력·모델·제한·반복 번호·코드·계산기·프롬프트 버전의 유료 결과를 다시 사지 않기 위한 색인."""

    def __init__(self, path, *, code=None):
        self.path = Path(path)
        self.code = code or digest([code_hash(), calculator_hash(), prompt_versions()])

    def key(self, **condition):
        return digest({"code": self.code, **condition})

    def _all(self):
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, key):
        ref = self._all().get(key)
        return json.loads(Path(ref).read_text()) if ref and Path(ref).exists() else None

    def put(self, key, result_path):
        rows = self._all()
        rows.setdefault(key, str(Path(result_path).resolve()))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(rows, ensure_ascii=False, indent=1))

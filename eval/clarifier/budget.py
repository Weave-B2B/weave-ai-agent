"""Evaluation-only durable budget ledger. Amounts are integer micro-KRW.

Reserve a verified upper bound before EACH provider attempt, including retries.
Unknown usage keeps the reservation and stops further calls. No API calls here.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
import sqlite3
from uuid import uuid4


class BudgetStop(RuntimeError):
    pass


def micro_krw(value):
    d = Decimal(str(value))
    if not d.is_finite() or d < 0:
        raise ValueError("invalid cost")
    return int((d * 1_000_000).to_integral_value(rounding=ROUND_CEILING))


def token_cost(input_tokens, output_tokens, *, input_usd, output_usd, fx, multiplier):
    """No cache discount; multiplier includes tax/fees/FX buffer."""
    if any(type(x) is not int or x < 0 for x in (input_tokens, output_tokens)):
        raise ValueError("invalid billed tokens")
    rates = [Decimal(str(v)) for v in (input_usd, output_usd, fx, multiplier)]
    if any(not v.is_finite() or v <= 0 for v in rates) or rates[3] < 1:
        raise ValueError("unverified or invalid pricing")
    i, o, f, m = rates
    return micro_krw((input_tokens * i + output_tokens * o) * f * m / 1_000_000)


class Ledger:
    def __init__(self, path, *, total_krw=50000):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.cap = micro_krw(total_krw)
        if not 0 < self.cap <= micro_krw(50000):
            raise ValueError("evaluation cap must be within 50,000 KRW")
        with self.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY CHECK(id=1), cap INTEGER, stopped INTEGER DEFAULT 0)")
            db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, stage TEXT, role TEXT, reserved INTEGER, actual INTEGER, status TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS stage_limits (stage TEXT PRIMARY KEY, cap INTEGER, max_attempts INTEGER)")
            db.execute("""CREATE TABLE IF NOT EXISTS recovery_events (
                id TEXT PRIMARY KEY, created_at TEXT, stage TEXT, attempt_id TEXT,
                preserved_reserved INTEGER, approval_ref TEXT, reason TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS case_retries (
                id TEXT PRIMARY KEY, created_at TEXT, stage TEXT, case_id TEXT,
                retry_no INTEGER, execution_id TEXT, approval_ref TEXT,
                previous_result_path TEXT, reason TEXT)""")
            db.execute("INSERT OR IGNORE INTO config(id,cap) VALUES(1,?)", (self.cap,))
            if db.execute("SELECT cap FROM config").fetchone()[0] != self.cap:
                raise BudgetStop("ledger cap cannot change")

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _used(db, stage=None):
        sql = "SELECT COALESCE(SUM(CASE WHEN status='settled' THEN actual ELSE reserved END),0) FROM attempts"
        return db.execute(sql + (" WHERE stage=?" if stage is not None else ""),
                          (stage,) if stage is not None else ()).fetchone()[0]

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
            pending = db.execute("SELECT COUNT(*) FROM attempts WHERE status NOT IN ('settled', 'preserved_unknown')").fetchone()[0]
            count = db.execute("SELECT COUNT(*) FROM attempts WHERE stage=?", (stage,)).fetchone()[0]
            if stopped or pending:
                raise BudgetStop("unsettled/unknown attempt; stop new calls")
            if count >= max_attempts or self._used(db) + maximum > self.cap or self._used(db, stage) + maximum > limit:
                raise BudgetStop("approved stage/call/total budget exceeded")
            key = uuid4().hex
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,NULL,'reserved')", (key, stage, role, maximum))
        return key

    def settle(self, key, actual):
        if type(actual) is not int or actual < 0:
            self.unknown(key)
            raise BudgetStop("missing or invalid usage")
        with self.tx() as db:
            row = db.execute("SELECT reserved,status FROM attempts WHERE id=?", (key,)).fetchone()
            if row is None or row[1] != "reserved":
                raise BudgetStop("invalid settlement")
            db.execute("UPDATE attempts SET actual=?,status='settled' WHERE id=?", (actual, key))
            exceeded = actual > row[0]
            if exceeded:
                db.execute("UPDATE config SET stopped=1")
        if exceeded:
            raise BudgetStop("provider exceeded reserved bound; stop")

    def unknown(self, key):
        with self.tx() as db:
            db.execute("UPDATE attempts SET status='unknown' WHERE id=? AND status='reserved'", (key,))
            db.execute("UPDATE config SET stopped=1")

    def stop(self):
        with self.tx() as db:
            db.execute("UPDATE config SET stopped=1")

    def approve_preserved_recovery(self, *, stage, approval_ref, reason):
        """Resume safely while keeping unverified unknown reservations charged to budget."""
        if not stage or not approval_ref or not reason:
            raise BudgetStop("recovery requires stage, approval_ref and reason")
        now = datetime.now(timezone.utc).isoformat()
        events = []
        with self.tx() as db:
            in_flight = db.execute("SELECT COUNT(*) FROM attempts WHERE status='reserved'").fetchone()[0]
            if in_flight:
                raise BudgetStop("cannot recover while reserved attempts remain in flight")
            unknowns = db.execute(
                "SELECT id, reserved FROM attempts WHERE stage=? AND status='unknown'",
                (stage,),
            ).fetchall()
            other_unknown = db.execute(
                "SELECT COUNT(*) FROM attempts WHERE stage!=? AND status='unknown'",
                (stage,),
            ).fetchone()[0]
            if other_unknown:
                raise BudgetStop("unknown attempts exist outside approved stage")
            for attempt_id, reserved in unknowns:
                ev_id = uuid4().hex
                db.execute("UPDATE attempts SET status='preserved_unknown' WHERE id=? AND status='unknown'", (attempt_id,))
                db.execute(
                    "INSERT INTO recovery_events VALUES(?,?,?,?,?,?,?)",
                    (ev_id, now, stage, attempt_id, reserved, approval_ref, reason),
                )
                events.append({"recovery_id": ev_id, "attempt_id": attempt_id, "preserved_reserved_micro_krw": reserved})
            db.execute("UPDATE config SET stopped=0")
        return {"stage": stage, "approval_ref": approval_ref, "reason": reason, "recovered_attempts": events}

    def status(self):
        with self.tx() as db:
            actual = db.execute("SELECT COALESCE(SUM(actual),0) FROM attempts WHERE status='settled'").fetchone()[0]
            preserved = db.execute("SELECT COALESCE(SUM(reserved),0) FROM attempts WHERE status='preserved_unknown'").fetchone()[0]
            reserved = self._used(db) - actual
            unrecovered = db.execute("SELECT COUNT(*) FROM attempts WHERE status NOT IN ('settled', 'preserved_unknown')").fetchone()[0]
            return {"cap_micro_krw": self.cap, "spent_micro_krw": actual,
                    "reserved_micro_krw": reserved,
                    "preserved_unknown_micro_krw": preserved,
                    "remaining_micro_krw": self.cap-actual-reserved,
                    "attempts": db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0],
                    "stopped": bool(db.execute("SELECT stopped FROM config").fetchone()[0]) or bool(unrecovered)}

    def claim_case(self, *, stage, case_id, execution_id):
        """A paid case is consumed once even if the process fails mid-request."""
        with self.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS case_claims (stage TEXT, case_id TEXT, execution_id TEXT, PRIMARY KEY(stage,case_id))")
            if db.execute("SELECT stopped FROM config").fetchone()[0] or db.execute("SELECT COUNT(*) FROM attempts WHERE status NOT IN ('settled', 'preserved_unknown')").fetchone()[0]:
                raise BudgetStop("ledger stopped or unresolved before case claim")
            try:
                db.execute("INSERT INTO case_claims VALUES(?,?,?)", (stage, case_id, execution_id))
            except sqlite3.IntegrityError:
                raise BudgetStop("pilot case already claimed; no implicit rerun") from None

    def claim_case_retry(self, *, stage, case_id, execution_id, approval_ref, previous_result_path, reason):
        """Record an explicitly approved retry without deleting the original claim."""
        if not stage or not case_id or not approval_ref or not previous_result_path or not reason:
            raise BudgetStop("explicit retry claim metadata required")
        now = datetime.now(timezone.utc).isoformat()
        with self.tx() as db:
            if db.execute("SELECT stopped FROM config").fetchone()[0] or db.execute("SELECT COUNT(*) FROM attempts WHERE status NOT IN ('settled', 'preserved_unknown')").fetchone()[0]:
                raise BudgetStop("ledger stopped or unresolved before retry claim")
            existing = db.execute(
                "SELECT COUNT(*) FROM case_claims WHERE stage=? AND case_id=?",
                (stage, case_id),
            ).fetchone()[0]
            if not existing:
                raise BudgetStop("cannot record retry without prior claim")
            prior = db.execute(
                "SELECT COALESCE(MAX(retry_no), 0) FROM case_retries WHERE stage=? AND case_id=?",
                (stage, case_id),
            ).fetchone()[0]
            retry_no = int(prior) + 1
            rec_id = uuid4().hex
            db.execute(
                "INSERT INTO case_retries VALUES(?,?,?,?,?,?,?,?,?)",
                (rec_id, now, stage, case_id, retry_no, execution_id, approval_ref, str(previous_result_path), reason),
            )
            return retry_no

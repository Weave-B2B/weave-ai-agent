"""실행기 5가지 문제: 고치기 전 동작의 재현과 고친 뒤의 회귀 확인. 유료 호출 없음."""
from pathlib import Path
from unittest.mock import patch
import contextlib
import json
import socket
import tempfile
import unittest

from app.agents.base import AgentFailure
from app.core.config import settings
from app.orchestration.run_state import InvalidStateTransition
from eval.clarifier import weave_candidate as w
from eval.clarifier.budget import BudgetStop, Ledger
from eval.clarifier.dependencies import FixtureUnavailable, configure_calc_cache

from . import plan, runner
from .offline import FakeProvider, offline_provider
from .safety import CAP_KRW, ConcurrentLedger, EvalTransport, ResultStore, latency, preserve_unconfirmed, raise_cap, require_calculator

LEGACY_ERRORS = (AgentFailure, InvalidStateTransition, FixtureUnavailable, BudgetStop)
IDS = ["CL-WV-CAND-05", "CL-WV-CAND-01", "CL-WV-CAND-07"]


def need_calculator(test):
    try:
        require_calculator()
    except RuntimeError as exc:                          # 통과로 보이지 않도록 건너뛴 이유를 남긴다
        test.skipTest(str(exc))


class Offline(unittest.TestCase):
    def setUp(self):
        need_calculator(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        configure_calc_cache(self.dir / "calc.json")
        def refuse(*a, **k):
            raise AssertionError("실제 통신 시도")
        for p in (patch.object(socket.socket, "connect", refuse), patch.object(settings, "event_log_sink", "none"),
                  offline_provider()):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)

    def ledger(self, cls=ConcurrentLedger, **kw):
        return cls(self.dir / f"{cls.__name__}.db", **{"total_krw": CAP_KRW, **kw})

    def case(self, cid):
        return next((e, m) for e, m in runner.load() if e["case_id"] == cid)

    def legacy(self, transport, *, limits=None, ledger=None):
        """고치기 전 실행기처럼 공용 실행 함수를 감싸지 않고 그대로 부른다."""
        env, mode = self.case(IDS[0])
        budget = runner.Limits(ledger or self.ledger(Ledger), limits or {"total": 40})
        with runner.model_allowlist():
            clients = {r: runner.make_client(r, "luna", transport=transport, ledger=budget, calls=[], key="none")[0]
                       for r in runner.ROLES}
            return w.run_candidate_e2e(env, clients, search_mode=mode, approved_provider=True)

    def one(self, transport, *, limits=None, ledger=None, cid=IDS[0], **kw):
        env, mode = self.case(cid)
        return runner.run(env, mode, self.dir / "one", plan.arm("luna"), limits or {"total": 40},
                          provider=("OFFLINE", ledger or self.ledger(), transport, "none"), **kw)

    def arm(self, transport, *, name="arm", ledger=None, **kw):
        kw.setdefault("ids", IDS)
        return plan.execute(self.dir / name, kw.pop("models", plan.arm("luna")),
                            provider=("OFFLINE", ledger or self.ledger(), transport, "none"), **kw)

    def rows(self, name="arm"):
        return [json.loads(p.read_text()) for p in sorted((self.dir / name).glob("*.[0-9]*.json"))]


class ProductionLimit(Offline):
    def test_reproduce_waiting_turned_into_error(self):
        with self.assertRaisesRegex(FixtureUnavailable, "role client failure"):
            self.legacy(FakeProvider(items=5, endless=True))

    def test_waiting_state_and_results_survive(self):
        t = FakeProvider(items=5, endless=True)
        r = self.one(t)
        self.assertEqual((r["terminal"], r["stop"]["kind"], r["native_limit"]), ("waiting", "production_limit", True))
        self.assertFalse(r["stop"]["halt"])
        self.assertNotIn("error", r)
        self.assertEqual((len(t.tools), r["counts"]["total"]), (40, 40))
        self.assertGreaterEqual(len(r["output"]["agent1"]["items"]), 5)
        self.assertTrue(r["a2_partial"])                 # 끝까지 판정한 항목은 남는다


class ExperimentLimit(Offline):
    def test_reproduce_cap_loses_output(self):
        with self.assertRaises(LEGACY_ERRORS):
            self.legacy(FakeProvider(items=2), limits={"total": 3})

    def test_cap_keeps_output_and_reason(self):
        t = FakeProvider(items=3)
        r = self.one(t, limits={"total": 6})
        self.assertEqual((r["terminal"], r["stop"]["kind"], r["blocked"][0]), ("waiting", "experiment_cap", "total"))
        self.assertIn("실험용 호출 제한", r["output"]["coordination"]["hold_reason"])
        self.assertGreaterEqual(len(r["output"]["agent1"]["items"]), 3)
        self.assertEqual(len(t.tools), 6)                # 제한을 넘겨 과금되는 호출이 없다

    def test_role_cap_and_arm_continues(self):
        s = self.arm(FakeProvider(), limits={"total": 40, "agent2": 1})
        self.assertEqual((len(s["done"]), s["not_run"], s["stop"]), (3, [], None))
        self.assertEqual({r["stop"]["detail"] for r in self.rows()}, {"agent2"})


class FormatError(Offline):
    def test_reproduce_single_failure_marks_run_failed(self):
        with self.assertRaisesRegex(FixtureUnavailable, "role client failure"):
            self.legacy(FakeProvider(bad=["decide_clarification"]))

    def test_gate_failure_uses_production_fallback(self):
        s = self.arm(FakeProvider(bad=["decide_clarification"]))
        self.assertEqual((len(s["done"]), s["stop"]), (3, None))
        rows = self.rows()
        self.assertTrue(all(r["terminal"] != "stopped" and "error" not in r for r in rows))
        self.assertTrue(any(f["role"] == "gate" and f["code"] == "OUTPUT_INVALID" for r in rows for f in r["failures"]))

    def test_invalid_output_is_kept_for_review(self):
        folder, t = self.dir / "arm", FakeProvider(bad={"submit_items"})
        plan.execute(folder, plan.BASELINE, IDS[:1], provider=("OFFLINE", self.ledger(), t, "none"))
        row = json.loads((folder / f"{IDS[0]}.1.json").read_text())
        self.assertEqual([(x["role"], json.loads(x["output"])) for x in row["invalid_outputs"]], [("agent1", {"bad": 1})] * 2)
        self.assertTrue(all(x["error"] for x in row["invalid_outputs"]))
        self.assertEqual([s["role"] for s in row["response_shapes"]], ["agent1"] * 2)
        self.assertGreater(row["response_shapes"][0]["items"][0]["chars"], 0)

    def test_agent2_failure_is_one_failed_case_not_arm(self):
        s = self.arm(FakeProvider(bad=["choose_next_actions"]))
        self.assertEqual((len(s["done"]), s["stop"]), (3, None))
        for r in self.rows():
            self.assertEqual((r["stop"]["kind"], r["stop"]["infra"]), ("format_error", False))
            self.assertTrue(r["output"]["agent1"]["items"])

    def test_harness_fault_still_stops(self):
        check = w._strip_forbidden_check
        def leak(value, path="root"):
            if path.startswith("prompt:"):
                raise FixtureUnavailable("gold leak")
            return check(value, path=path)
        with patch.object(w, "_strip_forbidden_check", leak):
            with self.assertRaises(plan.ArmStopped):
                self.arm(FakeProvider())
        self.assertEqual(self.rows()[0]["stop"]["kind"], "harness_error")


class Timeout(Offline):
    def test_reproduce_unknown_blocks_ledger(self):
        ledger = self.ledger(Ledger)
        with self.assertRaises(LEGACY_ERRORS):
            self.legacy(FakeProvider(timeout_on="choose_next_actions"), ledger=ledger)
        self.assertTrue(ledger.status()["stopped"])

    def test_reservation_kept_and_rest_not_run(self):
        ledger = self.ledger()
        t = FakeProvider(timeout_on="choose_next_actions")
        with self.assertRaises(plan.ArmStopped):
            self.arm(t, ledger=ledger)
        state = json.loads((self.dir / "arm/arm.json").read_text())
        self.assertEqual((state["stop"]["kind"], len(state["not_run"])), ("unconfirmed_cost", 3))
        row = self.rows()[0]
        self.assertTrue(row["output"]["agent1"]["items"])
        self.assertGreater(row["unconfirmed_micro_krw"], 0)
        self.assertEqual(ledger.status()["reserved_micro_krw"], row["unconfirmed_micro_krw"])
        calls = len(t.tools)
        with self.assertRaises(plan.ArmStopped):         # 승인 없이 재개하면 호출이 나가지 않는다
            self.arm(t, ledger=ledger, resume=True)
        self.assertEqual(len(t.tools), calls)

    def test_resume_after_approval_never_releases(self):
        ledger = self.ledger()
        with self.assertRaises(plan.ArmStopped):
            self.arm(FakeProvider(timeout_on=3), ledger=ledger)
        held = ledger.status()["reserved_micro_krw"]
        with self.assertRaises(BudgetStop):
            preserve_unconfirmed(ledger, stage="selection", approval_ref="", reason="")
        preserve_unconfirmed(ledger, stage="selection", approval_ref="USER-OK", reason="시간 초과")
        s = self.arm(FakeProvider(), ledger=ledger, resume=True, retry_ref="USER-OK")
        self.assertEqual((len(s["done"]), s["stop"]), (3, None))
        self.assertEqual(ledger.status()["preserved_unknown_micro_krw"], held)
        self.assertTrue(list((self.dir / "arm").glob("*.attempt1.json")))

    def test_crashed_process_reservation_is_preserved(self):
        ledger = self.ledger()
        ledger.reserve(stage="selection", role="gate", maximum=900, stage_krw=30000, max_attempts=3000)
        preserve_unconfirmed(ledger, stage="selection", approval_ref="USER-OK", reason="프로세스 종료")
        self.assertEqual(ledger.status()["preserved_unknown_micro_krw"], 900)

    def test_cap_change_needs_approval_and_keeps_history(self):
        ledger = self.ledger(total_krw=30000)
        path, use = ledger.path, dict(stage="a", role="gate", maximum=900, stage_krw=1500, max_attempts=9)
        key = ledger.reserve(**use)
        with self.assertRaises(BudgetStop):                      # 정산되지 않은 호출이 있으면 바꾸지 않는다
            raise_cap(path, 35000, approval_ref="승인", reason="시험")
        ledger.settle(key, 700)
        for krw, ref in ((35000, ""), (25000, "승인"), (35001, "승인")):
            with self.assertRaises(BudgetStop):
                raise_cap(path, krw, approval_ref=ref, reason="시험")
        raise_cap(path, 35000, approval_ref="승인", reason="시험")
        after = ConcurrentLedger(path, total_krw=35000)
        self.assertEqual((after.status()["spent_micro_krw"], after.status()["attempts"]), (700, 1))
        with self.assertRaises(BudgetStop):                      # 단계별 상한은 그대로다
            after.reserve(**{**use, "stage_krw": 2000})
        with self.assertRaises(BudgetStop):
            ConcurrentLedger(path, total_krw=30000)

    def test_transient_http_is_not_a_model_failure(self):
        with self.assertRaises(plan.ArmStopped):
            self.arm(FakeProvider(http_error=("submit_items", 503)))
        rows = self.rows()
        self.assertEqual([r["stop"]["kind"] for r in rows], ["provider_transient"] * 2)
        self.assertTrue(all(r["stop"]["infra"] and r["attempts"][0]["cost_micro_krw"] == 0 for r in rows))

    def test_read_timeout_matches_production_default(self):
        self.assertEqual(type(settings).model_fields["llm_read_timeout_sec"].default, 180)
        t = EvalTransport()
        self.assertEqual(t.client.timeout.read, 180)
        t.close()


class Latency(Offline):
    def test_reproduce_agent2_items_serialized(self):
        t = FakeProvider(items=4, delay=.02)
        with contextlib.suppress(*LEGACY_ERRORS):        # 여기서는 동시 호출 수만 본다
            self.legacy(t)
        self.assertGreater(t.tools.count("choose_next_actions"), 4)
        self.assertEqual(t.peak, 1)

    def test_items_run_in_parallel_like_production(self):
        t = FakeProvider(items=4, delay=.03)
        r = self.one(t)
        self.assertGreater(t.peak, 1)
        self.assertLessEqual(t.peak, 4)
        x = r["latency"]
        self.assertEqual((x["mode"], x["production_comparable"]), ("parallel", False))
        self.assertLess(x["provider_busy_ms"], x["provider_sum_ms"])
        self.assertEqual(r["counts"]["total"], len(t.tools))

    def test_same_result_serial_and_parallel(self):
        a = self.one(FakeProvider(items=3), repeat=1)
        b = self.one(FakeProvider(items=3), repeat=2, parallel=False)
        self.assertEqual(b["latency"]["max_parallel"], 1)
        self.assertEqual((a["counts"], a["terminal"]), (b["counts"], b["terminal"]))

    def test_parallel_reservations_never_exceed_cap(self):
        ledger = ConcurrentLedger(self.dir / "small.db", total_krw=100)
        kw = dict(stage="s", role="gate", maximum=40_000000, stage_krw=100, max_attempts=9)
        ledger.reserve(**kw)
        ledger.reserve(**kw)
        with self.assertRaises(BudgetStop):
            ledger.reserve(**kw)

    def test_interval_math(self):
        x = latency([(0, 1), (.5, 2), (3, 4)], 5000, "parallel")
        self.assertEqual((x["provider_sum_ms"], x["provider_busy_ms"], x["local_ms"], x["max_parallel"]), (3500, 3000, 2000, 2))


class Reuse(Offline):
    def test_same_condition_is_not_bought_twice(self):
        store, ledger, t = ResultStore(self.dir / "store.json", code="v1"), self.ledger(), FakeProvider()
        self.arm(t, ledger=ledger, store=store)
        n, spent = len(t.tools), ledger.status()["spent_micro_krw"]
        s = self.arm(t, name="again", ledger=ledger, store=store)
        self.assertEqual((len(s["reused"]), len(t.tools), ledger.status()["spent_micro_krw"]), (3, n, spent))
        self.arm(t, name="changed", ledger=ledger, store=ResultStore(self.dir / "store.json", code="v2"), ids=IDS[:1])
        self.assertGreater(len(t.tools), n)


if __name__ == "__main__":
    unittest.main()

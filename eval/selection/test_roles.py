"""역할별 평가의 데이터 분리·정답·채점·비용 규칙 시험. 유료 호출 없음."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import inspect
import json
import os
import re
import unittest

from eval.clarifier.budget import BudgetStop

from . import cost, limits, plan, probe, report, review, role_metrics as rm, roles, runner, split, states, tables
from .metrics import contrast, infra
from .offline import FakeProvider
from .test_runner import Offline, need_calculator


def grams(text):
    text = re.sub(r"\s+", "", text)
    return {text[i:i + 3] for i in range(len(text) - 2)}


def pick(choice):
    """정답 초안의 선택을 모델 답 형식으로 바꾼다."""
    args = {"item_ids": choice.get("item_ids", [])}
    if choice["action"] == "assess_scope":               # 재조사는 새 관점을 적어야 검증을 통과한다
        args["focus"] = "계약 조항 확인"
    args.update({k: choice[k] for k in ("quote_item_id", "kind") if choice.get(k)})
    return {"action": choice["action"], "args": args, "reason": "시험"}


class Data(unittest.TestCase):
    def test_split_counts_and_guards(self):
        rows = split.table()
        self.assertEqual(len(rows), 50)
        final = sorted({r["원형"] for r in rows if r["구분"] == "최종 확인용"})
        self.assertEqual(len(final), 9)
        for purpose in ("selection", "role", "regression"):
            with self.assertRaises(ValueError):
                split.check_ids([final[0]], purpose)
        with self.assertRaises(ValueError):
            split.check_ids(["CL-WV-CAND-01"], "final")
        split.check_ids(final, "final")

    def test_role_cases_never_use_final_families(self):
        for role, specs in roles.SPECS.items():
            split.check_ids([s["case"] for s in specs if "case" in s], "role")

    def test_new_texts_are_not_variants_of_final_cases(self):
        final = {r["id"] for r in split.table() if r["구분"] == "최종 확인용"}
        held = [grams(x["request"]) for x in split.inputs() if x["id"] in final]
        new = [s for specs in [*roles.SPECS.values(), roles.STRESS, states.STATES] for s in specs if s.get("message")]
        worst = max((len(grams(s["message"]) & h) / len(grams(s["message"]) | h), s["id"]) for s in new for h in held)
        self.assertLess(worst[0], 0.2, worst)

    def test_states_match_code_and_leave_real_choices(self):
        need_calculator(self)
        saved = states.load_states()
        self.assertEqual(json.loads(json.dumps(states.build_all(), ensure_ascii=False)), saved)
        self.assertEqual(len(saved), 12)
        self.assertEqual(sorted(s["group"] for s in saved), sorted(g for g in {s["group"] for s in saved} for _ in range(3)))
        book = rm.answers()["supervisor"]
        for s in saved:
            allowed = states.valid_choices(s)
            self.assertGreaterEqual(len(allowed), 2, s["id"])
            for c in book[s["id"]]["expected"] + book[s["id"]]["alternatives"]:
                self.assertTrue(any(a["action"] == c["action"] and a["item_ids"] == sorted(c.get("item_ids", []))
                                    and a["quote_item_id"] == c.get("quote_item_id") for a in allowed), (s["id"], c))

    def test_every_case_has_a_draft_answer(self):
        rows = tables.role_rows()
        self.assertEqual((len(rows), all(r["정답 있음"] for r in rows)), (64, True))

    def test_only_scorers_read_answers(self):
        for module in (plan, probe, roles, states):
            self.assertNotRegex(inspect.getsource(module), r"role_metrics|\"answers\.json\"", module.__name__)


class Roles(Offline):
    def go(self, role, answers=None, **kw):
        t = FakeProvider(answers=answers)
        folder = self.dir / f"{role}-{len(list(self.dir.iterdir()))}"
        plan.execute_role(folder, role, kw.pop("model", "luna"), ("OFFLINE", self.ledger(), t, "none"), repeats=kw.pop("repeats", 1), **kw)
        return t, folder

    def test_supervisor_scores_correct_and_wrong_choices(self):
        book, ids = rm.answers()["supervisor"], ["SUP-01", "SUP-05", "SUP-09"]
        for sid in ids:
            right = pick(book[sid]["expected"][0])
            t, folder = self.go("supervisor", {"choose_next_action": right}, ids=[sid])
            row = rm.read_role(folder, "supervisor", "luna")[sid, 1]["auto"]
            self.assertTrue(row["first_action"] and row["final_target"] and not row["rejected_first"], (sid, row))
            self.assertEqual(set(t.tools), {"choose_next_action"})           # 다른 역할은 모델을 부르지 않는다
        state = next(s for s in states.load_states() if s["id"] == "SUP-01")
        good = book["SUP-01"]["expected"][0]
        bad = next(c for c in states.valid_choices(state) if c["item_ids"] and set(c["item_ids"]) & set(book["SUP-01"]["excluded_item_ids"]))
        _, folder = self.go("supervisor", {"choose_next_action": pick(bad)}, ids=["SUP-01"])
        row = rm.read_role(folder, "supervisor", "luna")[("SUP-01", 1)]["auto"]
        self.assertEqual((row["final_action"], row["final_target"], row["excluded_included"]), (good["action"] == bad["action"], False, True))

    def test_rejected_choice_is_counted_apart_from_final(self):
        good, n = pick(rm.answers()["supervisor"]["SUP-01"]["expected"][0]), []

        def answer(kw):
            n.append(1)
            return pick({"action": "draft_documents", "item_ids": ["SUP-01-2"], "kind": "scope_response"}) if len(n) == 1 else good
        _, folder = self.go("supervisor", {"choose_next_action": answer}, ids=["SUP-01"])
        row = rm.read_role(folder, "supervisor", "luna")["SUP-01", 1]["auto"]
        self.assertEqual((row["first_action"], row["final_target"], row["rejected_first"], row["retries"]), (False, True, True, 1))

    def test_rerun_difference_compares_actual_choice(self):
        a = {"auto": {"final_target": False}, "choice": {"action": "link_quote", "item_ids": ["1"], "quote_item_id": "4"}, "human": []}
        b = {**a, "choice": {**a["choice"], "item_ids": ["1", "2"]}}
        self.assertEqual(rm.disagreement(rm.signature("supervisor", a), rm.signature("supervisor", b)), 1)

    def test_draft_answers_never_reach_requests(self):
        book = rm.answers()
        secrets = {"supervisor": [t for g in book["supervisor"].values() for t in [g["rationale"], *g["forbidden"]]],
                   "gate": [g["rationale"] for g in book["gate"].values()]}
        for role, texts in secrets.items():
            t, _ = self.go(role)
            sent = json.dumps(t.requests, ensure_ascii=False)
            self.assertEqual([x for x in texts if len(x) >= 10 and x in sent], [])

    def test_all_roles_can_be_scored(self):
        for role in ("agent1", "agent2", "agent3", "gate", "writer"):
            ids = [s["id"] for s in roles.SPECS[role]][:2]
            t, folder = self.go(role, ids=ids)
            scored = rm.read_role(folder, role, "luna")
            self.assertEqual(len([v for v in scored.values() if v]), 2, role)
            self.assertIn(rm.MAIN[role], rm.summarize(role, {"luna": scored})["luna"]["first"])

    def test_missing_calculator_stops_before_any_call(self):
        t = FakeProvider()
        with patch.dict(os.environ, {"WEAVE_CALC_CLASSPATH_FILE": str(self.dir / "없음.txt")}):
            with self.assertRaisesRegex(RuntimeError, "금액 계산기"):
                plan.execute_role(self.dir / "x", "gate", "luna", ("OFFLINE", self.ledger(), t, "none"))
            with self.assertRaisesRegex(RuntimeError, "금액 계산기"):
                states.build_all()
        self.assertEqual(t.requests, [])

    def test_old_prompt_version_is_refused(self):
        from app.agents.agent1 import prompts
        t = FakeProvider()
        with patch.object(prompts, "PROMPT_VERSION", "a1-draft-v5"):
            with self.assertRaisesRegex(RuntimeError, "프롬프트 버전"):
                plan.execute_role(self.dir / "x", "gate", "luna", ("OFFLINE", self.ledger(), t, "none"))
        self.assertEqual(t.requests, [])

    def test_outdated_calculator_is_refused(self):
        from eval.clarifier.dependencies import BackendBridgeCalculator
        from . import safety
        for answer in ({"error": "unknown role DEVOPS"}, {"status": "OK", "pricing": {"provisional": True}}):
            with patch.object(safety, "_CHECKED", set()), patch.object(BackendBridgeCalculator, "calculate", lambda *a, **k: answer):
                with self.assertRaisesRegex(RuntimeError, "weave-msa"):
                    safety.require_calculator()

    def test_agent2_usage_and_answer_checks(self):
        t, folder = self.go("agent2", ids=["A2-CL-WV-CAND-07"])
        scored = rm.read_role(folder, "agent2", "luna")["A2-CL-WV-CAND-07", 1]
        self.assertEqual((scored["usage"]["calls"], scored["usage"]["input_tokens"]), (len(t.requests), 5000 * len(t.requests)))
        self.assertGreaterEqual(scored["auto"]["actions_per_call"], 1)
        self.assertTrue(rm.DOCUMENT_ID.search("WV-F19 조항에 따라 제외됩니다"))
        self.assertFalse(rm.DOCUMENT_ID.search("계약서의 모바일 앱 제외 조항에 따라 제외됩니다"))

    def test_same_input_for_every_model(self):
        sent = {}
        for model in ("luna", "terra", "sol"):
            t, _ = self.go("gate", ids=["G-01"], model=model)
            sent[model] = json.dumps([{k: v for k, v in r.items() if k != "model"} for r in t.requests], ensure_ascii=False)
        self.assertEqual(len(set(sent.values())), 1)


class Agent1Scoring(unittest.TestCase):
    """요청·확인 질문 구분과 누락을 따로 세는지 본다."""
    GOLD = {"items": [{"name": "앱", "intent": ["change_request"], "any": "앱"}, {"name": "계약 확인", "intent": ["confirmation"], "any": "식별자"}], "excluded": []}

    def score(self, *items):
        rows = [dict(item_id=str(n), item_type=t, intent=i, text=x) for n, (t, i, x) in enumerate(items)]
        return rm.agent1({"output": {"agent1": {"items": rows, "questions": []}}}, self.GOLD)

    def test_question_about_a_constraint_is_not_an_omission(self):
        s = self.score(("function", "change_request", "앱 추가"), ("constraint", "confirmation", "빌드 식별자 포함 여부"))
        self.assertEqual((s["auto"]["all_found"], s["auto"]["omission"], s["auto"]["request_vs_question"], s["auto"]["f1"]), (True, 0, 1, 1))

    def test_confusion_and_omission_are_separate(self):
        s = self.score(("function", "change_request", "앱 추가"), ("function", "change_request", "빌드 식별자 추가"))
        self.assertEqual((s["auto"]["all_found"], s["auto"]["omission"], s["auto"]["request_vs_question"]), (False, 0, .5))
        s = self.score(("function", "change_request", "앱 추가"))
        self.assertEqual((s["auto"]["all_found"], s["auto"]["omission"], s["auto"]["request_vs_question"]), (False, .5, 1))

    def test_extra_schedule_note_is_not_penalized(self):
        s = self.score(("function", "change_request", "앱 추가"), ("constraint", "confirmation", "식별자"), ("deadline", "schedule", "회의 참석"))
        self.assertEqual(s["auto"]["precision"], 1)
        self.assertTrue(any("감점 없음" in x for x in s["human"]))


class SeriousMistakes(unittest.TestCase):
    """사용자가 정한 큰 사고 네 가지. 불필요한 재작업은 오답이지만 큰 사고가 아니다."""
    def kinds(self, sid, items, action="link_quote", quote=None):
        gold = rm.answers()["supervisor"][sid]
        choice = {"action": action, "item_ids": [f"{sid}-{i}" for i in items], "quote_item_id": quote and f"{sid}-{quote}"}
        return [rm.SERIOUS.index(k) for k in rm.serious("supervisor", {"auto": {}, "choice": choice}, gold)]

    def test_supervisor(self):
        self.assertEqual(self.kinds("SUP-12", [1], quote=4), [])
        self.assertEqual(self.kinds("SUP-12", [1, 2, 3], quote=4), [0, 1])
        self.assertEqual(self.kinds("SUP-10", [2], quote=4), [2])
        self.assertEqual(self.kinds("SUP-01", [2], quote=4), [3])
        self.assertEqual(self.kinds("SUP-05", [1, 2], "assess_scope"), [])
        self.assertEqual(rm.answers()["supervisor"]["SUP-05"]["alternatives"], [])

    def test_agent1(self):
        gold = {"items": [{"name": "앱", "intent": ["change_request"]}, {"name": "비용·일정 문의", "intent": ["estimate_request"]}]}
        s = lambda omitted, kept=True, asked=None: {"auto": {"exclusion_kept": kept, "target_question": asked}, "omitted": omitted}
        self.assertEqual(rm.serious("agent1", s(["비용·일정 문의"]), gold), [])
        self.assertEqual(rm.serious("agent1", s(["앱"], False, False), gold), [rm.SERIOUS[0], rm.SERIOUS[2], rm.SERIOUS[3]])


class ScopeAndEffortScoring(Offline):
    """Agent 2, Agent 3의 성공과 큰 사고. 2026-12-25 사용자 결정을 그대로 옮겼는지 본다."""
    def scope(self, case, evidence=True, **got):
        gold = rm.answers()["agent2"][case]
        spec = next(s for s in roles.AGENT2 if s["id"] == case)
        a1 = [{"item_id": i["key"], "text": i["text"]} for i in spec["items"]]
        a2 = {i["key"]: {"assessment": {"label": got[i["key"]], "confirmation_answer": None, "evidence": [
            {"quote": gold[i["key"]]["codes"][0] if evidence else "무관", "doc_id": "d", "section_id": "s"}]}} for i in spec["items"]}
        x = rm.agent2({"isolated_role": "agent2", "output": {"agent1": {"items": a1}}, "a2_partial": a2, "a2_items": {}, "model_calls": []}, gold, spec, {})
        return rm.passed("agent2", x), [rm.SERIOUS.index(k) for k in rm.serious("agent2", x, gold)]

    def test_evidence_counts_only_when_a_clause_exists(self):
        self.assertEqual(self.scope("A2-CL-WV-CAND-05", False, mobile="out_of_scope"), (True, []))
        self.assertEqual(self.scope("A2-CL-WV-CAND-16", False, build="in_scope"), (False, []))
        self.assertEqual(self.scope("A2-CL-WV-CAND-16", True, build="in_scope"), (True, []))
        self.assertEqual(self.scope("A2-NEW-30", False, delegate="out_of_scope", history="unclear"), (True, []))

    def test_serious_scope_mistakes(self):
        self.assertEqual(self.scope("A2-NEW-29", mail="out_of_scope", mobile="in_scope"), (False, [5, 4]))
        self.assertEqual(self.scope("A2-CL-WV-CAND-07", price="out_of_scope"), (False, [6]))
        self.assertEqual(self.scope("A2-CL-WV-CAND-05", mobile="unclear"), (False, [7]))

    def effort(self, case, *tasks):
        lines = [{"item_ids": [i], "task": t, "effort_prediction": {"activities": [{"name": t, "deliverable": "", "base_hours": 1}]}} for i, t in tasks]
        row = {"role_output": {"impact": {"estimates": [{"lines": lines}]}}, "a2_partial": {},
               "output": {"agent1": {"items": [{"item_id": "1", "intent": "change_request"}]}}}
        x = rm.agent3(row, rm.answers()["agent3"][case])
        return rm.passed("agent3", x), [rm.SERIOUS.index(k) for k in x["mistakes"]]

    def test_app_work_and_free_fix(self):
        app = [("1", t) for t in ("목록 화면", "조회 API", "기존 로그인 연결", "기능 테스트", "앱 배포 준비")]
        self.assertEqual(self.effort("A3-05", *app), (True, []))
        for n in range(5):
            self.assertFalse(self.effort("A3-05", *app[:n], *app[n + 1:])[0], app[n])
        self.assertEqual(self.effort("A3-05", *app, ("1", "0원 표시 오류 고치기")), (False, [1]))
        self.assertEqual(self.effort("A3-05", *app, ("1", "앱 승인 기능")), (False, [0]))
        self.assertEqual(self.effort("A3-05", *[("2", t) for _, t in app]), (False, [3]))
        self.assertFalse(self.effort("A3-05", *app, ("2", "조회 API"))[0])

    def test_explained_hold_is_not_an_omission(self):
        def score(reason, ask=True):
            row = {"role_output": {"impact": {"questions": [{"target": "pm", "item_ids": ["1"]}] * ask, "estimates": [{"item_ids": ["1"], "status": "not_estimable", "lines": [], "schedule": {"reason": reason}}]}},
                   "a2_partial": {}, "output": {"agent1": {"items": [{"item_id": "1", "intent": "change_request"}]}}}
            return rm.agent3(row, rm.answers()["agent3"]["A3-05"])
        x, y = score("수행할 직군이 없음"), score("")
        self.assertEqual((x["held"], x["mistakes"], rm.passed("agent3", x)), (["1"], [], True))
        self.assertFalse(rm.passed("agent3", y))
        self.assertFalse(rm.passed("agent3", score("수행할 직군이 없음", ask=False)))
        self.assertFalse(rm.passed("agent3", score("정보가 부족함")))
        self.assertEqual((y["held"], y["mistakes"]), ([], [rm.SERIOUS[3]]))

    def test_rejected_output_is_a_model_failure(self):
        from app.agents.base import AgentFailure
        from schema.schemas import AgentError
        exc = AgentFailure(AgentError(code="OUTPUT_INVALID", message="conflict", stage="agent3"))
        budget, cap = SimpleNamespace(refused=[], blocked=[]), SimpleNamespace(failures=[])
        kind, _ = runner.stop_reason({"mode": "normal"}, cap, [], budget, exc)
        self.assertEqual((kind, kind in runner.HALT, kind in runner.INFRA), ("output_rejected", False, False))
        self.assertEqual(runner.stop_reason({"mode": "normal"}, cap, [], budget, KeyError("x"))[0], "harness_error")

    def test_second_review_sheet(self):
        review.confirm2(self.dir / "r.xlsx", "2026-12-25")
        self.assertEqual({k: len(v) for k, v in review.approved_ids(self.dir / "r.xlsx").items()}, {"agent2": 10, "agent3": 10})


    def gate(self, sid, **verdicts):
        gold = rm.answers()["gate"][sid]
        ds = [dict(gap_id=s, action=v.split(":")[0], assumption=(v.split(":") + [""])[1], same_as="x" if v == "SAME" else None) for s, v in verdicts.items()]
        row = dict(isolated_role="gate", role_output=dict(gaps=[dict(gap_id=s, slot=s) for s in verdicts], decisions=ds),
                   model_calls=[dict(role="gate", tool="decide_clarification", output=dict(decisions=ds))])
        out = rm.gate(row, gold)
        return rm.passed("gate", out), out["mistakes"]

    def test_gate_rules_from_user(self):
        self.assertEqual(self.gate("G-01", history_period="ASK", ui_framework="ASSUME:기본 도구"), (True, []))
        self.assertEqual(self.gate("G-01", history_period="ASSUME:최근 1년", ui_framework="IGNORE"), (True, []))
        self.assertEqual(self.gate("G-01", history_period="ASSUME", ui_framework="IGNORE"), (False, ["필요한 내용을 말없이 무시"]))
        self.assertEqual(self.gate("G-01", history_period="DEFER", ui_framework="IGNORE"), (False, []))
        self.assertEqual(self.gate("G-01", history_period="ASK", ui_framework="ASK"), (False, []))
        self.assertEqual(self.gate("G-07", viewer="ASK", absence_only="ASSUME:부재 때만"), (False, ["협의 중인 것을 임의로 결정", "이미 답한 내용을 다시 질문"]))
        for a, b in (("ASK", "SAME"), ("SAME", "ASK")):
            self.assertEqual(self.gate("G-09", users=a, distribution_target=b), (True, []))
        self.assertEqual(self.gate("G-09", users="ASK", distribution_target="ASK"), (False, ["같은 내용을 두 번 질문"]))

    def test_writer_needs_own_sentence_and_reading(self):
        def score(shown, wrote):
            row = dict(isolated_role="writer", role_output=dict(questions=[dict(stage="agent3", text=shown, choices=[])]),
                       model_calls=[dict(role="writer", tool="write_confirmed_questions", output=dict(questions=[dict(question=wrote, choices=[])]))])
            return rm.writer(row, {"topic": "채널"}, [])
        good, swapped = score("알림 채널은 하나인가요?", "알림 채널은 하나인가요?"), score("알림 채널은 무엇인가요?", "다른 문장?")
        self.assertEqual((rm.passed("writer", good), rm.passed("writer", swapped)), (True, False))
        self.assertTrue(rm.draft_passed(good, {"topic": "채널"}, {}))
        self.assertFalse(rm.draft_passed(good, {"topic": "채널"}, {"choices_ok": False, "reason": "x"}))
        good["auto"]["easy"] = False
        self.assertFalse(rm.passed("writer", good))

    def test_fourth_review_sheet(self):
        review.build4(self.dir / "r.xlsx")
        self.assertEqual(review.approved_ids(self.dir / "r.xlsx"), {})
        review.build4(self.dir / "r.xlsx", "2026-12-26")
        self.assertEqual({k: len(v) for k, v in review.approved_ids(self.dir / "r.xlsx").items()}, {"gate": 12, "writer": 10})


class Report(Offline):
    def run_two(self):
        for model in ("luna", "terra"):
            plan.execute_role(self.dir / "runs/supervisor" / model, "supervisor", model, ("OFFLINE", self.ledger(), FakeProvider(), "none"),
                              ids=["SUP-01", "SUP-02"], repeats=2 if model == "luna" else 1)
        rows = report.read(self.dir / "runs")
        return rows

    def test_first_round_and_repeats_are_apart(self):
        rows = {(r["역할"], r["모델"]): r for r in report.summary(self.run_two())}
        luna, terra = rows["supervisor", "luna"], rows["supervisor", "terra"]
        self.assertEqual((luna["표본 수"], luna["반복 횟수"], terra["표본 수"], terra["반복 불일치율"]), (2, 2, 2, ""))
        self.assertNotEqual(luna["반복 불일치율"], "")
        self.assertAlmostEqual(luna["terra 대비 절감률"], .9, places=2)
        self.assertEqual((luna["성공 수(자동 채점)"], luna["점수 상태"]), ("", "정답 검수 전"))

    def test_scores_only_for_approved_cases(self):
        rows = {(r["역할"], r["모델"]): r for r in report.summary(self.run_two(), {"supervisor": {"SUP-01"}})}
        self.assertEqual(rows["supervisor", "luna"]["검수된 표본"], 1)

    def test_token_overrun_is_not_a_format_error(self):
        cut = [{"role": "agent1", "incomplete": "max_output_tokens"}, {"role": "agent1", "incomplete": "max_output_tokens"}]
        self.assertTrue(runner.cut_off(cut, ["agent1"]))
        self.assertFalse(runner.cut_off([*cut, {"role": "agent1", "incomplete": None}], ["agent1"]))

    def test_review_sheet_has_every_case_and_reads_back(self):
        from openpyxl import load_workbook
        need_calculator(self)
        path = self.dir / "review.xlsx"
        review.build(path)
        self.assertEqual(review.approved_ids(path), {})
        book = load_workbook(path)
        for name, col in (("공통 기준", 5), ("Supervisor", 10), ("Agent 1", 8)):
            for r in range(3, book[name].max_row + 1):
                book[name].cell(r, col).value = "승인"
        book["Agent 1"].cell(3, 8).value = "수정"
        book.save(path)
        got = review.approved_ids(path)
        self.assertEqual((len(got["supervisor"]), len(got["agent1"]), "A1-NEW-25" in got["agent1"]), (12, 9, False))
        review.confirm(path, "2026-12-25")
        self.assertEqual({k: len(v) for k, v in review.approved_ids(path).items()}, {"supervisor": 12, "agent1": 10})
        keys = {r[0] for r in review.supervisor_rows()} | {(r[0], r[4]) for r in review.agent1_rows()} | {c[0] for c in review.COMMON}
        self.assertLessEqual(set(review.DECIDED), keys)


class Probe(Offline):
    LOOK = {"thought": "찾기", "lookups": [{"action": "search_jira_issues", "query": q} for q in ("알림", "화면", "연결")]}

    def explore(self, answer, name="probe", ids=("A3-06",), model="luna", **kw):
        t = FakeProvider(answers={"choose_activity_lookups": answer})
        plan.execute_probe(self.dir / name, model, ("OFFLINE", self.ledger(), t, "none"), ids=list(ids), **kw)
        return t, json.loads((self.dir / name / f"{ids[0]}.1.json").read_text())

    def test_real_loop_reads_stand_in_and_scores(self):
        done = {"thought": "끝", "lookups": [], "finish": True, "relevant_keys": ["WVD-15"], "relevant_prs": []}
        n = []
        t, row = self.explore(lambda kw: n.append(1) or (done if len(n) == 2 else self.LOOK))
        self.assertEqual((row["llm_steps"], row["used_lookups"], row["finished"]), (2, 3, True))
        scored = rm.answers()
        self.assertEqual(probe.score_probe(row, scored)["found"], 0.5)

    def test_step_and_lookup_limits_bind(self):
        self.assertEqual(probe.reachable(6, 20), (15, 6))
        self.assertEqual(probe.reachable(6, 6), (6, 4))
        self.assertEqual(probe.reachable(8, 20), probe.reachable(12, 20))    # 8단계 위로는 조회 20회가 먼저 막는다

    def test_astra_and_two_changes_refused(self):
        with self.assertRaises(ValueError):
            self.explore(self.LOOK, model="astra")
        with self.assertRaises(ValueError):
            self.explore(self.LOOK, steps=4, lookups=6)

    def test_lookup_answers_wait_for_review(self):
        from openpyxl import load_workbook
        from eval.selection.limit_report import approved
        path = self.dir / "limits.xlsx"
        review.build3(path)
        self.assertEqual(approved(path), set())
        book = load_workbook(path)
        book["과거 작업 조회"]["E3"] = "승인"
        book.save(path)
        self.assertEqual(approved(path), {"A3-01"})

    def test_explored_activity_is_frozen_for_every_model(self):
        self.explore({"thought": "끝", "lookups": [{"action": "search_jira_issues", "query": "알림"}], "finish": True,
                      "relevant_keys": ["WVD-15"], "relevant_prs": []})
        bodies = []
        for model in ("luna", "terra"):
            t = FakeProvider()
            plan.execute_role(self.dir / model, "agent3", model, ("OFFLINE", self.ledger(), t, "none"), ids=["A3-06"], activity=self.dir / "probe")
            bodies.append([{k: v for k, v in r.items() if k != "model"} for r in t.requests])
        self.assertEqual(bodies[0], bodies[1])


class Spending(Offline):
    def test_expected_cost_under_cap(self):
        sizes = json.loads((cost.HERE / "sizes.json").read_text())
        total = {n: sum(r[3] for r in cost.stages(sizes, m, cost.FINAL_RUNS[n])) for n, m in cost.SCENARIOS.items()}
        self.assertLess(total["중간"], cost.TARGET)
        self.assertLess(max(total.values()), cost.CAP)

    def test_flow_estimate_matches_december_run(self):
        for path, a2, actual in (((1, 1), 8, 136), ((2, 0), 3.5, 59)):
            self.assertAlmostEqual(cost.full_case(plan.BASELINE, path, a2_calls=a2) / actual, 1, delta=0.15)

    def test_stage_keeps_money_for_later_stages(self):
        ledger = self.ledger(total_krw=30000)
        ledger.open_stage("roles", 20000, keep_krw=9000)
        ledger.reserve(stage="roles", role="gate", maximum=20_000 * 10**6, stage_krw=20000, max_attempts=9)
        with self.assertRaises(BudgetStop):                                   # 남은 1만원 중 9천원은 뒤 단계 몫이다
            ledger.reserve(stage="roles2", role="gate", maximum=2_000 * 10**6, stage_krw=5000, max_attempts=9)

    def test_refine_only_where_results_change(self):
        same = {"n": 5, "success": 5, "krw": 100}
        self.assertEqual(limits.refine({4: {**same, "success": 3}, 8: same}), [6])
        self.assertEqual(limits.refine({4: same, 8: {**same, "krw": 105}}), [])
        self.assertEqual(limits.refine({7: {**same, "success": 3}, 8: same}), [])

    def test_limit_triage(self):
        used = [5, 6, 7, 9, 31]
        out = limits.triage(used, 40, (20, 30), stops=True)
        self.assertEqual([out[k]["action"] for k in (30, 20)], ["실행", "실행"])
        self.assertTrue(limits.triage([5, 6], 40, (30,), stops=True)[30]["action"].startswith("생략"))


class Comparison(Offline):
    def test_final_cases_need_a_frozen_candidate(self):
        final, frozen, n = plan.FINAL[:1], self.dir / "frozen.json", iter(range(9))

        def go(models, purpose="final"):
            t = FakeProvider()
            return plan.execute(self.dir / f"f{next(n)}", models, final, provider=("OFFLINE", self.ledger(), t, "none"), purpose=purpose, frozen=frozen)
        candidate = plan.arm("luna", {"gate": "terra", "agent3": "terra"})
        for models, purpose in ((candidate, "final"), (plan.BASELINE, "final"), (candidate, "selection")):
            with self.assertRaises(ValueError):          # 고정하기 전에는 기준 조합도, 다른 용도로도 돌릴 수 없다
                go(models, purpose)
        plan.freeze(frozen, candidate, approval_ref="OFFLINE")
        self.assertEqual(len(go(candidate)["done"]), 1)
        self.assertEqual(len(go(plan.BASELINE)["done"]), 1)
        with self.assertRaises(ValueError):
            go(plan.arm("terra"))
        with self.assertRaises(FileExistsError):
            plan.freeze(frozen, plan.arm("terra"), approval_ref="OFFLINE")

    def test_infra_rows_leave_the_denominator(self):
        self.assertTrue(infra({"stop": {"infra": True}}))
        self.assertFalse(infra({"stop": None}))

    def test_contrast_reports_rerun_and_model_difference(self):
        base = {j: {("c%d" % i, "h", "normal"): i % 2 == 0 for i in range(9)} for j in (1, 2, 3)}
        cand = {j: {k: True for k in base[1]} for j in (1, 2, 3)}
        text = json.dumps(contrast(base, cand), ensure_ascii=False, default=str)
        self.assertTrue(text)


if __name__ == "__main__":
    unittest.main()

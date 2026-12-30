"""Agent 3 진행 자료 탐색 평가. 운영 ActivityProbe를 그대로 돌리고, Jira·GitHub 대신 합성 자료(activity.json)를 읽는다.

전체 흐름 평가는 고정 자료 하나를 바로 넣어 이 탐색을 건너뛴다. 그래서 조회 한도는 여기서 따로 본다.
운영에서 이 탐색은 Supervisor용 모델을 쓰고 한 단계에 조회를 최대 3개 고른다(AGENT3_PROBE_BATCH_SIZE=3).
"""
from pathlib import Path
from unittest.mock import patch
import json
import time

from app.agents.agent3.activity_probe import ActivityProbe
from app.integrations.work_activity.base import WorkActivityTools
from app.integrations.work_activity.fake import FakeWorkActivitySource
from eval.clarifier import clients as c
from eval.clarifier.dependencies import provider_only_network

from .runner import HALT, HERE, INFRA, Limits, make_client, model_allowlist, stop_reason
from .safety import TimedTransport, latency
from .states import FIXED_TIME

BATCH = 3
DEFAULT = {"steps": ActivityProbe.batch_max_steps, "lookups": 20}
PROBE_TOOLS = ("choose_activity_lookup", "choose_activity_lookups")


def source():
    return FakeWorkActivitySource(HERE / "activity.json")


def targets(spec):
    return [{"number": n, "text": i["text"]} for n, i in enumerate((i for i in spec["items"] if i["intent"] == "change_request"), 1)]


class _Recorder:
    def __init__(self, client):
        self.client, self.calls, self.failures = client, [], []

    def complete_structured(self, **kw):
        row = {"role": "activity", "tool": kw["tool_name"], "status": "error"}
        self.calls.append(row)
        try:
            result = self.client.complete_structured(**kw)
        except Exception as exc:                         # 운영 탐색은 모델 실패를 삼키므로 여기서 기록해 둔다
            code = getattr(getattr(exc, "error", None), "code", None)
            row.update(error=type(exc).__name__, code=code)
            self.failures.append({"role": "activity", "tool": kw["tool_name"], "code": code})
            raise
        row.update(status="ok", output=result.parsed.model_dump(mode="json"))
        return result


def explore(spec, llm, *, steps, lookups):
    """운영 탐색 루프를 한도만 바꿔 실행한다."""
    tools = WorkActivityTools(source(), budget=lookups, clock=lambda: FIXED_TIME)
    with patch.object(ActivityProbe, "batch_max_steps", steps):
        snapshot = ActivityProbe(llm, tools, batch_size=BATCH).run(targets(spec), project_id="offline-selection")
    return snapshot, tools


def run_probe(spec, folder, model, *, repeat=1, steps=DEFAULT["steps"], lookups=DEFAULT["lookups"], provider):
    if model == "astra":
        raise ValueError("Astra는 반복 조회와 활동 탐색에 쓰지 않는다")
    if not 2 <= steps <= 12 or not 1 <= lookups <= 20:
        raise ValueError("limits")
    ref, ledger, transport, key = provider
    calls, budget, timed = [], Limits(ledger, {}), TimedTransport(transport)
    path = Path(folder) / f"{spec['id']}.{repeat}.json"
    Path(folder).mkdir(parents=True, exist_ok=True)
    started, failure, snapshot, tools = time.monotonic(), None, None, None
    with model_allowlist(), patch.dict(c.TOOL_ROLES, dict.fromkeys(PROBE_TOOLS, "supervisor")), path.open("x") as f:
        client = _Recorder(make_client("supervisor", model, transport=timed, ledger=budget, calls=calls, key=key)[0])
        try:
            with provider_only_network():
                snapshot, tools = explore(spec, client, steps=steps, lookups=lookups)
        except Exception as exc:
            failure = exc
        wall = round(1000 * (time.monotonic() - started))
        attempts = [{k: t.get(k) for k in ("attempt_id", "role", "model", "usage", "latency_ms", "status", "cost_micro_krw",
                                           "reserved_micro_krw", "error_type", "error_classification")} for t in calls]
        cap = type("Calls", (), {"failures": client.failures})
        broken = failure or (RuntimeError("model") if client.failures else None)
        kind, detail = stop_reason({"mode": "normal"}, cap, attempts, budget, broken)
        ok = [x["output"] for x in client.calls if x["status"] == "ok"]
        row = dict(id=spec["id"], repeat=repeat, model=model, steps=steps, lookups=lookups, offline=False, terminal="role_done" if snapshot else "stopped",
                   isolated_role="activity", stop={"kind": kind, "detail": detail, "halt": kind in HALT, "infra": kind in INFRA} if kind else None,
                   snapshot=snapshot.model_dump(mode="json") if snapshot else None, used_lookups=tools.calls if tools else None,
                   llm_steps=len(client.calls), finished=bool(ok and ok[-1]["finish"]), model_calls=client.calls, attempts=attempts,
                   ms=wall, latency=latency(timed.intervals, wall, "serial"),
                   unconfirmed_micro_krw=sum(t["reserved_micro_krw"] for t in attempts if t["cost_micro_krw"] is None))
        json.dump(row, f, ensure_ascii=False, default=str)
    return row


def score_probe(row, book):
    """비슷한 완료 작업을 찾아 남겼는지 본다. 한도 때문에 끝났는지도 함께 센다."""
    if (row.get("stop") or {}).get("infra") or not row["snapshot"]:
        return None
    gold = book["activity"]
    kept = {i["key"] for i in row["snapshot"]["issues"]} | {k for p in row["snapshot"]["pull_requests"] for k in p.get("issue_keys", [])}
    want, wrong = gold["cases"][row["id"]], gold["misleading"].get(row["id"], [])
    return {"found": sum(k in kept for k in want) / len(want), "misleading": any(k in kept for k in wrong),
            "lookups": row["used_lookups"], "steps": row["llm_steps"], "finished": row["finished"],
            "stopped_by_limit": not row["finished"] or row["used_lookups"] >= row["lookups"]}


def reachable(steps, lookups):
    """모델이 매 단계 조회 3개를 꽉 채워 고를 때 실제로 쓰는 조회 수와 모델 호출 수. 한도 조합이 서로 구별되는지 미리 본다."""
    class Endless:
        n = 0

        def complete_structured(self, **kw):
            Endless.n += 1
            words = ["알림", "메일", "연결", "화면", "PDF", "목록", "권한", "조회"]
            batch = [{"action": "search_jira_issues", "query": words[(Endless.n * 3 + i) % len(words)]} for i in range(BATCH)]
            return type("R", (), {"parsed": kw["schema"].model_validate({"thought": "점검", "lookups": batch})})
    from .roles import AGENT3
    _, tools = explore(AGENT3[5], Endless(), steps=steps, lookups=lookups)
    return tools.calls, Endless.n


if __name__ == "__main__":
    for steps in (2, 4, 6, 8, 12):
        print(steps, {b: reachable(steps, b) for b in (2, 6, 12, 20)})

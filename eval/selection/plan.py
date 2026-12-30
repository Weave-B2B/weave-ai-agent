"""No provider constructed here. Use one fresh folder per arm."""
import json
from pathlib import Path
from .runner import load,ROLES,run,HERE,configure_calc_cache,validate_models,ASTRA_ROLES
from .metrics import infra,score,summary
from .audit import save
from .safety import BudgetStop, require_calculator, require_current_prompts
from .split import DEV, FINAL_SOURCES, check_ids
SAMPLE = DEV
FINAL = FINAL_SOURCES
def arm(model,overrides=None):
    return validate_models({**dict.fromkeys(ROLES,model),**(overrides or {})})

def comparison_arms():
    plans={name:arm(name) for name in ('luna','terra','sol')}
    for role in ASTRA_ROLES:
        for model in ('terra','sol','astra'):
            plans[f'{role}-{model}']=arm('luna',{role:model})
    return plans

def role_comparison(results,role,margin=None):
    from .metrics import compare
    if role not in ASTRA_ROLES:
        raise ValueError(role)
    return compare({'luna':results['luna'],**{m:results[f'{role}-{m}'] for m in ('terra','sol','astra')}},reference='astra',margin=margin)

class ArmStopped(BudgetStop):
    """실행 묶음을 더 진행하면 안 되는 상태. 끝난 사례의 결과는 이미 저장돼 있다."""


BASELINE = {**dict.fromkeys(ROLES, "luna"), "gate": "terra"}   # weave-infra dev 배포 설정과 같은 조합


def condition_arm(models, limits, a2_steps):
    return {"models": models, "limits": limits or {"total": 40}, "a2_steps": a2_steps}


def freeze(path, models, limits=None, a2_steps=8, *, approval_ref):
    """개발용 결과로 고른 최종 후보를 고정한다. 최종 확인을 시작한 뒤에는 바꿀 수 없다."""
    if not approval_ref:
        raise ValueError("approval_ref")
    with Path(path).open("x") as f:
        json.dump({**condition_arm(validate_models(models), limits, a2_steps), "approval_ref": approval_ref}, f)


def read_frozen(path):
    if not path or not Path(path).exists():
        return None
    data = json.loads(Path(path).read_text())
    return {k: data[k] for k in ("models", "limits", "a2_steps")}


def condition(env, mode, models, limits, a2_steps, repeat):
    return dict(kind="full", input_hash=env["input_hash"], mode=mode, models=models, limits=limits,
                a2_steps=a2_steps, repeat=repeat)


def execute(folder, models, ids=SAMPLE, limits=None, k=1, provider=None, a2_steps=8, *, parallel=True, store=None,
            resume=False, retry_ref=None, purpose="selection", frozen=None):
    """한 조건을 모든 사례에 k회 실행한다. 진행 상황은 arm.json에 남는다.

    - 형식 오류, 호출 제한 도달은 그 사례만 끝내고 계속한다.
    - 미확정 비용, 예산 소진, 제공자 거절, 평가 환경 오류는 즉시 멈추고 남은 사례를 '미실행'으로 남긴다.
    - resume=True면 미실행 사례만 이어서 돌린다. 인프라 문제로 끝난 사례는 retry_ref(승인 번호)가 있을 때만 다시 돌린다.
    - store를 주면 같은 조건의 이전 결과를 복사해 쓰고 비용을 다시 쓰지 않는다.
    """
    folder = Path(folder)
    limits = limits or {"total": 40}
    pool = {e["case_id"]: (e, m) for e, m in load()}
    if purpose == "limits":                              # 긴 요청·여러 항목 요청을 더해 전체 호출 한도를 본다
        from .roles import STRESS
        from .states import environment
        pool.update({s["id"]: (environment(s), "normal") for s in STRESS})
    if not ids or len(set(ids)) != len(ids) or not set(ids) <= pool.keys() or k < 1:
        raise ValueError("sample")
    if provider:                                         # 유료 실행에서만 용도를 강제한다. 오프라인 대본 점검은 제외
        check_ids([i for i in ids if not i.startswith("STRESS-")] if purpose == "limits" else ids,
                  "selection" if purpose == "limits" else purpose)
        if purpose == "final":
            target = condition_arm(models, limits, a2_steps)
            if read_frozen(frozen) is None or target not in (read_frozen(frozen), condition_arm(BASELINE, None, 8)):
                raise ValueError("최종 확인은 고정한 최종 후보와 기준 조합으로만 실행한다")
    jobs = [(cid, i, condition(*pool[cid], models, limits, a2_steps, i),
             lambda cid=cid, i=i: run(*pool[cid], folder, models, limits, repeat=i, a2_steps=a2_steps, provider=provider,
                                      parallel=parallel)) for i in range(1, k + 1) for cid in ids]
    return drive(folder, jobs, {"models": models, "limits": limits, "a2_steps": a2_steps, "k": k}, provider, store, resume, retry_ref)


def execute_role(folder, role, model, provider=None, *, repeats=None, ids=None, a2_steps=8, activity=None, store=None,
                 resume=False, retry_ref=None):
    """한 역할을 고정 입력으로 실행한다. 다른 역할은 대본이 답하므로 비용은 이 역할에서만 생긴다.

    repeats를 비우면 roles.PLAN의 횟수를 쓴다. 1회차를 모두 끝낸 뒤 2회차로 넘어간다.
    activity에 execute_probe 결과 폴더를 주면 그때 고정된 진행 자료를 Agent 3 입력으로 쓴다(모든 모델이 같은 자료).
    """
    from . import roles
    from .states import Isolation
    if model not in roles.PLAN[role]:
        raise ValueError(f"{role}에는 {model}을 쓰지 않는다")
    specs = {s["id"]: s for s in roles.SPECS[role]}
    ids, folder = list(ids or specs), Path(folder)
    check_ids([specs[i]["case"] for i in ids if "case" in specs[i]], "role")
    models, limits = arm("luna", {role: model}), {"total": 40}

    data = {i: json.loads((Path(activity) / f"{i}.1.json").read_text())["snapshot"] for i in ids} if activity else {}
    extra = {"activity": {i: v["snapshot_hash"] for i, v in data.items()}} if data else {}

    def job(sid, i):
        iso = Isolation(specs[sid], role, data.get(sid))
        return run(iso.env, "normal", folder, models, limits, repeat=i, a2_steps=a2_steps, provider=provider, isolate=iso)
    jobs = [(sid, i, dict(kind="role", role=role, spec=specs[sid], model=model, a2_steps=a2_steps if role == "agent2" else None,
                           repeat=i, **extra),
             lambda sid=sid, i=i: job(sid, i)) for i in range(1, (repeats or roles.PLAN[role][model]) + 1) for sid in ids]
    return drive(folder, jobs, {"role": role, "model": model, "a2_steps": a2_steps}, provider, store, resume, retry_ref)


def execute_probe(folder, model, provider, *, steps=None, lookups=None, repeats=1, ids=None, store=None, resume=False, retry_ref=None):
    """Agent 3 진행 자료 탐색만 실행한다. 한도는 한 번에 하나만 바꾼다."""
    from . import probe, roles
    limit = {"steps": steps or probe.DEFAULT["steps"], "lookups": lookups or probe.DEFAULT["lookups"]}
    if sum(limit[k] != v for k, v in probe.DEFAULT.items()) > 1:
        raise ValueError("한 번에 한 변수만 바꾼다")
    specs, folder = {s["id"]: s for s in roles.AGENT3}, Path(folder)
    ids = list(ids or specs)
    check_ids([specs[i]["case"] for i in ids if "case" in specs[i]], "role")
    jobs = [(sid, i, dict(kind="probe", spec=specs[sid], model=model, repeat=i, **limit),
             lambda sid=sid, i=i: probe.run_probe(specs[sid], folder, model, repeat=i, provider=provider, **limit))
            for i in range(1, repeats + 1) for sid in ids]
    return drive(folder, jobs, {"role": "activity", "model": model, **limit}, provider, store, resume, retry_ref)


def drive(folder, jobs, status, provider, store, resume, retry_ref):
    if provider:
        require_calculator()
        require_current_prompts()
    folder.mkdir(parents=True, exist_ok=resume)
    configure_calc_cache(folder / "backend-calc-cache.json")
    done, reused, transient = [], [], 0
    stop = None
    for cid, i, where, start in jobs:
        path = folder / f"{cid}.{i}.json"
        if path.exists():
            old = json.loads(path.read_text())
            if not (old.get("stop") or {}).get("infra"):
                done.append([cid, i])
                continue
            if not retry_ref:
                stop = {"kind": "needs_retry_approval", "case": cid, "repeat": i}
                break
            n = 1
            while (kept := folder / f"{cid}.{i}.attempt{n}.json").exists():
                n += 1
            path.rename(kept)                            # 이전 시도의 기록과 비용은 지우지 않는다
        key = store.key(**where) if store and provider else None
        saved = store.get(key) if key else None
        if saved:
            path.write_text(json.dumps({**saved, "reused": True}, ensure_ascii=False))
            done.append([cid, i])
            reused.append([cid, i])
            continue
        row = start()
        why = row["stop"] or {}
        if not why.get("infra"):
            done.append([cid, i])
            transient = 0
            if key:
                store.put(key, path)
        else:
            transient += 1
        if why.get("halt") or transient >= 2:            # 제공자 장애가 이어지면 호출을 계속하지 않는다
            stop = {"kind": why["kind"], "case": cid, "repeat": i, "detail": why.get("detail")}
            break
    remaining = [[c, i] for c, i, *_ in jobs if [c, i] not in done]
    status = {**status, "planned": len(jobs), "done": done, "reused": reused, "not_run": remaining, "stop": stop,
              "ledger": provider[1].status() if provider else None}
    (folder / "arm.json").write_text(json.dumps(status, ensure_ascii=False, indent=1))
    if stop:
        raise ArmStopped(f"{stop['kind']}: 완료 {len(done)}건, 미실행 {len(remaining)}건")
    return status


def read_arm(folder, reviews, ids=SAMPLE, k=1):
    """검토가 끝난 실행 묶음을 요약한다. 인프라 문제로 끝난 실행은 분모에서 빼고 건수와 미확정 비용을 따로 적는다."""
    scored, configs, runs, dropped, unconfirmed = [], set(), {}, [], 0
    for cid in ids:
        for j in range(1, k + 1):
            name = f"{cid}.{j}.json"
            row = json.loads((Path(folder) / name).read_text())
            if (cid, j) != (row["id"], row["repeat"]):
                raise ValueError("run mismatch")
            configs.add(json.dumps([row["models"], row["limits"], row["a2_steps"]], sort_keys=True))
            unconfirmed += row.get("unconfirmed_micro_krw", 0)
            if infra(row):
                dropped.append([cid, j, row["stop"]["kind"]])
                continue
            label = reviews[name]
            if label["repeat"] != j or label["input_hash"] != row["input_hash"]:
                raise ValueError("review mismatch")
            scored.append(score(row, label))
            runs.setdefault(j, {})[cid, row["input_hash"], row["mode"]] = scored[-1]["ok"]
    if len(configs) != 1:
        raise ValueError("mixed conditions")
    complete = {c for c in ids if not any(d[0] == c for d in dropped)}
    kept = [r for r in scored if r["id"] in complete]            # 반복이 모두 남은 사례만 pass^k에 쓴다
    result = summary(kept, k) if kept else {}
    return {**result, "infra_dropped": dropped, "unconfirmed_krw": unconfirmed / 1e6, "runs": runs}, runs.get(1, {})


if __name__=='__main__':
    cols='그룹 사례수 성공수 성공률 치명오류수 치명오류율 총원 성공당원 지연P50ms 지연P95ms 전체호출P50 전체호출P95 경로정확도 도구정확도 중복률 k 모두성공률 비교기준 승 패 불일치율 차이pp CI하한 CI상한 허용손실 판정'.split()
    save(HERE/'models.csv',[dict.fromkeys(cols,'')|{'그룹':m} for m in [*comparison_arms(),'조합A','조합B']])
    save(HERE/'limits.csv',[dict.fromkeys('구분 역할 한도 n 활성n 호출P50 호출P95 성공보존율 실측성공률 차단률 대기 오류 부분결과 치명오류율 비용원'.split(),'')|{'구분':kind,'역할':r} for kind in ('로그','재실행') for r in ['total',*ROLES,'A2 steps/item','A2 search_docs/item','A2 get_section/item','A2 submit_judgment fallback','A3 probe steps','A3 activity tools','Clarifier activity tools','Supervisor steps']])

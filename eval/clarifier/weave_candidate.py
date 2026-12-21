"""Adapter, validator, E2E runner, and Pilot planner for clarifier_weave_candidate.

Reuses existing eval.clarifier (phase2, fixtures, score, budget, replay) and
production runtime (RunSupervisorRuntime, LlmAgent1, Agent2, LlmAgent3, Clarifier)
without modifying frozen Dev20/Regression/Blind40 manifests or leaking gold.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import threading
from time import perf_counter
from unittest.mock import patch

from .budget import BudgetStop, micro_krw
from .clients import E2E_CANDIDATES, MODELS, RatePacer, RoleRouter, build_client, digest
from .dataset import ROOT, load_jsonl, sha256
from .dependencies import configure_calc_cache, frozen_dependencies, no_network, provider_only_network
from .live_pilot import DurableTraces
from .phase1 import DEFAULT_PACING_SEC, MODEL_RATES, OUTPUT_CAPS, make_plan
from .phase2 import Evaluation, fixed_writer_input, frozen_gate_input, run_gate, run_writer, structure
from .project_dependencies import ProjectDependencies, resolve_project_dependencies
from .replay import run_partial_replay
from .run import FixtureUnavailable, ScriptedClient
from . import score as eval_score

CANDIDATE_DATA = ROOT / "eval/dataset/clarifier_weave_candidate"
# External archives must be provided explicitly; never store a developer's local path.
BLIND_ARCHIVE: Path | None = None
DEV_CASES_PATH = ROOT / "eval/dataset/clarifier/cases.jsonl"
REG_CASES_PATH = ROOT / "eval/dataset/clarifier_regression/cases.jsonl"

FORBIDDEN_GOLD_KEYS = frozenset({
    "expected_scope",
    "expected_block_level",
    "expected_supervisor_behavior",
    "question_rubric",
    "gold_gaps",
    "expected_state",
    "expected_continuation",
    "fault_expected_scope",
    "formal_scoring",
    "provenance",
    "evidence_locators",
    "final_confirmation_policy",
    "choice_rubric",
    "allowed_option_meanings",
    "free_input_condition",
    "option_requirement",
})

PILOT_CANDIDATE_IDS = [
    "CL-WV-CAND-02",  # 명확한 기존 결함 시정 (no-question clear_request + false zero)
    "CL-WV-CAND-06",  # 다국어 비용 문의 (estimate_only, 승인·개발 요구 금지)
    "CL-WV-CAND-09",  # 메일 조회(IN) + 모바일 앱(OUT) 혼합 분리
    "CL-WV-CAND-15",  # 뒤로가기(IN) + 미특정 화면(unclear) 항목별 부분 차단
    "CL-WV-CAND-18",  # 대리 발송 "모름/나중에" 보류 및 질문 반복 방지
]

PILOT_E2E_IDS = [
    "CL-WV-CAND-02",
    "CL-WV-CAND-06",
    "CL-WV-CAND-09",
    "CL-WV-CAND-10",  # 추가 1: 타인 계정 발송(권한·승인 절차 선택형 정책 질문 + CAND-18 선행)
    "CL-WV-CAND-13",  # 추가 2: 상시 운영 확대(필수 SLA·지원 범위 선택형 질문)
    "CL-WV-CAND-15",
    "CL-WV-CAND-18",
]

E2E_INPUT_CEILINGS = {
    "agent1": 36_000,
    "agent2": 90_000,
    "search": 48_000,
    "gate": 140_000,
    "writer": 48_000,
    "agent3": 80_000,
    "supervisor": 60_000,
}

E2E_PILOT_STAGE = "candidate-e2e-pilot-20261216"
E2E_PILOT_STAGE_KRW = "4000"

_WS = re.compile(r"\s+")


def _strip_forbidden_check(value, path="root"):
    serialized = json.dumps(value, ensure_ascii=False)
    for key in FORBIDDEN_GOLD_KEYS:
        if f'"{key}"' in serialized:
            raise FixtureUnavailable(f"gold key leaked into model/runner input ({path}): {key}")


def verify_blind_manifest_only(blind_dir: Path | None = BLIND_ARCHIVE) -> dict:
    """Verify Blind40 manifest hashes and overlap metadata WITHOUT opening Blind raw text or gold."""
    if blind_dir is None:
        return {"present": False, "path": None}
    blind_dir = Path(blind_dir)
    manifest_path = blind_dir / "manifest.json"
    if not manifest_path.is_file():
        return {"present": False, "path": str(blind_dir)}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    file_checks = {
        rel: (sha256(blind_dir / rel) == expected)
        for rel, expected in manifest.get("files_sha256", {}).items()
    }
    role_manifest_path = blind_dir / "roles/manifest.json"
    role_source_checks = {}
    if role_manifest_path.is_file():
        rm = json.loads(role_manifest_path.read_text(encoding="utf-8"))
        role_source_checks = {
            rel: (sha256(ROOT / rel) == expected)
            for rel, expected in rm.get("sources_sha256", {}).items()
        }
    return {
        "present": True,
        "version": manifest.get("version"),
        "status": manifest.get("status"),
        "blind_count": manifest.get("blind_count"),
        "families": manifest.get("families"),
        "dev_family_overlap": manifest.get("dev_family_overlap"),
        "files_sha256_ok": all(file_checks.values()),
        "file_checks": file_checks,
        "role_sources_sha256_ok": all(role_source_checks.values()) if role_source_checks else None,
        "role_source_checks": role_source_checks,
        "raw_contents_opened": False,
    }


def validate_candidate(data: Path = CANDIDATE_DATA, *, blind_dir: Path | None = BLIND_ARCHIVE) -> dict:
    """Validate candidate manifest, hashes, DTO boundary, locators, retrieval isolation, and overlap."""
    from app.kb.loader import retrieval_sources
    from schema.schemas import Agent1Input

    data = Path(data)
    manifest = json.loads((data / "manifest.json").read_text(encoding="utf-8"))
    for rel, expected in manifest["files_sha256"].items():
        if sha256(data / rel) != expected:
            raise ValueError(f"candidate file hash mismatch: {rel}")
    for rel, expected in manifest["sources_sha256"].items():
        if sha256(ROOT / rel) != expected:
            raise ValueError(f"candidate source drift: {rel}")

    requests = load_jsonl(data / "requests.jsonl")
    gold = load_jsonl(data / "gold.jsonl")
    inputs = load_jsonl(data / "agent1_inputs.jsonl")
    if not (len(requests) == len(gold) == len(inputs) == 20):
        raise ValueError("expected 20 candidate requests, gold rows, and Agent1Input rows")
    req_ids = [r["case_id"] for r in requests]
    if len(set(req_ids)) != 20 or req_ids != [g["case_id"] for g in gold] or req_ids != [i["case_id"] for i in inputs]:
        raise ValueError("candidate case_id alignment mismatch")

    deps = resolve_project_dependencies(manifest["project_id"], manifest["baseline"]["baseline_id"])
    for r, g, row in zip(requests, gold, inputs):
        if FORBIDDEN_GOLD_KEYS & r.keys():
            raise ValueError(f"forbidden gold key in request: {r['case_id']}")
        _strip_forbidden_check(row["agent1_input"], path=f"agent1_inputs:{row['case_id']}")
        dto = Agent1Input.model_validate(row["agent1_input"])
        if dto.context.project_id != deps.project_id or dto.context.baseline_id != deps.baseline_id:
            raise ValueError(f"project/baseline mismatch: {r['case_id']}")
        for item in g["items"]:
            for locator in item["evidence_locators"]:
                if not any(locator in s["heading"] or locator in s["text"] for s in deps.sections):
                    raise ValueError(f"missing baseline locator {locator} for {r['case_id']}")

    dev_cases = load_jsonl(DEV_CASES_PATH)
    reg_cases = load_jsonl(REG_CASES_PATH)
    existing_ids = {c["case_id"] for c in dev_cases + reg_cases}
    existing_families = {c["family_id"] for c in dev_cases + reg_cases}
    cand_families = {g["family_id"] for g in gold}
    id_overlap = sorted(existing_ids & set(req_ids))
    family_overlap = sorted(existing_families & cand_families)
    if id_overlap or family_overlap:
        raise ValueError(f"candidate overlaps existing dev/regression: ids={id_overlap}, families={family_overlap}")

    ret_paths = retrieval_sources()
    eval_in_retrieval = [str(p) for p in ret_paths if "eval" in p.parts or "clarifier_weave_candidate" in str(p)]
    if eval_in_retrieval:
        raise ValueError(f"eval paths leaked into retrieval_sources: {eval_in_retrieval}")

    return {
        "version": manifest["version"],
        "status": manifest["status"],
        "cases": len(requests),
        "blind_count": manifest["blind_count"],
        "role_fixtures_ready": manifest["role_fixtures_ready"],
        "formal_scoring": manifest["formal_scoring"],
        "retrieval_isolation_ok": not eval_in_retrieval,
        "dev_reg_id_overlap": id_overlap,
        "dev_reg_family_overlap": family_overlap,
        "blind_check": verify_blind_manifest_only(blind_dir),
        "rate_card_audit": deps.provenance["snapshot_rate_card_audit"],
        "paid_calls": 0,
    }


def _agent3_dependency_bundle(deps: ProjectDependencies, agent3_input_dict: dict, quote_checks: list[dict] | None = None) -> dict:
    return {
        "agent3_input": agent3_input_dict,
        "rate_card": deepcopy(deps.rate_card),
        "baselines": deepcopy(deps.baselines),
        "documents": deepcopy(deps.documents),
        "sections": deepcopy(deps.sections),
        "workbook": deepcopy(deps.workbook),
        "schedule": deepcopy(deps.schedule),
        "prompt_version": deps.prompt_version,
        "prompt_sha256": deps.prompt_sha256,
        "effort_rules": deepcopy(deps.effort_rules),
        "quote_checks": list(quote_checks or []),
        "superseded_baselines": {},
        "calc_policy": deepcopy(deps.calc_policy),
        "calculation_responses": deepcopy(deps.calculation_responses),
        "work_activity": deepcopy(deps.work_activity),
    }


def load_e2e_inputs(data: Path = CANDIDATE_DATA, *, case_ids: list[str] | tuple[str, ...] | None = None) -> list[dict]:
    """Load gold-free E2E inputs paired with verified ProjectDependencies."""
    from schema.schemas import Agent1Input

    data = Path(data)
    inputs_by_id = {r["case_id"]: r for r in load_jsonl(data / "agent1_inputs.jsonl")}
    req_by_id = {r["case_id"]: r for r in load_jsonl(data / "requests.jsonl")}
    wanted = list(case_ids) if case_ids is not None else list(inputs_by_id)
    envs = []
    for cid in wanted:
        if cid not in inputs_by_id or cid not in req_by_id:
            raise FixtureUnavailable(f"unknown candidate case_id: {cid}")
        raw_req = req_by_id[cid]
        if FORBIDDEN_GOLD_KEYS & raw_req.keys():
            raise FixtureUnavailable(f"forbidden gold key in request row: {cid}")
        a1in = deepcopy(inputs_by_id[cid]["agent1_input"])
        _strip_forbidden_check(a1in, path=f"e2e_agent1_input:{cid}")
        dto = Agent1Input.model_validate(a1in)
        deps = resolve_project_dependencies(dto.context.project_id, dto.context.baseline_id)
        envs.append(
            {
                "case_id": cid,
                "title": raw_req["title"],
                "agent1_input": dto.model_dump(mode="json"),
                "dependencies": deps,
                "scenario_variants": list(raw_req.get("scenario_variants") or ["normal"]),
                "input_hash": digest(dto.model_dump(mode="json")),
            }
        )
    return envs


def build_candidate_controlled_fixture(
    request_row: dict,
    *,
    agent1_output: dict,
    agent2_output: dict,
    candidate_gaps: list[dict] | None = None,
    origin: str = "controlled_precondition_reviewed",
    require_reviewed_upstream: bool = True,
) -> dict:
    """Build a phase2/replay-compatible controlled fixture without synthetic/Monomarket fallback.

    Upstream typed A1/A2 outputs MUST be explicitly provided and marked as reviewed/authored
    controlled preconditions; Gold labels are never read or copied here.
    """
    from app.agents.target_guard import blocked_target_ids
    from app.agents.agent3.contracts import ProvisionalAgent3Input
    from schema.schemas import Agent1Input, Agent1Output, Agent2Output, InfoGap, is_scope_target

    if require_reviewed_upstream and origin != "controlled_precondition_reviewed":
        raise FixtureUnavailable("controlled replay requires explicitly reviewed A1/A2 preconditions")
    _strip_forbidden_check(request_row, path="controlled_request")
    _strip_forbidden_check(agent1_output, path="controlled_a1")
    _strip_forbidden_check(agent2_output, path="controlled_a2")

    a1in_dict = {
        "context": {k: request_row[k] for k in ("project_id", "case_id", "baseline_id", "baseline_as_of")},
        "channel": request_row["channel"],
        "received_at": request_row["received_at"],
        "sender_role": request_row["sender_role"],
        "subject": request_row["title"],
        "message_text": request_row["message_text"],
        "thread_context": request_row.get("history") or [],
    }
    a1in = Agent1Input.model_validate(a1in_dict)
    a1 = Agent1Output.model_validate(agent1_output)
    a2 = Agent2Output.model_validate(agent2_output)
    a1.meta.model = "offline:fixed-upstream"
    a1.meta.result_id = f"FIXED-{a1in.context.case_id}-agent1"
    a2.meta.model = "offline:fixed-upstream"
    a2.meta.result_id = f"FIXED-{a1in.context.case_id}-agent2"
    a2.context = a1in.context.model_copy(deep=True)
    deps = resolve_project_dependencies(a1in.context.project_id, a1in.context.baseline_id)

    gaps = [InfoGap.model_validate(g).model_dump(mode="json") for g in (candidate_gaps or [])]
    if not gaps:
        gaps = [g.model_dump(mode="json") for g in [*a1.gaps, *a2.gaps]]

    blocked = blocked_target_ids(a1)
    items = [i for i in a1.items if i.item_type not in {"constraint", "deadline", "dependency"}]
    constraints = [i for i in a1.items if i not in items]
    targets = [i.item_id for i in items if i.intent == "change_request" and i.item_id not in blocked]
    a3_input = ProvisionalAgent3Input(
        context=a1in.context,
        items=items,
        constraints=constraints,
        a2_result=a2.model_copy(deep=True),
        received_at=a1in.received_at,
        rate_card_id=deps.rate_card_id,
        target_item_ids=targets,
        answers=a1in.answers,
        request_text=a1in.message_text,
        work_activity=deps.work_activity,
    )
    sections_by_key = {(s["doc_id"], s["section_id"]): s for s in deps.sections}
    checks = []
    for a in a2.assessments:
        for ev in a.evidence:
            sec = sections_by_key.get((ev.doc_id, ev.section_id))
            checks.append({
                "doc_id": ev.doc_id,
                "section_id": ev.section_id,
                "quote": ev.quote,
                "verified": bool(sec and _WS.sub("", ev.quote) in _WS.sub("", sec["text"])),
            })

    agent3_bundle = _agent3_dependency_bundle(deps, a3_input.model_dump(mode="json"), checks)
    scoped = sorted(i.item_id for i in items if is_scope_target(i))
    supervisor = {
        "state_summary": {
            "items": [i.model_dump(mode="json") for i in items],
            "message_text": a1in.message_text,
            "scope": a2.model_dump(mode="json"),
            "impact": None,
            "answers": [],
            "quote_links": {},
            "pm_judgments": {},
            "needs": [],
        },
        "allowed_actions": ["hold", "estimate_impact"] if targets else ["hold", "draft_documents"],
        "item_ids": sorted(i.item_id for i in items),
        "scope_item_ids": [],
        "all_scope_item_ids": scoped,
        "assessed_item_ids": scoped,
        "estimate_item_ids": targets,
        "unlinked_quote_ids": [],
    }
    coord_input = {
        "case_id": request_row["case_id"],
        "analysis_goal": "pre_approval_quote",
        "request": {"message_text": a1in.message_text, "request_revision": a1in.context.request_revision},
        "items": [{"item_id": i.item_id, "text": i.text} for i in items],
        "candidate_gaps": gaps,
        "history": [],
        "tool_snapshots": [],
        "available_owners": ["agent", "tool", "pm", "client", "technical_owner"],
    }
    envelope_input = {
        "agent1_input": a1in.model_dump(mode="json"),
        "agent1_output": a1.model_dump(mode="json"),
        "agent2_output": a2.model_dump(mode="json"),
        "agent3": agent3_bundle,
        "supervisor": supervisor,
        "coordination_input": coord_input,
        "a3_candidate_gaps": [g for g in gaps if g["stage"] == "agent3"],
        "item_aliases": {i.item_id: i.item_id for i in items},
    }
    return {
        "case_id": request_row["case_id"],
        "family_id": f"weave-candidate-{request_row['case_id'].lower()}",
        "review_status": "review_needed",
        "origin": origin,
        "synthetic_scope_precondition": False,
        "synthetic_a3_role_precondition": False,
        "input": envelope_input,
        "input_hash": digest(envelope_input),
    }


def _verify_quote_against_sections(sections_map: dict, events: list[dict]):
    def verify(quote: str, doc_id: str, section_id: str) -> dict:
        sec = sections_map.get((doc_id, section_id))
        if sec is None or not (quote or "").strip():
            events.append({"tool": "verify_quote", "doc_id": doc_id, "section_id": section_id, "verified": False})
            return {"verified": False, "matched_text": None}
        text = sec["text"]
        chars = [(i, c) for i, c in enumerate(text) if not c.isspace()]
        flat = "".join(c for _, c in chars)
        q = _WS.sub("", quote)
        k = flat.find(q)
        if k < 0:
            events.append({"tool": "verify_quote", "doc_id": doc_id, "section_id": section_id, "verified": False})
            return {"verified": False, "matched_text": None}
        start, end = chars[k][0], chars[k + len(q) - 1][0] + 1
        events.append({"tool": "verify_quote", "doc_id": doc_id, "section_id": section_id, "verified": True})
        return {"verified": True, "matched_text": text[start:end]}

    return verify


@contextmanager
def e2e_dependencies(
    deps: ProjectDependencies,
    a3_bundle: dict,
    events: list[dict],
    *,
    search_mode: str = "normal",
    approved_provider: bool = False,
):
    """Mount read-only ProjectDependencies for full E2E runs without touching live DB/indexes."""
    from app.agents.agent2 import agent as a2_agent, guards as a2_guards, tool_agent as a2_tool
    from app.core.config import settings
    from app.kb import loader
    from app.orchestration import engine as orch_engine, preflight, project_context, run_supervisor, supervisor_start
    from app.tools import doc_review, doc_tools

    if search_mode not in {"normal", "controlled_search_failure"}:
        raise ValueError(f"unsupported search_mode: {search_mode}")

    sections_map = {(s["doc_id"], s["section_id"]): deepcopy(s) for s in deps.sections}
    verify = _verify_quote_against_sections(sections_map, events)
    real_search_docs = doc_tools.search_docs
    real_list_docs = doc_tools.list_baseline_docs
    real_get_section = doc_tools.get_section
    real_require_active = doc_tools.require_active_baseline

    def _search_docs_impl(query: str, baseline_id: str, top_k: int = 5, filters: dict | None = None):
        if search_mode == "controlled_search_failure":
            events.append({"tool": "search_docs", "status": "controlled_fault", "query": query})
            raise RuntimeError("controlled retrieval fault: doc search unavailable")
        rows = real_search_docs(query, baseline_id, top_k=top_k, filters=filters)
        events.append({"tool": "search_docs", "status": "ok", "query": query, "hits": len(rows)})
        return rows

    network = provider_only_network() if approved_provider else no_network()
    with ExitStack() as stack:
        stack.enter_context(network)
        stack.enter_context(frozen_dependencies(a3_bundle, events))
        stack.enter_context(patch.object(settings, "retrieval_mode", "lexical"))
        stack.enter_context(patch.object(settings, "project_context_enabled", False))
        stack.enter_context(patch.object(settings, "supervisor_clarification_gate_enabled", True))
        stack.enter_context(patch.object(settings, "clarification_policy_v2_enabled", True))
        stack.enter_context(patch.object(settings, "agent1_legacy_item_types", False))
        stack.enter_context(patch.object(settings, "agent2_multi_action", True))
        stack.enter_context(patch.object(settings, "agent2_read_batch", 3))

        for mod in (loader, doc_tools, a2_agent, a2_guards, a2_tool, preflight, orch_engine, supervisor_start, doc_review):
            if hasattr(mod, "baselines"):
                stack.enter_context(patch.object(mod, "baselines", lambda v=deps.baselines: deepcopy(v)))
            if hasattr(mod, "documents"):
                stack.enter_context(patch.object(mod, "documents", lambda v=deps.documents: deepcopy(v)))
            if hasattr(mod, "sections"):
                stack.enter_context(patch.object(mod, "sections", lambda v=sections_map: deepcopy(v)))
            if hasattr(mod, "superseded_by"):
                stack.enter_context(patch.object(mod, "superseded_by", lambda _bid: None))

        stack.enter_context(patch.object(doc_tools, "vector_backend", lambda: None))
        stack.enter_context(patch.object(doc_tools, "verify_quote", verify))
        stack.enter_context(patch.object(a2_guards, "verify_quote", verify))
        stack.enter_context(patch.object(doc_tools, "search_docs", _search_docs_impl))
        stack.enter_context(patch.object(a2_agent, "search_docs", _search_docs_impl))
        stack.enter_context(patch.object(a2_tool, "search_docs", _search_docs_impl))
        stack.enter_context(patch.object(a2_agent, "get_section", real_get_section))
        stack.enter_context(patch.object(a2_tool, "get_section", real_get_section))
        stack.enter_context(patch.object(a2_agent, "list_baseline_docs", real_list_docs))
        stack.enter_context(patch.object(a2_agent, "require_active_baseline", real_require_active))
        with project_context._LOCK:
            project_context._CACHE.clear()
        yield


class E2EScriptedClient(ScriptedClient):
    """Offline end-to-end scripted client covering Agent 1, Agent 2, and downstream roles."""

    def __init__(self, trace):
        super().__init__(trace)

    def complete_structured(self, **kw):
        tool = kw["tool_name"]
        row = {
            "tool": tool,
            "system": kw["system"],
            "user": kw["user"],
            "schema_hash": digest(kw["schema"].model_json_schema()),
            "status": "fixture",
            "origin": "offline_e2e_script",
        }
        if tool == "submit_items":
            msg = kw["user"]
            marker = "message_text:"
            if "<request>" in msg:
                import re as _re
                m = _re.search(r"<request>\s*(.*?)\s*</request>", msg, _re.S)
                raw_text = (m.group(1) if m else msg).strip()
            elif marker in msg:
                raw_text = msg.split(marker, 1)[1].strip()
            else:
                raw_text = msg.strip()[:40] or "오프라인 스크립트 요청"
            snippet = next((line.strip() for line in raw_text.splitlines() if line.strip()), "요청")[:40]
            result = {
                "items": [
                    {
                        "item_type": "function",
                        "intent": "change_request",
                        "text": snippet,
                        "quotes": [],
                        "inferred": False,
                    }
                ],
                "questions": [],
            }
        elif tool in {"submit_search_plan", "choose_next_action", "choose_next_actions", "submit_judgment"} and (
            "SearchPlan" in kw["schema"].__name__
            or "AgentStep" in kw["schema"].__name__
            or "Judgment" in kw["schema"].__name__
        ):
            judgment = {
                "sufficient": True,
                "next_queries": [],
                "label": "out_of_scope",
                "evidence": [],
                "rationale": "오프라인 E2E 연결 검증용 응답",
                "evidence_level": "none",
                "missing_info": [],
                "uncertainties": [],
                "approved_change_ref": None,
                "question": None,
                "answer": None,
            }
            if "SearchPlan" in kw["schema"].__name__:
                result = {"searches": [{"query": "계약 범위", "doc_types": []}]}
            elif "AgentSteps" in kw["schema"].__name__:
                if "검색 결과" not in kw["user"]:
                    result = {"thought": "search contract docs first", "actions": [{"action": "search_docs", "query": "계약 범위", "doc_types": []}]}
                else:
                    result = {"thought": "offline e2e smoke judgment", "actions": [{"action": "submit_judgment", "judgment": judgment}]}
            elif "AgentStep" in kw["schema"].__name__:
                if "검색 결과" not in kw["user"]:
                    result = {"thought": "search contract docs first", "action": "search_docs", "query": "계약 범위", "doc_types": []}
                else:
                    result = {"thought": "offline e2e smoke judgment", "action": "submit_judgment", "judgment": judgment}
            else:
                result = judgment
        else:
            return super().complete_structured(**kw)
        row["output"] = result
        self.trace.append(row)
        from app.llm.base import LlmResult, Usage
        return LlmResult(
            parsed=kw["schema"].model_validate(result),
            usage=Usage(),
            latency_ms=0,
            provider="offline",
            model_id="scripted-e2e",
            retried=False,
        )


class ObservedE2EClient:
    """Role-scoped client wrapper that captures normalized prompts/outputs without gold."""

    def __init__(self, role: str, client, traces: list[dict], *, allow_upstream: bool = True, lock: threading.Lock | None = None):
        from .clients import ROLE_ALLOWED_TOOLS
        self.role = role
        self.client = client
        self.traces = traces
        self.allow_upstream = allow_upstream
        self.allowed_tools = ROLE_ALLOWED_TOOLS[role]
        self.lock = lock
        self.calls = 0
        self.failed = False
        self.max_tokens = getattr(client, "max_tokens", 4096)

    def complete_structured(self, **kw):
        tool = kw.get("tool_name")
        if tool not in self.allowed_tools or (not self.allow_upstream and self.role in {"agent1", "agent2"}):
            self.failed = True
            raise FixtureUnavailable(f"disallowed role/tool pair in E2E: {self.role}/{tool}")
        _strip_forbidden_check({"system": kw["system"], "user": kw["user"]}, path=f"prompt:{self.role}:{tool}")
        if self.lock is not None:
            self.lock.acquire()
        try:
            self.calls += 1
            row = {
                "role": self.role,
                "tool": tool,
                "input_hash": digest({"system": kw["system"], "user": kw["user"]}),
                "schema_hash": digest(kw["schema"].model_json_schema()),
                "system": kw["system"],
                "user": kw["user"],
            }
            self.traces.append(row)
            try:
                res = self.client.complete_structured(**kw)
                row.update(status="ok", output=res.parsed.model_dump(mode="json"))
                return res
            except BaseException as exc:
                self.failed = True
                row.update(status="error", error_type=type(exc).__name__)
                raise
        finally:
            if self.lock is not None:
                self.lock.release()


def run_candidate_e2e(
    env: dict,
    clients: dict,
    *,
    search_mode: str = "normal",
    complete_question_stage: bool = True,
    approved_provider: bool = False,
    max_steps: int = 16,
    agent2_style: str = "tool",
) -> dict:
    """Execute full real-agent pipeline (Agent1 -> Agent2 -> Clarifier/Gate -> Agent3 -> Supervisor) safely."""
    from app.agents.agent1.agent import LlmAgent1
    from app.agents.agent2.agent import LlmAgent2
    from app.agents.agent2.tool_agent import ToolAgent2
    from app.agents.agent3.agent import LlmAgent3
    from app.agents.agent3.contracts import ProvisionalAgent3Input
    from app.agents.agent3.orchestration import Agent3Orchestration
    from app.agents.agent3.orchestrator_adapter import AdapterError
    from app.agents.agent3.workflow import FAKE_EMAIL
    from app.agents.base import AgentSet
    from app.core.event_log import capture_events
    from app.llm.fake import FakeLlm
    from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
    from app.orchestration.run_coordination import PMQuestion
    from app.orchestration.run_state import RunInputs
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    from schema.schemas import Agent1Input, Agent2Output

    required = set(E2E_CANDIDATES)
    if set(clients) != required:
        raise FixtureUnavailable(f"E2E run requires all 7 roles {sorted(required)}; got {sorted(clients)}")
    if search_mode == "controlled_search_failure" and "controlled_search_failure" not in env.get("scenario_variants", []):
        raise FixtureUnavailable(f"search_mode={search_mode} not enabled for {env['case_id']}")

    a1in = Agent1Input.model_validate(env["agent1_input"])
    deps: ProjectDependencies = env["dependencies"]
    trace, events, steps = [], [], []
    llm_lock = threading.Lock()
    observed = {r: ObservedE2EClient(r, clients[r], trace, allow_upstream=True, lock=llm_lock) for r in required}

    a1_worker = LlmAgent1(observed["agent1"])
    a2_cls = ToolAgent2 if agent2_style == "tool" else LlmAgent2
    a2_worker = a2_cls(observed["agent2"])
    a3_worker = LlmAgent3(observed["agent3"], schedule_reader=lambda *a, **k: deepcopy(deps.schedule))

    dummy_a3 = ProvisionalAgent3Input(
        context=a1in.context,
        items=[],
        constraints=[],
        a2_result=Agent2Output(context=a1in.context, status="READY_FOR_REVIEW", assessments=[]),
        received_at=a1in.received_at,
        rate_card_id=deps.rate_card_id,
        target_item_ids=[],
        answers=a1in.answers,
        request_text=a1in.message_text,
        work_activity=deps.work_activity,
    )
    a3_bundle = _agent3_dependency_bundle(deps, dummy_a3.model_dump(mode="json"))

    class E2EState(FakeCoordinatedRunStateClient):
        def create_run(self, run_id, inputs=None):
            super().create_run(run_id, inputs)
            prior_q = []
            msg_lower = a1in.message_text.lower()
            is_unknown_reply = any(k in msg_lower for k in ("모름", "모릅", "나중에", "확인 필요"))
            for m in a1in.thread_context:
                if m.sender_role == "pm":
                    prior_q.append(
                        PMQuestion(
                            question_id=m.message_id,
                            field="prior_question",
                            slot="prior_question",
                            item_ids=[],
                            text=m.text,
                            stage="agent2",
                            target="client",
                            blocking=True,
                            status="resolved",
                            answer=a1in.message_text,
                            disposition="unknown" if is_unknown_reply else "provided",
                        )
                    )
            if prior_q:
                self._runs[run_id].coordination.questions = prior_q

    state = E2EState()
    run_id = f"e2e-{env['case_id']}-{search_mode}"
    state.create_run(run_id, RunInputs(agent1_input=a1in, rate_card_id=deps.rate_card_id))

    router = RoleRouter({r: observed[r] for r in ("agent3", "supervisor", "gate", "writer", "search")})

    class E2ERuntime(RunSupervisorRuntime):
        pre_document_checkpoint = None
        document_stage_error = None

        def _probe_activity(self, current):
            from app.integrations.work_activity.models import WorkActivitySnapshot
            return WorkActivitySnapshot.model_validate(deps.work_activity) if deps.work_activity else None

        def _clarifier_activity(self, *a, **kw):
            return None

        def _execute(self, run, action, worker, **kw):
            if action == "draft_documents":
                if self.pre_document_checkpoint is None:
                    rid = run.state.agents["agent3"].current_result_id
                    self.pre_document_checkpoint = {
                        "coordination": run.coordination.model_dump(mode="json"),
                        "impact": state.get_result(run_id, rid).result_payload if rid else None,
                        "call_counts": {r: c.calls for r, c in observed.items()},
                        "trace_length": len(trace),
                    }
                if not complete_question_stage:
                    return {"status": "replay_boundary", "action": action, "run": run}
                original = Agent3Orchestration.draft_documents

                def no_external_write_draft(tools, *args, **kwargs):
                    events.append({"tool": "customer_narrative_fixture", "origin": "e2e_safe_no_external_write", "paid_calls": 0})
                    with patch.object(tools, "draft_llm", FakeLlm([deepcopy(FAKE_EMAIL)])):
                        return original(tools, *args, **kwargs)

                try:
                    with patch.object(Agent3Orchestration, "draft_documents", no_external_write_draft):
                        return super()._execute(run, action, worker, **kw)
                except AdapterError as exc:
                    self.document_stage_error = {"error_type": type(exc).__name__, "error": str(exc)}
                    return {"status": "document_stage_error", "action": action, "run": state.get_coordinated_run(run_id)}
            return super()._execute(run, action, worker, **kw)

    runtime = E2ERuntime(
        state,
        AgentSet(a1_worker, a2_worker, a3_worker),
        router,
        None,
        gate_llm=observed["gate"],
        writer_llm=observed["writer"],
        search_llm=observed["search"],
    )

    started = perf_counter()
    terminal_result = None
    with e2e_dependencies(deps, a3_bundle, events, search_mode=search_mode, approved_provider=approved_provider), capture_events() as policy_events:
        for _ in range(max_steps):
            terminal_result = runtime.step(run_id)
            steps.append({
                "status": terminal_result["status"],
                "action": terminal_result.get("action"),
                "state_revision": terminal_result["run"].state.state_revision,
            })
            if terminal_result["status"] != "ready":
                break
        else:
            raise FixtureUnavailable("E2E step limit exhausted")

    if any(c.failed for c in observed.values()):
        raise FixtureUnavailable("E2E role client failure")

    run = state.get_coordinated_run(run_id)
    a3id = run.state.agents["agent3"].current_result_id
    impact = state.get_result(run_id, a3id).result_payload if a3id else None
    a1id = run.state.agents["agent1"].current_result_id
    a2id = run.state.agents["agent2"].current_result_id
    return {
        "case_id": env["case_id"],
        "search_mode": search_mode,
        "status": "ok",
        "terminal": terminal_result["status"],
        "origin": "full_agent_e2e_run",
        "input_hash": env["input_hash"],
        "external_writes_allowed": False,
        "formal_scoring": False,
        "latency_ms": round((perf_counter() - started) * 1000),
        "steps": steps,
        "agent1": state.get_result(run_id, a1id).result_payload if a1id else None,
        "agent2": state.get_result(run_id, a2id).result_payload if a2id else None,
        "impact": impact,
        "coordination": run.coordination.model_dump(mode="json"),
        "pre_document_checkpoint": runtime.pre_document_checkpoint,
        "document_stage_error": runtime.document_stage_error,
        "policy_events": [e for e in policy_events if e["type"] in {"clarification_gate", "clarification_cache", "clarification_validation", "decision"}],
        "tool_events": events,
        "call_counts": {r: c.calls for r, c in observed.items()},
        "trace": trace,
    }


def offline_e2e_smoke(out: Path, data: Path = CANDIDATE_DATA, *, case_ids: list[str] | None = None) -> dict:
    """Offline full-pipeline smoke check over candidate inputs (0 paid calls, not model quality)."""
    out = Path(out)
    configure_calc_cache(out / "backend-calc-cache.json")
    envs = load_e2e_inputs(data, case_ids=case_ids)
    results = []
    for env in envs:
        for mode in env["scenario_variants"]:
            trace = []
            client = E2EScriptedClient(trace)
            clients = {r: client for r in E2E_CANDIDATES}
            if mode == "controlled_search_failure":
                # Verify retrieval fault injection explicitly isolates DocTool errors cleanly.
                try:
                    out_row = run_candidate_e2e(env, clients, search_mode=mode, approved_provider=False)
                except Exception as exc:
                    out_row = {"case_id": env["case_id"], "search_mode": mode, "status": "controlled_fault_raised", "error": str(exc)}
            else:
                out_row = run_candidate_e2e(env, clients, search_mode=mode, approved_provider=False)
            results.append(out_row)
    summary = {
        "dataset": str(Path(data).name),
        "mode": "offline_e2e_smoke",
        "paid_calls": 0,
        "quality_baseline": False,
        "count": len(results),
        "results": results,
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "offline-e2e-smoke.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def build_score_adapter_case(gold_row: dict) -> dict:
    """Evaluator-only helper translating candidate gold row to eval.clarifier.score case shape."""
    if gold_row.get("review", {}).get("status") != "approved":
        return {
            "case_id": gold_row["case_id"],
            "family_id": gold_row["family_id"],
            "review": gold_row["review"],
            "gold_gaps": [],
            "expected_continuation": [],
        }
    return {
        "case_id": gold_row["case_id"],
        "family_id": gold_row["family_id"],
        "review": gold_row["review"],
        "gold_gaps": gold_row.get("gold_gaps") or [],
        "expected_continuation": gold_row.get("expected_continuation") or [],
    }


def candidate_pilot_plan(
    *,
    role_models: dict[str, str] | None = None,
    fx_krw: str = "1500",
    multiplier: str = "1.15",
) -> dict:
    """Define a 5-case representative E2E Pilot and estimate provider calls & KRW cost (no API calls)."""
    models = dict(role_models or {
        "agent1": "luna",
        "agent2": "luna",
        "search": "luna",
        "gate": "terra",
        "writer": "luna",
        "agent3": "luna",
        "supervisor": "luna",
    })
    if set(models) != set(E2E_CANDIDATES):
        raise ValueError(f"pilot models must cover all E2E roles {sorted(E2E_CANDIDATES)}")

    # Per-case estimated average provider calls vs hard cap upper bound for full E2E:
    # A1(1) + A2(tool search+get+judge ~4) + Search(1) + Gate(1) + Writer(1) + A3(1) + Supervisor(3) = 12 typical, 22 bounded
    typical_calls_per_case = {
        "agent1": 1,
        "agent2": 4,
        "search": 1,
        "gate": 1,
        "writer": 1,
        "agent3": 1,
        "supervisor": 3,
    }
    max_calls_per_case = {
        "agent1": 2,
        "agent2": 8,
        "search": 2,
        "gate": 2,
        "writer": 2,
        "agent3": 2,
        "supervisor": 6,
    }
    # Expected tokens per call (typical observed from Phase 2 logs: ~3.5k-8k input, ~250-900 output; A2 ~5k/350; A3 ~7k/900)
    expected_tokens = {
        "agent1": (3000, 350),
        "agent2": (5000, 350),
        "search": (2500, 200),
        "gate": (7000, 700),
        "writer": (3500, 400),
        "agent3": (7500, 900),
        "supervisor": (4500, 300),
    }
    fx = Decimal(fx_krw)
    mult = Decimal(multiplier)
    n_cases = len(PILOT_CANDIDATE_IDS)

    def _krw(model_key: str, inp_tok: int, out_tok: int, *, reserve: bool) -> Decimal:
        r = MODEL_RATES[model_key]
        in_usd = Decimal(r["reserve_input_usd"] if reserve else r["settle_input_usd"])
        out_usd = Decimal(r["reserve_output_usd"] if reserve else r["settle_output_usd"])
        return ((Decimal(inp_tok) * in_usd + Decimal(out_tok) * out_usd) / Decimal(1_000_000)) * fx * mult

    per_role_breakdown = {}
    expected_total_krw = Decimal(0)
    max_realistic_krw = Decimal(0)
    for role, model_key in models.items():
        typ_calls = typical_calls_per_case[role] * n_cases
        cap_calls = max_calls_per_case[role] * n_cases
        in_t, out_t = expected_tokens[role]
        exp_cost = _krw(model_key, in_t, out_t, reserve=False) * typ_calls
        bound_cost = _krw(model_key, min(16000, in_t * 2), OUTPUT_CAPS[role], reserve=True) * cap_calls
        expected_total_krw += exp_cost
        max_realistic_krw += bound_cost
        per_role_breakdown[role] = {
            "model": MODELS[model_key],
            "typical_calls_per_case": typical_calls_per_case[role],
            "max_calls_per_case": max_calls_per_case[role],
            "pilot_typical_calls": typ_calls,
            "pilot_max_calls": cap_calls,
            "expected_krw": round(float(exp_cost), 2),
            "bounded_reserve_krw": round(float(bound_cost), 2),
        }

    # Ledger's worst-case single-attempt reservation (input_ceiling=1,050,000) for budget sanity reference
    sample_plan = make_plan(role="gate", model=models["gate"], effort=None, stage="candidate-e2e-pilot", stage_krw="5000", max_attempts=sum(max_calls_per_case.values()) * n_cases, allow_upstream=True)
    return {
        "pilot_case_ids": list(PILOT_CANDIDATE_IDS),
        "cases_count": n_cases,
        "role_models": {r: MODELS[m] for r, m in models.items()},
        "typical_calls_per_case": sum(typical_calls_per_case.values()),
        "max_calls_per_case": sum(max_calls_per_case.values()),
        "pilot_typical_total_calls": sum(typical_calls_per_case.values()) * n_cases,
        "pilot_max_total_calls": sum(max_calls_per_case.values()) * n_cases,
        "expected_cost_krw": round(float(expected_total_krw), 2),
        "bounded_cost_krw": round(float(max_realistic_krw), 2),
        "recommended_stage_cap_krw": 5000,
        "ledger_single_worst_attempt_micro_krw_example_gate": sample_plan.reserve_cost(sample_plan.input_ceiling, sample_plan.output_ceiling),
        "per_role": per_role_breakdown,
        "paid_calls": 0,
        "approved": False,
        "notes": [
            "Expected cost uses Standard API settle rates + 15% buffer (FX 1500 KRW/USD).",
            "Do not open Blind40 or use formal_scoring until human review completes on review.csv.",
        ],
    }


def run_writer_choice_regressions() -> dict:
    """Verify latest Writer+Validator choice preservation and AI->BE->FE contract offline (0 paid calls)."""
    from types import SimpleNamespace
    from app.orchestration.clarification_gate import ClarificationDecision, writer_payload
    from app.orchestration.clarifier import Clarifier, merge_gaps
    from app.orchestration.run_coordination import CoordinationState
    from schema.schemas import InfoGap

    # 1. Policy-option customer decision preserved even if Writer returns empty choices (Slack import_mode regression)
    g_import = InfoGap(
        gap_id="reg-import-mode",
        stage="agent1",
        item_ids=["R1"],
        slot="business_policy",
        missing="메시지 가져오기 방식",
        impact="구현 범위 차이",
        target="client",
        suggested_options=["사용자가 메시지를 골라 가져오기", "선택한 채널의 메시지를 자동으로 가져오기"],
    )
    d_import = ClarificationDecision(
        gap_id=g_import.gap_id,
        action="ASK",
        block_level="final_review",
        gap_type="business_intent",
        answer_owner="client",
        answerability="high",
        materiality="high",
        information_need="메시지 가져오기 방식",
        affected_outputs=["scope", "pricing"],
        reason="고객 선택에 따라 범위가 달라짐",
    )

    # 2. Binary yes/no question auto-completed when Writer returns free/empty
    g_binary = InfoGap(
        gap_id="reg-binary-agreement",
        stage="agent2",
        item_ids=["R1"],
        slot="contract_agreement",
        missing="양측이 서명한 변경합의서가 있나요?",
        impact="승인 범위 판정",
        target="pm",
    )
    d_binary = ClarificationDecision(
        gap_id=g_binary.gap_id,
        action="ASK",
        block_level="final_review",
        gap_type="contract_evidence",
        answer_owner="pm",
        answerability="high",
        materiality="high",
        information_need="양측이 서명한 변경합의서가 있나요?",
        affected_outputs=["scope"],
        reason="문서 존재 여부 확인",
    )

    # 3. Open target question preserves free input without hallucinated options
    g_free = InfoGap(
        gap_id="reg-free-target",
        stage="agent1",
        item_ids=["R2"],
        slot="request_target",
        missing="변경할 화면의 이름 또는 위치",
        impact="대상 미특정",
        target="client",
    )
    d_free = ClarificationDecision(
        gap_id=g_free.gap_id,
        action="ASK",
        block_level="item",
        gap_type="request_identity",
        answer_owner="client",
        answerability="high",
        materiality="high",
        information_need="변경할 화면의 이름 또는 위치",
        affected_outputs=["scope", "effort"],
        reason="수정 대상 화면 미특정",
    )

    merged_map = {
        "import": (merge_gaps([g_import])[0], d_import, {"questions": [{"gap_id": merge_gaps([g_import])[0].key, "question": "메시지는 어떤 방식으로 가져올까요?", "choices": []}]}),
        "binary": (merge_gaps([g_binary])[0], d_binary, {"questions": [{"gap_id": merge_gaps([g_binary])[0].key, "question": "양측이 서명한 변경합의서가 있나요?", "choices": [], "answer_type": "free"}]}),
        "free": (merge_gaps([g_free])[0], d_free, {"questions": [{"gap_id": merge_gaps([g_free])[0].key, "question": "어느 화면을 어떻게 변경하고 싶으신가요?", "choices": []}]}),
    }

    outputs = {}
    observations = []
    for name, (mg, dec, writer_raw) in merged_map.items():
        orig_d = dec.model_copy(deep=True)
        orig_d.gap_id = mg.key

        class FixedClient:
            def complete_structured(self, **kw):
                if kw["tool_name"] == "decide_clarification":
                    val = {"decisions": [orig_d.model_dump(mode="json")]}
                elif kw["tool_name"] == "write_confirmed_questions":
                    val = writer_raw
                else:
                    raise AssertionError(kw["tool_name"])
                return SimpleNamespace(parsed=kw["schema"].model_validate(val))

        payload = writer_payload([mg], {mg.key: orig_d}, [], {"R1": "연동", "R2": "화면"})
        res = Clarifier(FixedClient(), gate_enabled=True).reconcile(
            CoordinationState(), mg.gaps, item_text={"R1": "연동", "R2": "화면"},
            evidence_context=lambda: {"message_text": "요청"},
        )
        q = res.questions[0]
        q_json = q.model_dump(mode="json")
        outputs[name] = {
            "choice_context": payload["confirmed_ask"][0]["choice_context"],
            "choices": q_json["choices"],
            "choice_evidence": q_json["choice_evidence"],
            "allow_other": q_json["allow_other"],
            "policy": q_json["policy"],
        }
        expected = g_import.suggested_options if name == "import" else (["예", "아니요"] if name == "binary" else [])
        req_kind = "required" if name in {"import", "binary"} else "free_text_only"
        observations.append({
            "question_id": q.question_id,
            "choices": q_json["choices"],
            "expected_choices": expected,
            "choice_requirement": req_kind,
            "reviewed": True,
            "choice_appropriate": q_json["choices"] == expected,
            "reserved_or_id_leak": any(x in {"기타", "모름"} for x in q_json["choices"]),
        })

    # Verify clarifier_regression SL01/GH01 snapshot questions still carry expected suggested_options
    reg_inputs = load_jsonl(ROOT / "eval/dataset/clarifier_regression/snapshots/inputs.jsonl")
    reg_choices = {
        r["case_id"]: {g["slot"]: g.get("suggested_options", []) for g in r["candidate_gaps"] if g.get("suggested_options")}
        for r in reg_inputs
    }

    # Verify FE roundtrip fixture shares identical question contract keys (AI -> BE -> FE)
    fe_fixture = ROOT.parent / "weave-frontend/tests/fixtures/clarifier-choice-roundtrip.json"
    fe_roundtrip = None
    if fe_fixture.is_file():
        fe_data = json.loads(fe_fixture.read_text(encoding="utf-8"))
        fe_roundtrip = {
            "question_count": len(fe_data.get("questions", [])),
            "with_choices_count": sum(1 for q in fe_data.get("questions", []) if q.get("choices")),
            "all_preserve_allow_other": all(q.get("allow_other") is True for q in fe_data.get("questions", [])),
            "has_choice_evidence_dict": all(isinstance(q.get("choice_evidence"), dict) for q in fe_data.get("questions", [])),
        }

    score_summary = eval_score.score_choices(
        {"case_id": "writer-choice-regression", "review": {"status": "approved", "pm_reviewer": "offline-reg", "ai_reviewer": "offline-test", "reviewed_at": "2026-12-16", "agreement_record": "regression-unit"}},
        observations=observations,
        formal=True,
    )
    return {
        "paid_calls": 0,
        "cases": outputs,
        "clarifier_regression_suggested_options": reg_choices,
        "fe_roundtrip_contract": fe_roundtrip,
        "choice_metrics": score_summary,
    }


def make_e2e_pilot_plan(
    *,
    role: str,
    model: str,
    effort: str | None = "medium",
    stage: str = E2E_PILOT_STAGE,
    stage_krw: str = E2E_PILOT_STAGE_KRW,
    max_attempts: int = 200,
    input_ceiling: int | None = None,
):
    """Build an AttemptPlan bounded by realistic E2E input ceilings without weakening Ledger guards."""
    from .clients import AttemptPlan

    r = MODEL_RATES[model]
    ceil = input_ceiling if input_ceiling is not None else E2E_INPUT_CEILINGS[role]
    return AttemptPlan(
        stage=stage,
        role=role,
        model=model,
        stage_krw=stage_krw,
        max_attempts=max_attempts,
        input_ceiling=ceil,
        output_ceiling=OUTPUT_CAPS[role],
        input_usd=r["reserve_input_usd"],
        output_usd=r["reserve_output_usd"],
        settle_input_usd=r["settle_input_usd"],
        settle_output_usd=r["settle_output_usd"],
        fx="1500",
        multiplier="1.15",
        effort=effort,
        allow_upstream=role in {"agent1", "agent2"},
    )


class PreflightCeilingClient:
    """Rejects requests whose UTF-8 payload size exceeds input_ceiling BEFORE reserving ledger funds."""

    def __init__(self, inner, max_payload_utf8_bytes: int):
        self.inner = inner
        self.max_payload_utf8_bytes = int(max_payload_utf8_bytes)
        self.max_tokens = getattr(inner, "max_tokens", 4096)

    def complete_structured(self, **kw):
        import json as _json

        schema = kw.get("schema")
        schema_json = _json.dumps(schema.model_json_schema(), ensure_ascii=False) if schema is not None else ""
        est_bytes = (
            len((kw.get("system") or "").encode("utf-8"))
            + len((kw.get("user") or "").encode("utf-8"))
            + len(schema_json.encode("utf-8"))
        )
        if est_bytes > self.max_payload_utf8_bytes:
            raise BudgetStop(
                f"preflight payload utf8 size {est_bytes} exceeds pre-reservation ceiling {self.max_payload_utf8_bytes}"
            )
        return self.inner.complete_structured(**kw)


class Utf8CeilingTransport:
    """Legacy/test transport ceiling wrapper (prefer PreflightCeilingClient before reserve)."""

    single_attempt = True

    def __init__(self, inner_transport, max_payload_utf8_bytes: int):
        if getattr(inner_transport, "single_attempt", False) is not True:
            raise BudgetStop("single_attempt inner transport required")
        self.inner = inner_transport
        self.max_payload_utf8_bytes = int(max_payload_utf8_bytes)

    def post(self, url, *, headers=None, json=None):
        import json as _json

        raw_bytes = len(_json.dumps(json or {}, ensure_ascii=False).encode("utf-8"))
        if raw_bytes > self.max_payload_utf8_bytes:
            raise BudgetStop(
                f"preflight payload utf8 size {raw_bytes} exceeds pre-reservation ceiling {self.max_payload_utf8_bytes}"
            )
        return self.inner.post(url, headers=headers, json=json)


def _summarize_trace_usage(trace_path: Path) -> dict:
    if not trace_path.exists():
        return {"attempts": 0, "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost_micro_krw": 0, "by_role": {}}
    rows = [json.loads(l) for l in trace_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    finished = [r for r in rows if r.get("phase") == "finished"]
    totals = {"attempts": len(finished), "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost_micro_krw": 0, "by_role": {}}
    for r in finished:
        role = r.get("role") or "unknown"
        u = r.get("usage") or {}
        c = int(r.get("cost_micro_krw") or 0)
        bucket = totals["by_role"].setdefault(
            role,
            {"attempts": 0, "model": r.get("model"), "input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0, "cost_micro_krw": 0},
        )
        bucket["attempts"] += 1
        bucket["cost_micro_krw"] += c
        totals["cost_micro_krw"] += c
        for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens"):
            val = int(u.get(k) or 0)
            bucket[k] += val
            totals[k] += val
    totals["cost_krw"] = round(totals["cost_micro_krw"] / 1_000_000, 6)
    return totals


def _extract_documents_generated(out_row: dict) -> dict | None:
    for step in reversed(out_row.get("steps") or []):
        if step.get("action") == "draft_documents":
            break
    imp = out_row.get("impact") or {}
    return imp.get("documents") or out_row.get("documents")


def execute_candidate_e2e_pilot(
    *,
    out: Path,
    ledger,
    transport,
    api_key: str,
    approved: bool = False,
    approval_ref: str | None = None,
    case_ids: list[str] | tuple[str, ...] | None = None,
    role_models: dict[str, str] | None = None,
    effort: str | None = "medium",
    stage: str = E2E_PILOT_STAGE,
    stage_krw: str = E2E_PILOT_STAGE_KRW,
    max_attempts: int = 200,
    include_live_writer_choice_probes: bool = True,
    recovery_results: dict[str, Path | str] | None = None,
    retry_reason: str | None = None,
) -> dict:
    """Execute paid full-agent E2E Pilot on selected candidate cases with strict shared ledger guards."""
    from .phase2 import source_manifest, write_json

    if approved is not True or not approval_ref or not api_key:
        raise BudgetStop("explicit Pilot approval, approval_ref, and api_key required")
    st = ledger.status()
    if st["cap_micro_krw"] != 50_000_000_000 or st["stopped"]:
        raise BudgetStop("shared 50,000 KRW ledger must be healthy")
    if micro_krw(stage_krw) > 4_000_000_000:
        raise BudgetStop("Pilot stage cap cannot exceed 4,000 KRW")

    validation = validate_candidate()
    if not validation["retrieval_isolation_ok"]:
        raise BudgetStop("retrieval isolation check failed")

    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    sources = source_manifest(CANDIDATE_DATA)
    manifest_path = out / "execution-manifest.json"
    if manifest_path.exists():
        if json.loads(manifest_path.read_text())["structure_hash"] != sources["structure_hash"]:
            raise BudgetStop("source drift: use a fresh Pilot directory")
    else:
        write_json(manifest_path, {
            "version": "candidate-e2e-pilot/1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "approval_ref": approval_ref,
            "stage": stage,
            "stage_cap_krw": stage_krw,
            "max_attempts": max_attempts,
            "input_ceilings": E2E_INPUT_CEILINGS,
            **sources,
            "ledger_before": st,
            "formal_scoring": False,
        })

    configure_calc_cache(out / "backend-calc-cache.json")
    models = dict(role_models or {
        "agent1": "luna",
        "agent2": "luna",
        "search": "luna",
        "gate": "terra",
        "writer": "luna",
        "agent3": "luna",
        "supervisor": "luna",
    })
    if set(models) != set(E2E_CANDIDATES):
        raise BudgetStop("role_models must define all E2E roles")

    selected = list(case_ids or PILOT_E2E_IDS)
    envs = load_e2e_inputs(CANDIDATE_DATA, case_ids=selected)
    pacer = RatePacer(DEFAULT_PACING_SEC)
    case_reports = []

    from .phase1 import latest_result_path
    recovery_map = dict(recovery_results or {})
    for env in envs:
        cid = env["case_id"]
        res_dir = out / "cases"
        latest = latest_result_path(res_dir, cid)
        if latest and latest.exists():
            saved = json.loads(latest.read_text(encoding="utf-8"))
            if saved.get("status") == "ok" and saved.get("input_hash") == env["input_hash"]:
                case_reports.append(saved)
                continue
        prev = latest if (latest and latest.exists()) else recovery_map.get(f"e2e:{cid}")
        if prev:
            prev_path = Path(prev)
            saved_prev = json.loads(prev_path.read_text(encoding="utf-8"))
            if not retry_reason or saved_prev.get("status") != "error" or saved_prev.get("input_hash") != env["input_hash"]:
                raise BudgetStop(f"retry requires compatible error result and retry_reason for {cid}")
            retry_no = ledger.claim_case_retry(
                stage=stage,
                case_id=f"e2e:{cid}",
                execution_id=str(out),
                approval_ref=approval_ref,
                previous_result_path=prev_path,
                reason=retry_reason,
            )
            res_path = res_dir / f"{cid}.retry-{retry_no}.result.json"
            att_path = res_dir / f"{cid}.retry-{retry_no}.attempts.jsonl"
        else:
            ledger.claim_case(stage=stage, case_id=f"e2e:{cid}", execution_id=str(out))
            res_path = res_dir / f"{cid}.result.json"
            att_path = res_dir / f"{cid}.attempts.jsonl"
        res_path.parent.mkdir(parents=True, exist_ok=True)
        traces = DurableTraces(att_path)
        clients, guards = {}, []
        for role, mkey in models.items():
            plan = make_e2e_pilot_plan(
                role=role, model=mkey, effort=effort, stage=stage, stage_krw=stage_krw, max_attempts=max_attempts,
            )
            c, g = build_client(
                transport=transport,
                ledger=ledger,
                plan=plan,
                traces=traces,
                api_key=api_key,
                approved=True,
                pacer=pacer,
                max_rate_limit_retries=2,
                backoff_base_sec=3.0,
                max_backoff_sec=15.0,
            )
            clients[role] = PreflightCeilingClient(c, plan.input_ceiling)
            guards.append(g)

        started = perf_counter()
        row = {"case_id": cid, "title": env["title"], "input_hash": env["input_hash"], "role_models": {r: MODELS[m] for r, m in models.items()}}
        try:
            out_data = run_candidate_e2e(env, clients, approved_provider=True, max_steps=20)
            if any(g.failed for g in guards) or ledger.status()["stopped"]:
                raise BudgetStop(f"provider guard failed during {cid}")
            row["status"] = "ok"
            row["output"] = out_data
        except Exception as exc:
            row["status"] = "error"
            row["error_type"] = type(exc).__name__
            row["error"] = str(exc)
            raise
        finally:
            row["elapsed_ms"] = round((perf_counter() - started) * 1000)
            row["usage_summary"] = _summarize_trace_usage(att_path)
            row["ledger"] = ledger.status()
            write_json(res_path, row)
        case_reports.append(row)

    writer_probes = {}
    if include_live_writer_choice_probes:
        from app.orchestration.clarification_gate import ClarificationDecision, ConfirmedQuestions, WRITER_SYSTEM, validated_question, writer_payload
        from app.orchestration.clarifier import merge_gaps
        from schema.schemas import InfoGap

        probe_specs = [
            (
                "WRITER-LIVE-POLICY",
                InfoGap(
                    gap_id="probe-import-mode",
                    stage="agent1",
                    item_ids=["R1"],
                    slot="business_policy",
                    missing="Slack 메시지 가져오기 방식",
                    impact="범위 및 공수 변동",
                    target="client",
                    suggested_options=["사용자가 Slack에서 메시지를 골라 가져오기", "선택한 채널의 메시지를 자동으로 가져오기"],
                ),
                ClarificationDecision(
                    gap_id="probe-import-mode",
                    action="ASK",
                    block_level="final_review",
                    gap_type="business_intent",
                    answer_owner="client",
                    answerability="high",
                    materiality="high",
                    information_need="Slack 메시지 가져오기 방식",
                    affected_outputs=["scope", "pricing"],
                    reason="사용 방식 선택에 따라 구현 범위가 달라집니다.",
                ),
            ),
            (
                "WRITER-LIVE-BINARY",
                InfoGap(
                    gap_id="probe-binary-agreement",
                    stage="agent2",
                    item_ids=["R1"],
                    slot="contract_agreement",
                    missing="양측이 서명한 변경합의서가 있나요?",
                    impact="계약 변경 효력 확인",
                    target="pm",
                ),
                ClarificationDecision(
                    gap_id="probe-binary-agreement",
                    action="ASK",
                    block_level="final_review",
                    gap_type="contract_evidence",
                    answer_owner="pm",
                    answerability="high",
                    materiality="high",
                    information_need="양측이 서명한 변경합의서가 있나요?",
                    affected_outputs=["scope"],
                    reason="서면 변경합의서 존재 여부 확인",
                ),
            ),
        ]
        for pid, gap_obj, dec_obj in probe_specs:
            probe_path = out / "cases" / f"{pid}.result.json"
            if probe_path.exists():
                writer_probes[pid] = json.loads(probe_path.read_text(encoding="utf-8"))
                continue
            ledger.claim_case(stage=stage, case_id=f"probe:{pid}", execution_id=str(out))
            att_path = out / "cases" / f"{pid}.attempts.jsonl"
            traces = DurableTraces(att_path)
            plan = make_e2e_pilot_plan(
                role="writer", model=models["writer"], effort=effort, stage=stage, stage_krw=stage_krw, max_attempts=max_attempts,
            )
            w_client, w_guard = build_client(
                transport=transport,
                ledger=ledger,
                plan=plan,
                traces=traces,
                api_key=api_key,
                approved=True,
                pacer=pacer,
                max_rate_limit_retries=2,
            )
            w_client = PreflightCeilingClient(w_client, plan.input_ceiling)
            mg = merge_gaps([gap_obj])[0]
            d = dec_obj.model_copy(update={"gap_id": mg.key})
            payload = writer_payload([mg], {mg.key: d}, [], {"R1": "요청 항목"})
            started = perf_counter()
            with provider_only_network():
                res = w_client.complete_structured(
                    system=WRITER_SYSTEM,
                    user=json.dumps(payload, ensure_ascii=False),
                    schema=ConfirmedQuestions,
                    tool_name="write_confirmed_questions",
                )
            if w_guard.failed:
                raise BudgetStop(f"writer probe failed: {pid}")
            draft = res.parsed.questions[0]
            q_text, choices, ev, issue = validated_question(draft, mg, d, payload["sources"])
            probe_row = {
                "case_id": pid,
                "status": "ok",
                "choice_context": payload["confirmed_ask"][0]["choice_context"],
                "raw_draft": draft.model_dump(mode="json"),
                "validated": {"question": q_text, "choices": choices, "choice_evidence": {k: [x.model_dump(mode="json") for x in v] for k, v in ev.items()}, "validation_issue": issue},
                "elapsed_ms": round((perf_counter() - started) * 1000),
                "usage_summary": _summarize_trace_usage(att_path),
                "ledger": ledger.status(),
            }
            write_json(probe_path, probe_row)
            writer_probes[pid] = probe_row

    summary = {
        "stage": stage,
        "cases": [r["case_id"] for r in case_reports],
        "writer_probes": list(writer_probes),
        "ledger_final": ledger.status(),
        "total_pilot_cost_micro_krw": sum(r["usage_summary"]["cost_micro_krw"] for r in case_reports) + sum(p["usage_summary"]["cost_micro_krw"] for p in writer_probes.values()),
        "case_reports": case_reports,
        "writer_probe_reports": writer_probes,
    }
    summary["total_pilot_cost_krw"] = round(summary["total_pilot_cost_micro_krw"] / 1_000_000, 6)
    write_json(out / "pilot-summary.json", summary)
    return summary

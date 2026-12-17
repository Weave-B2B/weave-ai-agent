"""Explicit project/baseline dependency provider for Clarifier evaluations.

Keeps frozen role_fixtures manifests (Dev20, Regression, Blind40) intact while
eliminating synthetic/Monomarket/hardcoded-case-ID fallbacks for project-backed
candidate and E2E evaluations.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Callable

from .dataset import ROOT, sha256
from .run import FixtureUnavailable

WEAVE_QA_PROJECT_ID = "2a7814f3-d271-467f-bad2-c5decf65f8f7"
WEAVE_QA_BASELINE_ID = "8a7ec4cc-1f85-4e76-a0af-cf8b746a003c"
WEAVE_QA_BASELINE_PATH = ROOT / "eval/dataset/clarifier_regression/weave_qa_baseline.json"
PROJECT_SNAPSHOTS_PATH = ROOT / "eval/dataset/clarifier/roles/project_snapshots.json"
WEAVE_RATE_XLSX_PATH = ROOT.parents[1] / "Data/TestData/Weave_Test_Dataset/RATE-WV-001-v1.0.xlsx"
WEAVE_RATE_CARD_ID = "RC-WV-001-v1"
WEAVE_WB_EXPECTED_SHA256 = "50bcf17c9d6da43f513445b4f51bdb161bf13ca542f6b65067f4eeb730694eab"

_DOC_PRIORITY = {"change_order": 1, "contract": 2, "sow": 3, "functional_spec": 4, "quote": 5}

# Canonical RATE-WV-001-v1.0.xlsx / QUO-WV-001-v2.0 (Q-06) roles, effective 2026-10-15.
WEAVE_QA_RATE_ROLES = [
    {"roleRateId": "wv-pm-mid", "jobRoleCode": "PM", "grade": "MID", "internalRate": 490000, "sellingRate": 740000},
    {"roleRateId": "wv-ux-junior", "jobRoleCode": "UX", "grade": "JUNIOR", "internalRate": 200000, "sellingRate": 260000},
    {"roleRateId": "wv-fe-junior", "jobRoleCode": "FE", "grade": "JUNIOR", "internalRate": 220000, "sellingRate": 330000},
    {"roleRateId": "wv-be-junior", "jobRoleCode": "BE", "grade": "JUNIOR", "internalRate": 220000, "sellingRate": 330000},
    {"roleRateId": "wv-ai-junior", "jobRoleCode": "AI", "grade": "JUNIOR", "internalRate": 220000, "sellingRate": 330000},
    {"roleRateId": "wv-infra-junior", "jobRoleCode": "INFRA", "grade": "JUNIOR", "internalRate": 240000, "sellingRate": 360000},
    {"roleRateId": "wv-sec-junior", "jobRoleCode": "SEC", "grade": "JUNIOR", "internalRate": 240000, "sellingRate": 360000},
    {"roleRateId": "wv-devops-junior", "jobRoleCode": "DEVOPS", "grade": "JUNIOR", "internalRate": 240000, "sellingRate": 360000},
    {"roleRateId": "wv-dba-junior", "jobRoleCode": "DBA", "grade": "JUNIOR", "internalRate": 240000, "sellingRate": 360000},
    {"roleRateId": "wv-sre-junior", "jobRoleCode": "SRE", "grade": "JUNIOR", "internalRate": 240000, "sellingRate": 360000},
    {"roleRateId": "wv-qa-junior", "jobRoleCode": "QA", "grade": "JUNIOR", "internalRate": 160000, "sellingRate": 240000},
]

_GRADE_MAP = {"초급": "JUNIOR", "중급": "MID", "고급": "SENIOR", "미구분": "UNSPECIFIED"}

WEAVE_QA_SCHEDULE = {
    "name": "Weave SI 범위 변경 관리 AI 서비스",
    "contract_start": "2026-10-15",
    "contract_end": "2026-12-20",
    "contract_end_ref": "CTR-WV-001-v2.0:C-03",
    "milestones": [
        {"id": "M1", "name": "착수·요구 기준선", "date": "2026-10-23", "ref": "SOW-WV-001:S-04"},
        {"id": "M2", "name": "최소 API·화면 계약", "date": "2026-11-13", "ref": "SOW-WV-001:S-04"},
        {"id": "M3", "name": "제한 환경 MVP 목표", "date": "2026-11-20", "ref": "SOW-WV-001:S-04"},
        {"id": "M4", "name": "추가 기능·MSA 개발 후보", "date": "2026-12-09", "ref": "SOW-WV-001:S-04"},
        {"id": "M5", "name": "FE 연동·AI/CN 통합시험", "date": "2026-12-15", "ref": "SOW-WV-001:S-04"},
        {"id": "M6", "name": "디자인·FE 최종 마감", "date": "2026-12-16", "ref": "SOW-WV-001:S-04"},
        {"id": "M7", "name": "공용 환경 UAT 및 회귀", "date": "2026-12-18", "ref": "SOW-WV-001:S-04"},
        {"id": "M8", "name": "최종 인수 및 인계", "date": "2026-12-20", "ref": "SOW-WV-001:S-04"},
    ],
    "change_orders": [
        {
            "co_id": "CO-WV-001-v2.0",
            "effective_date": "2026-12-08",
            "contract_end": "2026-12-20",
            "ref": "CO-WV-001:CO-07",
            "summary": "Jira 공용 조회 승인(3.5 MD, 1,170,000원), 계약 종료일 2026-12-20 유지",
        }
    ],
}


@dataclass(frozen=True)
class ProjectDependencies:
    """Validated, read-only project bundle required by runtime and replay paths."""

    project_id: str
    baseline_id: str
    baseline_as_of: str
    baselines: dict
    documents: dict
    sections: list[dict]
    rate_card_id: str
    rate_card: dict
    workbook: dict | None
    schedule: dict
    calc_policy: dict
    effort_rules: dict
    calculation_responses: dict
    work_activity: dict | None
    prompt_version: str
    prompt_sha256: str
    provenance: dict


def _read_weave_rate_xlsx(path: Path = WEAVE_RATE_XLSX_PATH) -> list[dict] | None:
    if not path.is_file():
        return None
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["단가표"]
    rows = []
    header_seen = False
    for r in ws.iter_rows(values_only=True):
        code = (r[0] or "").strip() if isinstance(r[0], str) else ""
        if code == "직군 코드":
            header_seen = True
            continue
        if not header_seen:
            continue
        if not code or code.startswith("등급") or code.startswith("기본") or code.startswith("단가"):
            continue
        grade_raw = str(r[5] or "초급").strip()
        grade = _GRADE_MAP.get(grade_raw)
        if not grade:
            raise FixtureUnavailable(f"unsupported grade in RATE-WV-001: {grade_raw}")
        rows.append(
            {
                "roleRateId": f"wv-{code.lower()}-{grade.lower()}",
                "jobRoleCode": code,
                "grade": grade,
                "internalRate": int(r[2]),
                "sellingRate": int(r[3]),
            }
        )
    return rows


def _normalize_weave_workbook(raw_workbook: dict) -> dict:
    """Align pseudonymized people names with staffing.rates keys cleanly without exposing PII."""
    workbook = deepcopy(raw_workbook)
    data = workbook.get("data") or {}
    source = workbook.get("source") or {}
    if source.get("sha256") != WEAVE_WB_EXPECTED_SHA256:
        raise FixtureUnavailable("weave_qa workbook hash drift against WV-IMPACT-001-v1.0.xlsx")
    people = data.get("people") or []
    staffing = data.get("staffing") or {}
    old_rates = staffing.get("rates") or {}
    if people and len(old_rates) == len(people) and set(old_rates) != {p["name"] for p in people}:
        # WV-IMPACT-001 staffing rows share exact person ordering with anonymized people aliases.
        ordered_values = list(old_rates.values())
        staffing["rates"] = {p["name"]: deepcopy(ordered_values[idx]) for idx, p in enumerate(people)}
    return workbook


def build_weave_qa_dependencies(
    *,
    baseline_path: Path = WEAVE_QA_BASELINE_PATH,
    snapshots_path: Path = PROJECT_SNAPSHOTS_PATH,
    rate_xlsx_path: Path = WEAVE_RATE_XLSX_PATH,
) -> ProjectDependencies:
    """Construct verified read-only dependencies for Weave QA baseline v2."""
    from app.agents.agent3 import prompts
    from app.agents.agent3.effort import load_effort_rules
    from app.integrations.work_activity.models import PullRequest, WorkActivitySnapshot
    from app.kb.backend_rates import to_card
    from app.kb.loader import chunk_uuid

    base = json.loads(Path(baseline_path).read_text(encoding="utf-8"))
    snaps = json.loads(Path(snapshots_path).read_text(encoding="utf-8"))
    if "weave_qa" not in snaps:
        raise FixtureUnavailable("missing weave_qa entry in project_snapshots.json")
    wv_snap = snaps["weave_qa"]

    project_id = base["project_id"]
    baseline_id = base["baseline"]["baseline_id"]
    as_of = base["baseline"]["as_of"]

    documents = {}
    for d in base["documents"]:
        dtype = str(d["doc_type"]).lower()
        if dtype in {"quote", "quotation", "rate_card", "estimate"}:
            raise FixtureUnavailable(f"quotation doc leaked into baseline: {d['doc_id']}")
        documents[d["doc_id"]] = {
            "doc_id": d["doc_id"],
            "backend_doc_id": d.get("backend_doc_id"),
            "project_id": project_id,
            "doc_type": dtype,
            "version": d["title"],
            "title": d["title"],
            "effective_date": d.get("effective_date"),
            "status": d.get("status"),
            "approval_state": "approved" if str(d.get("status", "")).upper() == "APPROVED" else "draft",
            "priority_rank": _DOC_PRIORITY.get(dtype, 9),
        }

    extraction_version = "weave-qa-baseline-v2"
    sections = []
    for chunk in base["chunks"]:
        if chunk["doc_id"] not in documents:
            raise FixtureUnavailable(f"chunk outside baseline documents: {chunk['doc_id']}")
        cid = chunk_uuid(chunk["doc_id"], chunk["section_id"], extraction_version)
        sections.append(
            {
                "doc_id": chunk["doc_id"],
                "doc_type": documents[chunk["doc_id"]]["doc_type"],
                "priority_rank": documents[chunk["doc_id"]]["priority_rank"],
                "doc_version": documents[chunk["doc_id"]]["title"],
                "project_id": project_id,
                "section_id": chunk["section_id"],
                "heading": chunk.get("heading") or "",
                "text": chunk["text"],
                "page": chunk.get("page"),
                "page_end": chunk.get("page"),
                "line_start": chunk.get("line_start"),
                "line_end": chunk.get("line_end"),
                "extraction_version": extraction_version,
                "chunk_id": cid,
                "locator": f"chunk:{cid}",
                "start_offset": None,
                "end_offset": None,
            }
        )

    baselines = {
        baseline_id: {
            "baseline_id": baseline_id,
            "project_id": project_id,
            "version_no": base["baseline"]["version_no"],
            "as_of": as_of,
            "document_ids": list(documents),
        }
    }

    xlsx_roles = _read_weave_rate_xlsx(rate_xlsx_path)
    if xlsx_roles is not None and xlsx_roles != WEAVE_QA_RATE_ROLES:
        raise FixtureUnavailable("RATE-WV-001-v1.0.xlsx drifted from canonical WEAVE_QA_RATE_ROLES")
    rate_card = to_card({"hoursPerMd": 8, "roleRates": deepcopy(WEAVE_QA_RATE_ROLES)})
    prompt_version = prompts.prompt_version_for_card(rate_card)
    prompt_sha256 = sha256(prompts.PROMPT_DIR / f"{prompt_version}.txt")

    workbook = _normalize_weave_workbook(wv_snap["workbook"])
    prs = [PullRequest.model_validate(p) for p in wv_snap.get("public_prs") or []]
    work_activity = (
        WorkActivitySnapshot.build(fetched_at=f"{as_of}T00:00:00Z", pull_requests=prs).model_dump(mode="json")
        if prs
        else None
    )

    kb_dir = ROOT / "data/kb"
    calc_policy = json.loads((kb_dir / "calc_policy.json").read_text(encoding="utf-8"))
    calc_responses = json.loads((ROOT / "data/fixtures/backend_calculations.json").read_text(encoding="utf-8"))["responses"]

    snapshot_roles = {r["role"]: r for r in wv_snap.get("rate_card_roles", [])}
    return ProjectDependencies(
        project_id=project_id,
        baseline_id=baseline_id,
        baseline_as_of=as_of,
        baselines=baselines,
        documents=documents,
        sections=sections,
        rate_card_id=WEAVE_RATE_CARD_ID,
        rate_card=rate_card,
        workbook=workbook,
        schedule=deepcopy(WEAVE_QA_SCHEDULE),
        calc_policy=calc_policy,
        effort_rules=load_effort_rules(),
        calculation_responses=calc_responses,
        work_activity=work_activity,
        prompt_version=prompt_version,
        prompt_sha256=prompt_sha256,
        provenance={
            "baseline_path": str(Path(baseline_path).relative_to(ROOT)),
            "baseline_sha256": sha256(Path(baseline_path)),
            "snapshots_path": str(Path(snapshots_path).relative_to(ROOT)),
            "snapshots_sha256": sha256(Path(snapshots_path)),
            "rate_xlsx_verified": xlsx_roles is not None,
            "rate_xlsx_sha256": sha256(rate_xlsx_path) if rate_xlsx_path.is_file() else None,
            "rate_card_roles_count": len(WEAVE_QA_RATE_ROLES),
            "snapshot_rate_card_audit": {
                "snapshot_role_count": len(snapshot_roles),
                "missing_from_snapshot": sorted(
                    {r["jobRoleCode"] for r in WEAVE_QA_RATE_ROLES} - set(snapshot_roles)
                ),
                "ux_internal_rate_snapshot_vs_xlsx": {
                    "snapshot": (snapshot_roles.get("UX") or {}).get("internal_rate"),
                    "xlsx": 200000,
                },
            },
            "workbook_source": workbook.get("source"),
            "unresolved_baseline_metadata": [
                "documents[].title ends with -v1.0 while extracted chunks reference -v2.0",
                "documents[].effective_date is null in metadata; dates reside in chunk bodies",
            ],
        },
    )


_PROVIDERS: dict[tuple[str, str], Callable[[], ProjectDependencies]] = {
    (WEAVE_QA_PROJECT_ID, WEAVE_QA_BASELINE_ID): build_weave_qa_dependencies,
}


def resolve_project_dependencies(project_id: str, baseline_id: str) -> ProjectDependencies:
    """Resolve verified project/baseline dependencies strictly without synthetic fallbacks."""
    factory = _PROVIDERS.get((project_id, baseline_id))
    if factory is None:
        raise FixtureUnavailable(f"unregistered project/baseline dependency provider: {project_id}/{baseline_id}")
    return factory()

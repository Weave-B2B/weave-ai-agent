"""② 가드 규칙 (코드가 정하는 것): 인용 검증, 기준선 밖 근거 제거, 근거 없음 → unclear 강제."""
from schema.schemas import Agent2Output

from app.agents.agent2.quote_context import consistent
from app.kb.loader import baselines, documents
from app.orchestration.progress import current_progress_scope, progress_tool_call
from app.tools.doc_tools import verify_quote

_NEED_EVIDENCE = {"in_scope", "out_of_scope", "approved_change"}
_EXCLUSION_PHRASES = (
    "구성하지 않는다", "구성하지 않음",
    "지원하지 않는다", "지원하지 않음",
    "제공하지 않는다", "제공하지 않음",
    "포함하지 않는다", "포함하지 않음",
    "적용하지 않는다", "적용하지 않음",
    "대상에서 제외", "범위에서 제외", "범위 외", "범위 밖",
    "미지원", "제외한다", "제외된다", "제외됨",
)


def find_exclusion_phrase(quote: str) -> str | None:
    """직접 근거 인용문에서 범위 제외·미지원을 뜻하는 부정 표현을 찾는다."""
    normalized = " ".join((quote or "").split())
    return next((phrase for phrase in _EXCLUSION_PHRASES if phrase in normalized), None)


def _valid_change_order(ref: str | None, kept: list[dict], allowed: set[str]) -> bool:
    return (bool(ref) and ref in allowed and documents().get(ref, {}).get("doc_type") == "change_order"
            and any(ev["doc_id"] == ref for ev in kept))


def apply_guards(out: Agent2Output, *, requests: dict[str, str] | None = None) -> Agent2Output:
    """verify_quote로 Evidence.verified를 채우고, 검증 실패·기준선 밖 근거는 버린다.
    근거가 남지 않은 판단은 unclear로 내리고 이유를 missing_info에 적는다. (공통기준 7장 3·7항)"""
    ctx = out.context
    bl = baselines().get(ctx.baseline_id or "")
    allowed = set(bl["document_ids"]) if bl else set()
    data = out.model_dump()
    scope = current_progress_scope()
    emit_verify = scope.get("agent_id") == "agent2"
    recheck = bool(scope.get("recheck"))
    total_quotes = sum(len(a.get("evidence", [])) for a in data["assessments"])
    verified_total = 0

    def _run_verify(tr_out: dict | None = None):
        nonlocal verified_total
        for a in data["assessments"]:
            kept, dropped = [], []
            for ev in a["evidence"]:
                in_baseline = ev["doc_id"] in allowed and documents().get(ev["doc_id"], {}).get("project_id") == ctx.project_id
                ok = in_baseline and verify_quote(ev["quote"], ev["doc_id"], ev["section_id"])["verified"]
                if ok and requests is not None:
                    ok = (bl.get("project_id") == ctx.project_id
                          and consistent(ev, ctx.project_id, requests.get(a["item_id"], ""), a["label"]))
                if ok:
                    verified_total += 1
                (kept if ok else dropped).append({**ev, "verified": True} if ok else ev)
            a["evidence"] = kept
            if dropped:
                a["uncertainties"] = a["uncertainties"] + [f"검증 실패·기준선 밖 근거 {len(dropped)}건 제외"]
                # 직접 근거가 빠졌다면 strong을 유지하지 않는다
                if kept and a["evidence_level"] == "strong" and not any(ev["match_type"] == "direct" for ev in kept):
                    a["evidence_level"] = "medium"
            if a["label"] in _NEED_EVIDENCE and not kept:
                a["label"], a["evidence_level"], a["approved_change_ref"], a["confirmation_answer"] = "unclear", "none", None, None
                a["missing_info"] = a["missing_info"] + ["검증된 근거 없음 — 판단 보류"]
            elif a["label"] == "approved_change" and not _valid_change_order(a["approved_change_ref"], kept, allowed):
                # 다른 기능만 승인한 변경합의서로 승인 범위를 넓히지 않는다 — 참조 문서가 이 기준선의 변경합의서이고 근거에도 있어야 한다
                a["label"], a["evidence_level"], a["approved_change_ref"], a["confirmation_answer"] = "unclear", "none", None, None
                a["missing_info"] = a["missing_info"] + ["이 항목을 승인한 변경합의서 근거 미확인 — 판단 보류"]
            elif a["label"] == "in_scope" and not any(ev["role"] == "superseding" for ev in kept):
                contradiction = next(
                    ((ev, find_exclusion_phrase(ev["quote"])) for ev in kept
                     if ev["role"] == "basis" and ev["match_type"] != "not_mentioned" and find_exclusion_phrase(ev["quote"])),
                    None,
                )
                if contradiction is not None:
                    ev, phrase = contradiction
                    a["label"], a["evidence_level"], a["confirmation_answer"] = "unclear", "interpretation_needed", None
                    a["missing_info"] = a["missing_info"] + [
                        f"인용 근거({ev['section_id']})에 부정·제외 표현('{phrase}')이 포함되어 '범위 내(in_scope)' 판단과 모순됩니다. "
                        "제외 조건 해당 여부를 담당자가 확인해 주세요."
                    ]
                    a["uncertainties"] = a["uncertainties"] + [
                        f"인용 근거({ev['section_id']})에 '{phrase}' 표현이 있어 범위 내 판단과 충돌함"
                    ]
        if tr_out is not None:
            tr_out["result_summary"] = {"count": total_quotes, "matched_count": verified_total}

    if emit_verify:
        with progress_tool_call(
            "verify_quote",
            "추가 인용 근거와 기존 검토 결과를 대조 검증하고 있어요." if recheck else "인용한 조항 근거가 문서 원문과 일치하는지 검증하고 있어요.",
            icon_type="compare",
            done_message=lambda r: f"인용 근거 {r.get('matched_count', 0)}건 원문 일치를 확인했어요.",
        ) as tr:
            _run_verify(tr)
    else:
        _run_verify(None)
    return Agent2Output.model_validate(data)

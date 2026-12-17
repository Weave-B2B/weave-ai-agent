"""Read-only Project Context Snapshot (MVP, opt-in via PROJECT_CONTEXT_ENABLED).

Gives question judgment the project's basic shape before detailed RAG/tool
lookups: purpose, features, workflow, roles, integrations and constraints from
the *approved baseline documents*, kept apart from what work activity shows is
implemented and from what the current request newly asks for.

No new store, agent or DB write: it reuses ``list_baseline_docs``/``search_docs``
(baseline-scoped, so another project's documents can never enter) and caches by
project + baseline + document versions. Nothing here is specific to one project.
``backend_project_bridge.load_backend_project_context`` is deliberately not used:
it syncs local runs into the Backend DB and may create rate cards (side effects).

Verified against a real multi-document baseline (contract/SOW/FSP/CO/quotation):
plain topic search pulled staffing tables (personal names) and selling-rate
tables into question judgment. Topics therefore search only the document types
that define them, quotation/pricing documents never enter this view (pricing
belongs to Agent 3), and staffing/contact sections are dropped.
"""
import hashlib
import json
import re
from threading import Lock

VERSION = "project-context/2"
# Generic SI-project topics: (query, preferred document types). Query text never
# names a particular product; types are the standard baseline document kinds.
SPEC = ("FUNCTIONAL_SPEC", "SOW")
TOPICS = {
    "purpose": ("프로젝트 목적 개요 배경 목표 사업 범위", ("SOW", "CONTRACT")),
    "features": ("주요 기능 목록 기능 ID 범위 IN 제공 기능", SPEC),
    "exclusions": ("제외 범위 OUT 별도 변경 대상 최초 제외", SPEC + ("CHANGE_ORDER",)),
    "changes": ("변경 합의 추가 기능 변경 범위 승인", ("CHANGE_ORDER",)),
    "workflow": ("업무 흐름 처리 절차 프로세스 단계", SPEC),
    "roles": ("사용자 역할 권한 관리자 접근", SPEC + ("CHANGE_ORDER",)),
    "integrations": ("외부 시스템 연동 인터페이스 API 연결", SPEC + ("CHANGE_ORDER",)),
    "constraints": ("제약 사항 비기능 요구사항 보안 성능", SPEC + ("CONTRACT",)),
}
# Pricing stays with Agent 3; it is never question-judgment context.
# Backend maps QUOTATION -> doc_type "quote", so include both forms.
EXCLUDED_DOC_TYPES = {"QUOTATION", "QUOTE", "RATE_CARD", "ESTIMATE"}
MAX_TEXT = 280
# Staffing/contact/signature tables carry personal names; drop those sections (safe side)
# while preserving normal contract clauses (e.g. "서명된 변경합의서", "서명하기 전에는").
_STAFFING = re.compile(r"담당|투입|연락처|이메일|전화|휴대폰|주민|계좌|성명|서명\s*기록|서명란|서명\s*당사자|대표이사|날인")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"\b0\d{1,2}[-. ]?\d{3,4}[-. ]?\d{4}\b")
_RRN = re.compile(r"\b\d{6}[- ]?[1-4]\d{6}\b")
_SIGNER = re.compile(r"(권한자|서명자|대표이사)\s*[:：]?\s*[가-힣]{2,4}")
_COMPACT_SIGNER = re.compile(r"(발주사|수행사)(?:권한자)?([가-힣]{2,4})(?=\d{4}[-.]\d{2}[-.]\d{2})")
_CACHE: dict[str, dict] = {}
_LOCK = Lock()


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _clip(text):
    text = " ".join((text or "").split())
    text = _RRN.sub("[주민번호]", _PHONE.sub("[연락처]", _EMAIL.sub("[이메일]", text)))
    text = _SIGNER.sub(r"\1 [성명]", text)
    text = _COMPACT_SIGNER.sub(r"\1 [성명] ", text)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def _type(doc):
    return str(doc.get("doc_type") or "").upper()


def _usable(row, allowed):
    text = row.get("text") or ""
    return row.get("doc_id") in allowed and text.strip() and not _STAFFING.search(text)


def _default_search():
    from app.tools import doc_tools
    def search(query, baseline_id, k, doc_types=None):
        # Backends spell document types differently (FUNCTIONAL_SPEC vs functional_spec).
        types = sorted({v for t in doc_types or () for v in (t, t.lower())}) or None
        return doc_tools.search_docs(query, baseline_id, top_k=k, filters={"doc_types": types} if types else None)
    return search


def _search(search, query, baseline_id, k, doc_types):
    try:
        return search(query, baseline_id, k, doc_types)
    except TypeError:  # simple (query, baseline, k) search callables
        return search(query, baseline_id, k)


def build_project_context(project_id, baseline_id, *, list_docs=None, search=None, top_k=3):
    """Contract-side snapshot for one project baseline; cached per document version."""
    from app.tools import doc_tools
    list_docs = list_docs or doc_tools.list_baseline_docs
    search = search or _default_search()
    if not project_id or not baseline_id:
        return {"version": VERSION, "project_id": project_id, "baseline_id": baseline_id,
                "status": "unavailable", "reason": "project or baseline unknown", "contract": {}, "documents": []}
    try:
        listing = list_docs(baseline_id)
    except Exception as exc:  # lookup failure is not the absence of a contract
        return {"version": VERSION, "project_id": project_id, "baseline_id": baseline_id,
                "status": "error", "reason": type(exc).__name__, "contract": {}, "documents": []}
    if listing.get("project_id") and listing.get("project_id") != project_id:
        return {"version": VERSION, "project_id": project_id, "baseline_id": baseline_id,
                "status": "unavailable", "reason": "project_id mismatch", "contract": {}, "documents": []}
    documents = [{"doc_id": d["doc_id"], "title": d.get("title") or d["doc_id"],
                  "doc_version": d.get("doc_version") or d.get("version"), "doc_type": _type(d)}
                 for d in listing.get("documents", []) if _type(d) not in EXCLUDED_DOC_TYPES]
    key = _hash([VERSION, project_id, baseline_id, documents, TOPICS, top_k])
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    types_present = {d["doc_type"] for d in documents}
    contract, unavailable = {}, []
    allowed = {d["doc_id"] for d in documents}
    for topic, (query, preferred) in TOPICS.items():
        doc_types = [t for t in preferred if t in types_present] or None
        try:
            rows = _search(search, query, baseline_id, top_k, doc_types)
        except Exception as exc:
            unavailable.append({"topic": topic, "status": "error", "error_type": type(exc).__name__})
            continue
        facts = [{"text": _clip(r.get("text")), "ref": f"{r['doc_id']}:{r['section_id']}", "source": "contract"}
                 for r in rows if _usable(r, allowed)]
        if facts:
            contract[topic] = facts
        else:
            unavailable.append({"topic": topic, "status": "empty"})
    snapshot = {"version": VERSION, "project_id": project_id, "baseline_id": baseline_id, "cache_key": key,
                "status": "ok", "documents": documents, "contract": contract, "unavailable": unavailable}
    with _LOCK:
        _CACHE[key] = snapshot
    return snapshot


def related_to_request(snapshot, requested_items, *, search=None, top_k=2):
    """Per requested item, the baseline clauses about the same feature (existing,
    excluded or changed). Not cached: it depends on the request text."""
    if snapshot.get("status") != "ok":
        return []
    search = search or _default_search()
    allowed = {d["doc_id"] for d in snapshot.get("documents", [])}
    types = sorted({d["doc_type"] for d in snapshot.get("documents", [])}) or None
    related = []
    for item in requested_items:
        text = (item.get("text") or "").strip()
        if not text:
            continue
        try:
            rows = _search(search, text, snapshot["baseline_id"], top_k, types)
        except Exception as exc:
            related.append({"item_id": item.get("item_id"), "status": "error", "error_type": type(exc).__name__})
            continue
        facts = [{"text": _clip(r.get("text")), "ref": f"{r['doc_id']}:{r['section_id']}", "source": "contract"}
                 for r in rows if _usable(r, allowed)]
        related.append({"item_id": item.get("item_id"), "status": "ok" if facts else "empty", "clauses": facts})
    return related


def context_for(snapshot, *, requested_items=(), activity=None, role="gate", related=None):
    """Scope per role; contract / implemented / requested are never merged."""
    if role not in {"gate", "writer"}:
        return None
    view = {"version": snapshot["version"], "status": snapshot["status"],
            "documents": [d["title"] for d in snapshot.get("documents", [])],
            "contract_baseline": snapshot.get("contract", {}),
            "lookup_gaps": snapshot.get("unavailable", []),
            "requested_now": [{"item_id": i.get("item_id"), "text": _clip(i.get("text"))} for i in requested_items],
            "note": "contract_baseline=승인 문서 근거, related_baseline=이번 요청과 관련된 승인 문서 조항, "
                    "implemented=작업 이력(계약 근거 아님), requested_now=이번 요청"}
    if related:
        view["related_baseline"] = related
    if activity:
        view["implemented"] = [{"ref": a["ref"], "system": a.get("system"), "text": _clip(a.get("text"))}
                               for a in activity][:12]
    if role == "writer":
        view.pop("lookup_gaps")
    return view


def clear_cache():
    with _LOCK:
        _CACHE.clear()

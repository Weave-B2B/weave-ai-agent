"""Project Context Snapshot MVP: read-only, per-project/version cache, no contract/activity mixing."""
from app.core.config import Settings
from app.orchestration import project_context as pc


def fake_docs(version="v1", docs=("D1",)):
    calls = []
    def list_docs(baseline_id):
        calls.append(("list", baseline_id))
        return {"documents": [{"doc_id": f"{baseline_id}:{d}", "title": f"{d} 계약서", "doc_version": version} for d in docs]}
    def search(query, baseline_id, k):
        calls.append(("search", baseline_id))
        return [{"doc_id": f"{baseline_id}:D1", "section_id": "S1", "text": f"{baseline_id} 조항 {query}"},
                {"doc_id": "OTHER:D9", "section_id": "S9", "text": "다른 프로젝트 문서"}]
    return list_docs, search, calls


def setup_function():
    pc.clear_cache()


def test_flag_is_off_by_default():
    assert not Settings(_env_file=None).project_context_enabled


def test_snapshot_is_baseline_scoped_and_cached_per_document_version():
    list_docs, search, calls = fake_docs()
    a = pc.build_project_context("P1", "P1:BL-1", list_docs=list_docs, search=search)
    assert a["status"] == "ok" and set(a["contract"]) == set(pc.TOPICS)
    assert all(f["ref"].startswith("P1:BL-1:") for facts in a["contract"].values() for f in facts)
    searches = sum(c[0] == "search" for c in calls)
    assert pc.build_project_context("P1", "P1:BL-1", list_docs=list_docs, search=search) is a
    assert sum(c[0] == "search" for c in calls) == searches  # cache hit: no re-query
    list_v2, search_v2, _ = fake_docs("v2")
    b = pc.build_project_context("P1", "P1:BL-1", list_docs=list_v2, search=search_v2)
    assert b["cache_key"] != a["cache_key"]  # new document version is never served from the old snapshot


def test_projects_never_share_snapshot_or_documents():
    list_docs, search, _ = fake_docs()
    a = pc.build_project_context("P1", "P1:BL-1", list_docs=list_docs, search=search)
    b = pc.build_project_context("P2", "P2:BL-1", list_docs=list_docs, search=search)
    assert a["cache_key"] != b["cache_key"]
    texts = [f["text"] for facts in b["contract"].values() for f in facts]
    assert texts and all("P2:BL-1" in t for t in texts)


def test_lookup_failure_is_reported_not_treated_as_absence():
    def broken(*a):
        raise TimeoutError
    list_docs, _, _ = fake_docs()
    out = pc.build_project_context("P1", "P1:BL-1", list_docs=list_docs, search=broken)
    assert out["contract"] == {} and {u["status"] for u in out["unavailable"]} == {"error"}
    assert pc.build_project_context("P1", "P1:BL-1", list_docs=broken)["status"] == "error"
    assert pc.build_project_context("P1", None)["status"] == "unavailable"


def test_role_view_keeps_contract_activity_and_request_separate():
    list_docs, search, _ = fake_docs()
    snap = pc.build_project_context("P1", "P1:BL-1", list_docs=list_docs, search=search)
    view = pc.context_for(snap, requested_items=[{"item_id": "R1", "text": "알림 추가"}],
                          activity=[{"ref": "JIRA-1", "system": "jira", "text": "알림 구현 완료"}])
    assert view["requested_now"] == [{"item_id": "R1", "text": "알림 추가"}]
    assert view["implemented"][0]["ref"] == "JIRA-1"
    assert all(f["source"] == "contract" for facts in view["contract_baseline"].values() for f in facts)
    assert pc.context_for(snap, role="agent3") is None


# A realistic multi-document baseline (contract/SOW/FSP/CO/quotation), shaped like
# the Weave QA project export used for the real-document verification.
DOCS = {"CTR": "CONTRACT", "SOW": "SOW", "FSP": "FUNCTIONAL_SPEC", "CO": "CHANGE_ORDER", "QUO": "QUOTATION"}
SECTIONS = [
    ("SOW", "S-01", "프로젝트 목적: SI 범위 변경 요청을 분석하는 AI 서비스 구축. 사업 범위와 목표."),
    ("FSP", "F-11", "| WV-F11 | Jira 개인 조회 | IN | 기능 목록 |"),
    ("FSP", "F-16", "| WV-F16 | GitHub 연동 공용 공유·쓰기 | 별도 변경 대상, 최초 제외 OUT |"),
    ("FSP", "F-17", "| WV-F17 | Slack/Teams 신규 양방향 연동 | 별도 변경 대상, 최초 제외 OUT |"),
    ("FSP", "F-A01", "| TC1 로그인 | WV-F01 | 김민수·이영희 / 담당·검수 기준 기능 목록 |"),
    ("CO", "CO-01", "변경 합의: 관리자 Jira 공용 조회 승인. GitHub 공유는 최종 승인하지 않음."),
    ("QUO", "Q-02", "기능 목록 판매 단가 BE 520,000원 / MD 업무 흐름 연동"),
    ("CTR", "C-07", "투입 인력 연락처 010-1234-5678 hong@example.com 담당자 명단"),
]


def real_shape():
    from app.tools.doc_tools import _lexical
    pool = [{"doc_id": d, "section_id": s, "heading": "", "text": t} for d, s, t in SECTIONS]
    def list_docs(baseline_id):
        return {"documents": [{"doc_id": d, "title": f"{d}-v1.0", "doc_type": t} for d, t in DOCS.items()]}
    def search(query, baseline_id, k, doc_types=None):
        rows = [s for s in pool if not doc_types or DOCS[s["doc_id"]] in doc_types]
        return [{"doc_id": s["doc_id"], "section_id": s["section_id"], "text": s["text"]} for _, s in _lexical(query, rows)[:k]]
    return list_docs, search


def test_real_baseline_shape_excludes_pricing_and_personal_data():
    list_docs, search = real_shape()
    snap = pc.build_project_context("P1", "BL-1", list_docs=list_docs, search=search)
    facts = [f for topic in snap["contract"].values() for f in topic]
    texts = " ".join(f["text"] for f in facts)
    assert "QUO" not in {d["doc_id"] for d in snap["documents"]}
    assert not any(f["ref"].startswith(("QUO:", "CTR:C-07", "FSP:F-A01")) for f in facts)
    assert "520,000" not in texts and "김민수" not in texts and "010-" not in texts and "@" not in texts
    assert any(f["ref"] == "FSP:F-17" for f in snap["contract"]["exclusions"])
    assert any(f["ref"] == "CO:CO-01" for f in snap["contract"]["changes"])


def test_request_related_clauses_link_existing_and_excluded_features():
    list_docs, search = real_shape()
    snap = pc.build_project_context("P1", "BL-1", list_docs=list_docs, search=search)
    related = pc.related_to_request(snap, [{"item_id": "R1", "text": "GitHub 관리자 공용 공유 연동"},
                                            {"item_id": "R2", "text": "Slack 연동으로 메시지 수집"}], search=search)
    refs = {r["item_id"]: [c["ref"] for c in r["clauses"]] for r in related}
    assert "FSP:F-16" in refs["R1"] and "FSP:F-17" in refs["R2"]
    view = pc.context_for(snap, requested_items=[{"item_id": "R1", "text": "GitHub"}], related=related)
    assert view["related_baseline"] == related and "contract_baseline" in view
    assert pc.related_to_request({"status": "error"}, [{"item_id": "R1", "text": "x"}]) == []


def test_excludes_backend_quote_type_masks_signers_and_blocks_project_mismatch():
    def list_docs(baseline_id):
        return {
            "project_id": "P1",
            "documents": [
                {"doc_id": "D-CO", "title": "CO-1", "doc_type": "change_order"},
                {"doc_id": "D-QUO", "title": "QUO-1", "doc_type": "quote"},
            ],
        }

    def search(query, baseline_id, k, doc_types=None):
        return [
            {"doc_id": "D-CO", "section_id": "CO-03", "text": "서명된 변경합의서 효력. 발주사 권한자 김서진, 수행사 권한자 이도윤이 2026-10-05 서명. 900101-1234567"},
            {"doc_id": "D-CO", "section_id": "CO-04", "text": "서명 기록 (합성 데이터) 발주사김서진2026-10-05"},
            {"doc_id": "D-QUO", "section_id": "Q-01", "text": "견적 단가 999,000원"},
        ]

    snap = pc.build_project_context("P1", "BL-1", list_docs=list_docs, search=search)
    assert [d["doc_id"] for d in snap["documents"]] == ["D-CO"]
    texts = " ".join(f["text"] for facts in snap["contract"].values() for f in facts)
    assert "999,000" not in texts
    assert "김서진" not in texts and "이도윤" not in texts and "900101-1234567" not in texts
    assert "서명된 변경합의서" in texts
    assert not any(f["ref"] == "D-CO:CO-04" for facts in snap["contract"].values() for f in facts)

    mismatch = pc.build_project_context("P2", "BL-1", list_docs=list_docs, search=search)
    assert mismatch["status"] == "unavailable" and mismatch["reason"] == "project_id mismatch"

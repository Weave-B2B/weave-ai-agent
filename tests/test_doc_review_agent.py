"""문서 검토 에이전트 (#91) — FakeLlm으로 울타리·빠짐없음·기록 확인."""
import pytest
from app.agents.doc_review import DocReviewAgent, DocReviewInput
from app.llm.fake import FakeLlm
from eval.doc_review.dataset import load_cases, materialize


@pytest.fixture(autouse=True)
def _single_action(monkeypatch):
    """이 파일의 행동 스크립트는 한 단계 한 행동 형식이다 (기본값은 여러 행동, #148)."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "doc_review_multi_action", False)
    monkeypatch.setattr(settings, "doc_review_read_cap", 6)



def _case(cid):
    case = next(c for c in load_cases() if c["id"] == cid)
    return case, DocReviewInput(as_of=case["as_of"], documents=materialize(case), prior_judgments=case.get("prior_judgments", []))


def _keys(inp):
    return [f"{d['document_id']}@v{d['version_no']}#{i['item_id']}" for d in inp.documents for i in d["items"]]


def test_version_case_records_change_and_only_changed_items_remain():
    _, inp = _case("V06")
    target = next(k for k in _keys(inp) if k.startswith("CTR-A-001-v1.0@v2") and "B1-00005" in k)
    llm = FakeLlm([
        {"thought": "제4조 금액이 바뀜", "action": "record_finding", "keys": [], "codes": [],
         "finding": {"type": "CHANGE", "items": [target], "title": "계약 대금 변경", "explanation": "60,000,000원에서 66,000,000원으로 증액",
                     "confidence": "high", "change": "modified"}},
        {"thought": "끝", "action": "finish", "keys": [], "codes": []},
    ])
    result = DocReviewAgent(llm).run(inp)
    assert [(f.type, f.codes) for f in result.findings] == [("CHANGE", ["제4조"])]
    assert result.unchecked == [] and result.coverage["checked"] == result.coverage["items"]
    assert "<version_diff>" in llm.calls[0]["user"]       # 규칙 도구 결과를 관찰에 싣는다


def test_finish_is_rejected_until_items_checked_then_unchecked_marked():
    _, inp = _case("M08")
    keys = _keys(inp)
    llm = FakeLlm([{"thought": "끝", "action": "finish", "keys": [], "codes": []}] * 3)
    result = DocReviewAgent(llm).run(inp)
    assert len(llm.calls) == 3                            # 두 번 거절 후 세 번째에 끝냄
    assert "rejected" in str(result.trace[0]) and len(result.unchecked) == len(keys)

    llm = FakeLlm([{"thought": "모두 확인", "action": "mark_checked", "keys": keys + ["X@v1#nope"], "codes": []},
                   {"thought": "끝", "action": "finish", "keys": [], "codes": []}])
    result = DocReviewAgent(llm).run(inp)
    assert result.unchecked == [] and result.trace[0]["result"]["unknown_keys"] == ["X@v1#nope"]


def test_failed_document_becomes_system_unchecked_finding_and_invented_keys_rejected():
    _, inp = _case("M06")
    keys = _keys(inp)
    llm = FakeLlm([
        {"thought": "가짜 키", "action": "record_finding", "keys": [], "codes": [],
         "finding": {"type": "MISSING", "items": ["QUO-A-001-v1.0@v1#B1-00002"], "title": "x", "explanation": "x", "confidence": "low"}},
        {"thought": "확인", "action": "mark_checked", "keys": keys, "codes": []},
        {"thought": "끝", "action": "finish", "keys": [], "codes": []},
    ])
    result = DocReviewAgent(llm).run(inp)
    assert "error" in result.trace[0]["result"]           # 추출 실패 문서 항목 키는 쓸 수 없다
    assert [(f.type, f.docs, f.source) for f in result.findings] == [("UNCHECKED", ["QUO-A-001-v1.0"], "system")]


def test_prior_judgment_tool_filters_by_document_and_code():
    _, inp = _case("M07")
    llm = FakeLlm([{"thought": "기존 판단 조회", "action": "prior_judgments", "document_id": "FSP-A-001-v1.0", "codes": ["A-F16"], "keys": []},
                   {"thought": "확인", "action": "mark_checked", "keys": _keys(inp), "codes": []},
                   {"thought": "끝", "action": "finish", "keys": [], "codes": []}])
    result = DocReviewAgent(llm).run(inp)
    assert result.trace[0]["result"]["judgments"][0]["change_request"] == "CR-07"


def test_code_reuse_change_is_split_into_removed_and_added():
    _, inp = _case("V09")
    old = next(k for k in _keys(inp) if k.startswith("FSP-A-001-v1.0@v1") and k.endswith("#B1-00011"))
    llm = FakeLlm([{"thought": "대체됨", "action": "record_finding", "keys": [], "codes": [],
                    "finding": {"type": "CHANGE", "items": [old], "title": "A-F09 대체", "explanation": "결제 오류 처리가 위시리스트로 대체",
                                "confidence": "high", "change": "modified"}},
                   {"thought": "끝", "action": "finish", "keys": [], "codes": []}])
    result = DocReviewAgent(llm).run(inp)
    assert sorted(f.change for f in result.findings) == ["added", "removed"]
    assert result.unchecked == []


def test_read_items_kept_once_outside_history_window():
    _, inp = _case("M03")
    keys = _keys(inp)
    reads = [{"thought": "읽기", "action": "read_items", "keys": [keys[0]], "codes": []}] + \
            [{"thought": "다시", "action": "read_items", "keys": [keys[0]], "codes": []}] + \
            [{"thought": "찾기", "action": "find_same_items", "query": "계약 대금", "keys": [], "codes": []}] * 11
    llm = FakeLlm(reads + [{"thought": "확인", "action": "mark_checked", "keys": keys, "codes": []},
                           {"thought": "끝", "action": "finish", "keys": [], "codes": []}])
    result = DocReviewAgent(llm).run(inp)
    assert result.trace[1]["result"] == {"read": [], "already_read": [keys[0]]}   # 같은 항목은 다시 싣지 않는다
    last_obs = llm.calls[-1]["user"]
    assert keys[0] in last_obs.split("<read_items>")[1].split("</read_items>")[0]  # 기록 창을 벗어나도 원문은 남는다


# ───────── 번호 밀림·재사용, 새 효력 조항 (2026-12-04 QA 회귀) ─────────

def _doc(doc_id, ver, clauses):
    return {"document_id": doc_id, "document_type": "FUNCTIONAL_SPEC", "version_no": ver, "extraction_status": "READY",
            "items": [{"item_id": f"v{ver}-{n}", "code": code, "heading": f"[문서 > {code} {title}]", "text": f"## {code} {title}\n\n{body}", "page": 1}
                      for n, (code, title, body) in enumerate(clauses)]}


_FSP_V1 = [("FS-06", "알림", "알림은 이메일로만 보낸다."), ("FS-07", "관리자 통계", "월간 방문자 수와 인기 장소 상위 10곳을 보여 준다."),
           ("FS-08", "검수 기준", "검수 기간은 납품 후 7영업일이며 중대 결함 0건일 때 합격으로 본다.")]
_FSP_V2 = [("FS-06", "알림", "알림은 이메일로만 보낸다."), ("FS-07", "검수 기준", "검수 기간은 납품 후 7영업일이며 중대 결함 0건일 때 합격으로 본다."),
           ("FS-08", "영어 화면", "모든 사용자 화면에 영어 표시를 추가한다. 기존 한국어 화면은 유지한다.")]


def _key(doc, code):
    return next(f"{doc['document_id']}@v{doc['version_no']}#{i['item_id']}" for i in doc["items"] if i["code"] == code)


def test_renumbered_clause_does_not_swallow_new_clause_that_reuses_its_number():
    from app.tools.doc_review import version_diff
    v1, v2 = _doc("FSP", 1, _FSP_V1), _doc("FSP", 2, _FSP_V2)
    diff = {t["title"]: t for t in version_diff([v1, v2])["items"]}
    assert diff["FS-08 영어 화면"]["summary"]["change"] == "added"
    assert diff["FS-08 영어 화면"]["summary"].get("code_reused") is True        # 검수 기준이 비운 FS-08을 새 조항이 씀
    assert {m["item_id"] for m in diff["FS-07 검수 기준"]["members"]} == {"v1-2", "v2-1"}

    # 관리자 통계 삭제를 먼저 기록하고 끝내도, 새 FS-08(영어 화면)은 확인된 것으로 처리되지 않는다
    llm = FakeLlm([
        {"thought": "FS-07 삭제", "action": "record_finding", "keys": [], "codes": [],
         "finding": {"type": "CHANGE", "items": [_key(v1, "FS-07")], "title": "관리자 통계 삭제", "explanation": "삭제됨",
                     "confidence": "high", "change": "removed"}},
        {"thought": "끝", "action": "finish", "keys": [], "codes": []},
    ] + [{"thought": "끝", "action": "finish", "keys": [], "codes": []}] * 2)
    result = DocReviewAgent(llm).run(DocReviewInput(documents=[v1, v2]))
    assert _key(v2, "FS-08") in result.trace[1]["result"]["remaining"]        # 남은 항목으로 다시 알린다
    added = [f for f in result.findings if f.change == "added"]
    assert [(f.codes, f.source) for f in added] == [(["FS-08"], "system")]   # 에이전트가 끝까지 안 남기면 시스템 후보


_CTR_V1 = [("제2조", "계약 기간", "계약 기간은 2026-09-01부터 2026-11-30까지로 한다.")]
_CTR_V2 = [("제2조", "계약 기간", "계약 기간은 2026-09-01부터 2026-12-31까지로 한다."),
           ("제7조", "효력", "본 변경계약은 2026-10-15에 서명하고, 효력일은 2026-10-20으로 한다.")]


def test_new_effect_clause_cannot_be_closed_with_mark_checked_only():
    v1, v2 = _doc("CTR", 1, _CTR_V1), _doc("CTR", 2, _CTR_V2)
    k7 = _key(v2, "제7조")
    llm = FakeLlm([
        {"thought": "효력일 확인용으로 읽음 — 확인 처리", "action": "mark_checked", "keys": [k7], "codes": []},
        {"thought": "끝", "action": "finish", "keys": [], "codes": []},
    ] + [{"thought": "끝", "action": "finish", "keys": [], "codes": []}] * 2)
    result = DocReviewAgent(llm).run(DocReviewInput(as_of="2026-12-04", documents=[v1, v2]))
    assert result.trace[0]["result"]["must_record"] == [k7] and result.trace[0]["result"]["checked"] == 0
    assert [(f.type, f.change, f.codes, f.source) for f in result.findings if f.codes == ["제7조"]] == [("CHANGE", "added", ["제7조"], "system")]

    # 에이전트가 직접 기록하면 시스템 후보를 덧붙이지 않는다
    llm = FakeLlm([
        {"thought": "효력 조항 신설", "action": "record_finding", "keys": [], "codes": [],
         "finding": {"type": "CHANGE", "items": [k7], "title": "효력 조항 추가", "explanation": "효력일 2026-10-20 명시",
                     "confidence": "high", "change": "added"}},
        {"thought": "끝", "action": "finish", "keys": [], "codes": []},
    ] + [{"thought": "끝", "action": "finish", "keys": [], "codes": []}] * 2)
    result = DocReviewAgent(llm).run(DocReviewInput(as_of="2026-12-04", documents=[v1, v2]))
    assert [(f.change, f.source) for f in result.findings if f.codes == ["제7조"]] == [("added", "agent")]


def test_same_document_version_difference_is_recorded_as_change():
    v1, v2 = _doc("CTR", 1, _CTR_V1), _doc("CTR", 2, _CTR_V2)
    llm = FakeLlm([
        {"thought": "기간 다름", "action": "record_finding", "keys": [], "codes": [],
         "finding": {"type": "VALUE_MISMATCH", "items": [_key(v1, "제2조"), _key(v2, "제2조")], "title": "계약 기간 변경",
                     "explanation": "11-30 → 12-31", "confidence": "high"}},
        {"thought": "끝", "action": "finish", "keys": [], "codes": []},
    ] + [{"thought": "끝", "action": "finish", "keys": [], "codes": []}] * 2)
    result = DocReviewAgent(llm).run(DocReviewInput(documents=[v1, v2]))
    assert [(f.type, f.change) for f in result.findings if f.codes == ["제2조"]] == [("CHANGE", "modified")]


def test_code_reuse_removed_and_added_recorded_separately_with_both_keys():
    """에이전트가 삭제·추가를 각각 기록하며 두 항목 키를 모두 적어도, 두 번째가 중복으로 버려지지 않는다 (#148)."""
    _, inp = _case("V09")
    old = next(k for k in _keys(inp) if k.startswith("FSP-A-001-v1.0@v1") and k.endswith("#B1-00011"))
    new = next(k for k in _keys(inp) if k.startswith("FSP-A-001-v1.0@v2") and k.endswith("#ADD-A-F09"))
    rec = lambda change: {"thought": change, "action": "record_finding", "keys": [], "codes": [],
                          "finding": {"type": "CHANGE", "items": [old, new], "title": change, "explanation": change,
                                      "confidence": "high", "change": change}}
    llm = FakeLlm([rec("removed"), rec("added"), {"thought": "끝", "action": "finish", "keys": [], "codes": []}])
    result = DocReviewAgent(llm).run(inp)
    assert sorted((f.change, tuple(f.items)) for f in result.findings) == [("added", (new,)), ("removed", (old,))]

"""기준선 AI 추천 재료 API (/internal/v1/baseline-recommendations)."""
import pytest
from fastapi.testclient import TestClient

from app.api import internal_registration_routes as routes
from app.core.config import settings
from app.llm.fake import FakeLlm
from app.main import app

TOKEN = "test-token"
URL = "/internal/v1/baseline-recommendations"


def _cand(i, **kw):
    return {"documentVersionId": f"v-{i}", "title": f"문서 {i}", "subtype": "CONTRACT", "versionNo": 1,
            "inCurrent": False, "objectKey": f"k/{i}.pdf"} | kw


def _doc(i, **kw):
    return {"document_version_id": f"v-{i}", "same_project": "yes", "agreed": "agreed",
            "effective_date": "2026-12-11", "reason": "양사 서명 확인"} | kw


class _Objects:
    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def get(self, bucket, key):
        self.calls.append(key)
        if key in self.fail:
            raise OSError("down")
        return b"%PDF"


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr(settings, "backend_internal_token", TOKEN)
    objects = _Objects()
    monkeypatch.setattr(routes, "get_objects", lambda: objects)
    monkeypatch.setattr(routes, "first_page_text", lambda pdf, t: ("TripBranch 계약서 양사 서명", False))

    def use(*responses):
        llm = FakeLlm(list(responses))
        monkeypatch.setattr(routes, "get_llm", lambda: llm)
        return llm
    return TestClient(app), objects, use


def _post(client, cands, **kw):
    body = {"projectName": "TripBranch", "customerName": "트립브랜치", "candidates": cands} | kw
    return client.post(URL, json=body, headers={"X-Internal-Token": TOKEN})


def test_token_required(setup):
    client, _, use = setup
    use()
    assert client.post(URL, json={"projectName": "p", "candidates": []}).status_code == 401


def test_empty_candidates_skip_the_model(setup):
    client, _, use = setup
    use()   # 응답을 하나도 준비하지 않았다 — 모델을 부르면 실패한다
    res = _post(client, [])
    assert res.status_code == 200
    assert res.json()["documents"] == []


def test_returns_one_assessment_per_candidate_in_request_order(setup):
    client, objects, use = setup
    use({"documents": [_doc(2, same_project="no", reason="표지의 프로젝트 이름이 달라요"), _doc(1)], "summary": "변경합의서 체결"})
    res = _post(client, [_cand(1), _cand(2)])
    assert res.status_code == 200
    body = res.json()
    assert [d["documentVersionId"] for d in body["documents"]] == ["v-1", "v-2"]
    assert body["documents"][1]["sameProject"] == "no"
    assert body["documents"][0]["textRead"] is True
    assert body["summary"] == "변경합의서 체결"
    assert sorted(objects.calls) == ["k/1.pdf", "k/2.pdf"]


def test_missing_model_answer_becomes_unclear_not_agreed(setup):
    client, _, use = setup
    use({"documents": [_doc(1)], "summary": "s"})
    body = _post(client, [_cand(1), _cand(2)]).json()
    second = body["documents"][1]
    assert (second["sameProject"], second["agreed"]) == ("unclear", "unclear")


def test_one_unreadable_cover_does_not_stop_the_rest(setup, monkeypatch):
    client, objects, use = setup
    objects.fail.add("k/2.pdf")
    use({"documents": [_doc(1), _doc(2, agreed="unclear")], "summary": "s"})
    body = _post(client, [_cand(1), _cand(2), _cand(3, mimeType="application/vnd.ms-excel", objectKey=None)]).json()
    assert [d["textRead"] for d in body["documents"]] == [True, False, False]


def test_invented_dates_are_dropped(setup):
    client, _, use = setup
    use({"documents": [_doc(1, effective_date="12월 11일"), _doc(2, effective_date="2026-1-1")], "summary": "s"})
    body = _post(client, [_cand(1), _cand(2)]).json()
    assert [d["effectiveDate"] for d in body["documents"]] == [None, None]


def test_model_failure_is_502(setup):
    client, _, use = setup
    use({"documents": "not a list", "summary": 1})
    assert _post(client, [_cand(1)]).status_code == 502


def test_skipped_documents_are_asked_once_more(setup):
    client, _, use = setup
    use({"documents": [_doc(1)], "summary": "s"}, {"documents": [_doc(2, same_project="no", reason="HEAPY 문서")], "summary": "s2"})
    body = _post(client, [_cand(1), _cand(2)]).json()
    assert body["documents"][1]["sameProject"] == "no"
    assert body["summary"] == "s"


def test_cover_project_name_is_passed_through(setup):
    client, _, use = setup
    use({"documents": [_doc(1, same_project="no", cover_project=" HEAPY ")], "summary": "s"})
    assert _post(client, [_cand(1)]).json()["documents"][0]["coverProject"] == "HEAPY"


def test_many_documents_are_split_into_batches(setup):
    client, _, use = setup
    use({"documents": [_doc(i) for i in range(10)], "summary": "앞 묶음"}, {"documents": [_doc(i) for i in range(10, 12)], "summary": "뒤 묶음"})
    body = _post(client, [_cand(i) for i in range(12)]).json()
    assert [d["sameProject"] for d in body["documents"]] == ["yes"] * 12
    assert body["summary"] == ""

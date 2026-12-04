from types import SimpleNamespace

import httpx
import pytest

from app.integrations.work_activity.backend_jira import BackendJiraSource, build_backend_jira_source
from app.integrations.work_activity.base import WorkActivityError, WorkActivityTools
from app.integrations.work_activity.factory import build_work_activity_source


def _transport(handler):
    return httpx.MockTransport(handler)


def test_backend_jira_source_queries_and_enforces_scope():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.headers.get("X-Internal-Token"), request.headers.get("X-Actor-Member-Id")))
        if request.url.path.endswith("/scope"):
            return httpx.Response(200, json={"connected": True, "jira_projects": ["WEAVE"], "site_url": "https://weave.atlassian.net"})
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json=[{
                "key": "WEAVE-15",
                "title": "Jira 연동",
                "issue_type": "Story",
                "status": "In Progress",
                "status_category": "in_progress",
                "labels": [],
                "components": ["Backend"],
                "url": "https://weave.atlassian.net/browse/WEAVE-15",
            }])
        if request.url.path.endswith("/issues/WEAVE-15"):
            return httpx.Response(200, json={
                "key": "WEAVE-15",
                "title": "Jira 연동",
                "status": "In Progress",
                "status_category": "in_progress",
                "description": "상세 설명",
            })
        if request.url.path.endswith("/epics/WEAVE-10/progress"):
            return httpx.Response(200, json={
                "epic_key": "WEAVE-10",
                "title": "외부 연동 에픽",
                "children_by_status": {"in_progress": 2},
                "child_keys": ["WEAVE-15"],
            })
        if request.url.path.endswith("/catalog"):
            return httpx.Response(200, json={"components": ["Backend"], "epics": []})
        return httpx.Response(404)

    transport = _transport(handler)
    source = build_backend_jira_source(
        base_url="http://backend:8080",
        service_token="tok-1",
        actor_member_id="member-1",
        project_id="proj-1",
        transport=transport,
    )
    assert isinstance(source, BackendJiraSource)
    assert source.jira_projects == ("WEAVE",)

    # 직접 Transport 주입해 메서드 테스트
    source._http = httpx.Client(
        base_url="http://backend:8080",
        transport=transport,
        headers={"X-Internal-Token": "tok-1", "X-Actor-Member-Id": "member-1"},
    )
    tools = WorkActivityTools(source)
    found = tools.search_jira_issues("Jira")
    assert len(found) == 1
    assert found[0].key == "WEAVE-15"

    issue = tools.get_jira_issue("WEAVE-15")
    assert issue.description == "상세 설명"

    epic = tools.get_epic_progress("WEAVE-10")
    assert epic.children_by_status == {"in_progress": 2}

    catalog = tools.list_project_components()
    assert catalog.components == ["Backend"]

    # 허용되지 않은 다른 Jira 프로젝트 키 차단
    with pytest.raises(WorkActivityError) as exc_info:
        tools.get_jira_issue("OTHER-99")
    assert exc_info.value.code == "not_allowed"

    assert all(c[2] == "tok-1" and c[3] == "member-1" for c in calls)


def test_backend_jira_unconnected_returns_none():
    transport = _transport(lambda req: httpx.Response(200, json={
        "connected": False,
        "jira_projects": [],
        "reason": "프로젝트에 연결된 Jira가 없습니다.",
    }))
    source = build_backend_jira_source(
        base_url="http://backend:8080",
        service_token="tok-1",
        actor_member_id="member-1",
        project_id="proj-1",
        transport=transport,
    )
    assert source is None


def test_backend_jira_expired_raises_unavailable():
    transport = _transport(lambda req: httpx.Response(200, json={
        "connected": False,
        "jira_projects": [],
        "reason": "Jira 인증이 만료되었습니다. 다시 연결해 주세요.",
    }))
    with pytest.raises(WorkActivityError) as exc_info:
        build_backend_jira_source(
            base_url="http://backend:8080",
            service_token="tok-1",
            actor_member_id="member-1",
            project_id="proj-1",
            transport=transport,
        )
    assert exc_info.value.code == "unavailable"


def test_factory_separates_backend_and_direct_jira(monkeypatch):
    called = {}

    def fake_build_backend(**kw):
        called.update(kw)
        return None

    monkeypatch.setattr("app.integrations.work_activity.backend_jira.build_backend_jira_source", fake_build_backend)
    cfg = SimpleNamespace(
        work_activity_source="backend",
        work_activity_fixture="",
        change_base_url="http://change:8085",
        backend_internal_token="secret",
        jira_timeout_sec=5.0,
        jira_direct_enabled=False,
        jira_allowed_weave_project_ids="",
    )
    assert build_work_activity_source(cfg, project_id="proj-a", actor_member_id="actor-a") is None
    assert called["project_id"] == "proj-a"
    assert called["actor_member_id"] == "actor-a"

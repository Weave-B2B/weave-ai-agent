"""Backend 내부 API를 통한 Jira 조회 어댑터.

운영 환경에서 AI 서버가 사용자 OAuth 토큰을 직접 다루지 않고,
change-service의 `/internal/v1/integrations/jira/projects/{project_id}/...`를 호출한다.
"""
import logging

import httpx

from app.integrations.work_activity.base import (
    EpicProgress, ProjectCatalog, WorkActivityError, WorkActivitySource, project_of,
)
from app.integrations.work_activity.models import (
    JiraChangelogEntry, JiraIssue, JiraRelatedIssues, JiraWorklog,
)

logger = logging.getLogger(__name__)


class BackendJiraSource(WorkActivitySource):
    """Backend 대리 조회 어댑터 (WorkActivitySource 구현)."""

    def __init__(self, *, base_url: str, service_token: str, actor_member_id: str, project_id: str,
                 jira_projects, timeout: float = 10.0, transport: httpx.BaseTransport | None = None):
        if not base_url or not service_token or not actor_member_id or not project_id:
            raise WorkActivityError("unavailable", "Backend Jira 조회 설정이 부족합니다.")
        self.jira_projects = tuple(sorted({p.strip() for p in jira_projects if p and p.strip()}))
        if not self.jira_projects:
            raise WorkActivityError("unavailable", "허용된 Jira 프로젝트가 없습니다.")
        self._project_id = project_id
        self._prefix = f"/internal/v1/integrations/jira/projects/{project_id}"
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/json",
                "X-Internal-Token": service_token,
                "X-Actor-Member-Id": actor_member_id,
            },
        )

    def _request(self, method: str, path: str, **kw):
        try:
            response = self._http.request(method, f"{self._prefix}{path}", **kw)
        except httpx.HTTPError as exc:
            raise WorkActivityError("unavailable", "Backend Jira 조회 API에 연결하지 못했습니다.") from exc
        if response.status_code == 401:
            raise WorkActivityError("unavailable", "Jira 인증이 만료되었습니다. 설정에서 다시 연결해 주세요.")
        if response.status_code == 403:
            raise WorkActivityError("not_allowed", "해당 Jira 프로젝트에 접근할 권한이 없습니다.")
        if response.status_code == 404:
            raise WorkActivityError("not_found", "Jira에서 대상을 찾지 못했습니다.")
        if response.status_code >= 400:
            raise WorkActivityError("unavailable", f"Backend Jira 조회 실패({response.status_code}).")
        return response.json()

    def _allowed(self, key: str) -> str:
        if project_of(key) not in self.jira_projects:
            raise WorkActivityError("not_allowed", f"{key}는 조회를 허용한 Jira 프로젝트가 아닙니다.")
        return key

    def search_jira_issues(self, query: str, *, status_category=None, updated_since=None, limit: int = 10):
        payload = {"query": query, "status_category": status_category, "updated_since": updated_since, "limit": limit}
        rows = self._request("POST", "/search", json=payload)
        return [JiraIssue.model_validate(item) for item in (rows or [])]

    def get_jira_issue(self, key: str) -> JiraIssue:
        self._allowed(key)
        data = self._request("GET", f"/issues/{key}")
        return JiraIssue.model_validate(data)

    def get_epic_progress(self, epic_key: str) -> EpicProgress:
        self._allowed(epic_key)
        data = self._request("GET", f"/epics/{epic_key}/progress")
        return EpicProgress.model_validate(data)

    def list_project_components(self) -> ProjectCatalog:
        data = self._request("GET", "/catalog")
        return ProjectCatalog.model_validate(data)

    def get_jira_worklogs(self, key: str) -> list[JiraWorklog]:
        self._allowed(key)
        rows = self._request("GET", f"/issues/{key}/worklogs")
        return [JiraWorklog.model_validate(item) for item in (rows or [])]

    def get_jira_changelog(self, key: str) -> list[JiraChangelogEntry]:
        self._allowed(key)
        rows = self._request("GET", f"/issues/{key}/changelog")
        return [JiraChangelogEntry.model_validate(item) for item in (rows or [])]

    def get_related_issues(self, key: str) -> JiraRelatedIssues:
        self._allowed(key)
        data = self._request("GET", f"/issues/{key}/related")
        return JiraRelatedIssues.model_validate(data)

    def list_jira_issues(self, *, assignee=None, status_category=None, epic_key=None, component=None,
                         issue_type=None, updated_since=None, created_since=None, limit: int = 10) -> list[JiraIssue]:
        payload = {
            "assignee": assignee,
            "status_category": status_category,
            "epic_key": epic_key,
            "component": component,
            "issue_type": issue_type,
            "updated_since": updated_since,
            "created_since": created_since,
            "limit": limit,
        }
        rows = self._request("POST", "/issues/filter", json=payload)
        return [JiraIssue.model_validate(item) for item in (rows or [])]


def build_backend_jira_source(*, base_url: str, service_token: str, actor_member_id: str | None,
                              project_id: str | None, timeout: float = 10.0,
                              transport: httpx.BaseTransport | None = None) -> BackendJiraSource | None:
    """Backend scope API로 연결 여부와 허용 프로젝트를 확인한 뒤 어댑터를 만든다."""
    if not base_url or not service_token or not actor_member_id or not project_id:
        return None
    try:
        with httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/json",
                "X-Internal-Token": service_token,
                "X-Actor-Member-Id": actor_member_id,
            },
        ) as client:
            resp = client.get(f"/internal/v1/integrations/jira/projects/{project_id}/scope")
    except httpx.HTTPError as exc:
        raise WorkActivityError("unavailable", "Jira 연동 상태를 확인하지 못했습니다.") from exc

    if resp.status_code in (401, 403):
        raise WorkActivityError("unavailable", "Jira 연동 상태 조회 권한이 없습니다.")
    if resp.status_code == 404:
        return None
    if resp.status_code >= 400:
        raise WorkActivityError("unavailable", f"Jira 연동 상태 확인 실패({resp.status_code}).")

    scope = resp.json()
    if not scope.get("connected"):
        reason = scope.get("reason") or ""
        if "만료" in reason:
            raise WorkActivityError("unavailable", reason)
        return None

    jira_projects = scope.get("jira_projects") or []
    if not jira_projects:
        return None

    return BackendJiraSource(
        base_url=base_url,
        service_token=service_token,
        actor_member_id=actor_member_id,
        project_id=project_id,
        jira_projects=jira_projects,
        timeout=timeout,
        transport=transport,
    )

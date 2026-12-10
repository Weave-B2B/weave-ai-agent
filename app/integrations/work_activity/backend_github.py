"""Backend 내부 API를 통한 GitHub 조회 어댑터.

운영 환경에서 AI 서버가 GitHub 토큰을 직접 다루지 않고,
change-service의 `/internal/v1/integrations/github/projects/{project_id}/...`를 호출한다.
"""
import logging

import httpx

from app.integrations.work_activity.base import (
    EpicProgress, ProjectCatalog, WorkActivityError, WorkActivitySource,
)
from app.integrations.work_activity.models import (
    ChangedFile, Commit, GithubRepository, JiraIssue, PullRequest, PullRequestReview,
    WorkActivityQueryMeta, extract_issue_keys,
)

logger = logging.getLogger(__name__)


class BackendGithubSource(WorkActivitySource):
    """Backend 대리 조회 어댑터 (GitHub 전용 WorkActivitySource 구현)."""

    def __init__(self, *, base_url: str, service_token: str, actor_member_id: str, project_id: str,
                 github_repos, timeout: float = 10.0, transport: httpx.BaseTransport | None = None):
        if not base_url or not service_token or not actor_member_id or not project_id:
            raise WorkActivityError("unavailable", "Backend GitHub 조회 설정이 부족합니다.")
        self._repo_refs: list[GithubRepository] = []
        repo_names: list[str] = []
        for r in github_repos or ():
            if isinstance(r, GithubRepository):
                self._repo_refs.append(r)
                repo_names.append(r.full_name)
            elif isinstance(r, dict) and r.get("fullName"):
                repo_obj = GithubRepository(
                    repository_id=r.get("repositoryId"),
                    owner=r.get("owner", ""),
                    name=r.get("name", ""),
                    full_name=r["fullName"],
                    default_branch=r.get("defaultBranch"),
                    url=r.get("url"),
                    is_private=bool(r.get("isPrivate", False)),
                )
                self._repo_refs.append(repo_obj)
                repo_names.append(repo_obj.full_name)
            elif isinstance(r, str) and r.strip():
                repo_names.append(r.strip())
        self.github_repos = tuple(sorted(set(repo_names)))
        if not self.github_repos:
            raise WorkActivityError("unavailable", "허용된 GitHub 저장소가 없습니다.")
        self._project_id = project_id
        self._prefix = f"/internal/v1/integrations/github/projects/{project_id}"
        self._last_meta: WorkActivityQueryMeta | None = None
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
            raise WorkActivityError("unavailable", "Backend GitHub 조회 API에 연결하지 못했습니다.") from exc
        if response.status_code == 401:
            raise WorkActivityError("unavailable", "GitHub 인증이 만료되었습니다. 설정에서 다시 연결해 주세요.")
        if response.status_code == 403:
            raise WorkActivityError("not_allowed", "해당 GitHub 저장소에 접근할 권한이 없습니다.")
        if response.status_code == 404:
            raise WorkActivityError("not_found", "GitHub에서 대상을 찾지 못했습니다.")
        if response.status_code == 400:
            raise WorkActivityError("invalid", "GitHub 조회 인자가 올바르지 않습니다.")
        if response.status_code >= 400:
            raise WorkActivityError("unavailable", f"Backend GitHub 조회 실패({response.status_code}).")
        return response.json()

    # Jira 추상 메서드는 GitHub 단독 실행 시 unavailable 처리
    def search_jira_issues(self, query: str, *, status_category=None, updated_since=None, limit: int = 10) -> list[JiraIssue]:
        raise WorkActivityError("unavailable", "Jira 조회가 연결되지 않았습니다.")

    def get_jira_issue(self, key: str) -> JiraIssue:
        raise WorkActivityError("unavailable", "Jira 조회가 연결되지 않았습니다.")

    def get_epic_progress(self, epic_key: str) -> EpicProgress:
        raise WorkActivityError("unavailable", "Jira 조회가 연결되지 않았습니다.")

    def list_project_components(self) -> ProjectCatalog:
        raise WorkActivityError("unavailable", "Jira 조회가 연결되지 않았습니다.")

    # ---- GitHub ----
    def last_query_meta(self) -> WorkActivityQueryMeta | None:
        return self._last_meta

    def list_github_repositories(self) -> list[GithubRepository]:
        rows = self._request("GET", "/repositories")
        return [
            GithubRepository(
                repository_id=r.get("repositoryId"),
                owner=r.get("owner", ""),
                name=r.get("name", ""),
                full_name=r.get("fullName", ""),
                default_branch=r.get("defaultBranch"),
                url=r.get("url"),
                is_private=bool(r.get("isPrivate", False)),
            )
            for r in (rows or [])
            if r.get("fullName")
        ]

    def search_pull_requests(self, query: str = "", *, issue_key: str | None = None,
                             state: str | None = None, author: str | None = None,
                             repo: str | None = None, repository_id: int | None = None,
                             page: int = 1, per_page: int = 20, **kw) -> list[PullRequest]:
        payload = {
            "repositoryId": repository_id,
            "repo": repo,
            "query": query or None,
            "issueKey": issue_key,
            "author": author,
            "state": state,
            "page": page,
            "perPage": per_page,
        }
        data = self._request("POST", "/pulls/search", json=payload) or {}
        self._last_meta = WorkActivityQueryMeta(
            scope=data.get("searchedRepos") or list(self.github_repos),
            total_count=data.get("totalCount"),
            returned_count=int(data.get("returnedCount") or 0),
            has_next_page=bool(data.get("hasNextPage", False)),
            truncated=bool(data.get("truncated", False)),
            incomplete=bool(data.get("incompleteResults", False)),
            fetched_at=data.get("fetchedAt"),
        )
        return [self._to_pr(item) for item in (data.get("items") or [])]

    def get_pull_request(self, repo: str | None, pull_number: int,
                         *, repository_id: int | None = None) -> PullRequest:
        params = {}
        if repository_id is not None:
            params["repositoryId"] = repository_id
        if repo:
            params["repo"] = repo
        data = self._request("GET", f"/pulls/{int(pull_number)}", params=params)
        return self._to_pr(data)

    def list_pr_commits(self, repo: str | None, pull_number: int,
                        *, repository_id: int | None = None, page: int = 1, per_page: int = 20) -> list[Commit]:
        params = {"page": page, "perPage": per_page}
        if repository_id is not None:
            params["repositoryId"] = repository_id
        if repo:
            params["repo"] = repo
        data = self._request("GET", f"/pulls/{int(pull_number)}/commits", params=params) or {}
        self._last_meta = WorkActivityQueryMeta(
            scope=[data.get("repo")] if data.get("repo") else [],
            returned_count=int(data.get("returnedCount") or 0),
            has_next_page=bool(data.get("hasNextPage", False)),
            truncated=bool(data.get("truncated", False)),
            fetched_at=data.get("fetchedAt"),
        )
        return [self._to_commit(item) for item in (data.get("items") or [])]

    def list_pr_files(self, repo: str | None, pull_number: int,
                      *, repository_id: int | None = None, page: int = 1, per_page: int = 50) -> list[ChangedFile]:
        params = {"page": page, "perPage": per_page}
        if repository_id is not None:
            params["repositoryId"] = repository_id
        if repo:
            params["repo"] = repo
        data = self._request("GET", f"/pulls/{int(pull_number)}/files", params=params) or {}
        self._last_meta = WorkActivityQueryMeta(
            scope=[data.get("repo")] if data.get("repo") else [],
            returned_count=int(data.get("returnedCount") or 0),
            has_next_page=bool(data.get("hasNextPage", False)),
            fetched_at=data.get("fetchedAt"),
        )
        return [
            ChangedFile(
                file_path=item.get("filePath", ""),
                previous_file_path=item.get("previousFilePath"),
                change_type=item.get("changeType", "modified"),
                additions=int(item.get("additions") or 0),
                deletions=int(item.get("deletions") or 0),
            )
            for item in (data.get("items") or [])
            if item.get("filePath")
        ]

    def list_pr_reviews(self, repo: str | None, pull_number: int,
                        *, repository_id: int | None = None, page: int = 1, per_page: int = 20) -> list[PullRequestReview]:
        params = {"page": page, "perPage": per_page}
        if repository_id is not None:
            params["repositoryId"] = repository_id
        if repo:
            params["repo"] = repo
        data = self._request("GET", f"/pulls/{int(pull_number)}/reviews", params=params) or {}
        self._last_meta = WorkActivityQueryMeta(
            scope=[data.get("repo")] if data.get("repo") else [],
            returned_count=int(data.get("returnedCount") or 0),
            has_next_page=bool(data.get("hasNextPage", False)),
            fetched_at=data.get("fetchedAt"),
        )
        return [
            PullRequestReview(
                review_id=item.get("reviewId"),
                reviewer=item.get("reviewer"),
                submitted_at=item.get("submittedAt"),
                review_state=item.get("reviewState", ""),
                pr_reference=item.get("prReference"),
            )
            for item in (data.get("items") or [])
        ]

    def list_repository_commits(self, repo: str | None = None, *, repository_id: int | None = None,
                                branch: str | None = None, author: str | None = None,
                                since: str | None = None, until: str | None = None,
                                page: int = 1, per_page: int = 20) -> list[Commit]:
        payload = {
            "repositoryId": repository_id,
            "repo": repo,
            "branch": branch,
            "author": author,
            "since": since,
            "until": until,
            "page": page,
            "perPage": per_page,
        }
        data = self._request("POST", "/commits/list", json=payload) or {}
        self._last_meta = WorkActivityQueryMeta(
            scope=[data.get("repo")] if data.get("repo") else [],
            returned_count=int(data.get("returnedCount") or 0),
            has_next_page=bool(data.get("hasNextPage", False)),
            truncated=bool(data.get("truncated", False)),
            fetched_at=data.get("fetchedAt"),
        )
        return [self._to_commit(item) for item in (data.get("items") or [])]

    def get_commit(self, repo: str | None, sha: str, *, repository_id: int | None = None) -> Commit:
        params = {}
        if repository_id is not None:
            params["repositoryId"] = repository_id
        if repo:
            params["repo"] = repo
        data = self._request("GET", f"/commits/{sha}", params=params)
        return self._to_commit(data)

    @staticmethod
    def _to_pr(item: dict) -> PullRequest:
        title = item.get("title") or ""
        body = item.get("body")
        head_branch = item.get("headBranch")
        return PullRequest(
            repository_id=item.get("repositoryId"),
            repo=item.get("repo", ""),
            number=int(item.get("number") or 0),
            title=title,
            body=body,
            author=item.get("author"),
            state=item.get("state") or "open",
            is_draft=bool(item.get("isDraft", False)),
            created_at=item.get("createdAt"),
            updated_at=item.get("updatedAt"),
            closed_at=item.get("closedAt"),
            merged_at=item.get("mergedAt"),
            head_branch=head_branch,
            base_branch=item.get("baseBranch"),
            labels=list(item.get("labels") or []),
            issue_keys=extract_issue_keys(title, head_branch, body),
            changed_file_count=item.get("changedFileCount"),
            additions=item.get("additions"),
            deletions=item.get("deletions"),
            url=item.get("url"),
        )

    @staticmethod
    def _to_commit(item: dict) -> Commit:
        msg = item.get("message") or ""
        return Commit(
            repository_id=item.get("repositoryId"),
            repo=item.get("repo", ""),
            sha=item.get("sha", ""),
            message=msg,
            author=item.get("author"),
            author_login=item.get("authorLogin"),
            authored_at=item.get("authoredAt"),
            committer=item.get("committer"),
            committed_at=item.get("committedAt"),
            issue_keys=extract_issue_keys(msg),
            url=item.get("url"),
        )


def build_backend_github_source(*, base_url: str, service_token: str, actor_member_id: str | None,
                                project_id: str | None, timeout: float = 10.0,
                                transport: httpx.BaseTransport | None = None) -> BackendGithubSource | None:
    """실행 주체·프로젝트의 GitHub 연결/저장소 매핑 범위를 확인한 뒤 어댑터를 만든다. 미연결이면 None."""
    if not base_url or not service_token or not actor_member_id or not project_id:
        return None
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            resp = client.get(
                f"{base_url.rstrip('/')}/internal/v1/integrations/github/projects/{project_id}/scope",
                headers={
                    "Accept": "application/json",
                    "X-Internal-Token": service_token,
                    "X-Actor-Member-Id": actor_member_id,
                },
            )
    except httpx.HTTPError as exc:
        raise WorkActivityError("unavailable", "Backend GitHub 범위 조회에 연결하지 못했습니다.") from exc
    if resp.status_code in (401, 403):
        return None
    if resp.status_code >= 400:
        raise WorkActivityError("unavailable", f"Backend GitHub 범위 조회 실패({resp.status_code}).")
    scope = resp.json()
    if not scope.get("connected") or not scope.get("repositories"):
        return None
    return BackendGithubSource(
        base_url=base_url,
        service_token=service_token,
        actor_member_id=actor_member_id,
        project_id=project_id,
        github_repos=scope["repositories"],
        timeout=timeout,
        transport=transport,
    )

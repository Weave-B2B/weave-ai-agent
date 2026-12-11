"""Jira와 GitHub 어댑터를 독립적으로 합성하는 CompositeWorkActivitySource."""
from app.integrations.work_activity.base import (
    EpicProgress, ProjectCatalog, WorkActivityError, WorkActivitySource,
)
from app.integrations.work_activity.models import (
    ChangedFile, Commit, GithubRepository, JiraChangelogEntry, JiraIssue,
    JiraRelatedIssues, JiraWorklog, PullRequest, PullRequestReview, WorkActivityQueryMeta,
)


class CompositeWorkActivitySource(WorkActivitySource):
    """Jira와 GitHub 중 연결된 어댑터로 요청을 라우팅한다. 한쪽이 없어도 다른 쪽은 정상 동작한다."""

    def __init__(self, *, jira_source: WorkActivitySource | None = None,
                 github_source: WorkActivitySource | None = None):
        self.jira = jira_source
        self.github = github_source
        self.jira_projects = tuple(jira_source.jira_projects) if jira_source else ()
        self.github_repos = tuple(github_source.github_repos) if github_source else ()
        self._last_meta_source: WorkActivitySource | None = None

    def _require_jira(self) -> WorkActivitySource:
        if self.jira is None:
            raise WorkActivityError("unavailable", "Jira 조회가 연결되지 않았습니다.")
        self._last_meta_source = self.jira
        return self.jira

    def _require_github(self) -> WorkActivitySource:
        if self.github is None:
            raise WorkActivityError("unavailable", "GitHub 조회가 연결되지 않았습니다.")
        self._last_meta_source = self.github
        return self.github

    def last_query_meta(self) -> WorkActivityQueryMeta | None:
        return self._last_meta_source.last_query_meta() if self._last_meta_source else None

    # ---- Jira ----
    def search_jira_issues(self, query: str, *, status_category=None, updated_since=None, limit: int = 10) -> list[JiraIssue]:
        return self._require_jira().search_jira_issues(
            query, status_category=status_category, updated_since=updated_since, limit=limit)

    def get_jira_issue(self, key: str) -> JiraIssue:
        return self._require_jira().get_jira_issue(key)

    def get_epic_progress(self, epic_key: str) -> EpicProgress:
        return self._require_jira().get_epic_progress(epic_key)

    def list_project_components(self) -> ProjectCatalog:
        return self._require_jira().list_project_components()

    def get_jira_worklogs(self, key: str) -> list[JiraWorklog]:
        return self._require_jira().get_jira_worklogs(key)

    def get_jira_changelog(self, key: str) -> list[JiraChangelogEntry]:
        return self._require_jira().get_jira_changelog(key)

    def get_related_issues(self, key: str) -> JiraRelatedIssues:
        return self._require_jira().get_related_issues(key)

    def list_jira_issues(self, **kw) -> list[JiraIssue]:
        return self._require_jira().list_jira_issues(**kw)

    # ---- GitHub ----
    def list_github_repositories(self) -> list[GithubRepository]:
        return self._require_github().list_github_repositories()

    def search_pull_requests(self, query: str = "", **kw) -> list[PullRequest]:
        return self._require_github().search_pull_requests(query, **kw)

    def get_pull_request(self, repo: str | None, pull_number: int, *, repository_id: int | None = None) -> PullRequest:
        return self._require_github().get_pull_request(repo, pull_number, repository_id=repository_id)

    def list_pr_commits(self, repo: str | None, pull_number: int, **kw) -> list[Commit]:
        return self._require_github().list_pr_commits(repo, pull_number, **kw)

    def list_pr_files(self, repo: str | None, pull_number: int, **kw) -> list[ChangedFile]:
        return self._require_github().list_pr_files(repo, pull_number, **kw)

    def list_pr_reviews(self, repo: str | None, pull_number: int, **kw) -> list[PullRequestReview]:
        return self._require_github().list_pr_reviews(repo, pull_number, **kw)

    def list_repository_commits(self, repo: str | None = None, **kw) -> list[Commit]:
        return self._require_github().list_repository_commits(repo, **kw)

    def get_commit(self, repo: str | None, sha: str, *, repository_id: int | None = None) -> Commit:
        return self._require_github().get_commit(repo, sha, repository_id=repository_id)

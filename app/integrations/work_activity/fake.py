"""합성 진행 자료 어댑터 (WORK_ACTIVITY_SOURCE=fake). 외부 호출 없이 fixture JSON으로 조회한다.

fixture는 실제 Jira·GitHub 자료가 아니다. 개발 화면과 테스트에서 조사 단계·Clarifier 흐름을 확인하는 데 쓴다.
"""
import json
from pathlib import Path

from app.integrations.work_activity.base import (
    EpicProgress, ProjectCatalog, WorkActivityError, WorkActivitySource, project_of,
)
from app.integrations.work_activity.models import (
    ChangedFile, Commit, GithubRepository, JiraChangelogEntry, JiraIssue,
    JiraRelatedIssues, JiraWorklog, PullRequest, PullRequestReview, RelatedIssueLink,
)

DEFAULT_FIXTURE = Path(__file__).resolve().parents[3] / "data" / "work_activity" / "tripbranch-synthetic.json"


def _tokens(query: str) -> list[str]:
    return [t.casefold() for t in query.split() if len(t) >= 2]


def _matches(query: str, *texts) -> bool:
    haystack = " ".join(str(t or "") for t in texts).casefold()
    return any(token in haystack for token in _tokens(query))


class FakeWorkActivitySource(WorkActivitySource):
    def __init__(self, fixture: Path | str | dict = DEFAULT_FIXTURE):
        data = fixture if isinstance(fixture, dict) else json.loads(Path(fixture).read_text(encoding="utf-8"))
        self.jira_projects = tuple(data.get("jira_projects", []))
        self.github_repos = tuple(data.get("github_repos", []))
        self.components = list(data.get("components", []))
        self.issues = {i["key"]: JiraIssue.model_validate(i) for i in data.get("issues", [])}
        self.pull_requests = [PullRequest.model_validate(p) for p in data.get("pull_requests", [])]
        self.commits = [Commit.model_validate(c) for c in data.get("commits", [])]
        self.worklogs = [JiraWorklog.model_validate(w) for w in data.get("worklogs", [])]
        self.changelogs = [JiraChangelogEntry.model_validate(c) for c in data.get("changelogs", [])]
        self.reviews = [PullRequestReview.model_validate(r) for r in data.get("reviews", [])]
        self.pr_files = {
            k: [ChangedFile.model_validate(f) for f in v]
            for k, v in (data.get("pr_files") or {}).items()
        }
        self.repositories = [
            GithubRepository.model_validate(r) for r in data.get("repositories", [])
        ] or [
            GithubRepository(
                owner=r.split("/", 1)[0],
                name=r.split("/", 1)[1],
                full_name=r,
                default_branch="main",
                url=f"https://github.com/{r}",
            )
            for r in self.github_repos if "/" in r
        ]

    @staticmethod
    def _summary(issue: JiraIssue) -> JiraIssue:
        """검색 결과는 요약 필드만 (상세는 get_jira_issue로)."""
        return issue.model_copy(update={"description": None, "subtasks_by_status": {}, "linked_keys": [], "sprint": None,
                                        "sprint_state": None, "original_estimate_hours": None,
                                        "remaining_estimate_hours": None, "time_spent_hours": None, "recent_comments": []})

    def search_jira_issues(self, query, *, status_category=None, updated_since=None, limit=10):
        def search(*fields):
            return [i for i in self.issues.values()
                    if _matches(query, *(f(i) for f in fields))
                    and (status_category is None or i.status_category == status_category)
                    and (updated_since is None or (i.updated_at or "") >= updated_since)]
        # Jira Cloud 어댑터와 같이 제목 먼저, 없으면 설명·컴포넌트·라벨까지
        found = search(lambda i: i.title) or search(lambda i: i.title, lambda i: i.description,
                                                    lambda i: " ".join(i.components), lambda i: " ".join(i.labels))
        found.sort(key=lambda i: i.updated_at or "", reverse=True)
        return [self._summary(i) for i in found[:limit]]

    def get_jira_issue(self, key):
        if project_of(key) not in self.jira_projects:
            raise WorkActivityError("not_allowed", f"{key}는 조회를 허용한 Jira 프로젝트가 아닙니다.")
        if key not in self.issues:
            raise WorkActivityError("not_found", f"{key} 이슈가 없습니다.")
        issue = self.issues[key]
        children = [i for i in self.issues.values() if i.parent_key == key]
        by_status = {}
        for child in children:
            by_status[child.status_category] = by_status.get(child.status_category, 0) + 1
        return issue.model_copy(update={"subtasks_by_status": by_status or issue.subtasks_by_status})

    def get_epic_progress(self, epic_key):
        epic = self.get_jira_issue(epic_key)
        children = [i for i in self.issues.values() if i.parent_key == epic_key]
        by_status = {}
        for child in children:
            by_status[child.status_category] = by_status.get(child.status_category, 0) + 1
        remaining = [c.remaining_estimate_hours for c in children if c.remaining_estimate_hours is not None]
        return EpicProgress(epic_key=epic_key, title=epic.title, children_by_status=by_status,
                            remaining_estimate_hours=sum(remaining) if remaining else None,
                            child_keys=sorted(c.key for c in children))

    def list_project_components(self):
        epics = [self._summary(i) for i in self.issues.values() if (i.issue_type or "").casefold() == "epic"]
        return ProjectCatalog(components=self.components, epics=epics)

    def get_jira_worklogs(self, key: str) -> list[JiraWorklog]:
        if project_of(key) not in self.jira_projects:
            raise WorkActivityError("not_allowed", f"{key}는 조회를 허용한 Jira 프로젝트가 아닙니다.")
        return [w for w in self.worklogs if w.issue_key == key]

    def get_jira_changelog(self, key: str) -> list[JiraChangelogEntry]:
        if project_of(key) not in self.jira_projects:
            raise WorkActivityError("not_allowed", f"{key}는 조회를 허용한 Jira 프로젝트가 아닙니다.")
        return [c for c in self.changelogs if c.issue_key == key]

    def get_related_issues(self, key: str) -> JiraRelatedIssues:
        issue = self.get_jira_issue(key)
        parent = self._summary(self.issues[issue.parent_key]) if issue.parent_key and issue.parent_key in self.issues else None
        subtasks = [self._summary(i) for i in self.issues.values() if i.parent_key == key]
        links = [RelatedIssueLink(relation_type="relates to", issue=self._summary(self.issues[lk]))
                 for lk in issue.linked_keys if lk in self.issues]
        return JiraRelatedIssues(source_issue_key=key, parent=parent, subtasks=subtasks, links=links)

    def list_jira_issues(self, *, assignee=None, status_category=None, epic_key=None, component=None,
                         issue_type=None, updated_since=None, created_since=None, limit: int = 10) -> list[JiraIssue]:
        out = []
        for i in self.issues.values():
            if assignee and assignee.casefold() not in (i.assignee or "").casefold():
                continue
            if status_category and i.status_category != status_category:
                continue
            if epic_key and i.parent_key != epic_key:
                continue
            if component and not any(component.casefold() == c.casefold() for c in i.components):
                continue
            if issue_type and (i.issue_type or "").casefold() != issue_type.casefold():
                continue
            if updated_since and (i.updated_at or "") < updated_since:
                continue
            if created_since and (i.updated_at or "") < created_since:
                continue
            out.append(self._summary(i))
        out.sort(key=lambda i: i.updated_at or "", reverse=True)
        return out[:limit]

    # ---- GitHub ----
    def list_github_repositories(self) -> list[GithubRepository]:
        return list(self.repositories)

    def search_pull_requests(self, query: str = "", *, issue_key: str | None = None,
                             state: str | None = None, author: str | None = None,
                             repo: str | None = None, repository_id: int | None = None,
                             page: int = 1, per_page: int = 20, **kw) -> list[PullRequest]:
        out: list[PullRequest] = []
        for pr in self.pull_requests:
            if repo and pr.repo.casefold() != repo.casefold():
                continue
            if repository_id is not None and pr.repository_id != repository_id:
                continue
            if state and state != "all" and pr.state != state:
                continue
            if author and (pr.author or "").casefold() != author.casefold():
                continue
            if issue_key and issue_key.upper() not in {k.upper() for k in pr.issue_keys} and issue_key.upper() not in f"{pr.title} {pr.body or ''} {pr.head_branch or ''}".upper():
                continue
            if query and not _matches(query, pr.title, pr.body, " ".join(pr.labels), pr.head_branch):
                continue
            out.append(pr)
        start = max(0, (page - 1) * per_page)
        return out[start:start + per_page]

    def get_pull_request(self, repo: str | None, pull_number: int,
                         *, repository_id: int | None = None) -> PullRequest:
        for pr in self.pull_requests:
            if pr.number == pull_number and (
                (repo and pr.repo.casefold() == repo.casefold())
                or (repository_id is not None and pr.repository_id == repository_id)
                or (repo is None and repository_id is None and len(self.github_repos) <= 1)
            ):
                return pr
        raise WorkActivityError("not_found", f"PR을 찾을 수 없습니다: {repo or ''}#{pull_number}")

    def list_pr_commits(self, repo: str | None, pull_number: int,
                        *, repository_id: int | None = None, page: int = 1, per_page: int = 20) -> list[Commit]:
        pr = self.get_pull_request(repo, pull_number, repository_id=repository_id)
        msgs = {m.casefold() for m in pr.commit_messages}
        matched = [c for c in self.commits if c.repo.casefold() == pr.repo.casefold() and (not msgs or c.message.casefold() in msgs)]
        start = max(0, (page - 1) * per_page)
        return matched[start:start + per_page]

    def list_pr_files(self, repo: str | None, pull_number: int,
                      *, repository_id: int | None = None, page: int = 1, per_page: int = 50) -> list[ChangedFile]:
        pr = self.get_pull_request(repo, pull_number, repository_id=repository_id)
        if pr.ref in self.pr_files:
            files = self.pr_files[pr.ref]
        elif pr.changed_file_details:
            files = pr.changed_file_details
        else:
            files = [ChangedFile(file_path=p, change_type="modified") for p in pr.changed_files]
        start = max(0, (page - 1) * per_page)
        return files[start:start + per_page]

    def list_pr_reviews(self, repo: str | None, pull_number: int,
                        *, repository_id: int | None = None, page: int = 1, per_page: int = 20) -> list[PullRequestReview]:
        pr = self.get_pull_request(repo, pull_number, repository_id=repository_id)
        matched = [r for r in self.reviews if r.pr_reference == pr.ref]
        start = max(0, (page - 1) * per_page)
        return matched[start:start + per_page]

    def list_repository_commits(self, repo: str | None = None, *, repository_id: int | None = None,
                                branch: str | None = None, author: str | None = None,
                                since: str | None = None, until: str | None = None,
                                page: int = 1, per_page: int = 20) -> list[Commit]:
        out = []
        for c in self.commits:
            if repo and c.repo.casefold() != repo.casefold():
                continue
            if repository_id is not None and c.repository_id != repository_id:
                continue
            if author and author.casefold() not in f"{c.author or ''} {c.author_login or ''}".casefold():
                continue
            ts = c.authored_at or c.committed_at or ""
            if since and ts and ts < since:
                continue
            if until and ts and ts > until:
                continue
            out.append(c)
        start = max(0, (page - 1) * per_page)
        return out[start:start + per_page]

    def get_commit(self, repo: str | None, sha: str, *, repository_id: int | None = None) -> Commit:
        for c in self.commits:
            if c.sha.lower().startswith(sha.lower()) and (
                (repo and c.repo.casefold() == repo.casefold())
                or (repository_id is not None and c.repository_id == repository_id)
                or (repo is None and repository_id is None)
            ):
                return c
        raise WorkActivityError("not_found", f"Commit을 찾을 수 없습니다: {sha}")

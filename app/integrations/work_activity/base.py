"""작업 진행 자료 조회 인터페이스와 도구 실행기.

어댑터(가짜·Jira Cloud 직접·Backend 대리)는 같은 인터페이스를 구현한다. 도구 실행기는 어댑터 앞에서
인자 검증·허용 범위·호출 상한을 강제하고, 읽은 자료를 모아 스냅샷으로 고정한다. 모델이 쓴 쿼리 언어(JQL)는 받지 않는다.
"""
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Literal

from pydantic import Field

from app.integrations.work_activity.models import (
    ActivitySource, ChangedFile, Commit, GithubRepository, JiraChangelogEntry, JiraIssue,
    JiraRelatedIssues, JiraWorklog, PullRequest, PullRequestReview, WorkActivityQueryMeta,
    WorkActivitySnapshot, extract_issue_keys,
)
from schema.schemas import _M

StatusCategory = Literal["todo", "in_progress", "done"]
SEARCH_LIMIT = 10
QUERY_CHARS = 200
DEFAULT_CALL_BUDGET = 20
_ISSUE_KEY = re.compile(r"^([A-Z][A-Z0-9]{1,9})-\d+$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class WorkActivityError(Exception):
    """조회 실패. code: unavailable(연결·인증 실패), not_allowed(허용 범위 밖), not_found, invalid(인자 오류), budget(상한)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class EpicProgress(_M):
    epic_key: str
    title: str | None = None
    children_by_status: dict[str, int] = Field(default_factory=dict, description="todo·in_progress·done별 하위 이슈 수")
    remaining_estimate_hours: float | None = None
    child_keys: list[str] = Field(default_factory=list)


class ProjectCatalog(_M):
    """Clarifier 선택지 후보로 쓰는 이름 목록 (어떤 화면·기능인가)."""
    components: list[str] = Field(default_factory=list)
    epics: list[JiraIssue] = Field(default_factory=list)


class WorkActivitySource(ABC):
    """조회 어댑터. 모든 메서드는 읽기 전용이고, 허용 범위 검사는 어댑터와 도구 실행기 양쪽에서 한다."""
    jira_projects: tuple[str, ...] = ()
    github_repos: tuple[str, ...] = ()

    @abstractmethod
    def search_jira_issues(self, query: str, *, status_category: StatusCategory | None = None,
                           updated_since: str | None = None, limit: int = SEARCH_LIMIT) -> list[JiraIssue]: ...

    @abstractmethod
    def get_jira_issue(self, key: str) -> JiraIssue: ...

    @abstractmethod
    def get_epic_progress(self, epic_key: str) -> EpicProgress: ...

    @abstractmethod
    def list_project_components(self) -> ProjectCatalog: ...

    def search_pull_requests(self, query: str = "", *, issue_key: str | None = None,
                             state: str | None = None, author: str | None = None,
                             repo: str | None = None, repository_id: int | None = None,
                             page: int = 1, per_page: int = 20, **kw) -> list[PullRequest]:
        raise WorkActivityError("unavailable", "GitHub 조회가 연결되지 않았습니다.")

    def list_github_repositories(self) -> list[GithubRepository]:
        raise WorkActivityError("unavailable", "GitHub 저장소 조회가 연결되지 않았습니다.")

    def get_pull_request(self, repo: str | None, pull_number: int,
                         *, repository_id: int | None = None) -> PullRequest:
        raise WorkActivityError("unavailable", "GitHub PR 상세 조회가 연결되지 않았습니다.")

    def list_pr_commits(self, repo: str | None, pull_number: int,
                        *, repository_id: int | None = None, page: int = 1, per_page: int = 20) -> list[Commit]:
        raise WorkActivityError("unavailable", "GitHub PR 커밋 조회가 연결되지 않았습니다.")

    def list_pr_files(self, repo: str | None, pull_number: int,
                      *, repository_id: int | None = None, page: int = 1, per_page: int = 50) -> list[ChangedFile]:
        raise WorkActivityError("unavailable", "GitHub PR 변경 파일 조회가 연결되지 않았습니다.")

    def list_pr_reviews(self, repo: str | None, pull_number: int,
                        *, repository_id: int | None = None, page: int = 1, per_page: int = 20) -> list[PullRequestReview]:
        raise WorkActivityError("unavailable", "GitHub PR 리뷰 조회가 연결되지 않았습니다.")

    def list_repository_commits(self, repo: str | None = None, *, repository_id: int | None = None,
                                branch: str | None = None, author: str | None = None,
                                since: str | None = None, until: str | None = None,
                                page: int = 1, per_page: int = 20) -> list[Commit]:
        raise WorkActivityError("unavailable", "GitHub 저장소 커밋 조회가 연결되지 않았습니다.")

    def get_commit(self, repo: str | None, sha: str, *, repository_id: int | None = None) -> Commit:
        raise WorkActivityError("unavailable", "GitHub 커밋 상세 조회가 연결되지 않았습니다.")

    def last_query_meta(self) -> WorkActivityQueryMeta | None:
        return None

    def get_jira_worklogs(self, key: str) -> list[JiraWorklog]:
        raise WorkActivityError("unavailable", "Jira Worklog 조회를 지원하지 않는 어댑터입니다.")

    def get_jira_changelog(self, key: str) -> list[JiraChangelogEntry]:
        raise WorkActivityError("unavailable", "Jira 변경 이력 조회를 지원하지 않는 어댑터입니다.")

    def get_related_issues(self, key: str) -> JiraRelatedIssues:
        raise WorkActivityError("unavailable", "Jira 연관 이슈 조회를 지원하지 않는 어댑터입니다.")

    def list_jira_issues(self, *, assignee: str | None = None, status_category: StatusCategory | None = None,
                         epic_key: str | None = None, component: str | None = None, issue_type: str | None = None,
                         updated_since: str | None = None, created_since: str | None = None,
                         limit: int = SEARCH_LIMIT) -> list[JiraIssue]:
        raise WorkActivityError("unavailable", "Jira 조건 검색을 지원하지 않는 어댑터입니다.")


def project_of(key: str) -> str:
    match = _ISSUE_KEY.match(key or "")
    if not match:
        raise WorkActivityError("invalid", f"이슈 키 형식이 아닙니다: {key}")
    return match[1]


def clean_query(query: str) -> str:
    """검색어: 앞뒤 공백·제어문자 제거, 길이 제한. 쿼리 문법은 어댑터가 이스케이프한다."""
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in (query or "")).split())
    if not text:
        raise WorkActivityError("invalid", "검색어가 필요합니다.")
    return text[:QUERY_CHARS]


# 검색어에서 빼는 조사·어미(긴 것부터)와 의미가 약한 말. 질문·요청 문장에서 기능·화면 이름만 남기려는 규칙이다.
_ENDINGS = sorted(["으로부터", "에서는", "에게서", "까지는", "하려는", "하려고", "인가요", "할까요", "될까요", "나요", "인지", "으로",
                   "에서", "에게", "까지", "부터", "처럼", "보다", "하는", "하고", "해서", "하면", "에는", "과의", "와의", "이나",
                   "은", "는", "이", "가", "을", "를", "의", "에", "로", "와", "과", "도", "만", "요"], key=len, reverse=True)
_STOPWORDS = {"무엇", "무엇인가", "어떤", "어느", "어떻게", "얼마", "몇", "언제", "누가", "저희", "우리", "고객", "담당자",
              "변경", "추가", "수정", "반영", "확인", "검토", "요청", "부탁", "부탁드립니다", "견적", "비용", "하나", "중", "때",
              "것", "등", "및", "또는", "그", "이번", "지난", "관련", "내용", "부분", "기능", "화면", "맞게", "같이", "함께",
              "있나요", "없나요", "있는", "없는", "주세요", "드립니다", "합니다", "싶습니다", "말씀", "회의", "보고"}


def search_keywords(text: str, limit: int = 4) -> list[str]:
    """문장에서 검색할 핵심 단어를 뽑는다. 여러 번 나온 단어를 앞에, 같으면 먼저 나온 순서."""
    counts, order = {}, []
    for raw in re.split(r"[^0-9A-Za-z가-힣]+", text or ""):
        if raw in _ENDINGS or raw in _STOPWORDS:  # "될까요"처럼 단어 전체가 어미·약한 말이면 자르기 전에 뺀다
            continue
        word = raw
        for ending in _ENDINGS:
            if len(word) > len(ending) + 1 and word.endswith(ending):
                word = word[: -len(ending)]
                break
        if len(word) < 2 or word in _STOPWORDS or word in _ENDINGS or word.isdigit():
            continue
        if word not in counts:
            order.append(word)
        counts[word] = counts.get(word, 0) + 1
    return sorted(order, key=lambda w: (-counts[w], order.index(w)))[:limit]


class WorkActivityTools:
    """조사 단계가 부르는 도구. 인자 검증·허용 범위·호출 상한을 강제하고, 읽은 자료를 모은다."""

    def __init__(self, source: WorkActivitySource, *, budget: int = DEFAULT_CALL_BUDGET, clock=None):
        self.source, self.budget, self.calls = source, budget, 0
        self._clock = clock or (lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self._issues: list[JiraIssue] = []                 # 스냅샷에 남길 이슈: 상세 조회했거나 관련 있다고 고른 것
        self._seen: dict[str, JiraIssue] = {}              # 검색 결과로 본 이슈 (모델에게만 보여준다)
        self._pull_requests: list[PullRequest] = []
        self._seen_prs: dict[tuple[str, int], PullRequest] = {}
        self._commits: list[Commit] = []
        self._seen_commits: dict[tuple[str, str], Commit] = {}
        self.errors: list[str] = []
        self.last_meta: WorkActivityQueryMeta | None = None

    def _spend(self):
        if self.calls >= self.budget:
            raise WorkActivityError("budget", f"조회는 요청당 {self.budget}회까지입니다.")
        self.calls += 1

    def _allowed_key(self, key: str) -> str:
        if project_of(key) not in self.source.jira_projects:
            raise WorkActivityError("not_allowed", f"{key}는 조회를 허용한 Jira 프로젝트가 아닙니다.")
        return key

    # ---- Jira ----
    def search_jira_issues(self, query: str, status_category: str | None = None,
                           updated_since: str | None = None, limit: int = SEARCH_LIMIT) -> list[JiraIssue]:
        query = clean_query(query)
        if status_category not in (None, "todo", "in_progress", "done"):
            raise WorkActivityError("invalid", "status_category는 todo·in_progress·done 중 하나입니다.")
        if updated_since is not None and not _DATE.match(updated_since):
            raise WorkActivityError("invalid", "updated_since는 YYYY-MM-DD 형식입니다.")
        self._spend()
        found = self.source.search_jira_issues(query, status_category=status_category, updated_since=updated_since,
                                               limit=max(1, min(int(limit or SEARCH_LIMIT), SEARCH_LIMIT)))
        found = [i for i in found if project_of(i.key) in self.source.jira_projects][:SEARCH_LIMIT]
        for issue in found:
            self._seen.setdefault(issue.key, issue)
        return found

    def get_jira_issue(self, key: str) -> JiraIssue:
        self._allowed_key(key)
        self._spend()
        found = self.source.get_jira_issue(key)
        self._issues.append(found)
        return found

    def get_epic_progress(self, epic_key: str) -> EpicProgress:
        self._allowed_key(epic_key)
        self._spend()
        return self.source.get_epic_progress(epic_key)

    def list_project_components(self) -> ProjectCatalog:
        self._spend()
        catalog = self.source.list_project_components()
        return catalog.model_copy(update={"epics": [e for e in catalog.epics if project_of(e.key) in self.source.jira_projects]})

    def get_jira_worklogs(self, key: str) -> list[JiraWorklog]:
        self._allowed_key(key)
        self._spend()
        return self.source.get_jira_worklogs(key)

    def get_jira_changelog(self, key: str) -> list[JiraChangelogEntry]:
        self._allowed_key(key)
        self._spend()
        return self.source.get_jira_changelog(key)

    def get_related_issues(self, key: str) -> JiraRelatedIssues:
        self._allowed_key(key)
        self._spend()
        related = self.source.get_related_issues(key)
        allowed = set(self.source.jira_projects)
        parent = related.parent if related.parent and project_of(related.parent.key) in allowed else None
        subtasks = [s for s in related.subtasks if project_of(s.key) in allowed]
        links = [l for l in related.links if project_of(l.issue.key) in allowed]
        return JiraRelatedIssues(
            source_issue_key=related.source_issue_key,
            parent=parent,
            subtasks=subtasks,
            links=links,
        )

    def list_jira_issues(self, *, assignee: str | None = None, status_category: str | None = None,
                         epic_key: str | None = None, component: str | None = None, issue_type: str | None = None,
                         updated_since: str | None = None, created_since: str | None = None,
                         limit: int = SEARCH_LIMIT) -> list[JiraIssue]:
        if status_category not in (None, "todo", "in_progress", "done"):
            raise WorkActivityError("invalid", "status_category는 todo·in_progress·done 중 하나입니다.")
        if epic_key is not None:
            self._allowed_key(epic_key)
        for d in (updated_since, created_since):
            if d is not None and not _DATE.match(d):
                raise WorkActivityError("invalid", "날짜 필터는 YYYY-MM-DD 형식입니다.")
        self._spend()
        found = self.source.list_jira_issues(
            assignee=assignee,
            status_category=status_category,
            epic_key=epic_key,
            component=component,
            issue_type=issue_type,
            updated_since=updated_since,
            created_since=created_since,
            limit=max(1, min(int(limit or SEARCH_LIMIT), 20)),
        )
        found = [i for i in found if project_of(i.key) in self.source.jira_projects]
        for issue in found:
            self._seen.setdefault(issue.key, issue)
        return found

    def keep(self, keys) -> list[str]:
        """검색으로 본 이슈 중 관련 있다고 고른 것을 스냅샷에 남긴다. 보지 않은 키는 무시한다."""
        kept = []
        for key in keys or []:
            if key in self._seen and key not in {i.key for i in self._issues}:
                self._issues.append(self._seen[key])
                kept.append(key)
        return kept

    # ---- GitHub ----
    def _allowed_repo(self, repo: str | None) -> str | None:
        if repo is None or not repo.strip():
            return None
        target = repo.strip()
        allowed = {r.casefold() for r in self.source.github_repos}
        if allowed and target.casefold() not in allowed:
            raise WorkActivityError("not_allowed", f"{target}는 조회를 허용한 GitHub 저장소가 아닙니다.")
        return target

    def _enrich_pr_keys(self, pr: PullRequest) -> PullRequest:
        if pr.issue_keys:
            return pr
        allowed_projects = set(self.source.jira_projects) if self.source.jira_projects else None
        keys = extract_issue_keys(pr.title, pr.head_branch, pr.body, projects=allowed_projects)
        return pr.model_copy(update={"issue_keys": keys}) if keys else pr

    def _remember_pr(self, pr: PullRequest) -> PullRequest:
        """본 PR을 기억한다. 먼저 읽은 변경 파일은 다시 검색·조회해도 잃지 않는다."""
        before = self._seen_prs.get((pr.repo, pr.number))
        if before and before.changed_files and not pr.changed_files:
            pr = pr.model_copy(update={
                "changed_files": before.changed_files, "changed_file_details": before.changed_file_details,
                **{f: getattr(before, f) for f in ("changed_file_count", "additions", "deletions") if getattr(pr, f) is None}})
        self._seen_prs[(pr.repo, pr.number)] = pr
        return pr

    def _enrich_commit_keys(self, commit: Commit) -> Commit:
        if commit.issue_keys:
            return commit
        allowed_projects = set(self.source.jira_projects) if self.source.jira_projects else None
        keys = extract_issue_keys(commit.message, projects=allowed_projects)
        return commit.model_copy(update={"issue_keys": keys}) if keys else commit

    def list_github_repositories(self) -> list[GithubRepository]:
        self._spend()
        repos = self.source.list_github_repositories()
        allowed = {r.casefold() for r in self.source.github_repos}
        if allowed:
            repos = [r for r in repos if r.full_name.casefold() in allowed]
        return repos

    def search_pull_requests(self, query: str = "", *, issue_key: str | None = None,
                             state: str | None = None, author: str | None = None,
                             repo: str | None = None, repository_id: int | None = None,
                             page: int = 1, per_page: int = 20) -> list[PullRequest]:
        repo = self._allowed_repo(repo)
        if issue_key:
            self._allowed_key(issue_key) if self.source.jira_projects else project_of(issue_key)
        cleaned_query = clean_query(query) if (query or "").strip() else ""
        if not cleaned_query and not issue_key and not author and not repo and not repository_id and not state:
            raise WorkActivityError("invalid", "PR 검색 조건이 필요합니다.")
        if state not in (None, "open", "closed", "merged", "draft", "all"):
            raise WorkActivityError("invalid", "state는 open·closed·merged·draft·all 중 하나입니다.")
        self._spend()
        found = self.source.search_pull_requests(
            cleaned_query,
            issue_key=issue_key,
            state=state,
            author=author,
            repo=repo,
            repository_id=repository_id,
            page=max(1, int(page or 1)),
            per_page=max(1, min(int(per_page or 20), 50)),
        )
        self.last_meta = self.source.last_query_meta()
        allowed = {r.casefold() for r in self.source.github_repos}
        out: list[PullRequest] = []
        for pr in found:
            if allowed and pr.repo.casefold() not in allowed:
                continue
            out.append(self._remember_pr(self._enrich_pr_keys(pr)))
        return out

    def get_pull_request(self, repo: str | None, pull_number: int,
                         *, repository_id: int | None = None) -> PullRequest:
        repo = self._allowed_repo(repo)
        if int(pull_number) <= 0:
            raise WorkActivityError("invalid", "PR 번호는 1 이상이어야 합니다.")
        self._spend()
        pr = self._remember_pr(self._enrich_pr_keys(
            self.source.get_pull_request(repo, int(pull_number), repository_id=repository_id)))
        self._pull_requests.append(pr)
        return pr

    def list_pr_commits(self, repo: str | None, pull_number: int,
                        *, repository_id: int | None = None, page: int = 1, per_page: int = 20) -> list[Commit]:
        repo = self._allowed_repo(repo)
        if int(pull_number) <= 0:
            raise WorkActivityError("invalid", "PR 번호는 1 이상이어야 합니다.")
        self._spend()
        commits = [
            self._enrich_commit_keys(c)
            for c in self.source.list_pr_commits(
                repo, int(pull_number), repository_id=repository_id,
                page=max(1, int(page or 1)), per_page=max(1, min(int(per_page or 20), 50)))
        ]
        self.last_meta = self.source.last_query_meta()
        for c in commits:
            self._seen_commits[(c.repo, c.sha)] = c
            self._commits.append(c)
        return commits

    def list_pr_files(self, repo: str | None, pull_number: int,
                      *, repository_id: int | None = None, page: int = 1, per_page: int = 50) -> list[ChangedFile]:
        repo = self._allowed_repo(repo)
        if int(pull_number) <= 0:
            raise WorkActivityError("invalid", "PR 번호는 1 이상이어야 합니다.")
        self._spend()
        files = self.source.list_pr_files(
            repo, int(pull_number), repository_id=repository_id,
            page=max(1, int(page or 1)), per_page=max(1, min(int(per_page or 50), 50)))
        self.last_meta = self.source.last_query_meta()
        def with_files(pr: PullRequest) -> PullRequest:
            merged_paths = list(dict.fromkeys([*pr.changed_files, *(f.file_path for f in files)]))
            return pr.model_copy(update={
                "changed_files": merged_paths,
                "changed_file_details": files,
                "changed_file_count": pr.changed_file_count or len(merged_paths),
                # 검색 결과에는 줄 수가 없다. 파일 전체를 읽었을 때만 합산한다(일부 합계를 전체로 오인하지 않게).
                "additions": pr.additions if pr.additions is not None or not whole else sum(f.additions for f in files),
                "deletions": pr.deletions if pr.deletions is not None or not whole else sum(f.deletions for f in files),
            })
        whole = int(page or 1) <= 1 and len(files) < max(1, min(int(per_page or 50), 50))
        same = lambda pr: pr.number == int(pull_number) and (repo is None or pr.repo.casefold() == repo.casefold())
        # 이미 스냅샷에 있는 PR이면 변경 파일 경로 요약 반영
        for idx, existing in enumerate(self._pull_requests):
            if same(existing):
                self._pull_requests[idx] = with_files(existing)
                break
        # 검색으로만 본 PR도 반영한다. 나중에 keep_pull_requests로 남길 때 파일 목록이 사라지지 않게 한다.
        seen = [key for key, existing in self._seen_prs.items() if same(existing)]
        if len(seen) == 1:  # 저장소 없이 번호만 같은 PR이 여럿이면 어느 것인지 알 수 없다
            self._seen_prs[seen[0]] = with_files(self._seen_prs[seen[0]])
        return files

    def list_pr_reviews(self, repo: str | None, pull_number: int,
                        *, repository_id: int | None = None, page: int = 1, per_page: int = 20) -> list[PullRequestReview]:
        repo = self._allowed_repo(repo)
        if int(pull_number) <= 0:
            raise WorkActivityError("invalid", "PR 번호는 1 이상이어야 합니다.")
        self._spend()
        reviews = self.source.list_pr_reviews(
            repo, int(pull_number), repository_id=repository_id,
            page=max(1, int(page or 1)), per_page=max(1, min(int(per_page or 20), 50)))
        self.last_meta = self.source.last_query_meta()
        return reviews

    def list_repository_commits(self, repo: str | None = None, *, repository_id: int | None = None,
                                branch: str | None = None, author: str | None = None,
                                since: str | None = None, until: str | None = None,
                                page: int = 1, per_page: int = 20) -> list[Commit]:
        repo = self._allowed_repo(repo)
        self._spend()
        commits = [
            self._enrich_commit_keys(c)
            for c in self.source.list_repository_commits(
                repo, repository_id=repository_id, branch=branch, author=author,
                since=since, until=until, page=max(1, int(page or 1)),
                per_page=max(1, min(int(per_page or 20), 50)))
        ]
        self.last_meta = self.source.last_query_meta()
        for c in commits:
            self._seen_commits[(c.repo, c.sha)] = c
        return commits

    def get_commit(self, repo: str | None, sha: str, *, repository_id: int | None = None) -> Commit:
        repo = self._allowed_repo(repo)
        if not sha or not re.match(r"^[0-9a-fA-F]{6,40}$", sha.strip()):
            raise WorkActivityError("invalid", f"올바르지 않은 Commit SHA 형식입니다: {sha}")
        self._spend()
        commit = self._enrich_commit_keys(self.source.get_commit(repo, sha.strip(), repository_id=repository_id))
        self._seen_commits[(commit.repo, commit.sha)] = commit
        self._commits.append(commit)
        return commit

    def keep_pull_requests(self, refs: list[tuple[str, int]] | list[str]) -> list[str]:
        """검색으로 본 PR 중 관련 있는 것을 스냅샷에 남긴다."""
        kept: list[str] = []
        existing = {(p.repo, p.number) for p in self._pull_requests}
        for ref in refs or []:
            if isinstance(ref, tuple) and len(ref) == 2:
                key = (str(ref[0]), int(ref[1]))
            elif isinstance(ref, str) and "#" in ref:
                r, num = ref.rsplit("#", 1)
                if not num.isdigit():
                    continue
                key = (r, int(num))
            else:
                continue
            if key in self._seen_prs and key not in existing:
                self._pull_requests.append(self._seen_prs[key])
                existing.add(key)
                kept.append(f"{key[0]}#{key[1]}")
        return kept

    def keep_commits(self, refs: list[tuple[str, str]] | list[str]) -> list[str]:
        kept: list[str] = []
        existing = {(c.repo, c.sha) for c in self._commits}
        for ref in refs or []:
            if isinstance(ref, tuple) and len(ref) == 2:
                key = (str(ref[0]), str(ref[1]))
            elif isinstance(ref, str) and "@" in ref:
                r, sha = ref.rsplit("@", 1)
                key = (r, sha)
            else:
                continue
            for (c_repo, c_sha), commit in self._seen_commits.items():
                if c_repo == key[0] and c_sha.startswith(key[1]) and (c_repo, c_sha) not in existing:
                    self._commits.append(commit)
                    existing.add((c_repo, c_sha))
                    kept.append(commit.ref)
                    break
        return kept

    # ---- 스냅샷 ----
    def snapshot(self, unavailable_reason: str | None = None) -> WorkActivitySnapshot:
        sources = []
        if self.source.jira_projects:
            sources.append(ActivitySource(system="jira", scope=sorted(self.source.jira_projects)))
        if self.source.github_repos:
            sources.append(ActivitySource(system="github", scope=sorted(self.source.github_repos)))
        return WorkActivitySnapshot.build(fetched_at=self._clock(), sources=sources, issues=self._issues,
                                          pull_requests=self._pull_requests, commits=self._commits,
                                          unavailable_reason=unavailable_reason)

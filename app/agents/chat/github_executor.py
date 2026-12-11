"""Dynamic GitHub tool execution loop for the Zipper AI Chatbot."""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

from app.agents.chat.prompts import GITHUB_TOOL_LOOP_SYSTEM
from app.agents.chat.schemas import GithubToolCall, GithubToolStepDecision
from app.core.config import settings
from app.integrations.work_activity.activity_analytics import (
    analyze_change_footprint,
    calculate_development_activity,
    calculate_pr_cycle_time,
    find_github_activity_by_issue,
    find_related_feature_activity,
    get_feature_activity_summary,
)
from app.integrations.work_activity.activity_matching import deduplicate_commits, deduplicate_pull_requests
from app.integrations.work_activity.base import WorkActivityError, WorkActivitySource, WorkActivityTools
from app.integrations.work_activity.factory import build_work_activity_source
from app.integrations.work_activity.models import ChangedFile, Commit, GithubRepository, PullRequest, PullRequestReview

logger = logging.getLogger(__name__)

GITHUB_INVESTIGATION_TIMEOUT_SECONDS = 20.0
MAX_TOOL_ROUNDS = 2


class GithubExecutionSession:
    def __init__(self, tools: WorkActivityTools, deadline: float):
        self.tools = tools
        self.deadline = deadline
        self.repos: list[GithubRepository] = []
        self.prs_by_ref: dict[str, PullRequest] = {}
        self.commits_by_ref: dict[str, Commit] = {}
        self.files_by_pr: dict[str, list[ChangedFile]] = {}
        self.reviews_by_pr: dict[str, list[PullRequestReview]] = {}
        self.calc_results: dict[str, Any] = {}
        self.tool_logs: list[dict[str, Any]] = []
        self.failed_tools: list[dict[str, Any]] = []
        self.seen_calls: set[tuple[str, str]] = set()
        self.truncated = False

    def _record_pr(self, pr: PullRequest) -> None:
        existing = self.prs_by_ref.get(pr.ref)
        if existing is None or len(pr.model_dump(exclude_defaults=True)) >= len(existing.model_dump(exclude_defaults=True)):
            self.prs_by_ref[pr.ref] = pr

    def _record_commit(self, commit: Commit) -> None:
        self.commits_by_ref.setdefault(commit.ref, commit)

    def _resolve_repo_for_pr(self, repo: Optional[str], pull_number: int) -> Optional[str]:
        if repo and repo.strip():
            return repo.strip()
        # 이미 조회된 PR 중 번호가 일치하는 것이 정확히 1개면 사용
        matches = [p.repo for p in self.prs_by_ref.values() if p.number == pull_number]
        if len(set(matches)) == 1:
            return matches[0]
        allowed = list(self.tools.source.github_repos)
        if len(allowed) == 1:
            return allowed[0]
        if len(allowed) > 1:
            raise WorkActivityError(
                "invalid",
                f"여러 저장소({', '.join(allowed[:4])})가 연결되어 있어 PR #{pull_number}의 저장소(owner/repo)를 특정해야 합니다.",
            )
        return None

    def execute_tool(self, call: GithubToolCall) -> Optional[dict[str, Any]]:
        if time.monotonic() >= self.deadline:
            raise WorkActivityError("budget", "GitHub 조회 시간 제한에 도달했습니다.")

        args = call.arguments.model_dump(exclude_none=True)
        dedup_key = (call.tool, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if dedup_key in self.seen_calls:
            return None
        self.seen_calls.add(dedup_key)

        started = time.monotonic()
        try:
            summary = self._dispatch(call.tool, args)
            self.tool_logs.append({
                "tool": call.tool,
                "args": args,
                "status": "ok",
                "elapsedMs": round((time.monotonic() - started) * 1000, 1),
                "summary": summary,
            })
            return summary
        except WorkActivityError as exc:
            self.failed_tools.append({
                "tool": call.tool,
                "args": args,
                "error_code": exc.code,
                "message": exc.message,
            })
            self.tool_logs.append({
                "tool": call.tool,
                "args": args,
                "status": "error",
                "errorCode": exc.code,
                "elapsedMs": round((time.monotonic() - started) * 1000, 1),
            })
            if exc.code in ("unavailable", "budget"):
                raise
            return {"error": exc.message}

    def _dispatch(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "list_github_repositories":
            self.repos = self.tools.list_github_repositories()
            return {"count": len(self.repos), "repos": [r.full_name for r in self.repos]}

        if tool_name == "search_pull_requests":
            prs = self.tools.search_pull_requests(
                query=args.get("query") or "",
                issue_key=args.get("issue_key"),
                state=args.get("state") or "all",
                author=args.get("author"),
                repo=args.get("repo"),
                repository_id=args.get("repository_id"),
                page=int(args.get("page") or 1),
                per_page=min(int(args.get("per_page") or 20), 30),
            )
            for p in prs:
                self._record_pr(p)
            if self.tools.last_meta and (self.tools.last_meta.truncated or self.tools.last_meta.has_next_page):
                self.truncated = True
            return {"count": len(prs), "refs": [p.ref for p in prs[:10]]}

        if tool_name == "get_pull_request":
            num = int(args.get("pull_number") or 0)
            repo = self._resolve_repo_for_pr(args.get("repo"), num)
            pr = self.tools.get_pull_request(repo, num, repository_id=args.get("repository_id"))
            self._record_pr(pr)
            return {"ref": pr.ref, "state": pr.state, "author": pr.author}

        if tool_name == "list_pr_commits":
            num = int(args.get("pull_number") or 0)
            repo = self._resolve_repo_for_pr(args.get("repo"), num)
            commits = self.tools.list_pr_commits(
                repo, num, repository_id=args.get("repository_id"),
                page=int(args.get("page") or 1), per_page=min(int(args.get("per_page") or 20), 30),
            )
            for c in commits:
                self._record_commit(c)
            if self.tools.last_meta and self.tools.last_meta.has_next_page:
                self.truncated = True
            return {"count": len(commits), "refs": [c.ref for c in commits[:10]]}

        if tool_name == "list_pr_files":
            num = int(args.get("pull_number") or 0)
            repo = self._resolve_repo_for_pr(args.get("repo"), num)
            files = self.tools.list_pr_files(
                repo, num, repository_id=args.get("repository_id"),
                page=int(args.get("page") or 1), per_page=min(int(args.get("per_page") or 50), 50),
            )
            pr_ref = f"{repo}#{num}" if repo else f"#{num}"
            self.files_by_pr[pr_ref] = files
            if pr_ref in self.prs_by_ref:
                pr = self.prs_by_ref[pr_ref]
                self.prs_by_ref[pr_ref] = pr.model_copy(update={
                    "changed_files": [f.file_path for f in files],
                    "changed_file_details": files,
                    "changed_file_count": pr.changed_file_count or len(files),
                })
            if self.tools.last_meta and self.tools.last_meta.has_next_page:
                self.truncated = True
            return {"pr_ref": pr_ref, "file_count": len(files)}

        if tool_name == "list_pr_reviews":
            num = int(args.get("pull_number") or 0)
            repo = self._resolve_repo_for_pr(args.get("repo"), num)
            reviews = self.tools.list_pr_reviews(
                repo, num, repository_id=args.get("repository_id"),
                page=int(args.get("page") or 1), per_page=min(int(args.get("per_page") or 20), 30),
            )
            pr_ref = f"{repo}#{num}" if repo else f"#{num}"
            self.reviews_by_pr[pr_ref] = reviews
            return {"pr_ref": pr_ref, "review_count": len(reviews)}

        if tool_name == "list_repository_commits":
            repo = args.get("repo")
            if not repo and len(self.tools.source.github_repos) == 1:
                repo = self.tools.source.github_repos[0]
            commits = self.tools.list_repository_commits(
                repo,
                repository_id=args.get("repository_id"),
                branch=args.get("branch"),
                author=args.get("author"),
                since=args.get("since"),
                until=args.get("until"),
                page=int(args.get("page") or 1),
                per_page=min(int(args.get("per_page") or 20), 30),
            )
            for c in commits:
                self._record_commit(c)
            if self.tools.last_meta and self.tools.last_meta.has_next_page:
                self.truncated = True
            return {"count": len(commits), "refs": [c.ref for c in commits[:10]]}

        if tool_name == "get_commit":
            sha = args.get("sha") or ""
            repo = args.get("repo")
            if not repo and len(self.tools.source.github_repos) == 1:
                repo = self.tools.source.github_repos[0]
            commit = self.tools.get_commit(repo, sha, repository_id=args.get("repository_id"))
            self._record_commit(commit)
            return {"ref": commit.ref, "author": commit.author_login or commit.author}

        if tool_name == "find_github_activity_by_issue":
            issue_key = args.get("issue_key") or ""
            res = find_github_activity_by_issue(self.tools, issue_key, include_commits=True)
            for p in res["pull_requests"]:
                self._record_pr(PullRequest.model_validate(p))
            for c in res["commits"]:
                self._record_commit(Commit.model_validate(c))
            if res["truncated"]:
                self.truncated = True
            return {"issue_key": issue_key, "pr_count": len(res["pull_requests"]), "commit_count": len(res["commits"])}

        if tool_name == "find_related_feature_activity":
            res = find_related_feature_activity(
                self.tools, args.get("query") or "",
                issue_keys=[args["issue_key"]] if args.get("issue_key") else None,
            )
            for entry in [*res["explicit_pull_requests"], *res["inferred_candidate_pull_requests"]]:
                if entry.get("repo") and entry.get("number") and entry["ref"] not in self.prs_by_ref:
                    try:
                        self._record_pr(self.tools.get_pull_request(entry["repo"], int(entry["number"])))
                    except WorkActivityError:
                        pass
            self.calc_results["related_feature"] = res
            return {"explicit": len(res["explicit_pull_requests"]), "candidates": len(res["inferred_candidate_pull_requests"])}

        if tool_name == "analyze_change_footprint":
            prs = deduplicate_pull_requests(list(self.prs_by_ref.values()))
            res = analyze_change_footprint(prs, files_by_pr=self.files_by_pr)
            self.calc_results["change_footprint"] = res
            return {"changed_files": res["changed_file_count"], "areas": res["work_areas"]}

        if tool_name == "calculate_pr_cycle_time":
            prs = deduplicate_pull_requests(list(self.prs_by_ref.values()))
            res = calculate_pr_cycle_time(prs, reviews_by_pr=self.reviews_by_pr)
            self.calc_results["pr_cycle_time"] = res
            return {"avg_hours_to_merge": res["avg_hours_to_merge"]}

        if tool_name == "calculate_development_activity":
            prs = deduplicate_pull_requests(list(self.prs_by_ref.values()))
            commits = deduplicate_commits(list(self.commits_by_ref.values()))
            res = calculate_development_activity(pull_requests=prs, commits=commits)
            self.calc_results["development_activity"] = res
            return {"commits": res["commit_count"], "prs": res["pull_request_count"]}

        if tool_name == "get_feature_activity_summary":
            prs = deduplicate_pull_requests(list(self.prs_by_ref.values()))
            commits = deduplicate_commits(list(self.commits_by_ref.values()))
            res = get_feature_activity_summary(
                issues=[], pull_requests=prs, commits=commits, truncated=self.truncated,
            )
            self.calc_results["feature_summary"] = res
            return {"prs": res["pull_request_count"], "merged": res["merged_pr_count"]}

        raise WorkActivityError("invalid", f"허용되지 않은 GitHub 도구입니다: {tool_name}")


def _is_simple_sufficient_result(
    initial_tools: list[GithubToolCall],
    session: GithubExecutionSession,
) -> bool:
    if len(initial_tools) != 1:
        return False
    tool = initial_tools[0].tool
    if tool in ("list_github_repositories", "get_pull_request", "list_pr_files", "get_commit", "find_github_activity_by_issue") and (
        session.repos or session.prs_by_ref or session.commits_by_ref
    ):
        return True
    if tool == "search_pull_requests" and len(session.prs_by_ref) <= 3:
        return True
    return False


def run_github_investigation(
    resolved_question: str,
    initial_tools: list[GithubToolCall],
    llm,
    *,
    project_id: Optional[str],
    actor_member_id: Optional[str],
    source_override: Optional[WorkActivitySource] = None,
) -> dict[str, Any]:
    """GitHub 조회/분석 도구를 동적으로 실행하고 결과를 반환한다."""
    try:
        source = source_override or build_work_activity_source(
            settings,
            project_id=project_id,
            actor_member_id=actor_member_id,
        )
    except WorkActivityError as exc:
        return {
            "github_repos": [],
            "github_prs": [],
            "github_commits": [],
            "github_files": {},
            "github_reviews": {},
            "github_calc_results": {},
            "github_tool_logs": [],
            "github_unavailable_reason": exc.message,
            "github_status": "unavailable",
            "github_partial_failures": [],
            "github_truncated": False,
        }

    if source is None or not getattr(source, "github_repos", ()):
        return {
            "github_repos": [],
            "github_prs": [],
            "github_commits": [],
            "github_files": {},
            "github_reviews": {},
            "github_calc_results": {},
            "github_tool_logs": [],
            "github_unavailable_reason": "이 프로젝트에 연결된 GitHub 저장소가 없습니다.",
            "github_status": "unavailable",
            "github_partial_failures": [],
            "github_truncated": False,
        }

    tools = WorkActivityTools(source, budget=12)
    deadline = time.monotonic() + GITHUB_INVESTIGATION_TIMEOUT_SECONDS
    session = GithubExecutionSession(tools, deadline)

    to_run = list(initial_tools or [])
    if not to_run:
        to_run = [GithubToolCall(tool="search_pull_requests", arguments={"query": resolved_question[:80], "state": "all"})]

    unavailable_reason: Optional[str] = None
    try:
        for call in to_run:
            session.execute_tool(call)

        if not _is_simple_sufficient_result(to_run, session):
            for _ in range(MAX_TOOL_ROUNDS):
                if time.monotonic() >= deadline or tools.calls >= tools.budget:
                    break
                if not hasattr(llm, "complete_structured"):
                    break
                observation = {
                    "question": resolved_question,
                    "allowed_repos": list(source.github_repos),
                    "repos_loaded": [r.full_name for r in session.repos],
                    "prs_loaded": [
                        {"ref": p.ref, "title": p.title, "state": p.state, "author": p.author, "issue_keys": p.issue_keys}
                        for p in list(session.prs_by_ref.values())[:15]
                    ],
                    "commits_loaded": len(session.commits_by_ref),
                    "files_loaded_prs": list(session.files_by_pr.keys()),
                    "calc_results_keys": list(session.calc_results.keys()),
                    "failed_tools": session.failed_tools,
                    "calls_left": tools.budget - tools.calls,
                }
                try:
                    decision = llm.complete_structured(
                        system=GITHUB_TOOL_LOOP_SYSTEM,
                        user=json.dumps(observation, ensure_ascii=False),
                        schema=GithubToolStepDecision,
                        tool_name="choose_github_tools",
                    ).parsed
                except Exception as exc:
                    logger.warning("GitHub tool loop LLM call failed: %s", exc)
                    break

                if decision.done or not decision.next_tools:
                    break
                progressed = False
                for next_call in decision.next_tools:
                    if session.execute_tool(next_call) is not None:
                        progressed = True
                if not progressed:
                    break
    except WorkActivityError as exc:
        if exc.code == "unavailable":
            unavailable_reason = exc.message
        elif exc.code == "budget":
            session.truncated = True

    prs = deduplicate_pull_requests(list(session.prs_by_ref.values()))
    commits = deduplicate_commits(list(session.commits_by_ref.values()))

    # PR 또는 Commit이 있으면 결정론적 요약 자동 보완
    if (prs or commits) and "development_activity" not in session.calc_results:
        session.calc_results["development_activity"] = calculate_development_activity(
            pull_requests=prs, commits=commits,
        )
    if prs and "change_footprint" not in session.calc_results and any(p.changed_files or p.changed_file_details for p in prs):
        session.calc_results["change_footprint"] = analyze_change_footprint(prs, files_by_pr=session.files_by_pr)

    if unavailable_reason and not (session.repos or prs or commits):
        status = "error"
    elif session.failed_tools or session.truncated:
        status = "partial"
    elif not (session.repos or prs or commits):
        status = "empty"
    else:
        status = "ok"

    return {
        "github_repos": [r.model_dump(mode="json") for r in session.repos],
        "github_prs": [p.model_dump(mode="json") for p in prs],
        "github_commits": [c.model_dump(mode="json") for c in commits],
        "github_files": {k: [f.model_dump(mode="json") for f in v] for k, v in session.files_by_pr.items()},
        "github_reviews": {k: [r.model_dump(mode="json") for r in v] for k, v in session.reviews_by_pr.items()},
        "github_calc_results": session.calc_results,
        "github_tool_logs": session.tool_logs,
        "github_unavailable_reason": unavailable_reason,
        "github_status": status,
        "github_partial_failures": session.failed_tools,
        "github_truncated": session.truncated,
    }

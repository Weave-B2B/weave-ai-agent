"""Agent 3 ActivityProbe, Clarifier, Zipper AI 챗봇의 GitHub 연동 테스트."""
from types import SimpleNamespace

from app.agents.agent3.activity_probe import ActivityProbe, ProbeStep
from app.agents.chat.citations import verify_and_build_citations
from app.agents.chat.schemas import (
    AnswerDraft,
    ChatAnalysisContext,
    ChatAnswerRequest,
    GithubToolCall,
    JiraToolCall,
    QueryPlan,
)
from app.agents.chat.workflow import run_chat_workflow
from app.integrations.work_activity.base import WorkActivityTools
from app.integrations.work_activity.fake import FakeWorkActivitySource
from app.orchestration.clarifier import ActivityCandidates


class _SeqFakeLlm:
    def __init__(self, responses):
        self._responses = list(responses)

    def complete_structured(self, *, system, user, schema, tool_name, max_tokens=1024):
        item = self._responses.pop(0)
        return SimpleNamespace(parsed=item)


def _sample_source():
    return FakeWorkActivitySource({
        "jira_projects": ["TRIP"],
        "github_repos": ["Weave-B2B/weave-msa", "Weave-B2B/weave-frontend"],
        "components": ["결제", "접근성 필터"],
        "issues": [
            {
                "key": "TRIP-10",
                "title": "접근성 필터 API 구현",
                "status": "In Progress",
                "status_category": "in_progress",
                "assignee": "김개발",
                "updated_at": "2026-12-05T10:00:00Z",
                "url": "https://jira.example/TRIP-10",
            }
        ],
        "pull_requests": [
            {
                "repository_id": 101,
                "repo": "Weave-B2B/weave-msa",
                "number": 104,
                "title": "feat(TRIP-10): 접근성 필터 API",
                "state": "merged",
                "author": "dev1",
                "created_at": "2026-12-01T10:00:00Z",
                "merged_at": "2026-12-02T10:00:00Z",
                "issue_keys": ["TRIP-10"],
                "changed_files": ["change-service/src/main/java/Filter.java"],
                "additions": 120,
                "deletions": 10,
                "url": "https://github.com/Weave-B2B/weave-msa/pull/104",
                "commit_messages": ["TRIP-10 add filter API"],
            }
        ],
        "commits": [
            {
                "repository_id": 101,
                "repo": "Weave-B2B/weave-msa",
                "sha": "abcdef123456",
                "message": "TRIP-10 add filter API",
                "author": "dev1",
                "authored_at": "2026-12-01T11:00:00Z",
                "url": "https://github.com/Weave-B2B/weave-msa/commit/abcdef123456",
            }
        ],
        "worklogs": [
            {
                "issue_key": "TRIP-10",
                "worklog_id": "wl-1",
                "author": "김개발",
                "time_spent_seconds": 28800,
                "time_spent_hours": 8.0,
                "started_at": "2026-12-02T09:00:00Z",
            }
        ],
    })


def test_agent3_activity_probe_collects_jira_and_github_into_snapshot():
    src = _sample_source()
    tools = WorkActivityTools(src, budget=12)
    llm = _SeqFakeLlm([
        ProbeStep(thought="Jira 이슈 검색", action="search_jira_issues", query="접근성 필터"),
        ProbeStep(thought="이슈와 연결된 GitHub 활동 조회", action="find_github_activity_by_issue", key="TRIP-10"),
        ProbeStep(thought="PR 상세 및 변경 파일 조회", action="get_pull_request", repo="Weave-B2B/weave-msa", pull_number=104),
        ProbeStep(thought="충분히 조사함", action="finish", relevant_keys=["TRIP-10"], relevant_prs=["Weave-B2B/weave-msa#104"]),
    ])
    snap = ActivityProbe(llm, tools).run([{"item_id": "item-1", "content": "접근성 필터 추가"}])
    assert len(snap.issues) == 1
    assert snap.issues[0].key == "TRIP-10"
    assert len(snap.pull_requests) == 1
    assert snap.pull_requests[0].ref == "Weave-B2B/weave-msa#104"
    assert snap.pull_requests[0].changed_files == ["change-service/src/main/java/Filter.java"]
    assert any(s.system == "github" for s in snap.sources)


def test_clarifier_activity_candidates_includes_github_pr_when_connected():
    src = _sample_source()
    tools = WorkActivityTools(src, budget=6)
    cands = ActivityCandidates(tools).for_query("접근성 필터")
    refs = {c["ref"] for c in cands}
    assert "TRIP-10" in refs
    assert "Weave-B2B/weave-msa#104" in refs


def test_chat_workflow_github_only_and_hallucination_blocking():
    src = _sample_source()
    llm = _SeqFakeLlm([
        QueryPlan(
            resolved_question="PR #104에서 어떤 파일을 수정했어?",
            required_sources=["github"],
            intent="github_pr_detail",
            initial_github_tools=[
                GithubToolCall(tool="get_pull_request", arguments={"repo": "Weave-B2B/weave-msa", "pull_number": 104}),
            ],
        ),
        AnswerDraft(
            answer="PR #104는 병합되었고 Filter.java를 수정했어요.",
            has_sufficient_evidence=True,
            github_pr_refs=["Weave-B2B/weave-msa#104", "Weave-B2B/weave-msa#999"],  # #999는 환각
            github_commit_refs=["Weave-B2B/weave-msa@deadbeef"],  # 미조회 commit 환각
            requested_visualizations=["github_activity_summary", "github_pr_table"],
        ),
    ])
    req = ChatAnswerRequest(
        project_id="proj-1",
        change_request_id="cr-1",
        actor_member_id="actor-1",
        question="weave-msa PR #104 알려줘",
        analysis_context=ChatAnalysisContext(cr_number="CR-001", title="접근성 필터"),
    )
    res = run_chat_workflow(req, llm, jira_source_override=src)
    assert res.route == "GITHUB_QA"
    assert res.used_github is True
    assert res.used_jira is False
    assert res.grounding_status == "GROUNDED"
    # 환각 #999와 deadbeef는 차단되고 #104만 남음
    assert [c.reference_id for c in res.citations] == ["Weave-B2B/weave-msa#104"]
    assert [p.type for p in res.presentation] == ["github_activity_summary", "github_pr_table"]
    assert res.presentation[0].data["mergedCount"] == 1


def test_chat_workflow_combined_jira_and_github_and_doc_only_skips_github():
    src = _sample_source()
    llm = _SeqFakeLlm([
        QueryPlan(
            resolved_question="접근성 필터 Jira와 GitHub 진행 현황을 함께 알려줘.",
            required_sources=["jira", "github"],
            intent="combined_progress",
            initial_jira_tools=[JiraToolCall(tool="get_jira_issue", arguments={"key": "TRIP-10"})],
            initial_github_tools=[GithubToolCall(tool="find_github_activity_by_issue", arguments={"issue_key": "TRIP-10"})],
        ),
        AnswerDraft(
            answer="Jira와 GitHub를 함께 확인했어요.",
            has_sufficient_evidence=True,
            jira_issue_keys=["TRIP-10"],
            github_pr_refs=["Weave-B2B/weave-msa#104"],
            requested_visualizations=["combined_feature_activity"],
        ),
    ])
    req = ChatAnswerRequest(
        project_id="proj-1",
        change_request_id="cr-1",
        actor_member_id="actor-1",
        question="Jira와 GitHub 개발 진행 상황을 함께 알려줘",
        analysis_context=ChatAnalysisContext(cr_number="CR-001", title="접근성 필터"),
    )
    res = run_chat_workflow(req, llm, jira_source_override=src)
    assert res.route == "COMBINED_QA"
    assert res.used_jira is True
    assert res.used_github is True
    assert any(c.source_type == "JIRA_ISSUE" for c in res.citations)
    assert any(c.source_type == "GITHUB_PR" for c in res.citations)
    assert [p.type for p in res.presentation] == ["combined_feature_activity"]
    assert res.presentation[0].data["merged_pr_count"] == 1


def test_verify_citations_rejects_unretrieved_github_refs():
    res = verify_and_build_citations(
        doc_drafts=[],
        ctx_drafts=[],
        github_pr_refs=["Weave-B2B/weave-msa#777"],
        github_commit_refs=["Weave-B2B/weave-msa@1234567"],
        retrieved_documents=[],
        retrieved_github_prs=[],
        retrieved_github_commits=[],
        analysis_context=ChatAnalysisContext(),
    )
    assert res.verified_github_count == 0
    assert res.rejected_github_count == 2
    assert res.citations == []

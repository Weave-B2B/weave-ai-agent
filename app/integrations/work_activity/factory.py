"""설정에 따라 진행 자료 조회 어댑터를 만든다.

- none: 조회하지 않는다(기본).
- fake: 합성 데이터 fixture (외부 호출 없음).
- backend: 운영용 Backend 대리 조회 어댑터 (사용자 OAuth + 프로젝트 매핑 기반, Jira + GitHub 독립 조합).
- jira: 개발/검증용 Jira Cloud 직접 호출.
"""
import logging

from app.integrations.work_activity.base import WorkActivityError, WorkActivitySource

logger = logging.getLogger(__name__)


def _allowed_weave_projects(settings) -> set[str]:
    raw = getattr(settings, "jira_allowed_weave_project_ids", "") or ""
    return {p.strip().casefold() for p in raw.split(",") if p.strip()}


def _build_jira_source(kind: str, settings, *, project_id: str | None,
                       actor_member_id: str | None) -> WorkActivitySource | None:
    if kind in ("", "none"):
        return None
    if kind == "fake":
        from app.integrations.work_activity.fake import DEFAULT_FIXTURE, FakeWorkActivitySource
        return FakeWorkActivitySource(getattr(settings, "work_activity_fixture", "") or DEFAULT_FIXTURE)
    if kind == "backend":
        from app.integrations.work_activity.backend_jira import build_backend_jira_source
        return build_backend_jira_source(
            base_url=getattr(settings, "change_base_url", ""),
            service_token=getattr(settings, "backend_internal_token", ""),
            actor_member_id=actor_member_id,
            project_id=project_id,
            timeout=getattr(settings, "jira_timeout_sec", 10.0),
        )
    if kind == "jira":
        allowed = _allowed_weave_projects(settings)
        if not allowed:
            logger.warning("JIRA_ALLOWED_WEAVE_PROJECT_IDS가 비어 있어 Jira를 조회하지 않습니다.")
        if (project_id or "").strip().casefold() not in allowed:
            return None
        if not getattr(settings, "jira_direct_enabled", False):
            raise WorkActivityError("unavailable", "Jira 직접 조회가 꺼져 있습니다(JIRA_DIRECT_ENABLED).")
        from app.integrations.work_activity.jira_cloud import JiraCloudSource
        return JiraCloudSource(
            base_url=settings.jira_base_url,
            email=settings.jira_email,
            api_token=settings.jira_api_token,
            projects=settings.jira_projects.split(","),
            sprint_field=settings.jira_sprint_field,
            timeout=settings.jira_timeout_sec,
            site_url=getattr(settings, "jira_site_url", "") or None,
        )
    raise WorkActivityError("unavailable", f"알 수 없는 진행 자료 조회 방식입니다: {kind}")


def _build_github_source(settings, *, project_id: str | None,
                         actor_member_id: str | None) -> WorkActivitySource | None:
    if not getattr(settings, "github_enabled", True):
        return None
    base_kind = (getattr(settings, "work_activity_source", "none") or "none").strip().casefold()
    gh_kind = (getattr(settings, "github_activity_source", "") or "").strip().casefold()
    kind = gh_kind or base_kind
    if kind in ("", "none", "jira"):
        return None
    if kind == "fake":
        from app.integrations.work_activity.fake import DEFAULT_FIXTURE, FakeWorkActivitySource
        return FakeWorkActivitySource(getattr(settings, "work_activity_fixture", "") or DEFAULT_FIXTURE)
    if kind == "backend":
        from app.integrations.work_activity.backend_github import build_backend_github_source
        return build_backend_github_source(
            base_url=getattr(settings, "change_base_url", ""),
            service_token=getattr(settings, "backend_internal_token", ""),
            actor_member_id=actor_member_id,
            project_id=project_id,
            timeout=getattr(settings, "github_timeout_sec", 10.0),
        )
    return None


def build_work_activity_source(settings, *, project_id: str | None = None,
                               actor_member_id: str | None = None) -> WorkActivitySource | None:
    """Jira와 GitHub 연결을 독립적으로 구성한다. 한쪽이 미연결/실패해도 다른 쪽은 유지한다."""
    kind = (getattr(settings, "work_activity_source", "none") or "none").strip().casefold()
    gh_kind = (getattr(settings, "github_activity_source", "") or "").strip().casefold()

    if kind == "fake" and gh_kind in ("", "fake") and getattr(settings, "github_enabled", True):
        return _build_jira_source("fake", settings, project_id=project_id, actor_member_id=actor_member_id)

    jira_err: WorkActivityError | None = None
    github_err: WorkActivityError | None = None
    jira_source: WorkActivitySource | None = None
    github_source: WorkActivitySource | None = None

    try:
        jira_source = _build_jira_source(kind, settings, project_id=project_id, actor_member_id=actor_member_id)
    except WorkActivityError as exc:
        jira_err = exc
        logger.warning("Jira work activity source 구성 실패: %s", exc.message)

    try:
        github_source = _build_github_source(settings, project_id=project_id, actor_member_id=actor_member_id)
    except WorkActivityError as exc:
        github_err = exc
        logger.warning("GitHub work activity source 구성 실패: %s", exc.message)

    if jira_source is not None and github_source is not None:
        from app.integrations.work_activity.composite import CompositeWorkActivitySource
        return CompositeWorkActivitySource(jira_source=jira_source, github_source=github_source)
    if jira_source is not None:
        return jira_source
    if github_source is not None:
        return github_source
    if jira_err is not None and github_err is not None:
        raise jira_err
    if jira_err is not None and gh_kind in ("", "none", "jira"):
        raise jira_err
    return None

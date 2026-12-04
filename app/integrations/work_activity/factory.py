"""설정에 따라 진행 자료 조회 어댑터를 만든다.

- none: 조회하지 않는다(기본).
- fake: 합성 데이터 fixture (외부 호출 없음).
- backend: 운영용 Backend 대리 조회 어댑터 (사용자 OAuth + 프로젝트 매핑 기반).
- jira: 개발/검증용 Jira Cloud 직접 호출. 서버 공용 토큰 하나를 쓰므로 JIRA_DIRECT_ENABLED를 켜고,
  JIRA_ALLOWED_WEAVE_PROJECT_IDS에 적은 Weave 프로젝트의 분석에서만 조회한다.
"""
import logging

from app.integrations.work_activity.base import WorkActivityError, WorkActivitySource

logger = logging.getLogger(__name__)


def _allowed_weave_projects(settings) -> set[str]:
    return {p.strip().casefold() for p in settings.jira_allowed_weave_project_ids.split(",") if p.strip()}


def build_work_activity_source(settings, *, project_id: str | None = None,
                               actor_member_id: str | None = None) -> WorkActivitySource | None:
    """project_id는 분석 중인 Weave 프로젝트 ID, actor_member_id는 실행 주체 ID."""
    kind = (settings.work_activity_source or "none").strip().casefold()
    if kind in ("", "none"):
        return None
    if kind == "fake":
        from app.integrations.work_activity.fake import DEFAULT_FIXTURE, FakeWorkActivitySource
        return FakeWorkActivitySource(settings.work_activity_fixture or DEFAULT_FIXTURE)
    if kind == "backend":
        from app.integrations.work_activity.backend_jira import build_backend_jira_source
        return build_backend_jira_source(
            base_url=settings.change_base_url,
            service_token=settings.backend_internal_token,
            actor_member_id=actor_member_id,
            project_id=project_id,
            timeout=settings.jira_timeout_sec,
        )
    if kind == "jira":
        # 허용 대상 확인이 먼저다. 대상이 아닌 프로젝트의 결과에는 Jira 설정 오류도 남기지 않는다.
        allowed = _allowed_weave_projects(settings)
        if not allowed:
            logger.warning("JIRA_ALLOWED_WEAVE_PROJECT_IDS가 비어 있어 Jira를 조회하지 않습니다.")
        if (project_id or "").strip().casefold() not in allowed:
            return None
        if not settings.jira_direct_enabled:
            raise WorkActivityError("unavailable", "Jira 직접 조회가 꺼져 있습니다(JIRA_DIRECT_ENABLED).")
        from app.integrations.work_activity.jira_cloud import JiraCloudSource
        return JiraCloudSource(base_url=settings.jira_base_url, email=settings.jira_email,
                               api_token=settings.jira_api_token, projects=settings.jira_projects.split(","),
                               sprint_field=settings.jira_sprint_field, timeout=settings.jira_timeout_sec,
                               site_url=getattr(settings, "jira_site_url", "") or None)
    raise WorkActivityError("unavailable", f"알 수 없는 진행 자료 조회 방식입니다: {kind}")

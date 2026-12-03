"""MSA service URLs and legacy monolith/gateway fallback (no network)."""
import httpx
import pytest

from app.core.config import Settings, settings
from app.indexing.backend import build_client as build_ingest
from app.kb.backend_kb import build_client as build_baseline
from app.kb.backend_rates import build_rate_client
from app.services.analysis_result_client import build_client as build_analysis
from app.tools.backend_calc import build_calc_client


@pytest.mark.parametrize(
    "common,project,change,expected_project,expected_change",
    [
        ("http://gateway", "", "", "http://gateway", "http://gateway"),
        ("http://gateway", "http://project", "", "http://project", "http://gateway"),
        ("http://gateway", "", "http://change", "http://gateway", "http://change"),
        ("", "http://project", "http://change", "http://project", "http://change"),
        ("http://gateway", "  ", "  ", "http://gateway", "http://gateway"),
        ("", "", "", "", ""),
    ],
)
def test_service_urls_fallback_independently(common, project, change, expected_project, expected_change):
    cfg = Settings(_env_file=None, backend_base_url=common,
                   backend_project_base_url=project, backend_change_base_url=change)
    assert cfg.project_base_url == expected_project
    assert cfg.change_base_url == expected_change


def test_environment_variable_names(monkeypatch):
    monkeypatch.setenv("BACKEND_BASE_URL", "http://gateway")
    monkeypatch.setenv("BACKEND_PROJECT_BASE_URL", "http://project")
    monkeypatch.setenv("BACKEND_CHANGE_BASE_URL", "http://change")
    cfg = Settings(_env_file=None)
    assert cfg.project_base_url == "http://project"
    assert cfg.change_base_url == "http://change"


@pytest.mark.parametrize(
    "builder,service",
    [(build_ingest, "project"), (build_baseline, "project"),
     (build_rate_client, "project"), (build_analysis, "change"),
     (build_calc_client, "change")],
)
@pytest.mark.parametrize("split", [False, True])
def test_client_builders_use_correct_service(builder, service, split):
    cfg = Settings(_env_file=None,
                   backend_base_url="" if split else "http://gateway",
                   backend_project_base_url="http://project" if split else "",
                   backend_change_base_url="http://change" if split else "",
                   backend_internal_token="test-token")
    client = builder(cfg)
    try:
        assert client._http.base_url.host == (service if split else "gateway")
        assert client._headers["X-Internal-Token"] == "test-token"
    finally:
        client._http.close()


def test_doc_review_source_uses_project(monkeypatch):
    from app.services import doc_review_job
    monkeypatch.setattr(settings, "backend_base_url", "")
    monkeypatch.setattr(settings, "backend_project_base_url", "http://project")
    monkeypatch.setattr(settings, "backend_change_base_url", "http://change")
    monkeypatch.setattr(settings, "backend_internal_token", "test-token")
    seen = []
    original_client = httpx.Client

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"chunks": []})

    def client_factory(**kwargs):
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(doc_review_job.httpx, "Client", client_factory)
    assert doc_review_job.fetch_source("/internal/v1/document-reviews/review/source") == {"chunks": []}
    assert seen[0].url.host == "project"
    assert seen[0].headers["X-Internal-Token"] == "test-token"

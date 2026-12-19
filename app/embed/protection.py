"""One authorized project and one policy revision per vector space."""
import hashlib
import json

from app.agents.mail_dlp import MailHold
from app.agents.outbound_text import Protection
from app.core.config import settings
from app.integrations.mail_ner import REV


class ScopedEmbedder:
    def __init__(self, provider, project):
        self.provider = provider
        self.project = project
        self.dim = provider.dim
        self.model_id = provider.model_id + ":" + revision(project)

    def prepare(self, sections):
        policy = Protection(self.project, "embedding")
        if not sections or len(sections) > 512 or sum(len(t) for _, t in sections) > 512000:
            raise MailHold("BATCH_LIMIT")
        if any(owner != self.project or not t.strip() for owner, t in sections):
            raise MailHold("BATCH_SCOPE")
        return [policy.text(text) for _, text in sections]

    def embed_query(self, texts):
        from app.agents.masking_report import capture, query_status, hold
        try:
            with capture() as query_report:
                safe = self.prepare([(self.project, query) for query in texts])
        except Exception:
            hold()
            raise
        if summary := query_report.summary():
            query_status(summary["status"])
        return getattr(self.provider, "embed_query", self.provider.embed)(safe)


def revision(project):
    policy = Protection(project, "embedding")
    data = json.dumps([project, REV, sorted(policy.terms), "text-v1"], ensure_ascii=False)
    return "dlp-" + hashlib.sha256(data.encode()).hexdigest()


def scoped(provider, project):
    if not settings.protects("embedding", project):
        if isinstance(provider, ScopedEmbedder):
            raise MailHold("PROFILE_MISMATCH")
        return provider
    if isinstance(provider, ScopedEmbedder):
        if provider.project != project or provider.model_id != provider.provider.model_id + ":" + revision(project):
            raise MailHold("PROFILE_MISMATCH")
        return provider
    return ScopedEmbedder(provider, project)


def single_project(rows):
    projects = {s.get("project_id") for s in rows.values()}
    if len(projects) != 1 or not all(projects):
        raise MailHold("PROJECT_SCOPE")
    return projects.pop()

"""Opt-in purpose scopes. No customer text or alias table survives a request."""
import json
import re
from functools import partial
from uuid import uuid4

from app.agents.base import AgentFailure
from app.agents.masking_report import hidden, hold
from app.agents.mail_dlp import MailHold, mask_mail
from app.core.config import settings
from app.integrations.mail_ner import detect
from app.llm.mail_responses import project_terms
from schema.schemas import AgentError

UUID_PATTERN = re.compile(r"(?i)[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
MONEY_KEY = re.compile(r"(?i)(?:amount|salary|cost|margin|price|unit_rate|budget|단가|예산|금액)")
ID_KEYS = {"doc_id", "document_id", "document_version_id", "section_id", "question_id",
           "item_id", "baseline_id", "project_id", "approved_change_ref", "chunk_id",
           "repo", "repo_name", "author", "assignee", "owner", "customer"}


def failure(stage):
    hold()
    return AgentFailure(AgentError(code="UPSTREAM_NOT_READY", stage=stage, retryable=False,
                                   message="외부 전송 정책 또는 개인정보 검사 확인이 필요합니다."))


class Protection:
    def __init__(self, project, purpose):
        self.project = project
        self.purpose = purpose
        self.terms = project_terms(project, settings,
                                   approved_projects=getattr(settings, f"dlp_{purpose}_projects"))
        self.detect = partial(detect, folder=settings.dlp_ner_tls_dir)
        self.aliases = {}
        self.prefix = "ref" + uuid4().hex[:12].translate(str.maketrans("0123456789", "ghijklmnop")) + "_"
        self.cache = {}

    def text(self, text, *, evidence=False):
        if not text.strip():
            return text
        contract = evidence and self.purpose == "agent2"
        cache_key = (text, contract)
        if cache_key not in self.cache:
            try:
                safe = mask_mail("", text, self.terms, self.detect, 6000, analysis=True,
                                 contract=contract)["body"]
            except MailHold as exc:
                # Withhold the entire ambiguous financial field, including numbers.
                # Never reuse this fallback for embedding a document or for risk errors.
                if not evidence or self.purpose not in {"agent2", "agent3"} or str(exc) != "PRICE_REVIEW":
                    raise
                hidden("PRIVATE")
                return "[PRIVATE]"
            self.cache[cache_key] = safe
        return self.cache[cache_key]

    def alias(self, value):
        if value not in self.aliases:
            self.aliases[value] = f"{self.prefix}{len(self.aliases):x}".translate(str.maketrans("0123456789", "ghijklmnop"))
        return self.aliases[value]

    def data(self, value, key="", *, evidence=False):
        if isinstance(value, dict):
            result = {}
            section = "doc_id" in value and "section_id" in value
            comparison = (self.purpose == "agent2" and "kind" in value
                          and ("raw" in value or {"before", "after"} <= value.keys()))
            for k, v in value.items():
                safe_key = k if re.fullmatch(r"[a-zA-Z_]{1,50}", k) else self.text(k)
                if safe_key in result:
                    raise MailHold("KEY_COLLISION")
                # Tool context is clipped at both ends. A snippet may also
                # stop mid-amount before the currency unit. Still check risks.
                clipped = (section and self.purpose == "agent2" and k == "snippet"
                           and isinstance(v, str) and v.rstrip(" \t\n.,，")[-1:].isdigit())
                if clipped or (comparison and k == "context" and isinstance(v, str)):
                    self.text(v, evidence=True)
                    hidden("PRIVATE")
                    result[safe_key] = "[PRIVATE]"
                    continue
                evidence_field = section and (
                    k in {"text", "heading", "quote"} or (self.purpose == "agent2" and k == "snippet"))
                result[safe_key] = self.data(v, k, evidence=evidence_field)
            return result
        if isinstance(value, list):
            return [self.data(v, key) for v in value]
        if value is None or isinstance(value, bool):
            return value
        if MONEY_KEY.search(key) or key in {"rate", "selling_rate", "internal_rate"}:
            hidden("AMOUNT")
            return "[PRIVATE]"
        if not isinstance(value, str):
            return value
        if key in ID_KEYS | {"github_repos", "jira_projects", "key", "ref"} and value:
            return self.alias(value)
        if key in {"refs", "section_refs", "feature_hints"}:
            return ":".join(self.alias(part) for part in value.split(":"))
        value = UUID_PATTERN.sub(lambda m: self.alias(m[0]), value)
        return self.text(re.sub(r"\b[A-Z]{2,8}-[A-Z]-\d{3}-v\d+\.\d+", lambda m: self.alias(m[0]), value), evidence=evidence)

    def prompt(self, user):
        try:
            if self.purpose != "agent2":
                return json.dumps(self.data(json.loads(user)), ensure_ascii=False)
            # Agent 2 embeds JSON blocks in a text prompt. Decode escaped newlines
            # before detection. Do not interpret customer text as prompt syntax.
            result = []
            for line in user.split("\n"):
                if line.startswith('<baseline id="'):
                    line = re.sub(r'(?<=id=")[^"]+', lambda m: self.alias(m[0]), line, count=1)
                if re.fullmatch(r'<baseline id="ref[a-p]+_[a-p]+" as_of="(?:None|\d{4}-\d{2}-\d{2})">', line):
                    result.append(line)
                    continue
                if re.fullmatch(r"</?(?:baseline|request_message|constraints|answers|item|candidates|contract_sections|read_sections|history|focus)>|<steps_left>\d+</steps_left>", line):
                    result.append(line)
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    obj = None
                if isinstance(obj, (list, dict)):
                    result.append(json.dumps(self.data(obj), ensure_ascii=False))
                else:
                    result.append(self.data(line))
            return "\n".join(result)
        except Exception as exc:
            if self.purpose == "agent2":
                from app.agents.agent2.dlp_errors import inspection_error
                raise inspection_error(exc) from None
            raise failure(self.purpose) from None

    def restore(self, parsed):
        # Only structured reference fields may resolve to private identifiers.
        reverse = {v: k for k, v in self.aliases.items()}

        def resolve(value, key=""):
            if isinstance(value, dict):
                return {k: resolve(v, k) for k, v in value.items()}
            if isinstance(value, list):
                return [resolve(v, key) for v in value]
            if isinstance(value, str) and key in ID_KEYS | {"refs", "section_refs", "key", "relevant_keys", "relevant_prs"}:
                return ":".join(reverse.get(part, part) for part in value.split(":"))
            return value

        return type(parsed).model_validate(resolve(parsed.model_dump()))


def guard(project, purpose):
    if not settings.protects(purpose, project):
        return None
    try:
        return Protection(project, purpose)
    except Exception as exc:
        if purpose == "agent2":
            from app.agents.agent2.dlp_errors import Agent2Hold
            from app.llm.mail_responses import DictionaryHold
            if isinstance(exc, DictionaryHold):
                raise Agent2Hold("DLP_DICTIONARY") from None
            if isinstance(exc, MailHold):
                raise Agent2Hold("DLP_PROJECT_POLICY") from None
            raise Agent2Hold("DLP_INSPECTION") from None
        raise failure(purpose) from None


def protect_json(project, user):
    policy = guard(project, "agent3")
    return policy.prompt(user) if policy else user

"""Isolated Responses dispatch with no payload telemetry or provider fallback."""
import json
import logging
from uuid import UUID

import httpx
from pydantic import ValidationError

from app.agents.mail_dlp import MailHold, _normalize, mask_mail
from app.agents.mail_intent import CompanyMailInput, CompanyMailOutput, MailIntentJudgment, MailIntentOutput, SYSTEM
from app.integrations.mail_ner import detect
from app.llm.base import _parse_payload
from app.llm.local import _request_schema
from app.llm.mail_probe import select_probe
from app.llm.openai_responses import OpenAIResponsesLlm

URL = "https://api.openai.com/v1/responses"
MODEL = "gpt-6-luna"
TOOL = "submit_mail_intent"
RETRY = "\n스키마에 맞는 JSON 하나만 출력하세요."


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


class DictionaryHold(MailHold):
    """Keep the existing public mail reason, distinguish configuration internally."""


def project_terms(project, settings, *, inherited=False, approved_projects=None):
    try:
        if not project or str(UUID(project)) != project:
            raise ValueError
        scope = settings.dlp_mail_projects if approved_projects is None else approved_projects
        approved = {str(UUID(p.strip())) for p in scope.split(",") if p.strip()}
        if not inherited and project not in approved:
            raise ValueError
    except (ValueError, AttributeError, TypeError):
        raise MailHold("PROJECT_POLICY_REQUIRED") from None
    try:
        if len(settings.dlp_private_terms) > 131072:
            raise ValueError
        policies = json.loads(settings.dlp_private_terms, object_pairs_hook=_unique)
        if not isinstance(policies, dict):
            raise ValueError
        # Existing explicit policies must keep their dictionary. A new project
        # can inherit the base detectors with no per-project configuration.
        terms = policies.get(project, []) if inherited and project not in approved else policies[project]
        if not isinstance(terms, list) or len(terms) > 64 or any(
            not isinstance(term, str) or not 2 <= len(term.strip()) <= 120 for term in terms
        ):
            raise ValueError
        return terms
    except (ValueError, KeyError, TypeError, RecursionError):
        raise DictionaryHold("PROJECT_POLICY_REQUIRED") from None


def classify_protected(inp, settings, *, transport=None):
    inherited = isinstance(inp, CompanyMailInput) and inp.policy_mode == "ALLOW"
    terms = project_terms(inp.project_id, settings, inherited=inherited)
    model = settings.mail_intent_model or settings.llm_model
    if settings.llm_provider != "openai" or model != MODEL or not settings.llm_api_key:
        raise MailHold("DESTINATION_DENIED")
    probe = select_probe(inp, settings, injected=transport is not None)
    payload = mask_mail(inp.subject, inp.body, terms,
                        lambda value: detect(value, folder=settings.dlp_ner_tls_dir),
                        settings.mail_intent_max_body_chars)
    user = json.dumps(payload, ensure_ascii=False)
    masking_status = ("MASKED" if payload != {"subject": _normalize(inp.subject),
                                               "body": _normalize(inp.body)} else "CHECKED")
    tokens = settings.mail_intent_max_tokens
    schema = _request_schema(MailIntentJudgment, "https://generativelanguage.googleapis.com")

    def guard(request):
        expected = {
            "model": MODEL, "instructions": SYSTEM, "input": expected_input,
            "store": False, "max_output_tokens": tokens,
            "text": {"format": {"type": "json_schema", "name": TOOL, "strict": True, "schema": schema}},
        }
        actual = json.loads(request.content, object_pairs_hook=_unique)
        if (request.method != "POST" or str(request.url) != URL or actual != expected
                or actual["store"] is not False):
            raise MailHold("DISPATCH_DENIED")
        if probe is not None:
            probe.check_input(actual, "" if expected_input == user else RETRY)

    # Use only request-local state. The shared retry logger can include raw
    # provider errors and output, so this route parses and retries locally.
    hooks = {"request": [guard]}
    if probe is not None:
        hooks["response"] = [probe.response]
    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False,
                      timeout=httpx.Timeout(5, connect=2),
                      event_hooks=hooks) as client:
        llm = OpenAIResponsesLlm(model_id=model, api_key=settings.llm_api_key, client=client)
        for expected_input in (user, user + RETRY):
            raw = llm._call(system=SYSTEM, user=expected_input, schema=MailIntentJudgment,
                            tool_name=TOOL, max_tokens=tokens, temperature=0)
            try:
                result = _parse_payload(raw.payload, MailIntentJudgment)
            except (ValidationError, TypeError, ValueError):
                continue
            output = CompanyMailOutput(
                masked_body=payload["body"] if isinstance(inp, CompanyMailInput) and masking_status == "MASKED" else None,
                intent=result.intent, confidence=result.confidence, reason=result.reason.strip(),
                review_required=result.confidence < settings.mail_intent_min_confidence,
                model=f"openai:{model}", masking_status=masking_status,
            )
            if probe is not None:
                probe.validated(output)
            return output
    raise MailHold("OUTPUT_INVALID")

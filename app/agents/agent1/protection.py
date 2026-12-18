"""Request-local outbound copy and exact evidence mapping for Agent 1."""
from dataclasses import dataclass
from datetime import datetime
from functools import partial

import regex

from app.agents.base import AgentFailure
from app.agents.mail_dlp import MailHold, _normalize, mask_mail
from app.integrations.mail_ner import detect
from app.llm.mail_responses import project_terms
from schema.schemas import Agent1Input, AgentError


@dataclass(repr=False)
class Evidence:
    original: str
    masked: str
    boundaries: list[int | None]

    def locate(self, quote: str) -> tuple[int, int] | None:
        quote = quote.strip()
        start = self.masked.find(quote)
        if not quote or start < 0 or self.masked.find(quote, start + 1) >= 0:
            return None
        left, right = self.boundaries[start], self.boundaries[start + len(quote)]
        if left is None or right is None:
            return None
        return left, right


def _original_boundaries(original, offsets):
    # CRLF, combining marks and Hangul jamo may collapse to one codepoint.
    # Never return a position inside a grapheme or generated replacement.
    mapping = {0: 0}
    normalized = []
    pos = 0
    for match in regex.finditer(r"\X", original):
        part = _normalize(match.group())
        normalized.append(part)
        pos += len(part)
        mapping[pos] = match.end()
    if "".join(normalized) != _normalize(original):
        raise MailHold("OFFSET_MISMATCH")
    return [mapping.get(offset) for offset in offsets]


def protect_input(inp: Agent1Input, settings) -> tuple[Agent1Input, Evidence]:
    """Complete every check before dispatch. No raw exception data on failure."""
    try:
        terms = project_terms(inp.context.project_id, settings,
                              approved_projects=settings.dlp_agent1_projects)
        detector = partial(detect, folder=settings.dlp_ner_tls_dir)
        limit = settings.mail_intent_max_body_chars
        offsets = [0]
        safe = mask_mail(inp.subject or "", inp.message_text, terms, detector, limit,
                         body_boundaries=offsets, analysis=True)
        evidence = Evidence(inp.message_text, safe["body"],
                            _original_boundaries(inp.message_text, offsets))

        def clean(text):
            if not text.strip():
                return ""
            return mask_mail("", text, terms, detector, limit, analysis=True)["body"]

        def metadata(message):
            return {"received_at": datetime.fromisoformat(message.received_at).isoformat(),
                    "sender_role": clean(message.sender_role)}

        def note(value):
            if isinstance(value, dict):
                result = {}
                for key, child in value.items():
                    safe_key = clean(key)
                    if safe_key in result:
                        raise MailHold("NOTE_KEY_COLLISION")
                    result[safe_key] = note(child)
                return result
            if isinstance(value, list):
                return [note(child) for child in value]
            if value is None or isinstance(value, bool):
                return value
            if isinstance(value, (float, int)):
                return "[PRIVATE]"
            return clean(value)

        protected = inp.model_copy(update={
            **metadata(inp), "subject": safe["subject"], "message_text": safe["body"],
            "pm_notes": note(inp.pm_notes),
            "answers": [a.model_copy(update={"text": clean(a.text), "question_id": f"Q{i}"})
                        for i, a in enumerate(inp.answers, 1)],
            "thread_context": [m.model_copy(update={**metadata(m), "text": clean(m.text)})
                               for m in inp.thread_context],
            "existing_items": [item.model_copy(update={"text": clean(item.text)})
                               for item in inp.existing_items],
        })
        return protected, evidence
    except Exception:
        from app.agents.masking_report import hold
        hold()
        raise AgentFailure(AgentError(
            stage="agent1", code="UPSTREAM_NOT_READY", retryable=False,
            message="Agent 1 보호 정책 또는 개인정보 검사 확인이 필요합니다.",
        )) from None

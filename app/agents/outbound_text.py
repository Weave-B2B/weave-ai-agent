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
        self.reference_aliases = {}
        self.sent_sections = {}

    # Opt in on a fresh, single-call instance only. No logger or public field.
    collect_financial_hint = False
    financial_hint = None

    def text(self, text, *, evidence=False, _slot="OTHER", approved=False, bound=False):
        if not text.strip():
            return text
        contract = evidence and self.purpose == "agent2"
        if contract:
            from app.agents.agent2.financial_context import compensation_review
            if len(text) > 6000:
                raise MailHold("INPUT_LIMIT")
            if compensation_review(text):
                raise MailHold("FINANCIAL_REVIEW")
        # These exceptions require the complete source, not a request, heading
        # or an arbitrary excerpt. Do not share an approved result across slots.
        if contract and bound and _slot in {"text", "snippet", "clipped"}:
            from app.agents.agent2.financial_context import protect_context
            contextual = protect_context(text, self.terms, self.detect)
            if contextual is not None:
                return contextual
        cache_key = (text, contract, approved)
        if cache_key not in self.cache:
            try:
                detector = self.detect
                if self.purpose == "agent2":
                    from app.agents.agent2.financial_guard import extra_span, verify_payment
                    span = extra_span(text)
                    if span:
                        def detector(value):
                            return [*self.detect(value), span]
                safe = mask_mail("", text, self.terms, detector, 6000, analysis=True,
                                 contract=contract)["body"]
            except MailHold as exc:
                if (self.purpose == "agent2" and self.collect_financial_hint is True
                        and exc.args == ("FINANCIAL_REVIEW",)):
                    try:
                        from app.agents.agent2.financial_hint import describe
                        self.financial_hint = describe(text, _slot, evidence, error=exc)
                    except Exception:
                        # A broken observer can never replace the original hold.
                        self.financial_hint = ("OTHER", "UNKNOWN")
                # Withhold the entire ambiguous financial field, including numbers.
                # Never reuse this fallback for embedding a document or for risk errors.
                if self.purpose == "agent2" and str(exc) == "PRICE_REVIEW":
                    from app.agents.agent2.financial_guard import payment_label
                    if payment_label(text):
                        raise
                if not evidence or self.purpose not in {"agent2", "agent3"} or str(exc) != "PRICE_REVIEW":
                    raise
                hidden("PRIVATE")
                return "[PRIVATE]"
            if self.purpose == "agent2":
                verify_payment(text, safe, span, approved=contract and approved)
            if contract:
                from app.agents.agent2.financial_context import hide_pay_tracker
                safe = hide_pay_tracker(safe)
            self.cache[cache_key] = safe
        return self.cache[cache_key]

    def alias(self, value):
        if value not in self.aliases:
            self.aliases[value] = f"{self.prefix}{len(self.aliases):x}".translate(str.maketrans("0123456789", "ghijklmnop"))
        return self.aliases[value]

    def _quote_reference(self, match):
        # Terminate aliases explicitly so truncating a longer token cannot
        # accidentally cite another reference with a shorter alias.
        alias = self.alias(match[2]) + "_"
        self.reference_aliases[alias] = match[2]
        return match[1] + alias

    @staticmethod
    def _search_rows(history):
        # Object identities are local to this decoded, server-labelled line.
        return frozenset(
            id(row) for step in history
            if isinstance(step, dict) and step.get("action") in ("search_docs", "find_same_items")
            and isinstance(step.get("result"), dict)
            and isinstance(step["result"].get("results"), list)
            for row in step["result"]["results"] if isinstance(row, dict)
        )

    def _check_source(self, row, field):
        """Validate server-labelled evidence before any model can see the row."""
        from app.agents.agent2.dlp_errors import Agent2Hold
        from app.agents.agent2.financial_context import check_provenance, check_related_pay

        doc, sec, text = row.get("doc_id"), row.get("section_id"), row.get(field)
        if not all(isinstance(x, str) and x.strip() for x in (doc, sec, text)):
            raise Agent2Hold("DLP_SECTION_SCOPE")
        versions = getattr(self, "approved_versions", None)
        approved = getattr(self, "approved_sections", ())
        ref = (doc, sec, text)
        if versions is None:
            # A legacy read-only view can still alias a previously approved
            # body. Lacking a version it cannot opt into financial exceptions.
            if ref not in approved:
                raise Agent2Hold("DLP_SECTION_SCOPE")
            check_provenance(row, self.project, None)
            check_related_pay(row, text)
            return
        if field == "snippet" and ref not in versions:
            # Search results may be prefixes or a withheld placeholder. Only
            # bind the identifier here. Never promote a prefix to a full row.
            matches = [k for k in versions if k[:2] == (doc, sec)
                       and (text == "[PRIVATE]" or k[2].startswith(text))]
            if len(matches) != 1:
                raise Agent2Hold("DLP_SECTION_SCOPE")
            ref = matches[0]
        version = versions.get(ref)
        if ref not in approved or not version:
            raise Agent2Hold("DLP_SECTION_SCOPE")
        check_provenance(row, self.project, version)
        check_related_pay(row, ref[2])

    def data(self, value, key="", *, evidence=False, section_line=False, approved=False,
             search_rows=frozenset(), bound=False):
        if self.purpose == "agent2":
            from app.agents.agent2.financial_guard import check_cells, check_fields, check_hidden
            financial_key = MONEY_KEY.search(key) is not None or key in {
                "rate", "selling_rate", "internal_rate"
            }
            if financial_key:
                check_hidden(value)
            if isinstance(value, dict):
                if section_line and "text" in value:
                    self._check_source(value, "text")
                if id(value) in search_rows and "snippet" in value:
                    self._check_source(value, "snippet")
                check_fields(value)
                # A child key must not lose its parent's financial classification.
                # No schema has been approved for monetary objects. Lists recurse
                # with the original key and reach this same check per element.
                if financial_key:
                    raise MailHold("PRICE_REVIEW")
            elif isinstance(value, list):
                check_cells(value)
        if isinstance(value, dict):
            result = {}
            section = "doc_id" in value and "section_id" in value
            comparison = (self.purpose == "agent2" and "kind" in value
                          and ("raw" in value or {"before", "after"} <= value.keys()))
            body_bound = False
            for k, v in value.items():
                if self.purpose == "agent2":
                    if comparison and k in {"raw", "before", "after"}:
                        check_hidden(v)
                        if value.get("kind") == "amount" and v is not None:
                            if isinstance(v, str):
                                self.text(v, evidence=True, _slot="comparison")
                            hidden("AMOUNT")
                            result[k] = "[PRIVATE]"
                            continue
                safe_key = k if re.fullmatch(r"[a-zA-Z_]{1,50}", k) else self.text(k)
                if safe_key in result:
                    raise MailHold("KEY_COLLISION")
                source_field = (section_line and k == "text") or (id(value) in search_rows and k == "snippet")
                complete = (source_field and section
                            and all(isinstance(value.get(field), str) for field in ("doc_id", "section_id", k))
                            and (value["doc_id"], value["section_id"], v) in getattr(self, "approved_sections", ()))
                bound_here = False
                if complete and self.purpose == "agent2":
                    ref = (value["doc_id"], value["section_id"], v)
                    version = getattr(self, "approved_versions", {}).get(ref)
                    from app.agents.agent2.financial_context import valid_row
                    in_scope = (bool(version) and value.get("project_id", self.project) == self.project
                                and value.get("doc_version", version) == version)
                    bound_here = in_scope and valid_row(value, k)
                    if k == "text":
                        body_bound = section_line and in_scope and valid_row(value, k, citation=True)
                # Tool context is clipped at both ends. A snippet may also
                # stop mid-amount before the currency unit. Still check risks.
                clipped = (section and self.purpose == "agent2" and k == "snippet"
                           and isinstance(v, str) and v.rstrip(" \t\n.,，")[-1:].isdigit())
                if clipped or (comparison and k == "context" and isinstance(v, str)):
                    self.text(v, evidence=True, _slot="clipped" if clipped else "comparison",
                              bound=clipped and bound_here)
                    hidden("PRIVATE")
                    result[safe_key] = "[PRIVATE]"
                    continue
                evidence_field = section and (
                    k in {"text", "heading", "quote"} or (self.purpose == "agent2" and k == "snippet"))
                result[safe_key] = self.data(v, k, evidence=evidence_field, approved=complete and k == "text",
                                             search_rows=search_rows, bound=bound_here)
            if body_bound and isinstance(result.get("text"), str):
                ids = result["doc_id"], result["section_id"]
                if ids == (self.aliases.get(value["doc_id"]), self.aliases.get(value["section_id"])):
                    self.sent_sections.setdefault(ids, set()).add(result["text"])
            return result
        if isinstance(value, list):
            if self.purpose == "agent2" and key in {"score", "priority_rank"}:
                raise MailHold("PRICE_REVIEW")
            return [self.data(v, key, section_line=section_line and isinstance(v, dict),
                              search_rows=search_rows) for v in value]
        if value is None or isinstance(value, bool):
            return value
        if MONEY_KEY.search(key) or key in {"rate", "selling_rate", "internal_rate"}:
            hidden("AMOUNT")
            return "[PRIVATE]"
        if not isinstance(value, str):
            if self.purpose == "agent2" and not (
                key == "priority_rank" and type(value) is int and 0 <= value <= 100
                or key == "score" and 0 <= value <= 1
            ):
                raise MailHold("PRICE_REVIEW")
            return value
        if key in ID_KEYS | {"github_repos", "jira_projects", "key", "ref"} and value:
            return self.alias(value)
        if key in {"refs", "section_refs", "feature_hints"}:
            return ":".join(self.alias(part) for part in value.split(":"))
        source = value
        value = UUID_PATTERN.sub(lambda m: self.alias(m[0]), value)
        if evidence and self.purpose == "agent2":
            # A quote reference next to a price can hide the entire section.
            # Alias only the explicit short reference, never an arbitrary number.
            value = re.sub(r"(견적서[ \t]+)(Q-[0-9]{1,4})(?=$|[ \t\n)]|과|와|의|에|를|을)",
                           self._quote_reference, value)
        value = re.sub(r"\b[A-Z]{2,8}-[A-Z]-\d{3}-v\d+\.\d+", lambda m: self.alias(m[0]), value)
        return self.text(value, evidence=evidence, _slot=key, approved=approved,
                         bound=bound and value == source)

    def _read_refs(self, rows, protected):
        """Use only the current server-built read view. Never create aliases here."""
        refs = {}
        approved = getattr(self, "approved_sections", frozenset())
        for row, safe in zip(rows, protected, strict=True):
            if not isinstance(row, dict):
                continue
            doc, sec, text = row.get("doc_id"), row.get("section_id"), row.get("text")
            if not all(isinstance(v, str) and v.strip() for v in (doc, sec, text)):
                continue
            if ":" in doc or ":" in sec or (doc, sec, text) not in approved:
                continue
            d, s = self.aliases.get(doc), self.aliases.get(sec)
            if not d or not s or (d, s) != (safe.get("doc_id"), safe.get("section_id")):
                continue
            refs[f"{doc}:{sec}"] = f"{d}:{s}"
        return refs

    @staticmethod
    def _protect_read_history(history, protected, refs):
        # The normal DLP scan has already processed every value, including these
        # references. Never convert arbitrary "read" fields into restorable IDs.
        def resolve(ref):
            if not isinstance(ref, str) or ref not in refs:
                raise MailHold("INVALID_STRUCTURE")
            return refs[ref]

        for step, safe in zip(history, protected, strict=True):
            if not isinstance(step, dict):
                continue
            result = step.get("result")
            if not isinstance(result, dict) or "read" not in result:
                continue
            if refs is None or step.get("action") != "get_section":
                raise MailHold("INVALID_STRUCTURE")
            value = result["read"]
            safe["result"]["read"] = ([resolve(v) for v in value]
                                      if isinstance(value, list) else resolve(value))

    def prompt(self, user):
        self.financial_hint = None
        try:
            if self.purpose != "agent2":
                return json.dumps(self.data(json.loads(user)), ensure_ascii=False)
            # Agent 2 embeds JSON blocks in a text prompt. Decode escaped newlines
            # before detection. Do not interpret customer text as prompt syntax.
            from app.agents.agent2.financial_guard import strict_pairs
            result = []
            lines = user.split("\n")
            read_refs = {}
            for i, line in enumerate(lines):
                origins = getattr(self, "line_origins", ())
                if self.collect_financial_hint is True:
                    self.origin = origins[i] if i < len(origins) else "OTHER"
                if line.startswith('<baseline id="'):
                    line = re.sub(r'(?<=id=")[^"]+', lambda m: self.alias(m[0]), line, count=1)
                if re.fullmatch(r'<baseline id="ref[a-p]+_[a-p]+" as_of="(?:None|\d{4}-\d{2}-\d{2})">', line):
                    result.append(line)
                    continue
                if re.fullmatch(r"</?(?:baseline|request_message|constraints|answers|item|candidates|contract_sections|read_sections|history|focus)>|<steps_left>\d+</steps_left>", line):
                    result.append(line)
                    continue
                try:
                    obj = json.loads(line, object_pairs_hook=strict_pairs)
                except ValueError:
                    if line.lstrip().startswith(("{", "[", '"')):
                        raise MailHold("INVALID_STRUCTURE") from None
                    obj = None
                if isinstance(obj, (list, dict)):
                    section_line = (isinstance(obj, list) and i < len(origins) and origins[i] == "SECTION")
                    previous = lines[i - 1] if i else None
                    history = i < len(origins) and origins[i] == "HISTORY"
                    trusted = history and previous == "<history>"
                    hits = self._search_rows(obj) if trusted and isinstance(obj, list) else frozenset()
                    protected = self.data(obj, section_line=section_line, search_rows=hits)
                    if section_line and previous == "<read_sections>":
                        read_refs = self._read_refs(obj, protected)
                    if isinstance(obj, list) and (previous == "<history>" or history):
                        self._protect_read_history(obj, protected, read_refs if trusted else None)
                    result.append(json.dumps(protected, ensure_ascii=False))
                elif obj is not None:
                    raise MailHold("INVALID_STRUCTURE")
                else:
                    result.append(self.data(line))
            return "\n".join(result)
        except Exception as exc:
            if self.purpose == "agent2":
                from app.agents.agent2.dlp_errors import Agent2Hold, inspection_error
                if isinstance(exc, Agent2Hold):
                    raise
                if (self.collect_financial_hint is True and self.financial_hint is None
                        and isinstance(exc, MailHold) and exc.args == ("FINANCIAL_REVIEW",)):
                    # Structural guards can reject before Protection.text is called.
                    try:
                        from app.agents.agent2.financial_hint import tagged_rule
                        self.financial_hint = ("OTHER", tagged_rule(exc) or "UNKNOWN")
                    except Exception:
                        self.financial_hint = ("OTHER", "UNKNOWN")
                raise inspection_error(exc) from None
            raise failure(self.purpose) from None

    def _check_quote(self, value, quote, *, single_basis=False):
        from app.agents.agent2.dlp_errors import Agent2Hold, UnverifiedCitation

        pair = value.get("doc_id"), value.get("section_id")
        texts = self.sent_sections.get(pair, ())
        if not quote.strip() or len(texts) != 1:
            raise Agent2Hold("DLP_INSPECTION")
        if not any(quote in text for text in texts):
            # Keep unknown aliases, identifiers, placeholders and malformed
            # evidence on the hard-stop path. Reject the quoted prose too.
            if (single_basis and value.get("role") == "basis" and value.get("match_type") == "direct"
                    and re.fullmatch(r"[가-힣][가-힣 .,。!?]*", quote)):
                raise UnverifiedCitation()
            raise Agent2Hold("DLP_INSPECTION")
        # Don't accept even a fragment of a withheld amount or identifier.
        token = (r"\[(?:PRIVATE|PERSON|EMAIL|PHONE|ADDRESS|[A-Z_]+_\d+)\]|"
                 + re.escape(self.prefix) + r"[a-p]+_?")
        for body in texts:
            marks = tuple(re.finditer(token, body))
            pos = body.find(quote)
            while pos >= 0:
                end = pos + len(quote)
                for mark in marks:
                    if mark.end() <= pos or mark.start() >= end:
                        continue
                    if (mark[0] not in self.reference_aliases or mark.start() < pos or mark.end() > end
                            or not re.search(r"견적서[ \t]+$", body[pos:mark.start()])):
                        raise Agent2Hold("DLP_INSPECTION")
                pos = body.find(quote, pos + 1)

    def restore(self, parsed):
        # Generic identifiers can only be restored in structured fields.
        reverse = {v: k for k, v in self.aliases.items()}
        payload = parsed.model_dump()
        single = None
        if self.purpose == "agent2" and isinstance(payload, dict):
            evidence = payload.get("evidence")
            if (isinstance(evidence, list) and len(evidence) == 1
                    and payload.get("label") in ("in_scope", "out_of_scope")
                    and payload.get("sufficient") is True and payload.get("next_queries") == []
                    and payload.get("approved_change_ref") is None and payload.get("question") is None):
                single = evidence[0]

        def resolve(value, key=""):
            if isinstance(value, dict):
                resolved = {k: resolve(v, k) for k, v in value.items()}
                # Only reattach Q references from a verbatim citation of a sent
                # section. Never expand generic identifiers or monetary tokens.
                quote = value.get("quote")
                if self.purpose == "agent2" and isinstance(quote, str) and "section_id" in value:
                    self._check_quote(value, quote, single_basis=value is single)
                if self.reference_aliases and isinstance(quote, str) and self.prefix in quote:
                    ids = (value.get("doc_id"), value.get("section_id"))
                    if quote and any(quote in text for text in self.sent_sections.get(ids, ())):
                        resolved["quote"] = re.sub(
                            self.prefix + r"[a-p]+_",
                            lambda m: self.reference_aliases.get(m[0], m[0]), quote)
                return resolved
            if isinstance(value, list):
                return [resolve(v, key) for v in value]
            if isinstance(value, str) and key in ID_KEYS | {"refs", "section_refs", "key", "relevant_keys", "relevant_prs"}:
                return ":".join(reverse.get(part, part) for part in value.split(":"))
            return value

        return type(parsed).model_validate(resolve(payload))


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

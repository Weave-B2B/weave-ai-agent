"""Conservative checks on verified Korean excerpts, local to protected Agent 2."""
import re

from app.tools import doc_tools

_NEGATIVE = re.compile(r"하지(?:않|못)|하지아니|하지말|제외|불가|미지원|범위(?:외|밖)")
_EXCEPTION = re.compile(r"^[.!?。;]*(?:단[,，]|다만[,，]?|단서[:：])([^.!?。;]+)")
_GENERIC = {"기능", "추가", "요청", "지원", "적용", "제외", "포함", "한다", "한다는", "범위"}


def _related(exception, request):
    # Keep a valid positive quote when an adjacent exception names a
    # different feature. If the exception has no subject, abstain.
    subject = _NEGATIVE.split(exception, 1)[0]
    subject = re.sub(r"(?:은|는|이|가|을|를|에|에서)$", "", subject)
    terms = {re.sub(r"(?:은|는|을|를)$", "", word) for word in
             re.findall(r"[가-힣A-Za-z0-9]+", request)} - _GENERIC
    return not subject or not terms or subject.casefold() in "".join(request.split()).casefold() or any(
        t and t.casefold() in subject.casefold() for t in terms
    )


# Veto only a direct contradiction on the same explicit subject.
# Other roles and change orders need their own interpretation.
_DIRECT_SCOPE = re.compile(
    r"(?P<topic>[가-힣A-Za-z0-9]{2,36}?)(?:은|는|이|가)"
    r"(?P<claim>포함하지않는다|포함한다|제외한다|지원하지않는다|지원한다)"
)
_ADD_REQUEST = re.compile(
    r"(?P<topic>[가-힣A-Za-z0-9]{2,36}?)(?:을|를)?추가(?:요청)?[.!?。]?"
)


def _contradicts(quote, request, label):
    target = _ADD_REQUEST.fullmatch("".join(request.split()))
    if target is None:
        return False
    parts = re.split(r"[.!?。;]+", quote.rstrip(".!?。;"))
    if not parts or len(parts) > 2:
        return False
    if len(parts) == 2:
        exception = re.fullmatch(r"(?:단[,，]|다만[,，]?)(.+)", parts[1])
        if exception is None:
            return False
        parts[1] = exception[1]
    # Prefer a named exception over the general clause.
    for part in reversed(parts):
        assertion = _DIRECT_SCOPE.fullmatch(part)
        if assertion and assertion["topic"] == target["topic"]:
            positive = assertion["claim"] in {"포함한다", "지원한다"}
            return positive != (label == "in_scope")
    return False


def consistent(ev, project, request, label):
    row = doc_tools.sections().get((ev["doc_id"], ev["section_id"]))
    if not row or row.get("project_id") != project or any(
        not row.get(k) or row[k] != ev[k]
        for k in ("doc_id", "section_id", "doc_version", "extraction_version")
    ):
        return False
    flat = "".join(row["text"].split())
    quote = "".join(ev["quote"].split())
    if not quote or quote not in flat:
        return False
    if (label in {"in_scope", "out_of_scope"} and ev.get("role") == "basis"
            and ev.get("match_type") == "direct" and _contradicts(quote, request, label)):
        return False
    if label not in {"in_scope", "approved_change"}:
        return True
    # A repeated fragment cannot select a permissive occurrence by position.
    start = flat.find(quote)
    while start >= 0:
        suffix = flat[start + len(quote):]
        # Include predicates cut in the middle, even if the quoted part
        # stops before the verb. Never borrow a negation from another sentence.
        tail = re.split(r"[.!?。;]", suffix, maxsplit=1)[0]
        if re.match(r"^(?:포함|지원|제공|구성|적용)?하지(?:않|못|아니|말)", tail):
            return False
        if any(m.start() < len(quote) < m.end() for m in _NEGATIVE.finditer(quote + tail)):
            return False
        if _NEGATIVE.match(suffix):
            return False
        condition = _EXCEPTION.match(suffix)
        if condition and _NEGATIVE.search(condition[1]) and _related(condition[1], request):
            return False
        start = flat.find(quote, start + 1)
    return True

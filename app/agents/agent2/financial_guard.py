"""Additional Agent 2 checks. Normalized copies are only used to reject."""
from datetime import date
import re
import unicodedata

from app.agents.mail_dlp import MailHold, _DOC_FEATURE, _normalize, _risk

_LABEL = re.compile(r"잔금|중도금|착수금|지급액")
_EXACT = re.compile(r"\s*(?:잔금|중도금|착수금|지급액)(?:은|는|이|가)?\s*[:=]?\s*"
                    r"(?P<amount>[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})\s*")
_SENSITIVE = ("원가", "마진", "이익률", "급여", "월급", "연봉", "인건비", "계좌번호",
              "카드번호", "결제정보", "입금계좌", "기밀문서", "세금계산서", "거래명세서",
              "대외비", "외부전송금지", "반출불가", "내부단가", "인력별단가")
_ENGLISH = ("payroll", "salary", "creditcard", "bankaccount", "profitmargin", "taxinvoice")
_KOREAN_NUMBER = re.compile(r"[일이삼사오육칠팔구십백천만억조]{1,24}[십백천만억조]")
_TOKEN = re.compile(r"\[(?:AMOUNT|UNIT_PRICE)_[0-9]+\]")
_RATIO = re.compile(r"(?<![\d.,-])(?:100|[0-9]{1,2})(?:\.[0-9]{1,2})?\s*%")


def compact(text):
    return unicodedata.normalize("NFKC", "".join(text.split())).casefold()


def _financial_hold(reason):
    # Only constant internal tags. Keep MailHold type, args and public mapping.
    error = MailHold("FINANCIAL_REVIEW")
    error._a2_rule = reason
    return error


# Separate only the colliding boundary. Other matches in this field still count.
_BOUNDARY = re.compile(
    r"(?<![가-힣A-Za-z0-9])(?:회원[ \t]+가입|고객지원[ \t]+가이드|지원[ \t]+가능)(?![가-힣A-Za-z0-9])"
)


def check_spacing(text):
    folded = unicodedata.normalize("NFKC", text)
    dense = compact(text)
    # Preserve existing matches first. An additional OCR match may span
    # whitespace, but never join arbitrary text from different documents.
    for term in _SENSITIVE:
        if term == "원가":
            separated = _BOUNDARY.sub(lambda m: re.sub(r"[ \t]+", "|", m[0]), folded)
            if re.search(r"원\s+가", separated):
                raise _financial_hold("COMPACT_MATCH")
            if "원가" not in compact(separated):
                continue
        if term in {"세금계산서", "거래명세서"} and _DOC_FEATURE.fullmatch(folded.strip()):
            continue
        if term in dense and (term not in folded or term in {"내부단가", "인력별단가"}):
            raise _financial_hold("COMPACT_MATCH")
    if any(word in dense for word in _ENGLISH):
        raise _financial_hold("COMPACT_MATCH")
    if re.search(r"(?:계좌|입금처)[:=]?(?:[가-힣]{2,9})?[0-9.-]{6,}", dense):
        raise MailHold("ACCOUNT")


def payment_label(text):
    return _LABEL.search(compact(text)) is not None


def extra_span(text):
    original = _normalize(text)
    if len(original) > 6000:
        raise MailHold("INPUT_LIMIT")
    _risk(original)
    check_spacing(original)
    if not payment_label(original):
        return None
    if unicodedata.normalize("NFKC", original) != original and re.search(r"\d", compact(original)):
        raise MailHold("PRICE_REVIEW")
    currencies = {code for code, pattern in (
        ("KRW", r"₩|krw|[0-9만천억]\s*원"), ("USD", r"usd|달러|[$]"), ("EUR", r"eur|유로|€")
    ) if re.search(pattern, unicodedata.normalize("NFKC", original), re.I)}
    if len(currencies) > 1 or _TOKEN.search(original):
        raise MailHold("PRICE_REVIEW")
    match = _EXACT.fullmatch(original)
    if match:
        return (*match.span("amount"), "AMOUNT_1")
    return None


_CLAUSE = re.compile(
    r"(?:제[1-9][0-9]{0,2}조 )?잔금 "
    r"(?P<price>[1-9][0-9]{0,2}(?:,[0-9]{3}){0,3}만?원)"
    r"(?:, 검수 후 [1-9][0-9]?일 이내|, 지급일 (?P<day>20[0-9]{2}-[0-9]{2}-[0-9]{2})"
    r"| \((?:100|[1-9][0-9]?)%\))?"
)


def _confirmed_clause(original, safe):
    m = _CLAUSE.fullmatch(original)
    if not m:
        return False
    if m["day"]:
        try:
            date.fromisoformat(m["day"])
        except ValueError:
            return False
    a, b = m.span("price")
    return safe == original[:a] + "[AMOUNT_1]" + original[b:]


def verify_payment(original, safe, span, *, approved=False):
    if not payment_label(original):
        return
    if span:
        # A partial NER/dictionary overlap, suffix truncation or inconsistent
        # coordinates must never release even a fragment of a newly added span.
        a, b, _ = span
        value = _normalize(original)
        if safe != value[:a] + "[AMOUNT_1]" + value[b:]:
            raise MailHold("PRICE_REVIEW")
    if approved and not span and _confirmed_clause(original, safe):
        return
    rest = _TOKEN.sub("", safe)
    if _TOKEN.search(safe) and not _TOKEN.search(original):
        rest = _RATIO.sub("", rest)
    folded = compact(rest)
    if re.search(r"\d|[₩$€]|krw|usd|eur", folded) or _KOREAN_NUMBER.search(folded):
        raise MailHold("PRICE_REVIEW")


def strict_pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise MailHold("DUPLICATE_KEY")
    return obj


def check_fields(fields):
    # Dictionary order is not a reading direction. Only a complete pair
    # of prose fields can disambiguate a word boundary. Lists keep their order.
    check_cells(fields.keys())
    independent = set(fields) == {"heading", "body"} and all(
        isinstance(v, str) for v in fields.values()
    )
    if independent:
        check_cells((fields["heading"], fields["body"]), prose=True)
        check_cells((fields["body"], fields["heading"]), prose=True)
    else:
        check_cells(fields.values())


def check_cells(values, *, prose=False):
    prose_boundary = prose and any(
        m.start() < len(values[0]) < m.end()
        for m in _BOUNDARY.finditer(" ".join(values))
    )
    cells = [compact(v) for v in values if isinstance(v, str)]
    if any(re.search(r"(?:잔금|중도금|착수금|지급액)(?:은|는|이|가)?[:=]?$", v) for v in cells):
        raise MailHold("PRICE_REVIEW")
    # Only join short cell fragments for a deny-only test, never for masking.
    fragments = ""
    for cell in cells:
        if not cell:
            continue
        for label in ("잔금", "중도금", "착수금", "지급액"):
            if any(fragments.endswith(label[:i]) and cell.startswith(label[i:])
                   for i in range(1, len(label))):
                raise MailHold("PRICE_REVIEW")
        for term in _SENSITIVE:
            if term == "원가" and prose_boundary:
                continue
            if any(fragments.endswith(term[:i]) and cell.startswith(term[i:])
                   for i in range(1, len(term))):
                raise _financial_hold("CELL_JOIN")
        fragments = (fragments + cell)[-8:]


def check_hidden(value):
    """A structured price key must not downgrade mixed high-risk content."""
    if isinstance(value, str):
        try:
            extra_span(value)
        except MailHold as exc:
            if exc.args == ("FINANCIAL_REVIEW",) and not hasattr(exc, "_a2_rule"):
                exc._a2_rule = "HIDDEN_VALUE"
            raise
    elif isinstance(value, list):
        check_cells(value)
        for part in value:
            check_hidden(part)
    elif isinstance(value, dict):
        for key, part in value.items():
            check_hidden(key)
            check_hidden(part)

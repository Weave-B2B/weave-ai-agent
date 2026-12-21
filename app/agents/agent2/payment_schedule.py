"""Strict three-stage schedule grammar for approved, full Agent 2 evidence."""
from datetime import date
import re
import unicodedata

from app.agents import mail_dlp as mail
from app.agents.agent2.financial_guard import extra_span, verify_payment

_GAP = r"[ \t\n|]+"
_WS = r"[ \t\n]+"
_KRW = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3}|[1-9][0-9]{0,11})[ \t]*만?원"
_AMOUNT = re.compile(r"(?<![\d.,+~/-])" + _KRW + r"(?![\d.,]*\d)")
_LAB = re.compile(r"착수금|중도금|잔금|지급액")
_ROW = re.compile(
    rf"(?<!\w)(착수금|중도금|잔금){_GAP}(?P<ratio>[1-9][0-9]?)[ \t]*%{_GAP}"
    rf"(?P<price>{_KRW}){_GAP}M[ \t]*(?P<stage>[1-9]){_WS}"
    rf"(?:(?:기준선|계획서|설계|산출물|검수|시제품|MVP(?:{_WS}후보)?)(?:{_WS}서면)?{_WS}승인"
    rf"|인수확인서(?:{_WS}및{_WS}인계)?|검수{_WS}완료|인수{_WS}완료)"
    rf"(?:[ \t\n]*\([ \t]*계획{_WS}(?P<day>[01][0-9]/[0-3][0-9])[ \t]*\))?"
    r"(?=$|[ \t\n|,.;])"
)
_HEADER = re.compile(
    rf"단계{_GAP}비율{_GAP}공급가액{_GAP}청구{_WS}선행{_WS}조건"
    r"(?:[ \t|\n]+(?::-{3,}:?|-{3,}:?)(?:[ \t|\n]+:?-{3,}:?){3})?[ \t|\n]*\Z"
)
# Only a typed contract article and/or short clause locator may precede the
# recognized totals or table. Remove a locator from the outgoing copy.
_ARTICLE = re.compile(
    r"\A[ \t\n|]*(?:#{1,4}[ \t]+)?(?:제[ \t]*(?P<number>[1-9][0-9]{0,2})[ \t]*조[ \t.]+)?"
    r"계약[ \t]*대금[ \t]+및[ \t]+청구(?=$|[ \t\n|])"
)
_LOCATOR = re.compile(r"[ \t\n|]*(?P<ref>C-[0-9]{2,3}|\(C-[0-9]{2,3}\))(?=$|[ \t\n|])")
_TOTAL = re.compile(
    rf"(?:고정가 도급\. *)?(?:최초 )?공급가액 {_KRW}"
    rf"(?:, *부가세 {_KRW}, *합계 {_KRW})?\.?"
    r"(?: *최초 (?:IN )?기능의 시정은 고정가에 포함한다\.)?"
    r"(?: *변경분은 서면 합의 및 개별 검수 이후 별도 청구한다\.)?"
)


def _inspect(text):
    if "착수금" not in text:
        return "NO_SCHEDULE", None
    if _LAB.findall(text) != ["착수금", "중도금", "잔금"]:
        return "LABELS", None
    rows = list(_ROW.finditer(text))
    if len(rows) != 3:
        return "ROWS", None
    if sum(int(row["ratio"]) for row in rows) != 100:
        return "PERCENT", None
    if not rows[0]["stage"] < rows[1]["stage"] < rows[2]["stage"]:
        return "ORDER", None
    before = text[:rows[0].start()]
    article = _ARTICLE.match(before)
    start = article.end() if article else 0
    locator = _LOCATOR.match(before, start)
    if locator:
        if locator["ref"].startswith("(") and not (article and article["number"]):
            return "PREFIX", None
        start = locator.end()
    # Normalize only the comparison copy of the header. Never change offsets.
    prefix = _HEADER.sub("", before[start:]).strip(" \t\n|")
    if prefix and not _TOTAL.fullmatch(re.sub(r"[ \t\n]+", " ", prefix)):
        return "PREFIX", None
    for a, b in zip(rows, rows[1:]):
        if text[a.end():b.start()].strip(" \n\t|,;."):
            return "GAP", None
    if text[rows[-1].end():].strip(" \n\t|."):
        return "SUFFIX", None
    amounts = [m.span() for m in _AMOUNT.finditer(text)]
    if amounts[-3:] != [row.span("price") for row in rows]:
        return "PRICE", None
    metadata, private = [], []
    if article and article["number"]:
        metadata.append(article.span("number"))
    if locator:
        metadata.append(locator.span("ref"))
        private.append((*locator.span("ref"), "PRIVATE"))
    for row in rows:
        if row["day"]:
            try:
                date(2001, *map(int, row["day"].split("/")))
            except ValueError:
                return "DAY", None
            metadata.append(row.span("day"))
        metadata.extend((row.span("stage"), row.span("ratio")))
    chars = list(text)
    for a, b in metadata:
        chars[a:b] = "x" * (b - a)
    return "MATCH", ("".join(chars), amounts, private)


def schedule_shape(text):
    """For offline diagnosis. Never return source, identifiers or values."""
    return _inspect(text)[0] if len(text) <= 6000 else "NO_SCHEDULE"


_APPENDIX = re.compile(r"\A#{1,4} 별첨 ([1-9]) [가-힣 A-Za-z·/()_-]{1,96}\n")
_ITEM = re.compile(r"(?m)^#{1,4} [가-힣 A-Za-z·/(),.:_-]{1,96} (\[[A-Z]{1,8}-[A-Z]\d{2,3}\])$")
_GATE = re.compile(
    r"(?m)^\|[^\n]*\|[ \t]*M([1-9]) 인수확인서[^\n|]*\|[^\n]*?"
    r"(?<=\|)[ \t]*잔금 청구 조건[ \t]*\|"
)


def appendix(text):
    """Identify non-price metadata only for a full acceptance gate."""
    heading = _APPENDIX.match(text)
    items = list(_ITEM.finditer(text))
    gate = _GATE.search(text)
    if (not heading or len(items) != 1 or not gate or items[0].end() > gate.start()
            or _LAB.findall(text) != ["잔금"] or not re.search(r"(?m)^\|[^\n]*단계[^\n]*\|", text)):
        return None
    scan = list(text)
    for m in (heading, items[0], gate):
        a, b = m.span(1)
        scan[a:b] = "x" * (b - a)
    return "".join(scan), [(*items[0].span(1), "PRIVATE")], []


def mask_schedule(text, terms, detect):
    """Caller requires approved, full evidence. Inspect the original first."""
    if len(text) > 6000 or "M" not in text or unicodedata.normalize("NFKC", text) != text:
        return None
    _, parsed = _inspect(text)
    if parsed is None or extra_span(text) is not None:
        return None
    scan, amounts, private = parsed
    if (re.search(r"[@\[\]<>₩$€]|(?i:krw|usd|eur|달러|유로)", text)
            or mail._PHONE.search(text) or mail._TAIL.search(text)
            or mail._request_context(text) != text or mail._FINANCIAL_DOC.search(text)
            or any(pattern.search(text) for pattern in (mail._NAMED_CONTACT, mail._ADDRESS,
                   mail._SIGNATURE, mail._AFFILIATED_LINE, mail._INTRO))
            or any(re.search(re.escape(mail._normalize(term.strip())), text, re.I) for term in terms)):
        return None
    marks = mail._price_marks(scan, {"AMOUNT": 0, "UNIT_PRICE": 0}, analysis=True, contract=True)
    if [(a, b) for a, b, _ in marks] != amounts:
        raise mail.MailHold("PRICE_REVIEW")
    if list(detect(text)):
        raise mail.MailHold("PRICE_REVIEW")
    verify_payment(scan, mail._redact(scan, marks), None, approved=True)
    marks = sorted(marks + private)
    safe = mail._redact(text, marks)
    mail._risk(safe)
    if any(unicodedata.normalize("NFKC", term.strip()).casefold() in safe.casefold() for term in terms):
        raise mail.MailHold("RESIDUAL_REVIEW")
    return mail._redact(text, marks, original=text)

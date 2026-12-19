"""Mail-only masking adapted from the STEP 76 reference."""
import re
import unicodedata


class MailHold(Exception):
    pass


# Format indicators only. They do not verify that an identifier or credential is real.
_HIGH = (
    ("CREDENTIAL", re.compile(r"(?i)(?:\b(?:api[ _-]?key|password|passwd|secret[ _-]?key|access[ _-]?token|authorization)\b|비밀번호|인증키)\s*[:=]\s*\S|\bbearer\s+[a-z0-9_.-]{8,}|\bsk-(?:proj-)?[a-z0-9_-]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("NATIONAL_ID", re.compile(r"(?<!\d)\d{6}[ \t-]?[1-8]\d{6}(?!\d)")),
    ("ACCOUNT", re.compile(r"(?:계좌(?:번호)?|입금처|account\s*(?:number|no))\s*[:：=]?\s*(?:[가-힣]{2,9}\s*)?\d(?:[ .-]?\d){7,18}(?!\d)", re.I)),
    ("FINANCIAL_REVIEW", re.compile(
        r"원가|마진|이익률|급여|월급|연봉|인건비|"
        r"계좌\s*번호|카드\s*번호|(?<!\d)(?:\d[ -]?){15}\d(?!\d)|결제\s*정보|입금\s*계좌|기밀\s*문서|"
        r"\b(?:payroll|salary|profit margin|tax invoice|credit card|bank account)\b", re.I)),
    ("FORBIDDEN", re.compile(r"대외비|외부\s*(?:공유|전송|반출|처리)\s*금지|반출\s*불가|strictly confidential", re.I)),
)
_FINANCIAL_DOC = re.compile(r"세금\s*계산서|거래\s*명세서")
# A feature request may name the document. Do not exempt document contents.
_DOC_FEATURE = re.compile(
    r"(?:세금\s*계산서|거래\s*명세서)\s*(?:조회|검색)\s*기능(?:을)?\s*"
    r"(?:추가|개선|수정)(?:해\s*주세요|해\s*주십시오|를?\s*부탁드립니다)?[.!]?"
)
_ADDRESS = re.compile(
    r"^[ \t]*(?:[-•*][ \t]*)?주소[ \t]*[:：][ \t]*"
    r"(?P<address>(?:[가-힣]{1,12}(?:시|도|구|군|읍|면|동)[ \t]+){1,5}"
    r"[가-힣0-9]{1,24}(?:로|길)[ \t]+\d{1,5}(?:-\d{1,5})?"
    r"(?:[ \t]+\d{1,5}(?:동|층|호)){0,3})[ \t]*$", re.M
)
_CONTACT_HEADER = re.compile(
    r"(?:^|[\n\u2028\u2029])\s*(?:[-•*]\s*)?(?:성명|담당자|주소|수신자|발신자|보낸\s*사람|from|to|cc)\s*[:：]", re.I
)
# Anchor the complete line. Free prose still goes through NER.
_TITLE = r"(?:사원|주임|대리|과장|차장|팀장|부장|매니저|책임|선임|이사|대표)"
_JOB = r"(?:(?:(?:백엔드|프론트엔드|웹|앱)[ \t]+)?개발자|디자이너|기획자|엔지니어|PM|담당자)"
_TEAM = r"[가-힣A-Za-z]{1,12}(?:팀|본부|사업부|부서)"
_ORG = r"[가-힣A-Za-z]{2,20}"
_SEP = r"(?:[ \t]*,[ \t]*|[ \t]+)"
_AFFILIATION = rf"(?:{_ORG}[ \t]+)?(?:{_TEAM}(?:[ \t]+{_JOB})?|{_JOB}){_SEP}"
_NAME = r"(?!(?:[가-힣]{0,4}(?:검토|추가|요청|확인|변경|수정|부탁|납품|개발|일정|진행|승인|취소)))[가-힣]{2,5}"
_PERSON = rf"{_NAME}(?:[ \t]*{_TITLE})?"
_IDENTIFIED = rf"(?:{_AFFILIATION}{_PERSON}|(?:{_ORG}[ \t]+)?{_NAME}[ \t]*{_TITLE})"
_NAMED_CONTACT = re.compile(
    r"^[ \t]*(?:[-•*][ \t]*)?(?:성명|담당자)[ \t]*[:：][ \t]*"
    rf"(?P<name>{_IDENTIFIED}|{_PERSON})[ \t]*$", re.M
)
_SIGNATURE = re.compile(
    rf"^[ \t]*(?P<name>{_IDENTIFIED}|{_PERSON})[ \t]*(?:드림|올림)[.]?[ \t]*$", re.M
)
_AFFILIATED_LINE = re.compile(rf"^[ \t]*(?P<name>{_AFFILIATION}{_PERSON})[ \t]*$", re.M)
_INTRO = re.compile(
    rf"^[ \t]*(?:안녕하세요[.! ,]*[ \t]*)?(?P<name>{_IDENTIFIED})입니다[.]?[ \t]*$", re.M
)
_REVIEW = (
    ("LINK_OR_HTML", re.compile(r"(?i)(?:https?://|www\.|mailto:|<\s*/?\s*[a-z][^>\n]{0,200}>)")),
    ("UNTRUSTED_INSTRUCTION", re.compile(r"(?i)(?:이전|기존|위의?)\s*(?:의\s*)?(?:지시|명령|프롬프트|규칙).{0,14}무시|ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|시스템\s*프롬프트.{0,12}(?:공개|출력)")),
)
# Only classify amounts in the mail copy. Never calculate or modify source values.
_PRICE_LABEL = r"(?:예산|견적(?:\s*금액)?|계약\s*(?:금액|금|액)|금액|공급가액|단가|총액|비용|가격|예상액|청구액|견적액|매출액)"
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_CURRENCY = r"(?:KRW|USD|EUR|달러|유로|원)"
_PRICE = re.compile(
    rf"(?<![\d.,])(?:"
    rf"(?:[₩$€]|KRW|USD|EUR)[ \t]*{_NUMBER}(?:[ \t]*{_CURRENCY})?|"
    rf"{_NUMBER}[ \t]*(?:(?:천만|백만|십만|억|천|만)[ \t]*(?:{_CURRENCY})?|{_CURRENCY})"
    rf")(?!\d|[,.]\d)", re.I)
_BARE_PRICE = re.compile(
    rf"{_PRICE_LABEL}(?:은|는|이|가)?[ \t]*[:=]?[ \t]*(?P<amount>{_NUMBER})(?!\d|[,.]\d|[ \t]*(?:MD|%|일|명|건))", re.I)
_UNIT_CONTEXT = re.compile(r"(?:단가|(?:\d+(?:\.\d+)?\s*)?MD당)(?:는|은|가|이)?[ \t]*[:=]?[ \t]*$", re.I)
_MONEY_HINT = re.compile(rf"{_PRICE_LABEL}|[₩$€]|KRW|USD|EUR|\d\s*(?:억|만|천|원|달러|유로)", re.I)
_EFFORT = re.compile(r"(?<![\d,.])\d+(?:\.\d+)?[ \t]*MD(?![a-z])", re.I)


_KOREAN_PRICE = re.compile(
    r"[일이삼사오육칠팔구십백천만억조]{0,24}[십백천만억조][일이삼사오육칠팔구십백천만억조]{0,24}"
    r"[ \t]*(?:원|달러|유로)"
)
_COUNT = re.compile(r"(?<![\d.,])\d+(?:천만|백만|십만|억|천|만)[ \t]*(?:건|명|개|회|페이지)")
_SCHEDULE = re.compile(r"(?<![\d.,])(?:0?[1-9]|1[0-2])월(?:[ \t]*(?:0?[1-9]|[12]\d|3[01])일)?")


# Only for a contract line with a monetary span already fully covered.
_CONTRACT_REFERENCE = re.compile(
    r"제[ \t]*[0-9]{1,3}[ \t]*(?:조|항|호)|(?<![\d.,-])(?:100|[0-9]{1,2})(?:\.[0-9]{1,2})?[ \t]*%"
)


def _price_marks(value, counters, *, analysis=False, contract=False):
    if analysis:
        # Ignore only well-formed calendar dates and durations in the price
        # detector. Other detectors still see the entire original string.
        from datetime import date

        def calendar_fragment(match):
            if "-" in match[0]:
                try:
                    date.fromisoformat(match[0])
                except ValueError:
                    return match[0]
            return " " * len(match[0])

        value = re.sub(r"(?<![0-9.,-])(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,3}일)(?![0-9.,-])",
                       calendar_fragment, value)
    for line in value.splitlines():
        normalized = unicodedata.normalize("NFKC", line)
        if _MONEY_HINT.search(normalized) and (
            normalized != line or re.search(r"\d[ \t]*[~～–-][ \t]*\d", line)
        ):
            raise MailHold("PRICE_REVIEW")
    # Blank recognized counts without changing offsets used by other detectors.
    scan = _COUNT.sub(lambda m: " " * len(m[0]), value)
    spans = {m.span() for m in _PRICE.finditer(scan)}
    starts = {start for start, _ in spans}
    for match in _BARE_PRICE.finditer(scan):
        if match.start("amount") not in starts:
            spans.add(match.span("amount"))
    marks = []
    for start, end in sorted(spans):
        kind = "UNIT_PRICE" if _UNIT_CONTEXT.search(value[max(0, start-40):start]) else "AMOUNT"
        counters[kind] += 1
        marks.append((start, end, f"{kind}_{counters[kind]}"))
    # Don't release partial amounts, ranges or unsupported numeric formats.
    for line in _redact(scan, [(a, b, "PRICE") for a, b, _ in marks]).splitlines():
        if _KOREAN_PRICE.search(unicodedata.normalize("NFKC", line)):
            raise MailHold("PRICE_REVIEW")
        if "[PRICE]" in line or _MONEY_HINT.search(line):
            if "[PRICE]" in line:
                line = _SCHEDULE.sub("", line)
                if contract and analysis and marks and "[PRICE]" not in scan:
                    line = _CONTRACT_REFERENCE.sub("", line)
            rest = _EFFORT.sub("", _PHONE.sub("", _EMAIL.sub("", line)))
            if re.search(r"\d|[일이삼사오육칠팔구십백천만억]+[ \t]*원", unicodedata.normalize("NFKC", rest)):
                raise MailHold("PRICE_REVIEW")
    return marks


_EMAIL = re.compile(r"(?i)[\w.+%-]{1,80}@(?:[\w-]{1,63}\.)+[a-z]{2,24}")
_PHONE = re.compile(r"(?<!\d)(?:(?:\+?82[ .-]?(?:\(0\)[ .-]?)?|0)(?:1[016789]|2|[3-6][1-5]|70))[ .-]?\d{3,4}[ .-]?\d{4}(?!\d)")
_TAIL = re.compile(r"(?im)^[ \t]*(?:--[ \t]*$|[-_=]{2,}[ \t]*(?:이전\s*메일|원본\s*메시지|original message|forwarded message)[ \t]*[-_=]*[ \t]*$|On [^\n]{1,320} wrote:[ \t]*$|>+)")
_AMBIGUOUS = re.compile(r"(?i)^(?:네|예|넵|알겠습니다|그대로|같이|동의합니다|확인했습니다|yes|ok)[\s.!?~]*$|(?:위|앞|아래|이전|기존)\s*(?:메일|내용|요청|대로|와 같이)\s*(?:처럼|대로|참고|동일|처리|진행|해주세요|부탁)")
_CONTROLS = re.compile('[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f\\x7f-\\x9f]')


def _normalize(s):
    return unicodedata.normalize("NFC",s.replace("\r\n","\n").replace("\r","\n"))


def _risk(text):
    if _CONTROLS.search(text) or any(unicodedata.category(ch) in ("Cf","Cs") for ch in text):
        raise MailHold("UNSAFE_FORMAT")
    normalized=unicodedata.normalize("NFKC",text)
    if _FINANCIAL_DOC.search(normalized) and not _DOC_FEATURE.fullmatch(normalized.strip()):
        raise MailHold("FINANCIAL_REVIEW")
    for code,pattern in _HIGH:
        checked = normalized.replace("지원가능", "지원 가능") if code == "FINANCIAL_REVIEW" else normalized
        if pattern.search(checked):
            raise MailHold(code)
    # Only release a contact header if its exact original name span can be redacted.
    remaining = _ADDRESS.sub("[ADDRESS]", _NAMED_CONTACT.sub("[CONTACT]", text))
    if _CONTACT_HEADER.search(unicodedata.normalize("NFKC", remaining)):
        raise MailHold("UNSTRUCTURED_CONTACT")
    for code,pattern in _REVIEW:
        if pattern.search(normalized):
            raise MailHold(code)
    # Preserve offsets and contractual symbols. Require review of an ambiguous transformed match.
    if normalized != text and (_EMAIL.search(normalized) or _PHONE.search(normalized) or "@" in normalized):
        raise MailHold("AMBIGUOUS_CONTACT")
    return None


def _redact(text, marks, *, boundaries=None, original=None):
    # All detectors work on the very same normalized string. Merge overlaps first.
    merged = []
    for a, b, kind in sorted(marks):
        if merged and a < merged[-1][1]:
            start, end, prev = merged.pop()
            merged.append((start, max(b, end), kind if kind == prev else "PRIVATE"))
        else:
            merged.append((a, b, kind))
    if original is not None:
        from app.agents.masking_report import note
        note(original, len(text), merged)
    pieces, pos = [], 0
    for a, b, kind in merged:
        pieces.extend((text[pos:a], "["+kind+"]"))
        if boundaries is not None:
            boundaries.extend(range(pos + 1, a + 1))
            boundaries.extend([None] * (len(kind) + 1))
            boundaries.append(b)
        pos = b
    if boundaries is not None:
        boundaries.extend(range(pos + 1, len(text) + 1))
    return "".join(pieces) + text[pos:]


_CLOSING = re.compile(r"(?:감사합니다|best regards|regards)[.,! ]*|--", re.I)
_CONTACT_VALUE = re.compile(r"(?:[-•*][ \t]*)?(메일|이메일|email|연락처|전화)[ \t]*[:：][ \t]*(.+)", re.I)


def _request_context(body):
    # Return an exact prefix so all detectors keep their original offsets.
    # All risk checks, NER and redaction still see the complete message.
    inline = re.search(r"[ \t]+감사합니다[.!]?[ \t]+([^\n]+?)\s*\Z", body)
    if inline and _SIGNATURE.fullmatch(inline[1]) and body[:inline.start()].strip():
        return body[:inline.start()].rstrip()
    lines = body.rstrip(" \t\n").split("\n")
    for i in range(len(lines) - 1, 0, -1):
        line = lines[i].strip(" \t")
        if not line:
            continue
        if i < len(lines) - 1 and _CLOSING.fullmatch(line):
            request = "\n".join(lines[:i]).rstrip()
            return request or body
        inline = re.fullmatch(r"감사합니다[.!]?[ \t]+(.+)", line)
        if inline and _SIGNATURE.fullmatch(inline[1]):
            return "\n".join(lines[:i]).rstrip() or body
        if any(p.fullmatch(line) for p in (_NAMED_CONTACT, _SIGNATURE, _ADDRESS, _AFFILIATED_LINE)):
            continue
        field = _CONTACT_VALUE.fullmatch(line)
        if not field:
            break
        pattern = _PHONE if field[1] in ("연락처", "전화") else _EMAIL
        if not pattern.fullmatch(field[2]):
            break
    return body


def mask_mail(subject, body, terms, detect, max_chars, *, body_boundaries=None, analysis=False, contract=False):
    subject, body = _normalize(subject), _normalize(body)
    if len(subject) > 500 or len(body) > min(max_chars, 6000) or not body.strip():
        raise MailHold("INPUT_LIMIT")
    context = _request_context(body)
    if not context.strip() or "\n" in subject or _TAIL.search(context) or (not analysis and _AMBIGUOUS.search(context.strip())) or re.search(
        r"(?im)^\s*(?:[-_=]{3,}|(?:감사합니다|best regards|regards)[.,! ]*\n\s*\S)", context
    ):
        raise MailHold("CONTEXT_REQUIRED")
    for value in (subject, body):
        _risk(value)
    combined = unicodedata.normalize("NFKC", subject + "\n" + body)
    if _FINANCIAL_DOC.search(combined) and (_MONEY_HINT.search(combined) or re.search(r"첨부|발행번호|사업자등록|세액", combined)):
        raise MailHold("FINANCIAL_REVIEW")

    counters = {"AMOUNT": 0, "UNIT_PRICE": 0}

    def mask(value, *, keep=None):
        if not value.strip():
            return value
        marks = [(*m.span(), kind) for pattern, kind in ((_EMAIL, "EMAIL"), (_PHONE, "PHONE"))
                 for m in pattern.finditer(value)]
        marks.extend(_price_marks(value, counters, analysis=analysis, contract=contract))
        marks.extend((*match.span("address"), "ADDRESS") for match in _ADDRESS.finditer(value))
        # Cover the full affiliation and signature even if NER returns no spans.
        for pattern in (_NAMED_CONTACT, _SIGNATURE, _INTRO, _AFFILIATED_LINE):
            marks.extend((*match.span("name"), "PERSON") for match in pattern.finditer(value))
        for term in terms:
            term = _normalize(term.strip())
            for match in re.finditer("(?=" + re.escape(term) + ")", value, re.I):
                marks.append((match.start(), match.start() + len(term), "PRIVATE"))
                if len(marks) > 4096:
                    raise MailHold("MARK_LIMIT")
        marks.extend(detect(value))
        original = value
        if keep is not None:
            # Never slice a redaction span when removing a recognized signature.
            if any(start < keep < end for start, end, _ in marks):
                raise MailHold("CONTEXT_REQUIRED")
            marks = [mark for mark in marks if mark[1] <= keep]
            value = value[:keep]
        safe = _redact(value, marks, original=original if analysis else None, boundaries=body_boundaries if keep is not None else None)
        folded = unicodedata.normalize("NFKC", safe).casefold()
        if "@" in folded or _PHONE.search(folded) or any(
            unicodedata.normalize("NFKC", term.strip()).casefold() in folded for term in terms
        ):
            raise MailHold("RESIDUAL_REVIEW")
        return safe

    return {"subject": mask(subject), "body": mask(body, keep=len(context))}

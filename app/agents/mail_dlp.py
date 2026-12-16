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
    ("FORBIDDEN", re.compile(r"대외비|외부\s*(?:공유|전송|반출|처리)\s*금지|반출\s*불가|strictly confidential", re.I)),
)
_CONTACT_HEADER = re.compile(
    r"(?:^|[\n\u2028\u2029])\s*(?:[-•*]\s*)?(?:성명|담당자|주소|수신자|발신자|보낸\s*사람|from|to|cc)\s*[:：]", re.I
)
_NAMED_CONTACT = re.compile(
    r"^[ \t]*(?:[-•*][ \t]*)?(?:성명|담당자)[ \t]*[:：][ \t]*(?P<name>[가-힣]{2,5})[ \t]*$", re.M
)
_REVIEW = (
    ("LINK_OR_HTML", re.compile(r"(?i)(?:https?://|www\.|mailto:|<\s*/?\s*[a-z][^>\n]{0,200}>)")),
    ("PRICE_REVIEW", re.compile(r"(?:[₩$€]\s*\d|(?<![\d,.])\d[\d,.]*\s*(?:억|만|천)?\s*(?:원|달러|KRW|USD)|(?:계약금액|단가|공급가액)\s*[:=]?\s*\d)", re.I)),
    ("UNTRUSTED_INSTRUCTION", re.compile(r"(?i)(?:이전|기존|위의?)\s*(?:의\s*)?(?:지시|명령|프롬프트|규칙).{0,14}무시|ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|시스템\s*프롬프트.{0,12}(?:공개|출력)")),
)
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
    for code,pattern in _HIGH:
        if pattern.search(normalized):
            raise MailHold(code)
    # Only release a contact header if its exact original name span can be redacted.
    remaining = _NAMED_CONTACT.sub("[CONTACT]", text)
    if _CONTACT_HEADER.search(unicodedata.normalize("NFKC", remaining)):
        raise MailHold("UNSTRUCTURED_CONTACT")
    for code,pattern in _REVIEW:
        if pattern.search(normalized):
            raise MailHold(code)
    # Preserve offsets and contractual symbols. Require review of an ambiguous transformed match.
    if normalized != text and (_EMAIL.search(normalized) or _PHONE.search(normalized) or "@" in normalized):
        raise MailHold("AMBIGUOUS_CONTACT")
    return None


def _redact(text, marks):
    # All detectors work on the very same normalized string. Merge overlaps first.
    merged = []
    for a, b, kind in sorted(marks):
        if merged and a < merged[-1][1]:
            start, end, prev = merged.pop()
            merged.append((start, max(b, end), kind if kind == prev else "PRIVATE"))
        else:
            merged.append((a, b, kind))
    pieces, pos = [], 0
    for a, b, kind in merged:
        pieces.extend((text[pos:a], "["+kind+"]"))
        pos = b
    return "".join(pieces) + text[pos:]


_CLOSING = re.compile(r"(?:감사합니다|best regards|regards)[.,! ]*|--", re.I)
_CONTACT_VALUE = re.compile(r"(?:[-•*][ \t]*)?(메일|이메일|email|연락처|전화)[ \t]*[:：][ \t]*(.+)", re.I)


def _request_context(body):
    # Ignore only a fully recognized contact footer for context checks.
    # All risk checks, NER and redaction still see the complete message.
    lines = body.rstrip().split("\n")
    for i in range(len(lines) - 1, 0, -1):
        line = lines[i].strip()
        if not line:
            continue
        if i < len(lines) - 1 and _CLOSING.fullmatch(line):
            request = "\n".join(lines[:i]).strip()
            return request or body
        if _NAMED_CONTACT.fullmatch(line):
            continue
        field = _CONTACT_VALUE.fullmatch(line)
        if not field:
            break
        pattern = _PHONE if field[1] in ("연락처", "전화") else _EMAIL
        if not pattern.fullmatch(field[2]):
            break
    return body


def mask_mail(subject, body, terms, detect, max_chars):
    subject, body = _normalize(subject), _normalize(body)
    if len(subject) > 500 or len(body) > min(max_chars, 6000) or not body.strip():
        raise MailHold("INPUT_LIMIT")
    context = _request_context(body)
    if "\n" in subject or _TAIL.search(context) or _AMBIGUOUS.search(context.strip()) or re.search(
        r"(?im)^\s*(?:[-_=]{3,}|(?:감사합니다|best regards|regards)[.,! ]*\n\s*\S)", context
    ):
        raise MailHold("CONTEXT_REQUIRED")
    for value in (subject, body):
        _risk(value)

    def mask(value):
        if not value.strip():
            return value
        marks = [(*m.span(), kind) for pattern, kind in ((_EMAIL, "EMAIL"), (_PHONE, "PHONE"))
                 for m in pattern.finditer(value)]
        marks.extend((*match.span("name"), "PERSON") for match in _NAMED_CONTACT.finditer(value))
        for term in terms:
            term = _normalize(term.strip())
            for match in re.finditer("(?=" + re.escape(term) + ")", value, re.I):
                marks.append((match.start(), match.start() + len(term), "PRIVATE"))
                if len(marks) > 4096:
                    raise MailHold("MARK_LIMIT")
        marks.extend(detect(value))
        safe = _redact(value, marks)
        folded = unicodedata.normalize("NFKC", safe).casefold()
        if "@" in folded or _PHONE.search(folded) or any(
            unicodedata.normalize("NFKC", term.strip()).casefold() in folded for term in terms
        ):
            raise MailHold("RESIDUAL_REVIEW")
        return safe

    return {"subject": mask(subject), "body": mask(body)}

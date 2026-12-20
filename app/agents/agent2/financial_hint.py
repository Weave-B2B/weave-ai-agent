"""Explanation of an EXISTING A2 hold. No authority, I/O, callbacks or input-derived output."""
import re
import unicodedata

from app.agents import mail_dlp


def tagged_rule(error):
    value = getattr(error, "_a2_rule", None)
    if type(value) is str and value in {"COMPACT_MATCH", "CELL_JOIN", "HIDDEN_VALUE"}:
        return value
    return None


def describe(text, slot, evidence, *, error=None):
    # These are untrusted field shapes, never document provenance.
    shape = "OTHER"
    if evidence is True:
        shape = {
            "text": "SECTION_TEXT", "heading": "SECTION_HEADING",
            "quote": "SECTION_QUOTE", "snippet": "SECTION_SNIPPET",
            "clipped": "CLIPPED_SNIPPET", "comparison": "COMPARISON",
        }.get(slot, "OTHER")
    elif slot == "text":
        shape = "TEXT"
    tag = tagged_rule(error)
    if tag:
        return shape, tag
    normalized = unicodedata.normalize("NFKC", mail_dlp._normalize(text))
    if mail_dlp._FINANCIAL_DOC.search(normalized):
        return shape, "DOCUMENT"
    checked = normalized.replace("지원가능", "지원 가능")
    regex = next(p for k, p in mail_dlp._HIGH if k == "FINANCIAL_REVIEW")
    found = set()
    for match in regex.finditer(checked):
        term = re.sub(r"\s+", "", match[0].casefold())
        if term == "원가":
            i = match.start()
            if i >= 1 and checked[i - 1:i + 3] == "회원가입":
                found.add("JOIN_OVERLAP")
            elif i >= 1 and checked[i - 1:i + 4] == "지원가이드":
                found.add("GUIDE_OVERLAP")
            else:
                found.add("COST_MARGIN")
        elif term in {"마진", "이익률", "profitmargin"}:
            found.add("COST_MARGIN")
        elif term in {"연봉", "급여", "월급", "인건비", "salary", "payroll"}:
            found.add("LABOR_PAY")
        elif term == "taxinvoice":
            found.add("DOCUMENT")
        elif term == "기밀문서":
            found.add("CONFIDENTIAL")
        elif term in {"계좌번호", "카드번호", "입금계좌", "결제정보",
                      "creditcard", "bankaccount"} or re.fullmatch(r"[\d-]+", term):
            found.add("PAYMENT")
        else:
            found.add("UNKNOWN")
    # A lexical overlap does not prove it was the only risk in this field.
    # Observe another detector only after the existing decision to hold.
    if found in ({"JOIN_OVERLAP"}, {"GUIDE_OVERLAP"}):
        from app.agents.agent2.financial_guard import check_spacing
        try:
            check_spacing(text)
        except mail_dlp.MailHold:
            return shape, "MULTIPLE"
    if len(found) > 1:
        return shape, "MULTIPLE"
    return shape, next(iter(found), "UNKNOWN")

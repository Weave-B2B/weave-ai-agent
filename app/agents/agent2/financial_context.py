"""Narrow, source-bound handling for Korean contract evidence in Agent 2."""
from datetime import date
import re
import unicodedata

from app.agents import mail_dlp as mail
from app.agents.agent2.financial_guard import extra_span, payment_label
from app.agents.agent2.payment_schedule import appendix, mask_schedule

# The field label must be the subject of an explicit permission predicate.
# No substring test for a nearby role, and no exception for arbitrary cost prose.
_PERMISSION = re.compile(
    r"(?<![\w])(?:내부[ \t]+)?(?P<field>원가)"
    r"(?:[ \t]+등은[ \t]+별도[ \t]+허용[ \t]+범위를[ \t]+확인한다"
    r"|(?:는|를)[ \t]+권한자만[ \t]+(?:조회|열람)(?:한다|할 수 있다|하[ \t\n]*며(?=\s+\S))"
    r"|[ \t]+(?:조회|열람)[ \t]+권한을[ \t]+(?:부여|확인|검증|제한)한다"
    r"|[ \t]+(?:조회|열람)는[ \t]+허용된[ \t]+사용자에게만[ \t]+제공한다)"
    r"(?=[.。]|\s*\Z|(?<=며)\s)"
)
# Only typed non-financial metadata can coexist with the authorization sentence.
# Replace the entire tracking-cell payload. Never copy its internal references.
_TRACE = re.compile(
    r"(?m)(?:^|\|)[ \t]*개발 추적[ \t]*(?:\||\n)[ \t]*"
    r"(?P<refs>(?:[A-Z]{2,10}(?:-| #)[1-9][0-9]{0,2}(?:·[1-9][0-9]{0,2}){0,6}"
    r"|[A-Za-z]{2,12}(?: [A-Z]{1,4}){0,2})"
    r"(?:; (?:[A-Z]{2,10}(?:-| #)[1-9][0-9]{0,2}(?:·[1-9][0-9]{0,2}){0,6}"
    r"|infra (?=[a-f0-9]{0,7}[a-f])[a-f0-9]{7,8}))?"
    r" · W[0-9]{2}(?:·W[0-9]{2}){0,7})[ \t]*(?=\||$)"
)
_NON_VALUE = re.compile(
    r"확인되지 않은 값을 성공\s*/0으로 표시하지 않는다\."
    r"|(?<!\w)Agent [123](?!\w)|기준선 #[1-9](?:을|를)"
    r"|(?<=조회 성공 여부와 )실제 0(?=을 분리)"
    r"|(?<=기준선 )#N을 만들고 변경은 #N\+1(?=로 저장)"
)
_RISK_VALUE = re.compile(
    r"\d|[%₩€$]|(?i:krw|usd|eur|percent|account)|계좌|카드|결제|환율|수수료|원화|금액|"
    r"단가|예산|공급가|매출|퍼센트|원[ \t]*정|[영공일이삼사오육칠팔구십백천만억조]{2,}[십백천만억조]"
    r"|[일이삼사오육칠팔구십백천만억조][십백천만억]|[십백천만억]\s*원"
)
_DAY = re.compile(r"(?<![\w./-])([01][0-9])/([0-3][0-9])")
# An explicit contract amendment can mention the rejected draft, original and
# addition. A pair of digits separated by "/" alone proves no calendar context.
_MIXED = re.compile(
    r"[영공일이삼사오육칠팔구십백천만억조경]\s*(?:원(?!가|계약|문)|달러|유로)"
    r"|[영공일이삼사오육칠팔구십백천만억조경]\s*[십백천만억조경](?=\W|$)"
    r"|비율|배분|손익|영업비밀|이익금|판매가|보상비|비용내역|입금처|금융정보|기밀|원가율"
    r"|이체액|송금|송금처|송금액|실매입|구매원가|거래액|일당|지급내역|영업이익|영업손실|매입비|내부이익|매입가"
    r"|계좌|카드번호|결제정보|세액|급료|원재료비|실비|수익률|비공개금액|금융문서|비밀등급"
)
_BREAK = re.compile(r"(?im)^\s*(?:[-_=]{3,}|(?:감사합니다|best regards|regards)[.,! ]*\n\s*\S)")
# Only the noun 'original contract' followed directly by a complete KRW amount
# and the predicate 'remains in effect' can disambiguate the particle.
_KRW = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3}|[1-9][0-9]{0,11})만?원"
_RETAINED = re.compile(
    r"(?<!\w)(?:원계약|기존 계약)(?: 금액)?[ \t]+(?P<price>" + _KRW + r")"
    r"(?P<particle>가)[ \t]+유지(?:된다|되고|되며|됩니다)(?=[\s.,]|$)"
)
_WON = re.compile(r"(?<![\d.,+~/\-])" + _KRW + r"(?![\d.,]*\d)")


# Only at the very beginning of a verified section. Replace the identifier
# in the outgoing copy as well as in the same-length inspection buffer.
_LOCATOR = re.compile(r"\A[ \t\n]*(?P<label>C-[0-9]{2,3}|CO-[A-Z][0-9]{2,3})(?=[ \t\n]+\S)")
_FIELDS = frozenset({"doc_id", "section_id", "doc_version", "project_id",
                     "doc_type", "heading", "priority_rank", "score"})
_NUMERIC_ID = re.compile(r"(?:[0-9][. \t-]*){7,}")
_PAYOUT = re.compile(r"계\s*좌|송\s*금|입\s*금|카드\s*번호|(?i:account|iban|routing|card.?number)")


# Applied to the original and metadata, not to a masked copy. This is a
# conservative deny-only detector for the new source-bound exceptions.
_WORD_VALUE = re.compile(
    r"(?<![가-힣])[영공일이삼사오육칠팔구십백천만억조경]\s*(?:불|프로|할)(?=이(?:다|며|고)|의|을|를|로|에|$|\W)"
    r"|(?<!\w)[십백천만억](?:정|씩|으로|이(?:다|며|고))?(?=\W|$)"
    r"|(?i:(?<![A-Za-z])(?:won|dollars?|euros?|pounds?|yen|yuan|cents?|percent|per cent|pct|"
    r"hundred|thousand|million|billion|trillion)(?![A-Za-z]))"
    r"|[이삼사오육칠팔구십백천만억]\s*분의\s*[일이삼사오육칠팔구십백천만억]|(?:한|두|세|네)\s*푼"
    r"|비밀유지등급|법인비밀|보안등급|내부이윤"
    r"|예치금|성과급|정산액|미화|총공사대금|매입대금|보너스|보증금|이자율|연이율|은행계정|계정번호|정산잔액|실수령액"
)
_SEQ_DIGITS = re.compile(r"(?:[영공일이삼사오육칠팔구][.·-]?){5,}")


# A native numeral can carry a price even when the table contains no digits
# other than its deadlines. Check every cell and heading, not only rate labels.
# Avoid treating demonstratives in "이 프로젝트" as percentages.
_NATIVE_NUMBER = (
    r"(?:하나|둘|셋|넷|다섯|여섯|일곱|여덟|아홉|열|스무|스물|서른|마흔|쉰|"
    r"예순|일흔|여든|아흔|한|두|세|네|닷|엿)"
)
_NATIVE_RATIO = re.compile(r"(?<![가-힣])" + _NATIVE_NUMBER + r"\s*할(?=\W|[을이로의에]|$)")
_WRITTEN_UNIT = re.compile(
    _NATIVE_NUMBER + r"(?:" + _NATIVE_NUMBER + r")?(?:십|백|천|만|억|조)?"
    r"(?:원(?!가|칙|본|문|격|장)|달러|유로|엔화|위안|파운드|센트|불(?!가)|퍼센트|할(?![가-힣])|"
    r"프로(?!젝트|그램|세스|필|토콜|덕트|모션))"
)


# A permission statement or a dated amendment does not authorize another
# payroll or payout rule in the same evidence. Normalize for rejection only.
_PAY_COMPONENT = re.compile(
    r"상여금|정기상여|명절상여|기본급|기준급|성과급|고정급|변동급|퇴직금|퇴직급여|"
    r"통상임금|최저임금|평균임금|임금의|(?<![건횟])수당|노무비|인센티브|보너스|"
    r"봉급|시급의|일급의|급여|연봉|월급|배당금|이익배분|성과보수|급료"
)
_PAY_EN = re.compile(
    r"(?<![a-z])(?:salary|payroll|compensation|base[ _-]*pay|bonus(?:es)?|wages?|severance[ _-]*pay)(?![a-z])"
)
_RELATIVE_PAY = re.compile(
    r"절반|반액|반값|의반을|의반으로|의반이다|반씩|배수|[이삼사오육칠팔구십백천만]분의[일이삼사오육칠팔구십백천만]|할증|[한두세네몇]배|"
    r"(?:다섯|여섯|일곱|여덟|아홉|열)배|퍼센트|[0-9]배"
)
# Match English words before collapsing spaces. A substring of an unrelated
# word must not supply either half of a compensation formula.
_RELATIVE_EN = re.compile(
    r"(?<![a-z])(?:half|halves|twice|double[ds]?|triple[ds]?|percent(?:age)?|per[ -]?cent|"
    r"(?:a|one|two|three|four|five|six|seven|eight|nine|ten)[ -]+"
    r"(?:thirds?|quarters?|fourths?|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?|times))"
    r"(?![a-z])"
)
_PAY_CONTEXT_EN = re.compile(
    r"(?<![a-z])(?:price|income|profits?|payments?|commissions?|payouts?|pay|"
    r"remuneration|earnings|allowances?|stipends?|salaries|incentives?)(?![a-z])"
)
_PAY_CONTEXT = re.compile(
    r"대금|정산|지급|가격|공급가|이익|분배|보수|배당|위약금|공사비|"
    r"지출|배상금|임금|상여|단가|수익|판매가|수수료|정산금|매출|수령|매입|"
    r"보상"
)


# Discount ONLY a named tracker or validated schedule date in the extra
# numeric test for a UI label. Do not change the text that reaches DLP.
_UI_PAY_LABEL = re.compile(
    r"(?:상여금|기본급|수당|인센티브|보너스|퇴직금|성과급|보수)[ \t]*(?:조회[ \t]*)?(?:메뉴|화면|탭)"
    r"|(?<![a-z])(?:bonus|compensation|base[ _-]?pay|wages?)[ \t]+(?:menu|screen|tab|dashboard)(?![a-z])"
)
_UI_TRACE = re.compile(
    r"(?:개발[ \t]*추적|추적[ \t]*번호|이슈[ \t]*번호|ticket|issue)[ \t]*[:#]?[ \t]*"
    r"[a-z]{2,8}-[1-9][0-9]{0,4}(?=$|[ \t\n,|]|[.](?:\s|$))", re.I
)
# A bare task key is ambiguous. Require an explicit release schedule and
# tracking action in the same clause, and redact the key before dispatch.
_RELEASE_TRACK = re.compile(
    r"(?P<label>배포[ \t]*일정(?:은|는|을|를)?[ \t]+)"
    r"[a-z]{2,8}-[1-9][0-9]{0,4}(?=에서[ \t]*(?:관리|추적))", re.I
)
_UI_SCHEDULE = re.compile(
    r"(?:일정|마감일?|배포일?|예정일|deadline|\brelease[ \t]+on)[ \t]*[:=]?[ \t]*"
    r"(?P<day>[12][0-9]{3}[-.][01][0-9][-.][0-3][0-9])(?=$|[ \t\n,|]|[.](?:\s|$))"
)


def hide_pay_tracker(safe):
    if _UI_PAY_LABEL.search(safe.casefold()):
        safe = _RELEASE_TRACK.sub(r"\g<label>[PRIVATE]", safe)
        return _UI_TRACE.sub("[PRIVATE]", safe)
    return safe


def _has_pay_number(folded):
    if not any(c.isnumeric() for c in folded):
        return False
    if not _UI_PAY_LABEL.search(folded):
        return True
    # Never discount numbers in evidence with monetary units or operators.
    if re.search(r"[%₩$€=×+*/]|(?:금액|지급|산정|단가|연봉|급여|원화|원정)|[0-9]\s*원", folded):
        return True

    def scrub_date(match):
        day = _TITLE_DATE.fullmatch(match["day"])
        return " " if day and _title_date(day) == " " else match[0]

    residual = _RELEASE_TRACK.sub(" ", folded, count=1)
    residual = _UI_SCHEDULE.sub(scrub_date, _UI_TRACE.sub(" ", residual, count=1), count=1)
    return any(c.isnumeric() for c in residual)


def compensation_review(value, *, contextual=False):
    folded = unicodedata.normalize("NFKC", value).casefold()
    folded = "".join(c for c in folded if unicodedata.category(c) != "Cf")
    dense = "".join(folded.split())
    component = _PAY_COMPONENT.search(dense) or _PAY_EN.search(folded)
    relative = _RELATIVE_PAY.search(dense) or _RELATIVE_EN.search(folded)
    if component and (contextual or relative or _has_pay_number(folded)):
        return True
    return bool(relative and (_PAY_CONTEXT.search(dense) or _PAY_CONTEXT_EN.search(folded)))


def check_related_pay(row, verified_text):
    """Reject split compensation in ONE provenance-checked section only."""
    parts = [row.get("heading"), row.get("quote"), verified_text]
    fields = [part for part in parts if isinstance(part, str) and part.strip()]
    if len(fields) < 2:
        return
    if any(len(part) > 6000 for part in fields):
        raise mail.MailHold("INPUT_LIMIT")
    # A join may only reject. Do not cache, authorize, log or send this view.
    if compensation_review("\n".join(fields)):
        raise mail.MailHold("FINANCIAL_REVIEW")


def ambiguous_value(text):
    folded = unicodedata.normalize("NFKC", text)
    dense = "".join(folded.split())
    return bool(_WORD_VALUE.search(folded) or _SEQ_DIGITS.search(dense)
                or _NATIVE_RATIO.search(folded)
                or _WRITTEN_UNIT.search(dense.replace("·", "").replace("-", ""))
                or re.search(r"은행계정|계정번호|성과급|이자율|연이율|입금계좌|대출|거래은행|수취은행|송금액"
                             r"|매입대금|실수령액|정산금|미화|법인카드|신용카드|체크카드|카드대금|납부액"
                             r"|(?i:bankaccount|cardnumber|iban|payroll|salary|percent|million|thousand)", dense))


def valid_revision(value):
    """Require concrete revision metadata, excluding bool and containers."""
    if type(value) is str:
        return bool(value.strip()) and value == value.strip() and value.isprintable()
    # Evidence.doc_version and backend documentVersionId are strings.
    return False


def same_revision(value, approved):
    return valid_revision(approved) and type(value) is type(approved) and value == approved


def check_provenance(row, project, version):
    """Reject contradictory metadata before copying fields to a prompt."""
    from app.agents.agent2.dlp_errors import Agent2Hold

    for key in row:
        if key in {"project_id", "doc_version", "doc_id", "section_id"}:
            continue
        folded = re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKC", key).casefold())
        if folded in {"project", "projectid", "docversion", "docversionid", "version",
                      "documentversion", "documentversionid", "versionid", "docid",
                      "documentid", "sectionid"}:
            raise Agent2Hold("DLP_SECTION_SCOPE")
    if (row.get("project_id", project) != project
            or (version is not None and not valid_revision(version))
            or ("doc_version" in row and not same_revision(row["doc_version"], version))):
        raise Agent2Hold("DLP_SECTION_SCOPE")


# These are citation metadata only. The original heading still goes through
# masking and the financial exception never uses the comparison copy below.
_TITLE_DATE = re.compile(
    r"(?<![\d./+-])(?P<year>[12][0-9]{3})(?P<sep>[-.])(?P<month>[01][0-9])"
    r"(?P=sep)(?P<day>[0-3][0-9])(?![\d/-]|\.\d)"
)
_VERSION_UUID = re.compile(r"[a-fA-F0-9]{8}-(?:[a-fA-F0-9]{4}-){3}[a-fA-F0-9]{12}")


def _title_date(match):
    try:
        date(int(match["year"]), int(match["month"]), int(match["day"]))
    except ValueError:
        return match[0]
    return " "


def _numeric_metadata(key, value, citation):
    if citation and key == "heading":
        value = _TITLE_DATE.sub(_title_date, value)
    elif citation and key == "doc_version" and _VERSION_UUID.fullmatch(value):
        # The caller already verified exact project, section, source and version.
        return False
    return bool(_NUMERIC_ID.search(value))


def valid_row(row, field, *, citation=False):
    """Opt in only for a known, flat evidence row and verified source."""
    if not row.keys() <= _FIELDS | {field}:
        return False
    for k in ("doc_id", "section_id", field):
        if not isinstance(row.get(k), str) or not row[k].strip():
            return False
    for k in ("heading", "doc_type", "doc_version"):
        if k in row:
            meta = row[k]
            # A heading is scanned independently by the normal DLP path.
            # Metadata can disqualify a financial exception without making
            # an otherwise clean, transmitted body impossible to cite.
            if citation and k == "heading" and meta is None:
                continue
            if not isinstance(meta, str) or _numeric_metadata(k, meta, citation) or _PAYOUT.search(meta):
                return False
            if (not citation or k != "heading") and (
                _MIXED.search(meta) or ambiguous_value(meta) or compensation_review(meta, contextual=True)
            ):
                return False
    if "score" in row and not (type(row["score"]) in (int, float) and 0 <= row["score"] <= 1):
        return False
    if "priority_rank" in row and not (type(row["priority_rank"]) is int and 0 <= row["priority_rank"] <= 100):
        return False
    return True


# R2 attaches typed locators to Markdown headings. Only consume metadata
# ranges; keep the heading and all predicates in the risk inspection buffer.
_TITLE = r"[가-힣A-Za-z][가-힣A-Za-z .·/()&_-]{0,96}?"
_HEAD = re.compile(
    r"(?m)^#{1,4}[ \t]+(?:제(?P<article>[1-9][0-9]{0,2})조[. ]+" + _TITLE +
    r"[ \t]+(?P<clause>\(C-[0-9]{2,3}\))|" + _TITLE +
    r"[ \t]+(?P<tag>\[(?:CO-[A-Z]|[A-Z]{2,8}-F)[0-9]{2,3}\]))[ \t]*\n"
)


# Non-numeric cost allocation: distinguish who bears an expense from
# labor costs. A bare mention, actual value or mixed financial term fails.
_DISTINCTION = re.compile(
    r"부담이[며고],?\s+(?:(?:개발|설계|운영|유지보수|구축)\s+)?"
    r"(?P<labor>인건비)(?:와|와는)\s+(?:구분|분리)한다[.。]"
)


def _heading_context(text):
    headers = list(_HEAD.finditer(text))
    if not headers or headers[0].start() or len(headers) > 2:
        return None
    chars, hidden = list(text), []
    change = False
    for h in headers:
        if h["article"]:
            a, b = h.span("article")
            chars[a:b] = "x" * (b - a)
        a, b = h.span("clause" if h["clause"] else "tag")
        change = change or text.startswith("[CO-", a)
        if len(headers) > 1 and (change or h["article"]):
            return None
        chars[a:b] = " " * (b - a)
        hidden.append((a, b, "PRIVATE"))
    scan = "".join(chars)
    if "[" in scan or "]" in scan:
        return None
    if "원가" not in text:
        # A contract article number and its R2 locator can be the only
        # numbers in a non-monetary clause mentioning costs.
        if (not headers[0]["article"] or "비용" not in text or _RISK_VALUE.search(scan)
                or any(c.isnumeric() for c in scan) or payment_label(text)):
            return None
        allocation = _DISTINCTION.search(scan)
        if not allocation or scan.count("인건비") != 1:
            return None
        a, b = allocation.span("labor")
        hidden.append((a, b, "PRIVATE"))
        return scan[:a] + "항목명" + scan[b:], hidden, []
    if headers[-1].end() > text.index("원가"):
        return None
    if change:
        offset = headers[0].end()
        if _RISK_VALUE.search(scan[:offset]):
            return None
        parsed = _retained(scan[offset:])
        if not parsed:
            return None
        body, _, spans = parsed
        return scan[:offset] + body, hidden, [(a + offset, b + offset) for a, b in spans]
    feature = all(h["tag"] and re.fullmatch(r"\[[A-Z]{2,8}-F[0-9]{2,3}\]", h["tag"]) for h in headers)
    parsed = _permission(scan, feature=feature)
    if not parsed:
        return None
    safe, marks, spans = parsed
    return safe, hidden + marks, spans


def _parse_context(text):
    if text.startswith("#"):
        return _heading_context(text)
    locator = _LOCATOR.match(text)
    scan = text
    private = []
    if locator:
        start, end = locator.span("label")
        private.append((start, end, "PRIVATE"))
        scan = text[:start] + " " * (end - start) + text[end:]
    parsed = _permission(scan) or _retained(scan)
    if not parsed:
        return None
    safe_scan, hidden, spans = parsed
    return safe_scan, private + hidden, spans


# Disambiguate a display card only inside typed feature evidence. Both
# a UI label and its rendering predicate must be present. Keep the actual
# sentence and the negative status check in all other detectors and output.
_UI_LABEL = re.compile(r"(?<![가-힣A-Za-z])(?:근거|출처|참조)[ \t]+카드(?=\s*(?:\||\n|$))")
_UI_DISPLAY = re.compile(
    r"(?:출처|근거|참조)를[ \t]+카드에[ \t]+(?:표시|노출|제시)한다[.。]"
)
_UI_EMPTY = re.compile(
    r"(?:작업|처리|진행)\s+(?:현황|상태)의\s+(?:미확인|미조회)을\s+"
    r"(?:완료|성공)(?:나|이나)\s+(?P<zero>0)으로\s+(?:단정|간주)하지\s+않는다[.。]"
)


def _ui_residue(text):
    label = list(_UI_LABEL.finditer(text))
    view = list(_UI_DISPLAY.finditer(text))
    state = list(_UI_EMPTY.finditer(text))
    if (len(label) not in (1, 2) or len(view) != 1 or len(state) != 1
            or text.count("카드") != len(label) + 1):
        return text
    if len(label) == 2:
        # The feature title may repeat the UI label in the same section.
        if (not text.startswith("#") or "\n" in text[:label[0].start()]
                or label[0][0].split() != label[1][0].split()):
            return text
    if not label[-1].end() <= view[0].start() < state[0].start():
        return text
    if re.search(r"계좌|통장|현금|금융|은행|결제|입금|이체|지급|세금|청구|잔액|카드사|유효기간|할부|한도|(?i:credit|debit|cvc|cvv|card)", text):
        return text
    return _UI_EMPTY.sub(" ", _UI_DISPLAY.sub(" ", _UI_LABEL.sub(" ", text)))


# A date pair is not a calendar by shape alone. Require an approved full
# feature table, named delivery milestones and no remaining untyped values.
_DEADLINES = re.compile(
    r"(?:^|[.。])[ \t]+(?P<first>[01][0-9]/[0-3][0-9])[ \t]+"
    r"(?:AI|UX|UI|FE|BE|API|DB|QA|UAT)/[A-Z]{2,4}[ \t]+(?:및|와|과)[ \t]+"
    r"(?P<second>[01][0-9]/[0-3][0-9])[ \t]+(?:QA|UAT|UX|UI|FE|BE|PM)[ \t]+"
    r"(?:마감|완료)[^|.。\n]{0,64}일정"
)
_FINANCE_DETAIL = re.compile(
    r"계산서|카드|세금|예금|이자|정산|배분|청구|송금|금융|입금|결제|지급|대금|환산|금리|매입|"
    r"매출|지분|분의|비중|할인|배수|대출|총액|수당|직접비|시급|일급|보수액|보너스|원화|"
    r"보상금|매매|가격|비용명세|기본급|보상액|보수료|수취인|통장|배당|이익|손실|세전|세후|수익|통화|부채|자산|잔액|이윤|차익|매출액|손익|기밀|대외비|비공개|"
    r"불(?!가)|퍼센트|[₩$€¥%+=:]|(?i:\b(?:usd|eur|krw|jpy|gbp|vat|tax|pay|cost|fee|rate|"
    r"cny|net|card|cash|bank|iban|bill|debt|loan|price|ratio|margin|amount|profit|revenue|wages?|bonus|dividend|commission|bucks?|income|expenses?)\b)"
)


# Only a label at the end of a cell or an explicit non-value predicate
# qualifies. A separate cell may still contain a value and must be checked.
_RATE_LABEL = re.compile(
    r"(?:^|[ \t|·,])(?:승인[ \t]+단가[ \t]*[|]$|단가[ \t]+기준을[ \t]+검토한다[.。])"
)
_PLAN_LABEL = re.compile(r"(?:^|[ \t|·,])금액을[ \t]+(?:보류|검토)한다[.。]")
# Unclassified currency and percentage units anywhere else in the table.
_TABLE_UNIT = re.compile(
    r"(?<![가-힣])원(?=이|으로|을|에|의|정|씩|만|[\s.,。|]|$)|"
    r"프로(?!젝트|그램|세스|필|토콜|덕트|모션)|엔화|파운드|위안화|센트|"
    r"(?i:(?<![a-z])(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"[a-z]+teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?![a-z]))"
)


def _deadline_buffer(text):
    rows = text.splitlines()
    if (len(rows) < 5 or any(not re.fullmatch(r"\|[^|]+\|[^|]+\|", row) for row in rows)
            or not re.fullmatch(r"\|\s*-{3,}\s*\|\s*-{3,}\s*\|", rows[1])
            or len(list(_TRACE.finditer(text))) != 1
            or text.count("단가") != 1 or text.count("금액") != 1
            or _TABLE_UNIT.search(text)
            or _FINANCE_DETAIL.search(text) or _FINANCE_DETAIL.search("".join(text.split()))):
        return None
    rate = next(row for row in rows if "단가" in row)
    plan = next(row for row in rows if "금액" in row)
    if (rate == plan or not all(k in rate for k in ("승인", "범위"))
            or not _RATE_LABEL.search(rate)
            or not all(k in plan for k in ("계획", "공수", "검토"))
            or not _PLAN_LABEL.search(plan)):
        return None
    match = _DEADLINES.search(plan)
    if not match or len(_DAY.findall(text)) != 2:
        return None
    try:
        first, second = (date(2001, *map(int, field.split("/"))) for field in match.groups())
    except ValueError:
        return None
    if first >= second:
        return None
    # Only the numeric scanner receives a same-length copy. Keep dates,
    # exclusions and approval terms intact for the model, dictionary and NER.
    return _DAY.sub("xxxxx", text)


def _permission(text, *, feature=False):
    matches = list(_PERMISSION.finditer(text))
    if len(matches) != 1:
        return None
    a, b = matches[0].span("field")
    scan = text[:a] + "항목" + text[b:]
    deadlines = _deadline_buffer(scan) if scan.startswith("|") else None
    if deadlines:
        scan = deadlines
    residue = _NON_VALUE.sub("", _TRACE.sub("", scan))
    if deadlines:
        residue = residue.replace("단가", "항목").replace("금액", "항목")
    if feature:
        residue = _ui_residue(residue)
    if _RISK_VALUE.search(residue) or any(ch.isnumeric() for ch in residue):
        return None
    marks = [(a, b, "PRIVATE")]
    marks.extend((*m.span("refs"), "PRIVATE") for m in _TRACE.finditer(text))
    return scan, sorted(marks), []


def _retained(text):
    hits = list(_RETAINED.finditer(text))
    if len(hits) != 1:
        return None
    hit = hits[0]
    spans = [p.span() for p in _WON.finditer(text)]
    days = list(_DAY.finditer(text))
    if not days:
        if (len(spans) != 1 or spans[0] != hit.span("price")
                or text[:hit.start()].strip() or text[hit.end():].strip(" .\n\t")):
            return None
    else:
        if len(days) != 3 or len(spans) != 3 or spans[1] != hit.span("price"):
            return None
        # Restrict the grammar to typed date/amount pairs. No untyped prefix,
        # ratio, second currency or extra unclassified amount can be ignored.
        shape = text
        for a, b, token in sorted([(*d.span(), "{D}") for d in days] +
                                  [(a, b, "{V}") for a, b in spans], reverse=True):
            shape = shape[:a] + token + shape[b:]
        if not re.fullmatch(
            r"\s*\{D\}\s+초안\s+\{V\}(?:은|는)\s+승인되지\s+않았다\.\s*"
            r"\{D\}\s+(?:원계약|기존 계약)(?: 금액)?\s+\{V\}가\s+유지되(?:고|며)\s+"
            r"\{D\}부터\s+추가\s*\{V\}(?:을|를)\s+반영한다\.(?:[^{}]*)", shape
        ):
            return None
    chars = list(text)
    chars[hit.start("particle")] = "이"
    for day in days:
        try:
            date(2001, int(day[1]), int(day[2]))
        except ValueError:
            return None
        chars[day.start():day.end()] = "x" * len(day[0])
    scan = "".join(chars)
    remainder = _WON.sub("", scan)
    if (_RISK_VALUE.search(remainder.replace("원계약 금액", "원계약")
                           .replace("기존 계약 금액", "기존 계약"))
            or any(ch.isnumeric() for ch in remainder)):
        return None
    return scan, [], spans


def protect_context(text, terms, detect):
    """Return None for the unchanged guard. Unknown or mixed cases never opt in."""
    article = "비용" in text and "인건비" in text and _HEAD.match(text)
    gate = text.startswith("#") and "별첨" in text and "잔금" in text
    if "원가" not in text and "착수금" not in text and not article and not gate:
        return None
    if (len(text) > 6000 or mail._normalize(text) != text
            or unicodedata.normalize("NFKC", text) != text):
        return None
    if (_BREAK.search(text) or mail._FINANCIAL_DOC.search(text)
            or any(unicodedata.category(ch) in {"Zp", "Zl"} for ch in text)):
        return None
    if compensation_review(text, contextual=True) or ambiguous_value(text):
        raise mail.MailHold("FINANCIAL_REVIEW")
    if "원가" not in text and "착수금" in text:
        return mask_schedule(text, terms, detect)
    if (text.count("원가") > 1 or (payment_label(text) and not gate) or _MIXED.search(text)
            or _MIXED.search("".join(text.split()))
            or re.search(r"[@<>₩$€]|(?i:krw|usd|eur|달러|유로)", text)
            or mail._PHONE.search(text) or mail._TAIL.search(text)
            or mail._request_context(text) != text
            or any(p.search(text) for p in (mail._NAMED_CONTACT, mail._ADDRESS,
                   mail._SIGNATURE, mail._AFFILIATED_LINE, mail._INTRO))):
        return None
    if not text.startswith("#") and re.search(r"[\[\]]", text):
        return None
    parsed = appendix(text) if gate else _parse_context(text)
    if parsed is None:
        return None
    scan, hidden, spans = parsed
    if gate and (_RISK_VALUE.search(scan) or any(c.isnumeric() for c in scan)
                 or re.search(r"[\[\]]", scan)):
        return None
    # Recheck ALL other expressions, including OCR collisions, on an equal-length
    # inspection copy. The dictionary and NER always inspect the unmodified source.
    if extra_span(scan) is not None:
        return None
    marks = mail._price_marks(scan, {"AMOUNT": 0, "UNIT_PRICE": 0}, analysis=True, contract=True)
    if [(a, b) for a, b, _ in marks] != spans:
        raise mail.MailHold("FINANCIAL_REVIEW")
    if any(re.search(re.escape(mail._normalize(t.strip())), text, re.I) for t in terms):
        raise mail.MailHold("RESIDUAL_REVIEW")
    if list(detect(text)):
        raise mail.MailHold("RESIDUAL_REVIEW")
    all_marks = sorted(marks + hidden)
    safe = mail._redact(text, all_marks)
    mail._risk(safe)
    if any(unicodedata.normalize("NFKC", t.strip()).casefold() in safe.casefold() for t in terms):
        raise mail.MailHold("RESIDUAL_REVIEW")
    safe = mail._redact(text, all_marks, original=text)
    if spans and text.startswith("#"):
        # Delimit a verified calendar field from the following noun.
        # Keep the full date, rather than letting the day look like a price.
        safe = re.sub(r"(\d\d/\d\d)(?=\s+원계약\s+\[AMOUNT_)", r"(\1)", safe)
    return safe

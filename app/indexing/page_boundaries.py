"""Conservative PDF boundary recovery. Unconfirmed links stay separate."""
from contextlib import closing
import re

from .b1_units import ntok

_CONTINUED = re.compile(r"[(（]\s*(?:continued|계속)\s*[)）]\s*$", re.I)
_ID = re.compile(r"([A-Z][A-Z0-9]*-)(\d+)")
_AMOUNT = re.compile(r"[$₩]?\s*-?\d[\d,]*(?:\.\d+)?%?")
_RULE = re.compile(r"[|:\-\s]+")
_BODY = re.compile(r"^[^#|*\[>(\d-].+")
_NEXT = re.compile(r"^(?:[a-z]|(?:및|또는|이내에|경우|따라|위해|대하여)\s)")
_NOT_BODY = re.compile(r"^(?:Table\b|Figure\b|Footnote\b|Section\b|표\s|그림\s|각주\s|제\s*\d+\s*[조항])", re.I)


class ParsedPages(list):
    """Retain page and recovery metadata through the existing list interface."""

    def __init__(self, pages, repairs=(), scanned=()):
        super().__init__(pages)
        self.repairs = list(repairs)
        self.scanned = list(scanned)


def _cells(line):
    return [cell.strip() for cell in line.strip().removeprefix("|").removesuffix("|").split("|")]


def _tables(lines):
    start = 0
    while start < len(lines):
        if not lines[start].startswith("|"):
            start += 1
            continue
        end = start + 1
        while end < len(lines) and lines[end].startswith("|"):
            end += 1
        if end - start >= 3 and _RULE.fullmatch(lines[start + 1]):
            yield start, end
        start = end


def _caption(lines, start):
    return next((line.strip("# ") for line in reversed(lines[:start]) if line.strip()), "")


def _row(cells):
    return "| " + " | ".join(cells) + " |"


def _find(text, value):
    with closing(text.search(value, match_case=True, match_whole_word=True)) as hits:
        hit = hits.get_next()
        if not hit or hits.get_next():
            return None
        return text.get_charbox(hit[0])


def _grid_rows(text, header_boxes, top, bottom):
    # Text baselines and column starts are measured from the source PDF.
    left = header_boxes[0][0] - 4
    levels = []
    for index in range(text.count_chars()):
        char = text.get_text_range(index, 1)
        if not char.strip():
            continue
        x, y, _, _ = text.get_charbox(index)
        if x >= left and bottom <= y < top:
            levels.append(y)
    centers = []
    for y in sorted(levels, reverse=True):
        if not centers or abs(y - centers[-1]) > 6:
            centers.append(y)
    if not centers or any(a - b < 8 for a, b in zip(centers, centers[1:])):
        return []
    edges = [box[0] - 4 for box in header_boxes]
    # Use a generous final bound. Additional text in the last cell fails the amount guard.
    right = edges[-1] + 1000
    return [[
        " ".join(text.get_text_bounded(a, y - 6, b, y + 12).split())
        for a, b in zip(edges, [*edges[1:], right])
    ] for y in centers]


def _recover(left_page, right_page, header, last_id, caption):
    with closing(left_page.get_textpage()) as left, closing(right_page.get_textpage()) as right:
        boxes = [_find(left, title) for title in header]
        caption_box = _find(right, caption)
        bottom_box = _find(right, last_id)
        if not all(boxes) or not caption_box or not bottom_box:
            return []
        if any(a[0] + 15 >= b[0] or abs(a[1] - b[1]) > 4 for a, b in zip(boxes, boxes[1:])):
            return []
        return _grid_rows(right, boxes, caption_box[1] - 5, bottom_box[1] - 4)


def _repair_split_row(source, index, left, right):
    left_tables, right_tables = list(_tables(left)), list(_tables(right))
    if not left_tables or not right_tables:
        return None
    a, b = left_tables[-1]
    c, d = right_tables[0]
    title, continuation = _caption(left, a), _caption(right, c)
    if not title or not _CONTINUED.search(continuation) or len(title) > 100:
        return None
    # A continued caption must match the prior caption exactly or its explicit ID prefix.
    label = _CONTINUED.sub("", continuation).strip()
    if label != title and not title.startswith(label + ". "):
        return None
    if any(line.strip("# ") != continuation for line in right[:c] if line.strip()):
        return None
    header, partial = _cells(left[a]), _cells(left[b - 1])
    if len(header) != 3 or len(partial) != 3 or partial[-1] or not partial[1]:
        return None
    before = _ID.fullmatch(partial[0])
    last_id = _cells(right[d - 1])[0]
    after = _ID.fullmatch(last_id)
    if not before or not after or before[1] != after[1]:
        return None
    with closing(source[index]) as left_page, closing(source[index + 1]) as right_page:
        rows = _recover(left_page, right_page, header, last_id, continuation)
    if len(rows) < 2:
        return None
    fragment, *following = rows
    if fragment[0] or not fragment[1] or not _AMOUNT.fullmatch(fragment[-1]):
        return None
    for offset, row in enumerate(following, 1):
        identifier = _ID.fullmatch(row[0])
        if (not identifier or identifier[1] != before[1] or
                int(identifier[2]) != int(before[2]) + offset or
                not row[1] or not _AMOUNT.fullmatch(row[-1])):
            return None
    if following[-1][0] != last_id:
        return None
    restored = _row([partial[0], partial[1] + " " + fragment[1], fragment[2]])
    if len(restored) > 400 or ntok(title + "\n" + restored) > 500:
        return None
    del left[b - 1]
    right[c:d] = [_row(header), _row(["---"] * len(header)), *map(_row, following)]
    return {"heading": title, "text": restored, "page": index + 1}


def repair_tables(source, pages, scanned):
    lines = [page.splitlines() for page in pages]
    repairs = []
    for index in range(len(lines) - 1):
        if {index + 1, index + 2} & scanned:
            continue
        if repair := _repair_split_row(source, index, lines[index], lines[index + 1]):
            repairs.append(repair)
    for index, content in enumerate(lines):
        if index + 1 not in scanned:
            for start, end in reversed(list(_tables(content))):
                rows = [_cells(content[start]), *map(_cells, content[start + 2:end])]
                ids = [_ID.fullmatch(row[0]) for row in rows]
                if (all(ids) and len({m[1] for m in ids}) == 1 and
                        all(len(row) == len(rows[0]) and _AMOUNT.fullmatch(row[-1]) for row in rows)):
                    header = _row([f"Column {i}" for i in range(1, len(rows[0]) + 1)])
                    content[start:start + 2] = [header, content[start + 1], content[start]]
        pages[index] = "\n".join(content)
    return repairs


def restore_sentences(pages, repairs, scanned):
    for i, (left, right) in enumerate(zip(pages, pages[1:]), 1):
        if {i, i + 1} & scanned:
            continue
        before = [line.strip() for line in left.splitlines() if line.strip()]
        after = [line.strip() for line in right.splitlines() if line.strip()]
        if not before or not after:
            continue
        end, start = before[-1], after[0]
        if _CONTINUED.search(start) and any(r["page"] == i for r in repairs):
            # The verified continued table may precede the paragraph continuation.
            start = next((line for line in after[1:] if not line.startswith("|")), "")
        if (not _BODY.match(end) or not _BODY.match(start) or _NOT_BODY.match(end) or
                _NOT_BODY.match(start) or end[-1] in ".!?。！？:" or not _NEXT.match(start)):
            continue
        stop = re.search(r"[.!?。！？](?:\s|$)", start)
        if not stop:
            continue
        sentence = end + " " + start[:stop.start() + 1]
        if len(sentence) <= 400 and ntok("페이지를 넘는 본문\n" + sentence) <= 500:
            repairs.append({"heading": "페이지를 넘는 본문", "text": sentence, "page": i})
    return pages

from contextlib import nullcontext

from app.indexing import page_boundaries as boundaries
from app.indexing.pdf_r2 import build_chunks


def test_sentence_recovers_both_pages_without_merging_new_sections_or_scans():
    prefix = "The acceptance period begins after written"
    suffix = "approval and lasts fifteen business days."
    pages = boundaries.ParsedPages([prefix, suffix])
    _, chunks = build_chunks("boundary", pages)
    recovered = next(c for c in chunks if c["page"] == 1 and c["page_end"] == 2)
    assert " ".join(recovered["text"].split()) == f"{prefix} {suffix}"
    assert sum(c["page"] == 1 and c["page_end"] == 2 for c in chunks) == 1

    for pages in (
        boundaries.ParsedPages([prefix, "## New section\n" + suffix]),
        boundaries.ParsedPages([prefix, suffix], scanned=[2]),
    ):
        repairs = []
        boundaries.restore_sentences(pages, repairs, set(pages.scanned))
        assert not repairs


def test_table_repairs_only_verified_continuation_and_keeps_independent_first_row(monkeypatch):
    left = "## Table D. Schedule\n| ID | Milestone | Amount |\n| --- | --- | --- |\n| D-03 | Acceptance begins | |"
    right = (
        "## Table D (continued)\n| D-04 | once accepted Deploy | 3100 4100 |\n"
        "| --- | --- | --- |\n| D-05 | Closeout | 5000 |\n\n"
        "Table E. Independent\n| E-01 | Draft | 90 |\n| --- | --- | --- |\n| E-02 | Draft | 91 |"
    )
    monkeypatch.setattr(boundaries, "closing", nullcontext)
    monkeypatch.setattr(boundaries, "_recover", lambda *_: [
        ["", "once accepted", "3100"], ["D-04", "Deploy", "4100"], ["D-05", "Closeout", "5000"]
    ])
    pages = [left, right]
    repairs = boundaries.repair_tables([None, None], pages, set())
    assert repairs == [{"heading": "Table D. Schedule",
                        "text": "| D-03 | Acceptance begins once accepted | 3100 |", "page": 1}]
    assert "3100 4100" not in pages[1]
    _, chunks = build_chunks("boundary", boundaries.ParsedPages(pages, repairs))
    assert any(c["text"] == "| D-04 | Deploy | 4100 |" and c["page"] == 2 for c in chunks)
    assert any("E-01 | Draft | 90" in c["text"] and c["page"] == 2 for c in chunks)
    for variant, scanned in ((right.replace("Table D (continued)", "Table E (continued)"), set()), (right, {2})):
        pages = [left, variant]
        assert boundaries.repair_tables([None, None], pages, scanned) == []
        assert "3100 4100" in pages[1]

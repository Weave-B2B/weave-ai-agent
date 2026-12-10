from app.indexing.pdf_r2 import attach_section_codes, restore_heading_codes


def _run(page, source):
    return attach_section_codes(restore_heading_codes(page, source))


def test_restores_article_code_dropped_by_docling():
    page = "## 제15조 손해배상\n\n당사자는 배상한다."
    out = _run(page, ["제15조 손해배상 C-15", "당사자는 배상한다."])
    assert out.startswith("## 제15조 손해배상 (C-15)")


def test_restores_section_code_as_bracket():
    page = "## 03. 제외 및 분기 조건\n\n본문"
    out = _run(page, ["03. 제외 및 분기 조건 CO-03"])
    assert out.startswith("## 03. 제외 및 분기 조건 [CO-03]")


def test_title_starting_with_same_code_gets_bracket():
    page = "## FR-05. 음성 입력(STT)\n\n본문"
    out = _run(page, ["FR-05. 음성 입력(STT) FR-05"])
    assert out.startswith("## FR-05. 음성 입력(STT) [FR-05]")


def test_keeps_code_already_on_next_line_once():
    page = "## 제14조 하자담보 책임\n\nC-14\n\n본문"
    out = _run(page, ["제14조 하자담보 책임 C-14"])
    assert out.count("C-14") == 1 and out.startswith("## 제14조 하자담보 책임 (C-14)")


def test_ignores_body_lines_and_other_titles():
    page = "## 제2조 대금\n\n대금은 C-04에 따른다."
    out = _run(page, ["제2조 대금", "대금은 C-04에 따른다.", "다른 제목 C-09"])
    assert out == page

"""파서별 Agent2 판정 차이 실험 — 기존 파서(legacy)가 약한 조건 4가지 (#158).

    python -m eval.embedding_compare.parser_stress make scan|layout      # TripBranch 기준선 문서 변형 PDF 생성
    python -m eval.embedding_compare.parser_stress chunk scan|layout --parser v7|legacy
    python -m eval.embedding_compare.parser_stress run EXP --parser v7|legacy --reps 2
    python -m eval.embedding_compare.parser_stress score EXP --parser v7|legacy

실험(EXP)
- svc:    서비스 경로. 원본 PDF. 청크가 임베딩 한도(8,191토큰)를 넘는 문서는 색인 실패로 보고 KB에서 뺀다.
- scan:   TripBranch 기준선 5개 문서를 이미지만 있는 PDF(150dpi 회색조)로 바꾼다. TripBranch 사례만 실행.
- layout: TripBranch 기준선 5개 문서를 2단 배치·조항 코드 앞 제목으로 다시 조판한다. TripBranch 사례만 실행.
- svc500: svc와 같되 기존 파서 청크를 500토큰 단위로 다시 자른다(제목은 그대로, 조항 경계는 보지 않음).
- wide500: wide와 같되 svc500처럼 500토큰으로 다시 자른다.
- wide:   기준선마다 다른 프로젝트 문서 전부(참고 기록 포함)를 섞어 KB를 키운다. 전체 사례 실행.

공통: 검색은 하이브리드(단어 + text-embedding-3-small). 모든 실험에서 한도를 넘는 청크가 있는 문서는 뺀다(서비스와 같음).
정답 근거·채점은 agent2_compare와 같다(원본 v7 청크 기준, 본문 겹침·조항 코드로 인정).
v7 전사 fallback은 서비스 기본값(PDF_R2_TRANSCRIBE_PROVIDER, 기본 Bedrock Haiku 4.5)을 그대로 쓴다.
출력: data/index/compare/stress/ (gitignore).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from eval.embedding_compare import agent2_compare as ac  # noqa: E402
from eval.embedding_compare.packs import CACHE, CHUNKS, DIRS, nfc  # noqa: E402

ROOT_OUT = CACHE / "stress"
TB_DOCS = ["CO-TB-001-v2.0", "CTR-TB-001-v2.0", "SOW-TB-001-v2.0", "FSP-TB-001-v2.0", "QUO-TB-001-v2.0"]
CONFIG = "text-embedding-3-small"
LIMIT = 8191


def _tokens(text: str) -> int:
    import tiktoken
    return len(tiktoken.get_encoding("cl100k_base").encode(text))


# ---------- 변형 PDF ----------
def make_scan() -> None:
    from PIL import Image, ImageFilter
    out = ROOT_OUT / "pdfs" / "scan"
    out.mkdir(parents=True, exist_ok=True)
    for d in TB_DOCS:
        src = DIRS["trip"] / f"{d}.pdf"
        png = subprocess.run(["pdftoppm", "-r", "150", "-gray", "-png", str(src), str(out / "_p")], check=True)
        pages = sorted(out.glob("_p*.png"))
        imgs = [Image.open(p).convert("L").filter(ImageFilter.GaussianBlur(0.6)).rotate(0.4, fillcolor=255)
                for p in pages]
        imgs[0].save(out / f"{d}.pdf", save_all=True, append_images=imgs[1:], resolution=150)
        for p in pages:
            p.unlink()
        print("scan", d, len(imgs), "pages", flush=True)
    del png


def _flowables(text: str, st: dict) -> list:
    """v7 청크 본문(마크다운)을 조판 요소로. 제목 '## 이름 [코드]'는 '코드. 이름'으로 코드를 앞에 둔다."""
    from reportlab.platypus import Paragraph, Table, TableStyle
    from xml.sax.saxutils import escape
    out, table = [], []

    def flush():
        if table:
            rows = [[Paragraph(escape(c.strip()), st["cell"]) for c in r.strip("|").split("|")]
                    for r in table if not re.fullmatch(r"\|[\s\-|:]+\|", r)]
            width = max(len(r) for r in rows)
            rows = [r + [""] * (width - len(r)) for r in rows]
            t = Table(rows, colWidths=[st["col"] / width] * width, repeatRows=0)
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, "#888888"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            out.append(t)
            table.clear()
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("|"):
            table.append(s)
            continue
        flush()
        if not s:
            continue
        if m := re.match(r"^#+\s*(.*?)\s*(?:\[([A-Z0-9-]+)\])?$", s):
            name, code = m.group(1), m.group(2)
            out.append(Paragraph(escape(f"{code}. {name}" if code else name), st["h"]))
        else:
            out.append(Paragraph(escape(s), st["p"]))
    flush()
    return out


def make_layout() -> None:
    """2단 배치 + 조항 코드를 제목 앞에 두는 양식으로 다시 조판한다(글자층 있는 디지털 PDF)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate
    pdfmetrics.registerFont(TTFont("KR", "/Library/Fonts/Arial Unicode.ttf"))
    out = ROOT_OUT / "pdfs" / "layout"
    out.mkdir(parents=True, exist_ok=True)
    chunks = json.loads(CHUNKS.read_text(encoding="utf-8"))["trip"]
    w, h = A4
    m, gap = 16 * mm, 6 * mm
    col = (w - 2 * m - gap) / 2
    st = {"col": col, "p": ParagraphStyle("p", fontName="KR", fontSize=8.5, leading=11),
          "cell": ParagraphStyle("c", fontName="KR", fontSize=7, leading=8.5),
          "h": ParagraphStyle("h", fontName="KR", fontSize=10, leading=13, spaceBefore=6, spaceAfter=2)}
    for d in TB_DOCS:
        doc = BaseDocTemplate(str(out / f"{d}.pdf"), pagesize=A4)
        frames = [Frame(m, m, col, h - 2 * m, id="l"), Frame(m + col + gap, m, col, h - 2 * m, id="r")]
        doc.addPageTemplates([PageTemplate(id="two", frames=frames)])
        story = [f for c in chunks if c["doc_id"] == d for f in _flowables(c["text"], st)]
        doc.build(story)
        print("layout", d, flush=True)


# ---------- 청크 ----------
def _chunk_file(variant: str, parser: str) -> Path:
    return ROOT_OUT / f"chunks_{variant}_{parser}.json"


def chunk(variant: str, parser: str) -> None:
    """TripBranch 기준선 문서만 변형 PDF로 다시 읽고, 나머지는 원본 파서 청크를 그대로 쓴다."""
    from app.core.config import settings
    from app.indexing import pdf_r2
    from app.kb.pdf_parser import parse_pdf, to_chunks
    base = json.loads((CHUNKS if parser == "v7" else CACHE / f"packs_chunks_{parser}.json").read_text(encoding="utf-8"))
    transcribe = pdf_r2.build_transcriber(settings.pdf_r2_transcribe_provider, settings.pdf_r2_transcribe_model,
                                          openai_key=settings.pdf_r2_openai_api_key, region=settings.aws_region)
    trip = [c for c in base["trip"] if c["doc_id"] not in TB_DOCS]
    for d in TB_DOCS:
        f = ROOT_OUT / "pdfs" / variant / f"{d}.pdf"
        if parser == "legacy":
            try:
                pages, secs = parse_pdf(f)
                chunks = to_chunks(d, pages, secs)
            except Exception as exc:                 # 글자층이 없으면 파서가 멈출 수 있다 → 문서 실패
                print(d, "legacy 실패:", type(exc).__name__, str(exc)[:120], flush=True)
                chunks = []
        else:
            pages, decisions = pdf_r2.extract_pages(f.read_bytes(), d, transcribe)
            _, chunks = pdf_r2.build_chunks(d, pages)
            print(d, "전사 fallback", len(decisions), "쪽", flush=True)
        trip += [{"chunk_id": f"{d}:{c['section_id']}", "doc_id": d, "section_id": c["section_id"],
                  "heading": c["heading"], "text": c["text"]} for c in chunks]
        print(variant, parser, d, len(chunks), "chunks", flush=True)
    ROOT_OUT.mkdir(parents=True, exist_ok=True)
    _chunk_file(variant, parser).write_text(json.dumps({"kms": base["kms"], "trip": trip}, ensure_ascii=False),
                                            encoding="utf-8")


# ---------- 실험 구성 ----------
def _drop_oversize(chunks: dict) -> tuple[dict, list[str]]:
    """서비스는 문서 단위로 임베딩한다. 한도를 넘는 청크가 하나라도 있으면 그 문서는 색인되지 않는다."""
    over = sorted({c["doc_id"] for p in chunks for c in chunks[p] if _tokens(c["heading"] + "\n" + c["text"]) > LIMIT})
    return {p: [c for c in chunks[p] if c["doc_id"] not in over] for p in chunks}, over


def _split500(chunks: dict) -> dict:
    """길이로만 자른다. 각 조각은 원래 청크의 제목(머리표)을 그대로 쓴다."""
    import tiktoken
    enc = tiktoken.get_encoding("cl100k_base")
    out = {}
    for p, rows in chunks.items():
        out[p] = []
        for c in rows:
            toks = enc.encode(c["text"])
            if len(toks) <= 500:
                out[p].append(c)
                continue
            for n, i in enumerate(range(0, len(toks), 500), 1):
                sid = f"{c['section_id']}-p{n}"
                out[p].append(dict(c, section_id=sid, chunk_id=f"{c['doc_id']}:{sid}", text=enc.decode(toks[i:i + 500])))
    return out


def setup(exp: str, parser: str) -> None:
    ac._set_parser(parser)
    out = ROOT_OUT / f"{exp}_{parser}"
    ac.OUT, ac.KB, ac.EVAL, ac.IDX, ac.RUNS = out, out / "kb", out / "eval", out / "idx", out / "runs"
    if exp in ("scan", "layout"):
        src = _chunk_file(exp, parser)
        ac.CASES = [c for c in ac.CASES if c[0].startswith("T-")]
    else:
        src = ac.CHUNKS if parser == "v7" else CACHE / f"packs_chunks_{parser}.json"
    chunks = json.loads(src.read_text(encoding="utf-8"))
    if exp.endswith("500"):
        chunks = _split500(chunks)
    if exp.startswith("wide"):                         # 다른 프로젝트 문서 전부를 각 기준선에 섞는다
        other = {"P-KMS": "trip", "P-TB": "kms"}
        extra = {}
        for proj, pack in other.items():
            for c in list(chunks[pack]):
                did = f"{c['doc_id']}@{proj}"
                extra.setdefault(did, proj)
                chunks["kms" if proj == "P-KMS" else "trip"].append(dict(c, doc_id=did, chunk_id=f"{did}:{c['section_id']}"))
        for did, proj in extra.items():
            ac.DOCS[did] = (proj, "reference", "2026-09-01", 5)
        for bl in ac.BASELINES.values():
            bl["document_ids"] = bl["document_ids"] + [d for d, p in extra.items() if p == bl["project_id"]]
    chunks, over = _drop_oversize(chunks)
    out.mkdir(parents=True, exist_ok=True)
    ac.CHUNK_FILE = out / "chunks.json"
    ac.CHUNK_FILE.write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    n = sum(len(v) for v in chunks.values())
    print(f"[{exp}/{parser}] 색인 실패로 뺀 문서 {over or '없음'}, 청크 {n}", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("make", "chunk", "run", "score"))
    ap.add_argument("exp", choices=("svc", "svc500", "scan", "layout", "wide", "wide500"))
    ap.add_argument("--parser", choices=("v7", "legacy"), default="v7")
    ap.add_argument("--reps", type=int, default=2)
    a = ap.parse_args(argv)
    if a.cmd == "make":
        {"scan": make_scan, "layout": make_layout}[a.exp]()
    elif a.cmd == "chunk":
        chunk(a.exp, a.parser)
    else:
        setup(a.exp, a.parser)
        if a.cmd == "run":
            ac.build()
            ac.index([CONFIG])
            ac.run([CONFIG], a.reps)
        ac.score()
    return 0


if __name__ == "__main__":
    sys.exit(main())

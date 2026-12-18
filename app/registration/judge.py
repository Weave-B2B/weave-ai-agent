"""문서 자동 등록 판단: PDF 첫 쪽 텍스트와 보관함 목록으로 종류·새 문서/새 버전·버전·문서명·효력일·초안 여부를 정한다.

LLM 호출은 한 번이다. 텍스트 층이 없는 첫 쪽(스캔)은 색인과 같은 전사 함수로 읽는다.
설계: weave-frontend docs/document-auto-register.md 5장·9장.
"""
from __future__ import annotations

import io
import json
import logging
from contextlib import closing
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

log = logging.getLogger(__name__)

# 세부 유형 20종(일정·공수 자료 제외). 값은 백엔드 DocumentSubtype 이름과 같다.
SUBTYPES: dict[str, str] = {
    "CONTRACT": "계약서",
    "AMENDMENT": "변경계약서 (변경합의서 포함: 원계약의 범위·금액·기간을 바꾸는 합의)",
    "SUPPLEMENTARY_AGREEMENT": "부속합의서 (원계약을 바꾸지 않고 덧붙이는 별도 합의: 보안·비밀유지·유지보수 등)",
    "STATEMENT_OF_WORK": "과업지시서",
    "REQUIREMENTS_DEFINITION": "요구사항정의서",
    "FUNCTIONAL_SPEC": "기능명세서",
    "SCREEN_DESIGN": "화면설계서",
    "QUOTATION": "견적서",
    "COST_BREAKDOWN": "산출내역서",
    "CONTRACT_AMOUNT": "계약금액 관련 문서",
    "CHANGE_REQUEST": "변경요청서 (고객이 변경을 요청한 문서. 승인·합의 전)",
    "CHANGE_APPROVAL": "변경승인서 (변경을 승인한 문서)",
    "APPROVAL_CONFIRMATION": "승인 확인서",
    "ACCEPTANCE_CONFIRMATION": "검수확인서 (검수 완료를 확인·서명한 문서)",
    "INSPECTION_DEFECT_RECORD": "검수·결함 기록 (검수 결과·결함 목록 기록)",
    "MEETING_MINUTES": "회의록",
    "WORK_REPORT": "업무보고서",
    "REQUIREMENTS_REVIEW_REPORT": "요구사항 검토 보고서",
    "REFERENCE": "참고자료",
    "CUSTOMER_MATERIAL": "고객 전달 자료",
    "UNCLASSIFIED": "미분류 자료",
}

TEXT_LIMIT = 6000
MIN_TEXT_CHARS = 80  # 첫 두 쪽 글자가 이보다 적으면 스캔으로 보고 첫 쪽을 전사한다


class ArchiveDocument(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)
    document_id: str
    title: str
    document_code: str | None = None
    document_subtype: str | None = None
    latest_version_no: int | None = None
    latest_version_label: str | None = None
    latest_filename: str | None = None


class JudgeRequest(BaseModel):
    project_id: str | None = None
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)
    object_key: str = Field(min_length=1)
    bucket: str | None = None
    mime_type: str = "application/pdf"
    filename: str = Field(min_length=1, max_length=500)
    archive: list[ArchiveDocument] = Field(default_factory=list, max_length=500)


class Judgement(BaseModel):
    subtype: Literal[tuple(SUBTYPES)]  # type: ignore[valid-type]
    subtype_confidence: Literal["high", "low"]
    title: str | None = Field(description="표지의 정식 문서 제목. 버전·문서번호는 넣지 않는다. 읽지 못하면 null")
    doc_number: str | None = Field(description="표지의 문서번호. 버전 꼬리(-v2.0 등)는 뺀다. 없으면 null")
    version_label: str | None = Field(description="표지에 적힌 버전(예: 2.0, 0.2). 없으면 null")
    effective_date: str | None = Field(description="효력일·시행일 YYYY-MM-DD. 표지에 없으면 null")
    draft_or_unapproved: bool = Field(description="초안·미승인·접수(미승인)·검토용 같은 표시가 있으면 true")
    draft_evidence: str | None = Field(description="초안·미승인 판단에 쓴 표지 문구. 없으면 null")
    link: Literal["new", "new_version", "same_as_existing"]
    link_document_id: str | None = Field(description="new_version·same_as_existing이면 보관함 문서 ID")
    link_confidence: Literal["high", "low"]
    reason: str = Field(description="판단 근거 한 줄(40자 안팎). 무엇을 보고 정했는지만, 예: \"표지에 기능명세서로 적혀 있음\"")


class JudgeResponse(BaseModel):
    masking: dict | None = None
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)
    subtype: str
    subtype_confidence: str
    title: str | None
    doc_number: str | None
    version_label: str | None
    effective_date: str | None
    draft_or_unapproved: bool
    draft_evidence: str | None
    link: str
    link_document_id: str | None
    link_confidence: str
    reason: str
    scanned: bool = False
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


SYSTEM = """너는 프로젝트 문서 보관함의 등록 도우미다. 사용자가 올린 PDF 한 개의 첫 쪽 텍스트와 현재 보관함 목록을 보고 등록 정보를 정한다.
- subtype: 아래 종류 중 하나. 표지의 문서 유형·제목·문서번호 형식으로 고른다. 맞는 것이 없으면 가장 가까운 것을 고르고 subtype_confidence를 low로 한다.
- link: 보관함에 같은 문서(같은 문서번호 계열, 또는 제목·내용이 같은 문서)가 있으면 new_version, 버전까지 같으면 same_as_existing, 없으면 new.
  파일 이름은 참고만 하고 표지 내용을 우선한다. 문서번호나 제목이 애매하면 link_confidence를 low로 한다.
- 다른 문서를 가리키기만 하는 문서(예: 변경요청서가 언급한 계약서)는 그 문서의 새 버전이 아니다.
- 모르는 값은 지어내지 말고 null로 둔다.
종류 목록:
""" + "\n".join(f"- {k}: {v}" for k, v in SUBTYPES.items())


def first_page_text(pdf: bytes, transcribe: Callable[[bytes, int], str] | None) -> tuple[str, bool]:
    """첫 두 쪽 텍스트. 글자층이 거의 없으면 첫 쪽 이미지를 전사한다. (텍스트, 전사 여부)"""
    import pypdfium2 as pdfium

    # pdfium은 한 프로세스에서 동시에 쓰면 프로세스가 죽는다(세그폴트). 색인과 같은 잠금으로 한 번에 하나만 읽는다
    from app.indexing.pdf_r2 import _pdf_lock

    with _pdf_lock, pdfium.PdfDocument(pdf) as doc:
        if not len(doc):
            raise ValueError("PDF에 페이지가 없습니다.")
        parts = []
        for index in range(min(2, len(doc))):
            with closing(doc[index]) as page, closing(page.get_textpage()) as textpage:
                parts.append(textpage.get_text_range())
        text = "\n".join(parts).strip()
        if len("".join(text.split())) >= MIN_TEXT_CHARS or transcribe is None:
            return text[:TEXT_LIMIT], False
        with closing(doc[0]) as page, closing(page.render(scale=150 / 72)) as bitmap:
            image = io.BytesIO()
            bitmap.to_pil().convert("RGB").save(image, format="PNG")
    return transcribe(image.getvalue(), 1)[:TEXT_LIMIT], True


def judge(llm, filename: str, text: str, archive: list[ArchiveDocument]) -> JudgeResponse:
    user = json.dumps({
        "filename": filename,
        "archive": [a.model_dump(exclude_none=True) for a in archive],
        "first_page_text": text,
    }, ensure_ascii=False)
    result = llm.complete_structured(system=SYSTEM, user=user, schema=Judgement, tool_name="submit_registration")
    parsed: Judgement = result.parsed
    ids = {a.document_id for a in archive}
    data = parsed.model_dump()
    if parsed.link != "new" and parsed.link_document_id not in ids:
        # 보관함에 없는 문서를 가리키면 새 문서로 두고 확인 필요로 표시한다
        data.update(link="new", link_document_id=None, link_confidence="low")
    if parsed.link == "new":
        data["link_document_id"] = None
    usage = getattr(result, "usage", None)
    return JudgeResponse(**data, model=getattr(result, "model_id", None),
                         input_tokens=getattr(usage, "input_tokens", 0) or 0,
                         output_tokens=getattr(usage, "output_tokens", 0) or 0)

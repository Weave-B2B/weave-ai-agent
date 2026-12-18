"""기준선 AI 추천 — 문서 표지를 읽어 규칙만으로는 알 수 없는 것을 판단한다 (weave-frontend/docs/baseline-ai-recommend.md 3장).

판단하는 것: 이 프로젝트 문서인지, 양측이 합의·승인한 문서인지, 효력일, 문서별 한 줄 이유, 기준선 전체 요약.
넣을지 말지, 버전, 사용중·추가·교체 표시는 백엔드 규칙이 정한다. 여기서는 판단 재료만 돌려준다.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
import logging
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

log = logging.getLogger(__name__)

TEXT_PER_DOC = 1500   # 문서 하나에서 읽는 표지 글자 수 (문서가 많아도 한 번에 판단할 수 있게)
MAX_DOCS = 40


class _Camel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class Candidate(_Camel):
    document_version_id: str
    title: str
    subtype: str | None = None
    version_no: int | None = None
    in_current: bool = False
    current_version_no: int | None = None
    object_key: str | None = None
    bucket: str | None = None
    mime_type: str = "application/pdf"
    version_note: str | None = None


class RecommendRequest(_Camel):
    project_id: str | None = None
    project_name: str
    customer_name: str | None = None
    candidates: list[Candidate] = Field(default_factory=list, max_length=MAX_DOCS)


class DocAssessment(BaseModel):
    document_version_id: str
    same_project: Literal["yes", "no", "unclear"] = Field(description="표지의 프로젝트명·발주사가 이 프로젝트와 맞으면 yes, 다른 프로젝트면 no, 표지에 단서가 없으면 unclear")
    agreed: Literal["agreed", "not_agreed", "unclear", "not_applicable"] = Field(
        description="양측 서명·승인·체결 표시가 있으면 agreed, 요청·초안·검토 중·합의 전이면 not_agreed, 알 수 없으면 unclear, 회의록·참고자료처럼 합의 대상이 아니면 not_applicable")
    effective_date: str | None = Field(description="표지에 적힌 효력일·시행일·체결일 YYYY-MM-DD. 없으면 null")
    reason: str = Field(description="판단 근거 한 줄(40자 안팎). 예: \"양사 서명 확인, 효력일 12-11\"")
    cover_project: str | None = Field(default=None, description="표지에 적힌 프로젝트·서비스의 고유 이름 한 단어(예: TripBranch, HEAPY, K-Manner). 설명어(정보시스템 구축, 서비스 등)는 빼고, 없으면 null")


class Recommendation(BaseModel):
    documents: list[DocAssessment]
    summary: str = Field(description="새 기준선이 필요한 이유 한두 문장. 지금 기준선에 없던 합의·변경이 무엇인지 중심으로. 바뀔 것이 없으면 그렇게 적는다")


class AssessmentOut(_Camel):
    document_version_id: str
    same_project: str
    agreed: str
    effective_date: str | None
    reason: str
    text_read: bool
    cover_project: str | None = None


class RecommendResponse(_Camel):
    masking: dict | None = None
    documents: list[AssessmentOut]
    summary: str
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


SYSTEM = """너는 SI 프로젝트의 기준선(판단 근거 문서 묶음) 구성을 돕는다.
프로젝트 정보와 문서마다 표지 첫 부분 글자를 받는다. 문서마다 아래를 판단해 submit_recommendation으로 낸다. 모든 문서에 대해 하나씩 낸다.
- same_project: 표지의 프로젝트명·서비스명·발주사가 주어진 프로젝트와 같은지. 다른 이름이 분명하면 no. 단서가 없으면 unclear. 추측으로 yes를 내지 않는다.
- agreed: 계약·변경합의·승인·검수 문서는 서명·승인·체결 표시가 있어야 agreed. 변경요청서·견적 초안·검토 중 문서는 not_agreed.
  회의록·보고서·참고자료처럼 합의 대상이 아닌 문서는 not_applicable. 표지 글자가 비어 있으면 unclear.
- effective_date: 표지에 적힌 효력일·시행일·체결일을 쓴다. 없으면 서명과 함께 적힌 날짜(검수일·확인일 등)를 쓴다. '2026년 12월 5일'은 2026-12-05로 바꾼다. 접수일·작성일·제시일은 효력일이 아니다. 지어내지 않는다.
- reason: 판단 근거 한 줄. 표지에서 본 것을 짧게.
- cover_project: 표지에 적힌 프로젝트·서비스의 고유 이름 한 단어만 쓴다(예: TripBranch). '정보시스템 구축', '서비스' 같은 설명어는 빼고, 같은 프로젝트는 같은 표기로. 없으면 null.
in_current=true는 이 버전이 지금 기준선에 들어 있다는 뜻이다. current_version_no가 version_no보다 작으면 지금 기준선은 옛 버전이고 이 문서는 새 버전(교체 후보)이다.
summary는 지금 기준선과 비교해 새로 합의되거나 바뀐 문서가 무엇인지 한두 문장으로 적는다."""


BATCH = 10
PARALLEL = 4


def assess(llm, req: RecommendRequest, texts: dict[str, str]) -> RecommendResponse:
    docs = [{
        "document_version_id": c.document_version_id, "title": c.title, "subtype": c.subtype, "version_no": c.version_no,
        "in_current": c.in_current, "current_version_no": c.current_version_no, "version_note": c.version_note, "cover_text": texts.get(c.document_version_id, "")[:TEXT_PER_DOC],
    } for c in req.candidates]
    project = {"name": req.project_name, "customer": req.customer_name}
    # 문서가 많으면 한 번에 물을 때 느리고 몇 개를 빠뜨린다 — 작은 묶음으로 나눠 동시에 묻는다
    batches = [docs[i:i + BATCH] for i in range(0, len(docs), BATCH)] or [[]]

    def ask(batch):
        res = llm.complete_structured(system=SYSTEM, user=json.dumps({"project": project, "documents": batch}, ensure_ascii=False),
                                      schema=Recommendation, tool_name="submit_recommendation")
        got = {d.document_version_id: d for d in res.parsed.documents}
        skipped = [d for d in batch if d["document_version_id"] not in got]
        if skipped:   # 빠진 것만 한 번 더 묻는다 (실패해도 첫 판단은 쓴다)
            try:
                again = llm.complete_structured(system=SYSTEM, user=json.dumps({"project": project, "documents": skipped}, ensure_ascii=False),
                                                schema=Recommendation, tool_name="submit_recommendation").parsed
                for d in again.documents:
                    got.setdefault(d.document_version_id, d)
            except Exception:
                pass
        return res, got

    with ThreadPoolExecutor(max_workers=min(PARALLEL, len(batches))) as pool:
        answers = list(pool.map(ask, batches))   # 첫 묶음 실패는 그대로 올린다 (502)
    result = answers[0][0]
    by_id = {k: v for _, got in answers for k, v in got.items()}
    # 묶음이 여럿이면 묶음별 요약은 일부만 본 것이라 쓰지 않는다 (백엔드가 바뀐 문서 이름으로 요약)
    summary = result.parsed.summary if len(batches) == 1 else ""
    out = []
    for c in req.candidates:
        d = by_id.get(c.document_version_id)
        read = bool(texts.get(c.document_version_id))
        if d is None:   # 모델이 빠뜨린 문서는 알 수 없음으로 둔다
            out.append(AssessmentOut(document_version_id=c.document_version_id, same_project="unclear", agreed="unclear",
                                     effective_date=None, reason="AI가 이 문서를 판단하지 못했어요", text_read=read))
            continue
        out.append(AssessmentOut(document_version_id=c.document_version_id, same_project=d.same_project, agreed=d.agreed,
                                 effective_date=_date(d.effective_date), reason=d.reason[:200], text_read=read,
                                 cover_project=(d.cover_project or "").strip()[:60] or None))
    usage = getattr(result, "usage", None)
    return RecommendResponse(documents=out, summary=summary[:1000], model=getattr(result, "model_id", None),
                             input_tokens=getattr(usage, "input_tokens", 0) or 0, output_tokens=getattr(usage, "output_tokens", 0) or 0)


def _date(value: str | None) -> str | None:
    """YYYY-MM-DD 모양만 받는다. 모델이 다른 모양으로 내면 버린다"""
    if not value or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return None
    return value if value.replace("-", "").isdigit() else None

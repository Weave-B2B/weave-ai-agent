"""백엔드 → AI 문서 자동 등록 판단 (동기). 화면이 파일을 올린 뒤 백엔드가 등록 전에 호출한다.

원본은 색인과 같은 저장소(S3)에서 읽는다. 실패하면 5xx를 돌려주고, 백엔드는 화면에 "직접 확인"으로 알린다.
인증: 내부 토큰(X-Internal-Token = BACKEND_INTERNAL_TOKEN).
"""
import logging
from uuid import UUID

from app.agents.outbound_text import Protection
from app.agents.masking_report import capture
from app.indexing import local_ocr
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import ValidationError

from app.agents.base import AgentFailure
from app.api.internal_analysis_routes import AnalysisRoute, _require_token
from app.core.config import settings
from app.llm.factory import LlmConfigError, build_llm
from app.registration.baseline_recommend import RecommendRequest, RecommendResponse, assess
from app.registration.judge import JudgeRequest, JudgeResponse, first_page_text, judge

log = logging.getLogger(__name__)
router = APIRouter(route_class=AnalysisRoute, prefix="/internal/v1", tags=["Internal (Backend → AI)"])


@lru_cache
def get_llm():
    return build_llm(settings)


@lru_cache
def get_objects():
    from app.indexing.objects import S3Store
    return S3Store(settings.s3_endpoint or None, settings.s3_region,
                   settings.s3_access_key_id or None, settings.s3_secret_access_key or None)


def get_transcriber():
    from app.indexing import pdf_r2
    return pdf_r2.build_transcriber(settings.pdf_r2_transcribe_provider, settings.pdf_r2_transcribe_model,
                                    openai_key=settings.pdf_r2_openai_api_key, region=settings.aws_region)


def _policy(project, objects):
    if not settings.dlp_pdf_enabled:
        return None
    try:
        owners = set()
        for key, bucket in objects:
            if bucket and bucket != settings.s3_source_bucket:
                raise ValueError
            company, owner, file_id = key.split("/")
            if any(str(UUID(part)) != part for part in (company, owner, file_id)):
                raise ValueError
            owners.add((company, owner))
        if len(owners) != 1 or owners.pop()[1] != project:
            raise ValueError
        return Protection(project, "pdf") if settings.protects("pdf", project) else None
    except Exception:
        raise HTTPException(422, "문서 프로젝트와 보호 정책을 확인하세요.") from None


@router.post("/document-registration-judgments", response_model=JudgeResponse, response_model_by_alias=True)
def judge_registration(req: JudgeRequest, x_internal_token: Optional[str] = Header(None)) -> JudgeResponse:
    _require_token(x_internal_token)
    if req.mime_type != "application/pdf":
        raise HTTPException(422, "PDF만 판단합니다.")
    policy = _policy(req.project_id, [(req.object_key, req.bucket)])
    try:
        pdf = get_objects().get(req.bucket or settings.s3_source_bucket, req.object_key)
    except Exception as exc:  # noqa: BLE001 — 저장소 일시 장애
        log.warning("[registration] 원본 읽기 실패: %s", type(exc).__name__)
        raise HTTPException(502, "원본 읽기 실패") from None
    try:
        text, scanned = first_page_text(pdf, local_ocr.read_page if policy else get_transcriber())
    except Exception as exc:  # noqa: BLE001 — 깨진 PDF·전사 실패
        log.warning("[registration] 첫 쪽 읽기 실패: %s", type(exc).__name__)
        raise HTTPException(422, "첫 쪽을 읽지 못했습니다.") from None
    try:
        with capture(policy is not None) as report:
            filename, archive = req.filename, req.archive
            if policy:
                try:
                    if not text.strip():
                        raise ValueError
                    filename, text = policy.text(filename), policy.text(text)
                    archive = [type(a).model_validate(policy.data(a.model_dump())) for a in archive]
                except Exception:
                    raise HTTPException(422, "문서 보호 검사 보류") from None
        result = judge(get_llm(), filename, text, archive)
        if policy and result.link_document_id:
            ids = {policy.alias(a.document_id): a.document_id for a in req.archive}
            result = result.model_copy(update={"link_document_id": ids[result.link_document_id]})
    except LlmConfigError as exc:
        raise HTTPException(503, "모델 설정 오류") from None
    except (AgentFailure, ValidationError) as exc:
        log.warning("[registration] 판단 실패: %s", type(exc).__name__)
        raise HTTPException(502, "판단 실패") from None
    log.info("[registration] 판단 subtype=%s link=%s scanned=%s tokens=%s",
             result.subtype, result.link, scanned, result.input_tokens + result.output_tokens)
    return result.model_copy(update={"scanned": scanned, "masking": report.summary()})


@router.post("/baseline-recommendations", response_model=RecommendResponse, response_model_by_alias=True)
def recommend_baseline(req: RecommendRequest, x_internal_token: Optional[str] = Header(None)) -> RecommendResponse:
    """기준선 AI 추천 재료 — 문서마다 같은 프로젝트인지·합의됐는지·효력일·한 줄 이유, 그리고 전체 요약.

    표지는 글자층만 읽는다(스캔 문서는 전사하지 않고 '읽지 못함'으로 둔다). 문서가 많아도 수십 초 안에 끝내기 위해서다.
    """
    _require_token(x_internal_token)
    if not req.candidates:
        return RecommendResponse(documents=[], summary="추천할 문서가 없어요.")

    policy = _policy(req.project_id, [(c.object_key, c.bucket) for c in req.candidates])

    def cover(c) -> tuple[str, str]:
        if c.mime_type != "application/pdf" or not c.object_key:
            return c.document_version_id, ""
        try:
            pdf = get_objects().get(c.bucket or settings.s3_source_bucket, c.object_key)
            text, _ = first_page_text(pdf, None)
            return c.document_version_id, text
        except Exception as exc:  # noqa: BLE001 — 한 문서를 못 읽어도 나머지는 판단한다
            log.warning("[baseline-recommend] 표지 읽기 실패: %s", type(exc).__name__)
            return c.document_version_id, ""

    with ThreadPoolExecutor(max_workers=6) as pool:
        texts = dict(pool.map(cover, req.candidates))
    try:
        with capture(policy is not None) as report:
            if policy:
                try:
                    aliases = {policy.alias(c.document_version_id): c.document_version_id for c in req.candidates}
                    texts = {policy.alias(k): policy.text(v) for k, v in texts.items()}
                    candidates = [type(c).model_validate(policy.data(c.model_dump(exclude={"object_key", "bucket"})))
                                  for c in req.candidates]
                    req = req.model_copy(update={"candidates": candidates,
                        "project_name": policy.alias(req.project_name),
                        "customer_name": policy.alias(req.customer_name) if req.customer_name else None})
                except Exception:
                    raise HTTPException(422, "표지 보호 검사 보류") from None
        result = assess(get_llm(), req, texts)
        if policy:
            for doc in result.documents:
                doc.document_version_id = aliases[doc.document_version_id]
    except LlmConfigError as exc:
        raise HTTPException(503, "모델 설정 오류") from None
    except (AgentFailure, ValidationError) as exc:
        log.warning("[baseline-recommend] 판단 실패: %s", type(exc).__name__)
        raise HTTPException(502, "판단 실패") from None
    log.info("[baseline-recommend] 문서 %d개 판단 (표지 읽음 %d) tokens=%s", len(result.documents),
             sum(d.text_read for d in result.documents), result.input_tokens + result.output_tokens)
    return result.model_copy(update={"masking": report.summary()})

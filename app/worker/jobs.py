"""요청 큐 메시지 → 기존 실행 함수. 메시지 본문은 HTTP 요청 본문과 같다.

- 색인 요청 (weave-dev-index-request): A-MQ-01 IndexRequest → run_ingest
- 분석 요청 (weave-dev-analysis-request): {"aiAnalysisId", "analysisType", "input"}
    DECOMPOSITION → run_decomposition (Agent1), SCOPE → run_scope_analysis (Agent2), IMPACT → run_impact_analysis (Agent3),
    DOC_REVIEW → run_doc_review (문서 검토 에이전트, #93)
실행 함수는 에이전트 오류를 실패 결과로 바꿔 보내므로, 여기까지 올라오는 예외는 결과 발행 실패뿐이다.
"""
from __future__ import annotations

import time
from contextlib import nullcontext

from pydantic import ValidationError

from app.core.event_log import emit_event, error_payload, event_context
from app.worker.runner import Job, Unprocessable, RetryLater


def _otel_job_span(job_kind: str, key: str):
    try:
        from opentelemetry import trace  # type: ignore

        return trace.get_tracer(__name__).start_as_current_span(
            f"worker.{job_kind}",
            record_exception=False, set_status_on_exception=False,
            attributes={"weave.job_kind": job_kind, "weave.job_key": key},
        )
    except Exception:
        return nullcontext()


def _wrap_job(job_kind: str, key: str, fn, *, run_id: str | None = None, operation_id: str | None = None):
    def _run():
        started = time.perf_counter()
        with _otel_job_span(job_kind, key) as span:
            with event_context(run_id=run_id, operation_id=operation_id):
                emit_event("job", {"job_kind": job_kind, "key": key, "phase": "worker_start"})
                try:
                    result = fn()
                except RetryLater as deferred:
                    emit_event("job", {"job_kind": job_kind, "key": key, "phase": "worker_deferred", "delay_seconds": deferred.seconds})
                    raise
                except BaseException as exc:
                    if span is not None:
                        from opentelemetry.trace import StatusCode
                        span.set_status(StatusCode.ERROR)
                    emit_event(
                        "job",
                        {
                            "job_kind": job_kind,
                            "key": key,
                            "phase": "worker_error",
                            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                            **error_payload(exc),
                        },
                    )
                    raise
                emit_event(
                    "job",
                    {
                        "job_kind": job_kind,
                        "key": key,
                        "phase": "worker_done",
                        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    },
                )
                return result

    return _run


def index_job(body: dict) -> Job:
    from app.api import internal_ingest_routes as ingest
    from app.indexing.messages import IndexResult
    from app.indexing.pipeline import extraction_version_for

    try:
        req = ingest.IndexRequest.model_validate(body)
    except ValidationError:
        raise Unprocessable("색인 요청 형식 오류") from None

    def give_up() -> None:
        ingest._report(req.document_version_id, IndexResult(
            status="FAILED", request_id=req.request_id, document_version_id=req.document_version_id,
            failed_stage="EMBED", error_code="INDEXING_UNAVAILABLE", retryable=True,
            error_message="여러 번 시도했지만 색인 결과를 보내지 못했습니다.", extraction_version=extraction_version_for(req)))

    return Job(key=f"index:{req.request_id}", run=_wrap_job("index", f"index:{req.request_id}", lambda: ingest.run_ingest(req)), give_up=give_up)


def analysis_job(body: dict) -> Job:
    from app.api import internal_analysis_routes as analysis

    if isinstance(body, dict) and body.get("analysisType") == "ORCHESTRATION":
        return orchestration_job(body)
    try:
        req = analysis.AnalysisRequest.model_validate(body)
    except ValidationError:
        raise Unprocessable("분석 요청 형식 오류") from None
    key = f"analysis:{req.ai_analysis_id}"
    try:
        task, inp = analysis.resolve(req)
    except analysis.InvalidAnalysisRequest as e:
        # 입력이 틀린 요청은 다시 보내도 같다 — 실패로 알리고 끝낸다 (발행 실패는 재시도)
        return Job(key=key, run=lambda: analysis._report(req.ai_analysis_id, None, ("INVALID_INPUT", False)),
                   give_up=lambda: None)

    return Job(key=key, run=_wrap_job("analysis", key, lambda: task(req.ai_analysis_id, inp)),
               give_up=lambda: analysis._report(req.ai_analysis_id, None, ("INTERNAL_ERROR", True)))


def orchestration_job(body: dict) -> Job:
    from app.orchestration.continuation import OrchestrationRequest, continue_run

    try:
        req = OrchestrationRequest.model_validate(body)
    except ValidationError:
        raise Unprocessable("오케스트레이션 요청 형식 오류") from None
    def run():
        status = continue_run(req, defer_running=True)
        if status == "skipped":
            raise RetryLater(30)

    def give_up():
        raise RuntimeError("Orchestration delivery exhausted; retain for DLQ")

    job_key = f"orchestration:{req.run_id}:{req.operation_id}"
    return Job(
        key=job_key,
        run=_wrap_job("orchestration", job_key, run, run_id=req.run_id, operation_id=req.operation_id),
        give_up=give_up,
    )

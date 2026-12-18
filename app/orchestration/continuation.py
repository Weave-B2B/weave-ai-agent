"""오케스트레이션 이어 실행: 백엔드가 보낸 요청으로 run을 다음 대기 지점까지 실행한다.

시작·답변·재개 후 백엔드는 실행을 직접 기다리지 않고 이 요청을 보낸다.
- SQS: 분석 요청 큐에 {"analysisType": "ORCHESTRATION", ...}로 보내면 워커가 처리한다.
- HTTP: POST /internal/v1/orchestrations 로 보내면 접수(202) 후 백그라운드로 처리한다.
상태는 단계마다 백엔드에 저장되므로 결과 큐로 결과를 보내지 않는다. 화면은 상태를 조회한다.

지난 리비전 요청은 최신 상태에서 재판단한다. 점유 중인 실행은 중복 호출하지 않는다.
"""
from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.agents.base import AgentFailure
from app.core.event_log import emit_event, error_payload, event_context
from app.orchestration.worker_lease import hold_run
from app.orchestration.run_state import (
    InvalidStateTransition, ResultNotFound, RunCancelled, RunInputNotFound, RunNotFound, StateRevisionConflict,
)

log = logging.getLogger(__name__)


class OrchestrationRequest(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")
    analysis_type: Literal["ORCHESTRATION"] = "ORCHESTRATION"
    run_id: str = Field(min_length=1)
    actor_member_id: str = Field(min_length=1)
    # 백엔드가 요청을 보낼 때의 상태 리비전. 그 사이 다른 실행이 진행했으면 이 요청은 건너뛴다.
    expected_state_revision: int | None = Field(None, ge=0)
    operation_id: str = Field(min_length=1)


def continue_run(req: OrchestrationRequest, *, defer_running: bool = False) -> str:
    """run을 질문·보류·최종 검토 대기까지 실행하고 마지막 상태를 돌려준다.

    다시 보내도 결과가 같은 실패(리비전 충돌, 이미 끝났거나 실행할 수 없는 상태, 에이전트 실패)는
    예외로 올리지 않는다 — 큐가 같은 요청을 되풀이해 모델을 다시 호출하지 않게 한다.
    백엔드 연결 실패처럼 일시적인 오류만 올려서 큐가 다시 시도하게 한다.
    """
    from app.orchestration.services import build_run_supervisor_services

    services = build_run_supervisor_services(req.actor_member_id)
    svc = next(services)
    with event_context(run_id=req.run_id, operation_id=req.operation_id):
        try:
            # 같은 Run을 다른 작업이 실행 중이면 겹쳐 돌지 않는다 (워커는 잠시 뒤 다시 시도한다)
            with hold_run(getattr(svc, "backend", None), req.run_id, req.operation_id) as held:
                if not held:
                    return "skipped"
                try:
                    outcome = svc.runtime.run(req.run_id, expected_revision=req.expected_state_revision)
                except StateRevisionConflict:
                    # 요청 이후 상태가 바뀌었다(앞선 시도가 일부 진행했거나 다른 요청이 먼저 진행). 건너뛰면 run이 멈출 수 있으므로
                    # 최신 상태에서 이어 간다. 이미 대기 지점이거나 다른 실행이 점유 중이면 runtime이 바로 돌아온다.
                    log.info("요청 리비전 이후 상태가 바뀌어 최신 상태에서 이어 감 run=%s revision=%s", req.run_id, req.expected_state_revision)
                    emit_event(
                        "job",
                        {
                            "phase": "continuation",
                            "outcome": "revision_retry",
                            "expected_revision": req.expected_state_revision,
                        },
                    )
                    outcome = svc.runtime.run(req.run_id)
                if defer_running and outcome["status"] == "running":
                    from datetime import datetime, timezone
                    from math import ceil
                    from app.worker.runner import RetryLater
                    run = outcome.get("run")
                    leases = getattr(run, "executions", {})
                    seconds = [ceil((lease.expires_at - datetime.now(timezone.utc)).total_seconds()) + 1 for lease in leases.values()]
                    deferred = RetryLater(max(seconds, default=600))
                    emit_event("job", {"phase": "continuation", "outcome": "deferred", "status": "running", "delay_seconds": deferred.seconds})
                    raise deferred
                log.info("오케스트레이션 대기 지점 도달 run=%s status=%s", req.run_id, outcome["status"])
                emit_event(
                    "job",
                    {
                        "phase": "continuation",
                        "outcome": "completed",
                        "status": outcome.get("status"),
                    },
                )
                return outcome["status"]
        except StateRevisionConflict as exc:
            log.info("다른 실행과 겹쳐 이번 요청은 끝냄 run=%s", req.run_id)
            emit_event("job", {"phase": "continuation", "outcome": "skipped", **error_payload(exc)})
            return "skipped"
        except RunCancelled as exc:
            # 변경 요청이 휴지통으로 옮겨져 Backend가 실행을 멈췄다. 이어 갈 일이 없으므로 조용히 끝낸다
            log.info("변경 요청이 삭제되어 실행을 끝냄 run=%s", req.run_id)
            emit_event("job", {"phase": "continuation", "outcome": "cancelled", **error_payload(exc)})
            return "cancelled"
        except (RunInputNotFound, ResultNotFound):
            raise
        except RunNotFound as exc:
            if getattr(exc, "code", None) != "RUN_NOT_FOUND":
                raise
            # 변경 요청이 완전히 삭제되었거나 존재하지 않는 Run이다. 재시도나 DLQ 없이 조용히 끝낸다
            log.info("존재하지 않거나 완전히 삭제된 Run이라 실행을 끝냄 run=%s", req.run_id)
            emit_event("job", {"phase": "continuation", "outcome": "cancelled", **error_payload(exc)})
            return "cancelled"
        except InvalidStateTransition as exc:
            log.warning("실행할 수 없는 상태라 끝냄 run=%s: %s", req.run_id, exc, exc_info=True)
            emit_event("job", {"phase": "continuation", "outcome": "invalid_state", **error_payload(exc)})
            return "invalid_state"
        except AgentFailure as exc:
            # 실패는 run 상태에 기록된다. 사용자가 재개하면 다시 실행한다.
            err_stage = getattr(exc.error, "stage", None)
            err_code = getattr(exc.error, "code", None)
            err_message = getattr(exc.error, "message", None)
            err_retryable = getattr(exc.error, "retryable", None)
            log.warning(
                "에이전트 실패로 멈춤 run=%s stage=%s code=%s message=%s",
                req.run_id,
                err_stage,
                err_code,
                err_message,
                exc_info=True,
            )
            emit_event(
                "job",
                {
                    "phase": "continuation",
                    "outcome": "agent_failed",
                    "stage": err_stage,
                    "code": err_code,
                    "retryable": err_retryable,
                    **error_payload(exc),
                },
            )
            return "agent_failed"
        finally:
            services.close()

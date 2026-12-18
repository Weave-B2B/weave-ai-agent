"""Run 단위 작업 점유: 한 Run을 동시에 한 작업만 이어 실행한다.

단계 실행 점유(execution lease)는 단계 사이(확인 게이트 등)에 비어서, 그 틈에 Backend 복구가 같은 Run을 다시 보내면
두 작업이 겹쳐 돌았다(중복 LLM 호출·게이트 판단 엇갈림). 작업 시작부터 끝까지 Run 단위로 점유해 막는다.
점유는 도는 동안 연장하고, 워커가 죽으면 만료되어 복구가 다시 보낼 수 있다.
"""
from __future__ import annotations

import logging
import threading
import uuid
from contextlib import contextmanager

from app.core.event_log import emit_event
from app.orchestration.run_state import RunCancelled, RunNotFound, RunStateError, StatePersistenceError

log = logging.getLogger(__name__)

LEASE_TTL_SEC = 120
RENEW_EVERY_SEC = 40


@contextmanager
def hold_run(backend, run_id: str, operation_id: str, *, ttl: int = LEASE_TTL_SEC, renew_every: float = RENEW_EVERY_SEC):
    """점유를 잡으면 True, 다른 작업이 점유 중이면 False를 넘긴다.

    점유를 지원하지 않는 저장소(로컬·이전 Backend)는 점유 없이 진행한다(True).
    """
    acquire = getattr(backend, "acquire_worker_lease", None)
    if acquire is None:
        yield True
        return
    token = str(uuid.uuid4())
    try:
        held = acquire(run_id, token, operation_id, ttl)
    except (RunNotFound, RunCancelled, StatePersistenceError):
        raise
    except RunStateError as exc:
        # 점유 API가 없는 이전 Backend: 실행을 막지 않는다 (이전과 같은 동작)
        log.warning("작업 점유를 쓸 수 없어 점유 없이 진행 run=%s: %s", run_id, exc)
        yield True
        return
    if not held:
        emit_event("job", {"phase": "continuation", "outcome": "busy", "reason": "다른 작업이 이 Run을 실행 중"})
        yield False
        return

    stop = threading.Event()

    def renew():
        while not stop.wait(renew_every):
            try:
                if not backend.renew_worker_lease(run_id, token, ttl):
                    log.warning("작업 점유를 잃음 run=%s (만료 후 다른 작업이 잡음)", run_id)
                    return
            except Exception:  # noqa: BLE001 — 연장 실패는 다음 주기에 다시 시도한다
                log.warning("작업 점유 연장 실패 run=%s", run_id, exc_info=True)

    renewer = threading.Thread(target=renew, name=f"run-lease-{run_id[:8]}", daemon=True)
    renewer.start()
    try:
        yield True
    finally:
        stop.set()
        renewer.join(timeout=5)
        try:
            backend.release_worker_lease(run_id, token)
        except Exception:  # noqa: BLE001 — 놓지 못해도 만료되면 풀린다
            log.warning("작업 점유 해제 실패 run=%s", run_id, exc_info=True)

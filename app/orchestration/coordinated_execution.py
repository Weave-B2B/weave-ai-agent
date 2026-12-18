"""Execute one chosen tool against the proposed authoritative Run port.

This is an execution adapter, not a new selector or a second state store.
Persistence retries never rerun the supplied worker/model call.
"""
from uuid import uuid4

from app.orchestration.payload import to_commit_payload
from app.orchestration.run_coordination import (
    AcquireExecution, CoordinatedRunClient, FencedCommit, FinishUnchanged, payload_fingerprint,
)
from app.orchestration.run_state import StatePersistenceError, StateRevisionConflict
from app.orchestration.failure_diagnostics import failure_diagnostic


class CoordinatedAgentRunner:
    def __init__(self, state: CoordinatedRunClient):
        self.state = state

    def _write(self, method, request):
        for attempt in range(3):
            try:
                return method(request)
            except StatePersistenceError:
                if attempt == 2:
                    raise

    def execute(self, run_id, agent_type, worker, *, expected_revision=None):
        """Caller selects the tool and builds inputs from authoritative results.

        Backend capability opt-in is required for HTTP. No calls are made through
        the legacy PMReview path and no approval is fabricated here.
        """
        initial = self.state.get_state(run_id)
        if expected_revision is not None and initial.state_revision != expected_revision:
            raise StateRevisionConflict("Run changed after tool selection", run_id=run_id,
                expected_revision=expected_revision, actual_revision=initial.state_revision)
        # 앞선 실행이 비정상 종료해 점유 기한이 지난 경우에만 백엔드가 회수를 허용한다(기한 전이면 거부)
        acquired = self._write(self.state.acquire_execution, AcquireExecution(
            run_id=run_id, agent_type=agent_type, expected_state_revision=initial.state_revision,
            operation_id=uuid4().hex, recover_expired=True))
        owned = self.state.get_coordinated_run(run_id)
        lease = owned.executions[agent_type]
        result_id = uuid4().hex
        from app.agents.masking_report import capture
        from app.core.config import settings
        enabled = getattr(settings, f"dlp_{agent_type}_enabled", True)
        try:
            with capture(enabled) as report:
                output = worker()
            if agent_type in ("agent1", "agent2"):
                output = output.model_copy(deep=True)
                output.meta.result_id = result_id
            payload = to_commit_payload(output)
            if summary := report.summary():
                payload["meta"]["debug"] = {"masking": summary}
        except Exception as error:
            from app.agents.base import AgentFailure
            from app.tools.impact_workbook import ImpactWorkbookChanged, ImpactWorkbookMissing
            # WorkflowConflict can wrap a source change during draft validation.
            cause = error
            seen = set()
            while cause.__cause__ is not None and id(cause) not in seen:
                seen.add(id(cause))
                cause = cause.__cause__
            agent_code = getattr(error, "diagnostic_code", None) or getattr(getattr(error, "error", None), "code", None)
            if isinstance(cause, ImpactWorkbookMissing):
                error_code = 'IMPACT_WORKBOOK_MISSING'
            elif isinstance(cause, ImpactWorkbookChanged):
                error_code = 'IMPACT_WORKBOOK_CHANGED'
            elif isinstance(error, AgentFailure) and isinstance(agent_code, str) and agent_code.isascii() and agent_code:
                error_code = agent_code
            else:
                error_code = 'TOOL_EXECUTION_FAILED'
            # A diagnostic failure must never replace the original error or leave a run running.
            diagnostic = None
            try:
                diagnostic = failure_diagnostic(error)
            except Exception:
                pass
            failed = {"error": {"code": error_code, "stage": agent_type, "diagnostic": diagnostic}}
            if report.held:
                failed["meta"] = {"debug": {"masking": {"status": "HELD"}}}
            current = self.state.get_state(run_id)
            self._write(self.state.commit_result, FencedCommit(
                run_id=run_id, agent_type=agent_type, expected_state_revision=current.state_revision,
                operation_id=uuid4().hex, execution_token=acquired.execution_token,
                execution_status="FAILED", requested_run_status="FAILED", result_id=uuid4().hex,
                upstream_result_ids=lease.upstream_result_ids,
                result_payload=failed))
            raise
        current = self.state.get_state(run_id)
        previous = initial.agents[agent_type]
        if previous.current_result_id and not previous.stale:
            prior = self.state.get_result(run_id, previous.current_result_id)
            if (prior.result_payload.get("meta", {}).get("debug", {}).get("masking") == payload["meta"]["debug"].get("masking")
                    and prior.upstream_result_ids == lease.upstream_result_ids
                    and payload_fingerprint(prior.result_payload) == payload_fingerprint(payload)):
                return self._write(self.state.finish_unchanged, FinishUnchanged(
                    run_id=run_id, agent_type=agent_type, expected_state_revision=current.state_revision,
                    operation_id=uuid4().hex, execution_token=acquired.execution_token,
                    target_result_id=prior.result_id, observed_payload=payload))
        return self._write(self.state.commit_result, FencedCommit(
            run_id=run_id, agent_type=agent_type, expected_state_revision=current.state_revision,
            operation_id=uuid4().hex, execution_token=acquired.execution_token,
            result_id=result_id, upstream_result_ids=lease.upstream_result_ids, result_payload=payload))

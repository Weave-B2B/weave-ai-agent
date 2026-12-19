"""Opt-in HTTP client for proposed Backend coordination endpoints.

Disabled by default: existing Backend installations do not implement this contract.
"""
from app.orchestration.http_run_state import HttpRunStateClient, RunRequestRejected
from app.orchestration.run_coordination import CoordinatedRun, ExecutionReceipt, FencedCommit

FEATURE_HEADER = "X-Run-Coordination-Features"
ANSWER_SUPPLEMENT = "answer-supplement-v1"
CLARIFICATION_POLICY = "clarification-policy-v1"
QUESTION_BINDINGS = "question-bindings-v1"


class HttpCoordinatedRunStateClient(HttpRunStateClient):
    def __init__(self, *args, coordination_enabled=False, **kwargs):
        super().__init__(*args, **kwargs)
        self._coordination_enabled = coordination_enabled
        self._headers[FEATURE_HEADER] = ANSWER_SUPPLEMENT + "," + CLARIFICATION_POLICY + "," + QUESTION_BINDINGS

    def _enabled(self):
        if not self._coordination_enabled:
            raise RunRequestRejected("Backend coordination contract is not enabled")

    def get_coordinated_run(self, run_id):
        self._enabled()
        return CoordinatedRun.model_validate(self._call(
            "GET", f"/internal/v1/runs/{run_id}/coordination", run_id=run_id))

    def start_agent(self, req):
        raise RunRequestRejected("Use acquire_execution for coordinated runs")

    def request_review(self, req):
        raise RunRequestRejected("Use coordination questions or request_final_review")

    def resolve_review(self, req):
        raise RunRequestRejected("Use answer_question or final_review")

    def submit_input(self, req):
        raise RunRequestRejected("Use answer_question instead of legacy PMReview")

    def acquire_execution(self, req):
        self._enabled()
        body = req.model_dump(mode="json", exclude={"run_id"})
        return ExecutionReceipt.model_validate(self._call(
            "POST", f"/internal/v1/runs/{req.run_id}/executions/acquire", json=body, run_id=req.run_id))

    def commit_result(self, req):
        if not isinstance(req, FencedCommit):
            raise RunRequestRejected("Coordinated runs require a fenced result commit")
        return self._coordinated_write(req, "executions/commit")

    def finish_unchanged(self, req):
        return self._coordinated_write(req, "executions/unchanged")

    def save_coordination(self, req):
        bindings = any(q.bindings for q in req.state.questions)
        policy = any(q.policy for q in req.state.questions) or any(a.policy for a in req.state.assumptions)
        if bindings or policy:
            self.get_coordinated_run(req.run_id)
            features = {v.strip() for v in self._response_headers.get(FEATURE_HEADER, "").split(",")}
            if bindings and QUESTION_BINDINGS not in features:
                raise RunRequestRejected("Backend does not support lossless question bindings", run_id=req.run_id)
            if policy and CLARIFICATION_POLICY not in features:
                raise RunRequestRejected("Backend does not support granular clarification policy", run_id=req.run_id)
        return self._coordinated_write(req, "coordination")

    def answer_question(self, req):
        if req.supplement:
            # An old backend may ignore unknown request fields. Check support
            # before writing, never downgrade a supplement to an ordinary answer.
            self.get_coordinated_run(req.run_id)
            features = self._response_headers.get(FEATURE_HEADER, "").split(",")
            if ANSWER_SUPPLEMENT not in {v.strip() for v in features}:
                raise RunRequestRejected("Backend does not support unknown-answer supplementation", run_id=req.run_id)
        return self._coordinated_write(req, "question-answers")

    def request_final_review(self, req):
        return self._coordinated_write(req, "final-review-requests")

    def final_review(self, req):
        return self._coordinated_write(req, "final-review-decisions")

    def reserve_llm_attempt(self, req):
        return self._coordinated_write(req, "llm-attempts")

    def resume_run(self, req):
        return self._coordinated_write(req, "resume")

    # Run 단위 작업 점유 (worker_lease.hold_run). 다른 작업이 점유 중이면 acquired=false
    def acquire_worker_lease(self, run_id, token, operation_id, ttl_seconds):
        self._enabled()
        return bool(self._call("POST", f"/internal/v1/runs/{run_id}/worker-lease", run_id=run_id, json={
            "holder_token": token, "operation_id": operation_id, "ttl_seconds": ttl_seconds})["acquired"])

    def renew_worker_lease(self, run_id, token, ttl_seconds):
        return bool(self._call("POST", f"/internal/v1/runs/{run_id}/worker-lease/renew", run_id=run_id, json={
            "holder_token": token, "ttl_seconds": ttl_seconds})["acquired"])

    def release_worker_lease(self, run_id, token):
        self._call("POST", f"/internal/v1/runs/{run_id}/worker-lease/release", run_id=run_id,
                   json={"holder_token": token})

    def append_progress(self, run_id: str, events: list[dict]) -> None:
        if not self._coordination_enabled or not events:
            return
        resp = self._http.post(
            f"/internal/v1/runs/{run_id}/progress",
            json={"events": events},
            headers=self._headers,
            timeout=1.5,
        )
        if resp.status_code >= 400:
            raise RunRequestRejected(f"진행 이벤트 저장 실패: HTTP {resp.status_code}", run_id=run_id)


    def _coordinated_write(self, req, path):
        self._enabled()
        return self._write(req, path)

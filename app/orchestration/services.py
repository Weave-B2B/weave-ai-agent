"""Run API가 쓰는 의존성 묶음. 행위자(actor)별로 Backend 클라이언트와 Runtime을 구성한다."""
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Iterator, Optional, Protocol

from app.agents.base import AgentSet
from app.core.config import settings
from app.orchestration.http_run_state import HttpRunStateClient
from app.orchestration.run_state import (
    CommittedResult, RunInputs, RunStateSnapshot, StateChangeReceipt, SubmitInputRequest,
)
from app.orchestration.runtime import BackendRunInputProvider, OrchestrationRuntime


class RunBackend(Protocol):
    """Run API가 Backend(또는 테스트용 Fake)에 요구하는 범위. RunStateClient 밖의 create_run·submit_input을 포함한다."""
    def create_run(self, project_id: str, change_request_id: str, inputs: Optional[RunInputs] = None) -> RunStateSnapshot: ...
    def get_state(self, run_id: str) -> RunStateSnapshot: ...
    def get_result(self, run_id: str, result_id: str) -> CommittedResult: ...
    def submit_input(self, req: SubmitInputRequest) -> StateChangeReceipt: ...


@dataclass
class RunServices:
    backend: RunBackend
    runtime: OrchestrationRuntime


class BackendNotConfigured(Exception):
    pass


@lru_cache
def _agents() -> AgentSet:
    from app.agents.registry import build_agents
    return build_agents()


def build_run_services(actor_member_id: str) -> Iterator[RunServices]:
    if not settings.change_base_url or not settings.backend_internal_token:
        raise BackendNotConfigured("backend_change_base_url 또는 backend_base_url / backend_internal_token 이 설정되지 않았다")
    client = HttpRunStateClient(settings.change_base_url, settings.backend_internal_token, actor_member_id,
                                timeout=settings.backend_timeout_sec)
    try:
        yield RunServices(client, OrchestrationRuntime(client, _agents(), BackendRunInputProvider(client)))
    finally:
        client.close()


RunServicesFactory = Callable[[str], Iterator[RunServices]]


@dataclass
class RunSupervisorServices:
    backend: object
    runtime: object


def build_run_supervisor_services(actor_member_id: str) -> Iterator[RunSupervisorServices]:
    """Explicit opt-in; never send new writes to an unsupported Backend."""
    from app.agents.agent1.prompts import PROMPT_VERSION
    from app.core.event_log import emit_event
    from app.llm.factory import build_llm_for_role, resolved_role_models
    from app.orchestration.http_run_coordination import HttpCoordinatedRunStateClient
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    if not settings.backend_coordination_enabled:
        raise BackendNotConfigured("Backend coordination 계약 지원 확인 후 BACKEND_COORDINATION_ENABLED를 활성화해야 합니다")
    if not settings.change_base_url or not settings.backend_internal_token:
        raise BackendNotConfigured("backend_change_base_url 또는 backend_base_url / backend_internal_token 이 설정되지 않았다")
    client = HttpCoordinatedRunStateClient(settings.change_base_url, settings.backend_internal_token,
        actor_member_id, timeout=settings.backend_timeout_sec, coordination_enabled=True)
    try:
        supervisor_llm = build_llm_for_role(settings, "supervisor")
        agent3_draft_llm = build_llm_for_role(settings, "agent3")
        gate_llm = build_llm_for_role(settings, "clarifier_gate")
        writer_llm = build_llm_for_role(settings, "clarifier_writer")
        search_llm = build_llm_for_role(settings, "clarifier_search")
        emit_event("role_models", {
            "models": resolved_role_models(settings),
            "gate_enabled": settings.supervisor_clarification_gate_enabled,
            "policy_v2_enabled": settings.clarification_policy_v2_enabled,
            "project_context_enabled": settings.project_context_enabled,
            "agent1_prompt_version": PROMPT_VERSION,
        })
        yield RunSupervisorServices(
            client,
            RunSupervisorRuntime(
                client,
                _agents(),
                supervisor_llm,
                agent3_draft_llm,
                gate_llm=gate_llm,
                writer_llm=writer_llm,
                search_llm=search_llm,
            ),
        )
    finally:
        client.close()

from app.agents.base import AgentSet
from app.core.config import settings


def build_agents() -> AgentSet:
    if settings.agent_mode == "fixture":
        from app.agents.fixture import fixture_agents
        return fixture_agents()
    from app.agents.agent1.agent import LlmAgent1
    from app.llm.factory import build_llm_for_role
    from app.agents.agent3.agent import LlmAgent3
    return AgentSet(
        LlmAgent1(build_llm_for_role(settings, "agent1")),
        build_agent2(build_llm_for_role(settings, "agent2")),
        LlmAgent3(build_llm_for_role(settings, "agent3")),
    )


def build_agent2(llm):
    if settings.agent2_style == "workflow":
        from app.agents.agent2.agent import LlmAgent2
        return LlmAgent2(llm)
    from app.agents.agent2.tool_agent import ToolAgent2
    return ToolAgent2(llm)

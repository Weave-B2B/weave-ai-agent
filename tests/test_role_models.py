"""Role-based LLM selection and Clarifier/Supervisor wiring tests."""
from app.core.config import Settings
from app.llm.factory import build_llm_for_role, resolved_role_models
from app.orchestration.clarifier import Clarifier
from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
from schema.schemas import InfoGap
from app.orchestration.run_supervisor import RunSupervisorRuntime


def test_role_model_override_and_fallback():
    cfg = Settings(
        _env_file=None,
        llm_provider="fake",
        llm_model="gpt-6-luna",
        clarifier_gate_model="gpt-6.1-terra",
        agent3_model="gpt-6-luna",
    )
    models = resolved_role_models(cfg)
    assert models["agent1"] == "fake:gpt-6-luna"
    assert models["clarifier_gate"] == "fake:gpt-6.1-terra"
    assert models["clarifier_writer"] == "fake:gpt-6-luna"
    assert models["clarifier_search"] == "fake:gpt-6-luna"
    assert models["supervisor"] == "fake:gpt-6-luna"
    assert build_llm_for_role(cfg, "clarifier_gate").model_id == "gpt-6.1-terra"
    assert build_llm_for_role(cfg, "agent2").model_id == "gpt-6-luna"


class _StubLlm:
    def __init__(self, tag, payload):
        self.tag = tag
        self.payload = payload
        self.calls = []

    def complete_structured(self, *, system, user, schema, tool_name="submit", **kwargs):
        self.calls.append((self.tag, tool_name))
        from app.llm.base import LlmResult, Usage
        parsed = schema.model_validate(self.payload)
        return LlmResult(parsed=parsed, usage=Usage(), latency_ms=1, provider="fake", model_id=self.tag, retried=False)


def test_clarifier_routes_search_and_writer_llms():
    default_llm = _StubLlm("default", {})
    writer_llm = _StubLlm("writer-model", {"questions": [{"gap_id": "G1", "action": "ask", "question": "대상은 무엇인가요?"}]})
    search_llm = _StubLlm("search-model", {"searches": [{"gap_id": "G1", "sources": ["docs"], "doc_query": "대상"}]})
    clarifier = Clarifier(default_llm, writer_llm=writer_llm, search_llm=search_llm, gate_enabled=False)

    gap = InfoGap(gap_id="G1", stage="agent1", item_ids=["I1"], slot="target", missing="변경 대상?", impact="대상 필요", blocking=True)
    from app.orchestration.clarifier import MergedGap
    merged = [MergedGap([gap])]
    plans = clarifier._plan_searches(merged, {"I1": "기능"})
    drafts = clarifier._write(merged, {"G1": []}, {"I1": "기능"})
    assert plans["G1"].doc_query == "대상"
    assert drafts["G1"].question == "대상은 무엇인가요?"
    assert search_llm.calls == [("search-model", "plan_evidence_search")]
    assert writer_llm.calls == [("writer-model", "write_pm_questions")]
    assert default_llm.calls == []


def test_runtime_wires_distinct_role_llms():
    base = _StubLlm("base", {})
    gate = _StubLlm("gate", {})
    writer = _StubLlm("writer", {})
    search = _StubLlm("search", {})
    rt = RunSupervisorRuntime(
        FakeCoordinatedRunStateClient(),
        agents=object(),
        llm=base,
        draft_llm=base,
        gate_llm=gate,
        writer_llm=writer,
        search_llm=search,
    )
    assert rt.gate_llm is gate
    assert rt.writer_llm is writer
    assert rt.search_llm is search

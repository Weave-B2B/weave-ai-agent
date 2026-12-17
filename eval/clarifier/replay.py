"""Fixed upstream -> real Supervisor/A3/legacy Clarifier, entirely offline.

Stops BEFORE customer document generation or any approval. Fake state is a
contract test double, not the Backend. Model clients are explicitly injected.
"""
from copy import deepcopy

from .clients import RoleRouter, digest
from .dependencies import no_network, frozen_dependencies
from .run import FixtureUnavailable, FixedEvidence, _coordination, ScriptedClient

CALL_LIMITS = {"agent3": 6, "supervisor": 8, "search": 8, "writer": 8}
IMPROVED_CALL_LIMITS = {**CALL_LIMITS, "gate": 8}


class ObservedClient:
    def __init__(self, role, client, traces):
        self.role, self.client, self.traces = role, client, traces
        self.calls, self.failed = 0, False
        self.max_tokens = getattr(client, "max_tokens", 4096)

    def complete_structured(self, **kw):
        from .clients import TOOL_ROLES
        if TOOL_ROLES.get(kw.get("tool_name")) != self.role or self.calls >= IMPROVED_CALL_LIMITS[self.role]:
            self.failed = True
            raise FixtureUnavailable("replay role/tool or call limit exceeded")
        self.calls += 1
        row = {"role": self.role, "tool": kw["tool_name"], "input_hash": digest({"system": kw["system"], "user": kw["user"]}),
               "schema_hash": digest(kw["schema"].model_json_schema()), "system": kw["system"], "user": kw["user"]}
        self.traces.append(row)
        try:
            result = self.client.complete_structured(**kw)
            row.update(status="ok", output=result.parsed.model_dump(mode="json"))
            return result
        except BaseException as exc:
            self.failed = True
            row.update(status="error", error_type=type(exc).__name__)
            raise


class FrozenUpstream:
    """Provides only the recorded response, never constructs Agent1/2 models."""
    def __init__(self, output, expected_input, role, events, questions=()):
        self.output, self.expected_input, self.role, self.events = output, expected_input, role, events
        from app.orchestration.run_supervisor import answers_with_questions
        enriched = answers_with_questions(expected_input.answers, questions)
        self.expected_answers = {a.question_id: {a.text, enriched[n].text}
                                 for n, a in enumerate(expected_input.answers)}

    def run(self, inp, **kwargs):
        # Continuations that invalidate upstream are outside this replay segment.
        expected = self.expected_answers
        valid_answers = all(a.question_id in expected and a.text in expected[a.question_id]
                            for a in inp.answers)
        if inp.context != self.output.context or inp.message_text != self.expected_input.message_text or not valid_answers:
            raise FixtureUnavailable("upstream changed; explicit continuation snapshot required")
        self.events.append({"role": self.role, "origin": "fixed_fixture_read", "output_hash": digest(self.output.model_dump(mode="json"))})
        result = self.output.model_copy(deep=True)
        if self.role == "agent2":
            ids = {i.item_id for i in inp.items}
            result.assessments = [a for a in result.assessments if a.item_id in ids]
            result.questions = [q for q in result.questions if set(q.item_ids) <= ids]
            result.gaps = [g for g in result.gaps if set(g.item_ids) <= ids]
        return result


def run_partial_replay(envelope, clients, *, max_steps=12, approved_provider=False, complete_question_stage=False):
    from app.agents.base import AgentSet
    from app.agents.agent3.agent import LlmAgent3
    from app.agents.agent3.contracts import ProvisionalAgent3Input
    from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
    from app.orchestration.run_state import RunInputs
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    from app.orchestration.run_agent3_payload import Agent2RunOutput
    from app.agents.agent2.orchestrator_adapter import Agent2CaseSnapshot
    from schema.schemas import Agent1Input, Agent1Output, Agent2Output
    from unittest.mock import patch
    from app.tools import doc_tools
    from app.core.event_log import capture_events
    from app.agents.agent3.orchestration import Agent3Orchestration

    from app.core.config import settings
    required = IMPROVED_CALL_LIMITS if settings.supervisor_clarification_gate_enabled else CALL_LIMITS
    if set(clients) != set(required) or not 1 <= max_steps <= 12:
        raise FixtureUnavailable("four explicit downstream clients and bounded steps required")
    fixture = deepcopy(envelope["input"])
    deps = fixture["agent3"]
    fixed_dependency_hash = digest(deps)
    a1in = Agent1Input.model_validate(fixture["agent1_input"])
    a1 = Agent1Output.model_validate(fixture["agent1_output"])
    a2 = Agent2Output.model_validate(fixture["agent2_output"])
    ProvisionalAgent3Input.model_validate(deps["agent3_input"])
    trace, events, steps = [], [], []
    observed = {r: ObservedClient(r, c, trace) for r, c in clients.items()}
    router = RoleRouter(observed)
    evidence = FixedEvidence(fixture["coordination_input"]["tool_snapshots"], events)
    class FrozenState(FakeCoordinatedRunStateClient):
        def create_run(self, run_id, inputs=None):
            super().create_run(run_id, inputs)
            # Initial persisted history fixture, not a new answer/publication.
            # save_coordination correctly rejects adding already-answered questions.
            self._runs[run_id].coordination.questions = _coordination(fixture["coordination_input"]).questions

    state = FrozenState()
    run_id = f"offline-{envelope['case_id']}"
    state.create_run(run_id, RunInputs(agent1_input=a1in, rate_card_id=deps["agent3_input"]["rate_card_id"]))
    history = _coordination(fixture["coordination_input"]).questions
    upstream = [FrozenUpstream(a1, a1in, "agent1", events, history), FrozenUpstream(a2, a1in, "agent2", events, history)]
    worker = LlmAgent3(observed["agent3"], schedule_reader=lambda *a, **k: deepcopy(deps["schedule"]))

    class Runtime(RunSupervisorRuntime):
        pre_document_checkpoint = None
        document_stage_error = None
        def _probe_activity(self, current):
            from app.integrations.work_activity.models import WorkActivitySnapshot
            value = deps["work_activity"]
            return WorkActivitySnapshot.model_validate(value) if value else None

        def _clarifier_activity(self, *a, **kw):
            return evidence

        def _execute(self, run, action, worker, **kw):
            if action == "draft_documents":
                if self.pre_document_checkpoint is None:
                    rid = run.state.agents["agent3"].current_result_id
                    self.pre_document_checkpoint = {"coordination": run.coordination.model_dump(mode="json"),
                        "impact": state.get_result(run_id, rid).result_payload if rid else None,
                        "call_counts": {r: c.calls for r, c in observed.items()}, "trace_length": len(trace)}
                if not complete_question_stage:
                    return {"status": "replay_boundary", "action": action, "run": run}
                # Execute the actual server document renderer/fenced commit,
                # substituting only zero-cost connective prose. This reaches
                # identity publication AFTER independent work, not approval.
                from app.agents.agent3.workflow import FAKE_EMAIL
                from app.llm.fake import FakeLlm
                original = Agent3Orchestration.draft_documents
                def fixed_narrative(tools, *args, **kwargs):
                    events.append({"tool": "customer_narrative_fixture", "origin": "fixed_fixture_not_model", "paid_calls": 0})
                    with patch.object(tools, "draft_llm", FakeLlm([deepcopy(FAKE_EMAIL)])):
                        return original(tools, *args, **kwargs)
                from app.agents.agent3.orchestrator_adapter import AdapterError
                try:
                    with patch.object(Agent3Orchestration, "draft_documents", fixed_narrative):
                        return super()._execute(run, action, worker, **kw)
                except AdapterError as exc:
                    # Pre-existing production contract rejection at the document stage
                    # (e.g. an estimate_only item). Questions were already fixed at the
                    # checkpoint; record the outcome instead of aborting every case.
                    self.document_stage_error = {"error_type": type(exc).__name__, "error": str(exc),
                                                 "origin": "production_runtime_not_harness"}
                    return {"status": "document_stage_error", "action": action,
                            "run": state.get_coordinated_run(run_id)}
            return super()._execute(run, action, worker, **kw)

    runtime = Runtime(state, AgentSet(*upstream, worker), router, None)
    # Seed through the real fenced commit path; never dispatch upstream models.
    from .dependencies import provider_only_network
    network = provider_only_network() if approved_provider else no_network()
    with network, frozen_dependencies(deps, events), capture_events() as policy_events, patch.object(doc_tools, "search_docs", lambda query, *a, **kw: evidence.search(query)), patch(
            "app.orchestration.run_supervisor.baseline_doc_titles", lambda _: {}):
        runtime._execute(state.get_coordinated_run(run_id), "analyze_request", lambda: a1.model_copy(deep=True))
        run = state.get_coordinated_run(run_id)
        a1rid = run.state.agents["agent1"].current_result_id
        items = [i for i in a1.items if i.item_type not in {"constraint", "deadline", "dependency"}]
        constraints = [i for i in a1.items if i not in items]
        snap = Agent2CaseSnapshot(state_revision=0, context=a1in.context, message_text=a1in.message_text,
                                 a1_result_id=a1rid, items=items, constraints=constraints, answers=a1in.answers)
        a2run = Agent2RunOutput(**a2.model_dump(), input_item_hashes={i.item_id: snap.item_hash(i) for i in items})
        runtime._execute(run, "assess_scope", lambda: a2run)
        run = state.get_coordinated_run(run_id)
        result = None
        for _ in range(max_steps):
            result = runtime.step(run_id)
            steps.append({"status": result["status"], "action": result.get("action"),
                          "state_revision": result["run"].state.state_revision})
            if result["status"] != "ready":
                break
        else:
            raise FixtureUnavailable("replay step limit exhausted")
        if any(c.failed for c in observed.values()):
            raise FixtureUnavailable("model/client failure; fallback is diagnostic only")
        run = state.get_coordinated_run(run_id)
        a3id = run.state.agents["agent3"].current_result_id
        impact = state.get_result(run_id, a3id).result_payload if a3id else None
        # Run actual post-estimate clarification even at the document boundary.
        return {"case_id": envelope["case_id"], "status": "ok", "terminal": result["status"],
            "origin": "injected_downstream_with_frozen_upstream",
            "scope": "question_publication_and_review_guard_with_fixed_narrative" if complete_question_stage else "partial_replay_before_documents_and_approval",
            "pre_document_checkpoint": runtime.pre_document_checkpoint,
            "document_stage_error": runtime.document_stage_error,
            "upstream_model_calls": {"agent1": 0, "agent2": 0}, "fixed_input_hash": envelope["input_hash"],
            "dependency_hash": fixed_dependency_hash,
            "upstream_hashes": {r: digest(fixture[f"{r}_output"]) for r in ("agent1", "agent2")},
            "review_status": envelope["review_status"], "formal_scoring": False,
            "steps": steps, "coordination": run.coordination.model_dump(mode="json"),
            "policy_events": [e for e in policy_events if e["type"] in {"clarification_gate", "clarification_cache", "clarification_validation", "decision"}],
            "impact": impact, "trace": trace, "tool_events": events,
            "call_counts": {r: c.calls for r, c in observed.items()}, "history": state.history(run_id)}


def offline_replay(envelope):
    trace = []
    script = ScriptedClient(trace)
    try:
        result = run_partial_replay(envelope, {r: script for r in CALL_LIMITS})
    except Exception as exc:
        result = {"case_id": envelope["case_id"], "status": "error", "error_type": type(exc).__name__, "error": str(exc), "script_trace": trace}
    return {**result, "origin": "scripted_not_model", "paid_calls": 0, "formal_scoring": False}

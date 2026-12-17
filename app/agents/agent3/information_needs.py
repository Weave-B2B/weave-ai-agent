"""Opt-in information candidates; no wording or blocking authority in Agent 3."""
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

from app.agents.agent3.draft import ProposedQuestion
from app.agents.gaps import make_gap_id


class InformationNeed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_numbers: list[int] = Field(min_length=1)
    slot: str = Field(min_length=1, max_length=80)
    missing: str = Field(min_length=1, max_length=240, description="부족한 단일 정보, 완성 질문이 아님")
    information_type: Literal["business_intent", "existing_system_state", "implementation_detail", "estimate_uncertainty",
                              "contract_evidence", "pricing_policy", "schedule", "request_identity"]
    uncertainty: str = Field(min_length=1, max_length=400)
    affected_outputs: list[Literal["scope", "effort", "pricing", "schedule", "feasibility"]] = Field(min_length=1)
    answer_owner: Literal["pm", "client", "technical_owner", "tool", "agent"]
    retrievability: Literal["none", "partial", "high"]
    assumption: str | None = None
    scenarios: list[str] = Field(default_factory=list, max_length=3)
    evidence_refs: list[str] = Field(default_factory=list, max_length=8)


@lru_cache(maxsize=8)
def information_schema(base):
    # Existing API response types stay untouched. This is only the injected
    # provider proposal schema under policy_v2, including all estimation guards.
    return create_model("Information" + base.__name__, __base__=base,
        questions=(list[ProposedQuestion], Field(default_factory=list, max_length=0)),
        information_needs=(list[InformationNeed], Field(default_factory=list, max_length=12)))


def compatibility_questions(proposal):
    """Legacy question envelopes carry candidates internally, never publish them."""
    return [ProposedQuestion(item_numbers=n.item_numbers, field=n.slot, text=n.missing,
        reason=n.uncertainty, assumption_if_unknown=n.assumption,
        target="client" if n.answer_owner == "client" else "pm", blocking=False)
        for n in getattr(proposal, "information_needs", [])]


def candidate_details(proposal, ids):
    return [dict(n.model_dump(exclude={"item_numbers"}), item_ids=ids(n.item_numbers),
        gap_id=make_gap_id("agent3", ids(n.item_numbers), n.slot)) for n in getattr(proposal, "information_needs", [])]


def effort_details(candidates):
    rows = []
    for item_ids, shared_key, prediction in candidates:
        if prediction is None or prediction.condition is None:
            continue
        c = prediction.condition
        slot = "effort_condition_" + c.slot
        rows.append({"gap_id": make_gap_id("agent3", item_ids, slot), "slot": slot, "item_ids": item_ids,
            "missing": c.question, "information_type": "estimate_uncertainty", "uncertainty": prediction.rationale,
            "affected_outputs": ["effort", "pricing", "schedule"], "shared_work_key": shared_key,
            "scenarios": {"low_md": prediction.low_quarters / 4, "base_md": prediction.expected_quarters / 4,
                          "high_md": prediction.high_quarters / 4, "low": prediction.low_assumption, "high": prediction.high_assumption},
            "evidence_refs": prediction.evidence_refs, "sensitivity_only": True})
    return rows

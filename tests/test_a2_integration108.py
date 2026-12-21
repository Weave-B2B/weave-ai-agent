"""Offline Agent 2 boundaries using actual backend and prompt builders."""
import json
from uuid import uuid4

import pytest

from app.agents import outbound_text as ot
from app.agents.agent2 import agent
from app.agents.agent2.dlp_errors import Agent2Hold
from app.kb.backend_kb import to_kb
from test_a2_contract_cases import contract, CitationModel
from test_a2_hold_counts import project


@pytest.mark.parametrize("other", [False, True])
def test_discard_entire_verdict(contract, other):
    inp, rows = contract
    rows["base", "sec"]["text"] = "조회한다. 별도 승인이 필요하다. 내보낸다."
    rows["amend", "sec"]["text"] = "정렬 기능을 제공한다."
    quote = rows["amend", "sec"]["text"] if other else "조회한다. 내보낸다."
    model = CitationModel(quote, "in_scope")
    result = agent.LlmAgent2(model).run(inp)
    assessment, = result.assessments
    assert assessment.label == "unclear" and assessment.evidence_level == "none"
    assert not assessment.evidence and not assessment.approved_change_ref
    assert not assessment.confirmation_answer and not result.questions
    assert assessment.rationale == "계약 근거를 검증할 수 없습니다."
    assert assessment.missing_info and not assessment.uncertainties
    assert len(model.calls) == 2 and result.meta.debug["llm_retries"] == 0
    assert result.meta.debug["judgments"][assessment.item_id]["label"] == "unclear"


@pytest.mark.parametrize("bad", ["[AMOUNT_1]", "[PERSON]", "MOUNT", "ref_invalid_"])
def test_marker_is_not_prose(contract, bad):
    inp, _ = contract
    model = CitationModel(bad, "in_scope")
    with pytest.raises(Agent2Hold) as caught:
        agent.LlmAgent2(model).run(inp)
    assert type(caught.value) is Agent2Hold
    assert caught.value.diagnostic_code == "DLP_INSPECTION" and len(model.calls) == 2


def test_other_failure_propagates(contract, monkeypatch):
    inp, _ = contract
    model = CitationModel()
    def fail(**kwargs):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(model, "complete_structured", fail)
    with pytest.raises(RuntimeError, match="synthetic"):
        agent.LlmAgent2(model).run(inp)


def test_backend_snapshot_and_candidate(contract):
    inp, rows = contract
    doc = str(uuid4())
    body = "조회 기능을 지원한다."
    kb = to_kb(dict(baselineId="bl", projectId=inp.context.project_id,
                    documents=[dict(documentVersionId=doc, documentType="CONTRACT",
                                    judgmentRole="BASELINE", approvalStatus="APPROVED")],
                    chunks=[dict(documentVersionId=doc, sectionId="sec", chunkText=body,
                                 documentChunkId=str(uuid4()), heading="조회")]))
    row, = kb["sections"]
    assert kb["baselines"]["bl"]["document_ids"] == [doc]
    assert row["doc_version"] == doc and row["project_id"] == inp.context.project_id
    rows[doc, "sec"] = row
    candidate = agent._candidate((doc, "sec"))
    assert "doc_version" not in candidate
    policy = ot.guard(inp.context.project_id, "agent2")
    ref = (doc, "sec", body)
    policy.approved_versions = {ref: row["doc_version"]}
    policy.approved_sections = frozenset(policy.approved_versions)
    policy.line_origins = ("SECTION",)
    sent, = json.loads(policy.prompt(json.dumps([candidate])))
    assert doc not in json.dumps(sent)
    cite = agent.Cite(doc_id=sent["doc_id"], section_id=sent["section_id"], quote=body,
                      role="basis", match_type="direct")
    assert policy.restore(cite).doc_id == doc
    for edit in (dict(doc_version="stale"), dict(project_id="foreign"), dict(text=body[:-2])):
        with pytest.raises(Agent2Hold) as held:
            policy.prompt(json.dumps([{**candidate, **edit}]))
        assert held.value.diagnostic_code == "DLP_SECTION_SCOPE"


def test_reference_hard_stops(project):
    text = "계약금 90,000원, 견적서 Q-71 기능을 적용한다."
    def send():
        p = ot.guard(project, "agent2")
        p.approved_versions = {("doc", "sec", text): "v1"}
        p.approved_sections = frozenset(p.approved_versions)
        p.line_origins = ("SECTION",)
        safe, = json.loads(p.prompt(json.dumps([dict(doc_id="doc", section_id="sec", text=text)])))
        return p, safe
    policy, row = send()
    quote = row["text"].split(", ")[-1]
    cite = agent.Cite(doc_id=row["doc_id"], section_id=row["section_id"], quote=quote,
                      role="basis", match_type="direct")
    assert policy.restore(cite).quote == text.split(", ")[-1]
    assert "Q-71" not in quote and "[AMOUNT_" in row["text"]
    for change in (dict(quote=quote.split()[1][:-1]), dict(quote=row["text"]),
                   dict(quote=quote+"수정"), dict(section_id=policy.alias("other")),
                   dict(doc_id=policy.alias("other")), dict(doc_id="doc", section_id="sec")):
        with pytest.raises(Agent2Hold) as caught:
            policy.restore(cite.model_copy(update=change))
        assert type(caught.value) is Agent2Hold and caught.value.diagnostic_code == "DLP_INSPECTION"
    with pytest.raises(Agent2Hold) as stale:
        send()[0].restore(cite)
    assert stale.value.diagnostic_code == "DLP_INSPECTION"

"""Offline integration with synthetic fixtures and a simulated human decision."""
import json

from app.agents import outbound_text
from app.agents.agent1 import protection
from app.agents.agent1.agent import LlmAgent1
from app.agents.agent2.agent import LlmAgent2
from app.agents.agent3.agent import LlmAgent3
from app.core.config import settings
from app.llm.fake import FakeLlm
from schema.schemas import Agent1Input, Agent2Input
from test_mail_dlp import PROJECT, boundary, post
from test_agent3_agent import a3_input, a3_payload


def test_classify_decompose_judge_estimate(boundary, a3_input, a3_payload, monkeypatch):
    client, sent, _ = boundary
    ctx = a3_input.context
    item = a3_input.targets()[0]
    body = item.text + "\n테스트사전코드 test@example.test"
    response = post(client, projectId=PROJECT, body=body)
    assert response.json()["maskingStatus"] == "MASKED"
    for stage in ("agent1", "agent2", "agent3"):
        monkeypatch.setattr(settings, f"dlp_{stage}_enabled", True)
    # The repository's offline contract and rate card use P-COM-101 instead of UUIDs.
    def policy(project, *args, **kwargs):
        assert project == ctx.project_id
        return ["테스트사전코드"]

    for module in (outbound_text, protection):
        monkeypatch.setattr(module, "project_terms", policy)
        monkeypatch.setattr(module, "detect", lambda *a, **kw: [])
    monkeypatch.setattr(settings, "retrieval_mode", "lexical")
    a1 = FakeLlm([{"items": [dict(item_type="function", intent="change_request", text=item.text,
                                 quotes=[item.text + "\n[PRIVATE] [EMAIL]"])]}])
    first = LlmAgent1(a1).run(Agent1Input(context=ctx, message_text=body,
                                         received_at=a3_input.received_at, sender_role="고객"))
    assert first.items[0].spans[0].text == body

    class Model(FakeLlm):
        def _call(self, **kw):
            if kw["tool_name"] == "submit_judgment":
                candidates = json.loads(kw["user"].split("<candidates>\n")[1].split("\n</candidates>")[0])
                hits = []
                for ev in a3_input.a2_result.assessments[0].evidence:
                    match = next(c for c in candidates if ev.quote in c["text"])
                    hits.append(dict(doc_id=match["doc_id"], section_id=match["section_id"],
                                     quote=ev.quote, role=ev.role, match_type=ev.match_type))
                self._responses.append(dict(sufficient=True, next_queries=[], label="out_of_scope",
                    evidence=hits, rationale="범위 제외", evidence_level="strong", missing_info=[],
                    uncertainties=[], approved_change_ref=None, question=None))
            return super()._call(**kw)

    a2 = Model([{"queries": ["구매 후기 별점 사진 리뷰"], "doc_types": []}])
    second = LlmAgent2(a2).run(Agent2Input(context=ctx, items=first.items, message_text=body))
    assert second.assessments[0].label == "out_of_scope"
    assert all(e.verified for e in second.assessments[0].evidence)
    second.meta.result_id = a3_input.pm_review.target_result_id
    a3 = FakeLlm([a3_payload])
    final = LlmAgent3(a3).run(a3_input.model_copy(update={"items": first.items, "a2_result": second}))
    assert final.estimates[0].totals.price == 5150000
    assert final.estimates[0].totals.md == 8
    for call in sent + a1.calls + a2.calls + a3.calls:
        assert "테스트사전코드" not in str(call) and "test@example.test" not in str(call)

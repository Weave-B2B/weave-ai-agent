import json

import pytest

from app.agents.agent2 import agent
from app.agents.agent2.hold_counts import HoldCounts
from app.llm.fake import FakeLlm
from test_a2_hold_counts import project, ask  # noqa: F401


@pytest.mark.parametrize("payload,family", [
    ({"text": "인 건 비"}, "COMPACT_MATCH"),
    ({"amount": "급여"}, "HIDDEN_VALUE"),
    ({"cells": ["인", "건", "비"]}, "CELL_JOIN"),
    ({"text": "회원가입 인 건 비"}, "MULTIPLE"),
])
def test_observer_only(project, payload, family):  # noqa: F811
    counts = HoldCounts()
    model = FakeLlm([])
    for observer in (None, counts):
        with pytest.raises(agent.Agent2Hold) as error:
            ask(project, model, json.dumps(payload), observer)
        assert error.value.diagnostic_code == "DLP_FINANCIAL_REVIEW"
    assert not model.calls
    assert [(key[4], n) for key, n in counts.snapshot().items()] == [(family, 1)]

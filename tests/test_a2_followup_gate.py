"""Offline acceptance targets. These tests are intentionally red on B/B1.
Place alongside test_a2_hold_counts.py and test_a2_contract_cases.py, run
explicitly with network denied from before collection. No external providers.
"""
import json
import pytest
from app.agents.agent2 import agent
from app.agents.agent2.hold_counts import HoldCounts
from app.llm.fake import FakeLlm
from test_a2_hold_counts import project, ask  # noqa: F401
from test_a2_contract_cases import CitationModel, contract  # noqa: F401


@pytest.mark.parametrize("text,expected", [
    ("회원 가입 기능을 추가한다.", "회원 가입 기능을 추가한다."),
    ("고객지원 가이드 검색", "고객지원 가이드 검색"),
    ("지원 가능", "지원 가능"),
    ("세금 계산서 조회 기능 추가", "세금 계산서 조회 기능 추가"),
    ("제7조 잔금 100만원", "제7조 잔금 [AMOUNT_1]"),
    ("잔금 100만원, 검수 후 14일 이내", "잔금 [AMOUNT_1], 검수 후 14일 이내"),
    ("제5조 잔금 2,000,000원 (30%)", "제5조 잔금 [AMOUNT_1] (30%)"),
    ("잔금 100만원, 지급일 2026-12-31", "잔금 [AMOUNT_1], 지급일 2026-12-31"),
])
def test_preserve_existing_normal_evidence(contract, text, expected):  # noqa: F811
    inp, rows = contract
    rows["base", "sec"]["text"] = text
    model = CitationModel()
    agent.LlmAgent2(model).run(inp)
    calls = [x for x in model.calls if x["tool_name"] == "submit_judgment"]
    assert len(calls) == 1
    docs = json.loads(calls[0]["user"].split("<candidates>\n")[1].split("\n")[0])
    assert any(d["text"] == expected for d in docs)
    assert all(t not in calls[0]["user"] for t in ("100만원", "2,000,000원"))


def test_unrelated_keys_do_not_form_ocr_cell(project):  # noqa: F811
    # Distinct unrelated fields. Do NOT extend this to real table fragments.
    model = FakeLlm([{"queries": ["검색"], "doc_types": []}])
    ask(project, model, json.dumps({"heading":"지원", "body":"가능"}))
    assert len(model.calls) == 1


@pytest.mark.parametrize("data", [
    {"text":"회원가입 기능을 추가한다."},
    {"text":"회원 가입 요청과 제조원가 안내"},
    {"text":"회원 가입 및 인 건 비 300만원"},
    {"text":"세금 계산서 조회 기능 추가\n발행번호 포함"},
    {"text":"제7조 잔금 100만원, 기밀문서"},
    {"text":"잔금 100만원, 검수 후 14일 이내\n내부단가 80만원"},
    {"text":"제7조 잔금 100만원, 지급일 2026-12-31, 마 진 10%"},
    {"text":"잔금 100만원 999999"},
    {"text":"잔금 100만원, 지급일 2026-02-30"},
    {"text":"잔금 1~30만원"},
    {"cells":["인", "건", "비"]},
    {"cells":["카", "드", "번", "호"]},
    {"amount":"급 여 500"},
])
def test_reject_mixed_or_uncertain(project, data):  # noqa: F811
    # The existing no-space lexical hold stays in force pending separate approval.
    model = FakeLlm([])
    with pytest.raises(agent.Agent2Hold) as e:
        ask(project, model, json.dumps(data), HoldCounts())
    assert e.value.diagnostic_code in {"DLP_FINANCIAL_REVIEW","DLP_CONTENT_POLICY",
                                      "DLP_PRICE_REVIEW","DLP_ACCOUNT_REVIEW"}
    assert not model.calls


@pytest.mark.parametrize("source,request_text,quote,label,accept", [
    ("내보내기는 포함하지 않는다.", "내보내기 추가", "내보내기는 포함", "in_scope", False),
    ("조회 기능은 포함한다. 단, 대량 조회는 제외한다.", "대량 조회 추가",
     "조회 기능은 포함한다", "in_scope", False),
    ("내보내기는 포함하지 않는다.", "내보내기 추가", "내보내기는 포함하지 않는다", "out_of_scope", True),
    ("조회 기능은 포함한다. 단, 대량 조회는 제외한다.", "대량 조회 추가",
     "대량 조회는 제외한다", "out_of_scope", True),
    ("검색 기능은 포함한다. 단, 업로드는 제외한다.", "검색 기능 추가",
     "검색 기능은 포함한다", "in_scope", True),
])
def test_quote_context(contract, source, request_text, quote, label, accept):  # noqa: F811
    # New synthetic analogues. Exact external Q counterexamples were not in the upload.
    inp, rows = contract
    rows["base", "sec"]["text"] = source
    rows["amend", "sec"]["text"] = "지원 채널 변경"
    inp = inp.model_copy(update={"message_text":request_text, "items":[
        inp.items[0].model_copy(update={"text":request_text})]})
    model = CitationModel(quote, label, 0)
    result = agent.LlmAgent2(model).run(inp).assessments[0]
    assert [x["tool_name"] for x in model.calls] == ["submit_search_plan", "submit_judgment"]
    if accept:
        assert result.label == label
        assert any(e.verified and e.quote == quote for e in result.evidence)
    else:
        assert result.label in {"unclear", "interpretation_needed"}
        assert not any(e.verified and e.quote == quote for e in result.evidence)

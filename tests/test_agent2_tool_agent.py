"""② 도구 사용 에이전트 테스트. 가짜 LLM이 행동을 고르고, 코드의 울타리(기준선·본 섹션·가드)를 검사한다.

판단 성능이 아니라 루프·도구 실행·종료·울타리를 본다.
"""
import threading

import pytest
from schema.schemas import Agent2Input

from app.agents.agent2.agent import Cite, Judgment
from app.agents.agent2.tool_agent import AgentStep, ToolAgent2
from app.agents.base import AgentFailure
from app.kb.loader import baselines, sections
from app.llm.client import LlmResult, Usage
from test_agent2 import GOLD, INPUTS


def _judgment(a: dict, q: dict | None, evidence=None) -> Judgment:
    from app.agents.agent2.agent import QuestionDraft
    return Judgment(
        sufficient=True, next_queries=[], label=a["label"],
        evidence=evidence if evidence is not None else [
            Cite(doc_id=e["doc_id"], section_id=e["section_id"], quote=e["quote"], role=e["role"],
                 match_type=e["match_type"]) for e in a["evidence"]],
        rationale=a["rationale"], evidence_level=a["evidence_level"] or "none", missing_info=a["missing_info"],
        uncertainties=a["uncertainties"], approved_change_ref=a["approved_change_ref"],
        question=QuestionDraft(text=q["text"], reason=q["reason"], field=q["field"], target=q["target"],
                               blocking=q["blocking"]) if q else None)


class ScriptLLM:
    """항목마다 script(item_id, n) → 행동을 돌려준다. 기본 script: 검색 1번 → 정답 근거 섹션 읽기 → 정답 제출."""

    def __init__(self, gold: dict, script=None):
        self.by_item = {a["item_id"]: a for a in gold["assessments"]}
        self.qs = {i: q for q in gold["questions"] for i in q["item_ids"]}
        self.script = script or self.default
        self.n: dict[str, int] = {}
        self.baseline_docs = set(baselines()[gold["context"]["baseline_id"]]["document_ids"])
        self.calls: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def default(self, item_id: str, n: int):
        a = self.by_item[item_id]
        reads = [AgentStep(thought="원문 확인", action="get_section", doc_id=e["doc_id"], section_id=e["section_id"])
                 for e in a["evidence"]]
        if a["label"] == "out_of_scope":                 # 범위 밖이면 기준선의 변경합의서도 확인한다 (코드가 강제)
            cited = {(e["doc_id"], e["section_id"]) for e in a["evidence"]}
            orders = sorted({k[0] for k, s in sections().items() if s["doc_type"] == "change_order" and k[0] in self.baseline_docs})
            reads += [AgentStep(thought="변경합의서 확인", action="get_section", doc_id=d,
                                section_id=next(k[1] for k in sections() if k[0] == d)) for d in orders
                      if not any(c[0] == d for c in cited)]
        steps = [AgentStep(thought="관련 조항 검색", action="search_docs", query=a["rationale"][:20])] + reads
        if n < len(steps):
            return steps[n]
        return AgentStep(thought="충분", action="submit_judgment", judgment=_judgment(a, self.qs.get(item_id)))

    def complete_structured(self, *, system, user, schema, tool_name="submit", max_tokens=None, temperature=None):
        item_id = user.split('"item_id": "')[1].split('"')[0]
        with self._lock:
            n = self.n.get(item_id, 0)
            self.n[item_id] = n + 1
            self.calls.append((item_id, schema.__name__))
        if schema is Judgment:                           # 상한 도달 후 강제 판단
            parsed = _judgment(self.by_item[item_id], self.qs.get(item_id))
        else:
            parsed = self.script(item_id, n)
        return LlmResult[schema](parsed=parsed, usage=Usage(input_tokens=10, output_tokens=5),
                                 latency_ms=1, provider="fake", model_id="script", retried=False)


def _run(case_id: str, script=None, **kw):
    llm = ScriptLLM(GOLD[case_id], script)
    return ToolAgent2(llm, **kw).run(Agent2Input.model_validate(INPUTS[case_id])), llm


@pytest.mark.parametrize("case_id", sorted(GOLD))
def test_agent_reproduces_gold_when_it_reads_the_evidence(case_id):
    out, _ = _run(case_id)
    gold = GOLD[case_id]
    assert out.status == gold["status"]
    assert [a.label for a in out.assessments] == [a["label"] for a in gold["assessments"]]
    assert all(e.verified and e.locator.startswith("chunk:") for a in out.assessments for e in a.evidence)
    assert out.meta.agent_version.startswith("a2-agent")


def test_result_records_prompt_version():   # #142 버전별 평가 비교용
    from app.agents.agent2.prompts import PROMPT_VERSION
    out, _ = _run("CR-A-001")
    assert out.meta.debug["prompt_version"] == PROMPT_VERSION


def test_actions_are_chosen_by_llm_and_recorded():
    out, _ = _run("CR-A-001")
    acts = out.meta.debug["actions"]["CR-A-001-1"]
    assert acts[0] == "search_docs" and "get_section" in acts and acts[-1] == "submit_judgment"


def test_unseen_section_cannot_be_cited():
    """읽지 않은 섹션을 인용하면 코드가 버리고, 근거가 없으면 unclear."""
    gold = GOLD["CR-A-001"]

    def lazy(item_id, n):                               # 아무것도 안 보고 바로 정답 제출
        a = {x["item_id"]: x for x in gold["assessments"]}[item_id]
        return AgentStep(thought="바로 제출", action="submit_judgment", judgment=_judgment(a, None))
    out, _ = _run("CR-A-001", lazy)
    assert all(a.label == "unclear" and not a.evidence for a in out.assessments)


def test_other_project_document_is_refused():
    seen_results = []

    def snoop(item_id, n):
        if n == 0:
            return AgentStep(thought="다른 프로젝트", action="get_section", doc_id="FSP-B-001-v1.0", section_id="F-01")
        a = {x["item_id"]: x for x in GOLD["CR-A-001"]["assessments"]}[item_id]
        cite = [Cite(doc_id="FSP-B-001-v1.0", section_id="F-01", quote="x", role="basis", match_type="direct")]
        return AgentStep(thought="제출", action="submit_judgment", judgment=_judgment(a, None, evidence=cite))
    out, _ = _run("CR-A-001", snoop)
    assert all(a.label == "unclear" for a in out.assessments)
    assert not any(e.doc_id.startswith("FSP-B") for a in out.assessments for e in a.evidence)


def test_bad_tool_args_are_returned_as_observation_not_crash():
    def clumsy(item_id, n):
        if n == 0:
            return AgentStep(thought="오타", action="get_section", doc_id="FSP-A-001-v1.0", section_id="F-999")
        return ScriptLLM(GOLD["CR-A-001"]).default(item_id, n - 1)
    out, llm = _run("CR-A-001", clumsy)
    assert [a.label for a in out.assessments] == [a["label"] for a in GOLD["CR-A-001"]["assessments"]]


def test_step_limit_forces_final_judgment():
    def wander(item_id, n):
        return AgentStep(thought="계속 검색", action="search_docs", query=f"리뷰 {n}")
    out, llm = _run("CR-A-001", wander)
    per_item = [s for i, s in llm.calls if i == "CR-A-001-1"]
    assert per_item.count("AgentStep") == ToolAgent2.max_steps and per_item[-1] == "Judgment"
    assert out.assessments[0].label in {"out_of_scope", "unclear"}   # 검색으로 본 섹션만 근거가 된다


def test_search_failure_is_retrieval_unavailable(monkeypatch):
    import app.agents.agent2.tool_agent as mod

    def boom(*a, **kw):
        raise RuntimeError("index down")
    monkeypatch.setattr(mod, "search_docs", boom)
    with pytest.raises(AgentFailure) as e:
        _run("CR-A-001")
    assert e.value.error.code == "RETRIEVAL_UNAVAILABLE"


def test_hints_disabled_are_not_shown():
    case_id = next(c for c, i in INPUTS.items() if any(it["feature_candidates"] for it in i["items"]))
    llm = ScriptLLM(GOLD[case_id])
    seen_users = []
    orig = llm.complete_structured

    def spy(**kw):
        seen_users.append(kw["user"])
        return orig(**kw)
    llm.complete_structured = spy
    ToolAgent2(llm, use_hints=False).run(Agent2Input.model_validate(INPUTS[case_id]))
    assert all('"feature_hints": []' in u for u in seen_users)


def test_registry_builds_tool_agent_by_default(monkeypatch):
    from app.agents import registry
    from app.core.config import settings
    monkeypatch.setattr(settings, "agent2_style", "agent")
    assert isinstance(registry.build_agent2(ScriptLLM(GOLD["CR-A-001"])), ToolAgent2)
    monkeypatch.setattr(settings, "agent2_style", "workflow")
    assert not isinstance(registry.build_agent2(ScriptLLM(GOLD["CR-A-001"])), ToolAgent2)


def _spy_users(case_id: str, script=None):
    llm = ScriptLLM(GOLD[case_id], script)
    users: list[str] = []
    orig = llm.complete_structured

    def spy(**kw):
        users.append(kw["user"])
        return orig(**kw)
    llm.complete_structured = spy
    out = ToolAgent2(llm).run(Agent2Input.model_validate(INPUTS[case_id]))
    return out, users


def test_first_observation_lists_contract_sections():
    _, users = _spy_users("CR-A-001")
    first = users[0]
    assert "<contract_sections>" in first and '"section_id":"C-06"' in first   # 하자 조항 제목이 처음부터 보인다
    read_part = first.split("<read_sections>", 1)[1].split("</read_sections>", 1)[0]
    assert '"doc_type":"change_order"' in read_part                         # 변경합의서 '변경 대상' 조항만 미리 읽은 상태
    assert '"doc_type":"contract"' not in read_part


def test_contract_index_alone_does_not_allow_citation():
    """목록에 제목만 본 조항은 근거가 될 수 없다 — 읽어야 한다."""
    def cite_index_only(item_id, n):
        a = {x["item_id"]: x for x in GOLD["CR-A-001"]["assessments"]}[item_id]
        cite = [Cite(doc_id="CTR-A-001-v1.0", section_id="C-06", quote="하자", role="policy", match_type="direct")]
        return AgentStep(thought="목록만 보고 제출", action="submit_judgment", judgment=_judgment(a, None, evidence=cite))
    out, _ = _run("CR-A-001", cite_index_only)
    assert not any(e.section_id == "C-06" for a in out.assessments for e in a.evidence)


def test_read_section_text_is_sent_once_and_reread_is_noted():
    a = GOLD["CR-A-001"]["assessments"][0]
    ev = a["evidence"][0]
    text = sections()[(ev["doc_id"], ev["section_id"])]["text"]

    def reread(item_id, n):
        if n < 3:                                        # 같은 섹션을 세 번 읽으려 한다
            return AgentStep(thought="읽기", action="get_section", doc_id=ev["doc_id"], section_id=ev["section_id"])
        return ScriptLLM(GOLD["CR-A-001"]).default(item_id, 0) if n == 3 else \
            AgentStep(thought="제출", action="submit_judgment", judgment=_judgment(a, None))
    out, users = _spy_users("CR-A-001", reread)
    assert all(u.count(text) <= 1 for u in users)                # 전문은 관찰마다 최대 한 번
    assert "이미 읽음" in users[3]


def test_search_omits_snippet_for_already_read_sections():
    a = GOLD["CR-A-001"]["assessments"][0]
    ev = a["evidence"][0]
    agent = ToolAgent2(ScriptLLM(GOLD["CR-A-001"]))
    allowed = agent._baseline_docs("P-COM-101:BL-2")
    seen, read = [], {}
    agent._run_tool(AgentStep(thought="", action="get_section", doc_id=ev["doc_id"], section_id=ev["section_id"]),
                    "P-COM-101:BL-2", allowed, seen, read)
    res = agent._run_tool(AgentStep(thought="", action="search_docs", query=sections()[(ev["doc_id"], ev["section_id"])]["heading"]),
                          "P-COM-101:BL-2", allowed, seen, read)["results"]
    hit = [r for r in res if (r["doc_id"], r["section_id"]) == (ev["doc_id"], ev["section_id"])]
    assert hit and hit[0].get("read") is True and "snippet" not in hit[0]


def test_precheck_pushes_back_once_when_hint_unread():
    """힌트 조항을 안 보고 제출하면 한 번 되돌린다. 두 번째 제출은 받는다 (무한 반복 방지)."""
    case_id = next(c for c, i in INPUTS.items() if any(it["feature_candidates"] for it in i["items"]))
    gold = GOLD[case_id]

    def eager(item_id, n):
        a = {x["item_id"]: x for x in gold["assessments"]}[item_id]
        return AgentStep(thought="바로 제출", action="submit_judgment", judgment=_judgment(a, None))
    out, llm = _run(case_id, eager)
    for item_id, steps in out.meta.debug["steps"].items():
        if any(it["feature_candidates"] for it in INPUTS[case_id]["items"] if it["item_id"] == item_id):
            assert steps[0].get("rejected") and "기능 후보" in steps[0]["gaps"][0]
            assert steps[-1] == {"action": "submit_judgment"} and len(steps) == 2


def test_precheck_requires_defect_clause_for_defect_items():
    case_id = next(c for c, i in INPUTS.items() if any(it["intent"] == "defect" for it in i["items"]))
    item = next(it for it in INPUTS[case_id]["items"] if it["intent"] == "defect")
    from schema.schemas import Item
    agent = ToolAgent2(ScriptLLM(GOLD[case_id]), use_hints=False)
    allowed = agent._baseline_docs(INPUTS[case_id]["context"]["baseline_id"])
    gaps = agent._precheck(Item.model_validate(item), [], [], {}, allowed)
    assert any("하자" in g for g in gaps)
    defect = next(k for k, s in sections().items() if k[0] in allowed and s["doc_type"] == "contract" and "하자" in s["heading"])
    assert agent._precheck(Item.model_validate(item), [], [defect], {defect: {}}, allowed) == []



def test_precheck_requires_change_order_before_out_of_scope():
    # 최초 범위 제외(OUT) 기능도 이후 변경합의서로 승인됐을 수 있다 — 변경합의서를 읽지 않고 범위 밖이면 되돌린다
    from schema.schemas import Item
    item = Item.model_validate(INPUTS["CR-A-001"]["items"][0])
    agent = ToolAgent2(ScriptLLM(GOLD["CR-A-001"]), use_hints=False)
    allowed = agent._baseline_docs("P-COM-101:BL-2")
    order = next(k for k, s in sections().items() if k[0] in allowed and s["doc_type"] == "change_order")
    out_of_scope = Judgment.model_construct(label="out_of_scope")
    gaps = agent._precheck(item, [], [], {}, allowed, out_of_scope)
    assert any("변경합의서" in g and f"{order[0]}:{order[1]}" in g for g in gaps)
    assert agent._precheck(item, [], [order], {order: {}}, allowed, out_of_scope) == []
    assert agent._precheck(item, [], [], {}, allowed, Judgment.model_construct(label="in_scope")) == []
    assert agent._precheck(item, [], [], {}, agent._baseline_docs("P-COM-101:BL-1"), out_of_scope) == []   # 변경합의서 없는 기준선


def test_precheck_requires_every_change_order_not_just_one(monkeypatch):
    # 변경합의서가 둘이면 다른 기능을 승인한 쪽만 읽고 범위 밖으로 넘어가지 못한다
    from schema.schemas import Item
    from app.agents.agent2 import tool_agent
    secs = {**sections(), ("CO-NEW", "CO-01"): {**sections()[("CO-A-001-v1.0", "CO-01")], "doc_id": "CO-NEW"},
            ("CO-NEW", "CO-02"): {**sections()[("CO-A-001-v1.0", "CO-02")], "doc_id": "CO-NEW"}}
    monkeypatch.setattr(tool_agent, "sections", lambda: secs)
    item = Item.model_validate(INPUTS["CR-A-001"]["items"][0])
    agent = ToolAgent2(ScriptLLM(GOLD["CR-A-001"]), use_hints=False)
    allowed = agent._baseline_docs("P-COM-101:BL-2") | {"CO-NEW"}
    out_of_scope = Judgment.model_construct(label="out_of_scope")
    first = ("CO-A-001-v1.0", "CO-01")
    gaps = agent._precheck(item, [], [first], {first: {}}, allowed, out_of_scope)
    assert gaps and "CO-NEW:CO-01" in gaps[0] and "CO-A-001-v1.0" not in gaps[0]
    other = ("CO-NEW", "CO-01")
    assert agent._precheck(item, [], [first, other], {first: {}, other: {}}, allowed, out_of_scope) == []

def test_forced_out_of_scope_without_change_order_is_held():
    # 단계 상한 강제 판단은 제출 전 점검을 거치지 않으므로, 변경합의서를 안 읽은 범위 밖 판단은 보류로 내린다
    agent = ToolAgent2(ScriptLLM(GOLD["CR-A-001"]), use_hints=False)
    allowed = agent._baseline_docs("P-COM-101:BL-2")
    j = Judgment.model_construct(label="out_of_scope", missing_info=[])
    held = agent._hold_unchecked_out_of_scope(j, {}, allowed)
    assert held.label == "unclear" and "CO-A-001-v1.0" in held.missing_info[0]
    read = {("CO-A-001-v1.0", "CO-01"): {}}
    assert agent._hold_unchecked_out_of_scope(j, read, allowed).label == "out_of_scope"
    in_scope = Judgment.model_construct(label="in_scope", missing_info=[])
    assert agent._hold_unchecked_out_of_scope(in_scope, {}, allowed).label == "in_scope"


def test_change_order_targets_are_preloaded_so_out_of_scope_is_not_held():
    # 변경합의서 '변경 대상' 조항은 항목 시작 시 읽은 상태라, 검색만 하고 바로 낸 범위 밖 판단도 보류로 내려가지 않는다 (CR-06)
    a = GOLD["CR-A-001"]["assessments"][0]
    out_j = _judgment({**a, "label": "out_of_scope", "approved_change_ref": None}, None)

    reads = [AgentStep(thought="근거 확인", action="get_section", doc_id=e["doc_id"], section_id=e["section_id"])
             for e in a["evidence"] if not e["doc_id"].startswith("CO-")]   # 변경합의서는 직접 읽지 않는다

    def no_change_order_read(item_id, n):
        if n < len(reads):
            return reads[n]
        return AgentStep(thought="범위 밖", action="submit_judgment", judgment=out_j)
    out, llm = _run("CR-A-001", no_change_order_read)
    assert not any(s.get("rejected") for s in out.meta.debug["steps"]["CR-A-001-1"])   # 되돌림도 없다
    assert out.assessments[0].label == "out_of_scope"
    assert not any("변경합의서 승인 여부 미확인" in m for m in out.assessments[0].missing_info)


def test_preload_reads_every_change_order_target():
    agent = ToolAgent2(ScriptLLM(GOLD["CR-A-001"]))
    allowed = set(baselines()[GOLD["CR-A-001"]["context"]["baseline_id"]]["document_ids"])
    seen, read = [], {}
    agent._preload_change_orders(allowed, seen, read)
    targets = agent._change_order_targets(allowed)
    assert targets and all(k in read and k in seen for k in targets)
    assert agent._unread_change_orders(read, allowed) == []


def test_steps_trace_records_queries_and_hits():
    out, _ = _run("CR-A-001")
    steps = out.meta.debug["steps"]["CR-A-001-1"]
    search = next(s for s in steps if s["action"] == "search_docs")
    assert search["query"] and search["hits"]


def _flaky(code: str, retryable: bool, fails: int):
    from schema.schemas import AgentError
    llm = ScriptLLM(GOLD["CR-A-001"])
    orig, n = llm.complete_structured, {"left": fails}

    def call(**kw):
        if n["left"] > 0:
            n["left"] -= 1
            raise AgentFailure(AgentError(code=code, message="x", stage=None, retryable=retryable))
        return orig(**kw)
    llm.complete_structured = call
    return llm, n


def test_rate_limit_is_retried_with_backoff(monkeypatch):
    import app.agents.agent2.agent as mod
    slept = []
    monkeypatch.setattr(mod.time, "sleep", slept.append)
    llm, _ = _flaky("MODEL_TIMEOUT", True, 2)
    out = ToolAgent2(llm).run(Agent2Input.model_validate(INPUTS["CR-A-001"]))
    assert out.meta.debug["llm_retries"] == 2 and len(slept) == 2 and slept[1] > slept[0]


def test_retries_are_bounded(monkeypatch):
    import app.agents.agent2.agent as mod
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    llm, _ = _flaky("MODEL_TIMEOUT", True, 99)
    with pytest.raises(AgentFailure) as e:
        ToolAgent2(llm).run(Agent2Input.model_validate(INPUTS["CR-A-001"]))
    assert e.value.error.code == "MODEL_TIMEOUT" and e.value.error.stage == "agent2"


@pytest.mark.parametrize("code,retryable", [("INTERNAL_ERROR", False), ("OUTPUT_INVALID", True)])
def test_non_rate_limit_errors_are_not_retried(monkeypatch, code, retryable):
    import app.agents.agent2.agent as mod
    slept = []
    monkeypatch.setattr(mod.time, "sleep", slept.append)
    llm, n = _flaky(code, retryable, 1)
    with pytest.raises(AgentFailure):
        ToolAgent2(llm).run(Agent2Input.model_validate(INPUTS["CR-A-001"]))
    assert slept == []


# ---- #100 같은 항목 찾기·값 비교 ----
def _read(agent, allowed, seen, read, key):
    agent._run_tool(AgentStep(thought="", action="get_section", doc_id=key[0], section_id=key[1]), "P-COM-101:BL-2", allowed, seen, read)


def test_find_same_items_searches_other_baseline_docs_and_allows_citation():
    agent = ToolAgent2(ScriptLLM(GOLD["CR-A-001"]))
    allowed = agent._baseline_docs("P-COM-101:BL-2")
    spec = next(k for k, s in sections().items() if k[0] in allowed and s["doc_type"] == "functional_spec" and len(s["text"]) > 40)
    seen, read = [], {}
    step = AgentStep(thought="", action="find_same_items", doc_id=spec[0], section_id=spec[1])
    assert "error" in agent._run_tool(step, "P-COM-101:BL-2", allowed, seen, read)          # 읽기 전에는 못 쓴다
    _read(agent, allowed, seen, read, spec)
    res = agent._run_tool(step, "P-COM-101:BL-2", allowed, seen, read)["results"]
    assert res and all(r["doc_id"] != spec[0] and r["doc_id"] in allowed for r in res)      # 다른 기준선 문서만
    assert all((r["doc_id"], r["section_id"]) in seen for r in res)                         # 찾은 섹션은 근거 후보


def test_compare_values_needs_two_read_sections_and_reports_differences():
    agent = ToolAgent2(ScriptLLM(GOLD["CR-A-001"]))
    allowed = agent._baseline_docs("P-COM-101:BL-2")
    seen, read = [], {}
    a, b = [k for k, s in sections().items() if k[0] in allowed and any(c.isdigit() for c in s["text"])][:2]
    step = AgentStep(thought="", action="compare_values", refs=[f"{a[0]}:{a[1]}", f"{b[0]}:{b[1]}"])
    assert "먼저 get_section" in agent._run_tool(step, "P-COM-101:BL-2", allowed, seen, read)["error"]
    assert "2개 이상" in agent._run_tool(AgentStep(thought="", action="compare_values", refs=[f"{a[0]}:{a[1]}"]),
                                        "P-COM-101:BL-2", allowed, seen, read)["error"]
    _read(agent, allowed, seen, read, a)
    _read(agent, allowed, seen, read, b)
    out = agent._run_tool(step, "P-COM-101:BL-2", allowed, seen, read)
    assert set(out["values"]) == {f"{a[0]}:{a[1]}", f"{b[0]}:{b[1]}"} and len(out["differences"]) == 1


def test_compare_values_pairs_changed_numbers():
    read = {("Q", "1"): {"text": "사진 첨부는 최대 3장, 금액 1,200,000원"}, ("S", "2"): {"text": "사진 첨부는 최대 5장, 금액 1,200,000원"}}
    out = ToolAgent2._compare(["Q:1", "S:2"], read)
    diffs = out["differences"]["Q:1 → S:2"]
    assert any(d["before"] == "3장" and d["after"] == "5장" for d in diffs)
    assert not any(d["kind"] == "amount" for d in diffs)                                   # 같은 금액은 차이가 아니다


def test_precheck_pushes_back_in_scope_with_exclusion_quote():
    from schema.schemas import Item
    from app.agents.agent2.agent import Cite
    item = Item.model_validate(INPUTS["CR-A-001"]["items"][0])
    agent = ToolAgent2(ScriptLLM(GOLD["CR-A-001"]), use_hints=False)
    allowed = agent._baseline_docs("P-COM-101:BL-2")
    j = Judgment.model_construct(
        label="in_scope",
        evidence=[Cite(doc_id="DOC", section_id="SEC-1", quote="부산역 주변 후보를 구성하지 않는다.", role="basis", match_type="direct")],
    )
    gaps = agent._precheck(item, [], [], {}, allowed, j)
    assert any("부정·제외 표현" in g and "구성하지 않는다" in g for g in gaps)


def test_apply_guards_downgrades_contradictory_in_scope_to_unclear(monkeypatch):
    from schema.schemas import Agent2Output, Assessment, Context, Evidence
    import app.agents.agent2.guards as guards_mod

    monkeypatch.setattr(guards_mod, "baselines", lambda: {"BL-1": {"document_ids": ["DOC-1"]}})
    monkeypatch.setattr(guards_mod, "documents", lambda: {"DOC-1": {"project_id": "P-1", "doc_type": "functional_spec"}})
    monkeypatch.setattr(guards_mod, "verify_quote", lambda q, d, s: {"verified": True})

    out = Agent2Output(
        context=Context(case_id="C-1", project_id="P-1", baseline_id="BL-1", baseline_as_of="2026-07-01"),
        status="READY_FOR_REVIEW",
        assessments=[
            Assessment(
                item_id="R1",
                label="in_scope",
                evidence=[
                    Evidence(
                        doc_id="DOC-1",
                        doc_version="DOC-1",
                        section_id="B1-00035",
                        quote="지원 지역 안내를 제공한다. 부산역 주변 후보를 구성하지 않는다.",
                        role="basis",
                        match_type="direct",
                        verified=False,
                    )
                ],
                rationale="기능명세서에 언급되어 포함됩니다.",
                evidence_level="strong",
            )
        ],
    )
    guarded = guards_mod.apply_guards(out)
    a = guarded.assessments[0]
    assert a.label == "unclear"
    assert a.evidence_level == "interpretation_needed"
    assert any("구성하지 않는다" in m and "담당자가 확인" in m for m in a.missing_info)
    assert any("B1-00035" in u for u in a.uncertainties)

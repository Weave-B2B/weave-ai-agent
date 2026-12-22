"""문서 검토 에이전트 LangGraph 엔진 (#249) — 기본 엔진과 같은 행동 스크립트에서 같은 결과를 내는지 확인."""
import pytest

from app.agents.doc_review import DocReviewAgent, DocReviewInput, build_doc_review_agent
from app.agents.doc_review.graph import DocReviewGraphAgent
from app.llm.fake import FakeLlm
from eval.doc_review.dataset import load_cases, materialize


@pytest.fixture(autouse=True)
def _single_action(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "doc_review_multi_action", False)
    monkeypatch.setattr(settings, "doc_review_read_cap", 6)


def _case(cid):
    case = next(c for c in load_cases() if c["id"] == cid)
    return DocReviewInput(as_of=case["as_of"], documents=materialize(case), prior_judgments=case.get("prior_judgments", []))


def _keys(inp):
    return [f"{d['document_id']}@v{d['version_no']}#{i['item_id']}" for d in inp.documents for i in d["items"]]


def _comparable(result):
    data = result.model_dump()
    data["usage"] = {k: v for k, v in data["usage"].items() if k != "engine"}
    return data


def _both(inp, script):
    classic_llm, graph_llm = FakeLlm(list(script)), FakeLlm(list(script))
    classic = DocReviewAgent(classic_llm).run(inp)
    graph = DocReviewGraphAgent(graph_llm).run(inp)
    return classic, graph, classic_llm, graph_llm


def test_same_result_as_classic_for_record_and_finish():
    inp = _case("V06")
    target = next(k for k in _keys(inp) if k.startswith("CTR-A-001-v1.0@v2") and "B1-00005" in k)
    script = [
        {"thought": "금액 변경", "action": "record_finding", "keys": [], "codes": [],
         "finding": {"type": "CHANGE", "items": [target], "title": "계약 대금 변경", "explanation": "증액",
                     "confidence": "high", "change": "modified"}},
        {"thought": "끝", "action": "finish", "keys": [], "codes": []},
    ]
    classic, graph, cl, gl = _both(inp, script)
    assert _comparable(classic) == _comparable(graph)
    assert [c["user"] for c in cl.calls] == [c["user"] for c in gl.calls]     # LLM이 본 관찰도 같다
    assert (classic.usage["engine"], graph.usage["engine"]) == ("classic", "langgraph")


def test_same_result_when_finish_is_rejected():
    inp = _case("M08")
    classic, graph, cl, gl = _both(inp, [{"thought": "끝", "action": "finish", "keys": [], "codes": []}] * 3)
    assert len(gl.calls) == len(cl.calls) == 3
    assert _comparable(classic) == _comparable(graph)


def test_step_limit_runs_final_extract(monkeypatch):
    inp = _case("M08")
    monkeypatch.setattr(DocReviewAgent, "max_steps", 2)
    script = [{"thought": "찾기", "action": "find_same_items", "query": "제1조", "keys": [], "codes": []}] * 2 + [{"findings": []}]
    classic, graph, cl, gl = _both(inp, script)
    assert len(gl.calls) == len(cl.calls) == 3                       # 2단계 + 마무리 제출
    assert gl.calls[-1]["tool_name"] == "submit_findings"
    assert _comparable(classic) == _comparable(graph)


def test_builder_selects_engine(monkeypatch):
    from app.core.config import settings
    llm = FakeLlm([])
    assert type(build_doc_review_agent(llm)) is DocReviewAgent
    monkeypatch.setattr(settings, "doc_review_engine", "langgraph")
    assert isinstance(build_doc_review_agent(llm), DocReviewGraphAgent)
    with pytest.raises(ValueError):
        build_doc_review_agent(llm, engine="nope")


def test_langfuse_is_off_without_settings_and_blocks_remote_hosts(monkeypatch):
    from app.core.config import settings
    from app.core.tracing_langfuse import is_local_host, langfuse_callbacks
    assert langfuse_callbacks(settings.model_copy(update={"langfuse_public_key": ""})) == []
    remote = settings.model_copy(update={"langfuse_host": "https://cloud.langfuse.com", "langfuse_public_key": "pk", "langfuse_secret_key": "sk"})
    assert langfuse_callbacks(remote) == []                     # 외부 주소는 명시 허용 없이는 꺼짐
    assert is_local_host("http://localhost:3100") and is_local_host("http://host.docker.internal:3100")
    assert not is_local_host("https://cloud.langfuse.com")

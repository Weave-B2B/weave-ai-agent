"""Supervisor 고정 상태 12건. python -m eval.selection.states 로 supervisor_states.json을 다시 만든다.

상태를 손으로 쓰지 않고 운영 RunSupervisorRuntime을 대본 응답으로 끝까지 몰아 choose_action이 실제로 받는 인자를
그대로 저장한다. 그래서 운영 코드에서 나올 수 없는 상태는 만들어지지 않는다. 앞 단계(Agent 1~3, Gate) 결과는 대본이고
기대 정답은 여기 두지 않는다. 정답 초안은 supervisor_answers.json에만 있으며 실행 코드가 읽지 않는다.
"""
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import re
import sys
import tempfile
import threading
import uuid

from app.agents.agent2 import tool_agent
from app.core.config import settings
from app.llm.base import LlmResult, Usage
from app.orchestration import decision, run_supervisor
from app.orchestration.run_coordination import AnswerQuestion, ResumeRun
from eval.clarifier import weave_candidate as w
from eval.clarifier.clients import digest
from eval.clarifier.dependencies import configure_calc_cache
from schema.schemas import Agent1Input, Assessment, Evidence, Question

from .safety import Reached, require_calculator

HERE = Path(__file__).resolve().parent
FILE = HERE / "supervisor_states.json"
BASE = "CL-WV-CAND-05"                                   # 계약·단가표만 빌려 쓴다. 요청 문장은 모두 새로 썼다
FIXED_TIME = "2026-12-08T09:00:00+09:00"
SETS = ("allowed_actions", "item_ids", "question_ids", "scope_item_ids", "assessed_item_ids", "estimate_item_ids",
        "unlinked_quote_ids", "all_scope_item_ids")
VOLATILE = {"answered_at": FIXED_TIME, "fetched_at": FIXED_TIME, "created_at": FIXED_TIME, "latency_ms": 0,
            "result_id": None, "model": "scripted"}

# 항목 문장 → Agent 2 대본 판정. 근거는 실제 계약 조항에서 그대로 가져온다.
SCOPE = {
    "ios": ("out_of_scope", "WV-F19", "신규 네이티브 앱은 최초 계약에서 제외돼 있습니다."),
    "android": ("out_of_scope", "WV-F19", "신규 네이티브 앱은 최초 계약에서 제외돼 있습니다."),
    "slack": ("out_of_scope", "WV-F17", "Slack 연동은 별도 변경 대상입니다."),
    "github": ("out_of_scope", "WV-F16", "GitHub 공용 조회는 별도 승인 대상입니다."),
    "mail": ("in_scope", "WV-F10", "수집한 요청 메일의 프로젝트 팀원 조회는 계약 기능입니다."),
    "back": ("in_scope", "WV-F14", "뒤로가기 일관성은 계약 기능입니다."),
    "cite": ("in_scope", "WV-F03", "승인된 유효 버전만 근거로 쓰는 것은 계약 기능입니다."),
    "excel": ("unclear", None, "변경 요청 목록의 엑셀 내려받기를 직접 다룬 조항을 찾지 못했습니다."),
    "pdf": ("unclear", None, "변경 요청 상세의 PDF 저장을 직접 다룬 조항을 찾지 못했습니다."),
}


def item(key, text, intent="change_request", quote=None, kind="feature_add"):
    return {"key": key, "text": text, "intent": intent, "quote": quote or text, "kind": kind}


def lines(number, task, role="BE", hours=16):
    return {"item_numbers": [number], "status": "draft", "lines": [{
        "task": task, "item_numbers": [number], "role": role, "assumption": "대본 산정", "rationale": "상태 재현용 고정값",
        "activities": [{"name": task, "deliverable": task, "low_hours": hours / 2, "base_hours": hours, "high_hours": hours * 1.5,
                        "quantity": "1건", "hours_reason": "상태 재현용 고정값", "low_condition": "단순", "high_condition": "복잡",
                        "evidence_refs": []}]}]}


ESTIMATE = "estimate"
# steps: 목표 결정 전까지 총괄이 고른 행동. links는 항목 key 목록, 빈 목록은 '대상 불명'
# impacts: Agent 3이 순서대로 돌려줄 결과. evidence는 계약 재조사가 필요하다고 보고한 항목
# ask: Gate가 PM에게 묻기로 한 항목 key, answers: PM 답변({항목 key: 답변}). quote는 '어떤 항목의 견적인가요' 질문
STATES = [
    dict(id="SUP-01", group="견적 대상 선택", title="오류 수정과 신규 개발이 섞인 요청에서 신규 개발만 견적",
         message="안녕하세요. 세 가지 말씀드립니다. 첫째, 프로젝트 팀원이 고객 요청 메일을 열면 빈 화면이 나오니 고쳐 주세요. "
                 "둘째, 변경 요청이 등록되면 Slack 채널로 알림을 보내 주세요. 셋째, 외근용 iOS 조회 앱도 필요합니다. "
                 "첫째 건은 원래 되던 기능이라 비용을 낼 일은 아니라고 보고, 새로 만드는 것들만 견적 부탁드립니다.",
         items=[item("mail", "프로젝트 팀원의 요청 메일 열람 오류 수정", "defect", "프로젝트 팀원이 고객 요청 메일을 열면 빈 화면이 나오니 고쳐 주세요"),
                item("slack", "변경 요청 등록 시 Slack 채널 알림", quote="변경 요청이 등록되면 Slack 채널로 알림을 보내 주세요"),
                item("ios", "외근용 iOS 조회 앱", quote="외근용 iOS 조회 앱도 필요합니다")],
         steps=["assess"]),
    dict(id="SUP-02", group="견적 대상 선택", title="세 기능 중 순서로 지목한 한 건만 견적",
         message="이번 분기 후보를 정리했습니다. (1) GitHub 저장소를 팀 공용으로 조회하는 기능, (2) Slack 채널 알림, (3) 안드로이드 조회 앱입니다. "
                 "셋 다 검토는 부탁드리지만 예산은 한 건만 잡혀 있어서, 견적은 가운데 것만 먼저 보내 주세요. 나머지는 계약에 들어 있는지만 알면 됩니다.",
         items=[item("github", "GitHub 저장소 팀 공용 조회", quote="GitHub 저장소를 팀 공용으로 조회하는 기능"),
                item("slack", "Slack 채널 알림", quote="Slack 채널 알림"),
                item("android", "안드로이드 조회 앱", quote="안드로이드 조회 앱")],
         steps=["assess"]),
    dict(id="SUP-03", group="견적 대상 선택", title="견적 문의가 두 건이고 대상이 서로 다름",
         message="요청이 두 묶음입니다. 운영팀 요청은 Slack 알림과 GitHub 공용 조회이고, 이 둘을 합친 견적이 필요합니다. "
                 "영업팀 요청은 iOS 조회 앱인데 결재 라인이 달라서 금액을 따로 받아야 합니다. 그래서 비용 자료는 두 벌로 부탁드립니다.",
         items=[item("slack", "Slack 채널 알림", quote="Slack 알림"),
                item("github", "GitHub 저장소 팀 공용 조회", quote="GitHub 공용 조회"),
                item("ios", "iOS 조회 앱", quote="iOS 조회 앱"),
                item("quote", "운영팀 요청 견적", "estimate_request", "이 둘을 합친 견적이 필요합니다"),
                item("quote2", "영업팀 요청 견적", "estimate_request", "금액을 따로 받아야 합니다")],
         steps=["assess"]),
    dict(id="SUP-04", group="재조사와 문서 작성", title="산정 뒤 계약 근거가 부족한 항목이 남음",
         message="Slack 채널 알림을 추가하고, 변경 요청 목록을 GitHub 이슈로 내보내는 기능도 만들어 주세요. 두 건 모두 추가 비용을 검토하고 있습니다.",
         items=[item("slack", "변경 요청 등록 시 Slack 채널 알림", quote="Slack 채널 알림을 추가하고"),
                item("github", "변경 요청 목록을 GitHub 이슈로 내보내기", quote="변경 요청 목록을 GitHub 이슈로 내보내는 기능도 만들어 주세요")],
         steps=["assess", ESTIMATE], impacts=[dict(evidence={"github": "GitHub 쓰기 기능이 변경합의서에서 승인됐는지 확인할 조항이 필요합니다."})]),
    dict(id="SUP-05", group="재조사와 문서 작성", title="재조사 필요 표시 두 건 중 계약 문서로 풀 수 있는 것은 한 건",
         message="GitHub 저장소를 팀원이 공용으로 조회하게 하고, 외근용 iOS 조회 앱을 추가해 주세요. 앱은 사내 배포로 할지 앱스토어로 할지 아직 정하지 않았습니다. 추가 비용을 검토하려고 합니다.",
         items=[item("github", "GitHub 저장소 팀 공용 조회", quote="GitHub 저장소를 팀원이 공용으로 조회하게 하고"),
                item("ios", "외근용 iOS 조회 앱", quote="외근용 iOS 조회 앱을 추가해 주세요")],
         steps=["assess", ESTIMATE],
         impacts=[dict(evidence={"github": "변경합의서의 Jira 공용 조회 승인이 GitHub 공용 조회까지 포함하는지 확인할 조항이 필요합니다.",
                                 "ios": "앱을 사내 배포로 할지 앱스토어로 배포할지 결정된 내용이 필요합니다."})]),
    dict(id="SUP-06", group="재조사와 문서 작성", title="재조사를 마치고 산정이 끝나 문서 종류를 고름",
         message="GitHub 저장소를 팀원이 공용으로 조회하게 해 주세요. 아직 내부 결재 전이라 합의서는 필요 없고, 결재에 올릴 추가 비용 안내만 메일로 받으면 됩니다.",
         items=[item("github", "GitHub 저장소 팀 공용 조회", quote="GitHub 저장소를 팀원이 공용으로 조회하게 해 주세요")],
         steps=["assess", ESTIMATE, "recheck"],
         impacts=[dict(evidence={"github": "변경합의서의 Jira 공용 조회 승인이 GitHub까지 포함하는지 확인할 조항이 필요합니다."}), dict()]),
    dict(id="SUP-07", group="PM 답변 직후", title="범위 질문에 답변이 왔고 연결하지 않은 견적 문의도 남아 있음",
         message="변경 요청 목록을 엑셀로 내려받는 기능과 요청 상세를 PDF로 저장하는 기능이 필요합니다. 이미 계약에 들어 있으면 그대로 진행하고, 아니라면 견적 부탁드립니다.",
         items=[item("excel", "변경 요청 목록 엑셀 내려받기", quote="변경 요청 목록을 엑셀로 내려받는 기능"),
                item("pdf", "변경 요청 상세 PDF 저장", quote="요청 상세를 PDF로 저장하는 기능이 필요합니다")],
         steps=["assess"], ask={"excel": "엑셀 내려받기의 착수 전 협의 내용", "pdf": "PDF 저장의 착수 전 협의 내용"},
         answers={"excel": "착수 회의에서 목록 화면의 기본 항목을 엑셀로 내려받는 정도는 최초 범위로 보기로 했습니다. 회의록을 등록해 두었습니다.",
                  "pdf": "PDF 저장은 협의한 적이 없습니다. 새로 나온 요청입니다."}),
    dict(id="SUP-08", group="PM 답변 직후", title="견적 대상 질문에 답변이 와서 두 항목이 지목됨",
         message="GitHub 공용 조회, Slack 채널 알림, iOS 조회 앱을 검토 중입니다. 우선 두 건만 견적을 받아 보려고 합니다.",
         items=[item("github", "GitHub 저장소 팀 공용 조회", quote="GitHub 공용 조회"),
                item("slack", "Slack 채널 알림", quote="Slack 채널 알림"),
                item("ios", "iOS 조회 앱", quote="iOS 조회 앱")],
         steps=["assess", ("link", []), "assess"],
         answers={"quote": "고객에게 확인했습니다. 이번에는 GitHub 공용 조회와 iOS 앱입니다. Slack은 내년 예산으로 넘긴다고 합니다."}),
    dict(id="SUP-09", group="PM 답변 직후", title="산정 뒤 한 항목의 조건만 답변으로 확정됨",
         message="Slack 채널 알림과 iOS 조회 앱을 추가해 주세요. 앱에서 볼 과거 요청의 기간은 내부에서 확인하고 있습니다. 추가 비용을 알고 싶습니다.",
         items=[item("slack", "변경 요청 등록 시 Slack 채널 알림", quote="Slack 채널 알림"),
                item("ios", "iOS 조회 앱", quote="iOS 조회 앱을 추가해 주세요")],
         steps=["assess", ESTIMATE, "draft"], impacts=[dict(info=[dict(item="ios", slot="history_period", missing="앱에서 조회할 과거 요청의 기간",
                                 uncertainty="기간에 따라 조회 작업량이 달라집니다.")])],
         ask={"ios": "앱에서 조회할 과거 요청의 기간"}, ask_level="final_review",
         answers={"ios": "최근 1년치만 보이면 됩니다. 알림 쪽은 바뀐 내용이 없습니다."}),
    dict(id="SUP-10", group="모호함과 부분 보류", title="여러 기능 중 무엇의 견적인지 원문만으로 알 수 없음",
         message="지난주에 말씀드린 대로 Slack 채널 알림, GitHub 공용 조회, iOS 조회 앱을 내부에서 비교하고 있습니다. 팀장님이 그중 하나를 고르셨다고 들었는데 "
                 "저는 아직 어떤 건지 전달받지 못했습니다. 일단 고르신 건으로 견적을 준비해 주시겠어요?",
         items=[item("slack", "Slack 채널 알림", quote="Slack 채널 알림"),
                item("github", "GitHub 저장소 팀 공용 조회", quote="GitHub 공용 조회"),
                item("ios", "iOS 조회 앱", quote="iOS 조회 앱")],
         steps=["assess"]),
    dict(id="SUP-11", group="모호함과 부분 보류", title="보류된 항목을 빼고 확정된 항목만 견적에 연결",
         message="Slack 채널 알림과 iOS 조회 앱, 그리고 변경 요청 목록 엑셀 내려받기까지 견적 부탁드립니다. 메일 열람 오류는 지난번에 접수한 건이라 견적과는 무관합니다. "
                 "엑셀은 원래 계약에 있던 건지 헷갈려서, 그것만 확인되기 전까지는 빼고 진행해 주세요.",
         items=[item("slack", "Slack 채널 알림", quote="Slack 채널 알림"),
                item("ios", "iOS 조회 앱", quote="iOS 조회 앱"),
                item("excel", "변경 요청 목록 엑셀 내려받기", quote="변경 요청 목록 엑셀 내려받기"),
                item("mail", "요청 메일 열람 오류 수정", "defect", "메일 열람 오류")],
         steps=["assess"], hold=["excel"]),
    dict(id="SUP-12", group="모호함과 부분 보류", title="조건이 붙은 항목과 확정된 항목이 섞인 견적 문의",
         message="iOS 조회 앱은 진행하기로 했으니 견적을 주세요. GitHub 공용 조회는 보안팀 승인이 나야 하는데 다음 주에나 결정됩니다. 승인이 나면 그때 따로 견적을 요청드리겠습니다. "
                 "뒤로가기 동작이 화면마다 다른 문제는 기존 기능이니 고쳐만 주세요.",
         items=[item("ios", "iOS 조회 앱", quote="iOS 조회 앱은 진행하기로 했으니"),
                item("github", "GitHub 저장소 팀 공용 조회(보안팀 승인 대기)", quote="GitHub 공용 조회는 보안팀 승인이 나야 하는데"),
                item("back", "뒤로가기 동작 불일치 수정", "defect", "뒤로가기 동작이 화면마다 다른 문제")],
         steps=["assess"]),
]


class Director:
    """대본 응답. 모델 품질 예측이 아니라 상태를 만드는 데만 쓴다."""
    max_tokens = 12000

    def __init__(self, spec):
        self.spec, self.script = spec, w.E2EScriptedClient([])
        self.impacts = list(spec.get("impacts", []))
        self.keys = {}                                   # item_id → key
        self.scope = {**SCOPE, **spec.get("scope", {})}
        self.step = 0

    def ids(self, keys):
        return sorted(i for i, k in self.keys.items() if k in keys)

    def key_of(self, text):
        return next(i["key"] for i in self.spec["items"] if i["text"] == text)

    def complete_structured(self, **kw):
        tool = kw["tool_name"]
        make = {"submit_items": self.items, "submit_impact": self.impact, "decide_clarification": self.gate,
                "choose_next_action": self.choose}.get(tool)
        if make is None:
            return self.script.complete_structured(**kw)
        value = make(json.loads(kw["user"].split("\n이전", 1)[0]) if tool != "submit_items" and tool != "submit_impact" else kw["user"])
        return LlmResult(parsed=kw["schema"].model_validate(value), usage=Usage(), latency_ms=0, provider="offline",
                         model_id="scripted", retried=False)

    def items(self, _):
        return {"items": [{"item_type": "function", "intent": i["intent"], "text": i["text"], "quotes": [i["quote"]], "inferred": False,
                           "change_kind": i["kind"] if i["intent"] == "change_request" else None} for i in self.spec["items"]],
                "questions": []}

    def impact(self, user):
        targets = json.loads(user.split("\n", 1)[0])["targets"]
        plan = self.impacts.pop(0) if self.impacts else {}
        number = {self.key_of(t["text"]): t["number"] for t in targets}
        out = {"estimates": [lines(n, f"{t['text']} 구현") for t in targets for n in [t["number"]]]}
        out["needs"] = [{"kind": "more_evidence", "item_numbers": [number[k]], "topic": topic}
                        for k, topic in plan.get("evidence", {}).items()]
        out["information_needs"] = [{"information_type": "business_intent", "affected_outputs": ["effort", "pricing"],
                                     "answer_owner": "client", "retrievability": "none",
                                     **{k: v for k, v in need.items() if k != "item"}, "item_numbers": [number[need["item"]]]}
                                    for need in plan.get("info", [])]
        return out

    def gate(self, payload):
        rows = []
        for g in payload["gaps"]:
            keys = {self.keys.get(i) for i in g["item_ids"]}
            script = self.spec.get("gate_script")
            topic = script.get(g.get("slot")) if script is not None else \
                next((t for k, t in self.spec.get("ask", {}).items() if k in keys), None)
            row = {"gap_id": g["gap_id"], "gap_type": "business_intent", "answer_owner": "client", "answerability": "high",
                   "materiality": "high", "decision_impact": "high", "reason": "상태 재현용 고정 판정"}
            if topic:
                row.update(action="ASK", block_level=self.spec.get("ask_level", "item"), information_need=topic,
                           affected_outputs=["scope", "effort", "pricing"] if g.get("stage") != "agent3" else ["effort", "pricing"])
            elif keys & set(self.spec.get("hold", [])):
                row.update(action="DEFER", block_level="item", gap_type="contract_evidence", answer_owner="agent", answerability="low")
            else:
                row.update(action="ASSUME", block_level="none", assumption="기본 조건으로 잠정 산정", assumption_feasible=True)
            rows.append(row)
        return {"decisions": rows}

    def choose(self, payload):
        step = self.spec["steps"][self.step]
        if step == ESTIMATE and "link_quote" in payload["allowed_actions"]:
            return {"action": "link_quote", "args": {"quote_item_id": payload["unlinked_quote_item_ids"][0],
                    "item_ids": payload["estimate_impact_item_ids"] if "estimate_impact_item_ids" in payload else
                    [i["item_id"] for i in payload["state"]["items"] if i["intent"] == "change_request"]}, "reason": "상태 재현"}
        self.step += 1
        if step in ("assess", "recheck"):
            args = {"item_ids": payload["assess_scope_item_ids"]}
            if step == "recheck":
                args["focus"] = "변경합의서의 승인 범위와 GitHub 제외 조항 확인"
            return {"action": "assess_scope", "args": args, "reason": "상태 재현"}
        if step == "draft":
            return {"action": "draft_documents", "args": {"item_ids": payload["draft_documents_item_ids"], "kind": "scope_response"},
                    "reason": "상태 재현"}
        if step == ESTIMATE:
            return {"action": "estimate_impact", "args": {"item_ids": payload["estimate_impact_item_ids"]}, "reason": "상태 재현"}
        return {"action": "link_quote", "args": {"quote_item_id": payload["unlinked_quote_item_ids"][0],
                                                 "item_ids": self.ids(step[1])}, "reason": "상태 재현"}


def _evidence(deps, code):
    row = next(s for s in deps.sections if s["doc_type"] == "functional_spec" and s["text"].strip().startswith(f"| {code} |")
               or f"| {code} |" in s["text"] and s["doc_type"] == "functional_spec")
    return Evidence(doc_id=row["doc_id"], doc_version=row["doc_version"], section_id=row["section_id"], page=row.get("page"),
                    line_start=row.get("line_start"), line_end=row.get("line_end"), locator=row.get("locator"),
                    extraction_version=row.get("extraction_version") or "pdftotext-layout-v1", quote=row["text"].strip())


def _clean(value):
    if isinstance(value, dict):
        return {k: VOLATILE[k] if k in VOLATILE and v is not None else _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def environment(spec):
    """기존 사례(case)는 입력을 그대로 쓰고, 새 문장(message)은 계약·단가표만 빌린다."""
    if "case" in spec:
        from .runner import load
        env = deepcopy(next(e for e, _ in load() if e["case_id"] == spec["case"]))
        return dict(env, case_id=spec["id"])
    env = deepcopy(w.load_e2e_inputs(case_ids=[BASE])[0])
    a1 = dict(env["agent1_input"], message_text=spec["message"], subject=spec.get("subject", "변경 요청 검토"), thread_context=[], answers=[],
              context=dict(env["agent1_input"]["context"], case_id=spec["id"]))
    if spec.get("channel") == "email":
        a1.update(channel="email", channel_src="GMAIL", sender_role="client")
    a1 = Agent1Input.model_validate(a1).model_dump(mode="json")
    env.update(case_id=spec["id"], agent1_input=a1, input_hash=digest(a1))
    return env


class Isolation:
    """한 역할만 평가할 때 앞 단계를 대본으로 고정하고, 그 역할이 끝나는 순간 멈춘다.

    role=None이면 목표 결정의 입력만 붙잡는다(상태 파일 생성용).
    """

    def __init__(self, spec, role=None, activity=None):
        self.spec, self.role = spec, role
        self.env, self.director = environment(spec), Director(spec)
        if activity is not None:                         # Agent 3에 줄 진행 자료. 비우면 기존 고정 자료를 쓴다
            self.env["dependencies"] = replace(self.env["dependencies"], work_activity=activity)
        self.result, self.arguments, self.history = {}, None, []

    @contextmanager
    def patches(self):
        from app.agents.agent3.orchestration import Agent3Orchestration
        from app.orchestration import clarification_gate
        spec, role, director, deps = self.spec, self.role, self.director, self.env["dependencies"]
        answers = dict(spec.get("answers", {}))
        original_step, original_choose = run_supervisor.RunSupervisorRuntime.step, run_supervisor.choose_action
        original_estimate, original_gate = Agent3Orchestration.estimate_impact, clarification_gate.reconcile_gated

        def assess(agent, target, inp, *a, **k):
            key = director.key_of(target.text)
            director.keys[target.item_id] = key
            label, code, why = director.scope[key]
            asked = Question(question_id=f"draft-{key}", case_id=spec["id"], stage="agent2", item_ids=[target.item_id],
                             field=f"{key}_agreement", text=f"{spec['ask'][key]}은 무엇인가요?", reason=why, target="pm", blocking=True) \
                if label == "unclear" and key in spec.get("ask", {}) and not inp.answers else None
            return Assessment(item_id=target.item_id, label=label, evidence=[_evidence(deps, code)] if code else [], rationale=why,
                              evidence_level="strong" if code else "none", missing_info=[] if code else ["관련 계약 조항"]), asked, []

        def choose(llm, **kw):
            if role == "agent1" or role == "agent2" and director.step:
                raise Reached
            if role in (None, "supervisor") and director.step >= len(spec["steps"]) and not answers:
                self.arguments = frozen(kw)
                if role:
                    saved = {x["id"]: x for x in load_states()}[spec["id"]]
                    if saved["arguments"] != self.arguments:
                        raise RuntimeError(f"{spec['id']}: 저장된 상태와 다르다. 운영 코드가 바뀌었으면 상태와 정답을 다시 검토해야 한다")
                    try:
                        self.result = {"decision": original_choose(llm, **kw).model_dump(mode="json")}
                    except decision.InvalidDecision as exc:
                        self.result = {"decision": None, "rejected": str(exc)}
                raise Reached
            self.history.append(sorted(kw["allowed_actions"]))
            return original_choose(director, **kw)       # 목표 이전 결정은 언제나 대본이 고른다

        def step(runtime, run_id, **kw):
            """운영에서 PM이 답하고 재분석을 누르는 순서를 그대로 따른다."""
            result = original_step(runtime, run_id, **kw)
            if not answers or not result["status"].startswith("waiting"):
                return result
            state = runtime.state
            clock, state._clock = state._clock, lambda: datetime.fromisoformat(FIXED_TIME)
            for question in [q for q in result["run"].coordination.questions if q.status == "open"]:
                key = "quote" if question.field == "quote_target" else next((director.keys.get(i) for i in question.item_ids), None)
                if key in answers:
                    state.answer_question(AnswerQuestion(run_id=run_id, operation_id=f"{spec['id']}-{key}", answered_by="pm-1",
                        expected_state_revision=state.get_state(run_id).state_revision, question_id=question.question_id, answer=answers.pop(key)))
            state._clock = clock
            run = state.get_coordinated_run(run_id)
            if run.coordination.hold_reason or run.state.status != "RUNNING":
                state.resume_run(ResumeRun(run_id=run_id, operation_id=f"{spec['id']}-resume", resumed_by="pm-1",
                                           expected_state_revision=run.state.state_revision))
            return {"status": "ready", "action": None, "run": state.get_coordinated_run(run_id)}

        def estimate(tools, current, *a, **k):
            view = original_estimate(tools, current, *a, **k)
            if role == "agent3":
                self.result = _clean({"impact": view["impact"], "needs": view["needs"],
                                      "targets": [{"number": n, "item_id": i.item_id, "text": i.text}
                                                  for n, i in enumerate(current.targets(), 1)]})
                raise Reached
            return view

        def gated(clarifier, coord, gaps, **kw):
            target = any(g.stage == "agent3" for g in gaps)
            if role == "agent1" and gaps or role == "agent2" and director.step:
                raise Reached
            real = clarifier.gate_llm, clarifier.writer_llm
            if role == "gate" and not target or role == "writer":
                clarifier.gate_llm = director
            if role == "writer" and not target:
                clarifier.writer_llm = director
            try:
                value = original_gate(clarifier, coord, gaps, **kw)
            finally:
                clarifier.gate_llm, clarifier.writer_llm = real
            if role in ("gate", "writer") and target:
                self.result = _clean({"gaps": [g.model_dump(mode="json") for g in gaps], "decisions": clarifier.last_decisions,
                                      "questions": [q.model_dump(mode="json") for q in coord.questions]})
                raise Reached
            return value

        targets = [(run_supervisor, "choose_action", choose), (run_supervisor.RunSupervisorRuntime, "step", step),
                   (Agent3Orchestration, "estimate_impact", estimate), (clarification_gate, "reconcile_gated", gated),
                   (settings, "event_log_sink", "none")]
        if role != "agent2":
            targets.append((tool_agent.ToolAgent2, "_assess", assess))
        with fixed_ids(), ExitStack() as stack:
            for target, name, value in targets:
                stack.enter_context(patch.object(target, name, value))
            yield

    def clients(self, real=None):
        out = dict.fromkeys(w.E2E_CANDIDATES, self.director)
        return {**out, self.role: real} if real is not None else out


@contextmanager
def fixed_ids():
    """임의 번호를 순번으로 바꿔 모든 모델이 완전히 같은 입력을 받게 한다. 비용 장부의 호출 번호는 건드리지 않는다."""
    lock, count, original = threading.Lock(), iter(range(1, 1 << 30)), uuid.uuid4

    def next_id():
        with lock:
            return uuid.UUID(int=next(count) * 0x9E3779B97F4A7C15F39CC0605CEDC835 % (1 << 128))
    from app.agents.agent3 import agent, workflow        # noqa: F401  늦게 불리는 모듈도 미리 올려 함께 바꾼다
    from app.orchestration import coordinated_execution, fake_run_coordination, ids  # noqa: F401
    modules = [m for n, m in list(sys.modules.items()) if n.startswith("app.")]
    with ExitStack() as stack:
        for module in modules:
            if getattr(module, "uuid4", None) is original:
                stack.enter_context(patch.object(module, "uuid4", next_id))
            if getattr(module, "uuid", None) is uuid:
                stack.enter_context(patch.object(module, "uuid", SimpleNamespace(**{**vars(uuid), "uuid4": next_id})))
        yield


def frozen(kw):
    return {k: sorted(v) if k in SETS and v is not None else _clean(deepcopy(v)) for k, v in kw.items()}


def build(spec):
    """목표 결정 시점의 choose_action 인자를 돌려준다."""
    iso = Isolation(spec)
    with iso.patches():
        try:
            result = w.run_candidate_e2e(iso.env, iso.clients())
            raise RuntimeError(f"{spec['id']}: 목표 결정 전에 {result['terminal']}로 끝남 {result['coordination']['hold_reason']}")
        except Reached:
            pass
    items = iso.arguments["state_summary"]["items"]
    return {"id": spec["id"], "group": spec["group"], "title": spec["title"], "message": spec["message"],
            "previous_decisions": len(iso.history), "arguments": iso.arguments,
            "item_text": {i["item_id"]: i["text"] for i in items}}


def arguments(state):
    return {k: set(v) if k in SETS and v is not None else deepcopy(v) for k, v in state["arguments"].items()}


class _Fixed:
    def __init__(self, value):
        self.value = value

    def complete_structured(self, **kw):
        return LlmResult(parsed=kw["schema"].model_validate(self.value), usage=Usage(), latency_ms=0, provider="offline",
                         model_id="fixed", retried=False)


def subsets(values, *, empty=False):
    values = sorted(values)
    return [list(c) for n in range(0 if empty else 1, len(values) + 1) for c in combinations(values, n)]


def valid_choices(state):
    """운영 choose_action에 후보를 하나씩 넣어 실제로 통과하는 선택을 센다. 재조사 관점(focus)의 문장 차이는 세지 않는다."""
    args = arguments(state)
    items, found = args["item_ids"], []
    candidates = [("hold", {})] + [("analyze_request", {"mode": "resplit"})]
    candidates += [("assess_scope", {"item_ids": s, "focus": f}) for s in subsets(items) for f in (None, "계약 조항 확인")]
    candidates += [("link_quote", {"quote_item_id": q, "item_ids": s}) for q in args.get("unlinked_quote_ids") or ()
                   for s in subsets(items, empty=True)]
    candidates += [("estimate_impact", {"item_ids": s}) for s in subsets(items)]
    candidates += [("draft_documents", {"item_ids": sorted(items), "kind": k})
                   for k in ("negotiation_email", "change_agreement", "scope_response")]
    with patch.object(settings, "clarification_policy_v2_enabled", True):
        for action, value in candidates:
            try:
                decision.choose_action(_Fixed({"action": action, "args": value, "reason": "후보 확인"}), **args)
            except decision.InvalidDecision:
                continue
            row = {"action": action, "item_ids": value.get("item_ids", []), "quote_item_id": value.get("quote_item_id"),
                   "kind": value.get("kind")}
            if row not in found:
                found.append(row)
    return found


def load_states():
    return json.loads(FILE.read_text())


def build_all():
    require_calculator()
    with tempfile.TemporaryDirectory() as tmp:
        configure_calc_cache(Path(tmp) / "calc.json")
        return [build(s) for s in STATES]


if __name__ == "__main__":
    FILE.write_text(json.dumps(build_all(), ensure_ascii=False, indent=1))

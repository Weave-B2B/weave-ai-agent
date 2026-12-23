"""문서 검토 에이전트 (#91): LLM이 매 턴 다음 행동을 고르고, 코드가 울타리와 빠짐없음을 지킨다.

    관찰(문서 항목 지도·버전 차이·지금까지의 도구 결과·남은 항목) → LLM 행동 선택 → 코드가 도구 실행 → 반복
    finish를 고르면 남은 항목이 없을 때만 끝난다. 단계 한도에 닿으면 본 것만으로 마무리하고 남은 항목은 "미확인".

LLM이 정하는 것: 무엇을 무엇과 비교할지, 같은 항목인지, 어긋나는지, 의미·확신도.
코드가 강제하는 것: 주어진 문서·항목만 열람, 항목 키 검증, 모든 항목 확인(빠짐없음), 추출 실패 문서 미확인 표시,
같은 문서 버전은 규칙 도구(version_diff)를 먼저 돌려 관찰에 싣기, 단계 상한.
도구 7개: open_document(관찰에 포함) · find_same_items · read_items · version_diff(관찰에 포함) · compare_values ·
prior_judgments · record_finding/mark_checked(기록).
"""
from __future__ import annotations

import json
from collections import defaultdict
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.agents.base import AgentFailure
from app.agents.doc_review.prompts import AGENT_SYSTEM, FINAL_SYSTEM, MULTI_ACTION_NOTE, PROMPT_VERSION, READ_CAP_NOTE
from app.core.config import settings
from app.tools.doc_review import (compare_values, find_same_items, item_key, open_document, prior_judgment_refs, read_items,
                                  version_diff)

AGENT_VERSION = "doc-review-agent-0.1.0"
FindingType = Literal["CHANGE", "SCOPE_MISMATCH", "MISSING", "VALUE_MISMATCH", "EFFECT_APPROVAL", "PRIOR_JUDGMENT_IMPACT"]
Action = Literal["find_same_items", "read_items", "compare_values", "prior_judgments", "record_finding", "mark_checked", "finish"]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FindingDraft(_Out):
    type: FindingType
    items: list[str] = Field(description="근거 항목 키 (문서ID@v버전#항목ID). 관련 문서마다 하나 이상")
    title: str = Field(description="한 줄 제목")
    explanation: str = Field(description="무엇이 어떻게 어긋나거나 바뀌었는지, 업무 의미 1~3문장")
    confidence: Literal["high", "medium", "low"]
    change: Optional[Literal["added", "removed", "modified", "reverted"]] = Field(None, description="CHANGE일 때 변경 종류")


class Step(_Out):
    """LLM이 고르는 다음 행동 하나. action에 맞는 인자만 채운다."""
    thought: str = Field(description="이 행동을 고른 이유 한두 문장")
    action: Action
    query: Optional[str] = Field(None, description="find_same_items: 찾을 내용(조항 코드·핵심 단어)")
    keys: list[str] = Field([], description="read_items·mark_checked: 항목 키 목록")
    before_key: Optional[str] = Field(None, description="compare_values: 비교할 앞 항목 키")
    after_key: Optional[str] = Field(None, description="compare_values: 비교할 뒤 항목 키")
    document_id: Optional[str] = Field(None, description="prior_judgments: 문서 ID")
    codes: list[str] = Field([], description="prior_judgments: 조항 코드")
    finding: Optional[FindingDraft] = Field(None, description="record_finding: 기록할 후보")


class ActionCall(_Out):
    """여러 행동 모드(#148)의 행동 하나. action에 맞는 인자만 채운다."""
    action: Action
    query: Optional[str] = Field(None, description="find_same_items: 찾을 내용(조항 코드·핵심 단어)")
    keys: list[str] = Field([], description="read_items·mark_checked: 항목 키 목록")
    before_key: Optional[str] = Field(None, description="compare_values: 비교할 앞 항목 키")
    after_key: Optional[str] = Field(None, description="compare_values: 비교할 뒤 항목 키")
    document_id: Optional[str] = Field(None, description="prior_judgments: 문서 ID")
    codes: list[str] = Field([], description="prior_judgments: 조항 코드")
    finding: Optional[FindingDraft] = Field(None, description="record_finding: 기록할 후보")


class MultiStep(_Out):
    """LLM이 고르는 다음 행동 목록 (#148). 위에서부터 차례로 실행한다."""
    thought: str = Field(description="이 행동들을 고른 이유 한두 문장")
    actions: list[ActionCall] = Field(description="차례로 실행할 행동. finish는 마지막에만")


class FinalFindings(_Out):
    findings: list[FindingDraft] = []


class DocReviewInput(BaseModel):
    """documents: 항목 지도 [{document_id, document_type, version_no, extraction_status, items:[{item_id, code, heading, text, page}]}]."""
    as_of: Optional[str] = None
    documents: list[dict]
    prior_judgments: list[dict] = []


class Finding(BaseModel):
    type: str
    docs: list[str]
    codes: list[str]
    items: list[str]
    title: str
    explanation: str
    confidence: str
    change: Optional[str] = None
    source: Literal["agent", "system"] = "agent"


class DocReviewResult(BaseModel):
    agent_version: str = AGENT_VERSION
    findings: list[Finding]
    unchecked: list[dict]
    coverage: dict
    version_diffs: list[dict] = []
    trace: list[dict] = []
    usage: dict = {}


class DocReviewAgent:
    max_steps = 40                       # 비용·지연 울타리 (항목이 많으면 mark_checked로 묶어 표시)
    max_pushbacks = 2                    # finish 거절(남은 항목 알림) 횟수
    max_actions = 6                      # 여러 행동 모드에서 한 단계에 실행하는 행동 수 상한 (#148)
    engine = "classic"                   # 실행 엔진 이름 (#249: langgraph 엔진과 결과 비교용)

    @property
    def multi_action(self) -> bool:
        return bool(settings.doc_review_multi_action)

    @property
    def read_cap(self) -> int:
        return max(1, settings.doc_review_read_cap)

    def _system(self) -> str:
        """행동 지침 + 켜진 비용 실험 설정의 안내(#148). 실행 내내 같아 캐시 앞부분이 유지된다."""
        notes = []
        if self.multi_action and MULTI_ACTION_NOTE:
            notes.append(MULTI_ACTION_NOTE.replace("{n}", str(self.max_actions)))
        if self.read_cap != 6 and READ_CAP_NOTE:
            notes.append(READ_CAP_NOTE.replace("{n}", str(self.read_cap)))
        return AGENT_SYSTEM + ("\n" + "\n".join(notes) if notes else "")

    def __init__(self, llm):
        self.llm = llm
        self._linked: dict[str, set[str]] = {}
        self._read: dict[str, dict] = {}         # 이번 실행에서 읽은 원문 — 관찰의 <read_items>에 한 번만 싣는다

    # ---- 실행 ----
    def run(self, inp: DocReviewInput) -> DocReviewResult:
        """기본 엔진: 준비 → (행동 선택 → 도구 실행) 반복 → 마무리. LangGraph 엔진(#249)도 같은 단계를 노드로 쓴다."""
        ctx = self._prepare(inp)
        while not ctx["finished"] and ctx["step"] < self.max_steps:
            self._act(ctx, *self._decide(ctx))
        if not ctx["finished"]:
            self._final_extract(ctx)
        return self._finalize(ctx)

    def _prepare(self, inp: DocReviewInput) -> dict:
        """규칙 비교·묶음·관찰 개요를 만들고 실행 상태를 돌려준다."""
        self._read = {}
        docs = inp.documents
        ready = [d for d in docs if d.get("extraction_status", "READY") != "FAILED" and d.get("items")]
        failed = [d for d in docs if d not in ready]
        all_keys = {item_key(d, i): (d, i) for d in ready for i in d["items"]}
        checked: set[str] = set()
        usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "models": set()}

        diffs = self._version_diffs(ready)
        # 같은 문서 버전들의 같은 항목은 한 묶음 — 하나를 확인·기록하면 다른 버전도 확인한 것으로 본다
        linked: dict[str, set[str]] = {}
        # 규칙이 추가·삭제로 본 조항: '확인함'만으로 닫지 않고 후보로 기록해야 한다 (기록이 없으면 끝날 때 시스템이 남긴다)
        self._must_record: dict[str, tuple[dict, dict]] = {}
        for diff, versions in diffs:
            by_version = {d.get("version_no"): d for d in versions}
            for track in diff["items"]:
                # 묶음은 규칙이 같은 항목으로 이어 붙인 버전별 항목만 — 번호로 묶으면 번호가 밀리거나 다시 쓰인 다른 조항까지 섞인다
                group = set()
                for m in track.get("members", []):
                    d = by_version.get(m["version_no"])
                    item = next((i for i in d["items"] if i["item_id"] == m["item_id"]), None) if d else None
                    if item is not None:
                        group.add(item_key(d, item))
                for k in group:
                    linked[k] = group
                # 규칙이 "변경 없음"으로 본 항목은 의미 판단 대상이 아니다
                if track["summary"]["change"] == "same":
                    checked.update(group)
                if track["summary"]["change"] in ("added", "removed") and track.get("code"):
                    for k in group:
                        self._must_record[k] = (diff, track)
        self._linked = linked
        # 같은 번호 재사용(code_reused) 항목: 에이전트가 수정 하나로 기록해도 삭제·추가로 나눈다 (정책 5)
        self._reused: dict[str, tuple[str, str]] = {}
        for diff, versions in diffs:
            reused = [t for t in diff["items"] if t["summary"].get("code_reused")]
            old = next((t for t in reused if t["summary"]["change"] == "removed"), None)
            new = next((t for t in reused if t["summary"]["change"] == "added"), None)
            if old and new:
                first, last = versions[0], versions[-1]
                ko = next((item_key(first, i) for i in first["items"] if i["item_id"] in {m["item_id"] for m in old.get("members", [])}), None)
                kn = next((item_key(last, i) for i in last["items"] if i["item_id"] in {m["item_id"] for m in new.get("members", [])}), None)
                if ko and kn:
                    self._reused[ko] = self._reused[kn] = (ko, kn)
        return {"inp": inp, "ready": ready, "failed": failed, "all_keys": all_keys, "checked": checked,
                "findings": [], "history": [], "usage": usage, "diffs": diffs,
                "overview": self._overview(inp, ready, failed, [d for d, _ in diffs]),
                "system": self._system(), "pushbacks": 0, "step": 0, "finished": False}

    def _remaining(self, ctx: dict) -> list[str]:
        return [k for k in ctx["all_keys"] if k not in ctx["checked"]]

    def _decide(self, ctx: dict) -> tuple[str, list]:
        """LLM이 다음 행동(들)을 고른다."""
        obs = self._observe(ctx["overview"], ctx["history"], ctx["findings"], self._remaining(ctx), self.max_steps - ctx["step"])
        ctx["step"] += 1
        if self.multi_action:
            multi = self._ask(ctx["system"], obs, MultiStep, "choose_next_actions", ctx["usage"])
            return multi.thought, multi.actions[:self.max_actions] or [ActionCall(action="finish")]
        step = self._ask(ctx["system"], obs, Step, "choose_next_action", ctx["usage"])
        return step.thought, [step]

    def _act(self, ctx: dict, thought: str, calls: list) -> bool:
        """고른 행동을 코드가 실행한다. finish는 남은 항목이 없을 때만(또는 되돌린 횟수를 다 쓴 뒤) 받아들인다."""
        history = ctx["history"]
        for i, call in enumerate(calls):
            if call.action == "finish":
                remaining = self._remaining(ctx)
                if remaining and ctx["pushbacks"] < self.max_pushbacks:
                    ctx["pushbacks"] += 1
                    history.append({"action": "finish", "result": {"rejected": "아직 확인하지 않은 항목이 있다", "remaining": remaining[:40]}})
                    break
                history.append({"action": "finish"})
                ctx["finished"] = True
                break
            result = self._run_tool(call, ctx["inp"], ctx["ready"], ctx["all_keys"], ctx["checked"], ctx["findings"])
            history.append({**({"thought": thought} if i == 0 else {}), "action": call.action,
                            "args": call.model_dump(exclude={"thought", "action", "finding"}, exclude_defaults=True),
                            "result": result})
        return ctx["finished"]

    def _final_extract(self, ctx: dict) -> None:
        """단계 한도에 닿았을 때: 본 것만으로 후보를 한 번에 제출받는다."""
        extra = self._ask(FINAL_SYSTEM, self._observe(ctx["overview"], ctx["history"], ctx["findings"], self._remaining(ctx), 0),
                          FinalFindings, "submit_findings", ctx["usage"])
        for draft in extra.findings:
            self._record(draft, ctx["all_keys"], ctx["checked"], ctx["findings"])

    def _finalize(self, ctx: dict) -> DocReviewResult:
        all_keys, checked, findings, failed, usage = ctx["all_keys"], ctx["checked"], ctx["findings"], ctx["failed"], ctx["usage"]
        self._record_missed_changes(all_keys, checked, findings)
        unchecked = [{"document_id": d["document_id"], "version_no": d.get("version_no"), "reason": "추출 실패 또는 항목 없음"} for d in failed]
        unchecked += [{"key": k, "document_id": all_keys[k][0]["document_id"], "code": all_keys[k][1].get("code"), "reason": "검토 단계 안에 확인하지 못함"}
                      for k in all_keys if k not in checked]
        for d in failed:
            findings.append(Finding(type="UNCHECKED", docs=[d["document_id"]], codes=[], items=[], title=f"{d['document_id']} 미확인",
                                    explanation="문서 내용을 추출하지 못해 검토하지 못했습니다. 이 문서에 대해서는 '문제 없음'이 아닙니다.",
                                    confidence="high", source="system"))
        usage["models"] = sorted(usage["models"])
        usage["prompt_version"] = PROMPT_VERSION          # 어떤 프롬프트로 돌렸는지 결과에 남긴다 (#146)
        usage["settings"] = {"multi_action": self.multi_action, "read_cap": self.read_cap}
        usage["engine"] = self.engine
        return DocReviewResult(findings=findings, unchecked=unchecked,
                               coverage={"items": len(all_keys), "checked": len(checked & set(all_keys)), "failed_documents": len(failed)},
                               version_diffs=[d for d, _ in ctx["diffs"]], trace=ctx["history"], usage=usage)

    # ---- 관찰 ----
    @staticmethod
    def _version_diffs(ready: list[dict]) -> list[tuple[dict, list[dict]]]:
        groups: dict[str, list[dict]] = defaultdict(list)
        for d in ready:
            groups[d["document_id"]].append(d)
        return [(version_diff(vs[:5]), vs[:5]) for vs in groups.values() if len(vs) > 1]

    @staticmethod
    def _overview(inp: DocReviewInput, ready: list[dict], failed: list[dict], diffs: list[dict]) -> str:
        docs = []
        for d in ready:
            opened = open_document(d)
            docs.append({"document_id": d["document_id"], "type": d.get("document_type"), "version_no": d.get("version_no"),
                         "items": [{"key": item_key(d, i), "code": i.get("code"), "title": o["title"]}
                                   for i, o in zip(d["items"], opened["items"])]})
        brief_diffs = [{"document_id": x["document_id"], "versions": x["versions"],
                        "changes": [{"code": i["code"], "codes": i["codes"], "title": i["title"], **i["summary"],
                                     "history": [{k: v for k, v in h.items() if k in ("from", "to", "status", "value_changes", "scope_words_changed", "diff", "code_change")}
                                                 for h in i["history"]]}
                                    for i in x["items"] if i["summary"]["change"] != "same"]} for x in diffs]
        parts = [f"<as_of>{inp.as_of or '미지정'}</as_of>", "{documents}"]
        if brief_diffs:
            parts.append("<version_diff>\n" + json.dumps(brief_diffs, ensure_ascii=False) + "\n</version_diff>")
        if failed:
            parts.append("<failed_documents>" + ", ".join(d["document_id"] for d in failed) + " — 추출 실패. 시스템이 미확인으로 표시한다</failed_documents>")
        if inp.prior_judgments:
            parts.append(f"<prior_judgments_available>기존 AI 판단 {len(inp.prior_judgments)}건 — prior_judgments 도구로 문서·코드별 조회</prior_judgments_available>")
        return "\n".join(parts), docs

    @staticmethod
    def _documents(docs: list[dict], remaining: set[str]) -> str:
        """비용 울타리: 남은 항목은 키·코드·제목, 확인한 항목은 키만 보여 준다."""
        out = []
        for d in docs:
            out.append({"document_id": d["document_id"], "type": d["type"], "version_no": d["version_no"],
                        "remaining": [i for i in d["items"] if i["key"] in remaining],
                        "checked_keys": [i["key"] for i in d["items"] if i["key"] not in remaining]})
        return "<documents>\n" + json.dumps(out, ensure_ascii=False) + "\n</documents>"

    def _observe(self, overview: tuple, history: list[dict], findings: list[Finding], remaining: list[str], steps_left: int) -> str:
        text, docs = overview
        overview = text.replace("{documents}", self._documents(docs, set(remaining)), 1)
        # 비용 울타리: 행동 기록은 최근 10개(읽은 원문은 기록이 아니라 <read_items>에 따로 있어 잊지 않는다)
        recent = history[-10:]
        read = [{"key": k, **v} for k, v in self._read.items()]
        read_block = "<read_items>\n" + json.dumps(read, ensure_ascii=False) + "\n</read_items>"
        return "\n".join([overview, read_block,
                          "<findings>\n" + json.dumps([f.model_dump(include={"type", "items", "title"}) for f in findings], ensure_ascii=False) + "\n</findings>",
                          "<history>\n" + json.dumps(recent, ensure_ascii=False)[:24000] + "\n</history>",
                          f"<remaining count=\"{len(remaining)}\">" + json.dumps(remaining[:60], ensure_ascii=False) + "</remaining>",
                          f"<steps_left>{steps_left}</steps_left>"])

    # ---- 도구 ----
    def _run_tool(self, step: Step | ActionCall, inp: DocReviewInput, ready: list[dict], all_keys: dict, checked: set, findings: list) -> dict:
        if step.action == "find_same_items":
            if not step.query:
                return {"error": "query 필요"}
            return {"results": find_same_items(step.query, ready)}
        if step.action == "read_items":
            if not step.keys:
                return {"error": "keys 필요"}
            cap = self.read_cap
            new = [k for k in step.keys[:cap] if k not in self._read]
            got = read_items(new, ready) if new else []
            for r in got:
                if "error" not in r:
                    self._read[r["key"]] = {k: r[k] for k in ("code", "heading", "page", "text")}
            # 원문은 <read_items>에 한 번만 싣고, 기록에는 키만 남긴다
            return {"read": [r["key"] for r in got if "error" not in r],
                    **({"already_read": [k for k in step.keys[:cap] if k not in new]} if len(new) < len(step.keys[:cap]) else {}),
                    **({"skipped": step.keys[cap:], "note": f"한 번에 최대 {cap}개까지 읽는다"} if len(step.keys) > cap else {}),
                    **({"errors": [r for r in got if "error" in r]} if any("error" in r for r in got) else {})}
        if step.action == "compare_values":
            if step.before_key not in all_keys or step.after_key not in all_keys:
                return {"error": "before_key·after_key는 문서 항목 키여야 함"}
            return {"changes": compare_values(all_keys[step.before_key][1]["text"], all_keys[step.after_key][1]["text"])}
        if step.action == "prior_judgments":
            if not step.document_id:
                return {"error": "document_id 필요"}
            return {"judgments": prior_judgment_refs(inp.prior_judgments, step.document_id, step.codes)}
        if step.action == "mark_checked":
            bad = [k for k in step.keys if k not in all_keys]
            held = [k for k in step.keys if k in self._must_record and not self._recorded(k, findings)]
            for k in step.keys:
                if k in all_keys and k not in held:
                    checked.update(self._linked.get(k, {k}))
            return {"checked": len(step.keys) - len(bad) - len(held), **({"unknown_keys": bad} if bad else {}),
                    **({"must_record": held, "note": "규칙이 새로 생기거나 없어진 조항으로 본 항목이다. 효력·서명 조항이라도 "
                        "CHANGE(change=added/removed)로 record_finding 해야 닫힌다"} if held else {})}
        if step.action == "record_finding":
            if step.finding is None:
                return {"error": "finding 필요"}
            return self._record(step.finding, all_keys, checked, findings)
        return {"error": f"알 수 없는 행동 {step.action}"}

    @staticmethod
    def _recorded(key: str, findings: list) -> bool:
        return any(key in f.items for f in findings)

    def _record_missed_changes(self, all_keys: dict, checked: set, findings: list) -> None:
        """규칙이 추가·삭제로 본 조항을 에이전트가 기록하지 않았으면 시스템 후보로 남긴다 (빠짐없음 울타리)."""
        done: set[str] = set()
        for key, (diff, track) in self._must_record.items():
            if key in done or key not in all_keys:
                continue
            group = self._linked.get(key, {key})
            done |= group
            if any(self._recorded(k, findings) for k in group):
                continue
            change = track["summary"]["change"]
            doc = all_keys[key][0]
            findings.append(Finding(type="CHANGE", docs=[doc["document_id"]], codes=[track["code"]], items=sorted(k for k in group if k in all_keys),
                                    title=f"{track['title']} {'추가' if change == 'added' else '삭제'}",
                                    explanation=f"규칙 비교에서 {track['code']} 조항이 {'새로 생겼' if change == 'added' else '없어졌'}습니다. "
                                                "에이전트가 따로 판단을 남기지 않아 시스템이 후보로 기록했습니다. 내용을 확인해 주세요.",
                                    confidence="medium", change=change, source="system"))
            checked.update(group)

    def _record(self, draft: FindingDraft, all_keys: dict, checked: set, findings: list) -> dict:
        pair = next((self._reused[k] for k in draft.items if k in self._reused), None)
        if draft.type == "CHANGE" and pair and draft.change not in ("removed", "added"):
            for key, change in zip(pair, ("removed", "added")):
                self._record(draft.model_copy(update={"items": [key], "change": change}), all_keys, checked, findings)
            return {"recorded": len(findings), "note": "같은 번호 재사용 — 삭제·추가로 나눠 기록함"}
        if draft.type == "CHANGE" and pair and draft.change in ("removed", "added"):
            # 같은 번호 재사용: 삭제는 이전 항목, 추가는 새 항목만 가리킨다 — 둘 다 적으면 삭제·추가 기록이 같은 후보로 겹친다
            own = pair[0] if draft.change == "removed" else pair[1]
            draft = draft.model_copy(update={"items": [k for k in draft.items if k not in pair] + [own]})
        keys = [k for k in draft.items if k in all_keys]
        if not keys:
            return {"error": "items에 문서 항목 키가 하나도 없음 — 지어낸 키는 쓸 수 없다"}
        docs = list(dict.fromkeys(all_keys[k][0]["document_id"] for k in keys))
        codes = list(dict.fromkeys(all_keys[k][1].get("code") or all_keys[k][1]["item_id"] for k in keys))
        # 같은 문서의 버전끼리 차이는 불일치가 아니라 변경이다 (값·범위 불일치·누락은 서로 다른 문서 사이에 쓴다)
        versions = {all_keys[k][0].get("version_no") for k in keys}
        if len(docs) == 1 and len(versions) > 1 and draft.type in ("VALUE_MISMATCH", "SCOPE_MISMATCH", "MISSING"):
            draft = draft.model_copy(update={"type": "CHANGE", "change": draft.change or "modified"})
        dup = next((f for f in findings if f.type == draft.type and f.change == draft.change and set(f.items) == set(keys)), None)
        if dup:
            return {"note": "이미 같은 후보가 있음"}
        findings.append(Finding(type=draft.type, docs=docs, codes=codes, items=keys, title=draft.title, explanation=draft.explanation,
                                confidence=draft.confidence, change=draft.change))
        for k in keys:
            checked.update(self._linked.get(k, {k}))
        return {"recorded": len(findings), "unknown_keys": [k for k in draft.items if k not in all_keys]}

    def _ask(self, system: str, user: str, schema, tool_name: str, usage: dict):
        try:
            r = self.llm.complete_structured(system=system, user=user, schema=schema, tool_name=tool_name)
        except AgentFailure as e:
            raise AgentFailure(e.error.model_copy(update={"stage": "doc_review"})) from None
        usage["calls"] += 1
        u = getattr(r, "usage", None)
        if u is not None:
            usage["input_tokens"] += getattr(u, "input_tokens", 0) or 0
            usage["output_tokens"] += getattr(u, "output_tokens", 0) or 0
            usage["cached_input_tokens"] += getattr(u, "cached_input_tokens", 0) or 0
        usage["models"].add(r.label)
        return r.parsed

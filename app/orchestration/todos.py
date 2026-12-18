"""답장 전까지 남은 할 일(todos) — 저장하지 않고 Run 상태에서 계산한다 (#208).

메일 한 통에 변경·확인문의·일정이 섞여도 답장은 하나다. 항목 intent마다 필요한 산출물을 할 일로 만들고,
완료 여부는 Agent 결과·PM 질문 상태로만 판단한다. 재분석하면 결과가 바뀌므로 다시 계산하면 맞는다.
"""
from typing import Literal

from pydantic import BaseModel, Field

from app.orchestration.run_coordination import REPLY_QUESTION_PREFIX, PMQuestion
from schema.schemas import is_scope_target

TodoKind = Literal["assess_scope", "answer_confirmation", "estimate", "link_quote", "pm_reply",
                   "answer_question", "draft_reply", "attach_quote"]
# 확인 표현·조건부 산정 없이 PM이 회신 내용을 줘야 하는 항목 의도와 할 일 이름
PM_REPLY_INTENTS = {"status_check": "진행 현황 답변", "schedule": "일정 회신", "estimate_only": "가격 문의 답변"}


class Todo(BaseModel):
    todo_id: str
    kind: TodoKind
    title: str
    item_ids: list[str] = Field(default_factory=list)
    owner: Literal["ai", "pm", "client"] = "ai"
    # rechecking: 이전 결과로는 끝났지만 답변 등으로 결과가 오래되어 다시 확인 중 (끝나지 않은 할 일로 센다)
    status: Literal["done", "pending", "blocked", "rechecking"] = "pending"


def _fresh(state, stage):
    agent = state.agents[stage]
    return agent.status == "COMPLETED" and not agent.stale and agent.current_result_id is not None


def reply_label(item) -> str | None:
    """PM이 회신 내용을 줘야 하는 항목의 할 일 이름. 일정·의존 대상 확인문의는 범위 판정(Agent 2) 대상이 아니라 PM이 답한다."""
    if item.intent in PM_REPLY_INTENTS:
        return PM_REPLY_INTENTS[item.intent]
    if item.intent == "confirmation" and not is_scope_target(item):
        return "확인문의 답변"
    return None


def reply_questions(a1, questions) -> list[PMQuestion]:
    """아직 게시하지 않은 PM 회신 질문 (비차단·정책 없음: 답해도 분석이 멈추거나 다시 돌지 않는다)."""
    known = {q.question_id for q in questions}
    new = []
    for item in a1.items if a1 else []:
        label, qid = reply_label(item), f"{REPLY_QUESTION_PREFIX}{item.item_id}"
        if label and qid not in known:
            new.append(PMQuestion(question_id=qid, item_ids=[item.item_id], field="reply", stage="agent3",
                                  text=f"{item.display_no or item.item_id} {label}: {item.text}",
                                  reason="고객 답장에 넣을 회신 내용", target="pm", blocking=False))
    return new


def estimate_target_ids(items, coordination) -> set[str]:
    """견적 산정 대상: 변경 요청, 조건부 확인, 견적문의에 연결된 항목 (supervisor와 같은 규칙)."""
    conditional = set(coordination.conditional_item_ids)
    targets = {i.item_id for i in items if i.intent == "change_request"
               or (i.intent == "confirmation" and (i.conditional_followup or i.item_id in conditional))}
    targets.update(i for linked in coordination.quote_links.values() for i in linked)
    return targets


def build_todos(state, coordination, a1, a2=None, a3=None, *, blocked: set[str] = frozenset(),
                documents: dict | None = None, stale_documents: dict | None = None) -> list[Todo]:
    """Run 상태(state·coordination)와 현재 Agent 결과로 할 일 목록을 만든다. a1이 없으면 빈 목록.

    documents: 회신 사항까지 합친 고객 문서 (reply_draft.compose_documents). 없으면 Agent 3 문서를 쓴다.
    완료 여부는 최신 결과로만 판단한다. 답변 등으로 결과가 오래되어 완료가 풀린 할 일은 rechecking으로 구분한다
    (stale_documents: 오래된 Agent 3 결과로 합친 문서, 없으면 그 결과의 문서).
    """
    if a1 is None:
        return []
    fresh = [a2 if a2 is not None and _fresh(state, "agent2") else None,
             a3 if a3 is not None and _fresh(state, "agent3") else None]
    todos = _build(coordination, a1, *fresh, blocked=blocked, documents=documents)
    if fresh == [a2, a3]:
        return todos
    before = {t.todo_id: t.status for t in _build(coordination, a1, a2, a3, blocked=blocked, documents=stale_documents)}
    return [t.model_copy(update={"status": "rechecking"}) if t.status == "pending" and before.get(t.todo_id) == "done"
            else t for t in todos]


def _build(coordination, a1, a2, a3, *, blocked, documents) -> list[Todo]:
    assessments = {a.item_id: a for a in a2.assessments} if a2 else {}
    estimated = {i for e in a3.estimates if e.status == "draft" for i in e.item_ids} if a3 else set()
    not_estimable = {i for e in a3.estimates if e.status == "not_estimable" for i in e.item_ids} if a3 else set()
    resolved = {q.question_id for q in coordination.questions if q.status == "resolved"}
    targets = estimate_target_ids(a1.items, coordination)
    todos: list[Todo] = []

    def add(kind, title, item_ids, done, owner="ai", todo_id=None):
        status = "blocked" if set(item_ids) & blocked else "done" if done else "pending"
        todos.append(Todo(todo_id=todo_id or f"{kind}:{','.join(item_ids)}", kind=kind, title=title,
                          item_ids=list(item_ids), owner=owner, status=status))

    for item in a1.items:
        no, iid = item.display_no or item.item_id, [item.item_id]
        assessment = assessments.get(item.item_id)
        if item.intent == "confirmation" and is_scope_target(item):
            # 근거가 부족해 답(confirmation_answer)이 없으면 PM이 답해야 한다
            add("answer_confirmation", f"{no} 확인문의 답변", iid,
                done=bool(assessment and assessment.confirmation_answer),
                owner="pm" if assessment and not assessment.confirmation_answer else "ai")
        elif is_scope_target(item):
            add("assess_scope", f"{no} 범위 판정", iid, done=assessment is not None)
        if item.item_id in targets:
            add("estimate", f"{no} 견적 산정", iid, done=item.item_id in estimated,
                owner="pm" if item.item_id in not_estimable else "ai")
        if item.intent == "estimate_request":
            add("link_quote", f"{no} 견적문의 대상 연결", iid, done=item.item_id in coordination.quote_links)
        reply = reply_label(item)
        if reply:
            add("pm_reply", f"{no} {reply}", iid, owner="pm",
                done=f"{REPLY_QUESTION_PREFIX}{item.item_id}" in resolved)

    for q in coordination.questions:
        if q.question_id.startswith(REPLY_QUESTION_PREFIX):
            continue  # pm_reply 할 일로 이미 보인다
        add("answer_question", q.text, q.item_ids, done=q.status == "resolved", owner=q.target,
            todo_id=f"answer_question:{q.question_id}")

    if documents is None:
        documents = a3.documents if a3 else {}
    if targets - blocked:
        add("attach_quote", "견적서 작성·첨부", sorted(targets - blocked), done="agreement" in documents,
            todo_id="attach_quote")
    if todos:
        # 회신 사항에 아직 PM 회신이 없는 항목이 있으면 초안이 완성되지 않았다
        email = documents.get("email") or documents.get("scope_reply")
        email = email if isinstance(email, dict) else (email.model_dump() if email is not None else None)
        add("draft_reply", "답장 초안 작성", [], done=bool(email) and not email.get("reply_missing_item_ids"),
            todo_id="draft_reply")
    return todos


def run_todos(backend, run) -> list[Todo]:
    """저장된 현재 결과를 읽어 할 일을 계산한다."""
    return run_reply_view(backend, run, None)[1]


def run_reply_view(backend, run, documents) -> tuple[dict | None, list[Todo]]:
    """조회 응답용: 고객 문서에 회신 사항을 합치고 할 일을 계산한다.

    documents가 None이면 Agent 3 결과의 문서를 쓴다(최신이 아니면 빈 문서).
    결과를 읽지 못하면 문서는 그대로·할 일은 빈 목록이다 (조회는 막지 않는다).
    """
    import logging

    from app.orchestration.reply_draft import compose_documents

    from app.agents.target_guard import blocked_target_ids
    from app.orchestration.run_agent3_payload import Agent2RunOutput, Agent3RunOutput
    from schema.schemas import Agent1Output

    def result(stage, model):
        rid = run.state.agents[stage].current_result_id
        if not rid:
            return None
        payload = backend.get_result(run.state.run_id, rid).result_payload
        return model.model_validate({k: v for k, v in payload.items() if k in model.model_fields})

    try:
        a1, a3 = result("agent1", Agent1Output), result("agent3", Agent3RunOutput)
        if documents is None:
            fresh = a3 is not None and _fresh(run.state, "agent3")
            documents = {k: d.model_dump(mode="json") for k, d in a3.documents.items()} if fresh else {}
        composed = compose_documents(documents, a1, run.coordination)
        stale = None
        if a3 is not None and not _fresh(run.state, "agent3"):
            stale = compose_documents({k: d.model_dump(mode="json") for k, d in a3.documents.items()}, a1, run.coordination)
        todos = build_todos(run.state, run.coordination, a1, result("agent2", Agent2RunOutput), a3,
                            blocked=blocked_target_ids(a1), documents=composed, stale_documents=stale)
        return composed, todos
    except Exception:  # noqa: BLE001 — 회신 합성·할 일은 보조 정보다
        logging.getLogger(__name__).warning("답장 합성·todos 계산 실패 run_id=%s", run.state.run_id, exc_info=True)
        return documents, []

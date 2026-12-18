"""답장 할 일 계산 (#208)."""
from types import SimpleNamespace as NS

from app.orchestration.todos import build_todos


def _item(no, intent, item_type="function", **kw):
    return NS(item_id=f"C-{no}", display_no=f"R{no}", intent=intent, item_type=item_type,
              conditional_followup=kw.get("conditional_followup"))


def _state(**stale):
    agents = {s: NS(status="COMPLETED", stale=stale.get(s, False), current_result_id=f"{s}-r") for s in ("agent1", "agent2", "agent3")}
    return NS(agents=agents)


def _coord(questions=(), quote_links=None):
    return NS(questions=list(questions), quote_links=quote_links or {}, conditional_item_ids=[])


MIXED = NS(items=[_item(1, "change_request"), _item(2, "confirmation"), _item(3, "schedule", "deadline"),
                  _item(4, "status_check"), _item(5, "inform", "constraint")])


def _by_id(todos):
    return {t.todo_id: t for t in todos}


def test_mixed_mail_lists_every_reply_part_before_analysis():
    todos = _by_id(build_todos(_state(), _coord(), MIXED))
    assert set(todos) == {"assess_scope:C-1", "estimate:C-1", "answer_confirmation:C-2", "pm_reply:C-3",
                          "pm_reply:C-4", "attach_quote", "draft_reply"}
    assert todos["pm_reply:C-3"].title == "R3 일정 회신" and todos["pm_reply:C-3"].owner == "pm"
    assert all(t.status == "pending" for t in todos.values())


def test_done_follows_results_and_unanswered_confirmation_goes_to_pm():
    a2 = NS(assessments=[NS(item_id="C-1", confirmation_answer=None), NS(item_id="C-2", confirmation_answer=None)])
    a3 = NS(estimates=[NS(status="draft", item_ids=["C-1"])], documents={"email": {"body": "b"}, "agreement": {"body": "a"}})
    reply = NS(question_id="reply-C-3", status="resolved", text="", item_ids=["C-3"], target="pm")
    todos = _by_id(build_todos(_state(), _coord([reply]), MIXED, a2, a3))
    assert todos["assess_scope:C-1"].status == todos["estimate:C-1"].status == "done"
    assert todos["answer_confirmation:C-2"].status == "pending" and todos["answer_confirmation:C-2"].owner == "pm"
    assert todos["pm_reply:C-3"].status == "done" and todos["pm_reply:C-4"].status == "pending"
    assert todos["attach_quote"].status == todos["draft_reply"].status == "done"


def test_stale_results_do_not_count_and_blocked_items_are_marked():
    """오래된 결과로 끝났던 할 일은 완료가 아니라 재확인 중이다 (끝나지 않은 할 일)."""
    a3 = NS(estimates=[NS(status="draft", item_ids=["C-1"])], documents={"email": {"body": "b"}})
    todos = _by_id(build_todos(_state(agent3=True), _coord(), MIXED, None, a3, blocked={"C-2"}))
    assert todos["estimate:C-1"].status == "rechecking" and todos["draft_reply"].status == "rechecking"
    assert todos["answer_confirmation:C-2"].status == "blocked"
    assert todos["attach_quote"].status == "pending"  # 이전에도 끝나지 않았던 할 일은 그대로 남음


def test_answer_that_makes_scope_stale_rechecks_only_previously_done_todos():
    """확인 질문 답변으로 A2·A3가 오래되면, 이전에 끝났던 할 일만 재확인으로 바뀌고 PM 회신 등은 그대로다."""
    a2 = NS(assessments=[NS(item_id="C-1", confirmation_answer=None), NS(item_id="C-2", confirmation_answer="유지됩니다")])
    a3 = NS(estimates=[NS(status="draft", item_ids=["C-1"])], documents={"email": {"body": "b"}})
    reply = NS(question_id="reply-C-3", status="resolved", text="", item_ids=["C-3"], target="pm")
    todos = _by_id(build_todos(_state(agent2=True, agent3=True), _coord([reply]), MIXED, a2, a3))
    assert {k: todos[k].status for k in ("assess_scope:C-1", "answer_confirmation:C-2", "estimate:C-1", "draft_reply")} \
        == dict.fromkeys(("assess_scope:C-1", "answer_confirmation:C-2", "estimate:C-1", "draft_reply"), "rechecking")
    assert todos["pm_reply:C-3"].status == "done" and todos["pm_reply:C-4"].status == "pending"
    fresh = _by_id(build_todos(_state(), _coord([reply]), MIXED, a2, a3))
    assert fresh["assess_scope:C-1"].status == fresh["draft_reply"].status == "done"


def test_quote_link_and_open_question():
    a1 = NS(items=[_item(1, "change_request"), _item(2, "estimate_request")])
    q = NS(question_id="q1", status="open", text="사진 최대 몇 장인가요?", item_ids=["C-1"], target="client")
    todos = _by_id(build_todos(_state(), _coord([q], {"C-2": ["C-1"]}), a1))
    assert todos["link_quote:C-2"].status == "done"
    assert todos["answer_question:q1"].owner == "client" and todos["answer_question:q1"].status == "pending"


def test_non_scope_confirmation_and_empty_input():
    a1 = NS(items=[_item(1, "confirmation", "deadline")])
    assert [t.todo_id for t in build_todos(_state(), _coord(), a1)] == ["pm_reply:C-1", "draft_reply"]
    assert build_todos(_state(), _coord(), None) == []
    assert build_todos(_state(), _coord(), NS(items=[_item(1, "inform", "constraint")])) == []


def test_draft_reply_waits_for_pm_replies_in_composed_email():
    a1 = NS(items=[_item(1, "status_check")])
    composed = {"email": {"body": "b", "reply_missing_item_ids": ["C-1"]}}
    todos = _by_id(build_todos(_state(), _coord(), a1, documents=composed))
    assert todos["draft_reply"].status == "pending"
    composed["email"]["reply_missing_item_ids"] = []
    assert _by_id(build_todos(_state(), _coord(), a1, documents=composed))["draft_reply"].status == "done"

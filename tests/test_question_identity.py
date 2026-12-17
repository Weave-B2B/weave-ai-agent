"""Observed run regression and deterministic cross-stage answer routing."""
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.orchestration.clarifier import Clarifier, merge_gaps
from app.orchestration.clarification_gate import ClarificationDecision, ConfirmedQuestion, validated_question, blocked_items
from app.orchestration.question_identity import coalesce_questions, same_fact, validate_preserved_questions
from app.orchestration.run_coordination import CoordinationState, PMQuestion, SaveCoordination, AnswerQuestion
from app.orchestration.run_supervisor import answers_with_questions
from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
from app.orchestration.run_state import InvalidStateTransition
from schema.schemas import InfoGap

OBSERVED = json.loads((Path(__file__).parent/'fixtures/clarifier_duplicate_guest_payment.json').read_text())


def context(items=None):
    return {'message_text':'결제 정책 확인', 'agent1':{'items':items or OBSERVED['items']}}


def observed():
    return CoordinationState(questions=[PMQuestion.model_validate(q) for q in OBSERVED['questions']])


class NoCall:
    def complete_structured(self, **kw):
        raise AssertionError('Stored duplicate repair must not call a model')


def test_observed_run_merges_different_items_and_slots_without_provider_calls():
    old = observed()
    fixed = Clarifier(NoCall(), gate_enabled=True).reconcile(old.model_copy(deep=True),
        [InfoGap.model_validate(g) for g in OBSERVED['gaps']], item_text={i['item_id']:i['text'] for i in OBSERVED['items']},
        evidence_context=context)
    assert len(fixed.questions)==1
    q = fixed.questions[0]
    assert q.choices==['예','아니요']
    assert set(q.gap_ids)=={g['gap_id'] for g in OBSERVED['gaps']}
    assert set(q.item_ids)=={i['item_id'] for i in OBSERVED['items']}
    assert {b.question_id for b in q.bindings}=={p.question_id for p in old.questions}
    assert {b.slot for b in q.bindings}=={p.slot for p in old.questions}
    assert 'wbs-7' in q.basis_refs
    assert validate_preserved_questions(old,fixed)


def test_same_subject_same_fact_writer_convergence_is_deduplicated():
    class Client:
        calls=[]
        def complete_structured(self, **kw):
            self.calls.append(kw['tool_name'])
            if kw['tool_name']=='decide_clarification':
                value={'decisions':OBSERVED['gate_decisions']}
            elif kw['tool_name']=='write_confirmed_questions':
                value={'questions':[{'gap_id':g['gap_id'],'question':OBSERVED['questions'][0]['text'],
                    'choices':([{'label':v,'kind':'answer_form'} for v in ['예','아니요']] if index==0 else [])}
                    for index,g in enumerate(OBSERVED['gaps'])]}
            else:raise AssertionError(kw['tool_name'])
            return SimpleNamespace(parsed=kw['schema'].model_validate(value))
    c=Client()
    # Use real original Writer yes/no wording for the choice donor, but no new semantic classifier.
    state=Clarifier(c,gate_enabled=True).reconcile(CoordinationState(),[InfoGap.model_validate(g) for g in OBSERVED['gaps']],
        item_text={i['item_id']:i['text'] for i in OBSERVED['items']},evidence_context=context)
    assert len(state.questions)==1
    assert len(state.questions[0].bindings)==2
    assert state.questions[0].choices==['예','아니요']
    assert c.calls==['decide_clarification','write_confirmed_questions']


@pytest.mark.parametrize('change',['owner','fact','subject','ambiguous_subject'])
def test_identical_display_wording_cannot_merge_different_facts_or_subjects(change):
    state=observed();a,b=state.questions;ctx=context()
    if change=='owner':b.policy.answer_owner=b.target='pm'
    if change=='fact':b.policy.information_need='기존 PG의 간편결제 지원 여부'
    if change=='subject':ctx={'agent1':{'items':[]}}
    if change=='ambiguous_subject':
        extra={**OBSERVED['items'][0],'item_id':'another-payment-target'}
        ctx=context([*OBSERVED['items'],extra])
    coalesce_questions(state,ctx)
    assert len(state.questions)==2


def test_merge_gaps_does_not_join_equal_wording_across_subjects_or_owners():
    a=InfoGap.model_validate(OBSERVED['gaps'][0]);b=a.model_copy(update={'gap_id':'other','item_ids':['different']})
    assert len(merge_gaps([a,b]))==2
    b=b.model_copy(update={'item_ids':a.item_ids,'target':'pm'})
    assert len(merge_gaps([a,b]))==2


@pytest.mark.parametrize('conflicting', [False, True])
def test_merge_never_overwrites_unknown_or_conflicting_historical_answers(conflicting):
    state=observed();a,b=state.questions
    a.status='resolved';a.disposition='provided' if conflicting else 'unknown';a.answer='예' if conflicting else '모름'
    if conflicting:
        b.status='resolved';b.disposition='provided';b.answer='아니요'
    coalesce_questions(state,context())
    assert len(state.questions)==2
    assert state.questions[0].answer==a.answer


def test_mixed_blocking_policies_preserve_only_required_item_scope():
    state=observed();state.questions[1].policy.block_level='none';state.questions[1].blocking=False
    original=state.model_copy(deep=True);coalesce_questions(state,context());q=state.questions[0]
    assert len(q.bindings)==2
    assert [(b.policy.block_level,b.blocking) for b in q.bindings]==[('item',True),('none',False)]
    assert blocked_items(state)==set(original.questions[0].item_ids)
    assert not (set(original.questions[1].item_ids)&blocked_items(state))
    assert q.policy.affected_stages==['agent1','agent2','agent3']


def test_stored_choice_donor_is_retained_even_when_free_input_question_arrives_first():
    state=observed();state.questions.reverse();coalesce_questions(state,context())
    assert state.questions[0].choices==['예','아니요']
    assert state.questions[0].choice_evidence


def test_new_alias_with_safe_options_upgrades_existing_free_question_without_writer():
    state=CoordinationState(questions=[observed().questions[1]])
    class GateOnly:
        def complete_structured(self,**kw):
            assert kw['tool_name']=='decide_clarification'
            return SimpleNamespace(parsed=kw['schema'].model_validate({'decisions':[OBSERVED['gate_decisions'][0]]}))
    state=Clarifier(GateOnly(),gate_enabled=True).reconcile(state,[InfoGap.model_validate(OBSERVED['gaps'][0])],
        item_text={i['item_id']:i['text'] for i in OBSERVED['items']},evidence_context=context)
    assert len(state.questions)==1 and state.questions[0].choices==['예','아니요']


def test_single_answer_is_routed_to_all_original_questions_and_no_reask():
    client=FakeCoordinatedRunStateClient();client.create_run('r')
    coord=coalesce_questions(observed(),context())
    def req(cls,**kw):
        return cls(run_id='r',expected_state_revision=client.get_state('r').state_revision,operation_id=str(uuid4()),**kw)
    client.save_coordination(req(SaveCoordination,state=coord))
    client.answer_question(req(AnswerQuestion,question_id=OBSERVED['questions'][1]['question_id'],answer='예',answered_by='pm'))
    run=client.get_coordinated_run('r');assert run.state.status=='RUNNING'
    assert len(run.coordination.answers)==1
    routed=answers_with_questions(run.coordination.answers,run.coordination.questions)
    assert {a.question_id for a in routed}=={q['question_id'] for q in OBSERVED['questions']}
    final=Clarifier(NoCall(),gate_enabled=True).reconcile(run.coordination.model_copy(deep=True),
        [InfoGap.model_validate(g) for g in OBSERVED['gaps']],item_text={i['item_id']:i['text'] for i in OBSERVED['items']},evidence_context=context)
    assert len(final.questions)==1 and final.questions[0].status=='resolved'
    assert {g for a in final.assumptions if a.kind=='resolved' for g in a.gap_ids}==set(coord.questions[0].gap_ids)


def test_saved_duplicate_repair_is_allowed_but_fabricated_answers_and_scope_loss_are_not():
    old=observed();new=coalesce_questions(old.model_copy(deep=True),context())
    assert validate_preserved_questions(old,new)
    bad=new.model_copy(deep=True);bad.questions[0].gap_ids.pop();assert not validate_preserved_questions(old,bad)
    bad=new.model_copy(deep=True);bad.questions[0].status='resolved';bad.questions[0].answer='예';assert not validate_preserved_questions(old,bad)
    bad=new.model_copy(deep=True);bad.questions[0].bindings[0].policy.block_level='none';assert not validate_preserved_questions(old,bad)


def test_new_producer_id_for_an_answered_gap_is_bound_without_model_or_reask():
    state=coalesce_questions(observed(),context());q=state.questions[0]
    q.status='resolved';q.disposition='provided';q.answer='예'
    g=InfoGap.model_validate(OBSERVED['gaps'][1]).model_copy(update={'question_id':'regenerated-a3-question'})
    result=Clarifier(NoCall(),gate_enabled=True).reconcile(state,[g],item_text={i['item_id']:i['text'] for i in OBSERVED['items']},evidence_context=context)
    assert len(result.questions)==1 and result.questions[0].status=='resolved'
    assert 'regenerated-a3-question' in {b.question_id for b in result.questions[0].bindings}


@pytest.mark.parametrize('answered',[False,True])
def test_new_agent_alias_reuses_existing_fact_without_writer_or_second_question(answered):
    original=observed();first=original.questions[0]
    if answered:
        first.status='resolved';first.disposition='provided';first.answer='예'
    state=CoordinationState(questions=[first])
    class GateOnly:
        calls=[]
        def complete_structured(self,**kw):
            self.calls.append(kw['tool_name']);assert kw['tool_name']=='decide_clarification'
            return SimpleNamespace(parsed=kw['schema'].model_validate({'decisions':[OBSERVED['gate_decisions'][1]]}))
    client=GateOnly();g=InfoGap.model_validate(OBSERVED['gaps'][1])
    result=Clarifier(client,gate_enabled=True).reconcile(state,[g],item_text={i['item_id']:i['text'] for i in OBSERVED['items']},evidence_context=context)
    assert len(result.questions)==1 and len(result.questions[0].bindings)==2
    assert client.calls==['decide_clarification']
    assert 'wbs-7' in result.questions[0].basis_refs
    if answered:assert result.questions[0].status=='resolved' and result.assumptions[-1].kind=='resolved'


def test_partial_block_and_optional_scope_do_not_expand_to_independent_work():
    decisions=json.loads(json.dumps(OBSERVED['gate_decisions']));decisions[1]['block_level']='none'
    items=[*OBSERVED['items'],{'item_id':'independent','text':'독립 내보내기 기능','intent':'change_request'}]
    class Client:
        def complete_structured(self,**kw):
            if kw['tool_name']=='decide_clarification':
                ids={g['gap_id'] for g in json.loads(kw['user'])['gaps']}
                value={'decisions':[d for d in decisions if d['gap_id'] in ids]}
            elif kw['tool_name']=='write_confirmed_questions':
                value={'questions':[{'gap_id':g['gap_id'],'question':'비회원의 간편결제 이용을 허용할까요?'} for g in json.loads(kw['user'])['confirmed_ask']]}
            else:raise AssertionError(kw['tool_name'])
            return SimpleNamespace(parsed=kw['schema'].model_validate(value))
    ctx=context(items);ctx.update(defer_item_questions=True,analyzable_item_ids=[i['item_id'] for i in items])
    stage1=Clarifier(Client(),gate_enabled=True).reconcile(CoordinationState(),[InfoGap.model_validate(g) for g in OBSERVED['gaps']],
        item_text={i['item_id']:i['text'] for i in items},evidence_context=lambda:ctx)
    assert len(stage1.questions)==1 and not stage1.questions[0].blocking
    assert blocked_items(stage1)==set(OBSERVED['gaps'][0]['item_ids'])
    ctx['defer_item_questions']=False
    stage2=Clarifier(Client(),gate_enabled=True).reconcile(stage1,[InfoGap.model_validate(g) for g in OBSERVED['gaps']],
        item_text={i['item_id']:i['text'] for i in items},evidence_context=lambda:ctx)
    assert len(stage2.questions)==1 and len(stage2.questions[0].bindings)==2
    assert blocked_items(stage2)==set(OBSERVED['gaps'][0]['item_ids'])
    assert 'independent' not in blocked_items(stage2)


@pytest.mark.parametrize('writer_type',['yes_no','free','choice'])
def test_binary_survives_wording_correction_without_suggested_options(writer_type):
    g=merge_gaps([InfoGap.model_validate(OBSERVED['gaps'][1])])[0]
    d=ClarificationDecision.model_validate(OBSERVED['gate_decisions'][1])
    # The procedural modifier is permitted; it must not turn a valid polar question into a nominal question.
    draft=ConfirmedQuestion(gap_id=g.key,question='비회원의 간편 결제 이용을 허용하도록 적용할까요?',answer_type=writer_type)
    text,choices,_,_=validated_question(draft,g,d,[])
    from app.orchestration.clarifier import is_yes_no
    assert is_yes_no(text) and choices==['예','아니요']


def test_general_question_with_mistaken_writer_yes_no_type_stays_free_input():
    g=merge_gaps([InfoGap.model_validate(OBSERVED['gaps'][1])])[0]
    d=ClarificationDecision.model_validate(OBSERVED['gate_decisions'][1]);d.information_need='간편결제 안내 문구'
    draft=ConfirmedQuestion(gap_id=g.key,question='간편결제 안내 문구는 무엇인가요?',answer_type='yes_no')
    assert validated_question(draft,g,d,[])[1]==[]


def test_answered_aliases_are_filtered_per_affected_stage():
    from app.orchestration.run_supervisor import scope_answers
    from schema.schemas import Answer
    q=coalesce_questions(observed(),context()).questions[0]
    answer=Answer(answer_id='single',question_id=q.question_id,text='예',answered_by='pm',answered_at='2026-12-17T00:00:00+09:00',verified=False)
    enriched=answers_with_questions([answer],[q])
    scoped=scope_answers(enriched,[q])
    assert {a.question_id for a in scoped}=={OBSERVED['questions'][0]['question_id']}


def test_answer_storage_restarts_actual_supervisor_with_fixed_upstream(monkeypatch):
    from app.agents.base import AgentSet
    from app.core.config import settings
    from app.orchestration.run_supervisor import RunSupervisorRuntime
    from app.orchestration.run_state import RunInputs
    from schema.schemas import Context, Agent1Input, Agent1Output
    ctx=Context(project_id='test-project',case_id='test-case')
    inp=Agent1Input(context=ctx,message_text='결제 수단에 간편 결제를 추가하고 비회원 정책을 확인합니다.',
        received_at='2026-12-17T00:00:00+09:00',sender_role='client')
    client=FakeCoordinatedRunStateClient();client.create_run('resume',RunInputs(agent1_input=inp,rate_card_id='fixed-rate'))
    q=coalesce_questions(observed(),context()).questions[0]
    snapshot=Agent1Output(context=ctx,status='READY',items=OBSERVED['items'])
    calls=[]
    class FixedAgent:
        def run(self, supplied):
            assert {a.question_id for a in supplied.answers}=={x['question_id'] for x in OBSERVED['questions']}
            calls.append('fixed-agent1-continuation')
            return snapshot.model_copy(deep=True)
    class Selector:
        def complete_structured(self,**kw):
            assert kw['tool_name']=='choose_next_action'
            return SimpleNamespace(parsed=kw['schema'].model_validate({'action':'analyze_request','args':{'mode':'answer','item_ids':[]},'reason':'저장 답변 반영'}))
    runtime=RunSupervisorRuntime(client,AgentSet(FixedAgent(),None,None),Selector(),None)
    runtime._execute(client.get_coordinated_run('resume'),'analyze_request',lambda:snapshot.model_copy(deep=True))
    def request(cls,**kw):
        return cls(run_id='resume',operation_id=str(uuid4()),expected_state_revision=client.get_state('resume').state_revision,**kw)
    coord=client.get_coordinated_run('resume').coordination
    coord.questions=[q]
    client.save_coordination(request(SaveCoordination,state=coord))
    client.answer_question(request(AnswerQuestion,question_id=q.question_id,answer='예',answered_by='pm'))
    monkeypatch.setattr(settings,'supervisor_clarifier_enabled',True)
    monkeypatch.setattr(settings,'supervisor_clarification_gate_enabled',True)
    monkeypatch.setattr('app.orchestration.run_supervisor.baseline_doc_titles',lambda _: {})
    result=runtime.step('resume')
    assert result['status']=='ready' and result['action']=='analyze_request'
    assert calls==['fixed-agent1-continuation']
    assert not result['run'].state.agents['agent1'].stale

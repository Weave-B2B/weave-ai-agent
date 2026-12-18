"""Presentation-only rewrites must keep the fixed ASK and its answer semantics."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.orchestration.clarifier import Clarifier, merge_gaps
from app.orchestration.clarification_gate import (
    ClarificationDecision, ConfirmedQuestion, validated_question, displayed_assumption, writer_payload,
)
from app.orchestration.question_wording import pm_reason, unresolved_text
from app.orchestration.run_coordination import CoordinationState
from schema.schemas import InfoGap


def sample(need, *, kind='schedule', assumption=None):
    gap=merge_gaps([InfoGap(gap_id='pm-writing-gap', stage='agent3', item_ids=['feature'],
        slot='deadline_confirmation', missing=need, target='client', suggested_options=[])])[0]
    decision=ClarificationDecision(gap_id=gap.key, action='ASK', block_level='final_review',
        gap_type=kind, answer_owner='client', answerability='high', materiality='high',
        information_need=need, affected_outputs=['schedule'], assumption=assumption,
        reason='일정 임계 경로 및 분석 커버리지 검증 필요')
    return gap,decision


SCHEDULE_NEED='2026년 12월 30일까지 해당 기능의 개발·검증 인력과 배포 일정 확보 여부'
SCHEDULE_QUESTION='12월 30일까지 엑셀 다운로드 기능을 개발·테스트하고 배포할 수 있도록 담당 인력과 일정이 확보되어 있나요?'
ITEMS={'feature':'엑셀 다운로드 기능 추가'}


def test_pm_question_preserves_year_context_feature_and_binary_without_suggested_options():
    gap,d=sample(SCHEDULE_NEED);original=d.model_dump(mode='json')
    draft=ConfirmedQuestion(gap_id=gap.key,question=SCHEDULE_QUESTION,answer_type='free')
    text,choices,_,issue=validated_question(draft,gap,d,[],ITEMS)
    assert text==SCHEDULE_QUESTION
    assert choices==['예','아니요'] and issue is None
    assert d.model_dump(mode='json')==original


@pytest.mark.parametrize('bad',[
    SCHEDULE_QUESTION.replace('12월 30일','12월 31일'),
    SCHEDULE_QUESTION.replace('12월 30일','2027년 12월 30일'),
    SCHEDULE_QUESTION.replace('엑셀 다운로드','알림 발송'),
    SCHEDULE_QUESTION.replace('개발·테스트하고','개발하고'),
    SCHEDULE_QUESTION.replace('확보되어 있나요','확보되지 않았나요'),
    SCHEDULE_QUESTION+' 담당자는 누구인가요?',
])
def test_simplification_cannot_change_date_subject_missing_predicate_negation_or_ask_count(bad):
    gap,d=sample(SCHEDULE_NEED)
    text,_,_,issue=validated_question(ConfirmedQuestion(gap_id=gap.key,question=bad),gap,d,[],ITEMS)
    assert text!=bad and issue


def test_exclusive_date_boundary_cannot_be_changed_by_wording():
    gap,d=sample(SCHEDULE_NEED.replace('까지',' 이전'))
    assert validated_question(ConfirmedQuestion(gap_id=gap.key,question=SCHEDULE_QUESTION),gap,d,[],ITEMS)[0]!=SCHEDULE_QUESTION


def test_before_deadline_is_preserved_in_plain_language():
    gap,d=sample(SCHEDULE_NEED.replace('까지',' 이전'))
    question=SCHEDULE_QUESTION.replace('일까지','일 전까지')
    text,choices,_,issue=validated_question(ConfirmedQuestion(gap_id=gap.key,question=question),gap,d,[],ITEMS)
    assert text==question and choices==['예','아니요'] and issue is None


def test_fallback_state_question_is_natural_and_binary():
    gap,d=sample('담당 인력과 배포 일정 확보 여부')
    text,choices,_,_=validated_question(None,gap,d,[])
    assert text=='담당 인력과 배포 일정이 확보되어 있나요?'
    assert choices==['예','아니요']


def test_natural_procedure_question_is_not_forced_back_to_a_noun_template():
    gap,d=sample('대리 발송에 적용할 승인 절차',kind='business_intent')
    question='대리 발송에 어떤 승인 절차를 거치도록 할까요?'
    assert validated_question(ConfirmedQuestion(gap_id=gap.key,question=question),gap,d,[])[0]==question


@pytest.mark.parametrize(('need','question'),[
    ('결제 사용 여부','결제 여부는 무엇인가요?'),
    ('결제 사용 여부','결제인가요?'),
    ('배포 전 승인 여부','배포 승인 여부는 무엇인가요?'),
    ('고객 정보 처리 방식','고객 정보 방식은 무엇인가요?'),
])
def test_essential_predicates_and_timing_cannot_disappear(need,question):
    gap,d=sample(need)
    assert validated_question(ConfirmedQuestion(gap_id=gap.key,question=question),gap,d,[])[0]!=question


def test_blank_need_never_becomes_a_new_generic_question():
    gap,d=sample('   ')
    assert validated_question(None,gap,d,[])[0] is None


def test_slack_method_question_keeps_natural_question_and_safe_policy_options():
    gap,d=sample('Slack 메시지의 변경요청 가져오기 방식',kind='business_intent')
    text='Slack 메시지는 어떻게 변경요청으로 가져오면 될까요?'
    labels=['메시지를 선택해 가져오기','채널 메시지를 자동 수집하기']
    draft=ConfirmedQuestion(gap_id=gap.key,question=text,
        choices=[{'label':label,'kind':'policy_option'} for label in labels])
    question,choices,_,issue=validated_question(draft,gap,d,[])
    assert question==text and choices==labels and issue is None


def test_different_targets_cannot_be_narrowed_by_one_feature_name():
    gap,d=sample('해당 기능의 배포 일정 확보 여부')
    gap.item_ids=['feature','other']
    text,_,_,_=validated_question(ConfirmedQuestion(gap_id=gap.key,question='엑셀 다운로드 기능의 배포 일정이 확보되어 있나요?'),
        gap,d,[],{**ITEMS,'other':'알림 발송 기능 추가'})
    assert '엑셀 다운로드' not in text


@pytest.mark.parametrize(('need','bad'),[
    ('고객의 승인 여부','담당자의 승인 여부는 무엇인가요?'),
    ('100만원 한도 확정 여부','200만원 한도가 확정되어 있나요?'),
    ('배포 날짜','배포 날짜가 확정되어 있나요?'),
])
def test_role_amount_and_information_type_are_not_replaced(need,bad):
    gap,d=sample(need)
    assert validated_question(ConfirmedQuestion(gap_id=gap.key,question=bad),gap,d,[])[0]!=bad


def test_general_date_question_still_accepts_free_input():
    gap,d=sample('배포 날짜')
    text,choices,_,_=validated_question(ConfirmedQuestion(gap_id=gap.key,question='배포 날짜는 언제인가요?',answer_type='yes_no'),gap,d,[])
    assert text=='배포 날짜는 언제인가요?' and choices==[]


def test_reference_assumption_may_be_reworded_but_not_invented_or_changed():
    gap,d=sample('메시지 가져오기 방식',kind='business_intent',assumption='선택한 메시지만 가져오기')
    d.assumption_feasible=True;d.block_level='none'
    draft=ConfirmedQuestion(gap_id=gap.key,question='메시지는 어떻게 가져올까요?',
        assumption_if_unknown='선택한 메시지만 가져오기를 기준으로 검토할게요.')
    assert displayed_assumption(draft,gap,d,{})==draft.assumption_if_unknown
    draft.assumption_if_unknown='모든 채널의 메시지를 자동으로 가져올게요.'
    assert displayed_assumption(draft,gap,d,{})=='우선 다음을 가정하고 검토할게요: 선택한 메시지만 가져오기.'
    d.assumption=None
    assert displayed_assumption(draft,gap,d,{}) is None


def test_reference_only_assumption_cannot_promise_to_proceed_past_a_block():
    gap,d=sample('메시지 가져오기 방식',kind='business_intent',assumption='선택한 메시지만 가져오기')
    draft=ConfirmedQuestion(gap_id=gap.key,question='메시지는 어떻게 가져올까요?',
        assumption_if_unknown='선택한 메시지만 가져오기를 기준으로 검토할게요.')
    text=displayed_assumption(draft,gap,d,{})
    assert text=='참고로 생각해 볼 수 있는 가정이에요: 선택한 메시지만 가져오기.'
    assert '검토할게요' not in text
    assert not d.assumption_feasible and d.block_level=='final_review'


def test_writer_receives_only_ask_context_and_known_scope_for_readability():
    gap,d=sample(SCHEDULE_NEED)
    p=writer_payload([gap],{gap.key:d},[],ITEMS)
    assert p['confirmed_ask'][0]['feature_names']==['엑셀 다운로드 기능']
    assert p['confirmed_ask'][0]['answer_owner']=='client'
    assert p['confirmed_ask'][0]['information_need']==SCHEDULE_NEED


def test_reason_uses_real_business_purpose_without_unsupported_writer_claims():
    gap,d=sample(SCHEDULE_NEED)
    assert pm_reason(d)=='고객에게 요청한 날짜까지 반영할 수 있는지 안내하기 위해 확인이 필요해요.'
    assert '확인되지 않았어요' in unresolved_text('고객 승인')
    assert '확인되면 검토를 이어갈' in unresolved_text('고객 승인','run')
    assert '가능한 부분부터' not in unresolved_text('고객 승인','run')


def test_whole_question_path_preserves_gate_policy_and_ignores_invented_question():
    gap,d=sample(SCHEDULE_NEED);decision=deepcopy(d.model_dump(mode='json'))
    class Client:
        calls=[]
        def complete_structured(self,**kw):
            self.calls.append(kw['tool_name'])
            value=({'decisions':[decision]} if kw['tool_name']=='decide_clarification' else
                {'questions':[{'gap_id':gap.key,'question':SCHEDULE_QUESTION,'answer_type':'yes_no',
                    'reason':'고객이 이미 배포를 승인했으니 확정합니다.'},
                    {'gap_id':'invented','question':'예산은 얼마인가요?'}]})
            return SimpleNamespace(parsed=kw['schema'].model_validate(value))
    client=Client()
    coord=Clarifier(client,gate_enabled=True).reconcile(CoordinationState(),gap.gaps,item_text=ITEMS,
        evidence_context=lambda:{'message_text':'엑셀 다운로드 기능 일정 확인'})
    assert len(coord.questions)==1
    q=coord.questions[0]
    assert q.text==SCHEDULE_QUESTION and q.choices==['예','아니요']
    assert q.policy.block_level=='final_review' and q.policy.answer_owner=='client'
    assert q.policy.information_need==SCHEDULE_NEED and q.policy.affected_outputs==['schedule']
    assert not q.blocking and q.gap_ids==gap.gap_ids and q.item_ids==gap.item_ids
    assert '이미 배포를 승인' not in q.reason
    assert client.calls==['decide_clarification','write_confirmed_questions']

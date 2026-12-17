"""HTTP capability negotiation; no backend or model calls."""
import json
import httpx
import pytest
from app.orchestration.run_coordination import AnswerQuestion
from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
from app.orchestration.http_run_coordination import HttpCoordinatedRunStateClient, FEATURE_HEADER, ANSWER_SUPPLEMENT, CLARIFICATION_POLICY, QUESTION_BINDINGS
from app.orchestration.http_run_state import RunRequestRejected


@pytest.mark.parametrize('supported', [False, True])
def test_supplement_requires_backend_capability_before_any_write(supported):
    fake = FakeCoordinatedRunStateClient()
    fake.create_run('run')
    payload = fake.get_coordinated_run('run').model_dump(mode='json')
    calls = []
    def handle(req):
        assert set(req.headers[FEATURE_HEADER].split(',')) == {ANSWER_SUPPLEMENT, CLARIFICATION_POLICY, QUESTION_BINDINGS}
        calls.append(req.method)
        if req.method == 'GET':
            return httpx.Response(200, json=payload, headers={FEATURE_HEADER: ANSWER_SUPPLEMENT} if supported else {})
        assert json.loads(req.content)['supplement'] is True
        return httpx.Response(200, json={'run_id': 'run', 'operation_id': 'supplement', 'state_revision': 1,
            'status': 'RUNNING', 'replayed': False})
    with httpx.Client(base_url='http://synthetic', transport=httpx.MockTransport(handle)) as http:
        client = HttpCoordinatedRunStateClient('http://synthetic', 'test', 'pm', http=http, coordination_enabled=True)
        request = AnswerQuestion(run_id='run', expected_state_revision=0, operation_id='supplement',
            question_id='q', answer='API', answered_by='pm', supplement=True)
        if supported:
            assert client.answer_question(request).state_revision == 1
            assert calls == ['GET', 'POST']
        else:
            with pytest.raises(RunRequestRejected): client.answer_question(request)
            assert calls == ['GET']


@pytest.mark.parametrize('supported', [False, True])
def test_granular_policy_cannot_be_saved_to_an_unaware_backend(supported):
    from app.orchestration.run_coordination import SaveCoordination, CoordinationState, PMQuestion, QuestionPolicy
    fake = FakeCoordinatedRunStateClient()
    fake.create_run('run')
    payload = fake.get_coordinated_run('run').model_dump(mode='json')
    calls = []
    def handle(req):
        calls.append(req.method)
        if req.method == 'GET':
            return httpx.Response(200, json=payload, headers={FEATURE_HEADER: ANSWER_SUPPLEMENT + (',' + CLARIFICATION_POLICY if supported else '')})
        assert json.loads(req.content)['state']['questions'][0]['policy']['block_level'] == 'final_review'
        return httpx.Response(200, json={'run_id': 'run', 'operation_id': 'save', 'state_revision': 1, 'status': 'RUNNING', 'replayed': False})
    with httpx.Client(base_url='http://synthetic', transport=httpx.MockTransport(handle)) as http:
        client = HttpCoordinatedRunStateClient('http://synthetic', 'test', 'pm', http=http, coordination_enabled=True)
        coord = CoordinationState(questions=[PMQuestion(question_id='q', field='rate', text='공식 등급?', blocking=False,
            policy=QuestionPolicy(block_level='final_review', answer_owner='pm', information_need='공식 등급', affected_stages=['agent3'], priority=90))])
        request = SaveCoordination(run_id='run', expected_state_revision=0, operation_id='save', state=coord)
        if supported:
            assert client.save_coordination(request).state_revision == 1
            assert calls == ['GET', 'POST']
        else:
            with pytest.raises(RunRequestRejected): client.save_coordination(request)
            assert calls == ['GET']


@pytest.mark.parametrize('supported', [False, True])
def test_lossless_bindings_require_backend_capability_before_any_write(supported):
    from pathlib import Path
    from app.orchestration.question_identity import coalesce_questions
    from app.orchestration.run_coordination import SaveCoordination, CoordinationState, PMQuestion
    source=json.loads((Path(__file__).parent/'fixtures/clarifier_duplicate_guest_payment.json').read_text())
    state=coalesce_questions(CoordinationState(questions=[PMQuestion.model_validate(q) for q in source['questions']]),{'agent1':{'items':source['items']}})
    fake=FakeCoordinatedRunStateClient();fake.create_run('run');payload=fake.get_coordinated_run('run').model_dump(mode='json')
    calls=[]
    def handle(request):
        calls.append(request.method)
        if request.method=='GET':
            return httpx.Response(200,json=payload,headers={FEATURE_HEADER:','.join([ANSWER_SUPPLEMENT,CLARIFICATION_POLICY]+([QUESTION_BINDINGS] if supported else []))})
        assert len(json.loads(request.content)['state']['questions'][0]['bindings'])==2
        return httpx.Response(200,json={'run_id':'run','operation_id':'save','state_revision':1,'status':'WAITING_INPUT','replayed':False})
    with httpx.Client(base_url='http://synthetic',transport=httpx.MockTransport(handle)) as http:
        client=HttpCoordinatedRunStateClient('http://synthetic','test','pm',http=http,coordination_enabled=True)
        request=SaveCoordination(run_id='run',expected_state_revision=0,operation_id='save',state=state)
        if supported:
            client.save_coordination(request);assert calls==['GET','POST']
        else:
            with pytest.raises(RunRequestRejected):client.save_coordination(request)
            assert calls==['GET']

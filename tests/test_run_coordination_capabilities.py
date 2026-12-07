"""HTTP capability negotiation; no backend or model calls."""
import json
import httpx
import pytest
from app.orchestration.run_coordination import AnswerQuestion
from app.orchestration.fake_run_coordination import FakeCoordinatedRunStateClient
from app.orchestration.http_run_coordination import HttpCoordinatedRunStateClient, FEATURE_HEADER, ANSWER_SUPPLEMENT
from app.orchestration.http_run_state import RunRequestRejected


@pytest.mark.parametrize('supported', [False, True])
def test_supplement_requires_backend_capability_before_any_write(supported):
    fake = FakeCoordinatedRunStateClient()
    fake.create_run('run')
    payload = fake.get_coordinated_run('run').model_dump(mode='json')
    calls = []
    def handle(req):
        assert req.headers[FEATURE_HEADER] == ANSWER_SUPPLEMENT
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

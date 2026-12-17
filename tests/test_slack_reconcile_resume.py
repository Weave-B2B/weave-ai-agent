"""Recorded Slack gate transition must not leave the run waiting without a blocker."""
import json
from pathlib import Path
from types import SimpleNamespace

from app.core.config import settings
from eval.clarifier.phase2 import structure
from eval.clarifier.regression import REG
from eval.clarifier.role_fixtures import load_fixtures
from eval.clarifier.replay import run_partial_replay


def test_CL_REG_SL01_reconciled_blocker_continues_to_safe_scope_reply(monkeypatch):
    gates=json.loads((Path(__file__).parent/'fixtures/clarifier_slack_reconcile_resume.json').read_text())['gates']
    class Client:
        def __init__(self):self.gate_calls=0;self.supervisor_calls=0;self.calls=[]
        def complete_structured(self, **kw):
            try:
                return self.respond(**kw)
            except Exception as exc:
                self.calls.append(f'{type(exc).__name__}: {exc}')
                raise
        def respond(self, **kw):
            tool=kw['tool_name']
            self.calls.append(tool)
            if tool=='decide_clarification':
                # The newly reachable document stage runs one closing check.
                # Replay the recorded final decision; this is connectivity, not a new model quality score.
                assert self.gate_calls<len(gates)+1
                value=gates[min(self.gate_calls,len(gates)-1)];self.gate_calls+=1
            elif tool=='choose_next_action':
                state=json.loads(kw['user'])['state'];ids=[i['item_id'] for i in state['items']]
                self.supervisor_calls+=1
                action='draft_documents' if state.get('impact') else 'estimate_impact'
                args={'item_ids':ids,**({'kind':'scope_response'} if action=='draft_documents' else {})}
                value={'action':action,'args':args,'reason':'기록된 입력의 다음 안전 단계'}
            elif tool=='plan_evidence_search':
                value={'searches':[]}
            else:raise AssertionError('Unexpected model role: '+tool)
            return SimpleNamespace(parsed=kw['schema'].model_validate(value))
    monkeypatch.setattr(settings,'supervisor_clarifier_enabled',True)
    monkeypatch.setattr(settings,'supervisor_draft_mode',True)
    envelope=next(e for e in load_fixtures(REG/'roles') if e['case_id']=='CL-REG-SL01')
    client=Client()
    try:
        with structure('improved'):
            result=run_partial_replay(envelope,{r:client for r in ('agent3','supervisor','search','writer','gate')},complete_question_stage=True)
    except Exception as exc:
        raise AssertionError(client.calls) from exc
    assert result['impact']['documents'].get('email')
    assert result['impact']['needs'] and result['impact']['pricing'] is None
    assert result['coordination']['draft_ready']
    assert result['terminal']=='waiting'  # no false final approval
    assert result['upstream_model_calls']=={'agent1':0,'agent2':0}
    assert client.gate_calls==4

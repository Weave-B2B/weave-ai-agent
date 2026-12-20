"""Additional rehearsal using the actual synthetic subject, body, and Article 3."""
from pathlib import Path
import json
import pytest
from app.agents.agent2 import agent
from app.agents.mail_dlp import mask_mail
from test_a2_hold_counts import project  # noqa: F401
from test_a2_contract_cases import contract, CitationModel  # noqa: F401


@pytest.mark.parametrize('backwards',[False,True])
def test_report_download_rehearsal(contract,backwards):  # noqa: F811
    d=json.loads(Path(__file__).with_name('synthetic.json').read_text(encoding='utf-8'))
    mail=mask_mail(d['subject'],d['body'],['합성기관표식'],lambda _:[],6000)
    assert mail['body']==d['body'] and mail['subject']==d['subject']
    inp,rows=contract
    inp.message_text=d['body']
    inp.items[0].text=d['request']
    rows['base','sec'].update(heading=d['heading'],text=d['quote'])
    rows['amend','sec']['text']='검수 일정 관련 조항'
    model=CitationModel(d['quote'],'in_scope' if backwards else 'out_of_scope')
    assessment=agent.LlmAgent2(model).run(inp).assessments[0]
    assert [c['tool_name'] for c in model.calls]==['submit_search_plan','submit_judgment']
    assert d['quote'] in model.calls[-1]['user']
    if backwards:
        assert assessment.label in {'unclear','interpretation_needed'}
        assert not any(ev.verified and ev.quote==d['quote'] for ev in assessment.evidence)
    else:
        assert assessment.label=='out_of_scope'
        assert any(ev.verified and ev.doc_id=='base' and ev.quote==d['quote'] for ev in assessment.evidence)

from .metrics import paired,summary,score
from .runner import Ledger,Limits,BudgetStop,load
from .plan import SAMPLE
import tempfile,unittest
from pathlib import Path
class Tests(unittest.TestCase):
    def test_sample(self):
        e=list(load())
        self.assertEqual(len({x['input_hash'] for x,m in e}),50)
        self.assertTrue(set(SAMPLE)<={x['case_id'] for x,m in e})
    def test_reserve(self):
        with tempfile.TemporaryDirectory() as d:
            b=Limits(Ledger(Path(d)/'test',total_krw=30000),{'total':2,'agent2':1})
            def one(r):
                a=b.reserve(role=r,stage='test',maximum=1000,stage_krw=30000,max_attempts=10,allow_upstream=True)
                b.settle(a,900)
            one('agent2')
            with self.assertRaises(BudgetStop):one('agent2')
            one('gate')
            with self.assertRaises(BudgetStop):one('writer')
            self.assertEqual(b.blocked,['agent2','total'])
    def test_stats(self):
        r=dict(id='a',calls={'total':2},ms=1,cost=3,ok=True,critical=False,hit=[],route=True,tools=None,eligible=None,duplicates=None,repeat=1)
        s=summary([r,dict(r,ok=False,repeat=2,hit=['total'])],2)
        self.assertEqual((s['cost_success'],s['hit'],s['pass_all']),(6,.5,0))
        self.assertFalse(paired({'a':True},{'a':True},.05)['noninferior'])
        with self.assertRaises(ValueError):summary([r],2)
        with self.assertRaises(ValueError):score({'offline':True},{})
    def test_native(self):
        from .metrics import compare
        r=score(dict(id='x',offline=False,repeat=1,counts={'total':40},native_limit=True,blocked=[],attempts=[dict(usage={'input_tokens':1},cost_micro_krw=900)],ms=20),
                dict(id='x',critical=False,approved=True,mandatory={'draft':False}))
        self.assertEqual(summary([r])['roles']['total']['conditional_hit'],1)
        self.assertEqual(compare({'astra':{'a':True},'luna':{'a':False}})['pairs']['luna']['losses'],1)

class EvidenceTests(unittest.TestCase):
    def test_shared_evidence_reproduces_csv_from_other_directory(self):
        import contextlib, csv, io, os
        from unittest.mock import patch
        from . import audit
        original=Path.cwd()
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)
            try:
                os.chdir(out)
                with patch.object(audit,'HERE',out), contextlib.redirect_stdout(io.StringIO()):
                    audit.audit()
                    audit.supervisor()
                    audit.exposure()
            finally:
                os.chdir(original)
            for name in ('blind.csv','pilot.csv','supervisor.csv'):
                def read(path):
                    with path.open(encoding='utf-8-sig',newline='') as f:
                        return list(csv.DictReader(f))
                self.assertEqual(read(out/name),read(audit.HERE/name),name)

    def test_modified_evidence_rejected(self):
        from unittest.mock import patch
        from . import audit
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)
            (out/'manifest.json').write_bytes((audit.E/'manifest.json').read_bytes())
            (out/'blind.json').write_text('{}')
            with patch.object(audit,'E',out):
                with self.assertRaisesRegex(ValueError,'evidence hash mismatch'):
                    audit.evidence('blind.json')

class MailTests(unittest.TestCase):
    def test_mail_channels_and_separation(self):
        import json
        from .runner import HERE
        cases=json.loads((HERE/'mail.json').read_text())
        inputs={e['case_id']:e['agent1_input'] for e,_ in load()}
        self.assertEqual(len(set(cases)&set(SAMPLE)),3)
        for cid,(_,title,body,checks,banned,ask) in cases.items():
            a=inputs[cid]
            self.assertEqual((a['channel'],a['subject'],a['message_text']),('email',title,body))
            self.assertFalse(any(h in json.dumps(a,ensure_ascii=False) for h in checks+[ask]))
    def test_item_and_segment(self):
        from .runner import item_counts
        events=[dict(item_id=i,schema=k) for i,k in [('a','choose_next_actions'),('b','choose_next_actions'),('a','submit_judgment')]]
        r=score(dict(id='x',offline=False,repeat=1,counts={'total':3},blocked=[],attempts=[],ms=20,
                     limit_reason='연속 실행 12회 한도에 도달했습니다.',a2_items=item_counts(events)),
                dict(id='x',critical=False,approved=True,mandatory={'draft':False}))
        s=summary([r])
        self.assertEqual((s['step_stop_rate'],s['roles']['total']['hit'],s['a2']['forced_rate']),(1,0,.5))

class ModelPolicyTests(unittest.TestCase):
    def test_only_decision_roles(self):
        from .plan import arm,comparison_arms
        plans=comparison_arms()
        self.assertEqual(len(plans),12)
        for role in ('agent1','agent2','agent3','search'):
            with self.assertRaises(ValueError):arm('luna',{role:'astra'})
        for role in ('gate','writer','supervisor'):
            self.assertEqual([r for r,m in plans[role+'-astra'].items() if m!='luna'],[role])

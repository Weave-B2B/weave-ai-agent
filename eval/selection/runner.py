"""Run from repo root via python -m eval.selection.runner. CLI has no live path."""
from contextlib import contextmanager, ExitStack
import json,time,threading,tempfile
from pathlib import Path
from collections import Counter
from unittest.mock import patch
from eval.clarifier import clients as c, weave_candidate as w
from eval.clarifier.budget import Ledger,BudgetStop
from eval.clarifier.dependencies import configure_calc_cache
from app.agents.agent2.tool_agent import ToolAgent2
from schema.schemas import Agent1Input
HERE=Path(__file__).resolve().parent
MODELS={**c.MODELS,'astra':'gpt-6.3-astra'}
RATES={'luna':.1,'terra':1,'sol':2,'astra':8}
ROLES=sorted(c.E2E_CANDIDATES)
def load():
    pool={e['case_id']:e for e in w.load_e2e_inputs()}
    for line in (HERE/'inputs.jsonl').read_text().splitlines():
        x=json.loads(line)
        e=pool[x['source']].copy()
        a=e['agent1_input'].copy()
        if x['id']!=x['source']:
            a.update(subject='변경 요청 검토',message_text=x['request'],context=dict(a['context'],case_id=x['id']))
        assert a['message_text']==x['request'] and x['mode'] in e['scenario_variants']
        a=Agent1Input.model_validate(a).model_dump(mode='json')
        yield dict(e,case_id=x['id'],agent1_input=a,input_hash=c.digest(a)),x['mode']

class Limits:
    def __init__(self,ledger,limits):
        self.ledger,self.limits=ledger,limits
        self.count=Counter()
        self.blocked=[]
        self.lock=threading.Lock()
        if any(k not in ROLES+['total'] or type(v)!=int or v<1 for k,v in limits.items()):
            raise ValueError(limits)
    def __getattr__(self,k):return getattr(self.ledger,k)
    def reserve(self,**kw):
        with self.lock:
            for k in ['total',kw['role']]:
                if self.count[k]>=self.limits.get(k,float('inf')):
                    self.blocked.append(k)
                    raise BudgetStop('experiment cap '+k)
            key=self.ledger.reserve(**kw)
            self.count.update(['total',kw['role']])
            return key

@contextmanager
def observe(events):
    # Keep evidence even when the runtime raises before returning its result.
    from app.agents.agent2 import tool_agent,agent
    original=w.e2e_dependencies
    ask=w.ObservedE2EClient.complete_structured
    def traced(self,**kw):
        events.append(dict(role=self.role,schema=kw['tool_name']))
        return ask(self,**kw)
    def logged(fn,name):
        def invoke(*a,**kw):
            item=dict(tool=name,args_hash=c.digest(str((a,kw))),status='error')
            events.append(item)
            value=fn(*a,**kw)
            item.update(status='ok',result_hash=c.digest(str(value)))
            return value
        return invoke
    @contextmanager
    def deps(*args,**kw):
        with original(*args,**kw),ExitStack() as stack:
            for module in (agent,tool_agent):
                for name in ('get_section','search_docs','list_baseline_docs'):
                    if hasattr(module,name):
                        stack.enter_context(patch.object(module,name,logged(getattr(module,name),name)))
            try:yield
            finally:events.append(dict(dependency_events=list(args[2])))
    with patch.object(w,'e2e_dependencies',deps),patch.object(w.ObservedE2EClient,'complete_structured',traced):
        yield

def run(env,mode,folder,models,limits,repeat=1,a2_steps=8,*,provider=None):
    """One isolated process at a time. provider supplied only by approved caller.
    provider = (approval_reference, shared_ledger, single_attempt_transport, api_key).
    """
    assert set(models)==set(ROLES) and set(models.values())<=set(MODELS)
    assert 1<=a2_steps<=12 and 1<=limits['total']<=40
    folder=Path(folder)
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/f"{env['case_id']}.{repeat}.json"
    calls=[]
    budget=Limits(None,limits)
    guards=[]
    with patch.dict(c.MODELS,MODELS),patch.dict(c.E2E_CANDIDATES,{r:set(MODELS) for r in ROLES}),patch.object(ToolAgent2,'max_steps',a2_steps):
        if provider is None:
            clients={r:w.E2EScriptedClient([]) for r in ROLES}
        else:
            ref,ledger,transport,key=provider
            if not ref or not isinstance(ledger,Ledger) or ledger.cap>30000_000000:
                raise BudgetStop('approval or cap')
            budget.ledger=ledger
            transport=w.Utf8CeilingTransport(transport,210000)
            clients={}
            for r,m in models.items():
                price=RATES[m]
                plan=c.AttemptPlan('selection',r,m,'30000',3000,272000,12000 if r=='agent3' else 4096,str(price),str(price*5),'1500','1.15',allow_upstream=True)
                client,guard=c.build_client(transport=transport,ledger=budget,plan=plan,traces=calls,api_key=key,approved=True,max_rate_limit_retries=0)
                clients[r]=w.PreflightCeilingClient(client,200000)
                guards.append(guard)
        row=dict(id=env['case_id'],repeat=repeat,models=models,limits=limits,a2_steps=a2_steps,mode=mode,input_hash=env['input_hash'],offline=provider is None)
        start=time.monotonic()
        row['events']=[]
        with path.open('x') as f,observe(row['events']):
            try:
                z=w.run_candidate_e2e(env,clients,search_mode=mode,approved_provider=provider is not None)
                row.update(output={k:v for k,v in z.items() if k!='trace'},sequence=[(a['role'],a['tool']) for a in z['trace']],terminal=z['terminal'])
            except Exception as exc:
                row.update(error=type(exc).__name__,terminal='blocked' if budget.blocked else 'error')
                row['detail']=str(exc)[:360] if provider is None else type(exc).__name__
                if provider is not None and not budget.blocked:raise
            finally:
                coord=row.get('output',{}).get('coordination') or {}
                reason=coord.get('hold_reason') or ''
                native='한도' in reason and '호출' in reason
                row['native_limit']=native
                row['limit_reason']=reason
                row['partial_impact']=bool(row['output'].get('impact')) if 'output' in row else None
                row.update(ms=round(1000*(time.monotonic()-start)),blocked=budget.blocked,counts=dict(budget.count),
                    attempts=[{k:t.get(k) for k in ('attempt_id','role','model','usage','latency_ms','status','cost_micro_krw')} for t in calls])
                json.dump(row,f,ensure_ascii=False,default=str)
        if any(g.failed for g in guards) and not budget.blocked:raise BudgetStop('guard failure')
        return row

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        configure_calc_cache(Path(tmp)/'cache.json')
        results=Counter()
        logs=[]
        for e,m in load():
            row=run(e,m,tmp,dict.fromkeys(ROLES,'luna'),{'total':40})
            results[row['terminal'],row.get('error')]+=1
            logs.append(dict(id=e['case_id'],terminal=row['terminal'],error=row.get('detail',''),sequence=row.get('sequence'),tools=[v.get('tool') for v in row['events'] if 'tool' in v],fault=any(t.get('status')=='controlled_fault' for v in row['events'] for t in v.get('dependency_events',[]))))
            assert not row['attempts']
        print(results)
        (HERE/'smoke.json').write_text(json.dumps(logs,ensure_ascii=False,indent=2))

"""Offline evidence and reproducible proposal. Run in this directory."""
from pathlib import Path
import json,csv,re,math
from collections import Counter
from itertools import chain
D=Path('../dataset')
O=Path('../../../../outputs')
B=O/'clarifier-blind-v0.1.0-20261216'
W=D/'clarifier_weave_candidate'
def rows(p):
    return [json.loads(s) for s in p.read_text().splitlines() if s.strip()]
def save(p,rs):
    with open(p,'w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rs[0]))
        w.writeheader()
        w.writerows(rs)
def norm(s):
    return re.sub(r'[^가-힣a-z0-9]','',s.lower())
def sim(a,b):
    def grams(s):return set(zip(s,s[1:],s[2:]))
    x,y=grams(norm(a)),grams(norm(b))
    return len(x&y)/max(1,len(x|y))
def audit():
    c=list(chain.from_iterable(rows(p) for p in sorted((D/'chain').glob('*.jsonl'))))
    dev=rows(D/'clarifier/cases.jsonl')
    pool={a['case_id']:a['agent1_input']['message_text'] for a in c}
    pool.update({a['case_id']:a['request']['message_text'] for a in rows(D/'clarifier/snapshots/inputs.jsonl')})
    print('chain',Counter(a['expected_workflow_status'] for a in c),Counter(len(a['agent1_gold']['items']) for a in c),Counter(a['new_gold_status'] for a in c))
    data=rows(B/'cases.jsonl')
    snapshots={a['case_id']:a for a in rows(B/'snapshots/inputs.jsonl')}
    print('reviews',sum(bool(x['adjudication']) for x in csv.DictReader(open(B/'review.csv'))),Counter(x['review']['status'] for x in data))
    print(Counter(x['primary_type'] for x in data),Counter(g['question_policy'] for x in data for g in x['gold_gaps']))
    report=[]
    for a in data:
        cid=a['case_id']
        x=snapshots[cid]
        s=x['request']['message_text']
        score,key=max((sim(s,v),k) for k,v in pool.items())
        r=dict(id=cid,kind=a['primary_type'],family=a['family_id'],dev_family=int(a['family_id'] in {v['family_id'] for v in dev}),chain_family=int(a['family_id'] in pool),nearest=key,jaccard=round(score,4),items=len(x['items']),fault=int(any(t['status']=='error' for t in x['tool_snapshots'])))
        for i in [1,2]:
            for m in ['B1','B3']:
                z=json.loads((O/f'clarifier-blind-eval-20261217/blind/{m}/repeat-{i}/{cid}.result.json').read_text())
                y=z['output']
                assert not any(z['upstream_model_calls'].values())
                calls=Counter(t['role'] for t in z['trace'])
                r[f'{m}_{i}_roles']=','.join(sorted(calls))
                r[f'{m}_{i}_tools']=','.join(t['tool'] for t in y['tool_events'] if 'tool' in t)
                r[f'{m}_{i}_a3']=int(bool(calls['agent3']))
                r[f'{m}_{i}_n']=len(calls)
                r[f'{m}_{i}_term']=y['terminal']
                r[f'{m}_{i}_draft']=int(bool((y['impact'] or {}).get('documents')))
                r[f'{m}_{i}_questions']=len(y['coordination']['questions'])
            r[f'split{i}']=int(any(r[f'B1_{i}_{k}']!=r[f'B3_{i}_{k}'] for k in ('term','draft','questions')))
        report.append(r)
    save('blind.csv',report)
    print({k:sum(t[k] for t in report) for k in report[0] if type(report[0][k])==int})
    print('any',sum(t['split1'] or t['split2'] for t in report),'same',sum(t['jaccard']==1 for t in report),'similar',sum(t['jaccard']>=.5 for t in report))
    for m in ['B1','B3']:
        print(m,Counter(t[f'{m}_{i}_n'] for t in report for i in (1,2)),sum(bool(t[f'{m}_{i}_tools']) for t in report for i in (1,2)))
    pilot=[]
    for p in sorted(O.glob('clarifier-weave-e2e-pilot-v3-*/cases/CL*result.json')):
        a=json.loads(p.read_text())
        u=a['usage_summary']
        pilot.append(dict(id=a['case_id'],status=a['status'],terminal=a['output']['terminal'],**{k:u[k] for k in ['attempts','input_tokens','output_tokens','cached_input_tokens']},**{k:v['attempts'] for k,v in u['by_role'].items()}))
    for a in pilot:
        for k in set().union(*pilot):a.setdefault(k,0)
    save('pilot.csv',pilot)
    print('pilot',[(k,sum(t[k] for t in pilot)) for k in pilot[0] if type(pilot[0][k])==int])
    base=sum(t['input_tokens']+5*t['output_tokens'] for t in pilot)*.001725/len(pilot)
    print('terra',base,'4model50',base*11.1*50)
if __name__=='__main__':audit()

def supervisor():
    machines={}
    for m in ('luna','terra','sol'):
        d=O/'clarifier-phase1-20261216'/'supervisor'/m
        for p in sorted(d.glob('*.result.json')):
            x=json.loads(p.read_text())
            if x.get('output') and x['output'].get('action'):
                machines.setdefault(x['case_id'],{})[m]=x
    pairs=[]
    for k,g in sorted(machines.items()):
        if len(g)!=3:continue
        pairs.append(dict(id=k,**{m:g[m]['output']['action'] for m in g},
          same_input=len({t['input_hash'] for t in g.values()})==1,
          action_split=len({t['output']['action'] for t in g.values()})>1,
          args_split=len({json.dumps([t['output']['action'],t['output']['args']],sort_keys=True) for t in g.values()})>1))
    save('supervisor.csv',pairs)
    print(len(pairs),[sum(a[k] for a in pairs) for k in ['same_input','action_split','args_split']])
if __name__=='__main__':supervisor()

def exposure():
    sources=[p for p in Path('../../app').rglob('*') if p.suffix in ('.txt','.md','.py') and 'prompt' in str(p)]
    prompts=[norm(p.read_text()) for p in sources]
    print('prompt files / embedded full requests',len(prompts),sum(any(norm(a['request']['message_text']) in s for s in prompts) for a in rows(B/'snapshots/inputs.jsonl')))
    for d in ('agent1','agent2','noisy','doc_review','contract_tests','pm_review'):
        print(d,[(str(p.relative_to(D)),len(rows(p))) for p in (D/d).rglob('*.jsonl') if 'gold' not in p.name][:10])
if __name__=='__main__':exposure()

"""Offline audit using repository-local, field-projected historical evidence."""
from pathlib import Path
import json,csv,re
from hashlib import sha256
from collections import Counter
from itertools import chain
HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
D=HERE.parent/'dataset'
E=HERE/'evidence'
W=D/'clarifier_weave_candidate'
def evidence(name):
    manifest=json.loads((E/'manifest.json').read_text())
    raw=(E/name).read_bytes()
    if sha256(raw).hexdigest()!=manifest['artifacts'][name]:
        raise ValueError(f'evidence hash mismatch: {name}')
    return json.loads(raw)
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
    blind=evidence('blind.json')
    data=blind['cases']
    print('reviews',blind['adjudicated_rows'],Counter(x['review_status'] for x in data))
    print(Counter(x['primary_type'] for x in data),Counter(g for x in data for g in x['question_policies']))
    report=[]
    for a in data:
        cid=a['case_id']
        s=a['request']
        score,key=max((sim(s,v),k) for k,v in pool.items())
        r=dict(id=cid,kind=a['primary_type'],family=a['family_id'],dev_family=int(a['family_id'] in {v['family_id'] for v in dev}),chain_family=int(a['family_id'] in pool),nearest=key,jaccard=round(score,4),items=a['item_count'],fault=int(a['fault']))
        for i in [1,2]:
            for m in ['B1','B3']:
                z=a['results'][m][str(i)]
                assert not any(z['upstream_model_calls'].values())
                calls=Counter(z['roles'])
                r[f'{m}_{i}_roles']=','.join(sorted(calls))
                r[f'{m}_{i}_tools']=','.join(z['tools'])
                r[f'{m}_{i}_a3']=int(bool(calls['agent3']))
                r[f'{m}_{i}_n']=len(calls)
                r[f'{m}_{i}_term']=z['terminal']
                r[f'{m}_{i}_draft']=int(z['documents_present'])
                r[f'{m}_{i}_questions']=z['question_count']
            r[f'split{i}']=int(any(r[f'B1_{i}_{k}']!=r[f'B3_{i}_{k}'] for k in ('term','draft','questions')))
        report.append(r)
    save(HERE/'blind.csv',report)
    print({k:sum(t[k] for t in report) for k in report[0] if type(report[0][k])==int})
    print('any',sum(t['split1'] or t['split2'] for t in report),'same',sum(t['jaccard']==1 for t in report),'similar',sum(t['jaccard']>=.5 for t in report))
    for m in ['B1','B3']:
        print(m,Counter(t[f'{m}_{i}_n'] for t in report for i in (1,2)),sum(bool(t[f'{m}_{i}_tools']) for t in report for i in (1,2)))
    pilot=[]
    for a in evidence('pilot.json'):
        u=a['usage_summary']
        pilot.append(dict(id=a['case_id'],status=a['status'],terminal=a['terminal'],**{k:u[k] for k in ['attempts','input_tokens','output_tokens','cached_input_tokens']},**{k:v['attempts'] for k,v in u['by_role'].items()}))
    for a in pilot:
        for k in set().union(*pilot):a.setdefault(k,0)
    save(HERE/'pilot.csv',pilot)
    print('pilot',[(k,sum(t[k] for t in pilot)) for k in pilot[0] if type(pilot[0][k])==int])
    base=sum(t['input_tokens']+5*t['output_tokens'] for t in pilot)*.001725/len(pilot)
    print('terra',base,'4model50',base*11.1*50)

def supervisor():
    machines={}
    for x in evidence('supervisor.json'):
        machines.setdefault(x['case_id'],{})[x['model']]=x
    pairs=[]
    for k,g in sorted(machines.items()):
        if len(g)!=3:continue
        pairs.append(dict(id=k,**{m:g[m]['output']['action'] for m in g},
          same_input=len({t['input_hash'] for t in g.values()})==1,
          action_split=len({t['output']['action'] for t in g.values()})>1,
          args_split=len({json.dumps([t['output']['action'],t['output']['args']],sort_keys=True) for t in g.values()})>1))
    save(HERE/'supervisor.csv',pairs)
    print(len(pairs),[sum(a[k] for a in pairs) for k in ['same_input','action_split','args_split']])

def exposure():
    sources=[p for p in (ROOT/'app').rglob('*') if p.suffix in ('.txt','.md','.py') and 'prompt' in str(p)]
    prompts=[norm(p.read_text()) for p in sources]
    print('prompt files / embedded full requests',len(prompts),sum(any(norm(a['request']) in s for s in prompts) for a in evidence('blind.json')['cases']))
    for d in ('agent1','agent2','noisy','doc_review','contract_tests','pm_review'):
        print(d,[(str(p.relative_to(D)),len(rows(p))) for p in (D/d).rglob('*.jsonl') if 'gold' not in p.name][:10])
if __name__=='__main__':
    audit()
    supervisor()
    exposure()

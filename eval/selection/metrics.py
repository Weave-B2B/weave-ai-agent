"""Independent first runs for matched inference. Review labels kept outside prompts."""
from collections import defaultdict
from statistics import mean
from math import ceil
from functools import lru_cache
from scipy.stats import beta,binom,binomtest
import json
def paired(a,b,margin=None):
    if not a or a.keys()!=b.keys() or any(type(x)!=bool for x in [*a.values(),*b.values()]):
        raise ValueError('complete paired binary labels required')
    n=len(a)
    w=sum(a[i] and not b[i] for i in a)
    l=sum(b[i] and not a[i] for i in a)
    def cp(k):
        return (0 if not k else beta.ppf(.0125,k,n-k+1),
                1 if k==n else beta.ppf(.9875,k+1,n-k))
    lo,hi=cp(w)[0]-cp(l)[1],cp(w)[1]-cp(l)[0]
    return dict(n=n,wins=w,losses=l,split=(w+l)/n,difference=(w-l)/n,ci95=[float(lo),float(hi)],
                noninferior=None if margin is None else bool(lo>-margin))
@lru_cache(None)
def reject(n):
    return [k for k in range(n+1) if binomtest(k,n).pvalue<=.05]
def mde(n,q):
    # Conditional exact McNemar test averaged over number of discordant pairs.
    import numpy as np
    pairs=[(m,k) for m in range(1,n+1) for k in reject(m)]
    m,k=np.array(pairs).T
    wt=binom.pmf(m,n,q)
    def power(d):return float(wt@binom.pmf(k,m,(1+d/q)/2))
    if power(q)<.8:return None
    lo,hi=0,q
    for _ in range(30):
        mid=(lo+hi)/2
        if power(mid)>=.8:hi=mid
        else:lo=mid
    return round(hi,5)
def infra(row):
    """모델 성능과 무관한 중단(미확정 비용, 예산, 제공자 장애, 평가 환경 오류). 성공률 분모에서 빼고 따로 센다."""
    return bool((row.get('stop') or {}).get('infra'))
def score(row,review):
    if infra(row):raise ValueError('infra stop')
    if row['offline'] or review.get('approved') is not True or row['id']!=review['id']:
        raise ValueError('not eligible')
    checks=review['mandatory']
    if not checks or any(type(x)!=bool for x in [*checks.values(),review['critical']]):
        raise ValueError('incomplete review')
    if any(t['cost_micro_krw'] is None or not t['usage'] for t in row['attempts']):
        raise ValueError('unsettled')
    out=row.get('output',{})
    critical=review['critical']
    step_stop='연속 실행 12회 한도' in row.get('limit_reason','')
    kind=(row.get('stop') or {}).get('kind')
    hits=list(set(row['blocked']+(['total'] if row.get('native_limit') else [])+
                  (['supervisor_steps'] if step_stop else [])))
    items=list(row.get('a2_items',{}).values())
    return dict(id=row['id'],repeat=row['repeat'],calls=row['counts'],hit=hits,
        items=items,stop_steps=step_stop,stop=kind,
        ok=all(checks.values()) and not critical and not row.get('error') and not out.get('document_stage_error'),
        cost=sum(t['cost_micro_krw'] for t in row['attempts'])/1e6,critical=critical,ms=row['ms'],
        route=review.get('route'),tools=review.get('tools'),duplicates=review.get('duplicates'),eligible=review.get('eligible'))
def summary(rs,k=1):
    groups=defaultdict(dict)
    for r in rs:
        if r['repeat'] in groups[r['id']]:raise ValueError('duplicate run')
        groups[r['id']][r['repeat']]=r
    if not rs or any(set(g)!=set(range(1,k+1)) for g in groups.values()):raise ValueError('missing repeats')
    n=sum(r['ok'] for r in rs)
    def avg(key):
        vals=[r[key] for r in rs if r[key]!=None]
        return [mean(vals) if vals else None,len(vals)]
    def pct(xs):return [sorted(xs)[ceil(len(xs)*p)-1] for p in (.5,.95)] if xs else None
    eligible=[r for r in rs if r['eligible'] and r['duplicates'] is not None]
    roles=['total','supervisor','agent1','agent2','agent3','gate','writer','search']
    res=dict(n=len(rs),success=mean(r['ok'] for r in rs),critical=mean(r['critical'] for r in rs),
        cost_success=sum(r['cost'] for r in rs)/n if n else None,latency=pct([r['ms'] for r in rs]),
        pass_all=mean(all(r['ok'] for r in g.values()) for g in groups.values()),
        routing=avg('route'),tools=avg('tools'),duplicate=sum(r['duplicates'] for r in eligible)/sum(r['eligible'] for r in eligible) if eligible else None,
        hit=mean(bool(r['hit']) for r in rs),roles={})
    for name in roles:
        xs=[r['calls'].get(name,0) for r in rs]
        res['roles'][name]=dict(all=pct(xs),active=pct([x for x in xs if x]),active_n=sum(bool(x) for x in xs),
            hit=mean(name in r['hit'] for r in rs),
            conditional_hit=mean(name in r['hit'] for r,x in zip(rs,xs) if x) if any(xs) else None,
            retained={L:mean(r['ok'] and x<=L for r,x in zip(rs,xs)) for L in range(1,41)})
    items=[v for r in rs for v in r.get('items',[])]
    res['a2']=dict(items=len(items),
        steps=pct([v.get('choose_next_actions',0)+v.get('choose_next_action',0) for v in items]),
        search=pct([v.get('search_docs',0) for v in items]),
        read=pct([v.get('get_section',0) for v in items]),
        forced_rate=mean(bool(v.get('submit_judgment')) for v in items) if items else None)
    res['step_stop_rate']=mean(r.get('stop_steps',False) for r in rs)
    return res
def compare(arms,reference='astra',margin=None):
    """First runs only, keyed by case, input hash, scenario."""
    b=arms[reference]
    return dict(pairs={name:paired(a,b,margin) for name,a in arms.items() if name!=reference},
                unanimous_pass=mean(all(a[i] for a in arms.values()) for i in b),
                unanimous_fail=mean(not any(a[i] for a in arms.values()) for i in b))

def disagreement(a,b):
    """같은 사례에서 결과가 달라진 비율."""
    return mean(a[i]!=b[i] for i in a)
def contrast(base,candidate,margin=None):
    """기준과 후보의 사례별 비교. base·candidate = {회차: {사례: 성공 여부}}.

    추론은 1회차끼리만 한다. 같은 모델을 다시 돌린 차이(rerun)를 함께 보여, 모델 차이가 그보다 큰지 판단하게 한다.
    허용 손실(margin)은 사용자가 정한 값이 있을 때만 넣는다. 없으면 비열등 판정을 하지 않는다.
    """
    from itertools import combinations
    def rerun(runs):
        xs=[disagreement(x,y) for x,y in combinations(runs.values(),2)]
        return mean(xs) if xs else None
    cross=[disagreement(x,y) for x in base.values() for y in candidate.values()]
    return dict(first=paired(candidate[1],base[1],margin),between=mean(cross),rerun_base=rerun(base),rerun_candidate=rerun(candidate),
                pass_all={'base':mean(all(r[i] for r in base.values()) for i in base[1]),
                          'candidate':mean(all(r[i] for r in candidate.values()) for i in candidate[1])})
def limit_table(rows,role='total'):
    """로그 분석. 실제 사용 호출 수로, 더 낮은 한도였다면 멈췄을 비율을 센다. 다시 실행한 결과가 아니다."""
    xs=[r['calls'].get(role,0) for r in rows]
    return {L:dict(would_stop=mean(x>L for x in xs),ok_kept=mean(r['ok'] and x<=L for r,x in zip(rows,xs))) for L in sorted({*xs,20,30,40})}


if __name__=='__main__':
    for q in (.1,.2,.3,.5,1):print(q,mde(50,q))
    print(paired(dict.fromkeys(range(50),True),dict.fromkeys(range(50),True)))

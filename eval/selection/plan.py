"""No provider constructed here. Use one fresh folder per arm."""
import json
from pathlib import Path
from .runner import load,ROLES,run,HERE,configure_calc_cache
from .metrics import score,summary,paired
from .audit import save
SAMPLE=['CL-WV-CAND-'+s for s in ('01','05','07','09','14','17')]+['NEW-30','NEW-32','NEW-36','NEW-47']
def arm(model,overrides=None):
    return {**dict.fromkeys(ROLES,model),**(overrides or {})}
def execute(folder,models,ids=SAMPLE,limits=None,k=1,provider=None,a2_steps=8):
    folder=Path(folder)
    pool={e['case_id']:(e,m) for e,m in load()}
    if not ids or len(set(ids))!=len(ids) or not set(ids)<=pool.keys() or k<1:raise ValueError('sample')
    folder.mkdir(parents=True,exist_ok=False)
    configure_calc_cache(folder/'backend-calc-cache.json')
    for i in range(1,k+1):
        for case in ids:
            run(*pool[case],folder,models,limits or {'total':40},repeat=i,a2_steps=a2_steps,provider=provider)
def read_arm(folder,reviews,ids=SAMPLE,k=1):
    scored=[]
    configs=set()
    first={}
    for cid in ids:
        for j in range(1,k+1):
            p=f'{cid}.{j}.json'
            row=json.loads((Path(folder)/p).read_text())
            if (cid,j)!=(row['id'],row['repeat']):raise ValueError('run mismatch')
            configs.add(json.dumps([row['models'],row['limits'],row['a2_steps']],sort_keys=True))
            label=reviews[p]
            if label['repeat']!=j or label['input_hash']!=row['input_hash']:raise ValueError('review mismatch')
            r=score(row,label)
            scored.append(r)
            if j==1:first[(cid,row['input_hash'],row['mode'])]=r['ok']
    if len(configs)!=1:raise ValueError('mixed conditions')
    return summary(scored,k),first
if __name__=='__main__':
    cols='그룹 사례수 성공수 성공률 치명오류수 치명오류율 총원 성공당원 지연P50ms 지연P95ms 전체호출P50 전체호출P95 경로정확도 도구정확도 중복률 k 모두성공률 Astra대비승 패 불일치율 차이pp CI하한 CI상한 허용손실 판정'.split()
    save(HERE/'models.csv',[dict.fromkeys(cols,'')|{'그룹':m} for m in ['Luna','Terra','Sol','Astra','조합A','조합B']])
    save(HERE/'limits.csv',[dict.fromkeys('구분 역할 한도 n 활성n 호출P50 호출P95 성공보존율 실측성공률 차단률 대기 오류 부분결과 치명오류율 비용원'.split(),'')|{'구분':kind,'역할':r} for kind in ('로그','재실행') for r in ['total',*ROLES,'A2 steps/item','A3 probe']])

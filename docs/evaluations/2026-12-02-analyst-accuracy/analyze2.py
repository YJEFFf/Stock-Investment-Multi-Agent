import json, collections, numpy as np
exec(open("analyze.py").read().split("res={")[0])  # reuse loaders + fwd
A=["chart","news","disclosure"]
# cross-sectional relative return: minus same-day median of all candidates
for k in K:
    byd=collections.defaultdict(list)
    for r in op:
        if r["fwd"][k] is not None: byd[r["day"]].append(r["fwd"][k])
    med={d:np.median(v) for d,v in byd.items()}
    for r in op: r.setdefault("rel",{})[k]=None if r["fwd"][k] is None else r["fwd"][k]-med[r["day"]]
out={}
for a in A:
    o={}
    for k in K:
        pr=[(r["op"][a]["s"],r["rel"][k]) for r in op if a in r["op"] and r["rel"][k] is not None]
        nz=[(s,y) for s,y in pr if s!=0]
        bull=[y for s,y in pr if s>0]; bear=[y for s,y in pr if s<0]
        sb=[y for s,y in pr if s>=0.5]; sbe=[y for s,y in pr if s<=-0.5]
        o[k]=dict(hit=np.mean([(s>0)==(y>0) for s,y in nz]),n=len(nz),
                  bull_hit=np.mean([y>0 for y in bull]),n_bull=len(bull),bull_rel=np.mean(bull),
                  bear_hit=np.mean([y<0 for y in bear]) if bear else None,n_bear=len(bear),bear_rel=np.mean(bear) if bear else None,
                  sbull_hit=np.mean([y>0 for y in sb]) if sb else None,n_sbull=len(sb),sbull_rel=np.mean(sb) if sb else None,
                  sbear_hit=np.mean([y<0 for y in sbe]) if sbe else None,n_sbear=len(sbe),sbear_rel=np.mean(sbe) if sbe else None)
    out[a]=o
for k in K:
    b=[r["rel"][k] for r in op if r["action"]=="BUY" and r["rel"][k] is not None]
    ap=[r["rel"][k] for r in op if r["approved"] and r["rel"][k] is not None]
    out.setdefault("manager",{})[k]=dict(buy_hit=np.mean([y>0 for y in b]),n=len(b),buy_rel=np.mean(b),appr_hit=np.mean([y>0 for y in ap]),n_appr=len(ap),appr_rel=np.mean(ap))
# chart score by momentum quintile: does chart add anything beyond momentum?
print(json.dumps(out,indent=1,default=lambda x:round(float(x),4)))
# median abs cross-sectional excess for scale
print("days with all opinions:",sorted({r["day"] for r in op}))

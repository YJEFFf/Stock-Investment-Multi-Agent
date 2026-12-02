import json, collections, math
import numpy as np
from scipy import stats
P={}
import glob,os
for f in glob.glob("prices/*.json"):
    P[os.path.basename(f)[:-5]]={b["date"]:b for b in json.load(open(f))}
idx=P["KPI200"]; days=sorted(idx)
def fwd(t,d,k):
    if d not in days or t not in P or d not in P[t]: return None
    i=days.index(d)
    if i+k>=len(days): return None
    e=days[i+k]
    if e not in P[t]: return None
    s=P[t][e]["close"]/P[t][d]["open"]-1; m=idx[e]["close"]/idx[d]["open"]-1
    return s-m
def mom20(t,d):
    i=days.index(d)
    a,b=days[i-20],days[i-1]
    if a not in P[t] or b not in P[t]: return None
    return P[t][b]["close"]/P[t][a]["close"]-1-(idx[b]["close"]/idx[a]["close"]-1)
rows=[json.loads(l) for l in open("sima_opinions.jsonl")]
op=[r for r in rows if r["op"]]
A=["chart","news","disclosure"]
K=[5,10,20]
for r in op:
    r["fwd"]={k:fwd(r["ticker"],r["day"],k) for k in K}
    r["mom"]=mom20(r["ticker"],r["day"])
res={"period":[min(r["day"] for r in op),max(r["day"] for r in op)],"n_rows":len(op),"n_days":len({r["day"] for r in op})}
# base rate
res["base"]={k:{"n":sum(r["fwd"][k] is not None for r in op),"pos_rate":np.mean([r["fwd"][k]>0 for r in op if r["fwd"][k] is not None])} for k in K}
per={}
for a in A:
    sub=[r for r in op if a in r["op"]]
    s=np.array([r["op"][a]["s"] for r in sub]); c=np.array([r["op"][a]["c"] for r in sub])
    d={"n":len(sub),"mean_score":s.mean(),"bull":float((s>0).mean()),"bear":float((s<0).mean()),"zero":float((s==0).mean()),"mean_conf":c.mean()}
    mm=[(r["op"][a]["s"],r["mom"]) for r in sub if r["mom"] is not None]
    d["rho_momentum"]=stats.spearmanr(*zip(*mm))[0]
    for k in K:
        pr=[(r["op"][a]["s"],r["op"][a]["c"],r["fwd"][k],r["day"]) for r in sub if r["fwd"][k] is not None]
        nz=[(x,y) for x,_,y,_ in pr if x!=0]
        hit=np.mean([(x>0)==(y>0) for x,y in nz])
        bull=[y for x,_,y,_ in pr if x>0]; bear=[y for x,_,y,_ in pr if x<0]
        sb=[y for x,_,y,_ in pr if x>=0.5]; sbe=[y for x,_,y,_ in pr if x<=-0.5]
        hc=[(x,y) for x,cc,y,_ in pr if x!=0 and cc>=0.7]; lc=[(x,y) for x,cc,y,_ in pr if x!=0 and cc<0.7]
        byday=collections.defaultdict(list)
        for x,_,y,dd in pr: byday[dd].append((x,y))
        ics=[stats.spearmanr(*zip(*v))[0] for v in byday.values() if len(v)>=10 and len({x for x,_ in v})>1]
        ics=[i for i in ics if not math.isnan(i)]
        d[f"k{k}"]={"n":len(pr),"hit_dir":hit,"n_dir":len(nz),
            "bull_pos_rate":np.mean([y>0 for y in bull]) if bull else None,"bull_mean_ex":np.mean(bull) if bull else None,"n_bull":len(bull),
            "bear_neg_rate":np.mean([y<0 for y in bear]) if bear else None,"bear_mean_ex":np.mean(bear) if bear else None,"n_bear":len(bear),
            "strong_bull_pos_rate":np.mean([y>0 for y in sb]) if sb else None,"strong_bull_mean_ex":np.mean(sb) if sb else None,"n_strong_bull":len(sb),
            "strong_bear_neg_rate":np.mean([y<0 for y in sbe]) if sbe else None,"strong_bear_mean_ex":np.mean(sbe) if sbe else None,"n_strong_bear":len(sbe),
            "hit_hiconf":np.mean([(x>0)==(y>0) for x,y in hc]) if hc else None,"n_hiconf":len(hc),
            "hit_loconf":np.mean([(x>0)==(y>0) for x,y in lc]) if lc else None,"n_loconf":len(lc),
            "ic_mean":np.mean(ics),"ic_t":np.mean(ics)/np.std(ics,ddof=1)*math.sqrt(len(ics)),"ic_days":len(ics),"ic_pos_days":sum(i>0 for i in ics)}
    per[a]=d
res["per"]=per
# decision weight: logistic regression on z-scored scores (rows with all three)
full=[r for r in op if all(a in r["op"] for a in A)]
X=np.array([[r["op"][a]["s"] for a in A] for r in full]); y=np.array([r["action"]=="BUY" for r in full],float)
Z=(X-X.mean(0))/X.std(0); Zb=np.c_[np.ones(len(Z)),Z]
w=np.zeros(4)
for _ in range(50):
    p=1/(1+np.exp(-Zb@w)); H=Zb.T@(Zb*(p*(1-p))[:,None])+1e-6*np.eye(4); w+=np.linalg.solve(H,Zb.T@(y-p))
res["logit"]={"n":len(full),"n_buy":int(y.sum()),"coef":dict(zip(A,w[1:])),"share":dict(zip(A,np.abs(w[1:])/np.abs(w[1:]).sum()))}
res["corr_scores"]=np.corrcoef(X.T).tolist()
res["buy_vs_hold_mean"]={a:{"buy":X[y==1,i].mean(),"hold":X[y==0,i].mean()} for i,a in enumerate(A)}
# when one analyst is negative, how often BUY
res["buy_when_neg"]={a:{"n_neg":int((X[:,i]<0).sum()),"buy_rate_neg":float(y[X[:,i]<0].mean()) if (X[:,i]<0).any() else None,"buy_rate_pos":float(y[X[:,i]>0].mean())} for i,a in enumerate(A)}
# combined avg score & manager decision
dec={}
for k in K:
    b=[r["fwd"][k] for r in op if r["action"]=="BUY" and r["fwd"][k] is not None]
    ap=[r["fwd"][k] for r in op if r["approved"] and r["fwd"][k] is not None]
    h=[r["fwd"][k] for r in op if r["action"]=="HOLD" and r["fwd"][k] is not None]
    av=[(r["avg_score"],r["fwd"][k]) for r in op if r["fwd"][k] is not None]
    dec[f"k{k}"]={"buy_n":len(b),"buy_pos":np.mean([x>0 for x in b]),"buy_mean":np.mean(b),"approved_n":len(ap),"approved_pos":np.mean([x>0 for x in ap]) if ap else None,"approved_mean":np.mean(ap) if ap else None,
                  "hold_n":len(h),"hold_pos":np.mean([x>0 for x in h]),"hold_mean":np.mean(h),"avg_score_rho":stats.spearmanr(*zip(*av))[0]}
res["decision"]=dec
# Trades (Aug-Dec): per ticker realized outcome incl. today's close for remaining
tj=[json.loads(l) for l in open("trade_journal.jsonl")]
st=json.load(open("exit_only_state.json"))
trades=collections.OrderedDict()
for e in tj:
    if e["event"]=="buy":
        t=trades.setdefault(e["ticker"],{"ticker":e["ticker"],"cost":0,"qty":0,"proceeds":0,"day":e["day"],"scores":None,"model":None})
        t["cost"]+=e["quantity"]*e["entry_price"]; t["qty"]+=e["quantity"]
        if t["scores"] is None:
            t["scores"]={i["agent"]:i["score"] for i in e["decision"]["inputs"]}
            t["prompts"]={i["agent"]:(i.get("evidence") or [""])[0] for i in e["decision"]["inputs"]}
    elif e["event"]=="sell":
        t=trades[e["ticker"]]; t["proceeds"]+=e["sell_amount"]; t["qty"]-=e["shares_sold"]
for s in st["sales"]:
    t=trades[s["ticker"]]; t["proceeds"]+=s["sell_amount"]; t["qty"]-=s["shares_sold"]
for p in st["portfolio"]["positions"]:
    t=trades[p["ticker"]]; assert t["qty"]==p["quantity"],(p["ticker"],t["qty"],p["quantity"]); t["proceeds"]+=p["quantity"]*st["quotes"][p["ticker"]]["price"]; t["qty"]=0
for t in trades.values():
    assert t["qty"]==0, t
    t["ret"]=t["proceeds"]/t["cost"]-1
tr=list(trades.values())
res["trades"]={"n":len(tr),"win":np.mean([t["ret"]>0 for t in tr]),"mean_ret":np.mean([t["ret"] for t in tr]),"median_ret":np.median([t["ret"] for t in tr])}
tw={}
for a in A:
    pts=[(t["scores"][a],t["ret"]) for t in tr if a in t["scores"]]
    hi=[r for s,r in pts if s>=np.median([s for s,_ in pts])]; lo=[r for s,r in pts if s<np.median([s for s,_ in pts])]
    tw[a]={"n":len(pts),"mean_score":np.mean([s for s,_ in pts]),"rho":stats.spearmanr(*zip(*pts))[0],
           "bull_n":sum(s>0 for s,_ in pts),"bull_win":np.mean([r>0 for s,r in pts if s>0]) if any(s>0 for s,_ in pts) else None,
           "nonbull_n":sum(s<=0 for s,_ in pts),"nonbull_win":np.mean([r>0 for s,r in pts if s<=0]) if any(s<=0 for s,_ in pts) else None,
           "top_half_mean":np.mean(hi),"bottom_half_mean":np.mean(lo)}
res["trade_by_analyst"]=tw
res["trade_list"]=[{k:t[k] for k in ("ticker","day","scores","ret")} for t in tr]
json.dump(res,open("result.json","w"),ensure_ascii=False,indent=1,default=float)
print(json.dumps({k:v for k,v in res.items() if k!="trade_list"},ensure_ascii=False,indent=1,default=lambda x:round(float(x),4)))

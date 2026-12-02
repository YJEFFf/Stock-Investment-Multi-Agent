import json, collections, numpy as np
from scipy import stats
exec(open("analyze2.py").read().split("out={}")[0])
for a in ["chart","news","disclosure"]:
  for thr in (0.5,):
    for k in (5,10):
        sb=[(r["day"],r["ticker"],r["rel"][k]) for r in op if a in r["op"] and r["op"][a]["s"]>=thr and r["rel"][k] is not None]
        sbe=[(r["day"],r["ticker"],r["rel"][k]) for r in op if a in r["op"] and r["op"][a]["s"]<=-thr and r["rel"][k] is not None]
        def clus(v,sign):
            byd=collections.defaultdict(list)
            for d,t,y in v: byd[d].append((y*sign)>0)
            m=[np.mean(x) for x in byd.values()]
            return len(v),len({t for _,t,_ in v}),len(byd),round(np.mean([ (y*sign)>0 for _,_,y in v]),3),round(stats.ttest_1samp(m,0.5).pvalue,4) if len(m)>2 else None
        print(a,k,"strong_bull(n,tickers,days,hit,p_dayclustered)",clus(sb,1),"strong_bear",clus(sbe,-1))
# disclosure: how many strong opinions per ticker (repeats)
c=collections.Counter(r["ticker"] for r in op if r["op"].get("disclosure",{}).get("s",0)>=0.5)
print(c.most_common(8))
# disclosure score distribution
s=[r["op"]["disclosure"]["s"] for r in op if "disclosure" in r["op"]]
print(np.histogram(s,bins=[-1,-0.5,-0.2,-0.0001,0.0001,0.2,0.5,1.01]))

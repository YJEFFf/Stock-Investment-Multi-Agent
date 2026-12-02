import json, re, sys, time, urllib.request, urllib.parse
from pathlib import Path
rows=[json.loads(l) for l in open("sima_opinions.jsonl")]
tickers=sorted({r["ticker"] for r in rows} | {json.loads(l)["ticker"] for l in open("trade_journal.jsonl")})
tickers.append("KPI200")
out=Path("prices"); out.mkdir(exist_ok=True)
pat=re.compile(r'data="([^"]+)"')
for t in tickers:
    f=out/f"{t}.json"
    if f.exists(): continue
    q=urllib.parse.urlencode({"symbol":t,"timeframe":"day","count":200,"requestType":0})
    req=urllib.request.Request("https://fchart.stock.naver.com/sise.nhn?"+q, headers={"User-Agent":"Mozilla/5.0"})
    txt=urllib.request.urlopen(req,timeout=15).read().decode("euc-kr","replace")
    bars=[]
    for d in pat.findall(txt):
        p=d.split("|"); bars.append({"date":f"{p[0][:4]}-{p[0][4:6]}-{p[0][6:]}","open":float(p[1]),"high":float(p[2]),"low":float(p[3]),"close":float(p[4]),"volume":float(p[5])})
    f.write_text(json.dumps(bars)); time.sleep(0.15)
print(len(tickers), "tickers")

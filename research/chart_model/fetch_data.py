"""Build the research price dataset: KOSPI/KOSDAQ common stocks incl. delisted, Naver adjusted daily bars.

Universe: KIND listed-company list (current) + KIND delisting list since 2014-02 (KONEX excluded).
SPACs and REITs are dropped by name. Resumable: one CSV per ticker under data/raw/.
No credentials, no model calls. See docs/evaluations/2026-12-03-chart-model-preregistration.md.
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
UA = {"User-Agent": "Mozilla/5.0"}
EXCLUDE = re.compile(r"스팩|리츠|SPAC", re.I)


def _get(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
    return urllib.request.urlopen(req, timeout=30).read()


def universe():
    html = _get("https://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13").decode("euc-kr", "replace")
    listed = []
    for row in re.findall(r"<tr>(.*?)</tr>", html, re.S)[1:]:
        cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) >= 3 and cells[1] in ("유가", "유가증권", "코스닥"):
            cells[1] = "유가증권" if cells[1] == "유가" else cells[1]
            listed.append({"ticker": cells[2], "name": cells[0], "market": cells[1], "status": "listed"})
    form = urllib.parse.urlencode({"method": "searchDelCompanySub", "currentPageSize": "5000", "pageIndex": "1",
                                   "orderMode": "2", "orderStat": "D", "marketType": "", "searchCorpName": "",
                                   "fromDate": "2014-01-01", "toDate": "2026-12-31"}).encode()
    html = _get("https://kind.krx.co.kr/investwarn/delcompany.do", form,
                {"Referer": "https://kind.krx.co.kr/investwarn/delcompany.do?method=searchDelCompanyMain"}).decode("utf-8", "replace")
    delisted = [{"ticker": code + "0", "name": name, "market": market, "status": "delisted", "delisted_on": day, "reason": reason.strip()}
                for market, code, name, day, reason in re.findall(
                    r"alt='(코스닥|유가증권|코넥스)'.*?companysummary_open\('(\w+)'\).*?title='([^']*)'.*?"
                    r"<td class=\"txc\">([\d-]+)</td>\s*<td>([^<]*)</td>", html, re.S)
                if market != "코넥스"]
    rows = {r["ticker"]: r for r in delisted}
    rows.update({r["ticker"]: r for r in listed})  # A code reused by a relisted company keeps its current entry.
    return [r for r in rows.values() if not EXCLUDE.search(r["name"])]


def bars(ticker):
    q = urllib.parse.urlencode({"symbol": ticker, "timeframe": "day", "count": 3200, "requestType": 0})
    text = _get("https://fchart.stock.naver.com/sise.nhn?" + q).decode("euc-kr", "replace")
    return re.findall(r'data="([^"]+)"', text)


def main():
    raw = DATA / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    path = DATA / "universe.json"
    if not path.exists():
        path.write_text(json.dumps(universe(), ensure_ascii=False, indent=1))
    rows = json.loads(path.read_text())
    empty = []
    for i, r in enumerate(rows):
        out = raw / f"{r['ticker']}.csv"
        if out.exists():
            continue
        for attempt in range(3):  # Retries are for network failures only.
            try:
                data = bars(r["ticker"])
                break
            except Exception as error:  # noqa: BLE001
                print("retry", r["ticker"], error, file=sys.stderr)
                time.sleep(2 * (attempt + 1))
        else:
            continue
        if not data:
            empty.append(r["ticker"])
        out.write_text("date|open|high|low|close|volume\n" + "\n".join(data) + ("\n" if data else ""))
        if i % 200 == 0:
            print(i, len(rows), flush=True)
        time.sleep(0.12)
    (DATA / "empty.json").write_text(json.dumps(empty))
    print("done", len(rows), "empty", len(empty))


if __name__ == "__main__":
    main()

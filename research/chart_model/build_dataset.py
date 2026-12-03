"""Samples, labels, A features and A' raw windows from data/raw. Rules: the pre-registration doc.

Every sample is one (ticker, D). Inputs use only the 60 bars ending at D. Pivots need two bars
on each side, so a pivot at i counts only when i <= D-2 (confirmed by D).
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view as windows

DATA = Path(__file__).resolve().parent / "data"
W, H = 60, 10
MIN_TURNOVER, MIN_PRICE = 1e9, 1000
FIRST_DAY = 20141201  # The delisting list starts in 2014-02; earlier dates would only contain survivors.


def load():
    meta = {r["ticker"]: r for r in json.loads((DATA / "universe.json").read_text())}
    out = {}
    for path in sorted((DATA / "raw").glob("*.csv")):
        df = pd.read_csv(path, sep="|")
        if len(df) >= W + H + 2:
            out[path.stem] = df
    return meta, out


def pivots(high, low):
    """Order-2 pivots, confirmed two bars later."""
    n = len(high)
    ph = np.zeros(n, bool)
    pl = np.zeros(n, bool)
    if n >= 5:
        hw, lw = windows(high, 5), windows(low, 5)
        ph[2:-2] = (hw[:, 2] == hw.max(1)) & (hw[:, 2] > 0)
        pl[2:-2] = (lw[:, 2] == lw.min(1)) & (lw[:, 2] > 0)
    return ph, pl


def last_two(mask):
    """Positions of the last and second-last True per row (-1 when absent)."""
    pos = np.where(mask, np.arange(mask.shape[1]), -1)
    last = pos.max(1)
    pos2 = np.where(pos == last[:, None], -1, pos)
    return last, pos2.max(1)


def line_features(levels, mask, close, kind):
    """Trendline through the last two confirmed pivots: slope (%/day) and close vs line at D."""
    n = mask.shape[0]
    a, b = last_two(mask)
    ok = (a >= 0) & (b >= 0)
    rows = np.arange(n)
    ya, yb = levels[rows, np.maximum(a, 0)], levels[rows, np.maximum(b, 0)]
    slope = np.where(ok, (ya - yb) / np.maximum(a - b, 1), np.nan)
    at_d = ya + slope * (W - 1 - a)
    with np.errstate(all="ignore"):
        gap = np.where(at_d > 0, close / at_d - 1, np.nan)
    return {f"{kind}_slope": slope / close, f"{kind}_gap": np.clip(gap, -1, 5)}


def level_features(levels, mask, close, kind):
    """Nearest confirmed pivot level above (resistance) or below (support), and how many pivots touch it (±2%)."""
    lv = np.where(mask, levels, np.nan)
    side = lv > close[:, None] if kind == "res" else lv < close[:, None]
    cand = np.where(side, lv, np.nan)
    with np.errstate(all="ignore"):
        nearest = np.nanmin(cand, 1) if kind == "res" else np.nanmax(cand, 1)
        touches = np.nansum(np.abs(lv / nearest[:, None] - 1) <= 0.02, 1).astype(float)
    touches[np.isnan(nearest)] = 0
    return {f"{kind}_dist": nearest / close - 1, f"{kind}_touch": touches}


def ticker_samples(df, delisted, last_day):
    o, h, l, c, v = (df[k].to_numpy(float) for k in ("open", "high", "low", "close", "volume"))
    dates = df["date"].to_numpy(int)
    n = len(df)
    valid = (o > 0) & (h > 0) & (l > 0) & (v > 0)
    turnover = c * v
    t20 = pd.Series(turnover).rolling(20).mean().to_numpy()
    run = pd.Series(valid.astype(int)).rolling(W).sum().to_numpy()
    idx = np.arange(n)
    ok = (run == W) & (t20 >= MIN_TURNOVER) & (c >= MIN_PRICE) & (idx + 1 < n) & (dates >= FIRST_DAY)
    ok[ok] &= o[idx[ok] + 1] > 0  # Halted next morning: no entry possible.
    exit_idx = idx + H
    if delisted:
        exit_idx = np.minimum(exit_idx, n - 1)
    else:
        ok &= exit_idx < n
    ok &= dates[np.minimum(exit_idx, n - 1)] <= last_day
    sel = idx[ok]
    if not len(sel):
        return None
    r = c[np.minimum(exit_idx[sel], n - 1)] / o[sel + 1] - 1

    # A features from the same 60-bar window.
    cw, hw, lw, vw, ow = (windows(x, W)[sel - W + 1] for x in (c, h, l, v, o))
    close = c[sel]
    ret = lambda k: close / cw[:, W - 1 - k] - 1  # noqa: E731
    logr = np.diff(np.log(cw), axis=1)
    ma5, ma20, ma60 = cw[:, -5:].mean(1), cw[:, -20:].mean(1), cw.mean(1)
    ma20_prev = cw[:, -25:-5].mean(1)
    gain = np.clip(np.diff(cw[:, -15:], axis=1), 0, None).mean(1)
    loss = np.clip(-np.diff(cw[:, -15:], axis=1), 0, None).mean(1)
    rng_hi, rng_lo = hw.max(1), lw.min(1)
    span = hw[:, -5:] - lw[:, -5:]
    body = np.where(span > 0, (cw[:, -5:] - ow[:, -5:]) / np.where(span > 0, span, 1), 0.0)
    feats = {
        "r1": ret(1), "r5": ret(5), "r10": ret(10), "r20": ret(20), "r59": ret(59),
        "vol20": logr[:, -20:].std(1), "vol59": logr.std(1),
        "ma5_gap": close / ma5 - 1, "ma20_gap": close / ma20 - 1, "ma60_gap": close / ma60 - 1,
        "ma20_slope": ma20 / ma20_prev - 1, "ma5_20": ma5 / ma20 - 1, "ma20_60": ma20 / ma60 - 1,
        "rsi14": gain / np.maximum(gain + loss, 1e-12),
        "vratio5": vw[:, -5:].mean(1) / vw.mean(1), "vratio20": vw[:, -20:].mean(1) / vw.mean(1),
        "log_turnover": np.log(t20[sel]),
        "pos60": (close - rng_lo) / np.maximum(rng_hi - rng_lo, 1e-9),
        "dist_hi60": close / rng_hi - 1, "dist_lo60": close / rng_lo - 1,
        "days_since_hi": (W - 1 - hw.argmax(1)) / W, "days_since_lo": (W - 1 - lw.argmin(1)) / W,
        "gap1": ow[:, -1] / cw[:, -2] - 1, "range1": (hw[:, -1] - lw[:, -1]) / close,
        "body1": body[:, -1], "body5": body.mean(1), "up_ratio20": (logr[:, -20:] > 0).mean(1),
        "upper_wick1": (hw[:, -1] - np.maximum(ow[:, -1], cw[:, -1])) / close,
        "lower_wick1": (np.minimum(ow[:, -1], cw[:, -1]) - lw[:, -1]) / close,
    }
    ph, pl = pivots(h, l)
    phw, plw = windows(ph, W)[sel - W + 1].copy(), windows(pl, W)[sel - W + 1].copy()
    phw[:, -2:] = False  # Not yet confirmed at D.
    plw[:, -2:] = False
    feats |= level_features(hw, phw, close, "res") | level_features(lw, plw, close, "sup")
    feats |= line_features(hw, phw, close, "hiline") | line_features(lw, plw, close, "loline")
    feats["n_pivot_hi"], feats["n_pivot_lo"] = phw.sum(1).astype(float), plw.sum(1).astype(float)
    return dates[sel], sel, r, t20[sel], pd.DataFrame(feats).astype("float32")


def main():
    meta, data = load()
    last_day = max(int(df["date"].max()) for df in data.values())
    parts, raw_rows, offsets, tickers = [], [], [], []
    offset = 0
    for tid, (ticker, df) in enumerate(sorted(data.items())):
        tickers.append(ticker)
        out = ticker_samples(df, meta.get(ticker, {}).get("status") == "delisted", last_day)
        arr = df[["open", "high", "low", "close", "volume"]].to_numpy("float32")
        raw_rows.append(arr)
        offsets.append(offset)
        if out is not None:
            d, sel, r, t20, feats = out
            feats.insert(0, "row", (offset + sel).astype("int64"))
            feats.insert(0, "turnover20", t20.astype("float64"))
            feats.insert(0, "ret", r.astype("float64"))
            feats.insert(0, "tid", tid)
            feats.insert(0, "date", d)
            parts.append(feats)
        offset += len(arr)
    s = pd.concat(parts, ignore_index=True)
    s["rel"] = s["ret"] - s.groupby("date")["ret"].transform("median")
    s["y"] = s.groupby("date")["ret"].rank(pct=True) - 0.5
    s["liquid300"] = s.groupby("date")["turnover20"].rank(ascending=False) <= 300
    s.to_parquet(DATA / "samples.parquet")
    np.save(DATA / "raw_bars.npy", np.concatenate(raw_rows))
    (DATA / "tickers.json").write_text(json.dumps(tickers))
    print(len(s), "samples", s["date"].nunique(), "days", s["tid"].nunique(), "tickers",
          "median per day", int(s.groupby("date").size().median()))


if __name__ == "__main__":
    main()

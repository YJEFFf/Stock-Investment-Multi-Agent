"""Render the same 60-bar window as a 2-channel chart image, batched in numpy (never stored on disk).

Channel 0 (Jiang-Kelly-Xiu style): OHLC bars (3 px per day: open tick, high-low line, close tick),
the 20-day moving average computed inside the window only, and volume bars in the bottom rows.
Channel 1: lines drawn by code like a chart analyst would: nearest confirmed pivot resistance and
support (horizontal) and trendlines through the last two confirmed pivot highs and lows.
Nothing outside the 60-bar window is used, so B sees the same information as A and A'.
"""
import numpy as np

W, PRICE_H, VOL_H, GAP = 60, 40, 10, 2
H, WIDTH = PRICE_H + GAP + VOL_H, 3 * W


def _pivots(high, low):
    """Order-2 pivots inside each window, confirmed by two later bars (so never in the last 2 bars)."""
    ph = np.zeros(high.shape, bool)
    pl = np.zeros(low.shape, bool)
    c = slice(2, -2)
    ph[:, c] = ((high[:, c] >= high[:, :-4]) & (high[:, c] >= high[:, 1:-3])
                & (high[:, c] >= high[:, 3:-1]) & (high[:, c] >= high[:, 4:]))
    pl[:, c] = ((low[:, c] <= low[:, :-4]) & (low[:, c] <= low[:, 1:-3])
                & (low[:, c] <= low[:, 3:-1]) & (low[:, c] <= low[:, 4:]))
    return ph, pl


def _last_two(mask):
    pos = np.where(mask, np.arange(mask.shape[1]), -1)
    a = pos.max(1)
    b = np.where(pos == a[:, None], -1, pos).max(1)
    return a, b


def render(w):
    """w: (n, 60, 5) open, high, low, close, volume -> (n, 2, H, WIDTH) float32 in {0, 1}."""
    n = len(w)
    o, h, l, c, v = (w[:, :, k].astype(np.float64) for k in range(5))
    ma = np.full_like(c, np.nan)
    cs = np.cumsum(c, 1)
    ma[:, 19:] = (cs[:, 19:] - np.concatenate([np.zeros((n, 1)), cs[:, :-20]], 1)) / 20
    lo, hi = l.min(1, keepdims=True), h.max(1, keepdims=True)
    lo = np.minimum(lo, np.nanmin(ma, 1, keepdims=True))
    hi = np.maximum(hi, np.nanmax(ma, 1, keepdims=True))
    span = np.maximum(hi - lo, 1e-9)

    def row(p):  # price -> row index (0 = top)
        return np.clip(np.round((hi - p) / span * (PRICE_H - 1)), 0, PRICE_H - 1).astype(np.int64)

    img = np.zeros((n, 2, H, WIDTH), np.float32)
    ni = np.arange(n)[:, None]
    days = np.arange(W)[None, :]
    rows = np.arange(PRICE_H)[None, None, :]
    # High-low line in the middle column of each day.
    bar = (rows >= row(h)[:, :, None]) & (rows <= row(l)[:, :, None])  # (n, 60, PRICE_H)
    img[:, 0, :PRICE_H, 1::3] = bar.transpose(0, 2, 1)
    img[ni, 0, row(o), 3 * days] = 1
    img[ni, 0, row(c), 3 * days + 2] = 1
    # 20-day MA (only where defined inside the window), one pixel per column, linearly joined.
    x = np.arange(WIDTH)
    f = np.clip((x - 1) / 3.0, 0, W - 1)
    j0 = np.minimum(np.floor(f).astype(int), W - 2)
    frac = f - j0
    ma_x = ma[:, j0] * (1 - frac) + ma[:, j0 + 1] * frac
    ok = np.isfinite(ma_x) & (x[None, :] >= 3 * 19 + 1) & (x[None, :] <= 3 * (W - 1) + 1)
    r = row(np.where(ok, ma_x, lo))
    nn, xx = np.nonzero(ok)
    img[nn, 0, r[nn, xx], xx] = 1
    # Volume bars at the bottom.
    vh = np.round(v / np.maximum(v.max(1, keepdims=True), 1) * VOL_H).astype(np.int64)
    vrows = np.arange(VOL_H)[None, None, :]
    vol = vrows >= (VOL_H - vh)[:, :, None]
    img[:, 0, PRICE_H + GAP:, 1::3] = vol.transpose(0, 2, 1)
    # Channel 1: analyst lines from confirmed pivots.
    ph, pl = _pivots(h, l)
    ph[:, -2:] = pl[:, -2:] = False
    last = c[:, -1:]
    res = np.where(ph & (h > last), h, np.inf).min(1)
    sup = np.where(pl & (l < last), l, -np.inf).max(1)
    for level in (res, sup):
        idx = np.nonzero(np.isfinite(level))[0]
        rr = np.clip(np.round((hi[idx, 0] - level[idx]) / span[idx, 0] * (PRICE_H - 1)), 0, PRICE_H - 1).astype(np.int64)
        img[idx, 1, rr, :] = 1  # full-width horizontal line
    xs = (np.arange(WIDTH) - 1) / 3.0
    for prices, mask in ((h, ph), (l, pl)):
        a, b = _last_two(mask)
        has = (a >= 0) & (b >= 0)
        idx = np.nonzero(has)[0]
        if not len(idx):
            continue
        ya, yb = prices[idx, a[idx]], prices[idx, b[idx]]
        slope = (ya - yb) / (a[idx] - b[idx])
        line = yb[:, None] + slope[:, None] * (xs[None, :] - b[idx, None])
        visible = (xs[None, :] >= b[idx, None]) & (line >= lo[idx]) & (line <= hi[idx])
        rr = np.clip(np.round((hi[idx] - line) / span[idx] * (PRICE_H - 1)), 0, PRICE_H - 1).astype(np.int64)
        k, xx = np.nonzero(visible)
        img[idx[k], 1, rr[k, xx], xx] = 1
    return img

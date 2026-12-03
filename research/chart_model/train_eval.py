"""A (features + LightGBM) vs A' (raw 60-day window + 1D CNN), walk-forward. See the pre-registration doc.

  python train_eval.py validate      # train ≤2022, choose settings on 2023 only
  python train_eval.py test          # 2024, 2025 with fixed settings (look once)
  python train_eval.py holdout       # 2026 final sheet — only after every decision is made
"""
import json
import sys
import time
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
import torch
from scipy.stats import spearmanr
from torch import nn

DATA = Path(__file__).resolve().parent / "data"
OUT = Path(__file__).resolve().parent / "results"
W, EMBARGO = 60, 10
META = {"date", "tid", "ret", "turnover20", "row", "rel", "y", "liquid300"}
BASELINES = {"mom20": ("r20", 1), "rev5": ("r5", -1), "pos60": ("pos60", 1), "lowvol": ("vol59", -1)}
DEVICE = "mps" if torch.backends.mps.is_available() else "cpu"


def load():
    s = pd.read_parquet(DATA / "samples.parquet")
    s["year"] = s["date"] // 10000
    days = np.sort(s["date"].unique())
    return s, days, np.load(DATA / "raw_bars.npy")


def train_mask(s, days, end_year):
    """Samples dated in years <= end_year, minus the last EMBARGO trading days (their labels reach the next year)."""
    in_years = days[days // 10000 <= end_year]
    cutoff = in_years[-EMBARGO - 1]
    return (s["date"] <= cutoff).to_numpy()


def daily_ic(df, col):
    return df.groupby("date").apply(lambda g: spearmanr(g[col], g["rel"])[0] if len(g) > 20 else np.nan,
                                    include_groups=False).dropna()


def volneutral_ic(df, col):
    """Spearman IC after removing, each day, the part of the prediction rank explained by the vol59 rank."""
    def one(g):
        if len(g) <= 20:
            return np.nan
        p, v = g[col].rank().to_numpy(float), g["vol59"].rank().to_numpy(float)
        p, v = p - p.mean(), v - v.mean()
        resid = p - (p @ v) / (v @ v) * v
        return spearmanr(resid, g["rel"])[0]
    return df.groupby("date").apply(one, include_groups=False).dropna()


def summary(ic, years):
    sub = ic.iloc[::10]
    out = {"ic": ic.mean(), "t": sub.mean() / sub.std(ddof=1) * np.sqrt(len(sub)), "days": len(ic)}
    for y in years:
        out[f"ic_{y}"] = ic[(ic.index // 10000) == y].mean()
    return out


def report(df, preds, years):
    res = {}
    for name, col in preds.items():
        ic = daily_ic(df, col)
        liquid = daily_ic(df[df["liquid300"]], col)
        top = df.groupby("date", group_keys=False).apply(
            lambda g: g.loc[g[col] >= g[col].quantile(0.9), "rel"].mean(), include_groups=False)
        res[name] = summary(ic, years) | {"ic_liquid300": liquid.mean(), "ic_volneutral": volneutral_ic(df, col).mean(),
                                          "top10_rel": top.mean(), "_ic": ic}
    return res


# --- A: LightGBM -------------------------------------------------------------------------------
def fit_lgb(X, y, params, rounds, valid=None):
    ds = lgb.Dataset(X, y, free_raw_data=False)
    kw = {"num_boost_round": rounds}
    if valid is not None:
        kw |= {"valid_sets": [lgb.Dataset(*valid)], "callbacks": [lgb.early_stopping(50, verbose=False)]}
    return lgb.train({"objective": "regression", "verbosity": -1, "seed": 7, "bagging_freq": 1, **params}, ds, **kw)


GRID = [{"learning_rate": .05, "num_leaves": nl, "min_data_in_leaf": md, "feature_fraction": .8, "bagging_fraction": .8}
        for nl in (31, 63) for md in (500, 3000)]


# --- A': 1D CNN on the raw window ---------------------------------------------------------------
class Net(nn.Module):
    def __init__(self):
        super().__init__()
        self.conv = nn.Sequential(nn.Conv1d(5, 32, 5, padding=2), nn.ReLU(), nn.Conv1d(32, 64, 5, padding=2), nn.ReLU(),
                                  nn.MaxPool1d(2), nn.Conv1d(64, 64, 5, padding=2), nn.ReLU())
        self.head = nn.Sequential(nn.Linear(129, 64), nn.ReLU(), nn.Linear(64, 1))

    def forward(self, x, turnover):
        z = self.conv(x)
        return self.head(torch.cat([z.mean(2), z.amax(2), turnover[:, None]], 1)).squeeze(1)


def batch(raw, rows, turnover):
    idx = rows[:, None] + np.arange(-W + 1, 1)[None, :]
    w = raw[idx]  # (n, 60, 5): open, high, low, close, volume
    close = w[:, -1:, 3:4]
    price = np.log(np.maximum(w[:, :, :4], 1e-6) / close)
    vol = np.log((w[:, :, 4:] + 1) / (w[:, :, 4:].mean(1, keepdims=True) + 1))
    x = np.concatenate([price, vol], 2).transpose(0, 2, 1)
    t = (np.log(turnover) - 23.0) / 2.0
    return torch.from_numpy(np.ascontiguousarray(x, dtype=np.float32)), torch.from_numpy(t.astype(np.float32))


def predict_cnn(net, raw, rows, turnover, bs=8192):
    net.eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(rows), bs):
            x, t = batch(raw, rows[i:i + bs], turnover[i:i + bs])
            out.append(net(x.to(DEVICE), t.to(DEVICE)).cpu().numpy())
    return np.concatenate(out)


def fit_cnn(raw, tr, seed, epochs, va=None, bs=2048):
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    net = Net().to(DEVICE)
    opt = torch.optim.Adam(net.parameters(), lr=1e-3)
    rows, turn, y = tr["row"].to_numpy(), tr["turnover20"].to_numpy(), tr["y"].to_numpy("float32")
    history, best, best_state = [], -np.inf, None
    for epoch in range(epochs):
        net.train()
        order = rng.permutation(len(rows))
        for i in range(0, len(order), bs):
            j = order[i:i + bs]
            x, t = batch(raw, rows[j], turn[j])
            loss = ((net(x.to(DEVICE), t.to(DEVICE)) - torch.from_numpy(y[j]).to(DEVICE)) ** 2).mean()
            opt.zero_grad()
            loss.backward()
            opt.step()
        if va is not None:
            va = va.assign(p=predict_cnn(net, raw, va["row"].to_numpy(), va["turnover20"].to_numpy()))
            ic = daily_ic(va, "p").mean()
            history.append(ic)
            print(f"  cnn seed={seed} epoch={epoch + 1} val_ic={ic:.4f}", flush=True)
            if ic > best:
                best, best_state = ic, {k: v.detach().clone() for k, v in net.state_dict().items()}
            elif len(history) - 1 - int(np.argmax(history)) >= 2:
                break
    if best_state is not None:
        net.load_state_dict(best_state)
    return net, history


def save(name, payload):
    OUT.mkdir(exist_ok=True)
    clean = {k: {m: {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for m, v in d.items()} if isinstance(d, dict)
             and all(isinstance(v, dict) for v in d.values()) else d for k, d in payload.items()}
    (OUT / f"{name}.json").write_text(json.dumps(clean, indent=1, default=float))


def validate():
    s, days, raw = load()
    feats = [c for c in s.columns if c not in META | {"year"}]
    tr, va = s[train_mask(s, days, 2022)], s[s["year"] == 2023].copy()
    print(len(tr), "train", len(va), "valid", len(feats), "features", flush=True)
    trials = []
    for params in GRID:
        m = fit_lgb(tr[feats], tr["y"], params, 2000, valid=(va[feats], va["y"]))
        ic = daily_ic(va.assign(p=m.predict(va[feats])), "p").mean()
        trials.append({"params": params, "rounds": m.best_iteration, "val_ic": ic})
        print("  lgb", params, m.best_iteration, round(ic, 4), flush=True)
    best = max(trials, key=lambda r: r["val_ic"])
    m = fit_lgb(tr[feats], tr["y"], best["params"], best["rounds"])
    va["A"] = m.predict(va[feats])
    importance = dict(sorted(zip(feats, m.feature_importance("gain").tolist()), key=lambda kv: -kv[1]))
    cnn_epochs, preds = [], []
    for seed in (1, 2, 3):
        t0 = time.time()
        net, hist = fit_cnn(raw, tr, seed, epochs=8, va=va)
        cnn_epochs.append(int(np.argmax(hist)) + 1)
        preds.append(predict_cnn(net, raw, va["row"].to_numpy(), va["turnover20"].to_numpy()))
        print(f"  seed {seed} {time.time() - t0:.0f}s", flush=True)
    va["A_prime"] = np.mean(preds, 0)
    for name, (col, sign) in BASELINES.items():
        va[name] = sign * va[col]
    res = report(va, {"A": "A", "A_prime": "A_prime", **{b: b for b in BASELINES}}, [2023])
    settings = {"lgb": best, "cnn_epochs": int(round(np.median(cnn_epochs)))}
    save("validate_2023", {"settings": settings, "trials": trials, "results": res, "importance": importance})
    (OUT / "settings.json").write_text(json.dumps(settings, indent=1, default=float))
    for k, v in res.items():
        print(k, {kk: round(vv, 4) for kk, vv in v.items() if not kk.startswith("_")})


def walk_forward(years, tag):
    s, days, raw = load()
    feats = [c for c in s.columns if c not in META | {"year"}]
    settings = json.loads((OUT / "settings.json").read_text())
    frames = []
    for year in years:
        tr, te = s[train_mask(s, days, year - 1)], s[s["year"] == year].copy()
        m = fit_lgb(tr[feats], tr["y"], settings["lgb"]["params"], settings["lgb"]["rounds"])
        te["A"] = m.predict(te[feats])
        te["A_prime"] = np.mean([predict_cnn(fit_cnn(raw, tr, seed, settings["cnn_epochs"])[0], raw,
                                             te["row"].to_numpy(), te["turnover20"].to_numpy())
                                 for seed in (1, 2, 3)], 0)
        for name, (col, sign) in BASELINES.items():
            te[name] = sign * te[col]
        frames.append(te)
        print("done", year, flush=True)
    df = pd.concat(frames)
    res = report(df, {"A": "A", "A_prime": "A_prime", **{b: b for b in BASELINES}}, years)
    diff = (res["A_prime"]["_ic"] - res["A"]["_ic"]).dropna()
    sub = diff.iloc[::10]
    paired = {"mean": diff.mean(), "t": sub.mean() / sub.std(ddof=1) * np.sqrt(len(sub)),
              **{f"mean_{y}": diff[(diff.index // 10000) == y].mean() for y in years}}
    df[["date", "tid", "rel", "vol59", "A", "A_prime", *BASELINES]].to_parquet(OUT / f"{tag}_predictions.parquet")
    save(tag, {"settings": settings, "results": res, "paired_A_prime_minus_A": paired})
    for k, v in res.items():
        print(k, {kk: round(vv, 4) for kk, vv in v.items() if not kk.startswith("_")})
    print("A' - A", {k: round(v, 4) for k, v in paired.items()})


if __name__ == "__main__":
    {"validate": validate, "test": lambda: walk_forward([2024, 2025], "test_2024_2025"),
     "holdout": lambda: walk_forward([2026], "holdout_2026")}[sys.argv[1]]()

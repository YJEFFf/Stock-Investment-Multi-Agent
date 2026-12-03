"""B: chart-image 2D CNN on the same 60-bar window. Same protocol as A' in train_eval.py.

  python train_image.py bench       # one timing pass, no evaluation
  python train_image.py validate    # train ≤2022, early stopping on 2023 -> results/settings_b.json
  python train_image.py test        # 2024, 2025, then paired comparison with saved A / A' predictions
  python train_image.py holdout     # 2026, together with A / A' (train_eval.py holdout)
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
import pandas as pd
import torch
from torch import nn

import images
import train_eval
from train_eval import (BASELINES, DEVICE, OUT, W, daily_ic, load, report, save, train_mask)


class ImageNet(nn.Module):
    def __init__(self):
        super().__init__()

        def block(i, o):
            return nn.Sequential(nn.Conv2d(i, o, (5, 3), padding=(2, 1)), nn.BatchNorm2d(o), nn.LeakyReLU(0.01),
                                 nn.MaxPool2d((2, 1)))
        self.conv = nn.Sequential(block(2, 16), block(16, 32), block(32, 64))
        self.head = nn.Sequential(nn.Linear(129, 64), nn.ReLU(), nn.Linear(64, 1))

    def forward(self, x, turnover):
        z = self.conv(x).flatten(2)
        return self.head(torch.cat([z.mean(2), z.amax(2), turnover[:, None]], 1)).squeeze(1)


def batch(raw, rows, turnover):
    w = raw[rows[:, None] + np.arange(-W + 1, 1)[None, :]]
    t = (np.log(turnover) - 23.0) / 2.0
    return torch.from_numpy(images.render(w)), torch.from_numpy(t.astype(np.float32))


def predict(net, raw, rows, turnover, bs=1024):
    net.eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(rows), bs):
            x, t = batch(raw, rows[i:i + bs], turnover[i:i + bs])
            out.append(net(x.to(DEVICE), t.to(DEVICE)).cpu().numpy())
    return np.concatenate(out)


CHUNK = 500_000  # One "epoch" below = 500k sampled training windows (compute limit, see the pre-registration).


def fit(raw, tr, seed, epochs, va=None, bs=512, limit=CHUNK):
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    net = ImageNet().to(DEVICE)
    opt = torch.optim.Adam(net.parameters(), lr=1e-3)
    rows, turn, y = tr["row"].to_numpy(), tr["turnover20"].to_numpy(), tr["y"].to_numpy("float32")
    history, best, best_state = [], -np.inf, None
    for epoch in range(epochs):
        net.train()
        order = rng.permutation(len(rows))[:limit]
        t0 = time.time()
        for i in range(0, len(order), bs):
            j = order[i:i + bs]
            x, t = batch(raw, rows[j], turn[j])
            loss = ((net(x.to(DEVICE), t.to(DEVICE)) - torch.from_numpy(y[j]).to(DEVICE)) ** 2).mean()
            opt.zero_grad()
            loss.backward()
            opt.step()
        torch.mps.empty_cache() if DEVICE == "mps" else None
        print(f"  b seed={seed} epoch={epoch + 1} {time.time() - t0:.0f}s", flush=True)
        if va is not None:
            va = va.assign(p=predict(net, raw, va["row"].to_numpy(), va["turnover20"].to_numpy()))
            ic = daily_ic(va, "p").mean()
            history.append(ic)
            print(f"    val_ic={ic:.4f}", flush=True)
            if ic > best:
                best, best_state = ic, {k: v.detach().cpu().clone() for k, v in net.state_dict().items()}
            elif len(history) - 1 - int(np.argmax(history)) >= 2:
                break
    if best_state is not None:
        net.load_state_dict(best_state)
    return net, history


COLS = ["date", "tid", "row", "turnover20", "y", "rel", "liquid300", "vol59", "r20", "r5", "pos60"]
CKPT = OUT / "b_ckpt"


def load_light():
    s = pd.read_parquet(train_eval.DATA / "samples.parquet", columns=COLS)
    s["year"] = s["date"] // 10000
    return s, np.sort(s["date"].unique()), np.load(train_eval.DATA / "raw_bars.npy")


def bench():
    s, days, raw = load()
    tr = s[train_mask(s, days, 2022)]
    fit(raw, tr, 1, 1, limit=100_000)
    print("full epoch estimate x", round(len(tr) / 100_000, 1))


def validate():
    s, days, raw = load_light()
    tr, va = s[train_mask(s, days, 2022)], s[s["year"] == 2023].copy()
    CKPT.mkdir(parents=True, exist_ok=True)
    epochs, preds = [], []
    for seed in (1, 2, 3):
        done = CKPT / f"validate_seed{seed}.npz"
        if not done.exists():  # Resume after a killed run; never re-run a finished seed.
            net, hist = fit(raw, tr, seed, epochs=8, va=va)
            np.savez(done, pred=predict(net, raw, va["row"].to_numpy(), va["turnover20"].to_numpy()), hist=np.array(hist))
            del net
        z = np.load(done)
        epochs.append(int(np.argmax(z["hist"])) + 1)
        preds.append(z["pred"])
    va["B"] = np.mean(preds, 0)
    res = report(va, {"B": "B"}, [2023])
    settings = {"b_epochs": int(round(np.median(epochs))), "per_seed_best_epoch": epochs}
    (OUT / "settings_b.json").write_text(json.dumps(settings, indent=1))
    save("validate_2023_b", {"settings": settings, "results": res})
    print(settings, {k: round(v, 4) for k, v in res["B"].items() if not k.startswith("_")})


def paired(res, a, b, years):
    diff = (res[a]["_ic"] - res[b]["_ic"]).dropna()
    sub = diff.iloc[::10]
    return {"mean": diff.mean(), "t": sub.mean() / sub.std(ddof=1) * np.sqrt(len(sub)),
            **{f"mean_{y}": diff[(diff.index // 10000) == y].mean() for y in years}}


def walk_forward(years, tag, earlier):
    s, days, raw = load_light()
    epochs = json.loads((OUT / "settings_b.json").read_text())["b_epochs"]
    CKPT.mkdir(parents=True, exist_ok=True)
    frames = []
    for year in years:
        tr, te = s[train_mask(s, days, year - 1)], s[s["year"] == year].copy()
        preds = []
        for seed in (1, 2, 3):
            done = CKPT / f"{tag}_{year}_seed{seed}.npy"
            if not done.exists():
                net = fit(raw, tr, seed, epochs)[0]
                np.save(done, predict(net, raw, te["row"].to_numpy(), te["turnover20"].to_numpy()))
                del net
            preds.append(np.load(done))
        te["B"] = np.mean(preds, 0)
        frames.append(te)
        print("done", year, flush=True)
    df = pd.concat(frames)
    prev = pd.read_parquet(OUT / f"{earlier}_predictions.parquet")[["date", "tid", "A", "A_prime"]]
    df = df.merge(prev, on=["date", "tid"], how="inner")
    for name, (col, sign) in BASELINES.items():
        df[name] = sign * df[col]
    res = report(df, {"A": "A", "A_prime": "A_prime", "B": "B", **{b: b for b in BASELINES}}, years)
    pairs = {"B_minus_A_prime": paired(res, "B", "A_prime", years), "B_minus_A": paired(res, "B", "A", years)}
    df[["date", "tid", "B"]].to_parquet(OUT / f"{tag}_predictions.parquet")
    save(tag, {"settings": {"b_epochs": epochs}, "results": res, "paired": pairs})
    for k, v in res.items():
        print(k, {kk: round(vv, 4) for kk, vv in v.items() if not kk.startswith("_")})
    for k, v in pairs.items():
        print(k, {kk: round(vv, 4) for kk, vv in v.items()})


if __name__ == "__main__":
    {"bench": bench, "validate": validate,
     "test": lambda: walk_forward([2024, 2025], "test_b_2024_2025", "test_2024_2025"),
     "holdout": lambda: walk_forward([2026], "holdout_b_2026", "holdout_2026")}[sys.argv[1]]()

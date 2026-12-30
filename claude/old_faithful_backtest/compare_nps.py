#!/usr/bin/env python3
"""Compare the formula with National Park Service (NPS) predictions.

The GeyserTimes API only serves predictions that are currently active, so past
NPS predictions are recovered from observers' notes on the predicted eruption,
e.g. "GT: 1231 / NPS: 1237" (Mountain Time). Every model is scored on the same
eruptions. Run `backtest.py --download` first.

    python compare_nps.py
"""

import argparse
import datetime as dt
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

import data as gt
from backtest import HERE, add_refit, run, score, show

PARK_TIME = ZoneInfo("America/Denver")
TYPO_MINUTES = 60  # a logged time further than this from the eruption is a typo or a different eruption

MODELS = {
    "nps": "NPS",
    "formula_B": "Formula, Form B",
    "formula_A": "Formula, Form A",
    "refit": "Same terms, refit on past only",
    "geysertimes": "GeyserTimes' own prediction",
    "two_means": "Rolling mean by type",
}


def logged_prediction(comment, source, eruption_time):
    """Epoch seconds of the "NPS: 1237" / "GT: 12:31" prediction in a comment, or None."""
    m = re.search(rf"\b{source}\s*:?\s*([01]?\d|2[0-3]):?([0-5]\d)\b", str(comment or ""), re.I)
    if not m:
        return None
    local = dt.datetime.fromtimestamp(eruption_time, PARK_TIME)
    p = local.replace(hour=int(m[1]), minute=int(m[2]), second=0)
    # Nearest day, so predictions around midnight still work.
    best = min((p + dt.timedelta(days=k) for k in (-1, 0, 1)),
               key=lambda x: abs(x.timestamp() - eruption_time))
    return best.timestamp()


def logged_predictions(raw, eruptions):
    """One row per eruption that has a logged NPS prediction."""
    times = eruptions["time"].to_numpy(float)
    rows = []
    for t, comment in zip(pd.to_numeric(raw["time"]), raw["comment"]):
        nps = logged_prediction(comment, "NPS", t)
        if nps is not None:
            target = times[np.abs(times - t).argmin()]  # duplicate reports were merged
            rows.append({"target": target, "nps_at": nps, "gt_at": logged_prediction(comment, "GT", t)})
    return pd.DataFrame(rows, columns=["target", "nps_at", "gt_at"]).drop_duplicates("target")


def paired_difference(df, a, b, draws=5000):
    """Mean of |error of a| - |error of b| with a 95% interval, resampling whole days."""
    d = (df["actual"] - df[a]).abs() - (df["actual"] - df[b]).abs()
    days = d.groupby((df["time"] - 7 * 3600) // 86400).agg(["sum", "size"]).to_numpy()
    pick = np.random.default_rng(0).integers(0, len(days), (draws, len(days)))
    s = days[pick].sum(axis=1)
    return d.mean(), *np.percentile(s[:, 0] / s[:, 1], [2.5, 97.5])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=HERE / "data" / "api")
    ap.add_argument("--start", type=int, default=2025)
    ap.add_argument("--end", type=int, default=2026)
    ap.add_argument("--window", type=int, default=50)
    ap.add_argument("--out", type=Path, default=HERE / "results")
    args = ap.parse_args()

    raw = gt.read_raw(args.data)
    year = pd.to_datetime(pd.to_numeric(raw["time"]), unit="s", utc=True).dt.year
    in_range = raw[year.between(args.start, args.end)]
    raw = raw[year.between(args.start - 4, args.end)]  # earlier years feed the baseline and refit
    eruptions, _ = gt.clean(raw)
    pred, _ = run(eruptions, window=args.window)
    pred = add_refit(pred)
    pred["target"] = eruptions["time"].to_numpy(float)[
        np.searchsorted(eruptions["time"].to_numpy(float), pred["time"].to_numpy(), side="right")]

    logged = logged_predictions(in_range, eruptions)
    typo = (logged["nps_at"] - logged["target"]).abs() > TYPO_MINUTES * 60
    df = logged[~typo].merge(pred, on="target", how="left")
    unmatched = df["actual"].isna()
    print(f"{len(logged):>5}  eruptions in {args.start}-{args.end} with a logged NPS prediction")
    print(f"{typo.sum():>5}  dropped: logged time over {TYPO_MINUTES} min off (typo or another eruption)")
    print(f"{unmatched.sum():>5}  dropped: formula has no prediction (previous eruptions not all recorded)")
    if unmatched.any():
        off = (df.loc[unmatched, "target"] - df.loc[unmatched, "nps_at"]).abs() / 60
        print(f"       (NPS mean |error| on those: {off.mean():.2f} min)")
    df = df[~unmatched].copy()
    if df.empty:
        raise SystemExit("Nothing to compare.")
    df["nps"] = (df["nps_at"] - df["time"]) / 60
    df["geysertimes"] = (df["gt_at"] - df["time"]) / 60
    df.loc[(df["geysertimes"] - df["actual"]).abs() > TYPO_MINUTES, "geysertimes"] = np.nan

    def compare(d, models):
        return pd.DataFrame({MODELS[m]: score(d, m) for m in models if d[m].notna().any()}).T

    core = [m for m in MODELS if m != "geysertimes"]
    show(f"SAME {len(df)} ERUPTIONS (bias = actual - predicted, minutes)", compare(df, core))
    with_gt = df[df["geysertimes"].notna()]
    show(f"SAME {len(with_gt)} ERUPTIONS that also have a GeyserTimes prediction", compare(with_gt, MODELS))
    for label, key in (("year", df["utc"].dt.year), ("previous eruption", df["case"]),
                       ("record of the previous eruption", df["recorded"])):
        for name, d in df.groupby(key):
            show(f"By {label}: {name}", compare(d, ["nps", "formula_B"]))

    print("\nMean |error| difference, NPS minus model (positive = model better), 95% interval by day:")
    for m in core[1:]:
        print(f"  {MODELS[m]:<32} {'%+.2f  [%+.2f, %+.2f]' % paired_difference(df, 'nps', m)}")

    args.out.mkdir(parents=True, exist_ok=True)
    df.to_csv(args.out / "nps_comparison.csv", index=False, float_format="%.3f")
    print(f"\nWrote {args.out / 'nps_comparison.csv'}")


if __name__ == "__main__":
    main()

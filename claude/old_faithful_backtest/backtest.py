#!/usr/bin/env python3
"""Backtest the Old Faithful Master Prediction Formula on GeyserTimes records.

Every prediction uses only what was known at the moment E_n was observed.
See README.md for the method and its caveats.

    python backtest.py --download            # fetch 2020-now, then backtest
    python backtest.py                       # rerun on the cached download
    python backtest.py --data archive.tsv.gz --start 1970
"""

import argparse
import datetime as dt
from collections import deque
from pathlib import Path

import numpy as np
import pandas as pd

import data as gt
from formula import SHORT_INTERVAL_MAX, default_duration, predict

HERE = Path(__file__).resolve().parent
MIN_INTERVAL, MAX_INTERVAL = 40.0, 140.0  # outside this, an eruption was missed or mis-entered

MODELS = {
    "formula_A": "Formula, Form A",
    "formula_B": "Formula, Form B",
    "refit": "Same terms, refit on past only",
    "two_means": "Rolling mean by type",
    "rolling_mean": "Rolling mean, all intervals",
}


def run(eruptions, window=50, min_baseline=25, max_age_days=90):
    """Walk through the eruptions in order; one output row per scored prediction."""
    t = eruptions["time"].to_numpy(float)
    dur = eruptions["duration"].to_numpy(float)
    typ = eruptions["type"].to_numpy(object)
    approx = eruptions["approx"].to_numpy(bool)

    ll = deque(maxlen=window)  # (index of E_n, interval): Long->Long
    after_short = deque(maxlen=window)  # Short->any
    everything = deque(maxlen=window)
    recent = lambda q, now: [x for i, x in q if now - t[i] <= max_age_days * 86400]

    rows, skipped = [], {"no valid just-completed interval": 0, "baseline not ready": 0,
                         "no valid next interval to score": 0}
    for n in range(1, len(t)):
        interval = (t[n] - t[n - 1]) / 60
        if not MIN_INTERVAL <= interval <= MAX_INTERVAL:
            skipped["no valid just-completed interval"] += 1
            continue

        # A recorded type for E_n-1 wins; otherwise infer it from I_n (section 1).
        if typ[n - 1] is not None:
            preceding_short = typ[n - 1] == "short"
        else:
            preceding_short = interval < SHORT_INTERVAL_MAX
            # We now know E_n-1 was Short, so I_n-1 was Long->Short, not Long->Long.
            if preceding_short and ll and ll[-1][0] == n - 1:
                ll.pop()

        is_short = typ[n] == "short"
        everything.append((n, interval))
        if preceding_short:
            after_short.append((n, interval))
        elif not is_short:
            ll.append((n, interval))

        ll_recent = recent(ll, t[n])
        if len(ll_recent) < min_baseline:
            skipped["baseline not ready"] += 1
            continue
        if n + 1 >= len(t) or not MIN_INTERVAL <= (t[n + 1] - t[n]) / 60 <= MAX_INTERVAL:
            skipped["no valid next interval to score"] += 1
            continue

        baseline = float(np.mean(ll_recent))
        d = None if np.isnan(dur[n]) else dur[n]
        short_recent = recent(after_short, t[n])
        args = (is_short, preceding_short, interval, baseline, d)
        rows.append({
            "time": t[n],
            "case": "Short" if is_short else ("Long after Short" if preceding_short else "Long after Long"),
            "recorded": "timed" if d is not None else ("type only" if typ[n] else "nothing"),
            "approx_time": bool(approx[n - 1] or approx[n] or approx[n + 1]),
            "interval": interval,
            "baseline": baseline,
            "duration_used": d if d is not None else default_duration(is_short, preceding_short),
            "actual": (t[n + 1] - t[n]) / 60,
            "formula_A": predict("A", *args),
            "formula_B": predict("B", *args),
            # Benchmarks: no duration, no rebound term.
            "two_means": (float(np.mean(short_recent)) if short_recent else 70.62) if is_short else baseline,
            "rolling_mean": float(np.mean(recent(everything, t[n]))),
        })
    out = pd.DataFrame(rows)
    if len(out):
        out.insert(0, "utc", pd.to_datetime(out["time"], unit="s", utc=True))
    return out, skipped


def add_refit(pred, train_years=3, min_train=100):
    """Refit the sheet's terms by least squares for each half-year, on earlier data only.

    The sheet's coefficients were fitted on 2020-2026, so its score there is
    in-sample. This column shows what the same equation earns out of sample.
    """
    short = pred["case"] == "Short"
    p = (pred["case"] == "Long after Short").astype(float)
    excess = pred["interval"] - pred["baseline"]
    one = np.ones(len(pred))
    x_long = np.column_stack([one, pred["baseline"], pred["duration_used"], p, (1 - p) * excess])
    x_short = np.column_stack([one, pred["duration_used"], excess])
    # Period starts; training rows must have their outcome known before the period.
    known_at = pred["time"] + pred["actual"] * 60
    half = pred["utc"].dt.year * 2 + (pred["utc"].dt.month > 6)
    y = pred["actual"].to_numpy()
    result = np.full(len(pred), np.nan)
    for h in sorted(half.unique()):
        start = dt.datetime(int(h // 2), 7 if h % 2 else 1, 1, tzinfo=dt.timezone.utc).timestamp()
        past = (known_at < start) & (pred["time"] >= start - train_years * 365.25 * 86400)
        for mask, x in ((~short, x_long), (short, x_short)):
            train, test = (past & mask).to_numpy(), ((half == h) & mask).to_numpy()
            if train.sum() >= min_train and test.any():
                coef, *_ = np.linalg.lstsq(x[train], y[train], rcond=None)
                result[test] = x[test] @ coef
    pred["refit"] = result
    return pred


def score(df, model):
    df = df[df[model].notna()]
    if df.empty:
        return None
    err = df["actual"] - df[model]
    a = err.abs()
    return {"n": len(df), "MAE": a.mean(), "median AE": a.median(), "RMSE": np.sqrt((err**2).mean()),
            "bias": err.mean(), "within 5m %": 100 * (a <= 5).mean(), "within 10m %": 100 * (a <= 10).mean()}


def table(groups, model):
    rows = {name: score(df, model) for name, df in groups}
    return pd.DataFrame({k: v for k, v in rows.items() if v}).T


def show(title, tbl):
    print(f"\n{title}")
    if tbl.empty:
        print("  (no data)")
        return
    tbl = tbl.copy()
    tbl["n"] = tbl["n"].astype(int)
    print(tbl.to_string(float_format=lambda v: f"{v:.2f}"))


def report(pred, form, out_dir):
    main = f"formula_{form}"
    # Compare models on exactly the same eruptions.
    common = pred.dropna(subset=list(MODELS))
    known = common[common["recorded"] != "nothing"]
    compare = lambda df: table([(label, df.assign(m=df[m])) for m, label in MODELS.items()], "m")
    tables = {
        "models": compare(common),
        "models_type_known": compare(known),
        "by_case": table(pred.groupby("case"), main),
        "by_recorded": table(pred.groupby("recorded"), main),
        "by_case_and_recorded": table(
            [(f"{c} / {r}", g) for (c, r), g in pred.groupby(["case", "recorded"])], main),
        "by_year": table(pred.groupby(pred["utc"].dt.year), main),
    }
    show(f"MODELS on the same {len(common):,} predictions (bias = actual - predicted, minutes)",
         tables["models"])
    show(f"MODELS where the type or duration was recorded ({len(known):,} predictions)",
         tables["models_type_known"])
    show(f"FORM {form} by case, all {len(pred):,} predictions", tables["by_case"])
    show(f"FORM {form} by what was recorded for the just-observed eruption", tables["by_recorded"])
    show(f"FORM {form} by case and record", tables["by_case_and_recorded"])
    show(f"FORM {form} by year", tables["by_year"])

    out_dir.mkdir(parents=True, exist_ok=True)
    pred.to_csv(out_dir / "predictions.csv", index=False, float_format="%.3f")
    pd.concat(tables, names=["table", "group"]).round(3).to_csv(out_dir / "summary.csv")
    print(f"\nWrote {out_dir / 'predictions.csv'} and {out_dir / 'summary.csv'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=HERE / "data" / "api",
                    help="API JSON directory/file, or a GeyserTimes archive .tsv/.csv(.gz)")
    ap.add_argument("--download", action="store_true", help="fetch from the GeyserTimes API into --data first")
    ap.add_argument("--start", type=int, default=2020, help="first year (default 2020)")
    ap.add_argument("--end", type=int, default=dt.datetime.now(dt.timezone.utc).year, help="last year")
    ap.add_argument("--form", choices=["A", "B"], default="B", help="form used in the breakdowns (default B)")
    ap.add_argument("--window", type=int, default=50, help="Long->Long intervals in the baseline, 25-100 (default 50)")
    ap.add_argument("--timed-only", action="store_true", help="score only eruptions with a timed duration")
    ap.add_argument("--exact-only", action="store_true", help="drop predictions touching an ie/ns (approximate) time")
    ap.add_argument("--out", type=Path, default=HERE / "results")
    args = ap.parse_args()
    if args.window < 25:
        ap.error("--window must be at least 25 (the sheet specifies 25 to 100)")

    if args.download:
        print("Downloading from GeyserTimes...")
        gt.download(args.start, args.end, args.data)
    if not args.data.exists():
        ap.error(f"{args.data} does not exist; run with --download, or pass --data")

    eruptions, counts = gt.clean(gt.read_raw(args.data))
    year = pd.to_datetime(eruptions["time"], unit="s", utc=True).dt.year
    eruptions = eruptions[year.between(args.start, args.end)].reset_index(drop=True)
    for k, v in counts.items():
        print(f"{v:>9,}  {k}")
    print(f"{len(eruptions):>9,}  in {args.start}-{args.end}")

    pred, skipped = run(eruptions, window=args.window)
    for k, v in skipped.items():
        print(f"{v:>9,}  skipped: {k}")
    if pred.empty:
        raise SystemExit("No predictions could be scored.")
    pred = add_refit(pred)
    if args.timed_only:
        pred = pred[pred["recorded"] == "timed"]
    if args.exact_only:
        pred = pred[~pred["approx_time"]]
    if pred.empty:
        raise SystemExit("No predictions left after filtering.")
    print(f"{len(pred):>9,}  predictions scored")
    report(pred, args.form, args.out)


if __name__ == "__main__":
    main()

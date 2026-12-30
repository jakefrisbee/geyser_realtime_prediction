# Old Faithful formula backtest

Backtests the "Old Faithful Geyser: Master Prediction Formula" reference sheet
against eruption records from [GeyserTimes](https://geysertimes.org).

```
pip install -r requirements.txt
python backtest.py --download      # fetch 2020-now from the API, then backtest
python backtest.py                 # rerun on the cached download
python backtest.py --data geysertimes_archive.tsv.gz --start 1970
```

Useful options: `--form A|B`, `--window 25..100`, `--timed-only`,
`--exact-only`, `--start`, `--end`. Results are printed and written to
`results/predictions.csv` and `results/summary.csv`. Tests: `python -m pytest`.

| File | Purpose |
|---|---|
| `formula.py` | The sheet's formula, Forms A and B, with default durations |
| `data.py` | Download, parse durations, merge duplicate reports |
| `backtest.py` | Walk-forward backtest, benchmarks, report |

## Method

Eruptions are replayed in order. Each prediction uses only what was known when
the just-observed eruption happened, including the rolling baseline.

- **Scored** only when the intervals before and after are both 40-140 min.
  Anything else means a missed or mis-entered eruption. This filter looks at the
  outcome, so genuinely extreme intervals are not counted against any model.
- **Baseline**: mean of the last 50 Long->Long intervals from the past 90 days
  (at least 25). It includes the interval just completed.
- **Preceding type**: the recorded type if there is one, otherwise the sheet's
  `I_n < 80` rule.
- **Nothing recorded**: treated as Long, as the sheet says. If it was really
  Short, the prediction is about 30 min late and is scored that way.

Benchmarks: a rolling mean of all intervals, a rolling mean by type (no duration
or rebound terms), and the sheet's own terms refit every half-year on the
preceding three years only.

## Reading the results

The sheet says its coefficients were calibrated on 2020-2026. **Scores for those
years are in-sample**, so they flatter the formula. The "refit on past only" row
is the fairer estimate of how this equation does on data it has not seen. Years
before 2020 were not used for calibration but had shorter intervals, so they test
a different regime (including whether the fixed 80-minute cutoff holds).

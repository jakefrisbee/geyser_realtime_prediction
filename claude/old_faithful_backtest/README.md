# Old Faithful formula backtest

Backtests the "Old Faithful Geyser: Master Prediction Formula" reference sheet
against eruption records from [GeyserTimes](https://geysertimes.org).

```
pip install -r requirements.txt
python backtest.py --download      # fetch 2020-now from the API, then backtest
python backtest.py                 # rerun on the cached download
python backtest.py --download --start 1970 --end 2019   # history, about 5 min the first time
```

`--data` also accepts a GeyserTimes archive export (.tsv/.csv, optionally .gz),
but that path has not been tried on a real export.

Useful options: `--form A|B`, `--window 25..100`, `--timed-only`,
`--exact-only`, `--start`, `--end`. Results are printed and written to
`results/predictions.csv` and `results/summary.csv`. Tests: `python -m pytest`.

| File | Purpose |
|---|---|
| `formula.py` | The sheet's formula, Forms A and B, with default durations |
| `data.py` | Download, parse durations, merge duplicate reports |
| `backtest.py` | Walk-forward backtest, benchmarks, report |
| `compare_nps.py` | Comparison with logged National Park Service predictions |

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

## Results (data downloaded 2026-12-30)

Mean absolute error in minutes, on predictions where the just-observed
eruption's type or duration was recorded:

| Model | 1970-1999 | 2000-2009 | 2010-2019 | 2020-2026 (in-sample) |
|---|---|---|---|---|
| Predictions | 35,069 | 4,201 | 25,924 | 15,242 |
| Formula, Form B | 7.97 | 4.71 | 4.91 | 5.22 |
| Formula, Form A | 11.69 | 5.16 | 5.27 | 5.23 |
| Same terms, refit on past only | 4.96 | 4.91 | 4.99 | 5.21 |
| Rolling mean by type | 5.74 | 4.98 | 5.23 | 5.79 |
| Rolling mean, all intervals | 12.19 | 5.07 | 6.19 | 10.47 |

- Form B is the better form: equal to A today, and it holds up when the baseline
  shifts because it is centred on it.
- The Short equation has a fixed 45.62 intercept, so it does not follow the
  baseline. In 1970-1999 (baseline 71-86 min) it predicted 13 min too long; in
  2010-2019, 3 min too long. In 2020-2026 the bias is 0.3 min.
- When nothing is recorded, about 15% of 2020-2026 eruptions turn out to have been
  Short, and error rises to 9.2 min. Such
  entries jumped to 43% of those scored since October 2026.

## Comparison with NPS predictions, 2025-2026

`python compare_nps.py` (after `backtest.py --download --start 2021`).

The GeyserTimes API documents only `predictions_latest`, which returns active
predictions, not past ones. The comparison instead uses observers' notes such as
"GT: 1231 / NPS: 1237", nearly all by one webcam observer, daytime only.
263 eruptions have one; 238 could be compared.

| Same 238 eruptions | MAE (min) | Bias | Within 10 min |
|---|---|---|---|
| NPS | 5.85 | +1.00 | 85.7% |
| Formula, Form B | 5.58 | -0.29 | 85.7% |
| Formula, Form A | 5.45 | +1.19 | 87.0% |
| Same terms, refit on past only | 5.40 | +0.19 | 87.0% |
| Rolling mean by type | 6.04 | +0.74 | 81.5% |

This is a statistical tie: NPS minus Form B is +0.27 min, 95% interval -0.31 to
+0.78. Dropping the three largest NPS misses, which could be logging errors,
shrinks the gap to 0.11.

- 22 more eruptions had an NPS prediction (mean error 5.3 min) but none from the
  formula, because the preceding eruptions were not all recorded.
- NPS predicted live. The formula gets eruption records as they stand today,
  including types some observers filled in later, sometimes from the NPS prediction.
- 2025-2026 is inside the formula's calibration period.

## Data licence

Contains information from [GeyserTimes](https://geysertimes.org), which is made
available here under the [Open Database License (ODbL)](https://opendatacommons.org/licenses/odbl/).

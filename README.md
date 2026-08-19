geyser_realtime_prediction
==========================

A dashboard for Yellowstone geyser eruption predictions, built on
[GeyserTimes.org](https://geysertimes.org) data. It shows a live prediction for each
predictable geyser with a window that **tightens as time passes**, and scores historical
NPS and GeyserTimes predictions against what actually erupted.

Geysers covered: Old Faithful, Castle, Daisy, Grand, Riverside, Beehive, Artemisia,
Great Fountain, and Lion.

Quick start
-----------

```bash
pip install -r requirements.txt

python -m geyserdash.ingest demo        # synthetic data, so the UI runs offline
uvicorn geyserdash.web:app --reload     # http://127.0.0.1:8000
```

With API access (see *Current status*):

```bash
python -m geyserdash.gtclient probe     # report what the live API returns
python -m geyserdash.ingest resolve     # match the unresolved geyser IDs
python -m geyserdash.ingest backfill    # load history
python -m geyserdash.ingest sync        # incremental update; safe to re-run
```

Requires Python 3.11+.

How the prediction works
------------------------

Given elapsed time `t` since a geyser's last eruption, every historical interval shorter
than `t` describes an eruption that would already have happened, so it is discarded. The
point estimate and window are read off the quantiles of what remains. As `t` grows the
surviving sample concentrates in the upper tail, and the window narrows and slides
forward on its own — a static "±90 min" says the same thing ninety minutes in as it does
seven hours in, when the two situations are nothing alike.

This is the empirical, censoring-free cousin of a Kaplan-Meier conditional survival
estimate, which is what phase 2 replaces it with.

Observation gaps
----------------

Geyser eruptions are overwhelmingly human-observed. Overnight, in winter, and in bad
weather, nobody logs them — so subtracting consecutive logged timestamps across such a
gap yields a *multiple* of the true interval, not the interval.

Every computed gap is therefore labelled rather than trusted:

| Label | Meaning | Used for fitting? |
|---|---|---|
| `clean` | Both ends observed, span plausible | Yes |
| `suspect` | No known gap, but implausibly long — likely a missed eruption | No |
| `censored` | An observation gap intervenes; known only *not* to have erupted up to the moment observation stopped | Not in phase 1; the core input in phase 2 |

The same rule governs accuracy scoring: a prediction whose target eruption falls inside
an observation gap is excluded and counted separately, because scoring against the next
logged eruption there measures how long the observers were away rather than forecast
skill. The excluded count is always shown alongside the hit rate.

A consequence worth knowing: geysers whose interval exceeds a day (Beehive, Artemisia)
can have **zero** clean intervals, since every interval spans a night. For those, the
censored observations are not a refinement — they are the only available signal.

Current status
--------------

Phase 1 is built: ingest, storage, interval cleaning, the conditional-window predictor,
the accuracy backtest, and three web views.

**`geysertimes.org` is not on this environment's network egress allowlist**, so the API
client has never run against the live service. Consequences:

- `https://geysertimes.org/api/v5/geysers` is **confirmed to respond** (verified by the
  repo owner from outside this environment), so the `v5` base and the `geysers` path are
  correct. The `entries`, `predictions`, and `?since=` shapes remain unverified.
- Field names in `geyserdash/gtclient.py` are inferred from the 2014 script's usage plus
  likely modern spellings, and resolved through candidate key lists. Run
  `python -m geyserdash.gtclient probe` once access is granted to correct them from
  evidence.
- Four geyser IDs (Beehive, Artemisia, Great Fountain, Lion) plus Beehive's Indicator are
  recorded as `None` rather than guessed — a wrong ID would silently attach one geyser's
  eruptions to another's name. `python -m geyserdash.ingest resolve` fills them in.
  If the host is blocked where this runs but reachable from your machine, save the
  response of `https://geysertimes.org/api/v5/geysers` and resolve offline:

  ```bash
  python -m geyserdash.ingest resolve --file catalogue.json
  ```

  The matcher reports exact and substring matches separately and refuses to
  auto-resolve ambiguous ones — "Beehive" is a prefix of "Beehive's Indicator" and
  "Lion" of "Lioness", so a naive substring match would pick the wrong geyser.
- "Fountain" is ambiguous: NPS publishes predictions for *Great Fountain*, while
  *Fountain* is a separate geyser. Great Fountain is the current default.
- Everything shipped so far is verified against synthetic fixtures and the `demo`
  dataset, never against real observations.

Phase 2 (planned)
-----------------

Survival analysis via `lifelines`: Kaplan-Meier conditional survival and Nelson-Aalen
cumulative hazard, with the censored intervals entering the fit properly, and covariates
(previous eruption duration, major/minor, time of day, season, neighbouring-geyser
state) through a Weibull AFT or Cox model.

It plugs in behind the existing `predict.Predictor` protocol and registers as just
another prediction source, so `accuracy.py` ranks it head-to-head against NPS and
GeyserTimes on identical metrics. That comparison is the reason the accuracy layer was
built first.

Layout
------

```
geyserdash/
  config.py     geyser registry: IDs, seed priors, per-geyser quirks
  gtclient.py   GeyserTimes API client (UNVERIFIED — see Current status)
  ingest.py     resolve / backfill / sync / rebuild / demo
  db.py         SQLite schema; UTC epoch seconds, raw payloads retained
  intervals.py  clean / suspect / censored classification
  predict.py    Predictor protocol + conditional-quantile predictor
  accuracy.py   scoring, bias, hit rate, gap exclusion
  service.py    query layer for the views
  charts.py     inline-SVG rendering (no CDN, works offline)
  web.py        FastAPI routes
python/
  old_faithful_simple.py   the original 2014 script, kept unchanged for reference
```

`python/old_faithful_simple.py` is Python 2 and does not run on a modern interpreter. It
is retained as the source of the five known geyser IDs and the January 2014 NPS interval
constants, which live on in `config.py` as documented fallback priors.

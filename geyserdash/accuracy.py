"""Score prediction sources against what actually erupted.

Answers the question the dashboard exists for: when NPS or GeyserTimes says Grand will
go at 14:30 +/- 90 min, how often is that right, how far off is it typically, and does
it lean early or late?

Scoring is by **source label**, not by source type. NPS, GeyserTimes, and any model
implementing ``predict.Predictor`` are all just strings in the ``source`` column, so a
phase-2 Kaplan-Meier model is ranked head-to-head against the humans on identical
metrics with no extra plumbing. That comparability is the reason the accuracy layer is
built before the fancier model rather than after it.

The subtle part is deciding which predictions may be scored at all. A prediction is only
scorable if we actually witnessed the eruption it was about. When observation lapses
between a prediction being issued and the next *logged* eruption, that logged eruption is
probably not the one predicted -- an earlier one went unwitnessed. Scoring against it
measures how long the observers were away, not how good the forecast was, and it does so
in a biased direction: it manufactures large late-looking errors. Those predictions are
excluded and counted, and the count is shown in the UI. A hit rate quoted without the
number of unscorable predictions behind it is not a meaningful number.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from .intervals import Coverage


class Excluded(StrEnum):
    NO_SUBSEQUENT_ERUPTION = "no_subsequent_eruption"
    """Nothing logged after the prediction was issued -- the record simply ends."""

    OBSERVATION_GAP = "observation_gap"
    """Observation lapsed between issuance and the next logged eruption, so the
    eruption we would score against is probably not the one predicted."""


@dataclass(frozen=True)
class StoredPrediction:
    id: int
    geyser_slug: str
    source: str
    issued_at_utc: int
    predicted_for_utc: int
    window_minutes: float | None = None


@dataclass(frozen=True)
class Scored:
    prediction_id: int
    geyser_slug: str
    source: str
    predicted_for_utc: int
    actual_utc: int
    error_minutes: float
    """Signed, ``actual - predicted``. **Positive means the eruption came later than
    predicted** -- i.e. the source predicted too early. Negative means it predicted too
    late. The sign convention matters for reading bias and is easy to invert by
    accident, so it is stated here rather than left implicit."""
    window_minutes: float | None

    @property
    def abs_error_minutes(self) -> float:
        return abs(self.error_minutes)

    @property
    def within_window(self) -> bool | None:
        """``None`` when the source stated no window -- unknowable, not a miss."""
        if self.window_minutes is None:
            return None
        return self.abs_error_minutes <= self.window_minutes


@dataclass(frozen=True)
class Stats:
    source: str
    geyser_slug: str | None
    n_scored: int
    n_excluded: int
    excluded_reasons: dict[str, int]
    mae_minutes: float | None
    median_ae_minutes: float | None
    bias_minutes: float | None
    """Mean signed error. Positive => this source runs early (eruptions arrive after
    its predictions); negative => it runs late."""
    hit_rate: float | None
    n_with_window: int
    p90_ae_minutes: float | None

    @property
    def leans(self) -> str:
        if self.bias_minutes is None:
            return "unknown"
        if self.bias_minutes > 1:
            return "early"
        if self.bias_minutes < -1:
            return "late"
        return "balanced"


def score_one(
    prediction: StoredPrediction,
    eruption_times: Sequence[int],
    coverage: Coverage,
) -> Scored | tuple[None, Excluded]:
    """Match a prediction to the eruption it was about, or explain why we cannot.

    ``eruption_times`` must be this geyser's own eruption timestamps, ascending.
    """
    actual = next((t for t in eruption_times if t > prediction.issued_at_utc), None)
    if actual is None:
        return (None, Excluded.NO_SUBSEQUENT_ERUPTION)

    if coverage.gap_between(prediction.issued_at_utc, actual) is not None:
        return (None, Excluded.OBSERVATION_GAP)

    return Scored(
        prediction_id=prediction.id,
        geyser_slug=prediction.geyser_slug,
        source=prediction.source,
        predicted_for_utc=prediction.predicted_for_utc,
        actual_utc=actual,
        error_minutes=(actual - prediction.predicted_for_utc) / 60.0,
        window_minutes=prediction.window_minutes,
    )


def score_all(
    predictions: Iterable[StoredPrediction],
    eruptions_by_geyser: dict[str, Sequence[int]],
    coverage: Coverage,
) -> tuple[list[Scored], dict[str, int]]:
    """Score every prediction, returning the successes and a tally of exclusions."""
    scored: list[Scored] = []
    excluded: dict[str, int] = {}
    for pred in predictions:
        times = eruptions_by_geyser.get(pred.geyser_slug, ())
        result = score_one(pred, times, coverage)
        if isinstance(result, Scored):
            scored.append(result)
        else:
            reason = result[1].value
            excluded[reason] = excluded.get(reason, 0) + 1
    return scored, excluded


def summarise(
    scored: Sequence[Scored],
    source: str,
    geyser_slug: str | None = None,
    n_excluded: int = 0,
    excluded_reasons: dict[str, int] | None = None,
) -> Stats:
    """Aggregate already-filtered scores into headline metrics."""
    errors = [s.error_minutes for s in scored]
    abs_errors = sorted(s.abs_error_minutes for s in scored)
    windowed = [s for s in scored if s.within_window is not None]
    hits = [s for s in windowed if s.within_window]

    return Stats(
        source=source,
        geyser_slug=geyser_slug,
        n_scored=len(scored),
        n_excluded=n_excluded,
        excluded_reasons=dict(excluded_reasons or {}),
        mae_minutes=statistics.fmean(abs_errors) if abs_errors else None,
        median_ae_minutes=statistics.median(abs_errors) if abs_errors else None,
        bias_minutes=statistics.fmean(errors) if errors else None,
        hit_rate=(len(hits) / len(windowed)) if windowed else None,
        n_with_window=len(windowed),
        p90_ae_minutes=_p90(abs_errors) if abs_errors else None,
    )


def by_source(
    scored: Sequence[Scored], excluded: dict[str, int] | None = None
) -> list[Stats]:
    """Headline table: one row per prediction source, best MAE first.

    Exclusions are not attributed per source here -- they are a property of observation
    coverage, which is shared. The total is carried on every row so the caller cannot
    render a hit rate without it being visible.
    """
    sources = sorted({s.source for s in scored})
    total_excluded = sum((excluded or {}).values())
    rows = [
        summarise(
            [s for s in scored if s.source == src],
            source=src,
            n_excluded=total_excluded,
            excluded_reasons=excluded,
        )
        for src in sources
    ]
    return sorted(rows, key=lambda r: (r.mae_minutes is None, r.mae_minutes))


def by_source_and_geyser(scored: Sequence[Scored]) -> list[Stats]:
    """Per-geyser breakdown, since a source can be excellent on Old Faithful and
    useless on Grand -- an aggregate number hides exactly that."""
    keys = sorted({(s.source, s.geyser_slug) for s in scored})
    return [
        summarise(
            [s for s in scored if s.source == src and s.geyser_slug == slug],
            source=src,
            geyser_slug=slug,
        )
        for src, slug in keys
    ]


def error_histogram(
    scored: Sequence[Scored], bin_minutes: float = 5.0, limit: float = 60.0
) -> list[tuple[float, int]]:
    """Signed-error distribution, for showing *shape* rather than just a mean.

    Two sources can share an MAE while one is unbiased-but-noisy and the other
    consistently early; only the distribution distinguishes them. Errors beyond
    ``limit`` are clamped into the end bins so outliers stay visible instead of
    stretching the axis flat.
    """
    if not scored:
        return []
    bins: dict[float, int] = {}
    edge = limit - (limit % bin_minutes)
    for s in scored:
        clamped = max(-edge, min(edge, s.error_minutes))
        key = bin_minutes * round(clamped / bin_minutes)
        bins[key] = bins.get(key, 0) + 1
    return sorted(bins.items())


def _p90(sorted_abs_errors: Sequence[float]) -> float:
    if len(sorted_abs_errors) == 1:
        return float(sorted_abs_errors[0])
    pos = 0.9 * (len(sorted_abs_errors) - 1)
    low = int(pos)
    high = min(low + 1, len(sorted_abs_errors) - 1)
    frac = pos - low
    return float(sorted_abs_errors[low] * (1 - frac) + sorted_abs_errors[high] * frac)

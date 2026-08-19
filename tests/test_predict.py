"""Prediction: the window must tighten as time passes, and stay honest at the edges."""

from __future__ import annotations

import random

from geyserdash.config import BY_SLUG
from geyserdash.intervals import Interval, Quality
from geyserdash.predict import (
    EmpiricalPredictor,
    conditional_samples,
    percentile,
)

OF = BY_SLUG["old-faithful"]
ARTEMISIA = BY_SLUG["artemisia"]
LAST = 1_700_000_000


def intervals_from(values, prev_kind=None, quality=Quality.CLEAN):
    return [
        Interval(i, i + 1, v, v, quality, prev_kind) for i, v in enumerate(values)
    ]


def realistic_old_faithful(n: int = 300, seed: int = 11):
    rng = random.Random(seed)
    return intervals_from([rng.gauss(90, 12) for _ in range(n)])


def test_percentile_interpolates() -> None:
    assert percentile([10, 20, 30], 0.0) == 10
    assert percentile([10, 20, 30], 0.5) == 20
    assert percentile([10, 20, 30], 1.0) == 30
    assert percentile([10, 20], 0.5) == 15
    assert percentile([42], 0.9) == 42


def test_conditional_samples_drops_already_ruled_out_intervals() -> None:
    assert conditional_samples([60, 70, 80, 90], 0) == [60, 70, 80, 90]
    assert conditional_samples([60, 70, 80, 90], 75) == [80, 90]
    assert conditional_samples([60, 70, 80, 90], 95) == []


def test_window_tightens_as_time_passes() -> None:
    """The headline behaviour: the same geyser and model give a progressively
    narrower window the longer it has already been."""
    ivs = realistic_old_faithful()
    predictor = EmpiricalPredictor()

    widths = []
    for elapsed in (0, 30, 60, 75, 85, 95):
        pred = predictor.predict(OF, ivs, LAST, LAST + elapsed * 60)
        assert pred.confidence == "fitted"
        widths.append(pred.window_minutes)

    assert widths == sorted(widths, reverse=True), f"window must not widen: {widths}"
    assert widths[0] > widths[-1] * 2, "should tighten substantially, not marginally"


def test_window_never_opens_in_the_past() -> None:
    ivs = realistic_old_faithful()
    now = LAST + 88 * 60
    pred = EmpiricalPredictor().predict(OF, ivs, LAST, now)

    assert pred.window_lo_utc >= now
    assert pred.point_utc >= now
    assert pred.window_hi_utc >= pred.window_lo_utc


def test_overdue_does_not_collapse_to_a_false_precision() -> None:
    """Past the end of the record there is no data. The window must not shrink to
    near-nothing, which would assert the eruption is essentially certain right now."""
    ivs = realistic_old_faithful()
    predictor = EmpiricalPredictor()

    fitted = predictor.predict(OF, ivs, LAST, LAST + 95 * 60)
    overdue = predictor.predict(OF, ivs, LAST, LAST + 200 * 60)

    assert overdue.confidence == "overdue"
    assert overdue.window_minutes > fitted.window_minutes
    assert overdue.window_lo_utc == LAST + 200 * 60
    assert "extrapolated" in overdue.basis


def test_falls_back_to_seed_prior_when_history_is_thin() -> None:
    pred = EmpiricalPredictor().predict(OF, intervals_from([90, 92]), LAST, LAST)

    assert pred.confidence == "seed"
    assert pred.point_utc == LAST + 95 * 60, "long-eruption seed interval"
    assert pred.window_minutes == 20, "+/- 10 min"
    assert "2014" in pred.basis


def test_seed_prior_honours_short_eruption_split() -> None:
    pred = EmpiricalPredictor().predict(
        OF, intervals_from([90]), LAST, LAST, last_kind="short"
    )
    assert pred.point_utc == LAST + 62 * 60


def test_seed_prior_applies_in_eruption_adjustment() -> None:
    """The 'ie' correction the original script defined but crashed on: an eruption
    logged already in progress started earlier than its timestamp says."""
    plain = EmpiricalPredictor().predict(OF, intervals_from([90]), LAST, LAST)
    ie = EmpiricalPredictor().predict(
        OF, intervals_from([90]), LAST, LAST, last_in_eruption=True
    )

    assert ie.point_utc == plain.point_utc - 2 * 60, "interval shortened by 2 min"
    # ie_window_adj widens the +/- by 1 min, so total width grows by 2.
    assert ie.window_minutes == plain.window_minutes + 2, "window widened"
    assert "in-progress" in ie.basis


def test_no_history_and_no_seed_refuses_to_guess() -> None:
    pred = EmpiricalPredictor().predict(ARTEMISIA, [], LAST, LAST + 60)

    assert pred.confidence == "none"
    assert pred.point_utc is None
    assert pred.window_minutes is None


def test_no_eruption_on_record() -> None:
    pred = EmpiricalPredictor().predict(OF, realistic_old_faithful(), None, LAST)

    assert pred.confidence == "none"
    assert pred.last_eruption_utc is None


def test_censored_and_suspect_intervals_never_reach_the_fit() -> None:
    """A distribution built from 90-min truths plus inflated junk must not shift."""
    good = intervals_from([90.0] * 40)
    junk = [
        Interval(900, 901, 540.0, 540.0, Quality.CENSORED, None),
        Interval(902, 903, 270.0, 270.0, Quality.SUSPECT, None),
    ]
    pred = EmpiricalPredictor().predict(OF, good + junk, LAST, LAST)

    assert pred.n_samples == 40
    assert pred.window_hi_utc <= LAST + 91 * 60


def test_sub_population_preferred_when_it_has_enough_data() -> None:
    short_ivs = intervals_from([62.0] * 20, prev_kind="short")
    long_ivs = intervals_from([95.0] * 20, prev_kind="long")
    combined = short_ivs + long_ivs

    after_short = EmpiricalPredictor().predict(
        OF, combined, LAST, LAST, last_kind="short"
    )
    after_long = EmpiricalPredictor().predict(
        OF, combined, LAST, LAST, last_kind="long"
    )

    assert after_short.point_utc < after_long.point_utc
    assert "after a short eruption" in after_short.basis
    assert after_short.n_samples == 20, "pooled data would have been 40"

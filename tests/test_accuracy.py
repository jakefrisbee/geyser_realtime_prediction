"""Accuracy scoring, including the sign convention and the exclusion rules."""

from __future__ import annotations

from geyserdash import accuracy as acc
from geyserdash.intervals import Coverage, coverage_from_activity

T0 = 1_700_000_000
NO_GAPS = Coverage(())


def pred(
    pid: int,
    predicted_offset_min: float,
    issued_offset_min: float = 0.0,
    window: float | None = 10.0,
    source: str = "nps",
    slug: str = "old-faithful",
) -> acc.StoredPrediction:
    return acc.StoredPrediction(
        id=pid,
        geyser_slug=slug,
        source=source,
        issued_at_utc=int(T0 + issued_offset_min * 60),
        predicted_for_utc=int(T0 + predicted_offset_min * 60),
        window_minutes=window,
    )


def test_positive_error_means_the_source_predicted_too_early() -> None:
    """Sign convention, pinned explicitly because inverting it silently flips every
    bias figure in the dashboard."""
    predicted_at = 90
    actual_at = 105  # eruption arrived 15 min after the prediction

    scored = acc.score_one(pred(1, predicted_at), [int(T0 + actual_at * 60)], NO_GAPS)

    assert isinstance(scored, acc.Scored)
    assert scored.error_minutes == 15
    assert acc.summarise([scored], "nps").leans == "early"


def test_negative_error_means_the_source_predicted_too_late() -> None:
    scored = acc.score_one(pred(1, 90), [int(T0 + 75 * 60)], NO_GAPS)

    assert isinstance(scored, acc.Scored)
    assert scored.error_minutes == -15
    assert acc.summarise([scored], "nps").leans == "late"


def test_window_hit_and_miss() -> None:
    hit = acc.score_one(pred(1, 90, window=10), [int(T0 + 95 * 60)], NO_GAPS)
    miss = acc.score_one(pred(2, 90, window=10), [int(T0 + 115 * 60)], NO_GAPS)

    assert hit.within_window is True
    assert miss.within_window is False


def test_missing_window_is_unknowable_not_a_miss() -> None:
    scored = acc.score_one(pred(1, 90, window=None), [int(T0 + 200 * 60)], NO_GAPS)

    assert scored.within_window is None
    stats = acc.summarise([scored], "nps")
    assert stats.hit_rate is None
    assert stats.n_with_window == 0
    assert stats.mae_minutes == 110


def test_prediction_is_excluded_when_observation_lapsed() -> None:
    """The eruption logged after an observation gap is probably not the one that was
    predicted, so scoring against it would invent a huge late-looking error."""
    issued = T0
    actual = int(T0 + 12 * 60 * 60)
    coverage = coverage_from_activity([issued, actual])

    result = acc.score_one(pred(1, 90), [actual], coverage)

    assert result == (None, acc.Excluded.OBSERVATION_GAP)


def test_prediction_is_excluded_when_nothing_erupted_after() -> None:
    result = acc.score_one(pred(1, 90, issued_offset_min=500), [int(T0 + 60 * 60)], NO_GAPS)

    assert result == (None, acc.Excluded.NO_SUBSEQUENT_ERUPTION)


def test_matched_eruption_is_the_first_one_after_issuance() -> None:
    times = [int(T0 + m * 60) for m in (-30, 88, 178)]
    scored = acc.score_one(pred(1, 90), times, NO_GAPS)

    assert scored.actual_utc == int(T0 + 88 * 60)
    assert scored.error_minutes == -2


def test_score_all_tallies_exclusions() -> None:
    actual = int(T0 + 12 * 60 * 60)
    coverage = coverage_from_activity([T0, actual])
    predictions = [pred(1, 90), pred(2, 95, issued_offset_min=900)]

    scored, excluded = acc.score_all(
        predictions, {"old-faithful": [actual]}, coverage
    )

    assert scored == []
    assert excluded == {
        acc.Excluded.OBSERVATION_GAP.value: 1,
        acc.Excluded.NO_SUBSEQUENT_ERUPTION.value: 1,
    }


def test_by_source_ranks_by_mae_and_carries_exclusions() -> None:
    times = [int(T0 + 100 * 60)]
    scored = [
        acc.score_one(pred(1, 98, source="geysertimes"), times, NO_GAPS),
        acc.score_one(pred(2, 70, source="nps"), times, NO_GAPS),
    ]
    rows = acc.by_source(scored, excluded={"observation_gap": 4})

    assert [r.source for r in rows] == ["geysertimes", "nps"]
    assert rows[0].mae_minutes == 2
    assert rows[1].mae_minutes == 30
    assert all(r.n_excluded == 4 for r in rows), "exclusions visible on every row"


def test_summary_statistics() -> None:
    times = [int(T0 + 100 * 60)]
    errors = (-20, -5, 0, 5, 40)
    scored = [
        acc.score_one(pred(i, 100 - e, window=10), times, NO_GAPS)
        for i, e in enumerate(errors)
    ]
    stats = acc.summarise(scored, "nps")

    assert stats.n_scored == 5
    assert stats.bias_minutes == 4.0
    assert stats.median_ae_minutes == 5.0
    assert stats.mae_minutes == 14.0
    assert stats.hit_rate == 3 / 5


def test_by_source_and_geyser_separates_per_geyser_performance() -> None:
    scored = [
        acc.score_one(pred(1, 98, slug="old-faithful"), [int(T0 + 100 * 60)], NO_GAPS),
        acc.score_one(pred(2, 40, slug="grand"), [int(T0 + 100 * 60)], NO_GAPS),
    ]
    rows = acc.by_source_and_geyser(scored)

    by_slug = {r.geyser_slug: r for r in rows}
    assert by_slug["old-faithful"].mae_minutes == 2
    assert by_slug["grand"].mae_minutes == 60


def test_error_histogram_clamps_outliers_into_end_bins() -> None:
    times = [int(T0 + 100 * 60)]
    scored = [
        acc.score_one(pred(1, 100), times, NO_GAPS),      # 0
        acc.score_one(pred(2, 96), times, NO_GAPS),       # +4 -> +5 bin
        acc.score_one(pred(3, 1000), times, NO_GAPS),     # huge negative -> clamped
    ]
    hist = acc.error_histogram(scored, bin_minutes=5.0, limit=60.0)

    assert dict(hist)[-60.0] == 1, "outlier clamped, still counted"
    assert sum(count for _, count in hist) == 3


def test_empty_inputs() -> None:
    stats = acc.summarise([], "nps")

    assert stats.n_scored == 0
    assert stats.mae_minutes is None
    assert stats.hit_rate is None
    assert stats.leans == "unknown"
    assert acc.by_source([]) == []
    assert acc.error_histogram([]) == []

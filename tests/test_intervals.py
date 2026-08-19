"""Interval cleaning: the layer that decides which numbers are real."""

from __future__ import annotations

from geyserdash import intervals as iv
from geyserdash.config import BY_SLUG

OF = BY_SLUG["old-faithful"]
CASTLE = BY_SLUG["castle"]
T0 = 1_700_000_000


def series(*offsets_minutes: float) -> list[iv.Eruption]:
    return [
        iv.Eruption(id=i, time_utc=int(T0 + m * 60))
        for i, m in enumerate(offsets_minutes)
    ]


def test_regular_series_is_all_clean() -> None:
    erupt = series(*[i * 90 for i in range(12)])
    cov = iv.coverage_from_activity([e.time_utc for e in erupt])
    out = iv.build(OF, erupt, cov)

    assert iv.quality_counts(out) == {"clean": 11, "suspect": 0, "censored": 0}
    assert all(i.minutes == 90 for i in out)


def test_missed_eruption_under_nominal_coverage_is_suspect() -> None:
    """A doubled span with no coverage gap means an eruption was missed while
    somebody was nominally watching. It must not enter the fitted distribution."""
    offsets = [i * 90 for i in range(8)]
    offsets.append(offsets[-1] + 180)  # one eruption missed
    offsets += [offsets[-1] + 90 * i for i in range(1, 5)]
    erupt = series(*offsets)
    cov = iv.coverage_from_activity([e.time_utc for e in erupt])

    out = iv.build(OF, erupt, cov)
    counts = iv.quality_counts(out)

    assert counts["suspect"] == 1
    assert counts["censored"] == 0
    suspect = next(i for i in out if i.quality is iv.Quality.SUSPECT)
    assert suspect.span_minutes == 180
    assert 180 not in iv.clean_minutes(out)


def test_observation_gap_produces_right_censored_interval() -> None:
    """The central case. Basin-wide observation stops 45 min after our geyser's last
    eruption and resumes 9 hours later. The raw span is a fiction; what is actually
    known is that it had not erupted for 45 minutes."""
    erupt = series(0, 90, 180, 270, 360, 360 + 540)
    last_before_night = erupt[-2].time_utc

    # Another geyser is logged 45 min after ours, then the basin goes quiet.
    other_geyser_activity = [last_before_night + 45 * 60]
    cov = iv.coverage_from_activity(
        [e.time_utc for e in erupt] + other_geyser_activity
    )

    out = iv.build(OF, erupt, cov)
    censored = [i for i in out if i.quality is iv.Quality.CENSORED]

    assert len(censored) == 1
    assert censored[0].span_minutes == 540, "raw span preserved for auditing"
    assert censored[0].minutes == 45, "modelled value is the censoring time"
    assert 540 not in iv.clean_minutes(out), "the fiction never reaches the fit"


def test_coverage_uses_basin_wide_activity_not_one_geyser() -> None:
    """A rare geyser's own silence is not evidence that nobody was watching."""
    artemisia = series(0, 600)  # 10 hours apart: normal for Artemisia
    frequent = [int(T0 + m * 60) for m in range(0, 600, 30)]

    alone = iv.coverage_from_activity([e.time_utc for e in artemisia])
    with_basin = iv.coverage_from_activity(
        [e.time_utc for e in artemisia] + frequent
    )

    assert alone.gaps, "in isolation the long span looks like an observation gap"
    assert not with_basin.gaps, "basin activity shows observers were present throughout"


def test_median_survives_contaminated_spans() -> None:
    """Classification is anchored on the median precisely so a minority of inflated
    spans cannot drag the reference value up and legitimise themselves."""
    offsets, t = [0.0], 0.0
    for _ in range(10):
        t += 90
        offsets.append(t)
    for _ in range(3):
        t += 270  # three badly inflated spans
        offsets.append(t)

    erupt = series(*offsets)
    cov = iv.Coverage(())  # force the ratio rule, no coverage gaps
    out = iv.build(OF, erupt, cov)

    assert iv.quality_counts(out)["suspect"] == 3
    assert set(iv.clean_minutes(out)) == {90.0}


def test_prev_kind_splits_on_configured_covariate() -> None:
    short = iv.Eruption(id=0, time_utc=T0, is_minor=True)
    long = iv.Eruption(id=1, time_utc=T0 + 62 * 60, is_minor=False)
    after = iv.Eruption(id=2, time_utc=T0 + 62 * 60 + 95 * 60, is_minor=False)

    out = iv.build(OF, [short, long, after], iv.Coverage(()))

    assert [i.prev_kind for i in out] == ["short", "long"]
    assert iv.clean_minutes(out, prev_kind="short") == [62.0]
    assert iv.clean_minutes(out, prev_kind="long") == [95.0]


def test_castle_splits_on_major_minor() -> None:
    major = iv.Eruption(id=0, time_utc=T0, is_major=True)
    minor = iv.Eruption(id=1, time_utc=T0 + 600 * 60, is_minor=True)
    nxt = iv.Eruption(id=2, time_utc=T0 + 600 * 60 + 300 * 60, is_major=True)

    out = iv.build(CASTLE, [major, minor, nxt], iv.Coverage(()))

    assert [i.prev_kind for i in out] == ["major", "minor"]


def test_degenerate_inputs() -> None:
    cov = iv.Coverage(())
    assert iv.build(OF, [], cov) == []
    assert iv.build(OF, series(0), cov) == []

    duplicates = [iv.Eruption(id=0, time_utc=T0), iv.Eruption(id=1, time_utc=T0)]
    assert iv.build(OF, duplicates, cov) == [], "zero-length spans are not intervals"


def test_build_sorts_unordered_input() -> None:
    unordered = [
        iv.Eruption(id=2, time_utc=T0 + 180 * 60),
        iv.Eruption(id=0, time_utc=T0),
        iv.Eruption(id=1, time_utc=T0 + 90 * 60),
    ]
    out = iv.build(OF, unordered, iv.Coverage(()))

    assert [i.from_eruption_id for i in out] == [0, 1]
    assert all(i.minutes == 90 for i in out)

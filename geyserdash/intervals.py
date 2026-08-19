"""Turn a series of observed eruptions into intervals we can actually model.

The naive computation -- subtract consecutive timestamps -- is wrong for this data, and
wrong in a direction that quietly inflates every downstream number.

Geyser eruptions are overwhelmingly *human*-observed. Overnight, in winter, and in bad
weather, nobody is standing there logging them. When observation resumes, the next
logged eruption is not the successor of the last logged one: some unknown number of
eruptions happened unwitnessed in between. Subtracting those two timestamps yields a
rough multiple of the true interval, not the interval. Feed those values into a
histogram and it grows a fake tail; feed them into a mean and it drifts high; score
predictions against them and observer coverage gets mistaken for forecast skill.

So every computed gap is labelled rather than trusted:

``CLEAN``
    Both endpoints observed, no coverage gap between them, and the span is plausible
    against the geyser's own typical interval. A real interval; safe to fit on.

``SUSPECT``
    No known coverage gap, but the span is implausibly long relative to this geyser's
    median -- most likely an eruption was missed while observation was nominally
    active. Excluded from fitting; surfaced in the UI as a data-quality signal.

``CENSORED``
    A known observation gap falls between the two eruptions. This is the statistically
    interesting case, and the one worth getting right: we do *not* know the interval,
    but we do know the geyser had not erupted as of the moment observation stopped.
    That makes it a **right-censored** observation, censored at (gap start - previous
    eruption), which is exactly the input Kaplan-Meier consumes in phase 2. Phase 1
    excludes these from fitting; it does not discard them.

Note the asymmetry: for a censored interval, ``minutes`` is the censoring time (how
long the geyser was *known* not to have erupted), while ``span_minutes`` keeps the raw
timestamp difference. Storing the raw span in ``minutes`` would smuggle exactly the
inflated value this module exists to catch back into the fit.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from .config import GeyserSpec

# A span with no logged eruption anywhere in the basin implies nobody was observing.
# Three hours is comfortably longer than the typical interval of the frequently-erupting,
# heavily-watched geysers (Old Faithful runs well under two hours), so a basin-wide
# silence this long is far better explained by absent observers than by every geyser
# happening to rest at once.
DEFAULT_QUIET_THRESHOLD_S = 3 * 60 * 60

# How many times its own median a span may reach before we stop believing it is a single
# interval. 1.5 sits above natural variation for the single-mode geysers while staying
# below the ~2x that a single missed eruption produces.
DEFAULT_SUSPECT_RATIO = 1.5

# Below this many clean intervals, a fitted distribution is not worth trusting and the
# predictor should fall back to seed priors.
MIN_CLEAN_INTERVALS = 8


class Quality(StrEnum):
    CLEAN = "clean"
    SUSPECT = "suspect"
    CENSORED = "censored"


@dataclass(frozen=True)
class Eruption:
    """One observed eruption, normalised away from whatever the API happens to return."""

    id: int
    time_utc: int
    duration_s: float | None = None
    is_major: bool | None = None
    is_minor: bool | None = None
    in_eruption: bool = False
    """Logged while already erupting, so the true start was somewhat earlier."""


@dataclass(frozen=True)
class Interval:
    from_eruption_id: int
    to_eruption_id: int
    minutes: float
    """Value to model on: the interval itself, or the censoring time when censored."""
    span_minutes: float
    """Raw difference between the two logged timestamps."""
    quality: Quality
    prev_kind: str | None
    """Sub-population of the preceding eruption -- 'short'/'long', 'major'/'minor'."""


@dataclass(frozen=True)
class Coverage:
    """Spans during which nobody appears to have been observing."""

    gaps: tuple[tuple[int, int], ...]

    def gap_between(self, start_utc: int, end_utc: int) -> tuple[int, int] | None:
        """The first observation gap overlapping ``(start_utc, end_utc)``, if any.

        Overlap rather than containment: a gap that begins partway through the span and
        runs past its end still means we stopped watching before the geyser erupted,
        which is what makes the interval censored.
        """
        for gap_start, gap_end in self.gaps:
            if gap_start < end_utc and gap_end > start_utc:
                return (gap_start, gap_end)
        return None

    def covers(self, at_utc: int) -> bool:
        """Whether anyone was plausibly observing at this instant."""
        return all(not (start <= at_utc <= end) for start, end in self.gaps)


def coverage_from_activity(
    all_eruption_times: Sequence[int],
    quiet_threshold_s: int = DEFAULT_QUIET_THRESHOLD_S,
) -> Coverage:
    """Infer observation gaps from basin-wide logging activity.

    Uses *every* geyser's eruptions, not the one being modelled: the question being
    asked is "was anyone in the basin writing things down", and the frequent geysers
    answer it far more sensitively than a rare one could. A six-hour silence in
    Artemisia's own record says nothing -- Artemisia is simply infrequent. A six-hour
    silence across Old Faithful, Daisy, Grand and the rest says the observers went home.
    """
    times = sorted(set(int(t) for t in all_eruption_times))
    gaps: list[tuple[int, int]] = []
    for earlier, later in zip(times, times[1:]):
        if later - earlier > quiet_threshold_s:
            gaps.append((earlier, later))
    return Coverage(tuple(gaps))


def _prev_kind(spec: GeyserSpec, eruption: Eruption) -> str | None:
    """Label the preceding eruption's sub-population, when the geyser splits on one."""
    if spec.split_on == "duration":
        if eruption.is_minor is True:
            return "short"
        if eruption.is_minor is False:
            return "long"
        return None
    if spec.split_on == "major_minor":
        if eruption.is_major is True:
            return "major"
        if eruption.is_minor is True:
            return "minor"
        return None
    # 'series' (Lion) needs the series boundaries reconstructed before position within a
    # series is knowable, which is circular with interval cleaning. Deferred to phase 2.
    return None


def build(
    spec: GeyserSpec,
    eruptions: Iterable[Eruption],
    coverage: Coverage,
    suspect_ratio: float = DEFAULT_SUSPECT_RATIO,
) -> list[Interval]:
    """Classify consecutive eruptions into labelled intervals.

    Two passes: the first takes the median raw span as a robust estimate of this
    geyser's typical interval, the second classifies against it. The median is used
    precisely because it survives the contamination being detected -- as long as fewer
    than half the spans are inflated, it stays close to the true typical interval, which
    a mean would not.

    Known limitation: a geyser that erupts in series (Lion) has a genuinely bimodal
    distribution -- short within-series intervals and a long one between series. Its
    median sits near the within-series mode, so real between-series intervals get
    flagged ``SUSPECT``. Those are data, not errors. Splitting them properly needs the
    series-position covariate, which is phase 2; until then Lion's fitted windows will
    be conservative and are labelled low-confidence in the UI.
    """
    ordered = sorted(eruptions, key=lambda e: e.time_utc)
    if len(ordered) < 2:
        return []

    spans = [
        (later.time_utc - earlier.time_utc) / 60.0
        for earlier, later in zip(ordered, ordered[1:])
    ]
    positive = [s for s in spans if s > 0]
    median_span = statistics.median(positive) if positive else 0.0

    out: list[Interval] = []
    for earlier, later in zip(ordered, ordered[1:]):
        span_minutes = (later.time_utc - earlier.time_utc) / 60.0
        if span_minutes <= 0:
            # Duplicate or out-of-order records; nothing meaningful to model.
            continue

        kind = _prev_kind(spec, earlier)
        gap = coverage.gap_between(earlier.time_utc, later.time_utc)

        if gap is not None:
            # Right-censored: known not to have erupted up to the moment observation
            # stopped, unknown thereafter.
            censor_minutes = max((gap[0] - earlier.time_utc) / 60.0, 0.0)
            out.append(
                Interval(
                    from_eruption_id=earlier.id,
                    to_eruption_id=later.id,
                    minutes=censor_minutes,
                    span_minutes=span_minutes,
                    quality=Quality.CENSORED,
                    prev_kind=kind,
                )
            )
            continue

        implausible = median_span > 0 and span_minutes > median_span * suspect_ratio
        out.append(
            Interval(
                from_eruption_id=earlier.id,
                to_eruption_id=later.id,
                minutes=span_minutes,
                span_minutes=span_minutes,
                quality=Quality.SUSPECT if implausible else Quality.CLEAN,
                prev_kind=kind,
            )
        )
    return out


def clean_minutes(
    intervals: Iterable[Interval], prev_kind: str | None = None
) -> list[float]:
    """Fittable interval lengths, optionally restricted to one sub-population.

    Passing ``prev_kind`` selects e.g. only intervals following a short Old Faithful
    eruption. Falls back to nothing rather than silently pooling sub-populations, since
    pooling is what produces a window spanning two modes.
    """
    return sorted(
        i.minutes
        for i in intervals
        if i.quality is Quality.CLEAN and (prev_kind is None or i.prev_kind == prev_kind)
    )


def quality_counts(intervals: Iterable[Interval]) -> dict[str, int]:
    counts = {q.value: 0 for q in Quality}
    for i in intervals:
        counts[i.quality.value] += 1
    return counts


def to_rows(geyser_pk: int, intervals: Iterable[Interval]) -> list[dict]:
    """Shape intervals for ``db.replace_intervals``."""
    return [
        {
            "geyser_id": geyser_pk,
            "from_eruption_id": i.from_eruption_id,
            "to_eruption_id": i.to_eruption_id,
            "minutes": i.minutes,
            "span_minutes": i.span_minutes,
            "quality": i.quality.value,
            "prev_kind": i.prev_kind,
        }
        for i in intervals
    ]

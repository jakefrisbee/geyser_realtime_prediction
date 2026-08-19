"""Prediction with windows that tighten as time passes.

A static prediction ("Grand, 7.5h +/- 90 min", as the 2014 script produced) throws away
the most informative thing available at the moment you ask: how long it has *already*
been. Ninety minutes after Grand's last eruption, an eruption in the next ten minutes is
essentially impossible; seven hours in, it is the single likeliest outcome. Same geyser,
same model, radically different answer -- and the static window says the same thing at
both moments.

So the window here is conditional. Given elapsed time ``t`` since the last eruption,
discard every historical interval shorter than ``t`` -- those outcomes are already ruled
out, this eruption is not going to be one of them -- and read the point estimate and
window off the quantiles of what remains. As ``t`` grows the surviving sample
concentrates in the upper tail, so the window narrows and slides forward on its own.

This is deliberately the empirical, censoring-free cousin of a Kaplan-Meier conditional
survival estimate: ``P(T > t + d | T > t)`` computed by simply counting, valid because
phase 1 fits on ``CLEAN`` intervals where nothing is censored. Phase 2 swaps in a real
KM/hazard fit behind the same ``Predictor`` interface and gains the censored
observations -- which is an upgrade of this calculation, not a replacement for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence

from .config import GeyserSpec, SeedPrior
from .intervals import Interval, clean_minutes

# Below this many surviving samples the conditional quantiles are noise. Reaching it
# means the geyser has outlasted nearly everything on record -- which is itself the
# useful signal, reported as "overdue" rather than dressed up as a precise window.
MIN_CONDITIONAL_SAMPLES = 5

# Below this many clean intervals overall, prefer the documented seed prior to a
# distribution fitted on almost nothing.
MIN_FITTABLE_SAMPLES = 8

LOW_Q, MID_Q, HIGH_Q = 0.10, 0.50, 0.90


@dataclass(frozen=True)
class Prediction:
    geyser: str
    model_name: str
    confidence: str
    """``fitted`` (from observed history), ``seed`` (2014 NPS constants), ``overdue``
    (elapsed exceeds the observed record), or ``none`` (nothing to go on)."""

    point_utc: int | None
    window_lo_utc: int | None
    window_hi_utc: int | None
    last_eruption_utc: int | None
    elapsed_minutes: float | None
    basis: str
    """Human-readable account of what produced this, shown in the UI. A prediction
    nobody can explain is a prediction nobody should act on."""
    n_samples: int = 0

    @property
    def window_minutes(self) -> float | None:
        if self.window_lo_utc is None or self.window_hi_utc is None:
            return None
        return (self.window_hi_utc - self.window_lo_utc) / 60.0


class Predictor(Protocol):
    """Contract shared by the phase-1 empirical model and the phase-2 survival model.

    ``accuracy.py`` scores by source label, so any implementation can be registered as
    a prediction source and ranked against NPS and GeyserTimes on identical metrics.
    """

    name: str

    def predict(
        self,
        spec: GeyserSpec,
        intervals: Sequence[Interval],
        last_eruption_utc: int | None,
        now_utc: int,
        last_kind: str | None = None,
        last_in_eruption: bool = False,
    ) -> Prediction: ...


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile of an already-sorted sequence."""
    if not sorted_values:
        raise ValueError("percentile of empty sequence")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = q * (len(sorted_values) - 1)
    low = int(pos)
    high = min(low + 1, len(sorted_values) - 1)
    frac = pos - low
    return float(sorted_values[low] * (1 - frac) + sorted_values[high] * frac)


def conditional_samples(
    sorted_minutes: Sequence[float], elapsed_minutes: float
) -> list[float]:
    """Historical intervals still consistent with having waited ``elapsed_minutes``.

    Intervals shorter than the elapsed time describe eruptions that would already have
    happened, so they carry no information about when this one will.
    """
    return [m for m in sorted_minutes if m > elapsed_minutes]


class EmpiricalPredictor:
    """Phase-1 predictor: conditional quantiles of observed clean intervals."""

    name = "empirical-v1"

    def predict(
        self,
        spec: GeyserSpec,
        intervals: Sequence[Interval],
        last_eruption_utc: int | None,
        now_utc: int,
        last_kind: str | None = None,
        last_in_eruption: bool = False,
    ) -> Prediction:
        if last_eruption_utc is None:
            return Prediction(
                geyser=spec.slug,
                model_name=self.name,
                confidence="none",
                point_utc=None,
                window_lo_utc=None,
                window_hi_utc=None,
                last_eruption_utc=None,
                elapsed_minutes=None,
                basis="No eruption on record for this geyser yet.",
            )

        elapsed = (now_utc - last_eruption_utc) / 60.0

        # Prefer the sub-population matching the last eruption (short vs long Old
        # Faithful, major vs minor Castle). Pooling them would produce a window
        # spanning both modes -- technically covering the eruption while saying
        # nothing useful about when it will happen.
        samples = clean_minutes(intervals, prev_kind=last_kind) if last_kind else []
        population = f"after a {last_kind} eruption" if last_kind else "all"
        if len(samples) < MIN_FITTABLE_SAMPLES:
            samples = clean_minutes(intervals)
            population = "all clean intervals"

        if len(samples) >= MIN_FITTABLE_SAMPLES:
            return self._from_history(
                spec, samples, population, last_eruption_utc, elapsed, now_utc
            )
        if spec.seed is not None:
            return self._from_seed(
                spec, spec.seed, last_eruption_utc, elapsed, last_kind, last_in_eruption
            )
        return Prediction(
            geyser=spec.slug,
            model_name=self.name,
            confidence="none",
            point_utc=None,
            window_lo_utc=None,
            window_hi_utc=None,
            last_eruption_utc=last_eruption_utc,
            elapsed_minutes=elapsed,
            basis=(
                f"Only {len(samples)} clean interval(s) on record and no seed prior "
                f"for {spec.name}. Not enough to predict from."
            ),
            n_samples=len(samples),
        )

    def _from_history(
        self,
        spec: GeyserSpec,
        samples: Sequence[float],
        population: str,
        last_eruption_utc: int,
        elapsed: float,
        now_utc: int,
    ) -> Prediction:
        surviving = conditional_samples(samples, elapsed)

        if len(surviving) < MIN_CONDITIONAL_SAMPLES:
            # Outlasted essentially the whole record. There is no data out here, so any
            # upper bound is extrapolation -- say so rather than implying precision.
            #
            # Bounding the window at the longest recorded interval would be actively
            # misleading: once elapsed is already near that value the window collapses to
            # a couple of minutes, asserting the eruption *must* happen almost
            # immediately. Being off the end of the record is the opposite of certainty.
            # The base distribution's own spread is used instead, as a statement that
            # uncertainty is at least what it always was.
            spread = max(
                percentile(samples, HIGH_Q) - percentile(samples, LOW_Q), 15.0
            )
            return Prediction(
                geyser=spec.slug,
                model_name=self.name,
                confidence="overdue",
                point_utc=now_utc,
                window_lo_utc=now_utc,
                window_hi_utc=int(now_utc + spread * 60),
                last_eruption_utc=last_eruption_utc,
                elapsed_minutes=elapsed,
                basis=(
                    f"{elapsed:.0f} min elapsed, longer than all but "
                    f"{len(surviving)} of {len(samples)} recorded intervals "
                    f"({population}). Overdue -- could erupt at any time. The upper "
                    f"bound shown is extrapolated from the distribution's usual spread "
                    f"({spread:.0f} min), not observed at this elapsed time."
                ),
                n_samples=len(samples),
            )

        lo = percentile(surviving, LOW_Q)
        mid = percentile(surviving, MID_Q)
        hi = percentile(surviving, HIGH_Q)

        # The lower bound can sit in the past when elapsed has already passed the 10th
        # percentile of survivors; the eruption cannot happen retroactively.
        window_lo = max(int(last_eruption_utc + lo * 60), now_utc)
        window_hi = int(last_eruption_utc + hi * 60)
        point = max(int(last_eruption_utc + mid * 60), now_utc)

        return Prediction(
            geyser=spec.slug,
            model_name=self.name,
            confidence="fitted",
            point_utc=point,
            window_lo_utc=window_lo,
            window_hi_utc=max(window_hi, window_lo),
            last_eruption_utc=last_eruption_utc,
            elapsed_minutes=elapsed,
            basis=(
                f"{len(surviving)} of {len(samples)} recorded intervals ({population}) "
                f"remain consistent with {elapsed:.0f} min elapsed; "
                f"10th/50th/90th percentiles of those are "
                f"{lo:.0f}/{mid:.0f}/{hi:.0f} min."
            ),
            n_samples=len(samples),
        )

    def _from_seed(
        self,
        spec: GeyserSpec,
        seed: SeedPrior,
        last_eruption_utc: int,
        elapsed: float,
        last_kind: str | None,
        last_in_eruption: bool,
    ) -> Prediction:
        interval = seed.interval_short if last_kind == "short" else seed.interval_long
        window = seed.window
        note = ""
        if last_in_eruption:
            # Logged mid-eruption, so the true start was earlier than the timestamp:
            # shorten the interval and widen the window, as the 2014 script did.
            interval -= seed.ie_interval_adj
            window += seed.ie_window_adj
            note = " Adjusted for an in-progress ('ie') observation."

        point = int(last_eruption_utc + interval * 60)
        return Prediction(
            geyser=spec.slug,
            model_name=self.name,
            confidence="seed",
            point_utc=point,
            window_lo_utc=int(point - window * 60),
            window_hi_utc=int(point + window * 60),
            last_eruption_utc=last_eruption_utc,
            elapsed_minutes=elapsed,
            basis=(
                f"Too little clean history; using the January 2014 NPS constant of "
                f"{interval:.0f} +/- {window:.0f} min. These are over a decade old and "
                f"some are known to have drifted -- treat as a placeholder.{note}"
            ),
            n_samples=0,
        )


def latest_eruption_context(
    spec: GeyserSpec, eruptions: Sequence
) -> tuple[int | None, str | None, bool]:
    """Extract ``(last_time_utc, last_kind, last_in_eruption)`` from an eruption series.

    Mirrors ``intervals._prev_kind`` so the sub-population used for conditioning is the
    same one the intervals were labelled with.
    """
    if not eruptions:
        return None, None, False
    last = max(eruptions, key=lambda e: e.time_utc)
    kind: str | None = None
    if spec.split_on == "duration":
        if last.is_minor is True:
            kind = "short"
        elif last.is_minor is False:
            kind = "long"
    elif spec.split_on == "major_minor":
        if last.is_major is True:
            kind = "major"
        elif last.is_minor is True:
            kind = "minor"
    return int(last.time_utc), kind, bool(last.in_eruption)

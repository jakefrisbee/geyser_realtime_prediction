"""Query layer between storage and the views.

Keeps SQL and domain-object assembly out of the request handlers, so the same
loading logic serves the web pages, tests, and any future CLI report.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from . import accuracy as acc
from . import config, db
from .config import PARK_TZ, GeyserSpec
from .intervals import (
    Coverage,
    Eruption,
    Interval,
    Quality,
    coverage_from_activity,
    quality_counts,
)
from .predict import EmpiricalPredictor, Prediction, latest_eruption_context

PARK = ZoneInfo(PARK_TZ)


@dataclass
class GeyserView:
    spec: GeyserSpec
    prediction: Prediction
    counts: dict[str, int]
    last_eruption_utc: int | None
    n_eruptions: int

    @property
    def minutes_away(self) -> float | None:
        return None


def park_time(utc_seconds: int | None, fmt: str = "%H:%M") -> str:
    """Render an instant in park local time.

    The original script printed ``time.gmtime()`` output, so every displayed
    prediction was in UTC -- seven hours adrift from the basin it describes. Times are
    stored absolute and converted here, once, at the edge.
    """
    if utc_seconds is None:
        return "--"
    return datetime.fromtimestamp(utc_seconds, PARK).strftime(fmt)


def humanise_minutes(minutes: float | None) -> str:
    if minutes is None:
        return "--"
    if abs(minutes) < 90:
        return f"{minutes:.0f} min"
    hours = minutes / 60
    if abs(hours) < 48:
        return f"{hours:.1f} h"
    return f"{hours / 24:.1f} d"


def load_eruptions(conn: sqlite3.Connection, slug: str) -> list[Eruption]:
    return [
        Eruption(
            id=int(r["id"]),
            time_utc=int(r["time_utc"]),
            duration_s=r["duration_s"],
            is_major=None if r["is_major"] is None else bool(r["is_major"]),
            is_minor=None if r["is_minor"] is None else bool(r["is_minor"]),
            in_eruption=bool(r["in_eruption"]),
        )
        for r in db.eruption_times(conn, slug)
    ]


def load_intervals(conn: sqlite3.Connection, slug: str) -> list[Interval]:
    rows = conn.execute(
        """
        SELECT i.* FROM intervals i
        JOIN geysers g ON g.id = i.geyser_id
        WHERE g.slug = ?
        """,
        (slug,),
    ).fetchall()
    return [
        Interval(
            from_eruption_id=int(r["from_eruption_id"]),
            to_eruption_id=int(r["to_eruption_id"]),
            minutes=float(r["minutes"]),
            span_minutes=float(r["span_minutes"]),
            quality=Quality(r["quality"]),
            prev_kind=r["prev_kind"],
        )
        for r in rows
    ]


def coverage(conn: sqlite3.Connection) -> Coverage:
    return coverage_from_activity(db.all_eruption_times(conn))


def geyser_view(conn: sqlite3.Connection, spec: GeyserSpec, now_utc: int) -> GeyserView:
    eruptions = load_eruptions(conn, spec.slug)
    ivs = load_intervals(conn, spec.slug)
    last, kind, in_eruption = latest_eruption_context(spec, eruptions)
    prediction = EmpiricalPredictor().predict(spec, ivs, last, now_utc, kind, in_eruption)
    return GeyserView(
        spec=spec,
        prediction=prediction,
        counts=quality_counts(ivs),
        last_eruption_utc=last,
        n_eruptions=len(eruptions),
    )


def dashboard(conn: sqlite3.Connection, now_utc: int) -> list[GeyserView]:
    """Every predictable geyser, soonest first; the unpredictable ones last."""
    views = [geyser_view(conn, spec, now_utc) for spec in config.predictable()]

    def sort_key(view: GeyserView) -> tuple[int, float]:
        point = view.prediction.point_utc
        return (1, 0.0) if point is None else (0, float(point))

    return sorted(views, key=sort_key)


def stored_predictions(conn: sqlite3.Connection) -> list[acc.StoredPrediction]:
    rows = conn.execute(
        """
        SELECT p.id, g.slug, p.source, p.issued_at_utc, p.predicted_for_utc,
               p.window_minutes
        FROM predictions p JOIN geysers g ON g.id = p.geyser_id
        """
    ).fetchall()
    return [
        acc.StoredPrediction(
            id=int(r["id"]),
            geyser_slug=r["slug"],
            source=r["source"],
            issued_at_utc=int(r["issued_at_utc"]),
            predicted_for_utc=int(r["predicted_for_utc"]),
            window_minutes=r["window_minutes"],
        )
        for r in rows
    ]


def scored(
    conn: sqlite3.Connection, slug: str | None = None
) -> tuple[list[acc.Scored], dict[str, int]]:
    predictions = stored_predictions(conn)
    if slug:
        predictions = [p for p in predictions if p.geyser_slug == slug]
    eruptions_by_geyser = {
        spec.slug: [e.time_utc for e in load_eruptions(conn, spec.slug)]
        for spec in config.GEYSERS
    }
    return acc.score_all(predictions, eruptions_by_geyser, coverage(conn))


def interval_histogram(
    intervals: list[Interval], bins: int = 24
) -> list[tuple[float, int]]:
    """Bin clean intervals for display. Empty when nothing is fittable."""
    values = [i.minutes for i in intervals if i.quality is Quality.CLEAN]
    if len(values) < 2:
        return []
    low, high = min(values), max(values)
    if high <= low:
        return [(low, len(values))]
    width = (high - low) / bins
    counts: dict[int, int] = {}
    for v in values:
        idx = min(int((v - low) / width), bins - 1)
        counts[idx] = counts.get(idx, 0) + 1
    return [(low + i * width, counts.get(i, 0)) for i in range(bins)]


def survival_curve(
    intervals: list[Interval], points: int = 60
) -> list[tuple[float, float]]:
    """Empirical ``P(not yet erupted)`` against elapsed minutes.

    The phase-1 stand-in for a Kaplan-Meier survival curve: it uses clean intervals
    only, so it is the special case where nothing is censored. Plotting it now means
    the phase-2 KM estimate drops into the same axes for direct comparison.
    """
    values = sorted(i.minutes for i in intervals if i.quality is Quality.CLEAN)
    if len(values) < 2:
        return []
    span = values[-1]
    step = span / points
    total = len(values)
    curve = []
    for i in range(points + 1):
        t = i * step
        surviving = sum(1 for v in values if v > t)
        curve.append((t, surviving / total))
    return curve

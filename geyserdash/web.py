"""FastAPI application.

    uvicorn geyserdash.web:app --reload

Server-rendered Jinja with inline SVG. The only client-side JavaScript is a countdown
that ticks the "erupts in" figures between page loads.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import accuracy as acc
from . import charts, config, db, service
from .ingest import is_demo

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(title="Geyser prediction dashboard")
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.filters["park_time"] = service.park_time
templates.env.filters["humanise"] = service.humanise_minutes

SOURCE_LABELS = {"nps": "NPS", "geysertimes": "GeyserTimes"}

# Fixed colour slot per source. Tables are sorted by MAE, so deriving the swatch from
# row position would repaint a source whenever its ranking changed -- NPS blue on one
# page and orange on another. Colour has to follow the entity, not its rank.
SOURCE_SLOTS = {"nps": 1, "geysertimes": 2}
MAX_SLOT = 2


def label_for(source: str) -> str:
    return SOURCE_LABELS.get(source, source.replace("_", " ").title())


def slot_for(source: str) -> int:
    """Stable 1-based colour slot. Unknown sources (a phase-2 model, a user
    prediction feed) get a deterministic slot from their name rather than a
    position, so they too keep one colour across pages."""
    if source in SOURCE_SLOTS:
        return SOURCE_SLOTS[source]
    return (sum(ord(c) for c in source) % MAX_SLOT) + 1


def get_conn() -> sqlite3.Connection:
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


def base_context(request: Request, conn: sqlite3.Connection) -> dict:
    return {
        "request": request,
        "demo": is_demo(conn),
        "slot_for": slot_for,
        "unresolved": config.unresolved(),
        "now_park": service.park_time(int(time.time()), "%H:%M %Z"),
    }


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    """Answer the browser's automatic request so it stops logging a 404."""
    return Response(status_code=204)


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    now = int(time.time())
    views = service.dashboard(conn, now)
    cards = [
        {
            "view": view,
            "bar": charts.window_bar(
                now,
                view.prediction.window_lo_utc,
                view.prediction.window_hi_utc,
                view.last_eruption_utc,
            ),
        }
        for view in views
    ]
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {**base_context(request, conn), "cards": cards, "now_utc": now},
    )


@app.get("/geyser/{slug}", response_class=HTMLResponse)
def geyser_detail(
    slug: str, request: Request, conn: sqlite3.Connection = Depends(get_conn)
):
    spec = config.BY_SLUG.get(slug)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"unknown geyser {slug!r}")

    now = int(time.time())
    view = service.geyser_view(conn, spec, now)
    ivs = service.load_intervals(conn, slug)
    scored, excluded = service.scored(conn, slug)

    rows = acc.by_source(scored, excluded)
    recent = sorted(
        service.load_eruptions(conn, slug), key=lambda e: e.time_utc, reverse=True
    )[:12]

    return templates.TemplateResponse(
        request,
        "geyser.html",
        {
            **base_context(request, conn),
            "view": view,
            "spec": spec,
            "recent": recent,
            "rows": rows,
            "label_for": label_for,
            "histogram_svg": charts.histogram(service.interval_histogram(ivs)),
            "survival_svg": charts.survival(
                service.survival_curve(ivs), view.prediction.elapsed_minutes
            ),
            "window_svg": charts.window_bar(
                now,
                view.prediction.window_lo_utc,
                view.prediction.window_hi_utc,
                view.last_eruption_utc,
                width=560,
                height=32,
            ),
        },
    )


@app.get("/accuracy", response_class=HTMLResponse)
def accuracy_view(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    scored, excluded = service.scored(conn)
    rows = acc.by_source(scored, excluded)
    per_geyser = acc.by_source_and_geyser(scored)

    sources = [row.source for row in rows]
    slugs = sorted({r.geyser_slug for r in per_geyser if r.geyser_slug})
    names = {g.slug: g.name for g in config.GEYSERS}
    lookup = {(r.source, r.geyser_slug): r for r in per_geyser}

    mae_series = [
        (
            label_for(source),
            [
                (lookup.get((source, slug)).mae_minutes or 0.0)
                if lookup.get((source, slug))
                else 0.0
                for slug in slugs
            ],
            slot_for(source),
        )
        for source in sources
    ]
    distribution = [
        (
            label_for(source),
            acc.error_histogram([s for s in scored if s.source == source]),
            slot_for(source),
        )
        for source in sources
    ]

    return templates.TemplateResponse(
        request,
        "accuracy.html",
        {
            **base_context(request, conn),
            "rows": rows,
            "label_for": label_for,
            "n_scored": len(scored),
            "n_excluded": sum(excluded.values()),
            "excluded": excluded,
            "mae_svg": charts.grouped_bars(
                [names.get(s, s) for s in slugs],
                mae_series,
                label="Mean absolute error by geyser and source",
            ),
            "distribution_svg": charts.error_distribution(distribution),
            "series": [(label_for(s), slot_for(s)) for s in sources],
        },
    )

"""SQLite storage.

Times are stored as integer Unix seconds (UTC) throughout. Local park time is a
presentation concern and is applied at render time only -- storing local times would
reintroduce the timezone bug the original script had, where a fixed -7 offset was added
to a value that was already absolute.

Both fact tables retain the raw API payload. Ingest is the only part of this system that
cannot be re-run cheaply, so a field we did not think to parse should never require a
re-download to recover.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import config

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "geysers.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS geysers (
    id          INTEGER PRIMARY KEY,
    slug        TEXT    NOT NULL UNIQUE,
    name        TEXT    NOT NULL,
    gt_id       INTEGER UNIQUE,
    predictable INTEGER NOT NULL DEFAULT 1,
    notes       TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS eruptions (
    id            INTEGER PRIMARY KEY,
    gt_entry_id   INTEGER NOT NULL UNIQUE,
    geyser_id     INTEGER NOT NULL REFERENCES geysers(id),
    time_utc      INTEGER NOT NULL,
    duration_s    REAL,
    is_major      INTEGER,
    is_minor      INTEGER,
    in_eruption   INTEGER NOT NULL DEFAULT 0,
    is_exact      INTEGER,
    observer      TEXT,
    raw_json      TEXT    NOT NULL,
    fetched_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_eruptions_geyser_time ON eruptions(geyser_id, time_utc);
CREATE INDEX IF NOT EXISTS ix_eruptions_time ON eruptions(time_utc);

CREATE TABLE IF NOT EXISTS predictions (
    id                INTEGER PRIMARY KEY,
    gt_prediction_id  INTEGER UNIQUE,
    geyser_id         INTEGER NOT NULL REFERENCES geysers(id),
    source            TEXT    NOT NULL,
    issued_at_utc     INTEGER NOT NULL,
    predicted_for_utc INTEGER NOT NULL,
    window_minutes    REAL,
    raw_json          TEXT,
    UNIQUE(source, geyser_id, issued_at_utc, predicted_for_utc)
);
CREATE INDEX IF NOT EXISTS ix_predictions_geyser_issued
    ON predictions(geyser_id, issued_at_utc);

CREATE TABLE IF NOT EXISTS intervals (
    id               INTEGER PRIMARY KEY,
    geyser_id        INTEGER NOT NULL REFERENCES geysers(id),
    from_eruption_id INTEGER NOT NULL REFERENCES eruptions(id),
    to_eruption_id   INTEGER NOT NULL REFERENCES eruptions(id),
    minutes          REAL    NOT NULL,
    span_minutes     REAL    NOT NULL,
    quality          TEXT    NOT NULL,
    prev_kind        TEXT,
    UNIQUE(from_eruption_id, to_eruption_id)
);
CREATE INDEX IF NOT EXISTS ix_intervals_geyser_quality
    ON intervals(geyser_id, quality);

CREATE TABLE IF NOT EXISTS sync_state (
    resource     TEXT PRIMARY KEY,
    cursor       TEXT,
    last_run_utc INTEGER
);
"""


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Open a connection with the schema applied and foreign keys enforced.

    Pass ``":memory:"`` for tests.
    """
    if path is None:
        path = DEFAULT_DB_PATH
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def sync_registry(conn: sqlite3.Connection) -> None:
    """Mirror ``config.GEYSERS`` into the ``geysers`` table.

    Matched by slug, so an ID resolved later (Beehive, Artemisia, Great Fountain, Lion)
    fills in on the next run without disturbing rows already keyed to that geyser.
    """
    for spec in config.GEYSERS:
        conn.execute(
            """
            INSERT INTO geysers (slug, name, gt_id, predictable, notes)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                name        = excluded.name,
                gt_id       = excluded.gt_id,
                predictable = excluded.predictable,
                notes       = excluded.notes
            """,
            (spec.slug, spec.name, spec.gt_id, int(spec.predictable), spec.notes),
        )
    conn.commit()


def geyser_id(conn: sqlite3.Connection, slug: str) -> int:
    row = conn.execute("SELECT id FROM geysers WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise KeyError(f"geyser {slug!r} is not in the registry")
    return int(row["id"])


def upsert_eruption(conn: sqlite3.Connection, record: dict[str, Any]) -> None:
    """Insert an eruption, ignoring one already stored under the same GeyserTimes ID.

    Idempotent by ``gt_entry_id`` so ``sync`` can overlap the previous window without
    duplicating rows.
    """
    conn.execute(
        """
        INSERT INTO eruptions (
            gt_entry_id, geyser_id, time_utc, duration_s, is_major, is_minor,
            in_eruption, is_exact, observer, raw_json, fetched_at
        ) VALUES (
            :gt_entry_id, :geyser_id, :time_utc, :duration_s, :is_major, :is_minor,
            :in_eruption, :is_exact, :observer, :raw_json, :fetched_at
        )
        ON CONFLICT(gt_entry_id) DO UPDATE SET
            time_utc    = excluded.time_utc,
            duration_s  = excluded.duration_s,
            is_major    = excluded.is_major,
            is_minor    = excluded.is_minor,
            in_eruption = excluded.in_eruption,
            is_exact    = excluded.is_exact,
            observer    = excluded.observer,
            raw_json    = excluded.raw_json,
            fetched_at  = excluded.fetched_at
        """,
        record,
    )


def upsert_prediction(conn: sqlite3.Connection, record: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO predictions (
            gt_prediction_id, geyser_id, source, issued_at_utc,
            predicted_for_utc, window_minutes, raw_json
        ) VALUES (
            :gt_prediction_id, :geyser_id, :source, :issued_at_utc,
            :predicted_for_utc, :window_minutes, :raw_json
        )
        ON CONFLICT(source, geyser_id, issued_at_utc, predicted_for_utc)
            DO UPDATE SET
                window_minutes = excluded.window_minutes,
                raw_json       = excluded.raw_json
        """,
        record,
    )


def eruption_times(conn: sqlite3.Connection, slug: str) -> list[sqlite3.Row]:
    """All stored eruptions for one geyser, oldest first."""
    return conn.execute(
        """
        SELECT e.* FROM eruptions e
        JOIN geysers g ON g.id = e.geyser_id
        WHERE g.slug = ?
        ORDER BY e.time_utc
        """,
        (slug,),
    ).fetchall()


def all_eruption_times(conn: sqlite3.Connection) -> list[int]:
    """Every eruption timestamp across every geyser, ascending.

    This is the raw material for inferring observation coverage: a long span with no
    logged eruption *anywhere* in the basin means nobody was watching, not that no
    geyser erupted. See ``intervals.coverage_from_activity``.
    """
    rows = conn.execute("SELECT time_utc FROM eruptions ORDER BY time_utc").fetchall()
    return [int(r["time_utc"]) for r in rows]


def replace_intervals(
    conn: sqlite3.Connection, geyser_pk: int, rows: Iterable[dict[str, Any]]
) -> None:
    """Recompute-and-replace one geyser's derived intervals in a single transaction."""
    with conn:
        conn.execute("DELETE FROM intervals WHERE geyser_id = ?", (geyser_pk,))
        conn.executemany(
            """
            INSERT INTO intervals
                (geyser_id, from_eruption_id, to_eruption_id, minutes, span_minutes,
                 quality, prev_kind)
            VALUES
                (:geyser_id, :from_eruption_id, :to_eruption_id, :minutes, :span_minutes,
                 :quality, :prev_kind)
            """,
            rows,
        )


def get_sync_cursor(conn: sqlite3.Connection, resource: str) -> str | None:
    row = conn.execute(
        "SELECT cursor FROM sync_state WHERE resource = ?", (resource,)
    ).fetchone()
    return row["cursor"] if row else None


def set_sync_cursor(
    conn: sqlite3.Connection, resource: str, cursor: str | None, now_utc: int
) -> None:
    conn.execute(
        """
        INSERT INTO sync_state (resource, cursor, last_run_utc) VALUES (?, ?, ?)
        ON CONFLICT(resource) DO UPDATE SET
            cursor = excluded.cursor, last_run_utc = excluded.last_run_utc
        """,
        (resource, cursor, now_utc),
    )
    conn.commit()


def dumps(payload: Any) -> str:
    """Compact, stable JSON for the ``raw_json`` columns."""
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)

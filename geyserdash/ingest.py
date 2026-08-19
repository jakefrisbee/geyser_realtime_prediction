"""Ingest CLI: resolve IDs, load data, rebuild derived intervals.

    python -m geyserdash.ingest resolve     # match the 4 unresolved geyser IDs
    python -m geyserdash.ingest backfill    # full history
    python -m geyserdash.ingest sync        # incremental, idempotent
    python -m geyserdash.ingest rebuild     # recompute intervals (offline)
    python -m geyserdash.ingest demo        # synthetic data, clearly marked

``resolve``, ``backfill`` and ``sync`` need network access to geysertimes.org, which is
not available from this environment. ``rebuild`` and ``demo`` work offline.

``demo`` exists because the dashboard cannot be built or reviewed against an
unreachable API. It writes obviously synthetic data and sets a ``demo_data`` marker in
``sync_state``; every page checks that marker and renders a banner. Numbers invented for
layout purposes must never be mistakable for observations, so the marker is set in the
same transaction as the data and is cleared only by a real ingest.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import random
import sqlite3
import sys
import time

from . import config, db
from .gtclient import GeyserTimesClient, GeyserTimesError, as_int
from .intervals import Eruption, build, coverage_from_activity, quality_counts, to_rows

DEMO_MARKER = "demo_data"


def is_demo(conn: sqlite3.Connection) -> bool:
    return db.get_sync_cursor(conn, DEMO_MARKER) is not None


# --------------------------------------------------------------------------- resolve


def _load_catalogue(args: argparse.Namespace) -> list[dict] | None:
    """Fetch the geyser catalogue, or read it from a file saved elsewhere.

    ``--file`` exists because the API is reachable from a normal machine but not
    from every environment this runs in (an egress policy can block the host).
    Saving the response of

        https://geysertimes.org/api/v5/geysers

    to a file and pointing this at it resolves the IDs with no network access.
    """
    if args.file:
        try:
            payload = json.loads(pathlib.Path(args.file).read_text())
        except (OSError, json.JSONDecodeError) as exc:
            print(f"error: cannot read {args.file}: {exc}", file=sys.stderr)
            return None
        return GeyserTimesClient.unwrap(payload, "geysers")
    try:
        return GeyserTimesClient(version=args.api_version).geysers()
    except GeyserTimesError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print(
            "\nIf the host is blocked here but reachable from your machine, save\n"
            "  https://geysertimes.org/api/v5/geysers\n"
            "to a file and re-run with:  ingest resolve --file catalogue.json",
            file=sys.stderr,
        )
        return None


def _name_of(entry: dict) -> str:
    for key in ("name", "geyserName", "geyser_name", "title"):
        value = entry.get(key)
        if value:
            return str(value)
    return ""


def _id_of(entry: dict) -> int | None:
    for key in ("id", "geyserID", "geyser_id", "geyserId"):
        value = as_int(entry.get(key))
        if value is not None:
            return value
    return None


def cmd_resolve(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    """Match unresolved geysers against the API catalogue by name.

    Exact name matches are reported separately from substring matches, because the
    substring case is exactly where a wrong ID would slip in: "Fountain" is contained
    in "Great Fountain", and picking the wrong one silently files one geyser's
    eruptions under the other's name.
    """
    catalogue = _load_catalogue(args)
    if catalogue is None:
        return 1

    print(f"catalogue: {len(catalogue)} geysers\n")
    resolved: dict[str, int] = {}
    for spec in config.unresolved():
        target = spec.name.lower()
        exact = [e for e in catalogue if _name_of(e).lower() == target]
        partial = [
            e
            for e in catalogue
            if target in _name_of(e).lower() and e not in exact
        ]

        if len(exact) == 1 and not partial:
            gt_id = _id_of(exact[0])
            resolved[spec.slug] = gt_id
            print(f"  {spec.name:<22} RESOLVED  id={gt_id}")
            continue
        if exact:
            for e in exact:
                print(f"  {spec.name:<22} exact     id={_id_of(e)}  {_name_of(e)!r}")
        for e in partial:
            print(f"  {spec.name:<22} partial   id={_id_of(e)}  {_name_of(e)!r}")
        if not exact and not partial:
            print(f"  {spec.name:<22} NO MATCH -- check the catalogue's spelling")
        if exact and partial:
            print(f"  {'':<22} ^ ambiguous: confirm before filling in")

    if resolved:
        print("\nUnambiguous matches -- paste into geyserdash/config.py:")
        for slug, gt_id in resolved.items():
            print(f"    {slug:<20} gt_id={gt_id}")
    print(
        "\nAnything not marked RESOLVED needs a human decision; leaving gt_id=None\n"
        "is safer than guessing. Confirm 'Fountain' vs 'Great Fountain' here."
    )
    return 0


# -------------------------------------------------------------------------- backfill


def _load(conn: sqlite3.Connection, client: GeyserTimesClient, since: int | None) -> int:
    by_gt_id = {
        spec.gt_id: db.geyser_id(conn, spec.slug)
        for spec in config.resolved()
    }
    from .gtclient import ENTRY_KEYS, PREDICTION_KEYS, as_int, pick

    loaded = 0
    for raw in client.entries(since):
        gt_id = as_int(pick(raw, ENTRY_KEYS["geyser_id"]))
        pk = by_gt_id.get(gt_id)
        if pk is None:
            continue  # a geyser we do not track, or an unresolved ID
        db.upsert_eruption(conn, client.normalise_entry(raw, pk))
        loaded += 1

    for raw in client.predictions(since):
        gt_id = as_int(pick(raw, PREDICTION_KEYS["geyser_id"]))
        pk = by_gt_id.get(gt_id)
        if pk is None:
            continue
        record = client.normalise_prediction(raw, pk)
        if record is not None:
            db.upsert_prediction(conn, record)
            loaded += 1

    conn.commit()
    return loaded


def cmd_backfill(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    client = GeyserTimesClient(version=args.api_version)
    if config.unresolved():
        names = ", ".join(s.name for s in config.unresolved())
        print(f"note: skipping unresolved geysers ({names}); run `resolve` first.\n")
    try:
        loaded = _load(conn, client, since=None)
    except GeyserTimesError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    db.set_sync_cursor(conn, DEMO_MARKER, None, int(time.time()))
    db.set_sync_cursor(conn, "entries", str(int(time.time())), int(time.time()))
    print(f"loaded {loaded} record(s)")
    return cmd_rebuild(conn, args)


def cmd_sync(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    client = GeyserTimesClient(version=args.api_version)
    cursor = db.get_sync_cursor(conn, "entries")
    # Overlap the previous window: upserts are idempotent, and a gap would lose data.
    since = int(cursor) - 3600 if cursor else None
    try:
        loaded = _load(conn, client, since=since)
    except GeyserTimesError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    now = int(time.time())
    db.set_sync_cursor(conn, DEMO_MARKER, None, now)
    db.set_sync_cursor(conn, "entries", str(now), now)
    print(f"loaded {loaded} record(s) since {since}")
    return cmd_rebuild(conn, args)


# --------------------------------------------------------------------------- rebuild


def cmd_rebuild(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    """Recompute every geyser's intervals from stored eruptions. Offline."""
    all_times = db.all_eruption_times(conn)
    coverage = coverage_from_activity(all_times)
    print(f"{len(all_times)} eruptions, {len(coverage.gaps)} inferred observation gap(s)")

    for spec in config.GEYSERS:
        rows = db.eruption_times(conn, spec.slug)
        if len(rows) < 2:
            continue
        eruptions = [
            Eruption(
                id=int(r["id"]),
                time_utc=int(r["time_utc"]),
                duration_s=r["duration_s"],
                is_major=None if r["is_major"] is None else bool(r["is_major"]),
                is_minor=None if r["is_minor"] is None else bool(r["is_minor"]),
                in_eruption=bool(r["in_eruption"]),
            )
            for r in rows
        ]
        built = build(spec, eruptions, coverage)
        db.replace_intervals(conn, db.geyser_id(conn, spec.slug), to_rows(
            db.geyser_id(conn, spec.slug), built
        ))
        counts = quality_counts(built)
        print(
            f"  {spec.name:<22} {counts['clean']:>5} clean "
            f"{counts['suspect']:>4} suspect {counts['censored']:>4} censored"
        )
    return 0


# ------------------------------------------------------------------------------ demo


def cmd_demo(conn: sqlite3.Connection, args: argparse.Namespace) -> int:
    """Generate synthetic data so the UI can be built without API access.

    Deliberately includes the messiness the real data has -- nightly observation gaps
    and occasional missed eruptions -- because a dashboard that has only ever seen
    clean input will not have exercised the code paths that matter.
    """
    rng = random.Random(args.seed)
    now = int(time.time())
    days = args.days

    # (slug, mean interval minutes, sd) -- SYNTHETIC, not published values.
    profiles = {
        "old-faithful": (92, 11),
        "castle": (13 * 60, 90),
        "daisy": (150, 20),
        "grand": (7 * 60, 45),
        "riverside": (6 * 60, 30),
        "beehive": (22 * 60, 150),
        "beehive-indicator": (22 * 60, 150),
        "artemisia": (30 * 60, 240),
        "great-fountain": (11 * 60, 75),
        "lion": (100, 25),
    }

    conn.execute("DELETE FROM predictions")
    conn.execute("DELETE FROM intervals")
    conn.execute("DELETE FROM eruptions")

    entry_id = 1
    prediction_id = 1
    for slug, (mean, sd) in profiles.items():
        pk = db.geyser_id(conn, slug)
        spec = config.BY_SLUG[slug]
        t = now - days * 86400
        while t < now:
            gap = max(10.0, rng.gauss(mean, sd))
            t += int(gap * 60)
            if t >= now:
                break

            # Observers go home: nothing gets logged between 22:00 and 06:00 park time.
            hour = time.gmtime(t - 7 * 3600).tm_hour
            if hour >= 22 or hour < 6:
                continue
            # Even in daylight, roughly one in twenty-five eruptions is missed.
            if rng.random() < 0.04:
                continue

            is_minor = rng.random() < 0.35 if spec.split_on == "duration" else None
            is_major = (not is_minor) if spec.split_on == "major_minor" else None
            db.upsert_eruption(conn, {
                "gt_entry_id": entry_id,
                "geyser_id": pk,
                "time_utc": t,
                "duration_s": None,
                "is_major": None if is_major is None else int(is_major),
                "is_minor": None if is_minor is None else int(is_minor),
                "in_eruption": int(rng.random() < 0.08),
                "is_exact": 1,
                "observer": "demo",
                "raw_json": db.dumps({"synthetic": True}),
                "fetched_at": now,
            })
            entry_id += 1

            # Two synthetic prediction sources with deliberately different character:
            # one runs slightly early with a tight window, the other is unbiased but
            # noisier with a wider window. The accuracy view should surface exactly
            # that difference rather than just declaring one "better".
            if not spec.predictable:
                continue
            for source, bias, noise, window in (
                # Tight windows on purpose: a window generous enough that every
                # prediction lands inside it makes the hit-rate column a constant
                # 100% and demonstrates nothing.
                ("nps", -4.0, 0.35, 0.055),
                ("geysertimes", 0.0, 0.55, 0.075),
            ):
                predicted = t + int((rng.gauss(bias, mean * noise / 10)) * 60)
                db.upsert_prediction(conn, {
                    "gt_prediction_id": prediction_id,
                    "geyser_id": pk,
                    "source": source,
                    "issued_at_utc": t - int(gap * 60) + 60,
                    "predicted_for_utc": predicted,
                    "window_minutes": round(mean * window, 1),
                    "raw_json": db.dumps({"synthetic": True}),
                })
                prediction_id += 1
    conn.commit()

    db.set_sync_cursor(conn, DEMO_MARKER, "synthetic", now)
    print(f"generated {entry_id - 1} synthetic eruptions and "
          f"{prediction_id - 1} predictions over {days} days")
    print("!! SYNTHETIC DATA -- marked in sync_state; the UI will show a banner.")
    return cmd_rebuild(conn, args)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="geyserdash.ingest")
    parser.add_argument("--db", default=None, help="SQLite path")
    parser.add_argument("--api-version", default="v5")
    sub = parser.add_subparsers(dest="command", required=True)

    for name, fn, helptext in (
        ("resolve", cmd_resolve, "match unresolved geyser IDs against the catalogue"),
        ("backfill", cmd_backfill, "load full history"),
        ("sync", cmd_sync, "load new records since the last run"),
        ("rebuild", cmd_rebuild, "recompute derived intervals (offline)"),
        ("demo", cmd_demo, "generate synthetic data (offline)"),
    ):
        p = sub.add_parser(name, help=helptext)
        p.set_defaults(func=fn)
        if name == "demo":
            p.add_argument("--days", type=int, default=90)
            p.add_argument("--seed", type=int, default=1)
        if name == "resolve":
            p.add_argument(
                "--file",
                default=None,
                help="read a saved /api/v5/geysers response instead of fetching",
            )

    args = parser.parse_args(argv)
    conn = db.connect(args.db)
    db.sync_registry(conn)
    return args.func(conn, args)


if __name__ == "__main__":
    sys.exit(main())

"""Download, load and clean GeyserTimes eruption records for Old Faithful."""

import datetime as dt
import json
import re
import time
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

from formula import SHORT_DURATION_MAX

API = "https://www.geysertimes.org/api/v5/entries/{start}/{end}/2"  # 2 = Old Faithful
CRAWL_DELAY = 5  # seconds between requests, from geysertimes.org/robots.txt


def download(start_year, end_year, out_dir):
    """Fetch entries one year per request, one JSON file each. Finished years are cached."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    for year in range(start_year, min(end_year, now.year) + 1):
        path = out_dir / f"{year}.json"
        if path.exists() and year < now.year:
            continue
        start = dt.datetime(year, 1, 1, tzinfo=dt.timezone.utc)
        end = dt.datetime(year + 1, 1, 1, tzinfo=dt.timezone.utc)
        url = API.format(start=int(start.timestamp()), end=int(end.timestamp()) - 1)
        req = urllib.request.Request(url, headers={"User-Agent": "old-faithful-backtest"})
        with urllib.request.urlopen(req, timeout=60) as r:
            payload = json.load(r)
        if "entries" not in payload:
            raise RuntimeError(f"unexpected response from {url}: {str(payload)[:200]}")
        path.write_text(json.dumps(payload))
        print(f"  {path.name}: {len(payload['entries']):,} entries", flush=True)
        time.sleep(CRAWL_DELAY)


def parse_duration(text):
    """Return (minutes or None, 'short' / 'long' / None) for a recorded duration.

    Handles "4m 5s", "4:05", "~4m", "245s", "4.1 min", "long", "short".
    A bound such as ">4m" or "<2m" is not a timing, so it only yields a type.
    """
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return None, None
    s = str(text).strip().lower()
    if s.startswith(("long", "maj")):
        return None, "long"
    if s.startswith(("short", "min")):
        return None, "short"
    bound = s[0] if s[:1] in "<>" and s else None
    s = s.lstrip("<>~≈ ")

    minutes = None
    if m := re.fullmatch(r"(\d+):(\d\d)(?:\.\d+)?", s):
        minutes = int(m[1]) + int(m[2]) / 60
    elif m := re.fullmatch(
        r"(?:(\d+(?:\.\d+)?)\s*m[a-z]*\.?)?\s*(?:(\d+(?:\.\d+)?)\s*s[a-z]*\.?)?", s
    ):
        if m[1] or m[2]:
            minutes = float(m[1] or 0) + float(m[2] or 0) / 60
    if minutes is None or not 0.5 <= minutes <= 8:  # not a plausible Old Faithful duration
        return None, None

    if bound == ">":
        return None, "long" if minutes >= SHORT_DURATION_MAX else None
    if bound == "<":
        return None, "short" if minutes <= SHORT_DURATION_MAX else None
    return minutes, "short" if minutes < SHORT_DURATION_MAX else "long"


ALIASES = {
    "time": ["time", "eruption_time_epoch"],
    "id": ["eruptionID", "eruption_id"],
    "primary": ["primaryID", "associated_primaryID", "primary_id"],
    "duration": ["duration"],
    "duration_sec": ["durationSec", "duration_seconds"],
    "duration_mod": ["durationMod"],
    "maj": ["maj"],
    "min": ["min"],
    "ie": ["ie"],
    "ns": ["ns"],
    "q": ["q"],
    "geyser": ["geyser"],
}


def read_raw(path):
    """Read a directory of API JSON files, one JSON file, or a GeyserTimes archive .tsv/.csv(.gz)."""
    path = Path(path)
    if path.is_dir():
        files = sorted(path.glob("*.json"))
        if not files:
            raise FileNotFoundError(f"no .json files in {path}")
        return pd.DataFrame([e for f in files for e in json.loads(f.read_text())["entries"]])
    if path.suffix == ".json":
        return pd.DataFrame(json.loads(path.read_text())["entries"])
    sep = "\t" if ".tsv" in path.name else ","
    return pd.read_csv(path, sep=sep, dtype=str, quoting=3 if sep == "\t" else 0)


def clean(raw, merge_minutes=20):
    """One row per eruption: time (epoch s), duration (min or NaN), type, approx.

    Returns (eruptions, counts). type is 'short', 'long' or None (not recorded).
    """
    cols = {}
    for name, options in ALIASES.items():
        found = next((c for c in options if c in raw.columns), None)
        cols[name] = raw[found] if found else pd.Series(np.nan, index=raw.index, dtype=object)
    df = pd.DataFrame(cols)
    counts = {"raw entries": len(df)}

    if df["geyser"].notna().any():
        df = df[df["geyser"] == "Old Faithful"]
    for c in ["time", "id", "primary", "duration_sec", "maj", "min", "ie", "ns", "q"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df[df["time"].notna()]
    df = df[df["q"].fillna(0) != 1]  # flagged questionable
    counts["Old Faithful, not questionable"] = len(df)

    # GeyserTimes parses most durations itself ("Over 4 minutes" => 240 s, ">").
    # Use that when present; otherwise parse the text.
    parsed = []
    for sec, mod, text in zip(df["duration_sec"], df["duration_mod"], df["duration"]):
        if pd.notna(sec) and sec > 0:
            text = f"{mod if mod in ('<', '>') else ''}{sec}s"
        parsed.append(parse_duration(text))
    df["dur"] = np.array([p[0] for p in parsed], dtype=float)
    df["type"] = pd.Series([p[1] for p in parsed], index=df.index, dtype=object)
    # maj/min flags only matter where no duration settles the type.
    df.loc[df["type"].isna() & (df["min"] == 1), "type"] = "short"
    df.loc[df["type"].isna() & (df["maj"] == 1), "type"] = "long"
    df["approx"] = (df["ie"] == 1) | (df["ns"] == 1)

    # Several people (and the logger) often report the same eruption. Merge
    # them, keeping the best time and whatever duration/type anyone recorded.
    df = df.sort_values("time", kind="stable")
    group, anchor, groups = -1, -np.inf, []
    for t in df["time"].to_numpy():
        if t - anchor > merge_minutes * 60:
            group, anchor = group + 1, t
        groups.append(group)
    df["group"] = groups
    df["primary_first"] = ~((df["primary"].isna()) | (df["primary"] == df["id"]))
    best = df.sort_values(["group", "approx", "primary_first", "time"], kind="stable")
    g = best.groupby("group", sort=True)
    # GroupBy.first() takes the first non-null value in each column.
    out = pd.DataFrame({"time": g["time"].first(), "approx": g["approx"].first()})
    out["duration"] = g["dur"].first()
    out["type"] = g["type"].first()
    # A timed duration outranks a conflicting bare "long"/"short" note.
    timed = out["duration"].notna()
    out.loc[timed, "type"] = np.where(out.loc[timed, "duration"] < SHORT_DURATION_MAX, "short", "long")
    out["type"] = out["type"].astype(object).where(out["type"].notna(), None)
    counts["distinct eruptions"] = len(out)
    return out.reset_index(drop=True), counts

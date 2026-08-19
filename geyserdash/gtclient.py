"""GeyserTimes API client.

    !! UNVERIFIED AGAINST THE LIVE API !!

geysertimes.org is not on this environment's network egress allowlist, so nothing here
has been exercised against a real response. Every field name below is inferred from how
the 2014 script consumed the v3 API (``entries``, ``time``, ``min``, ``ie``,
``geyserID``) plus the obvious modern spellings. Treat it as a well-documented first
draft, not as working code.

Two deliberate choices follow from that uncertainty:

* **Candidate key lists.** Each logical field is resolved by trying several plausible
  names rather than one hardcoded guess, so a rename between API versions degrades to a
  missing optional field instead of a crash or -- far worse -- a silent ``None`` that
  looks like real data.
* **A ``probe`` entry point.** Run ``python -m geyserdash.gtclient probe`` once access
  is granted and it reports the endpoints that answer, the keys actually present, and
  the observed types, so the mapping below can be corrected from evidence in one pass.

Type coercion is not defensive padding here: the 2014 script wrapped ``entry['time']``
in ``int()``, which strongly implies numeric fields arrive as JSON *strings*. If so,
its own ``entry['min'] == 1`` test could never fire, meaning every eruption silently
took the major-interval branch. Comparing through ``as_int`` avoids repeating that.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

DEFAULT_BASE = "https://geysertimes.org/api"
DEFAULT_VERSION = "v5"
FALLBACK_VERSION = "v3"
USER_AGENT = "geyserdash/0.1 (+https://github.com/jakefrisbee/geyser_realtime_prediction)"

# Candidate key names per logical field, tried in order.
ENTRY_KEYS = {
    "id": ("id", "entryID", "entry_id"),
    "geyser_id": ("geyserID", "geyser_id", "geyserId"),
    "time": ("time", "eruption_time", "timestamp", "start_time"),
    "duration": ("duration", "duration_seconds", "durationSeconds"),
    "major": ("major", "isMajor", "is_major"),
    "minor": ("min", "minor", "isMinor", "is_minor"),
    "in_eruption": ("ie", "inEruption", "in_eruption"),
    "exact": ("exact", "isExact", "accuracy"),
    "observer": ("observer", "username", "user", "submittedBy"),
}

PREDICTION_KEYS = {
    "id": ("id", "predictionID", "prediction_id"),
    "geyser_id": ("geyserID", "geyser_id", "geyserId"),
    "issued": ("timeCreated", "created", "issued_at", "submitted"),
    "predicted_for": ("prediction", "predicted_for", "time", "predictedTime"),
    "window": ("window", "uncertainty", "windowMinutes"),
    "source": ("source", "type", "predictionType", "origin"),
}


class GeyserTimesError(RuntimeError):
    pass


def pick(payload: dict[str, Any], names: tuple[str, ...]) -> Any:
    """First present, non-null value among ``names``."""
    for name in names:
        if name in payload and payload[name] is not None:
            return payload[name]
    return None


def as_int(value: Any) -> int | None:
    """Coerce a JSON number-or-string to int, returning None rather than raising.

    Returns None for genuinely absent data so a missing field can never be mistaken
    for a real zero.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def as_bool(value: Any) -> bool | None:
    """Coerce the several ways an API can spell a flag: 1/0, "1"/"0", true/false."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "t", "yes", "y"}:
        return True
    if text in {"0", "false", "f", "no", "n", ""}:
        return False
    return None


@dataclass
class GeyserTimesClient:
    base_url: str = DEFAULT_BASE
    version: str = DEFAULT_VERSION
    timeout: float = 30.0
    user_agent: str = USER_AGENT
    _seen_keys: dict[str, set[str]] = field(default_factory=dict, repr=False)

    def url(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}/{self.version}/{path.lstrip('/')}"

    def get(self, path: str) -> Any:
        request = urllib.request.Request(
            self.url(path), headers={"User-Agent": self.user_agent}
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise GeyserTimesError(f"{exc.code} from {self.url(path)}") from exc
        except urllib.error.URLError as exc:
            raise GeyserTimesError(
                f"cannot reach {self.url(path)}: {exc.reason}. If this is a proxy "
                f"refusal, geysertimes.org is not on the egress allowlist."
            ) from exc
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise GeyserTimesError(
                f"non-JSON response from {self.url(path)}: {raw[:200]!r}"
            ) from exc

    @staticmethod
    def unwrap(payload: Any, *candidates: str) -> list[dict[str, Any]]:
        """Pull the record list out of whichever envelope the API uses."""
        if isinstance(payload, list):
            return [p for p in payload if isinstance(p, dict)]
        if isinstance(payload, dict):
            for key in (*candidates, "data", "results"):
                value = payload.get(key)
                if isinstance(value, list):
                    return [v for v in value if isinstance(v, dict)]
        return []

    def geysers(self) -> list[dict[str, Any]]:
        """The geyser catalogue -- the source for the four unresolved IDs."""
        return self.unwrap(self.get("geysers"), "geysers")

    def latest_entries(self, gt_ids: list[int]) -> list[dict[str, Any]]:
        """Most recent eruption per geyser. Mirrors the 2014 script's endpoint."""
        joined = ";".join(str(i) for i in gt_ids)
        return self.unwrap(self.get(f"entries_latest/{joined}"), "entries")

    def entries(self, since_utc: int | None = None) -> list[dict[str, Any]]:
        path = "entries" if since_utc is None else f"entries?since={since_utc}"
        return self.unwrap(self.get(path), "entries")

    def predictions(self, since_utc: int | None = None) -> list[dict[str, Any]]:
        path = "predictions" if since_utc is None else f"predictions?since={since_utc}"
        return self.unwrap(self.get(path), "predictions")

    def normalise_entry(self, raw: dict[str, Any], geyser_pk: int) -> dict[str, Any]:
        """Map a raw entry onto the ``eruptions`` table's columns."""
        self._seen_keys.setdefault("entry", set()).update(raw.keys())
        erupted_at = as_int(pick(raw, ENTRY_KEYS["time"]))
        if erupted_at is None:
            raise GeyserTimesError(f"entry has no usable timestamp: {raw!r}")
        return {
            "gt_entry_id": as_int(pick(raw, ENTRY_KEYS["id"])),
            "geyser_id": geyser_pk,
            "time_utc": erupted_at,
            "duration_s": as_float(pick(raw, ENTRY_KEYS["duration"])),
            "is_major": _flag(as_bool(pick(raw, ENTRY_KEYS["major"]))),
            "is_minor": _flag(as_bool(pick(raw, ENTRY_KEYS["minor"]))),
            "in_eruption": int(bool(as_bool(pick(raw, ENTRY_KEYS["in_eruption"])))),
            "is_exact": _flag(as_bool(pick(raw, ENTRY_KEYS["exact"]))),
            "observer": _text(pick(raw, ENTRY_KEYS["observer"])),
            "raw_json": json.dumps(raw, separators=(",", ":"), sort_keys=True),
            "fetched_at": int(time.time()),
        }

    def normalise_prediction(
        self, raw: dict[str, Any], geyser_pk: int
    ) -> dict[str, Any] | None:
        """Map a raw prediction onto the ``predictions`` table's columns.

        Returns None when the record lacks the timestamps scoring depends on -- an
        unscoreable prediction is worse than no row, since it would dilute the counts.
        """
        self._seen_keys.setdefault("prediction", set()).update(raw.keys())
        issued = as_int(pick(raw, PREDICTION_KEYS["issued"]))
        predicted_for = as_int(pick(raw, PREDICTION_KEYS["predicted_for"]))
        if issued is None or predicted_for is None:
            return None
        return {
            "gt_prediction_id": as_int(pick(raw, PREDICTION_KEYS["id"])),
            "geyser_id": geyser_pk,
            "source": _text(pick(raw, PREDICTION_KEYS["source"])) or "unknown",
            "issued_at_utc": issued,
            "predicted_for_utc": predicted_for,
            "window_minutes": as_float(pick(raw, PREDICTION_KEYS["window"])),
            "raw_json": json.dumps(raw, separators=(",", ":"), sort_keys=True),
        }

    def observed_keys(self) -> dict[str, list[str]]:
        """Keys actually seen, for correcting the candidate lists from evidence."""
        return {kind: sorted(keys) for kind, keys in self._seen_keys.items()}


def _flag(value: bool | None) -> int | None:
    return None if value is None else int(value)


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def probe() -> int:
    """Report what the live API actually returns. Run this first once unblocked.

    Prints, per endpoint, whether it answers and which of our candidate keys resolve
    against a sample record -- turning the guesswork above into a short correction list.
    """
    for version in (DEFAULT_VERSION, FALLBACK_VERSION):
        client = GeyserTimesClient(version=version)
        print(f"\n=== {client.base_url}/{version} ===")
        for label, call in (
            ("geysers", client.geysers),
            ("entries", client.entries),
            ("predictions", client.predictions),
        ):
            try:
                records = call()
            except GeyserTimesError as exc:
                print(f"  {label:<12} FAILED: {exc}")
                continue
            print(f"  {label:<12} OK, {len(records)} record(s)")
            if not records:
                continue
            sample = records[0]
            print(f"    keys: {sorted(sample)}")
            print(f"    sample: {json.dumps(sample, sort_keys=True)[:400]}")
            mapping = ENTRY_KEYS if label == "entries" else PREDICTION_KEYS
            if label in {"entries", "predictions"}:
                for logical, candidates in mapping.items():
                    hit = next((c for c in candidates if c in sample), None)
                    status = f"-> {hit!r}" if hit else "!! NO CANDIDATE MATCHED"
                    print(f"      {logical:<14} {status}")
    return 0


if __name__ == "__main__":
    sys.exit(probe())

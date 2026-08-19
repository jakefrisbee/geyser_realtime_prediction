"""Geyser registry: identity, GeyserTimes IDs, and fallback interval priors.

This is the single source of truth for which geysers the dashboard covers. Both the
ingest layer (which IDs to request) and the prediction layer (what to fall back to when
history is thin) read from here, so the request set and the dispatch set cannot drift
apart -- a failure mode the original 2014 script had, where geysers were matched by
list position rather than by ID.
"""

from __future__ import annotations

from dataclasses import dataclass

PARK_TZ = "America/Denver"


@dataclass(frozen=True)
class SeedPrior:
    """Fallback interval constants for a geyser with too little observed history.

    These are the National Park Service values as of January 2014, carried over
    verbatim from ``python/old_faithful_simple.py``. They are a floor, not a target:
    once a geyser has enough clean intervals the empirical model supersedes them
    entirely. They are more than a decade old and several are known to have shifted
    (notably Grand and Daisy), so anything predicted from a seed prior is labelled as
    such in the UI rather than presented with the same confidence as a fitted window.
    """

    interval_short: float
    """Minutes to the next eruption following a short/minor eruption."""

    interval_long: float
    """Minutes to the next eruption following a long/major eruption."""

    window: float
    """Plus-or-minus window, in minutes."""

    ie_interval_adj: float = 0.0
    """Subtracted from the interval when the eruption was logged in-progress ("ie"),
    since the true start time was earlier than the logged time."""

    ie_window_adj: float = 0.0
    """Added to the window for an in-progress observation, to reflect that uncertainty."""


@dataclass(frozen=True)
class GeyserSpec:
    slug: str
    name: str
    gt_id: int | None
    """GeyserTimes geyser ID. ``None`` means unresolved -- see ``UNRESOLVED`` below."""

    seed: SeedPrior | None = None
    split_on: str | None = None
    """Which covariate splits this geyser's interval distribution into sub-populations.

    One of ``"duration"`` (short vs long previous eruption), ``"major_minor"``,
    ``"series"`` (position within an eruption series), or ``None`` for geysers modelled
    with a single pooled distribution.
    """

    trigger_slug: str | None = None
    """Another tracked series that announces this geyser's eruption (Beehive's
    Indicator for Beehive). When a trigger is active it overrides the interval model."""

    predictable: bool = True
    notes: str = ""


# The five IDs below are the only ones we can source rather than guess: they are
# documented in the 2014 script's header comment and were in working use against the
# v3 API. The remaining four are deliberately None -- see UNRESOLVED.
GEYSERS: tuple[GeyserSpec, ...] = (
    GeyserSpec(
        slug="old-faithful",
        name="Old Faithful",
        gt_id=2,
        seed=SeedPrior(62, 95, 10, ie_interval_adj=2, ie_window_adj=1),
        split_on="duration",
        notes="Interval keys off the previous eruption's duration: short eruptions are "
        "followed by a shorter interval than long ones. The most heavily observed "
        "geyser in the park, so its fitted distribution should be trusted over the seed.",
    ),
    GeyserSpec(
        slug="castle",
        name="Castle",
        gt_id=5,
        seed=None,
        split_on="major_minor",
        notes="The 2014 script carried no constants for Castle -- its params entry was "
        "commented out with the note 'Castle needs its own method', because a minor "
        "eruption does not reset the cycle the way a major does. Modelled here by "
        "splitting on major/minor rather than with a single interval.",
    ),
    GeyserSpec(
        slug="daisy",
        name="Daisy",
        gt_id=4,
        seed=SeedPrior(165, 165, 15, ie_interval_adj=2, ie_window_adj=1),
        notes="Single pooled interval in the 2014 constants (short and long identical).",
    ),
    GeyserSpec(
        slug="grand",
        name="Grand",
        gt_id=13,
        seed=SeedPrior(450, 450, 90, ie_interval_adj=5, ie_window_adj=10),
        notes="Eruption timing interacts with neighbouring Turban and Vent; that "
        "coupling is a phase-2 covariate, not modelled in phase 1.",
    ),
    GeyserSpec(
        slug="riverside",
        name="Riverside",
        gt_id=7,
        seed=SeedPrior(360, 360, 30, ie_interval_adj=15, ie_window_adj=10),
        notes="Single pooled interval in the 2014 constants.",
    ),
    GeyserSpec(
        slug="beehive",
        name="Beehive",
        gt_id=None,
        split_on=None,
        trigger_slug="beehive-indicator",
        notes="Conventionally predicted from Beehive's Indicator rather than from its "
        "own interval: once the Indicator starts, Beehive follows shortly after. The "
        "Indicator is ingested as its own series and used as a trigger.",
    ),
    GeyserSpec(
        slug="beehive-indicator",
        name="Beehive's Indicator",
        gt_id=None,
        predictable=False,
        notes="Ingested for its trigger signal only; not predicted or shown as a card.",
    ),
    GeyserSpec(
        slug="artemisia",
        name="Artemisia",
        gt_id=None,
        notes="Long interval and comparatively sparse observation -- expect a high "
        "censored-interval fraction and correspondingly wide windows.",
    ),
    GeyserSpec(
        slug="great-fountain",
        name="Great Fountain",
        gt_id=None,
        notes="AMBIGUOUS REQUEST: 'Fountain' was requested. NPS publishes predictions "
        "for Great Fountain, and Fountain is a separate geyser in the Lower Basin. "
        "Defaulting to Great Fountain; see UNRESOLVED.",
    ),
    GeyserSpec(
        slug="lion",
        name="Lion",
        gt_id=None,
        split_on="series",
        notes="Erupts in series. The initial eruption of a series follows a much longer "
        "interval than the ones after it, so a pooled distribution would be bimodal and "
        "produce a window spanning both modes.",
    ),
)

BY_SLUG: dict[str, GeyserSpec] = {g.slug: g for g in GEYSERS}


UNRESOLVED = """\
Four geyser IDs are unresolved because geysertimes.org is not reachable from this
environment (CONNECT tunnel failed, 403 -- the host is not on the egress allowlist):

    beehive, beehive-indicator, artemisia, great-fountain, lion

They are recorded as gt_id=None rather than guessed, so a wrong ID cannot silently
attach one geyser's eruptions to another's name. Resolve them by listing the API's
geyser catalogue and matching on name, then fill them in here.

Also to confirm at that point:
  - 'Fountain' vs 'Great Fountain' (see the great-fountain entry above)
  - whether Beehive's Indicator is a distinct geyser record or a flag on Beehive entries
"""


def predictable() -> tuple[GeyserSpec, ...]:
    """Geysers that get a prediction card, in registry order."""
    return tuple(g for g in GEYSERS if g.predictable)


def resolved() -> tuple[GeyserSpec, ...]:
    """Geysers whose GeyserTimes ID is known, and which can therefore be ingested."""
    return tuple(g for g in GEYSERS if g.gt_id is not None)


def unresolved() -> tuple[GeyserSpec, ...]:
    return tuple(g for g in GEYSERS if g.gt_id is None)

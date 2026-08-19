"""View-layer helpers and chart rendering."""

from __future__ import annotations

from geyserdash import charts, service
from geyserdash.intervals import Interval, Quality
from geyserdash.web import label_for, slot_for


def test_colour_follows_the_source_not_its_ranking() -> None:
    """Regression: tables are sorted by MAE, so a swatch derived from row position
    repainted a source whenever its rank changed -- NPS was blue on the accuracy
    page and orange on a geyser page. The slot must depend only on identity."""
    assert slot_for("nps") == 1
    assert slot_for("geysertimes") == 2
    # Stable no matter what order callers happen to iterate in.
    assert [slot_for(s) for s in ("geysertimes", "nps")] == [2, 1]


def test_unknown_sources_get_a_stable_slot() -> None:
    """A phase-2 model registers as just another source; it still needs one colour."""
    first = slot_for("model:kaplan-meier")
    assert first == slot_for("model:kaplan-meier")
    assert 1 <= first <= 2


def test_label_for_falls_back_readably() -> None:
    assert label_for("nps") == "NPS"
    assert label_for("some_new_source") == "Some New Source"


def test_park_time_renders_in_park_local_time_not_utc() -> None:
    """The original script printed time.gmtime(), so every displayed prediction was
    hours adrift from the basin it described."""
    # 2024-07-04 18:30 UTC == 12:30 MDT (UTC-6 in July).
    assert service.park_time(1720117800, "%H:%M") == "12:30"
    assert service.park_time(None) == "--"


def test_humanise_minutes_picks_a_sensible_unit() -> None:
    assert service.humanise_minutes(45) == "45 min"
    assert service.humanise_minutes(150) == "2.5 h"
    assert service.humanise_minutes(60 * 72) == "3.0 d"
    assert service.humanise_minutes(None) == "--"


def _clean(values: list[float]) -> list[Interval]:
    return [Interval(i, i + 1, v, v, Quality.CLEAN, None) for i, v in enumerate(values)]


def test_interval_histogram_and_survival_curve() -> None:
    ivs = _clean([60, 70, 80, 90, 100, 110])
    bins = service.interval_histogram(ivs, bins=5)
    assert sum(count for _, count in bins) == 6

    curve = service.survival_curve(ivs, points=10)
    assert curve[0][1] == 1.0, "nothing has erupted at elapsed zero"
    assert curve[-1][1] == 0.0, "everything has erupted by the longest interval"
    assert all(
        later <= earlier for (_, earlier), (_, later) in zip(curve, curve[1:])
    ), "survival must be monotonically non-increasing"


def test_charts_degrade_to_a_message_instead_of_crashing() -> None:
    """Beehive and Artemisia have zero clean intervals, so empty inputs are a normal
    state these charts must handle, not an error case."""
    assert "No clean intervals" in charts.histogram([])
    assert "survival curve" in charts.survival([])
    assert "No scored predictions" in charts.grouped_bars([], [])
    assert "No scored predictions" in charts.error_distribution([])
    assert "No window" in charts.window_bar(1000, None, None, None)


def test_charts_render_expected_series_classes() -> None:
    svg = charts.grouped_bars(
        ["Old Faithful", "Grand"],
        [("NPS", [4.0, 11.0], 1), ("GeyserTimes", [4.0, 17.0], 2)],
    )
    assert "bar-series-1" in svg and "bar-series-2" in svg
    # Every bar carries its value, including the largest.
    assert ">17</text>" in svg

    dist = charts.error_distribution(
        [("NPS", [(-5.0, 2), (0.0, 9)], 1), ("GeyserTimes", [(0.0, 7)], 2)]
    )
    assert "line-series-1" in dist and "line-series-2" in dist


def test_window_bar_places_now_marker_and_window() -> None:
    svg = charts.window_bar(
        now_utc=1000, lo_utc=1600, hi_utc=2200, last_utc=400
    )
    assert "now-marker" in svg
    assert "window-fill" in svg

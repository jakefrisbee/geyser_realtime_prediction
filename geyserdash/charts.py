"""Inline-SVG chart rendering.

Server-rendered SVG rather than a charting library: no CDN dependency, no build step,
works with the network unavailable, and it keeps the mark specs (2px lines, rounded
data-ends, 2px gaps between adjacent bars, recessive grid) explicit rather than fighting
a library's defaults.

Colours are referenced as CSS custom properties, never literal hex, so light and dark
steps swap in one place. Text uses ink tokens rather than the series colour; a coloured
mark beside a label carries identity instead.
"""

from __future__ import annotations

from html import escape

BAR_RADIUS = 4
BAR_GAP = 2


def _empty(message: str, width: int, height: int) -> str:
    return (
        f'<svg viewBox="0 0 {width} {height}" role="img" class="chart" '
        f'aria-label="{escape(message)}">'
        f'<text x="{width / 2}" y="{height / 2}" text-anchor="middle" '
        f'class="chart-empty">{escape(message)}</text></svg>'
    )


def histogram(
    bins: list[tuple[float, int]],
    width: int = 520,
    height: int = 190,
    label: str = "Interval distribution",
) -> str:
    """Single-series distribution of observed intervals."""
    if not bins:
        return _empty("No clean intervals to plot", width, height)

    pad_l, pad_r, pad_t, pad_b = 38, 10, 12, 26
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    peak = max(count for _, count in bins) or 1
    slot = plot_w / len(bins)
    bar_w = max(slot - BAR_GAP, 1)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" class="chart" '
        f'aria-label="{escape(label)}">'
    ]
    for frac in (0.0, 0.5, 1.0):
        y = pad_t + plot_h * (1 - frac)
        parts.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" '
            f'class="grid"/>'
        )
        parts.append(
            f'<text x="{pad_l - 6}" y="{y + 3:.1f}" text-anchor="end" '
            f'class="tick">{peak * frac:.0f}</text>'
        )

    for i, (lo, count) in enumerate(bins):
        h = (count / peak) * plot_h
        x = pad_l + i * slot
        y = pad_t + plot_h - h
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{max(h, 0):.1f}" '
            f'rx="{BAR_RADIUS}" class="bar-series-1">'
            f"<title>{lo:.0f} min: {count} interval(s)</title></rect>"
        )

    first, last = bins[0][0], bins[-1][0]
    parts.append(
        f'<text x="{pad_l}" y="{height - 8}" class="tick">{first:.0f}</text>'
        f'<text x="{width - pad_r}" y="{height - 8}" text-anchor="end" '
        f'class="tick">{last:.0f} min</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def survival(
    curve: list[tuple[float, float]],
    elapsed_minutes: float | None = None,
    width: int = 520,
    height: int = 190,
) -> str:
    """Empirical survival curve, with a marker at the current elapsed time."""
    if not curve:
        return _empty("Not enough clean intervals for a survival curve", width, height)

    pad_l, pad_r, pad_t, pad_b = 38, 10, 12, 26
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    span = curve[-1][0] or 1.0

    def px(t: float) -> float:
        return pad_l + (t / span) * plot_w

    def py(p: float) -> float:
        return pad_t + (1 - p) * plot_h

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" class="chart" '
        f'aria-label="Probability the geyser has not yet erupted, by elapsed time">'
    ]
    for frac in (0.0, 0.5, 1.0):
        y = py(frac)
        parts.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" '
            f'class="grid"/>'
            f'<text x="{pad_l - 6}" y="{y + 3:.1f}" text-anchor="end" '
            f'class="tick">{frac:.0%}</text>'
        )

    points = " ".join(f"{px(t):.1f},{py(p):.1f}" for t, p in curve)
    parts.append(f'<polyline points="{points}" class="line-series-1"/>')

    if elapsed_minutes is not None and 0 <= elapsed_minutes <= span:
        x = px(elapsed_minutes)
        surviving = next(
            (p for t, p in curve if t >= elapsed_minutes), curve[-1][1]
        )
        parts.append(
            f'<line x1="{x:.1f}" y1="{pad_t}" x2="{x:.1f}" y2="{pad_t + plot_h}" '
            f'class="marker-line"/>'
            f'<circle cx="{x:.1f}" cy="{py(surviving):.1f}" r="5" class="marker-dot">'
            f"<title>{elapsed_minutes:.0f} min elapsed: {surviving:.0%} of recorded "
            f"intervals were still running at this point</title></circle>"
        )

    parts.append(
        f'<text x="{pad_l}" y="{height - 8}" class="tick">0</text>'
        f'<text x="{width - pad_r}" y="{height - 8}" text-anchor="end" '
        f'class="tick">{span:.0f} min elapsed</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def grouped_bars(
    categories: list[str],
    series: list[tuple[str, list[float], int]],
    width: int = 620,
    height: int = 300,
    unit: str = "min",
    label: str = "Comparison by category",
) -> str:
    """Horizontal grouped bars for comparing sources across geysers.

    Horizontal because the category labels are geyser names -- rotating them under a
    vertical axis would make them the hardest thing on the chart to read.
    """
    if not categories or not series:
        return _empty("No scored predictions to compare", width, height)

    pad_l, pad_r, pad_t, pad_b = 108, 44, 8, 22
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    peak = max((max(vals) if vals else 0) for _, vals, _ in series) or 1
    row_h = plot_h / len(categories)
    bar_h = max((row_h - BAR_GAP * 2) / len(series) - BAR_GAP, 3)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" class="chart" '
        f'aria-label="{escape(label)}">'
    ]
    for frac in (0.0, 0.5, 1.0):
        x = pad_l + plot_w * frac
        parts.append(
            f'<line x1="{x:.1f}" y1="{pad_t}" x2="{x:.1f}" y2="{pad_t + plot_h:.1f}" '
            f'class="grid"/>'
            f'<text x="{x:.1f}" y="{height - 6}" text-anchor="middle" '
            f'class="tick">{peak * frac:.0f}</text>'
        )

    for row, category in enumerate(categories):
        y0 = pad_t + row * row_h
        parts.append(
            f'<text x="{pad_l - 8}" y="{y0 + row_h / 2 + 3:.1f}" text-anchor="end" '
            f'class="cat-label">{escape(category)}</text>'
        )
        for s, (name, values, slot) in enumerate(series):
            value = values[row] if row < len(values) else 0.0
            w = (value / peak) * plot_w
            y = y0 + BAR_GAP + s * (bar_h + BAR_GAP)
            parts.append(
                f'<rect x="{pad_l}" y="{y:.1f}" width="{max(w, 1):.1f}" '
                f'height="{bar_h:.1f}" rx="{BAR_RADIUS}" '
                f'class="bar-series-{slot}">'
                f"<title>{escape(name)} — {escape(category)}: "
                f"{value:.1f} {escape(unit)}</title></rect>"
            )
            # Label every bar: labelling only the first series left the largest
            # value on the chart (the worst-performing source) without a number.
            parts.append(
                f'<text x="{pad_l + max(w, 1) + 6:.1f}" '
                f'y="{y + bar_h / 2 + 3:.1f}" class="value-label">'
                f"{value:.0f}</text>"
            )
    parts.append("</svg>")
    return "".join(parts)


def error_distribution(
    series: list[tuple[str, list[tuple[float, int]], int]],
    width: int = 620,
    height: int = 220,
) -> str:
    """Signed-error distributions, overlaid as outlines so both stay readable.

    Shape is the point: two sources can share an MAE while one is consistently early
    and the other merely noisy. A mean cannot show that; this can. Zero is marked
    because the whole question is which side of it a source sits on.
    """
    if not series or all(not bins for _, bins, _ in series):
        return _empty("No scored predictions to distribute", width, height)

    all_bins = sorted({b for _, bins, _ in series for b, _ in bins})
    if not all_bins:
        return _empty("No scored predictions to distribute", width, height)

    pad_l, pad_r, pad_t, pad_b = 40, 12, 12, 34
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    peak = max((c for _, bins, _ in series for _, c in bins), default=1) or 1
    lo, hi = all_bins[0], all_bins[-1]
    span = (hi - lo) or 1

    def px(v: float) -> float:
        return pad_l + ((v - lo) / span) * plot_w

    def py(c: float) -> float:
        return pad_t + (1 - c / peak) * plot_h

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" class="chart" '
        f'aria-label="Distribution of signed prediction error by source">'
    ]
    for frac in (0.0, 0.5, 1.0):
        y = py(peak * frac)
        parts.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" '
            f'class="grid"/>'
        )

    zero_x = px(0)
    parts.append(
        f'<line x1="{zero_x:.1f}" y1="{pad_t}" x2="{zero_x:.1f}" '
        f'y2="{pad_t + plot_h:.1f}" class="zero-line"/>'
        f'<text x="{zero_x:.1f}" y="{height - 18}" text-anchor="middle" '
        f'class="tick">exact</text>'
    )

    for name, bins, slot in series:
        if not bins:
            continue
        lookup = dict(bins)
        points = " ".join(
            f"{px(b):.1f},{py(lookup.get(b, 0)):.1f}" for b in all_bins
        )
        parts.append(
            f'<polyline points="{points}" class="line-series-{slot}">'
            f"<title>{escape(name)}</title></polyline>"
        )

    parts.append(
        f'<text x="{pad_l}" y="{height - 18}" class="tick">{lo:+.0f} min</text>'
        f'<text x="{width - pad_r}" y="{height - 18}" text-anchor="end" '
        f'class="tick">{hi:+.0f} min</text>'
        f'<text x="{width / 2:.0f}" y="{height - 4}" text-anchor="middle" '
        f'class="axis-title">negative = predicted late · positive = predicted early'
        f"</text>"
    )
    parts.append("</svg>")
    return "".join(parts)


def window_bar(
    now_utc: int,
    lo_utc: int | None,
    hi_utc: int | None,
    last_utc: int | None,
    width: int = 300,
    height: int = 26,
) -> str:
    """A one-line timeline: now, and where the predicted window sits ahead of it.

    Scaled to the window's own horizon rather than a fixed span, so a 30-minute Old
    Faithful window and a 12-hour Artemisia window are both legible.
    """
    if lo_utc is None or hi_utc is None:
        return _empty("No window", width, height)

    horizon_start = min(now_utc, last_utc or now_utc)
    horizon_end = max(hi_utc, now_utc + 60)
    span = max(horizon_end - horizon_start, 60)

    def px(t: int) -> float:
        return ((t - horizon_start) / span) * width

    lo_x, hi_x, now_x = px(lo_utc), px(hi_utc), px(now_utc)
    mid_y = height / 2
    return (
        f'<svg viewBox="0 0 {width} {height}" role="img" class="window-bar" '
        f'aria-label="Predicted eruption window relative to now">'
        f'<line x1="0" y1="{mid_y}" x2="{width}" y2="{mid_y}" class="track"/>'
        f'<rect x="{lo_x:.1f}" y="{mid_y - 6:.1f}" '
        f'width="{max(hi_x - lo_x, 3):.1f}" height="12" rx="{BAR_RADIUS}" '
        f'class="window-fill"/>'
        f'<line x1="{now_x:.1f}" y1="2" x2="{now_x:.1f}" y2="{height - 2}" '
        f'class="now-marker"/>'
        f"</svg>"
    )

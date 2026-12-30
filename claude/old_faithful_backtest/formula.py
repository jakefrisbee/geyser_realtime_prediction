"""The Old Faithful "Master Prediction Formula" (reference sheet, sections 2 and 3).

All durations and intervals are in minutes. This module is pure: it knows
nothing about data files, so it can also be used for live predictions.
"""

SHORT_DURATION_MAX = 3.0  # D_n < 3.0 min  => Short
SHORT_INTERVAL_MAX = 80.0  # I_n < 80 min  => the preceding eruption was Short

DEFAULT_SHORT = 1.97
DEFAULT_LONG_AFTER_LONG = 4.05
DEFAULT_LONG_AFTER_SHORT = 4.45


def default_duration(is_short, preceding_short):
    if is_short:
        return DEFAULT_SHORT
    return DEFAULT_LONG_AFTER_SHORT if preceding_short else DEFAULT_LONG_AFTER_LONG


def predict(form, is_short, preceding_short, interval, baseline, duration=None):
    """Predicted wait until the next eruption.

    form             "A" (full regression) or "B" (centred on the baseline).
                     They differ only when the just-observed eruption is Long.
    is_short         just-observed eruption E_n was Short (unknown => False)
    preceding_short  eruption before it, E_n-1, was Short
    interval         I_n, the interval that E_n just completed
    baseline         rolling mean of recent Long->Long intervals
    duration         D_n, or None if it was not timed
    """
    default = default_duration(is_short, preceding_short)
    d = default if duration is None else duration
    excess = interval - baseline

    if is_short:
        return 45.62 + 12.69 * d - 0.29 * excess

    p = 1 if preceding_short else 0
    if form == "A":
        return 35.16 + 0.508 * baseline + 3.16 * d + 5.44 * p - 0.24 * (1 - p) * excess
    if form == "B":
        return baseline + 3.16 * (d - default) + 5.76 * p - 0.245 * (1 - p) * excess
    raise ValueError(f"unknown form: {form!r}")

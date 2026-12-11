"""Deterministic performance rating (SPEC section 10).

The rule is fixed and lives here, so ratings are consistent and testable. The LLM only
explains a rating; it never decides one.
"""

from __future__ import annotations

from dataclasses import dataclass

from portfolio.metrics import SecurityMetrics

PERFORMING_WELL = "Performing well"
MIXED = "Mixed"
UNDERPERFORMING = "Underperforming"
INSUFFICIENT_HISTORY = "Insufficient history"
NOT_RATED = "Not rated"

ALL_RATINGS = (PERFORMING_WELL, MIXED, UNDERPERFORMING, INSUFFICIENT_HISTORY, NOT_RATED)


@dataclass(frozen=True)
class RatingRules:
    """Every threshold in one place, so later versions can change them."""

    short_window: str = "6M"
    long_windows: tuple[str, ...] = ("10Y", "5Y", "1Y")  # longest available is used
    minimum_history_window: str = "1Y"  # needs a result for this window to be rated at all
    margin: float = 0.0  # a return must beat inflation by MORE than this


RULES = RatingRules()


@dataclass(frozen=True)
class Rating:
    label: str
    reason: str
    long_window: str | None = None
    beats_short: bool | None = None
    beats_long: bool | None = None


def rate(metrics: SecurityMetrics, rules: RatingRules = RULES) -> Rating:
    """Rate one security against inflation."""
    if metrics.asset_class == "cash" or metrics.status == "cash":
        return Rating(NOT_RATED, "Cash is not rated.")
    if metrics.status == "no_data":
        return Rating(NOT_RATED, "No market data.")

    minimum = metrics.windows[rules.minimum_history_window]
    if not minimum.basis_return.ok:
        since = metrics.first_date.isoformat() if metrics.first_date else "unknown"
        return Rating(
            INSUFFICIENT_HISTORY,
            f"Less than 1 year of price history (since {since}).",
        )

    short = metrics.windows[rules.short_window]
    long_key = next(
        (k for k in rules.long_windows if metrics.windows[k].basis_return.ok), None
    )
    long = metrics.windows[long_key]
    if not (short.inflation.ok and long.inflation.ok):
        return Rating(NOT_RATED, "Inflation data is unavailable.")

    beats_short = short.basis_return.value > short.inflation.value + rules.margin
    beats_long = long.basis_return.value > long.inflation.value + rules.margin
    wins = int(beats_short) + int(beats_long)
    label = (PERFORMING_WELL, MIXED, UNDERPERFORMING)[2 - wins]
    reason = (
        f"{'Beats' if beats_short else 'Does not beat'} inflation over 6 months; "
        f"{'beats' if beats_long else 'does not beat'} it over {long.window.label} (annualized)."
    )
    return Rating(label, reason, long_key, beats_short, beats_long)

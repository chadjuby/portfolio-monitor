"""Rating tests (SPEC section 14, item 5): each outcome from fixed inputs."""

from datetime import date

import pandas as pd
import pytest

from portfolio import rating as rt
from portfolio.metrics import compute_security_metrics
from tests.fakes import calendar_series, monthly_cpi

END = date(2026, 12, 11)
CPI = monthly_cpi(date(2013, 1, 1), date(2026, 11, 1))  # 0.2% a month, about 2.43% a year


def metrics_for(prices, asset_class="equity", cpi=CPI, spy=None):
    return compute_security_metrics("TEST", asset_class, prices, cpi, spy, spy)


def spliced(first_rate: float, second_rate: float, months_in_second: int, start=date(2014, 1, 1)):
    """Grow at first_rate, then at second_rate for the last `months_in_second` months."""
    split = (pd.Timestamp(END) - pd.DateOffset(months=months_in_second)).date()
    a = calendar_series(start, split, first_rate)
    b = calendar_series(split, END, second_rate, base=a.iloc[-1])
    return pd.concat([a, b[b.index > pd.Timestamp(split)]])


def test_performing_well_beats_inflation_short_and_long():
    r = rt.rate(metrics_for(calendar_series(date(2014, 1, 1), END, 0.10)))
    assert r.label == rt.PERFORMING_WELL
    assert r.beats_short and r.beats_long and r.long_window == "10Y"


def test_underperforming_beats_neither():
    r = rt.rate(metrics_for(calendar_series(date(2014, 1, 1), END, 0.0)))
    assert r.label == rt.UNDERPERFORMING and not r.beats_short and not r.beats_long


def test_mixed_when_long_window_beats_but_six_months_does_not():
    r = rt.rate(metrics_for(spliced(0.15, -0.30, 6)))  # strong for years, then a drop
    assert (r.label, r.beats_short, r.beats_long) == (rt.MIXED, False, True)


def test_mixed_when_six_months_beats_but_long_window_does_not():
    r = rt.rate(metrics_for(spliced(-0.05, 0.30, 6)))  # weak for years, then a rally
    assert (r.label, r.beats_short, r.beats_long) == (rt.MIXED, True, False)


@pytest.mark.parametrize(
    "start,expected",
    [(date(2014, 1, 1), "10Y"), (date(2019, 6, 1), "5Y"), (date(2024, 6, 1), "1Y")],
)
def test_uses_the_longest_available_long_window(start, expected):
    r = rt.rate(metrics_for(calendar_series(start, END, 0.10)))
    assert r.label == rt.PERFORMING_WELL and r.long_window == expected


@pytest.mark.parametrize("start", [date(2026, 11, 1), date(2026, 4, 1), date(2025, 12, 20)])
def test_less_than_one_year_is_insufficient_history(start):
    r = rt.rate(metrics_for(calendar_series(start, END, 0.50)))  # great returns do not matter
    assert r.label == rt.INSUFFICIENT_HISTORY
    assert f"since {start.isoformat()}" in r.reason


def test_just_over_one_year_is_rated():
    r = rt.rate(metrics_for(calendar_series(date(2025, 12, 1), END, 0.10)))
    assert r.label == rt.PERFORMING_WELL and r.long_window == "1Y"


def test_cash_and_missing_prices_are_not_rated():
    assert rt.rate(metrics_for(calendar_series(date(2014, 1, 1), END, 0.0), asset_class="cash")).label == rt.NOT_RATED
    assert rt.rate(metrics_for(None)).label == rt.NOT_RATED
    assert rt.rate(metrics_for(pd.Series(dtype=float))).reason == "No market data."


def test_missing_inflation_data_is_not_rated():
    r = rt.rate(metrics_for(calendar_series(date(2014, 1, 1), END, 0.10), cpi=pd.Series(dtype=float)))
    assert r.label == rt.NOT_RATED and "Inflation" in r.reason


def test_bonds_are_rated_against_inflation_like_everything_else():
    assert rt.rate(metrics_for(calendar_series(date(2014, 1, 1), END, 0.04), "bond")).label == rt.PERFORMING_WELL
    assert rt.rate(metrics_for(calendar_series(date(2014, 1, 1), END, 0.01), "bond")).label == rt.UNDERPERFORMING


def test_benchmarks_do_not_change_the_rating():
    prices = calendar_series(date(2014, 1, 1), END, 0.04)
    weak = rt.rate(metrics_for(prices, spy=calendar_series(date(2014, 1, 1), END, 0.30)))
    none = rt.rate(metrics_for(prices))
    assert weak.label == none.label == rt.PERFORMING_WELL  # far behind the S&P 500, still ahead of inflation


def test_thresholds_live_in_one_place():
    prices = calendar_series(date(2014, 1, 1), END, 0.10)
    assert rt.rate(metrics_for(prices)).label == rt.PERFORMING_WELL
    strict = rt.RatingRules(margin=0.50)  # must beat inflation by 50 percentage points
    assert rt.rate(metrics_for(prices), strict).label == rt.UNDERPERFORMING
    short_only = rt.RatingRules(long_windows=("1Y",))
    assert rt.rate(metrics_for(prices), short_only).long_window == "1Y"


def test_every_label_is_known():
    assert set(rt.ALL_RATINGS) == {
        "Performing well", "Mixed", "Underperforming", "Insufficient history", "Not rated"
    }


def hand_built(short_return, short_inflation, long_return, long_inflation):
    """Metrics with exact, chosen numbers, so ties can be tested."""
    from portfolio.metrics import (
        WINDOWS, MetricValue, SecurityMetrics, WindowMetrics,
    )

    metrics = SecurityMetrics("TEST", "equity", first_date=date(2010, 1, 1), last_date=END)
    values = {
        "6M": (short_return, short_inflation), "1Y": (long_return, long_inflation),
        "5Y": (long_return, long_inflation), "10Y": (long_return, long_inflation),
    }
    for window in WINDOWS:
        r, i = values[window.key]
        metrics.windows[window.key] = WindowMetrics(
            window=window, basis_return=MetricValue(r), inflation=MetricValue(i)
        )
    return metrics


def test_equal_to_inflation_does_not_beat_it():
    assert rt.rate(hand_built(0.02, 0.02, 0.05, 0.05)).label == rt.UNDERPERFORMING
    assert rt.rate(hand_built(0.0201, 0.02, 0.0501, 0.05)).label == rt.PERFORMING_WELL
    assert rt.rate(hand_built(0.0201, 0.02, 0.05, 0.05)).label == rt.MIXED
    assert rt.rate(hand_built(0.02, 0.02, 0.0501, 0.05)).label == rt.MIXED

"""Metrics tests (SPEC section 14, item 4): synthetic series with known answers, 4 decimals."""

from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from portfolio import market_data as md
from portfolio import metrics as mt
from portfolio import store
from portfolio.validation import validate_file
from tests.fakes import FakeProvider, business_series, calendar_series, cpi_csv, monthly_cpi
from tests.test_store import SAMPLES

END = date(2026, 12, 11)
START_10Y = date(2014, 1, 1)
CPI = monthly_cpi(date(2013, 1, 1), date(2026, 11, 1))  # latest CPI month is Nov 2026, +0.2% a month


def window_days(months: int, end: date = END) -> int:
    return (pd.Timestamp(end) - (pd.Timestamp(end) - pd.DateOffset(months=months))).days


def expected_total(rate: float, months: int) -> float:
    return (1 + rate) ** (window_days(months) / 365.25) - 1


def expected_annualized(rate: float, months: int) -> float:
    return (1 + expected_total(rate, months)) ** (12 / months) - 1


def compute(prices, asset_class="equity", cpi=CPI, spy=None, dia=None, **kw):
    return mt.compute_security_metrics("TEST", asset_class, prices, cpi, spy, dia, **kw)


# ---------------------------------------------------------------- returns


@pytest.mark.parametrize("key,months", [("6M", 6), ("1Y", 12), ("5Y", 60), ("10Y", 120)])
def test_total_return_matches_known_growth(key, months):
    m = compute(calendar_series(START_10Y, END, 0.10))
    assert m.windows[key].total_return.value == pytest.approx(expected_total(0.10, months), abs=1e-4)


@pytest.mark.parametrize("key,months", [("1Y", 12), ("5Y", 60), ("10Y", 120)])
def test_annualized_return_matches_known_growth(key, months):
    m = compute(calendar_series(START_10Y, END, 0.10))
    assert m.windows[key].annualized_return.value == pytest.approx(
        expected_annualized(0.10, months), abs=1e-4
    )
    assert m.windows[key].annualized_return.value == pytest.approx(0.10, abs=2e-4)


def test_six_month_window_shows_total_return_only():
    w = compute(calendar_series(START_10Y, END, 0.10)).windows["6M"]
    assert w.annualized_return.status == mt.NOT_APPLICABLE
    assert w.basis_return.value == w.total_return.value


def test_loss_is_negative():
    m = compute(calendar_series(START_10Y, END, -0.05))
    assert m.windows["1Y"].total_return.value == pytest.approx(expected_total(-0.05, 12), abs=1e-4)
    assert m.windows["1Y"].total_return.value < 0


def test_window_ends_at_latest_price_date_not_today():
    m = compute(calendar_series(START_10Y, date(2026, 6, 30), 0.10))
    assert m.windows["1Y"].end_date == date(2026, 6, 30)
    assert m.last_date == date(2026, 6, 30)


# ---------------------------------------------------------------- inflation and real return


def test_inflation_uses_latest_cpi_month_and_exact_window_length():
    w = compute(calendar_series(START_10Y, END, 0.10)).windows
    assert w["6M"].inflation_total.value == pytest.approx(1.002**6 - 1, abs=1e-4)
    assert w["1Y"].inflation_total.value == pytest.approx(1.002**12 - 1, abs=1e-4)
    assert w["10Y"].inflation_total.value == pytest.approx(1.002**120 - 1, abs=1e-4)
    for key in ("1Y", "5Y", "10Y"):  # a constant monthly rate annualizes to the same figure
        assert w[key].inflation_annualized.value == pytest.approx(1.002**12 - 1, abs=1e-4)
    assert w["6M"].inflation_annualized.status == mt.NOT_APPLICABLE


def test_real_return_is_return_minus_inflation_on_the_basis():
    w = compute(calendar_series(START_10Y, END, 0.10)).windows
    assert w["5Y"].real_return.value == pytest.approx(
        expected_annualized(0.10, 60) - (1.002**12 - 1), abs=1e-4
    )
    assert w["6M"].real_return.value == pytest.approx(
        expected_total(0.10, 6) - (1.002**6 - 1), abs=1e-4
    )


def test_missing_cpi_makes_inflation_and_real_return_unavailable_but_keeps_returns():
    w = compute(calendar_series(START_10Y, END, 0.10), cpi=pd.Series(dtype=float)).windows["1Y"]
    assert w.inflation.status == mt.UNAVAILABLE and w.real_return.status == mt.UNAVAILABLE
    assert w.total_return.ok


def test_cpi_that_does_not_reach_back_far_enough_is_unavailable_for_that_window_only():
    short_cpi = monthly_cpi(date(2024, 1, 1), date(2026, 11, 1))
    w = compute(calendar_series(START_10Y, END, 0.10), cpi=short_cpi).windows
    assert w["1Y"].inflation.ok
    assert w["5Y"].inflation.status == mt.UNAVAILABLE and w["5Y"].real_return.status == mt.UNAVAILABLE


# ---------------------------------------------------------------- benchmarks


def test_benchmark_differences_for_equity():
    security = calendar_series(START_10Y, END, 0.20)
    spy, dia = calendar_series(START_10Y, END, 0.10), calendar_series(START_10Y, END, 0.05)
    w = compute(security, spy=spy, dia=dia).windows
    assert w["5Y"].vs_sp500.value == pytest.approx(
        expected_annualized(0.20, 60) - expected_annualized(0.10, 60), abs=1e-4
    )
    assert w["5Y"].vs_djia.value == pytest.approx(
        expected_annualized(0.20, 60) - expected_annualized(0.05, 60), abs=1e-4
    )
    assert w["6M"].vs_sp500.value == pytest.approx(
        expected_total(0.20, 6) - expected_total(0.10, 6), abs=1e-4
    )


def test_bonds_and_cash_have_no_benchmark_comparison():
    prices = calendar_series(START_10Y, END, 0.03)
    spy = calendar_series(START_10Y, END, 0.10)
    bond = compute(prices, asset_class="bond", spy=spy, dia=spy).windows["1Y"]
    assert bond.vs_sp500.status == mt.NOT_APPLICABLE and bond.vs_djia.status == mt.NOT_APPLICABLE
    assert bond.total_return.ok and bond.real_return.ok  # still compared with inflation


def test_missing_stale_or_short_benchmark_is_data_unavailable():
    security = calendar_series(START_10Y, END, 0.20)
    assert compute(security).windows["1Y"].vs_sp500.status == mt.UNAVAILABLE  # no benchmark at all
    stale = calendar_series(START_10Y, date(2026, 11, 1), 0.10)  # ends 40 days before the security
    assert compute(security, spy=stale).windows["1Y"].vs_sp500.status == mt.UNAVAILABLE
    late = calendar_series(date(2026, 1, 1), END, 0.10)  # starts too late for 5 years
    w = compute(security, spy=late).windows
    assert w["5Y"].vs_sp500.status == mt.UNAVAILABLE and w["6M"].vs_sp500.ok


# ---------------------------------------------------------------- volatility and drawdown


def test_constant_growth_has_zero_volatility_and_no_drawdown():
    m = compute(calendar_series(START_10Y, END, 0.10))
    assert m.volatility_1y.value == pytest.approx(0, abs=1e-9)
    assert m.volatility_5y.value == pytest.approx(0, abs=1e-9)
    assert m.max_drawdown_5y.value == pytest.approx(0, abs=1e-12)


def test_volatility_of_alternating_returns_matches_hand_calculation():
    index = pd.bdate_range(START_10Y, END)
    factors = np.where(np.arange(len(index)) % 2 == 0, 1.01, 0.99)
    factors[0] = 1.0
    prices = pd.Series(100 * np.cumprod(factors), index=index)
    m = compute(prices)
    for months, attribute in ((12, "volatility_1y"), (60, "volatility_5y")):
        start = pd.Timestamp(END) - pd.DateOffset(months=months)
        window = prices[prices.index >= prices[prices.index <= start].index[-1]]
        returns = window.pct_change().dropna().to_numpy()
        n, mean = len(returns), returns.mean()
        # Returns are +1% or -1%, so the sum of squares is exactly n * 0.0001.
        variance = (n * 1e-4 - n * mean**2) / (n - 1)
        assert getattr(m, attribute).value == pytest.approx(np.sqrt(variance * 252), abs=1e-4)
        assert getattr(m, attribute).value == pytest.approx(0.01 * np.sqrt(252), abs=2e-3)


def test_max_drawdown_of_a_known_path():
    flat = business_series(date(2019, 1, 1), date(2026, 11, 30), 100.0, 0.0)
    path = pd.Series(
        [100, 200, 100, 300, 240],
        index=pd.bdate_range(end=END, periods=5), dtype=float,
    )
    prices = pd.concat([flat[flat.index < path.index[0]], path])
    assert compute(prices).max_drawdown_5y.value == pytest.approx(-0.5, abs=1e-4)


def test_drawdown_is_peak_to_later_low_not_overall_range():
    flat = business_series(date(2019, 1, 1), date(2026, 11, 30), 100.0, 0.0)
    path = pd.Series([100, 50, 150, 135], index=pd.bdate_range(end=END, periods=4), dtype=float)
    prices = pd.concat([flat[flat.index < path.index[0]], path])
    # The low of 50 came before the peak of 150, so the largest drop from a peak is 100 -> 50.
    assert compute(prices).max_drawdown_5y.value == pytest.approx(-0.5, abs=1e-4)
    path2 = pd.Series([100, 150, 135], index=pd.bdate_range(end=END, periods=3), dtype=float)
    prices2 = pd.concat([flat[flat.index < path2.index[0]], path2])
    assert compute(prices2).max_drawdown_5y.value == pytest.approx(-0.1, abs=1e-4)


# ---------------------------------------------------------------- short history and missing data


def test_short_history_reports_insufficient_history_with_first_date():
    first = date(2026, 4, 1)  # about 8 months of data
    m = compute(calendar_series(first, END, 0.10))
    assert m.windows["6M"].total_return.ok
    for key in ("1Y", "5Y", "10Y"):
        w = m.windows[key]
        assert w.total_return.status == mt.INSUFFICIENT and w.basis_return.status == mt.INSUFFICIENT
        assert w.total_return.label == "Insufficient history (since 2026-04-01)"
        assert w.annualized_return.status == mt.INSUFFICIENT
        assert w.vs_sp500.status == mt.INSUFFICIENT and w.real_return.status == mt.INSUFFICIENT
    assert m.volatility_1y.label == "Insufficient history (since 2026-04-01)"
    assert m.volatility_5y.status == mt.INSUFFICIENT and m.max_drawdown_5y.status == mt.INSUFFICIENT


def test_intermediate_history_has_some_windows():
    m = compute(calendar_series(date(2021, 1, 1), END, 0.10))  # about 6 years
    assert m.windows["5Y"].total_return.ok and m.windows["10Y"].total_return.status == mt.INSUFFICIENT
    assert m.windows["10Y"].total_return.label == "Insufficient history (since 2021-01-01)"


def test_bond_with_short_history_has_no_benchmark_text():
    m = compute(calendar_series(date(2026, 4, 1), END, 0.03), asset_class="bond")
    assert m.windows["5Y"].vs_sp500.status == mt.NOT_APPLICABLE


def test_start_tolerance_covers_weekends_but_not_gaps():
    nominal_start = pd.Timestamp(END) - pd.DateOffset(months=12)
    ok = calendar_series((nominal_start + pd.Timedelta(days=3)).date(), END, 0.10)
    assert compute(ok).windows["1Y"].total_return.ok
    late = calendar_series((nominal_start + pd.Timedelta(days=6)).date(), END, 0.10)
    assert compute(late).windows["1Y"].total_return.status == mt.INSUFFICIENT


def test_no_prices_means_no_market_data():
    for prices in (None, pd.Series(dtype=float)):
        m = compute(prices)
        assert m.status == "no_data"
        assert m.windows["1Y"].total_return.label == "No market data"
        assert m.volatility_1y.label == "No market data"


def test_cash_has_no_metrics():
    m = compute(calendar_series(START_10Y, END, 0.0), asset_class="cash")
    assert m.status == "cash" and m.windows["1Y"].total_return.status == mt.NOT_APPLICABLE


def test_nan_prices_are_ignored():
    prices = calendar_series(START_10Y, END, 0.10)
    prices.iloc[100:110] = np.nan
    assert compute(prices).windows["10Y"].total_return.ok


# ---------------------------------------------------------------- growth of $10,000


def test_growth_of_10000_starts_at_10000_and_ends_at_the_total_return():
    prices = calendar_series(START_10Y, END, 0.10)
    growth = mt.growth_of_10000(prices, 12)
    assert growth.iloc[0] == pytest.approx(10_000)
    assert growth.iloc[-1] == pytest.approx(10_000 * (1 + expected_total(0.10, 12)), abs=1e-2)
    assert growth.index[-1].date() == END


def test_growth_of_10000_is_none_without_enough_history():
    assert mt.growth_of_10000(calendar_series(date(2026, 4, 1), END, 0.1), 12) is None
    assert mt.growth_of_10000(None, 12) is None


def test_cpi_growth_matches_inflation_metric():
    growth = mt.cpi_growth_of_10000(CPI, 12)
    assert growth.iloc[0] == pytest.approx(10_000)
    assert growth.iloc[-1] == pytest.approx(10_000 * 1.002**12, abs=1e-6)
    assert growth.index[-1] == pd.Timestamp("2026-11-01") and len(growth) == 13
    assert mt.cpi_growth_of_10000(pd.Series(dtype=float), 12) is None


# ---------------------------------------------------------------- loading from the database


def test_load_security_metrics_from_the_cache():
    conn = store.connect()
    store.import_snapshot(
        conn, validate_file((SAMPLES / "sample_positions_v1.csv").read_text()),
        uploaded_at=datetime(2026, 12, 11),
    )
    symbols = ["FSKAX", "FTIHX", "VTI", "VXUS", "FFFEX", "FXNAX", "AAPL", "MSFT", "VOO", "SPY", "DIA"]
    prices = {s: calendar_series(START_10Y, END, 0.08) for s in symbols}
    prices["RIVN"] = calendar_series(date(2021, 11, 10), END, -0.1)
    provider = FakeProvider(prices, categories={"FXNAX": "Intermediate Core Bond"})
    md.refresh_all(conn, provider, lambda: cpi_csv(2013, 168), today=END, now=datetime(2026, 12, 11, 9))

    loaded = mt.load_security_metrics(conn, today=END)
    assert loaded["SPAXX"].status == "cash"
    assert loaded["FXNAX"].asset_class == "bond"
    assert loaded["FXNAX"].windows["5Y"].vs_sp500.status == mt.NOT_APPLICABLE
    assert loaded["VTI"].windows["5Y"].vs_sp500.ok and loaded["VTI"].stale is False
    assert loaded["RIVN"].windows["10Y"].total_return.label == "Insufficient history (since 2021-11-10)"
    assert loaded["RIVN"].windows["1Y"].total_return.ok
    conn.close()


def test_stale_flag_when_cache_is_old():
    conn = store.connect()
    conn.execute("INSERT INTO securities (symbol, description, asset_class) VALUES ('VTI', 'x', 'equity')")
    conn.commit()
    md.refresh_symbol(conn, FakeProvider({"VTI": calendar_series(START_10Y, date(2026, 12, 1), 0.1)}),
                      "VTI", today=date(2026, 12, 1), now=datetime(2026, 12, 1, 9))
    assert mt.load_security_metrics(conn, today=END)["VTI"].stale is True
    assert mt.load_security_metrics(conn, today=date(2026, 12, 2))["VTI"].stale is False
    conn.close()

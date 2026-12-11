"""Metrics (SPEC section 9). Everything here is computed in Python from cached prices and CPI.

Window and basis rules (agreed in the Milestone 5 plan):
- Each security's windows end at its own latest price date. SPY and DIA are evaluated as of
  the same start and end dates.
- The window start price is the last price on or before the start date. A first price up to
  START_TOLERANCE_DAYS after the start date still counts as covered (weekends, holidays).
- Inflation windows end at the latest available CPI month and start exactly N months earlier.
- Windows of one year or more compare on annualized figures; the 6-month window compares on
  total figures. That is the "basis" used for real return and for the benchmark comparisons.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime

import numpy as np
import pandas as pd

from portfolio import inflation, market_data

TRADING_DAYS_PER_YEAR = 252
START_TOLERANCE_DAYS = 4  # a window counts as covered if data starts this soon after its start
BENCHMARK_STALE_DAYS = 7  # a benchmark this far behind the security cannot be compared fairly


# ---------------------------------------------------------------- position-level metrics


@dataclass(frozen=True)
class UnrealizedGain:
    """Gain since purchase. The purchase date is not in the export, so it is never annualized."""

    dollars: float
    percent: float | None  # None when the cost basis is zero


def unrealized_gain(current_value: float | None, cost_basis_total: float | None) -> UnrealizedGain | None:
    """Current value minus cost basis. None when either value is missing ("Not available")."""
    if current_value is None or cost_basis_total is None:
        return None
    if pd.isna(current_value) or pd.isna(cost_basis_total):
        return None
    dollars = current_value - cost_basis_total
    percent = None if cost_basis_total == 0 else dollars / cost_basis_total * 100
    return UnrealizedGain(dollars=dollars, percent=percent)


@dataclass(frozen=True)
class Totals:
    """Totals over open positions.

    Cost basis and gain cover only non-cash positions that have a cost basis;
    positions_missing_cost_basis counts the ones left out, so totals are never silently partial.
    """

    total_value: float  # everything, including cash
    cash: float
    cost_basis: float
    unrealized_gain: float
    unrealized_gain_percent: float | None
    positions_missing_cost_basis: int
    open_positions: int


def position_totals(positions: pd.DataFrame) -> Totals:
    """Totals for the open rows of a current_positions() frame."""
    open_rows = positions[positions["status"] == "open"]
    is_cash = open_rows["asset_class"] == "cash"
    invested = open_rows[~is_cash]
    with_basis = invested[invested["cost_basis_total"].notna()]

    cost_basis = float(with_basis["cost_basis_total"].sum())
    value_with_basis = float(with_basis["current_value"].sum())
    gain = value_with_basis - cost_basis
    return Totals(
        total_value=float(open_rows["current_value"].sum()),
        cash=float(open_rows.loc[is_cash, "current_value"].sum()),
        cost_basis=cost_basis,
        unrealized_gain=gain,
        unrealized_gain_percent=None if cost_basis == 0 else gain / cost_basis * 100,
        positions_missing_cost_basis=len(invested) - len(with_basis),
        open_positions=len(open_rows),
    )


# ---------------------------------------------------------------- metric values


OK = "ok"
INSUFFICIENT = "insufficient"
UNAVAILABLE = "unavailable"
NO_DATA = "no_data"
NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True)
class MetricValue:
    """A number, or the reason there is no number."""

    value: float | None = None
    status: str = OK
    since: date | None = None  # first price date, for INSUFFICIENT

    @property
    def ok(self) -> bool:
        return self.status == OK and self.value is not None

    @property
    def label(self) -> str:
        """The text shown in place of a number."""
        if self.status == INSUFFICIENT:
            return f"Insufficient history (since {self.since.isoformat()})" if self.since else "Insufficient history"
        return {
            UNAVAILABLE: "Data unavailable",
            NO_DATA: "No market data",
            NOT_APPLICABLE: "Not applicable",
        }.get(self.status, "" if self.value is None else f"{self.value}")


def insufficient(since: date | None) -> MetricValue:
    return MetricValue(None, INSUFFICIENT, since)


DATA_UNAVAILABLE = MetricValue(None, UNAVAILABLE)
NO_MARKET_DATA = MetricValue(None, NO_DATA)
NOT_APPLICABLE_VALUE = MetricValue(None, NOT_APPLICABLE)


@dataclass(frozen=True)
class Window:
    key: str
    label: str
    months: int

    @property
    def years(self) -> float | None:
        """Years used to annualize. None for the 6-month window, which shows total return only."""
        return self.months / 12 if self.months >= 12 else None


WINDOWS = (
    Window("6M", "6 months", 6),
    Window("1Y", "1 year", 12),
    Window("5Y", "5 years", 60),
    Window("10Y", "10 years", 120),
)
WINDOW_BY_KEY = {w.key: w for w in WINDOWS}


@dataclass
class WindowMetrics:
    window: Window
    start_date: date | None = None
    end_date: date | None = None
    total_return: MetricValue = NOT_APPLICABLE_VALUE
    annualized_return: MetricValue = NOT_APPLICABLE_VALUE
    inflation_total: MetricValue = NOT_APPLICABLE_VALUE
    inflation_annualized: MetricValue = NOT_APPLICABLE_VALUE
    # Headline figures: annualized for 1 year and longer, total for 6 months.
    basis_return: MetricValue = NOT_APPLICABLE_VALUE
    inflation: MetricValue = NOT_APPLICABLE_VALUE
    real_return: MetricValue = NOT_APPLICABLE_VALUE
    vs_sp500: MetricValue = NOT_APPLICABLE_VALUE
    vs_djia: MetricValue = NOT_APPLICABLE_VALUE


@dataclass
class SecurityMetrics:
    symbol: str
    asset_class: str
    status: str = "ok"  # "ok", "cash" or "no_data"
    first_date: date | None = None
    last_date: date | None = None
    windows: dict[str, WindowMetrics] = field(default_factory=dict)
    volatility_1y: MetricValue = NOT_APPLICABLE_VALUE
    volatility_5y: MetricValue = NOT_APPLICABLE_VALUE
    max_drawdown_5y: MetricValue = NOT_APPLICABLE_VALUE
    stale: bool = False  # cached prices are more than one trading day old
    last_updated: datetime | None = None


# ---------------------------------------------------------------- price helpers


def _clean(prices: pd.Series | None) -> pd.Series:
    if prices is None or len(prices) == 0:
        return pd.Series(dtype=float)
    series = prices.dropna().astype(float).sort_index()
    return series[~series.index.duplicated(keep="last")]


def _start_position(prices: pd.Series, start: pd.Timestamp) -> int | None:
    """Position of the price that opens a window, or None if the history does not reach back."""
    position = int(prices.index.searchsorted(start, side="right")) - 1
    if position >= 0:
        return position
    if (prices.index[0] - start).days <= START_TOLERANCE_DAYS:
        return 0
    return None


def _window_start(end: pd.Timestamp, months: int) -> pd.Timestamp:
    return end - pd.DateOffset(months=months)


def _annualize(total: float, years: float) -> float:
    return (1 + total) ** (1 / years) - 1


def _benchmark_return(
    benchmark: pd.Series, start: pd.Timestamp, end: pd.Timestamp, years: float | None
) -> MetricValue:
    """Benchmark return as of the same start and end dates, on the window's basis."""
    benchmark = _clean(benchmark)
    if benchmark.empty:
        return DATA_UNAVAILABLE
    if (end - benchmark.index[-1]).days > BENCHMARK_STALE_DAYS:
        return DATA_UNAVAILABLE
    start_pos = _start_position(benchmark, start)
    if start_pos is None:
        return DATA_UNAVAILABLE
    end_pos = int(benchmark.index.searchsorted(end, side="right")) - 1
    if end_pos < start_pos:
        return DATA_UNAVAILABLE
    total = benchmark.iloc[end_pos] / benchmark.iloc[start_pos] - 1
    return MetricValue(_annualize(total, years) if years else total)


def _inflation(cpi: pd.Series, window: Window) -> tuple[MetricValue, MetricValue]:
    """(total, annualized) inflation. The window ends at the latest CPI month."""
    if cpi is None or cpi.empty:
        return DATA_UNAVAILABLE, DATA_UNAVAILABLE
    end_month = cpi.index[-1]
    start_month = end_month - pd.DateOffset(months=window.months)
    if start_month not in cpi.index:
        return DATA_UNAVAILABLE, DATA_UNAVAILABLE
    total = float(cpi[end_month] / cpi[start_month] - 1)
    annualized = (
        MetricValue(_annualize(total, window.years)) if window.years else NOT_APPLICABLE_VALUE
    )
    return MetricValue(total), annualized


def _window_metrics(
    window: Window,
    prices: pd.Series,
    asset_class: str,
    cpi: pd.Series,
    spy: pd.Series,
    dia: pd.Series,
) -> WindowMetrics:
    end = prices.index[-1]
    start = _window_start(end, window.months)
    result = WindowMetrics(window=window, end_date=end.date())
    result.inflation_total, result.inflation_annualized = _inflation(cpi, window)
    result.inflation = result.inflation_annualized if window.years else result.inflation_total

    position = _start_position(prices, start)
    if position is None:
        short = insufficient(prices.index[0].date())
        result.total_return = result.basis_return = result.real_return = short
        result.annualized_return = short if window.years else NOT_APPLICABLE_VALUE
        is_equity = asset_class == "equity"
        result.vs_sp500 = result.vs_djia = short if is_equity else NOT_APPLICABLE_VALUE
        return result

    start_ts = prices.index[position]
    result.start_date = start_ts.date()
    total = float(prices.iloc[-1] / prices.iloc[position] - 1)
    result.total_return = MetricValue(total)
    if window.years:
        result.annualized_return = MetricValue(_annualize(total, window.years))
    result.basis_return = result.annualized_return if window.years else result.total_return

    if result.inflation.ok:
        result.real_return = MetricValue(result.basis_return.value - result.inflation.value)
    else:
        result.real_return = DATA_UNAVAILABLE

    if asset_class == "equity":
        for attribute, benchmark in (("vs_sp500", spy), ("vs_djia", dia)):
            bench = _benchmark_return(benchmark, start_ts, end, window.years)
            value = (
                MetricValue(result.basis_return.value - bench.value) if bench.ok else bench
            )
            setattr(result, attribute, value)
    return result


def _windowed(prices: pd.Series, months: int) -> pd.Series | None:
    """Prices from the window's opening price to the end, or None if history is too short."""
    start = _window_start(prices.index[-1], months)
    position = _start_position(prices, start)
    return None if position is None else prices.iloc[position:]


def _volatility(prices: pd.Series, months: int) -> MetricValue:
    """Annualized standard deviation of daily returns."""
    window = _windowed(prices, months)
    if window is None:
        return insufficient(prices.index[0].date())
    returns = window.pct_change().dropna()
    if len(returns) < 2:
        return DATA_UNAVAILABLE
    return MetricValue(float(returns.std(ddof=1) * np.sqrt(TRADING_DAYS_PER_YEAR)))


def _max_drawdown(prices: pd.Series, months: int) -> MetricValue:
    """Largest peak-to-later-low drop in the window, as a negative fraction."""
    window = _windowed(prices, months)
    if window is None:
        return insufficient(prices.index[0].date())
    drawdown = window / window.cummax() - 1
    return MetricValue(float(drawdown.min()))


def compute_security_metrics(
    symbol: str,
    asset_class: str,
    prices: pd.Series | None,
    cpi: pd.Series | None,
    spy: pd.Series | None = None,
    dia: pd.Series | None = None,
    *,
    stale: bool = False,
    last_updated: datetime | None = None,
) -> SecurityMetrics:
    """All SPEC section 9 metrics for one security. Pure: no database, no network."""
    metrics = SecurityMetrics(symbol, asset_class, stale=stale, last_updated=last_updated)
    cpi = cpi if cpi is not None else pd.Series(dtype=float)

    if asset_class == "cash":
        metrics.status = "cash"
        _fill(metrics, NOT_APPLICABLE_VALUE)
        return metrics
    prices = _clean(prices)
    if prices.empty:
        metrics.status = "no_data"
        _fill(metrics, NO_MARKET_DATA)
        return metrics

    metrics.first_date, metrics.last_date = prices.index[0].date(), prices.index[-1].date()
    for window in WINDOWS:
        metrics.windows[window.key] = _window_metrics(
            window, prices, asset_class, cpi, spy if spy is not None else pd.Series(dtype=float),
            dia if dia is not None else pd.Series(dtype=float),
        )
    metrics.volatility_1y = _volatility(prices, 12)
    metrics.volatility_5y = _volatility(prices, 60)
    metrics.max_drawdown_5y = _max_drawdown(prices, 60)
    return metrics


def _fill(metrics: SecurityMetrics, value: MetricValue) -> None:
    for window in WINDOWS:
        metrics.windows[window.key] = WindowMetrics(
            window=window, total_return=value, annualized_return=value, inflation_total=value,
            inflation_annualized=value, basis_return=value, inflation=value, real_return=value,
            vs_sp500=value, vs_djia=value,
        )
    metrics.volatility_1y = metrics.volatility_5y = metrics.max_drawdown_5y = value


# ---------------------------------------------------------------- loading from the cache


def load_security_metrics(
    conn: sqlite3.Connection, today: date | None = None
) -> dict[str, SecurityMetrics]:
    """Metrics for every security in the database, computed from cached prices and CPI."""
    today = today or date.today()
    cpi = inflation.cpi_series(conn)
    spy = market_data.price_series(conn, "SPY")
    dia = market_data.price_series(conn, "DIA")
    result = {}
    for row in conn.execute("SELECT symbol, asset_class FROM securities ORDER BY symbol").fetchall():
        symbol = row["symbol"]
        newest = market_data.newest_price_date(conn, symbol)
        result[symbol] = compute_security_metrics(
            symbol,
            row["asset_class"],
            market_data.price_series(conn, symbol),
            cpi,
            spy,
            dia,
            stale=newest is not None and market_data.needs_refresh(newest, today),
            last_updated=market_data.last_updated(conn, symbol),
        )
    return result


# ---------------------------------------------------------------- growth of $10,000 (History chart)

START_AMOUNT = 10_000.0


def growth_of_10000(prices: pd.Series | None, months: int) -> pd.Series | None:
    """Value of $10,000 invested at the window start, or None if history is too short."""
    prices = _clean(prices)
    if prices.empty:
        return None
    window = _windowed(prices, months)
    if window is None:
        return None
    return window / window.iloc[0] * START_AMOUNT


def cpi_growth_of_10000(cpi: pd.Series | None, months: int) -> pd.Series | None:
    """What $10,000 grows to with CPI, over the same window the inflation metric uses."""
    if cpi is None or cpi.empty:
        return None
    end_month = cpi.index[-1]
    start_month = end_month - pd.DateOffset(months=months)
    if start_month not in cpi.index:
        return None
    window = cpi[(cpi.index >= start_month) & (cpi.index <= end_month)]
    return window / window.iloc[0] * START_AMOUNT

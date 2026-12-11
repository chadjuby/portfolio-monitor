"""Price provider interface, yfinance implementation, and the SQLite price cache (SPEC section 8)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Protocol

import numpy as np
import pandas as pd

LOOKBACK_DAYS = 365 * 10 + 31  # 10 years plus one month
BENCHMARKS = {"SPY": "S&P 500", "DIA": "Dow Jones Industrial Average"}


class MarketDataError(Exception):
    """A market data request failed (network, rate limit, unexpected response)."""


class PriceProvider(Protocol):
    """What the rest of the app needs from a market data source.

    Metrics code never talks to yfinance directly, so the source can be replaced later.
    """

    def fetch_prices(self, symbol: str, start: date) -> pd.Series:
        """Daily adjusted close (dividends and splits included), indexed by date.

        Returns an empty Series when the symbol has no data.
        Raises MarketDataError when the request itself fails.
        """

    def fund_category(self, symbol: str) -> str | None:
        """The fund category (for example 'Intermediate Core Bond'), or None if there is none.

        Raises MarketDataError when the request itself fails.
        """


class YFinanceProvider:
    def fetch_prices(self, symbol: str, start: date) -> pd.Series:
        import yfinance as yf

        try:
            frame = yf.Ticker(symbol).history(
                start=start.isoformat(), auto_adjust=True, actions=False
            )
        except Exception as exc:  # yfinance raises many unrelated exception types
            raise MarketDataError(f"Could not fetch prices for {symbol}: {exc}") from exc
        if frame is None or frame.empty or "Close" not in frame:
            return pd.Series(dtype=float)
        series = frame["Close"].dropna()
        index = pd.DatetimeIndex(series.index)
        if index.tz is not None:
            index = index.tz_localize(None)
        series.index = index.normalize()
        return series.astype(float)

    def fund_category(self, symbol: str) -> str | None:
        import yfinance as yf

        try:
            ticker = yf.Ticker(symbol)
            info = ticker.info or {}
            category = info.get("category")
            # Yahoo often leaves info["category"] empty for funds; funds_data has it.
            if not category and info.get("quoteType") in ("MUTUALFUND", "ETF"):
                category = (ticker.funds_data.fund_overview or {}).get("categoryName")
        except Exception as exc:
            raise MarketDataError(f"Could not fetch the fund category for {symbol}: {exc}") from exc
        return str(category) if category else None


def get_provider() -> PriceProvider:
    """The provider the app uses. Tests replace this so nothing reaches a live service."""
    return YFinanceProvider()


# ---------------------------------------------------------------- freshness rule


def trading_days_old(newest: date, today: date) -> int:
    """Weekdays after `newest` up to and including `today`.

    Weekends are skipped. Market holidays are not known, so a holiday counts as a trading day.
    """
    if newest >= today:
        return 0
    return int(np.busday_count(newest + timedelta(days=1), today + timedelta(days=1)))


def needs_refresh(newest: date | None, today: date) -> bool:
    """Refetch only when the newest stored price is more than one trading day old."""
    return newest is None or trading_days_old(newest, today) > 1


# ---------------------------------------------------------------- cache access


def newest_price_date(conn: sqlite3.Connection, symbol: str) -> date | None:
    value = conn.execute(
        "SELECT MAX(date) FROM price_history WHERE symbol = ?", (symbol,)
    ).fetchone()[0]
    return date.fromisoformat(value) if value else None


def last_updated(conn: sqlite3.Connection, symbol: str) -> datetime | None:
    value = conn.execute(
        "SELECT MAX(fetched_at) FROM price_history WHERE symbol = ?", (symbol,)
    ).fetchone()[0]
    return datetime.fromisoformat(value) if value else None


def cached_symbols(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT DISTINCT symbol FROM price_history")}


def price_series(conn: sqlite3.Connection, symbol: str) -> pd.Series:
    """Cached adjusted closes for one symbol, indexed by date."""
    rows = conn.execute(
        "SELECT date, adjusted_close FROM price_history WHERE symbol = ? ORDER BY date", (symbol,)
    ).fetchall()
    series = pd.Series(
        [r[1] for r in rows], index=pd.to_datetime([r[0] for r in rows]), dtype=float, name=symbol
    )
    series.index.name = "date"
    return series


# ---------------------------------------------------------------- refresh


@dataclass
class SymbolRefresh:
    symbol: str
    status: str  # "fetched", "fresh" (cache still current), "no_data", "failed"
    newest_price_date: date | None = None
    last_updated: datetime | None = None
    error: str | None = None

    @property
    def available(self) -> bool:
        """True when cached prices exist, even if the latest fetch failed."""
        return self.newest_price_date is not None


def _clean(series: pd.Series) -> pd.Series:
    series = series.dropna().astype(float)
    series = series[~series.index.duplicated(keep="last")].sort_index()
    return series


def refresh_symbol(
    conn: sqlite3.Connection,
    provider: PriceProvider,
    symbol: str,
    *,
    today: date | None = None,
    now: datetime | None = None,
    force: bool = False,
) -> SymbolRefresh:
    """Refresh one symbol's cached prices if they are stale.

    A refetch replaces the symbol's whole history, because adjusted closes change
    retroactively when a dividend or split happens.
    """
    now = now or datetime.now()
    today = today or now.date()
    newest = newest_price_date(conn, symbol)

    if not force and not needs_refresh(newest, today):
        return SymbolRefresh(symbol, "fresh", newest, last_updated(conn, symbol))

    try:
        series = _clean(provider.fetch_prices(symbol, today - timedelta(days=LOOKBACK_DAYS)))
    except MarketDataError as exc:
        return SymbolRefresh(symbol, "failed", newest, last_updated(conn, symbol), str(exc))

    if series.empty:
        # Keep any cached data; an empty reply is not a reason to throw away history.
        return SymbolRefresh(symbol, "no_data", newest, last_updated(conn, symbol))

    fetched_at = now.isoformat(timespec="seconds")
    with conn:
        conn.execute("DELETE FROM price_history WHERE symbol = ?", (symbol,))
        conn.executemany(
            "INSERT INTO price_history (symbol, date, adjusted_close, fetched_at)"
            " VALUES (?, ?, ?, ?)",
            [(symbol, d.date().isoformat(), float(v), fetched_at) for d, v in series.items()],
        )
        conn.execute(
            "UPDATE securities SET first_trade_date = ? WHERE symbol = ?",
            (series.index[0].date().isoformat(), symbol),
        )
    return SymbolRefresh(symbol, "fetched", series.index[-1].date(), now)


def refresh_prices(
    conn: sqlite3.Connection,
    provider: PriceProvider,
    symbols: list[str],
    *,
    today: date | None = None,
    now: datetime | None = None,
    force: bool = False,
) -> list[SymbolRefresh]:
    """Refresh the given symbols plus the SPY and DIA benchmarks."""
    wanted = list(dict.fromkeys([*symbols, *BENCHMARKS]))
    return [
        refresh_symbol(conn, provider, s, today=today, now=now, force=force) for s in wanted
    ]


def tracked_symbols(conn: sqlite3.Connection) -> list[str]:
    """Every non-cash security, open or closed."""
    return [
        r[0]
        for r in conn.execute(
            "SELECT symbol FROM securities WHERE asset_class != 'cash' ORDER BY symbol"
        )
    ]


@dataclass
class RefreshReport:
    prices: list[SymbolRefresh] = field(default_factory=list)
    cpi: object | None = None  # inflation.CpiRefresh
    classes: object | None = None  # classification.ClassificationResult

    @property
    def problems(self) -> list[str]:
        """Readable messages for everything that failed."""
        messages = [f"{p.symbol}: {p.error}" for p in self.prices if p.status == "failed"]
        if self.cpi is not None and self.cpi.status == "failed":
            messages.append(f"Inflation (CPI): {self.cpi.error}")
        if self.classes is not None:
            messages.extend(f"{s}: {e}" for s, e in self.classes.failed.items())
        return messages


def refresh_all(
    conn: sqlite3.Connection,
    provider: PriceProvider,
    cpi_fetcher: Callable[[], str] | None = None,
    *,
    today: date | None = None,
    now: datetime | None = None,
    force: bool = False,
) -> RefreshReport:
    """Refresh prices, CPI and asset classes. Failures are reported, never raised."""
    # Imported here because both modules use MarketDataError from this one.
    from portfolio import classification, inflation

    report = RefreshReport()
    report.prices = refresh_prices(
        conn, provider, tracked_symbols(conn), today=today, now=now, force=force
    )
    report.cpi = inflation.refresh_cpi(conn, cpi_fetcher, now=now, force=force)
    report.classes = classification.refresh_asset_classes(conn, provider)
    return report


# ---------------------------------------------------------------- symbol check for validation


class SymbolLookup:
    """Answers "does this symbol have market data?" for the validation step.

    Results are remembered, so re-running validation does not repeat network calls.
    A request that fails is treated as "not found" and recorded in `errors`, so the
    page can say the check could not be completed instead of blocking the upload.
    """

    def __init__(self, provider: PriceProvider, known: set[str] | None = None):
        self.provider = provider
        self.known: set[str] = known or set()  # symbols already in the price cache
        self.errors: dict[str, str] = {}
        self._results: dict[str, bool] = {}

    def __call__(self, symbol: str) -> bool:
        if symbol in self.known:
            return True
        if symbol in self._results:
            return self._results[symbol]
        try:
            series = self.provider.fetch_prices(symbol, date.today() - timedelta(days=10))
            found = not series.dropna().empty
        except MarketDataError as exc:
            self.errors[symbol] = str(exc)
            found = False
        self._results[symbol] = found
        return found

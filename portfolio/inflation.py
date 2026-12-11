"""CPI download and cache (SPEC section 8). Source: FRED series CPIAUCSL, no API key."""

from __future__ import annotations

import io
import sqlite3
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import certifi
import pandas as pd

FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIAUCSL"
SERIES_ID = "CPIAUCSL"
REFRESH_AFTER = timedelta(days=7)  # CPI is monthly; a weekly check picks up each release


class InflationDataError(Exception):
    """The CPI download or its content was unusable."""


def fetch_fred_csv(url: str = FRED_URL, timeout: float = 20) -> str:
    """Download the CPI CSV. Raises InflationDataError on any failure."""
    # Keep urllib's default User-Agent: FRED stalls on unfamiliar custom ones.
    request = urllib.request.Request(url)
    # Use certifi's CA bundle: Python installs managed by uv may not find the system one.
    context = ssl.create_default_context(cafile=certifi.where())
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            return response.read().decode("utf-8")
    except (urllib.error.URLError, TimeoutError, UnicodeDecodeError, OSError) as exc:
        raise InflationDataError(f"Could not download CPI data from FRED: {exc}") from exc


def get_fetcher() -> Callable[[], str]:
    """The CPI download function. Tests replace this so nothing reaches FRED."""
    return fetch_fred_csv


def parse_cpi_csv(text: str) -> pd.Series:
    """Parse the FRED CSV into a monthly series indexed by the first day of each month."""
    try:
        frame = pd.read_csv(io.StringIO(text))
    except Exception as exc:
        raise InflationDataError(f"The CPI file is not a readable CSV: {exc}") from exc
    if frame.shape[1] < 2 or SERIES_ID not in frame.columns:
        raise InflationDataError(f"The CPI file has no {SERIES_ID} column.")
    dates = pd.to_datetime(frame.iloc[:, 0], errors="coerce")
    values = pd.to_numeric(frame[SERIES_ID], errors="coerce")  # FRED marks gaps with "."
    series = pd.Series(values.to_numpy(), index=dates).dropna()
    series = series[series.index.notna()]
    if series.empty:
        raise InflationDataError("The CPI file contains no data.")
    series.index = series.index.to_period("M").to_timestamp()
    series.index.name = "month"
    return series.sort_index()


@dataclass
class CpiRefresh:
    status: str  # "fetched", "fresh", or "failed"
    latest_month: date | None = None
    last_updated: datetime | None = None
    error: str | None = None


def last_updated(conn: sqlite3.Connection) -> datetime | None:
    value = conn.execute("SELECT MAX(fetched_at) FROM cpi").fetchone()[0]
    return datetime.fromisoformat(value) if value else None


def latest_month(conn: sqlite3.Connection) -> date | None:
    """The newest CPI month available. Inflation windows end here."""
    value = conn.execute("SELECT MAX(month) FROM cpi").fetchone()[0]
    return date.fromisoformat(value) if value else None


def cpi_series(conn: sqlite3.Connection) -> pd.Series:
    rows = conn.execute("SELECT month, value FROM cpi ORDER BY month").fetchall()
    series = pd.Series(
        [r[1] for r in rows], index=pd.to_datetime([r[0] for r in rows]), dtype=float, name="CPI"
    )
    series.index.name = "month"
    return series


def refresh_cpi(
    conn: sqlite3.Connection,
    fetcher: Callable[[], str] | None = None,
    *,
    now: datetime | None = None,
    force: bool = False,
) -> CpiRefresh:
    """Download CPI if the cache is missing or older than a week. Failures keep the cache."""
    now = now or datetime.now()
    fetcher = fetcher or get_fetcher()
    updated = last_updated(conn)
    if not force and updated is not None and now - updated < REFRESH_AFTER:
        return CpiRefresh("fresh", latest_month(conn), updated)

    try:
        series = parse_cpi_csv(fetcher())
    except InflationDataError as exc:
        return CpiRefresh("failed", latest_month(conn), updated, str(exc))

    fetched_at = now.isoformat(timespec="seconds")
    with conn:
        conn.execute("DELETE FROM cpi")
        conn.executemany(
            "INSERT INTO cpi (month, value, fetched_at) VALUES (?, ?, ?)",
            [(m.date().isoformat(), float(v), fetched_at) for m, v in series.items()],
        )
    return CpiRefresh("fetched", series.index[-1].date(), now)

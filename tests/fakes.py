"""Fake market data and CPI sources. Tests never touch yfinance or FRED."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from portfolio.market_data import MarketDataError


def business_series(start: date, end: date, start_price: float = 100.0, daily_growth: float = 0.0) -> pd.Series:
    """A synthetic adjusted-close series on weekdays with a constant daily growth rate."""
    index = pd.bdate_range(start, end)
    values = start_price * (1 + daily_growth) ** pd.Series(range(len(index)), dtype=float).to_numpy()
    return pd.Series(values, index=index, dtype=float)


class FakeProvider:
    """prices: symbol -> Series. categories: symbol -> fund category.
    fail: symbols whose requests raise MarketDataError. Records every call."""

    def __init__(self, prices=None, categories=None, fail=(), fail_all=False):
        self.prices = prices or {}
        self.categories = categories or {}
        self.fail = set(fail)
        self.fail_all = fail_all
        self.price_calls: list[str] = []
        self.category_calls: list[str] = []

    def fetch_prices(self, symbol, start):
        self.price_calls.append(symbol)
        if self.fail_all or symbol in self.fail:
            raise MarketDataError(f"Could not fetch prices for {symbol}: network down")
        series = self.prices.get(symbol)
        if series is None:
            return pd.Series(dtype=float)
        return series[series.index >= pd.Timestamp(start)]

    def fund_category(self, symbol):
        self.category_calls.append(symbol)
        if self.fail_all or symbol in self.fail:
            raise MarketDataError(f"Could not fetch the fund category for {symbol}: network down")
        return self.categories.get(symbol)


def cpi_csv(start_year: int = 2015, months: int = 120, header: str = "observation_date") -> str:
    """A small FRED-style CSV with CPI growing 0.2% a month."""
    lines = [f"{header},CPIAUCSL"]
    for i in range(months):
        year, month = start_year + i // 12, i % 12 + 1
        lines.append(f"{year}-{month:02d}-01,{250 * 1.002 ** i:.3f}")
    return "\n".join(lines) + "\n"


def calendar_series(start: date, end: date, annual_rate: float, base: float = 100.0) -> pd.Series:
    """A price for every calendar day, growing smoothly at `annual_rate` a year.

    price(d) = base * (1 + rate) ** (days_since_start / 365.25), so any window's return
    can be worked out independently from its day count.
    """
    index = pd.date_range(start, end, freq="D")
    days = (index - pd.Timestamp(start)).days.to_numpy()
    return pd.Series(base * (1 + annual_rate) ** (days / 365.25), index=index, dtype=float)


def monthly_cpi(start: date, end: date, monthly_rate: float = 0.002, base: float = 250.0) -> pd.Series:
    """A CPI series indexed by the first day of each month."""
    index = pd.date_range(start, end, freq="MS")
    return pd.Series(base * (1 + monthly_rate) ** np.arange(len(index)), index=index, dtype=float)


class FakeLLMEndpoint:
    """A mock OpenAI-compatible server at the HTTP layer. Records every request it receives.

    Register responses with .on(method, path, handler). Unregistered paths return a 404,
    so a test can never reach a real server.
    """

    BASE_URL = "http://llm.test:8080/v1"

    def __init__(self):
        self.requests: list = []
        self.handlers: dict = {}

    def client(self):
        import httpx2

        return httpx2.Client(transport=httpx2.MockTransport(self._handle))

    def _handle(self, request):
        import httpx2

        self.requests.append(request)
        handler = self.handlers.get((request.method, request.url.path))
        if handler is None:
            return httpx2.Response(404, json={"error": {"message": "no such route", "type": "not_found"}})
        return handler(request)

    def on(self, method: str, path: str, handler):
        self.handlers[(method, path)] = handler

    # ---- ready-made responses
    def serve_models(self, *ids: str):
        import httpx2

        data = [{"id": i, "object": "model", "created": 0, "owned_by": "test"} for i in ids]
        self.on("GET", "/v1/models", lambda r: httpx2.Response(200, json={"object": "list", "data": data}))

    def serve_chat(self, text: str | None = "ok"):
        import httpx2

        body = {
            "id": "chatcmpl-1", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        self.on("POST", "/v1/chat/completions", lambda r: httpx2.Response(200, json=body))

    def fail(self, method: str, path: str, status: int, message: str = "nope"):
        import httpx2

        self.on(method, path, lambda r: httpx2.Response(status, json={"error": {"message": message, "type": "x"}}))

    def raise_error(self, method: str, path: str, exc: Exception):
        def handler(request):
            raise exc

        self.on(method, path, handler)


ANALYSIS_END = date(2026, 12, 11)

# Annual growth rates chosen so the sample portfolio has every rating group.
ANALYSIS_RATES = {
    "AAPL": 0.20, "MSFT": 0.15, "VTI": 0.08, "VOO": 0.08, "FSKAX": 0.08,  # beat inflation
    "FFFEX": 0.05, "FTIHX": 0.0, "VXUS": 0.02,                            # FTIHX, VXUS trail it
    "FXNAX": 0.01,                                                        # a bond, below inflation
    "SPY": 0.10, "DIA": 0.09,
}


def load_portfolio(conn, rates=None, short_history=("RIVN",)):
    """Import v1 then v2 (RIVN and one VXUS closed) and cache synthetic prices and CPI.

    CPI grows 0.2% a month (about 2.4% a year). short_history symbols only have ~5 years.
    """
    from datetime import datetime

    from portfolio import market_data as md
    from portfolio import store
    from portfolio.validation import validate_file
    from tests.test_store import SAMPLES

    for name in ("sample_positions_v1.csv", "sample_positions_v2_update.csv"):
        store.import_snapshot(
            conn, validate_file((SAMPLES / name).read_text()), uploaded_at=datetime(2026, 12, 17)
        )
    rates = {**ANALYSIS_RATES, **(rates or {})}
    prices = {s: calendar_series(date(2014, 1, 1), ANALYSIS_END, r) for s, r in rates.items()}
    for symbol in short_history:
        prices[symbol] = calendar_series(date(2021, 11, 10), ANALYSIS_END, -0.10)
    provider = FakeProvider(prices, categories={"FXNAX": "Intermediate Core Bond"})
    md.refresh_all(conn, provider, lambda: cpi_csv(2013, 168), today=ANALYSIS_END,
                   now=datetime(2026, 12, 11, 9))

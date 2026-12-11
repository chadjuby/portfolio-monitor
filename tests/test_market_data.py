"""Market data: freshness rule, cache, failure handling, symbol lookup (SPEC section 8)."""

from datetime import date, datetime, timedelta

import pytest

from portfolio import market_data as md
from portfolio import store
from portfolio.validation import validate_file
from tests.fakes import FakeProvider, business_series
from tests.test_store import SAMPLES

FRI, SAT, MON, TUE = date(2026, 12, 11), date(2026, 12, 12), date(2026, 12, 14), date(2026, 12, 15)
NOW = datetime(2026, 12, 14, 10, 0)


@pytest.fixture
def conn():
    c = store.connect()
    c.execute("INSERT INTO securities (symbol, description, asset_class) VALUES ('VTI', 'x', 'equity')")
    c.commit()
    yield c
    c.close()


def full_series(end=MON, **kw):
    return business_series(date(2014, 1, 1), end, **kw)


# ---- freshness rule

@pytest.mark.parametrize(
    "newest,today,age",
    [(FRI, FRI, 0), (FRI, SAT, 0), (FRI, date(2026, 12, 13), 0), (FRI, MON, 1), (FRI, TUE, 2)],
)
def test_trading_days_old_skips_weekends(newest, today, age):
    assert md.trading_days_old(newest, today) == age


def test_needs_refresh_only_when_more_than_one_trading_day_old():
    assert md.needs_refresh(None, MON)
    assert not md.needs_refresh(FRI, MON)  # Friday's close is the latest on a Monday
    assert not md.needs_refresh(FRI, SAT)
    assert md.needs_refresh(FRI, TUE)


# ---- cache behaviour

def test_refresh_stores_prices_and_first_trade_date(conn):
    provider = FakeProvider({"VTI": full_series()})
    r = md.refresh_symbol(conn, provider, "VTI", today=MON, now=NOW)
    assert r.status == "fetched" and r.newest_price_date == MON and r.available
    series = md.price_series(conn, "VTI")
    assert series.index[-1].date() == MON and len(series) > 2000
    first = conn.execute("SELECT first_trade_date FROM securities WHERE symbol='VTI'").fetchone()[0]
    assert first == series.index[0].date().isoformat()
    assert md.last_updated(conn, "VTI") == NOW


def test_history_is_limited_to_ten_years_plus_a_month(conn):
    provider = FakeProvider({"VTI": full_series()})
    md.refresh_symbol(conn, provider, "VTI", today=MON, now=NOW)
    oldest = md.price_series(conn, "VTI").index[0].date()
    assert oldest >= MON - timedelta(days=md.LOOKBACK_DAYS)
    assert oldest <= MON - timedelta(days=md.LOOKBACK_DAYS) + timedelta(days=4)


def test_fresh_cache_is_not_refetched(conn):
    provider = FakeProvider({"VTI": full_series(end=FRI)})
    md.refresh_symbol(conn, provider, "VTI", today=FRI, now=NOW)
    r = md.refresh_symbol(conn, provider, "VTI", today=MON, now=NOW)  # Friday data on a Monday
    assert r.status == "fresh" and provider.price_calls == ["VTI"]


def test_stale_cache_is_refetched(conn):
    provider = FakeProvider({"VTI": full_series(end=FRI)})
    md.refresh_symbol(conn, provider, "VTI", today=FRI, now=NOW)
    provider.prices["VTI"] = full_series(end=TUE)
    r = md.refresh_symbol(conn, provider, "VTI", today=TUE, now=NOW)
    assert r.status == "fetched" and r.newest_price_date == TUE
    assert provider.price_calls == ["VTI", "VTI"]


def test_force_refetches_a_fresh_cache(conn):
    provider = FakeProvider({"VTI": full_series(end=FRI)})
    md.refresh_symbol(conn, provider, "VTI", today=FRI, now=NOW)
    r = md.refresh_symbol(conn, provider, "VTI", today=FRI, now=NOW, force=True)
    assert r.status == "fetched" and len(provider.price_calls) == 2


def test_refetch_replaces_history_because_adjusted_closes_change(conn):
    provider = FakeProvider({"VTI": full_series(end=FRI, start_price=100)})
    md.refresh_symbol(conn, provider, "VTI", today=FRI, now=NOW)
    provider.prices["VTI"] = full_series(end=TUE, start_price=50)  # a dividend re-based the history
    md.refresh_symbol(conn, provider, "VTI", today=TUE, now=NOW)
    assert md.price_series(conn, "VTI").iloc[0] == pytest.approx(50)


def test_failed_fetch_keeps_cache_and_says_when_it_was_updated(conn):
    provider = FakeProvider({"VTI": full_series(end=FRI)})
    md.refresh_symbol(conn, provider, "VTI", today=FRI, now=NOW)
    before = md.price_series(conn, "VTI")
    provider.fail = {"VTI"}
    r = md.refresh_symbol(conn, provider, "VTI", today=TUE, now=NOW + timedelta(days=4))
    assert r.status == "failed" and "network down" in r.error
    assert r.available and r.newest_price_date == FRI and r.last_updated == NOW
    assert md.price_series(conn, "VTI").equals(before)


def test_failed_first_fetch_has_no_data(conn):
    r = md.refresh_symbol(conn, FakeProvider(fail_all=True), "VTI", today=MON, now=NOW)
    assert r.status == "failed" and not r.available and r.last_updated is None


def test_unknown_symbol_returns_no_data_and_stores_nothing(conn):
    r = md.refresh_symbol(conn, FakeProvider(), "ZZZQX", today=MON, now=NOW)
    assert r.status == "no_data" and not r.available
    assert md.cached_symbols(conn) == set()


def test_empty_reply_does_not_erase_cache(conn):
    provider = FakeProvider({"VTI": full_series(end=FRI)})
    md.refresh_symbol(conn, provider, "VTI", today=FRI, now=NOW)
    provider.prices.clear()
    r = md.refresh_symbol(conn, provider, "VTI", today=TUE, now=NOW)
    assert r.status == "no_data" and r.newest_price_date == FRI
    assert len(md.price_series(conn, "VTI")) > 0


def test_refresh_prices_always_includes_benchmarks(conn):
    provider = FakeProvider({s: full_series() for s in ("VTI", "SPY", "DIA")})
    results = md.refresh_prices(conn, provider, ["VTI"], today=MON, now=NOW)
    assert [r.symbol for r in results] == ["VTI", "SPY", "DIA"]
    assert md.cached_symbols(conn) == {"VTI", "SPY", "DIA"}


# ---- symbol lookup and validation

def test_symbol_lookup_remembers_results():
    provider = FakeProvider({"VTI": full_series()})
    lookup = md.SymbolLookup(provider)
    assert lookup("VTI") and not lookup("ZZZQX")
    assert lookup("VTI") and not lookup("ZZZQX")
    assert provider.price_calls == ["VTI", "ZZZQX"]


def test_symbol_lookup_skips_cached_symbols():
    provider = FakeProvider()
    lookup = md.SymbolLookup(provider, known={"VTI"})
    assert lookup("VTI") and provider.price_calls == []


def test_symbol_lookup_failure_is_not_found_with_a_recorded_error():
    lookup = md.SymbolLookup(FakeProvider(fail_all=True))
    assert lookup("VTI") is False
    assert "network down" in lookup.errors["VTI"]


def test_invalid_sample_reports_all_four_findings_through_the_real_check():
    symbols = ["FSKAX", "FTIHX", "VTI", "VXUS", "FFFEX", "FXNAX", "AAPL", "MSFT", "VOO"]
    provider = FakeProvider({s: full_series() for s in symbols})  # no ZZZQX
    path = SAMPLES / "sample_positions_invalid.csv"
    report = validate_file(path.read_bytes(), path.name, symbol_checker=md.SymbolLookup(provider))
    assert len(report.findings) == 4
    unknown = [f for f in report.findings if "not found in market data" in f.message]
    assert len(unknown) == 1 and "ZZZQX" in unknown[0].message


# ---- refresh_all

def load_v1(conn):
    text = (SAMPLES / "sample_positions_v1.csv").read_text()
    store.import_snapshot(conn, validate_file(text), uploaded_at=NOW)


def v1_provider():
    symbols = ["FSKAX", "FTIHX", "RIVN", "ZZZQX", "VTI", "VXUS", "FFFEX", "FXNAX", "AAPL", "MSFT", "VOO", "SPY", "DIA"]
    return FakeProvider(
        {s: full_series() for s in symbols},
        categories={"FXNAX": "Intermediate Core Bond", "FFFEX": "Target-Date 2030", "VTI": "Large Blend"},
    )


def test_refresh_all_fetches_prices_cpi_and_classes(conn):
    from tests.fakes import cpi_csv

    load_v1(conn)
    provider = v1_provider()
    report = md.refresh_all(conn, provider, lambda: cpi_csv(), today=MON, now=NOW)
    assert report.problems == []
    assert {"SPY", "DIA", "FXNAX"} <= md.cached_symbols(conn)
    assert "SPAXX" not in provider.price_calls and "FDRXX" not in provider.price_calls
    classes = dict(conn.execute("SELECT symbol, asset_class FROM securities").fetchall())
    assert classes["FXNAX"] == "bond" and classes["FFFEX"] == "equity"
    assert classes["SPAXX"] == "cash" and classes["FSKAX"] == "equity"
    assert report.cpi.status == "fetched"


def test_refresh_all_reports_failures_and_keeps_the_import(conn):
    load_v1(conn)
    report = md.refresh_all(conn, FakeProvider(fail_all=True), lambda: "garbage", today=MON, now=NOW)
    assert report.problems
    assert any("Inflation" in p for p in report.problems)
    assert any("FXNAX" in p for p in report.problems)
    assert conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 22


# ---- YFinanceProvider, with yfinance itself faked (regression: Yahoo leaves info["category"] empty)

class _FakeFundsData:
    def __init__(self, overview):
        self.fund_overview = overview


class _FakeTicker:
    def __init__(self, info, overview=None, boom=False):
        self._info, self._overview, self._boom = info, overview, boom

    @property
    def info(self):
        if self._boom:
            raise RuntimeError("rate limited")
        return self._info

    @property
    def funds_data(self):
        return _FakeFundsData(self._overview)


def _patch_ticker(monkeypatch, ticker):
    import yfinance

    monkeypatch.setattr(yfinance, "Ticker", lambda symbol: ticker)


def test_fund_category_falls_back_to_funds_data_for_mutual_funds(monkeypatch):
    _patch_ticker(monkeypatch, _FakeTicker(
        {"category": None, "quoteType": "MUTUALFUND"}, {"categoryName": "Intermediate Core Bond"}
    ))
    assert md.YFinanceProvider().fund_category("FXNAX") == "Intermediate Core Bond"


def test_fund_category_prefers_info_when_present(monkeypatch):
    _patch_ticker(monkeypatch, _FakeTicker({"category": "Large Blend", "quoteType": "ETF"}, {"categoryName": "x"}))
    assert md.YFinanceProvider().fund_category("VTI") == "Large Blend"


def test_stock_has_no_category_and_funds_data_is_not_consulted(monkeypatch):
    _patch_ticker(monkeypatch, _FakeTicker({"quoteType": "EQUITY"}, overview=None))
    assert md.YFinanceProvider().fund_category("AAPL") is None


def test_fund_category_wraps_library_errors(monkeypatch):
    _patch_ticker(monkeypatch, _FakeTicker({}, boom=True))
    with pytest.raises(md.MarketDataError, match="rate limited"):
        md.YFinanceProvider().fund_category("FXNAX")

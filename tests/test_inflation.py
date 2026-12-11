"""CPI download, parsing and cache (SPEC section 8)."""

from datetime import date, datetime, timedelta

import pytest

from portfolio import inflation as inf
from portfolio import store
from tests.fakes import cpi_csv

NOW = datetime(2026, 12, 14, 10, 0)


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def test_parse_series_is_monthly_and_ordered():
    series = inf.parse_cpi_csv(cpi_csv(2020, 24))
    assert len(series) == 24
    assert series.index[0].date() == date(2020, 1, 1) and series.index[-1].date() == date(2021, 12, 1)
    assert series.iloc[1] / series.iloc[0] == pytest.approx(1.002, rel=1e-6)


def test_parse_accepts_old_header_and_drops_missing_values():
    text = "DATE,CPIAUCSL\n2024-01-01,300.5\n2024-02-01,.\n2024-03-01,302.0\n"
    series = inf.parse_cpi_csv(text)
    assert list(series.index.month) == [1, 3] and list(series) == [300.5, 302.0]


@pytest.mark.parametrize("text", ["", "a,b\n1,2\n", "DATE,CPIAUCSL\n", "<html>not csv</html>"])
def test_parse_rejects_unusable_files(text):
    with pytest.raises(inf.InflationDataError):
        inf.parse_cpi_csv(text)


def test_refresh_stores_cpi_and_reports_latest_month(conn):
    r = inf.refresh_cpi(conn, lambda: cpi_csv(2020, 24), now=NOW)
    assert r.status == "fetched" and r.latest_month == date(2021, 12, 1)
    assert inf.latest_month(conn) == date(2021, 12, 1)
    assert inf.last_updated(conn) == NOW
    series = inf.cpi_series(conn)
    assert len(series) == 24 and series.index[-1].date() == date(2021, 12, 1)


def test_recent_cache_is_not_refetched(conn):
    inf.refresh_cpi(conn, lambda: cpi_csv(), now=NOW)
    calls = []
    r = inf.refresh_cpi(conn, lambda: calls.append(1) or cpi_csv(), now=NOW + timedelta(days=3))
    assert r.status == "fresh" and calls == []


def test_old_cache_is_refetched(conn):
    inf.refresh_cpi(conn, lambda: cpi_csv(2020, 24), now=NOW)
    r = inf.refresh_cpi(conn, lambda: cpi_csv(2020, 25), now=NOW + timedelta(days=8))
    assert r.status == "fetched" and r.latest_month == date(2022, 1, 1)
    assert len(inf.cpi_series(conn)) == 25


def test_download_failure_keeps_cache_and_says_when_it_was_updated(conn):
    inf.refresh_cpi(conn, lambda: cpi_csv(2020, 24), now=NOW)

    def broken():
        raise inf.InflationDataError("Could not download CPI data from FRED: offline")

    r = inf.refresh_cpi(conn, broken, now=NOW + timedelta(days=30))
    assert r.status == "failed" and "offline" in r.error
    assert r.latest_month == date(2021, 12, 1) and r.last_updated == NOW
    assert len(inf.cpi_series(conn)) == 24


def test_bad_download_keeps_cache(conn):
    inf.refresh_cpi(conn, lambda: cpi_csv(2020, 24), now=NOW)
    r = inf.refresh_cpi(conn, lambda: "<html>error</html>", now=NOW + timedelta(days=30))
    assert r.status == "failed" and len(inf.cpi_series(conn)) == 24


def test_force_refetches(conn):
    inf.refresh_cpi(conn, lambda: cpi_csv(2020, 24), now=NOW)
    r = inf.refresh_cpi(conn, lambda: cpi_csv(2020, 25), now=NOW, force=True)
    assert r.status == "fetched"


def test_no_data_yet(conn):
    assert inf.latest_month(conn) is None and inf.last_updated(conn) is None
    assert inf.cpi_series(conn).empty


def test_download_errors_become_readable_errors(monkeypatch):
    import urllib.error

    def refuse(*args, **kwargs):
        raise urllib.error.URLError("no route to host")

    monkeypatch.setattr(inf.urllib.request, "urlopen", refuse)
    with pytest.raises(inf.InflationDataError, match="Could not download CPI data"):
        inf.fetch_fred_csv()


def test_download_uses_default_user_agent_and_verified_tls(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"ok"

    def capture(request, timeout, context):
        seen["headers"], seen["context"] = dict(request.header_items()), context
        return Response()

    monkeypatch.setattr(inf.urllib.request, "urlopen", capture)
    assert inf.fetch_fred_csv() == "ok"
    assert "User-agent" not in seen["headers"]  # FRED stalls on custom User-Agents
    assert seen["context"].verify_mode.name == "CERT_REQUIRED"

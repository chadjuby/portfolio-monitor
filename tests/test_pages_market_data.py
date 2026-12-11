"""Pages that use market data: upload with real symbol check, import, settings."""

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from portfolio import market_data, store
from tests.fakes import FakeProvider
from tests.test_store import SAMPLES
from tests.test_market_data import full_series, load_v1, v1_provider

SCRIPT_POSITIONS = "from pages import positions\npositions.render()"
SETTINGS = "from pages import settings\nsettings.render()"


def run(script):
    return AppTest.from_string(script, default_timeout=60).run()


@pytest.fixture
def upload(monkeypatch):
    """Make the Positions page think a sample file was uploaded (undone after each test)."""

    def choose(name):
        class Uploaded:
            def __init__(self):
                self.name = name

            def getvalue(self):
                return (SAMPLES / name).read_bytes()

        monkeypatch.setattr(st, "file_uploader", lambda *a, **k: Uploaded())
        return run(SCRIPT_POSITIONS)

    return choose


def test_upload_flags_unknown_symbol_and_reports_four_findings(provider, upload):
    provider.prices = {s: full_series() for s in ["FSKAX", "FTIHX", "VTI", "VXUS", "FFFEX", "FXNAX", "AAPL", "MSFT", "VOO"]}
    at = upload("sample_positions_invalid.csv")
    assert not at.exception
    table = at.dataframe[0].value
    assert len(table) == 4
    assert any("ZZZQX" in m and "not found" in m for m in table["Message"])


def test_unreachable_market_data_warns_but_does_not_block(provider, upload):
    provider.fail_all = True
    at = upload("sample_positions_v1.csv")
    assert not at.exception
    assert any("could not be reached" in w.value for w in at.warning)
    assert not at.button[0].disabled  # the import is still allowed


def test_import_refreshes_market_data_and_classifies(provider, upload):
    fake = v1_provider()
    provider.prices, provider.categories = fake.prices, fake.categories
    at = upload("sample_positions_v1.csv")
    at.button[0].click().run()
    assert not at.exception
    assert any("Imported snapshot #1" in s.value for s in at.success)
    assert not at.warning
    conn = store.connect()
    assert "SPY" in market_data.cached_symbols(conn)
    assert conn.execute("SELECT asset_class FROM securities WHERE symbol='FXNAX'").fetchone()[0] == "bond"
    conn.close()


def test_import_survives_market_data_failure(provider, upload):
    provider.fail_all = True
    at = upload("sample_positions_v1.csv")
    at.button[0].click().run()
    assert not at.exception
    assert any("Imported snapshot #1" in s.value for s in at.success)
    assert any("saved, but some market data could not be updated" in w.value for w in at.warning)
    conn = store.connect()
    assert conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 22
    conn.close()


def test_settings_empty_state():
    at = run(SETTINGS)
    assert not at.exception and "upload a positions file" in at.info[0].value.lower()


def test_settings_lists_securities_and_refresh_button(provider):
    conn = store.connect()
    load_v1(conn)
    conn.close()
    fake = v1_provider()
    provider.prices, provider.categories = fake.prices, fake.categories
    at = run(SETTINGS)
    assert not at.exception
    sources = at.dataframe[1].value
    assert "SPY (benchmark)" in set(sources["Source"]) and "CPI-U (inflation)" in set(sources["Source"])
    assert set(sources["Newest data"]) == {"No data"}

    refresh = next(b for b in at.button if b.label == "Refresh market data")
    refresh.click().run()
    assert not at.exception
    assert any("up to date" in s.value for s in at.success)
    sources = at.dataframe[1].value
    assert "No data" not in set(sources["Newest data"])


def test_settings_refresh_failure_is_a_readable_warning(provider):
    conn = store.connect()
    load_v1(conn)
    conn.close()
    provider.fail_all = True
    at = run(SETTINGS)
    next(b for b in at.button if b.label == "Refresh market data").click().run()
    assert not at.exception
    assert any("Data unavailable" in w.value and "network down" in w.value for w in at.warning)

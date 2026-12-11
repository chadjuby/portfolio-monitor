"""Shared fixtures. Every test gets its own database file and no live data sources."""

import pytest

from portfolio import inflation, llm, market_data
from tests.fakes import FakeLLMEndpoint, FakeProvider, cpi_csv


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    path = tmp_path / "portfolio.db"
    monkeypatch.setenv("PORTFOLIO_DB", str(path))
    return path


@pytest.fixture(autouse=True)
def fake_sources(monkeypatch):
    """Replace the live market data and CPI sources. A test that wants specific data
    asks for the `provider` fixture and fills it in."""
    provider = FakeProvider()
    monkeypatch.setattr(market_data, "get_provider", lambda: provider)
    monkeypatch.setattr(inflation, "get_fetcher", lambda: (lambda: cpi_csv()))
    return provider


@pytest.fixture
def provider(fake_sources):
    return fake_sources


@pytest.fixture(autouse=True)
def llm_env(monkeypatch):
    """The .env defaults seen by the app. Empty by default, so a real .env on this machine
    can never reach a test. A test fills this dict to simulate a configured .env."""
    values: dict[str, str] = {}
    monkeypatch.setattr(llm, "read_env_defaults", lambda: dict(values))
    return values


@pytest.fixture(autouse=True)
def llm_endpoint(monkeypatch):
    """Every LLM client uses this mock HTTP transport. Unmocked routes answer 404."""
    endpoint = FakeLLMEndpoint()
    monkeypatch.setattr(llm, "get_http_client", endpoint.client)
    return endpoint


@pytest.fixture
def upload_file(monkeypatch):
    """Make the Positions page think a sample file was uploaded. Undone after each test."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    from tests.test_store import SAMPLES

    def choose(name):
        class Uploaded:
            def __init__(self):
                self.name = name

            def getvalue(self):
                return (SAMPLES / name).read_bytes()

        monkeypatch.setattr(st, "file_uploader", lambda *a, **k: Uploaded())
        return AppTest.from_string(
            "from pages import positions\npositions.render()", default_timeout=120
        ).run()

    return choose

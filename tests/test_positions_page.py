"""Positions page renders its grid from stored data."""

from datetime import datetime

from streamlit.testing.v1 import AppTest

from portfolio import store
from portfolio.validation import validate_file
from tests.test_store import SAMPLES

SCRIPT = "from pages import positions\npositions.render()"


def load(name):
    conn = store.connect()
    store.import_snapshot(
        conn, validate_file((SAMPLES / name).read_text()), uploaded_at=datetime(2026, 12, 20)
    )
    conn.close()


def test_empty_state_asks_for_upload():
    at = AppTest.from_string(SCRIPT, default_timeout=30).run()
    assert not at.exception
    assert "upload a positions file" in at.info[0].value.lower()
    assert not at.dataframe


def test_grid_shows_open_by_default_and_closed_on_request():
    load("sample_positions_v1.csv")
    load("sample_positions_v2_update.csv")
    at = AppTest.from_string(SCRIPT, default_timeout=30).run()
    assert not at.exception
    grid = at.dataframe[-1].value
    assert len(grid) == 21 and set(grid["Status"]) == {"Open"}
    assert all(len(a) == 5 and a.startswith("…") for a in grid["Account #"])  # last 4 digits only

    at.radio[0].set_value("Closed").run()
    closed = at.dataframe[-1].value
    assert sorted(closed["Symbol"]) == ["RIVN", "VXUS"]
    assert set(closed["Closed as of"]) == {"2026-12-17"}

    at.radio[0].set_value("All").run()
    assert len(at.dataframe[-1].value) == 23

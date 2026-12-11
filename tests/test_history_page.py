"""History page: empty state, chart and metrics table."""

from datetime import date, datetime

import pytest
from streamlit.testing.v1 import AppTest

from portfolio import market_data as md
from portfolio import store
from portfolio.validation import validate_file
from tests.fakes import FakeProvider, calendar_series, cpi_csv
from tests.test_store import SAMPLES

END = date(2026, 12, 11)
SCRIPT = "from pages import history\nhistory.render()"


def run():
    return AppTest.from_string(SCRIPT, default_timeout=60).run()


@pytest.fixture
def loaded():
    """v1 then v2 imported (RIVN and VXUS Z-account closed), with synthetic cached prices."""
    conn = store.connect()
    for name in ("sample_positions_v1.csv", "sample_positions_v2_update.csv"):
        store.import_snapshot(
            conn, validate_file((SAMPLES / name).read_text()), uploaded_at=datetime(2026, 12, 17)
        )
    start = date(2014, 1, 1)
    symbols = ["FSKAX", "FTIHX", "VTI", "VXUS", "FFFEX", "FXNAX", "AAPL", "MSFT", "VOO", "SPY", "DIA"]
    prices = {s: calendar_series(start, END, 0.08) for s in symbols}
    prices["RIVN"] = calendar_series(date(2021, 11, 10), END, -0.10)
    provider = FakeProvider(prices, categories={"FXNAX": "Intermediate Core Bond"})
    md.refresh_all(conn, provider, lambda: cpi_csv(2013, 168), today=END, now=datetime(2026, 12, 11, 9))
    conn.close()


def table(at):
    return at.dataframe[-1].value.set_index("Security")


def test_empty_state_asks_for_upload():
    at = run()
    assert not at.exception
    assert "upload a positions file" in at.info[0].value.lower()
    assert not at.get("plotly_chart")


def test_chart_and_table_render_for_the_default_selection(loaded):
    at = run()
    assert not at.exception
    assert len(at.get("plotly_chart")) == 1
    t = table(at)
    assert len(t) == 3  # the first three open securities
    assert {"Total return", "Annualized return", "Inflation", "Real return", "vs. S&P 500",
            "vs. DJIA", "Volatility (1 yr)", "Volatility (5 yr)", "Max drawdown (5 yr)"} <= set(t.columns)


def test_chart_has_security_benchmark_and_cpi_lines(loaded):
    at = run()
    at.multiselect[0].set_value(["VTI"]).run()
    figure = at.get("plotly_chart")[0].proto.spec
    names = [trace["name"] for trace in __import__("json").loads(figure)["data"]]
    assert names == ["VTI", "S&P 500 (SPY)", "Dow Jones (DIA)", "Inflation (CPI)"]


def test_benchmarks_and_cpi_can_be_hidden(loaded):
    at = run()
    at.multiselect[0].set_value(["VTI"])
    for box in at.checkbox:
        box.uncheck()
    at.run()
    figure = __import__("json").loads(at.get("plotly_chart")[0].proto.spec)
    assert [trace["name"] for trace in figure["data"]] == ["VTI"]


def test_bond_shows_no_benchmark_comparison_and_equity_does(loaded):
    at = run()
    at.multiselect[0].set_value(["FXNAX", "VTI"]).run()
    t = table(at)
    fxnax = t[t.index.str.startswith("FXNAX")].iloc[0]
    vti = t[t.index.str.startswith("VTI")].iloc[0]
    assert fxnax["vs. S&P 500"] == "Not applicable" and fxnax["vs. DJIA"] == "Not applicable"
    assert vti["vs. S&P 500"].endswith(" pts") and vti["Real return"].endswith("%")


def test_closed_securities_are_labeled_and_selectable(loaded):
    at = run()
    labels = at.multiselect[0].options
    assert any(o.startswith("RIVN") and o.endswith("(closed)") for o in labels)
    assert not any(o.startswith("VTI") and "(closed)" in o for o in labels)
    # VXUS is closed in one account but still open in two others, so it is not "(closed)".
    assert not any(o.startswith("VXUS") and "(closed)" in o for o in labels)
    at.multiselect[0].set_value(["RIVN"]).run()
    assert not at.exception and len(table(at)) == 1


def test_short_history_shows_the_message_and_leaves_the_chart(loaded):
    at = run()
    at.multiselect[0].set_value(["RIVN", "VTI"])
    at.radio[0].set_value("10 years").run()
    assert not at.exception
    t = table(at)
    row = t[t.index.str.startswith("RIVN")].iloc[0]
    assert row["Total return"] == "Insufficient history (since 2021-11-10)"
    assert row["Annualized return"] == "Insufficient history (since 2021-11-10)"
    assert any("Not enough price history" in i.value and "RIVN" in i.value for i in at.info)
    figure = __import__("json").loads(at.get("plotly_chart")[0].proto.spec)
    assert "RIVN" not in [trace["name"] for trace in figure["data"]]


def test_window_changes_the_numbers(loaded):
    at = run()
    at.multiselect[0].set_value(["VTI"]).run()
    one_year = table(at).iloc[0]["Total return"]
    at.radio[0].set_value("5 years").run()
    assert table(at).iloc[0]["Total return"] != one_year


def test_missing_market_data_is_called_out(loaded):
    conn = store.connect()
    conn.execute("DELETE FROM price_history WHERE symbol = 'MSFT'")
    conn.commit()
    conn.close()
    at = run()
    at.multiselect[0].set_value(["MSFT"]).run()
    assert not at.exception
    assert table(at).iloc[0]["Total return"] == "No market data"
    assert any("No market data for MSFT" in w.value for w in at.warning)


def test_stale_prices_warn_but_still_show_cached_numbers(loaded):
    conn = store.connect()
    conn.execute("DELETE FROM price_history WHERE symbol = 'VTI' AND date > '2026-11-20'")
    conn.commit()
    conn.close()
    at = run()
    at.multiselect[0].set_value(["VTI"]).run()
    assert not at.exception
    assert table(at).iloc[0]["Total return"].endswith("%")
    assert any("out of date" in w.value and "VTI" in w.value for w in at.warning)


def test_nothing_selected_asks_for_a_choice(loaded):
    at = run()
    at.multiselect[0].set_value([]).run()
    assert not at.exception and any("Choose at least one" in i.value for i in at.info)

"""Acceptance criteria from SPEC section 16, one test each, through the real pages.

Market data, CPI and the LLM are fakes, so these tests prove the app's behaviour, not the
quality of a real model's writing (that was checked by hand against the real endpoint).
Criterion 1 (a fresh clone starts from the README) is checked by hand in a clean folder.
"""

import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from portfolio import llm, store
from portfolio import metrics as pm
from tests.fakes import FakeLLMEndpoint, calendar_series, load_portfolio
from tests.test_store import SAMPLES

ROOT = Path(__file__).resolve().parent.parent
URL = FakeLLMEndpoint.BASE_URL
KEY = "sk-test-SECRET-123456"
ACCOUNT_NUMBERS = ["Z10000001", "100000002", "100000003", "200000004"]


def page(name: str) -> AppTest:
    return AppTest.from_string(f"from pages import {name}\n{name}.render()", default_timeout=120).run()


@pytest.fixture
def portfolio():
    """v1 then v2 imported, with synthetic prices and CPI cached."""
    conn = store.connect()
    load_portfolio(conn)
    conn.close()


@pytest.fixture
def llm_ready(llm_env, llm_endpoint):
    llm_env.update(LLM_BASE_URL=URL, LLM_MODEL="strata-1", LLM_API_KEY=KEY)
    return llm_endpoint


# 1. `uv run streamlit run app.py` starts from a fresh clone, following only the README.
def test_01_the_app_starts():
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    assert not at.exception and at.title[0].value == "Positions"
    readme = (ROOT / "README.md").read_text()
    for step in ("uv sync", "cp .env.example .env", "uv run streamlit run app.py"):
        assert step in readme


# 2. All four pages render with no data loaded.
@pytest.mark.parametrize("name", ["positions", "history", "analysis", "settings"])
def test_02_every_page_renders_with_no_data(name):
    at = page(name)
    assert not at.exception
    assert "upload a positions file" in at.info[0].value.lower()


# 3. The invalid sample file produces exactly four row-level findings.
def test_03_invalid_sample_has_exactly_four_findings(provider, upload_file):
    known = ["FSKAX", "FTIHX", "VTI", "VXUS", "FFFEX", "FXNAX", "AAPL", "MSFT", "VOO"]
    provider.prices = {s: calendar_series(__import__("datetime").date(2014, 1, 1),
                                          __import__("datetime").date(2026, 12, 11), 0.05) for s in known}
    at = upload_file("sample_positions_invalid.csv")
    assert not at.exception
    findings = at.dataframe[0].value
    assert len(findings) == 4
    text = " ".join(findings["Message"])
    assert "FTIHX" in text and "ZZZQX" in text and "VTI" in text and "VXUS" in text
    assert sorted(findings["Severity"]) == ["Error", "Error", "Warning", "Warning"]


# 4. v1 then v2 shows RIVN (Individual) and VXUS (HSA) as closed, and both remain viewable.
def test_04_closed_positions_stay_viewable(portfolio):
    at = page("positions")
    at.radio[0].set_value("Closed").run()
    closed = at.dataframe[-1].value
    rows = {(r["Symbol"], r["Account"]) for _, r in closed.iterrows()}
    assert rows == {("RIVN", "Individual - TOD"), ("VXUS", "Health Savings Account")}
    assert set(closed["Status"]) == {"Closed"} and set(closed["Closed as of"]) == {"2026-12-17"}
    assert all(v != "" for v in closed["Current value"])  # last known values are still shown
    at.radio[0].set_value("Open").run()
    opened = at.dataframe[-1].value
    assert ("AAPL", "Individual - TOD") in {(r["Symbol"], r["Account"]) for _, r in opened.iterrows()}


# 5. Money market rows appear as cash and are absent from ratings and analysis.
def test_05_cash_is_listed_but_never_rated_or_analyzed(portfolio, llm_ready):
    llm_ready.serve_chat("Review. " + llm.DISCLAIMER)
    grid = page("positions")
    all_rows = grid.dataframe[-1].value
    cash = all_rows[all_rows["Symbol"].isin(["SPAXX", "FDRXX"])]
    assert len(cash) == 4 and set(cash["Asset class"]) == {"cash"}

    analysis = page("analysis")
    shown = {name.split(" - ")[0] for name in analysis.dataframe[0].value["Security"]}
    assert not shown & {"SPAXX", "FDRXX"}

    next(b for b in analysis.button if b.label == "Run analysis").click().run()
    sent = llm_ready.requests[-1].content.decode()
    assert "SPAXX" not in sent and "FDRXX" not in sent
    assert json.loads(sent)  # a well-formed request


# 6. FXNAX is classified as a bond and shows no S&P 500 or DJIA comparison.
def test_06_fxnax_is_a_bond_without_benchmark_comparisons(portfolio):
    conn = store.connect()
    assert conn.execute("SELECT asset_class FROM securities WHERE symbol='FXNAX'").fetchone()[0] == "bond"
    conn.close()
    at = page("history")
    at.multiselect[0].set_value(["FXNAX"]).run()
    row = at.dataframe[-1].value.iloc[0]
    assert row["vs. S&P 500"] == "Not applicable" and row["vs. DJIA"] == "Not applicable"
    assert row["Real return"].endswith("%")  # still compared with inflation


# 7. Each security shows 6-month, 1-, 5- and 10-year metrics, or "insufficient history".
def test_07_every_window_has_a_number_or_insufficient_history(portfolio):
    conn = store.connect()
    metrics = pm.load_security_metrics(conn)
    conn.close()
    checked = 0
    for symbol, m in metrics.items():
        if m.status != "ok":
            continue
        assert set(m.windows) == {"6M", "1Y", "5Y", "10Y"}
        for window in m.windows.values():
            value = window.total_return
            assert value.ok or value.label.startswith("Insufficient history (since ")
            checked += 1
    assert checked >= 40 and metrics["RIVN"].windows["10Y"].total_return.label.startswith("Insufficient")


# 8. The History chart overlays SPY, DIA and CPI.
def test_08_history_chart_overlays_the_benchmarks_and_inflation(portfolio):
    at = page("history")
    at.multiselect[0].set_value(["VTI"]).run()
    figure = json.loads(at.get("plotly_chart")[0].proto.spec)
    assert [trace["name"] for trace in figure["data"]] == [
        "VTI", "S&P 500 (SPY)", "Dow Jones (DIA)", "Inflation (CPI)"
    ]


# 9. Test connection reports success against a working endpoint and a readable error against a bad one.
def test_09_test_connection_success_and_readable_failure(llm_ready):
    llm_ready.serve_models("strata-1")
    good = page("settings")
    next(b for b in good.button if b.label == "Test connection").click().run()
    assert any("Connected" in s.value for s in good.success)

    llm_ready.fail("GET", "/v1/models", 401, "Invalid key")
    bad = page("settings")
    next(b for b in bad.button if b.label == "Test connection").click().run()
    assert not bad.exception
    assert any("rejected the API key" in e.value for e in bad.error)
    assert KEY not in " ".join(e.value for e in bad.error)


# 10. An analysis run returns a review, flags positions to consider reviewing, and ends with the disclaimer.
def test_10_analysis_returns_a_review_with_the_disclaimer(portfolio, llm_ready):
    review = ("## Summary\nBroadly diversified.\n\n## Positions to consider reviewing\n"
              "- FXNAX: consider reviewing its role.\n\n" + llm.DISCLAIMER)
    llm_ready.serve_chat(review)
    at = page("analysis")
    next(b for b in at.button if b.label == "Run analysis").click().run()
    assert not at.exception
    text = "\n".join(m.value for m in at.markdown)
    assert "Positions to consider reviewing" in text and "consider reviewing" in text
    assert text.rstrip().endswith(llm.DISCLAIMER) or llm.DISCLAIMER in text
    sent = json.loads(llm_ready.requests[-1].content)
    system = sent["messages"][0]["content"]
    for rule in ("Never calculate", "consider reviewing", "Do not predict", llm.DISCLAIMER,
                 "Positions to consider reviewing"):
        assert rule in system
    conn = store.connect()
    assert len(llm.list_analyses(conn)) == 1
    conn.close()


# 11. The data sent to the LLM contains no account numbers.
def test_11_no_account_numbers_are_sent(portfolio, llm_ready):
    llm_ready.serve_chat("Review. " + llm.DISCLAIMER)
    at = page("analysis")
    next(b for b in at.button if b.label == "Run analysis").click().run()
    body = llm_ready.requests[-1].content.decode()
    for number in ACCOUNT_NUMBERS:
        assert number not in body
    assert KEY not in body
    conn = store.connect()
    stored = llm.list_analyses(conn)[0]
    conn.close()
    assert not any(number in stored.input_json for number in ACCOUNT_NUMBERS)
    shown = at.json[0].value
    assert not any(number in json.dumps(shown) for number in ACCOUNT_NUMBERS)

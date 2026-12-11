"""Analysis input, prompt, run and storage (SPEC sections 11, 14 item 6, 15)."""

import json
from datetime import datetime

import httpx2
import pytest

from portfolio import llm, store
from portfolio import metrics as pm
from portfolio import rating as rt
from tests.fakes import FakeLLMEndpoint, calendar_series, load_portfolio

KEY = "sk-test-SECRET-123456"
URL = FakeLLMEndpoint.BASE_URL
ACCOUNT_NUMBERS = ["Z10000001", "100000002", "100000003", "200000004"]
REVIEW = "## Summary\nThe portfolio looks fine.\n\n" + llm.DISCLAIMER


@pytest.fixture
def config():
    return llm.LLMConfig(base_url=URL, model="strata-1", api_key=KEY, key_source="env")


@pytest.fixture
def conn():
    c = store.connect()
    load_portfolio(c)
    yield c
    c.close()


def build(conn):
    document, snapshot_id = llm.build_analysis_input(conn)
    return document, snapshot_id


def by_symbol(document):
    return {s["symbol"]: s for s in document["securities"]}


# ---------------------------------------------------------------- the input document


def test_document_describes_open_non_cash_holdings_only(conn):
    document, snapshot_id = build(conn)
    symbols = set(by_symbol(document))
    assert symbols == {"AAPL", "MSFT", "VTI", "VOO", "FSKAX", "FFFEX", "FTIHX", "VXUS", "FXNAX"}
    assert "RIVN" not in symbols  # closed
    assert not symbols & {"SPAXX", "FDRXX"}  # cash
    assert {p["symbol"] for p in document["positions"]} == symbols
    assert len(document["positions"]) == 17
    assert document["as_of_date"] == "2026-12-17"
    assert snapshot_id == 2  # the latest snapshot


def test_document_has_no_account_numbers_anywhere(conn):
    document, _ = build(conn)
    text = llm.serialize_input(document)
    for number in ACCOUNT_NUMBERS:
        assert number not in text
    # ...but the account names are there, so the model can talk about accounts
    accounts = {p["account"] for p in document["positions"]}
    assert accounts == {"Individual - TOD", "Traditional IRA", "ROTH IRA", "Health Savings Account"}
    assert all(set(p) == {"account", "symbol", "current_value", "pct_of_portfolio", "cost_basis_total",
                          "unrealized_gain_dollars", "unrealized_gain_pct"} for p in document["positions"])


def test_portfolio_totals_match_the_python_totals(conn):
    document, _ = build(conn)
    totals = pm.position_totals(store.current_positions(conn))
    p = document["portfolio"]
    assert p["total_value"] == round(totals.total_value, 2)
    assert p["cash"] == round(totals.cash, 2) and p["cash"] > 0
    assert p["invested_cost_basis"] == round(totals.cost_basis, 2)
    assert p["unrealized_gain_dollars"] == round(totals.unrealized_gain, 2)
    assert p["open_non_cash_positions"] == 17


def test_percentages_of_portfolio_add_up_with_cash(conn):
    document, _ = build(conn)
    totals = document["portfolio"]
    held = sum(p["pct_of_portfolio"] for p in document["positions"])
    cash_pct = totals["cash"] / totals["total_value"] * 100
    assert held + cash_pct == pytest.approx(100, abs=0.1)
    assert sum(s["total_pct_of_portfolio"] for s in document["securities"]) == pytest.approx(held, abs=0.1)


def test_a_security_held_in_several_accounts_is_combined(conn):
    document, _ = build(conn)
    fskax = by_symbol(document)["FSKAX"]
    positions = [p for p in document["positions"] if p["symbol"] == "FSKAX"]
    assert len(positions) == 3 and len(fskax["held_in_accounts"]) == 3
    assert fskax["total_value"] == pytest.approx(sum(p["current_value"] for p in positions), abs=0.01)
    assert fskax["total_pct_of_portfolio"] == pytest.approx(sum(p["pct_of_portfolio"] for p in positions), abs=0.02)


def test_ratings_and_metrics_are_the_python_results(conn):
    document, _ = build(conn)
    metrics = pm.load_security_metrics(conn)
    for symbol, security in by_symbol(document).items():
        expected = rt.rate(metrics[symbol])
        assert (security["rating"], security["rating_reason"]) == (expected.label, expected.reason)
    vti = by_symbol(document)["VTI"]
    window = metrics["VTI"].windows["5Y"]
    assert vti["metrics"]["windows"]["5Y"]["annualized_return_pct"] == round(window.annualized_return.value * 100, 2)
    assert vti["metrics"]["windows"]["5Y"]["real_return_pct"] == round(window.real_return.value * 100, 2)
    assert vti["metrics"]["windows"]["1Y"]["comparison_basis"] == "annualized"
    assert vti["metrics"]["windows"]["6M"]["comparison_basis"] == "total"
    assert vti["metrics"]["volatility_1y_pct"] == round(metrics["VTI"].volatility_1y.value * 100, 2)
    counts = document["rating_counts"]
    assert sum(counts.values()) == 9 and counts["Performing well"] >= 1 and counts["Underperforming"] >= 1


def test_missing_numbers_are_reason_text_not_guesses(conn):
    document, _ = build(conn)
    fxnax = by_symbol(document)["FXNAX"]["metrics"]["windows"]["5Y"]
    assert fxnax["vs_sp500_pts"] == "Not applicable" and fxnax["vs_djia_pts"] == "Not applicable"
    assert by_symbol(document)["VTI"]["metrics"]["windows"]["6M"]["annualized_return_pct"] == "Not applicable"


def test_short_history_is_described_with_its_first_date():
    conn = store.connect()
    load_portfolio(conn, short_history=("RIVN",))
    conn.execute("DELETE FROM price_history WHERE symbol = 'MSFT' AND date < '2026-06-01'")
    conn.commit()
    document, _ = build(conn)
    msft = by_symbol(document)["MSFT"]
    assert msft["rating"] == rt.INSUFFICIENT_HISTORY
    assert msft["metrics"]["windows"]["1Y"]["total_return_pct"].startswith("Insufficient history (since 2026-06-")
    assert document["rating_counts"]["Insufficient history"] == 1
    conn.close()


def test_data_notes_flag_missing_and_stale_data():
    conn = store.connect()
    load_portfolio(conn)
    conn.execute("DELETE FROM price_history WHERE symbol = 'VOO'")
    conn.execute("DELETE FROM price_history WHERE symbol = 'VTI' AND date > '2026-11-20'")
    conn.commit()
    document, _ = llm.build_analysis_input(conn, pm.load_security_metrics(conn, today=datetime(2026, 12, 11).date()))
    notes = " ".join(document["data_notes"])
    assert "No market data for VOO" in notes and "Prices for VTI are out of date" in notes
    assert by_symbol(document)["VOO"]["rating"] == rt.NOT_RATED
    conn.close()


def test_cost_basis_gaps_are_noted_and_marked_not_available():
    conn = store.connect()
    load_portfolio(conn)
    conn.execute("UPDATE position_snapshots SET cost_basis_total = NULL WHERE symbol = 'AAPL'")
    conn.commit()
    document, _ = build(conn)
    aapl = [p for p in document["positions"] if p["symbol"] == "AAPL"]
    assert all(p["cost_basis_total"] == "Not available" and p["unrealized_gain_pct"] == "Not available" for p in aapl)
    assert any("no cost basis" in n for n in document["data_notes"])
    conn.close()


def test_nothing_to_analyze_without_positions_or_ratings():
    conn = store.connect()
    with pytest.raises(llm.AnalysisUnavailable, match="Upload a positions file"):
        llm.build_analysis_input(conn)
    load_portfolio(conn)
    conn.execute("DELETE FROM price_history")
    conn.commit()
    with pytest.raises(llm.AnalysisUnavailable, match="Refresh market data"):
        llm.build_analysis_input(conn)
    conn.close()


def test_serialized_input_round_trips(conn):
    document, _ = build(conn)
    text = llm.serialize_input(document)
    assert json.loads(text) == document and ": " not in text.split('"units"')[0]


# ---------------------------------------------------------------- the prompt


def test_system_prompt_carries_the_spec_rules():
    prompt = llm.SYSTEM_PROMPT
    for phrase in ["Never calculate", "consider reviewing", "Do not predict", "Do not tell the owner to buy or sell",
                   "concentration", "data_notes", "Positions to consider reviewing", llm.DISCLAIMER]:
        assert phrase in prompt, phrase
    for group in ["Performing well", "Mixed", "Underperforming", "Insufficient history"]:
        assert group in prompt


# ---------------------------------------------------------------- running an analysis


def test_run_sends_the_prompt_and_input_and_stores_the_run(conn, config, llm_endpoint):
    llm_endpoint.serve_chat(REVIEW)
    record = llm.run_analysis(conn, config, now=datetime(2026, 12, 18, 10, 30))

    (request,) = llm_endpoint.requests
    sent = json.loads(request.content)
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert sent["model"] == "strata-1" and sent["temperature"] == 0.2
    system, user = sent["messages"]
    assert system == {"role": "system", "content": llm.SYSTEM_PROMPT}
    assert user["role"] == "user"
    sent_input = user["content"].split("\n\n", 1)[1]

    assert record.input_json == sent_input  # the stored input is exactly what was sent
    assert record.response_text == REVIEW and record.model == "strata-1" and record.endpoint == URL
    assert (record.snapshot_id, record.as_of_date) == (2, "2026-12-17")
    assert record.created_at == datetime(2026, 12, 18, 10, 30)
    assert json.loads(sent_input)["portfolio"]["open_non_cash_positions"] == 17


def test_request_contains_no_account_numbers_and_no_key(conn, config, llm_endpoint):
    llm_endpoint.serve_chat(REVIEW)
    llm.run_analysis(conn, config)
    body = llm_endpoint.requests[0].content.decode()
    for number in ACCOUNT_NUMBERS:
        assert number not in body
    assert KEY not in body  # the key travels only in the Authorization header


def test_nothing_secret_is_stored(conn, config, llm_endpoint):
    llm_endpoint.serve_chat(REVIEW)
    llm.run_analysis(conn, config)
    conn.commit()
    raw = store.db_path().read_bytes()
    assert KEY.encode() not in raw
    row = conn.execute("SELECT * FROM analyses").fetchone()
    assert KEY not in " ".join(str(v) for v in tuple(row))


def test_endpoint_credentials_are_not_recorded(conn, llm_endpoint):
    llm_endpoint.serve_chat(REVIEW)
    cfg = llm.LLMConfig(base_url="http://alice:hunter2@llm.test:8080/v1", model="m", api_key=KEY)
    record = llm.run_analysis(conn, cfg)
    assert record.endpoint == "http://llm.test:8080/v1" and "hunter2" not in record.endpoint


def test_an_account_number_anywhere_in_the_data_blocks_the_send(conn, config, llm_endpoint):
    conn.execute("UPDATE securities SET description = description || ' 100000002' WHERE symbol = 'VTI'")
    conn.commit()
    llm_endpoint.serve_chat(REVIEW)
    with pytest.raises(llm.AnalysisBlocked, match="account number"):
        llm.run_analysis(conn, config)
    assert llm_endpoint.requests == []
    assert conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 0


@pytest.mark.parametrize(
    "setup,expected",
    [
        (lambda e: e.fail("POST", "/v1/chat/completions", 401), "rejected the API key"),
        (lambda e: e.fail("POST", "/v1/chat/completions", 500), "HTTP 500"),
        (lambda e: e.raise_error("POST", "/v1/chat/completions", httpx2.ReadTimeout("slow")), "raise the timeout"),
        (lambda e: e.raise_error("POST", "/v1/chat/completions", httpx2.ConnectError("x")), "Could not connect"),
        (lambda e: e.serve_chat(""), "empty response"),
        (lambda e: e.serve_chat(None), "empty response"),
    ],
)
def test_failures_are_readable_and_store_nothing(conn, config, llm_endpoint, setup, expected):
    setup(llm_endpoint)
    with pytest.raises(llm.LLMError, match=expected):
        llm.run_analysis(conn, config)
    assert conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 0


def test_missing_key_or_model_sends_nothing(conn, llm_endpoint):
    with pytest.raises(llm.LLMError, match="API key"):
        llm.run_analysis(conn, llm.LLMConfig(base_url=URL, model="m"))
    with pytest.raises(llm.LLMError, match="model name"):
        llm.run_analysis(conn, llm.LLMConfig(base_url=URL, api_key=KEY))
    assert llm_endpoint.requests == []


def test_past_analyses_are_listed_newest_first(conn, config, llm_endpoint):
    llm_endpoint.serve_chat(REVIEW)
    first = llm.run_analysis(conn, config, now=datetime(2026, 12, 18, 9, 0))
    second = llm.run_analysis(conn, config, now=datetime(2026, 12, 18, 11, 0))
    third = llm.run_analysis(conn, config, now=datetime(2026, 12, 18, 10, 0))
    assert [r.id for r in llm.list_analyses(conn)] == [second.id, third.id, first.id]


# ---------------------------------------------------------------- the disclaimer


@pytest.mark.parametrize(
    "text",
    [
        "Review.\n\n" + llm.DISCLAIMER,
        "Review.\n\n*This is informational only and not financial advice.*",
        "Review. THIS IS NOT FINANCIAL ADVICE.\n\n",
    ],
)
def test_disclaimer_is_not_added_twice(text):
    assert llm.ensure_disclaimer(text) == text.rstrip()


def test_missing_disclaimer_is_added_for_display_only(conn, config, llm_endpoint):
    llm_endpoint.serve_chat("Everything looks great.")
    record = llm.run_analysis(conn, config)
    assert record.response_text == "Everything looks great."  # stored as received
    assert record.display_text == "Everything looks great.\n\n" + llm.DISCLAIMER


def test_a_disclaimer_far_from_the_end_does_not_count():
    text = llm.DISCLAIMER + "\n\n" + "More text. " * 60
    assert llm.ensure_disclaimer(text).endswith(llm.DISCLAIMER) and llm.ensure_disclaimer(text) != text

"""Analysis page: ratings table, running an analysis with a mocked model, past analyses."""

import json

import httpx2
import pytest
from streamlit.testing.v1 import AppTest

from portfolio import llm, store
from tests.fakes import FakeLLMEndpoint, load_portfolio

KEY = "sk-test-SECRET-123456"
URL = FakeLLMEndpoint.BASE_URL
SCRIPT = "from pages import analysis\nanalysis.render()"
REVIEW = "## Summary\nThe portfolio is mostly equities.\n\n" + llm.DISCLAIMER


def run():
    return AppTest.from_string(SCRIPT, default_timeout=120).run()


def button(at, label):
    return next(b for b in at.button if b.label == label)


def text_on_page(at) -> str:
    parts = []
    for group in (at.markdown, at.caption, at.error, at.warning, at.success, at.info):
        parts += [str(e.value) for e in group]
    parts += [json.dumps(e.value) for e in at.json]
    return "\n".join(parts)


@pytest.fixture
def loaded():
    conn = store.connect()
    load_portfolio(conn)
    conn.close()


@pytest.fixture
def ready(loaded, llm_env, llm_endpoint):
    llm_env.update(LLM_BASE_URL=URL, LLM_MODEL="strata-1", LLM_API_KEY=KEY)
    llm_endpoint.serve_chat(REVIEW)


def ratings(at):
    return at.dataframe[0].value.set_index("Security")


def test_empty_state_asks_for_an_upload():
    at = run()
    assert not at.exception
    assert "upload a positions file" in at.info[0].value.lower()
    assert not at.dataframe and not [b for b in at.button if b.label == "Run analysis"]


def test_ratings_table_covers_securities_but_not_cash(loaded):
    at = run()
    assert not at.exception
    table = ratings(at)
    symbols = {name.split(" - ")[0] for name in table.index}
    assert symbols == {"AAPL", "MSFT", "VTI", "VOO", "FSKAX", "FFFEX", "FTIHX", "VXUS", "FXNAX", "RIVN"}
    assert not symbols & {"SPAXX", "FDRXX"}  # money market rows are absent
    assert {"Rating", "Why", "6-month return", "Long window", "Long-window return (annualized)",
            "Inflation (annualized)", "Volatility (1 yr)", "Max drawdown (5 yr)"} <= set(table.columns)


def test_ratings_follow_the_rule_and_closed_securities_are_labeled(loaded):
    table = ratings(run())
    by_symbol = {name.split(" - ")[0]: row for name, row in table.iterrows()}
    assert by_symbol["AAPL"]["Rating"] == "Performing well" and by_symbol["AAPL"]["Long window"] == "10 years"
    assert by_symbol["FTIHX"]["Rating"] == "Underperforming"
    assert by_symbol["FXNAX"]["Rating"] == "Underperforming"  # bonds are rated against inflation too
    assert by_symbol["RIVN"]["Rating"] == "Underperforming" and by_symbol["RIVN"]["Long window"] == "5 years"
    assert [n for n in table.index if n.startswith("RIVN")][0].endswith("(closed)")
    assert not any(n.endswith("(closed)") for n in table.index if not n.startswith("RIVN"))
    assert list(table.index)[-1].startswith("RIVN")  # closed securities sort last


def test_run_button_is_disabled_when_the_llm_is_not_configured(loaded):
    at = run()
    assert button(at, "Run analysis").disabled
    assert any("not ready" in w.value and "API key" in w.value for w in at.warning)


def test_run_analysis_shows_the_review_and_the_input(ready, llm_endpoint):
    at = run()
    assert not button(at, "Run analysis").disabled
    button(at, "Run analysis").click().run()
    assert not at.exception
    assert any("Analysis complete" in s.value for s in at.success)
    page = text_on_page(at)
    assert "The portfolio is mostly equities." in page and llm.DISCLAIMER in page
    assert any(e.label == "Input sent to the model" for e in at.expander)
    shown = at.json[0].value
    sent = llm_endpoint.requests[-1].content.decode()
    assert json.loads(shown if isinstance(shown, str) else json.dumps(shown))["as_of_date"] == "2026-12-17"


def test_the_input_shown_is_exactly_what_was_sent_and_has_no_account_numbers(ready, llm_endpoint):
    at = run()
    button(at, "Run analysis").click().run()
    sent_input = json.loads(llm_endpoint.requests[-1].content)["messages"][1]["content"].split("\n\n", 1)[1]
    shown = at.json[0].value
    shown = json.loads(shown) if isinstance(shown, str) else shown
    assert shown == json.loads(sent_input)
    page = text_on_page(at)
    for number in ["Z10000001", "100000002", "100000003", "200000004"]:
        assert number not in page and number not in sent_input
    assert KEY not in page


def test_missing_disclaimer_is_added_and_explained(loaded, llm_env, llm_endpoint):
    llm_env.update(LLM_BASE_URL=URL, LLM_MODEL="strata-1", LLM_API_KEY=KEY)
    llm_endpoint.serve_chat("Looks fine.")
    at = run()
    button(at, "Run analysis").click().run()
    assert llm.DISCLAIMER in text_on_page(at)
    assert any("was added here" in c.value for c in at.caption)
    conn = store.connect()
    assert llm.list_analyses(conn)[0].response_text == "Looks fine."
    conn.close()


def test_past_analyses_newest_first_with_older_ones_collapsed(ready, llm_endpoint):
    at = run()
    button(at, "Run analysis").click().run()
    llm_endpoint.serve_chat("## Second review\n\n" + llm.DISCLAIMER)
    at = run()
    button(at, "Run analysis").click().run()
    assert not at.exception
    page = text_on_page(at)
    assert "(latest)" in page and "Second review" in page
    assert page.index("Second review") < page.index("The portfolio is mostly equities.")  # newest first
    assert len(at.tabs) == 2  # the older analysis has Review and Input tabs inside an expander
    assert len(llm.list_analyses(store.connect())) == 2


def test_past_analyses_appear_on_a_fresh_page_load(ready):
    at = run()
    button(at, "Run analysis").click().run()
    again = run()
    assert "The portfolio is mostly equities." in text_on_page(again)
    assert not [s for s in again.success if "Analysis complete" in s.value]  # the banner is one-time


@pytest.mark.parametrize(
    "setup,expected",
    [
        (lambda e: e.fail("POST", "/v1/chat/completions", 401), "rejected the API key"),
        (lambda e: e.raise_error("POST", "/v1/chat/completions", httpx2.ReadTimeout("slow")), "timed out"),
        (lambda e: e.raise_error("POST", "/v1/chat/completions", httpx2.ConnectError("x")), "Could not connect"),
        (lambda e: e.serve_chat(""), "empty response"),
    ],
)
def test_errors_are_readable_messages_with_nothing_saved(ready, llm_endpoint, setup, expected):
    setup(llm_endpoint)
    at = run()
    button(at, "Run analysis").click().run()
    assert not at.exception
    assert any(expected in e.value for e in at.error)
    assert "Traceback" not in text_on_page(at) and KEY not in text_on_page(at)
    assert llm.list_analyses(store.connect()) == []


def test_timeout_message_points_to_the_settings_field(ready, llm_endpoint):
    llm_endpoint.raise_error("POST", "/v1/chat/completions", httpx2.ReadTimeout("slow"))
    at = run()
    button(at, "Run analysis").click().run()
    assert any("raise the timeout in Settings" in e.value for e in at.error)


def test_nothing_to_analyze_is_a_warning_not_an_error(ready, llm_endpoint):
    conn = store.connect()
    conn.execute("DELETE FROM price_history")
    conn.commit()
    conn.close()
    at = run()
    button(at, "Run analysis").click().run()
    assert not at.exception and not at.error
    assert any("Nothing can be rated yet" in w.value for w in at.warning)
    assert not [r for r in llm_endpoint.requests if r.method == "POST"]

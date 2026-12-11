"""Settings page, LLM section: save, reset, session key, Test connection."""

import pytest
from streamlit.testing.v1 import AppTest

from portfolio import store
from tests.fakes import FakeLLMEndpoint

KEY = "sk-test-SECRET-123456"
URL = FakeLLMEndpoint.BASE_URL
SCRIPT = "from pages import settings\nsettings.render()"


def run():
    return AppTest.from_string(SCRIPT, default_timeout=60).run()


def button(at, label):
    return next(b for b in at.button if b.label == label)


def all_page_text(at) -> str:
    """Every piece of text the page shows, to prove a secret is not on it."""
    parts = []
    for group in (at.markdown, at.caption, at.error, at.warning, at.success, at.info, at.text_input):
        parts += [str(getattr(e, "value", "")) for e in group]
    parts += [str(e.value) for e in at.json] + [str(e.value) for e in at.text_input]
    return "\n".join(parts)


@pytest.fixture
def configured(llm_env):
    llm_env.update(LLM_BASE_URL=URL, LLM_MODEL="strata-1", LLM_API_KEY=KEY)


def test_renders_without_any_data_and_still_asks_for_an_upload():
    at = run()
    assert not at.exception
    assert any(h.value == "LLM connection" for h in at.header)
    assert "upload a positions file" in at.info[0].value.lower()


def test_fields_are_prefilled_from_env_and_key_status_is_shown(configured):
    at = run()
    assert at.text_input[0].value == URL and at.text_input[1].value == "strata-1"
    assert at.number_input[0].value == 0.2 and at.number_input[1].value == 180
    assert any("set (from .env)" in m.value for m in at.markdown)
    assert KEY not in all_page_text(at)


def test_key_status_when_nothing_is_configured():
    at = run()
    assert any("not set" in m.value and "API key" in m.value for m in at.markdown)


def test_save_settings_override_env_and_persist(configured):
    at = run()
    at.text_input[0].set_value("http://other-host:9000/v1")
    at.text_input[1].set_value("strata-2")
    at.number_input[0].set_value(0.5)
    at.number_input[1].set_value(90)
    button(at, "Save settings").click().run()
    assert not at.exception and any("LLM settings saved" in s.value for s in at.success)
    conn = store.connect()
    assert store.get_setting(conn, "llm_base_url") == "http://other-host:9000/v1"
    assert store.get_setting(conn, "llm_model") == "strata-2"
    conn.close()
    again = run()
    assert again.text_input[0].value == "http://other-host:9000/v1"
    assert again.number_input[0].value == 0.5 and again.number_input[1].value == 90


def test_invalid_settings_show_errors_and_save_nothing(configured):
    at = run()
    at.text_input[0].set_value("not a url")
    button(at, "Save settings").click().run()
    assert not at.exception
    assert any("were not saved" in e.value and "http://" in e.value for e in at.error)
    conn = store.connect()
    assert store.get_setting(conn, "llm_base_url") is None
    conn.close()


def test_reset_returns_to_env_defaults(configured):
    at = run()
    at.text_input[1].set_value("strata-2")
    button(at, "Save settings").click().run()
    button(at, "Reset to .env defaults").click().run()
    assert any("cleared" in s.value for s in at.success)
    assert run().text_input[1].value == "strata-1"


def test_test_connection_success_lists_models(configured, llm_endpoint):
    llm_endpoint.serve_models("strata-1", "strata-2")
    at = run()
    button(at, "Test connection").click().run()
    assert not at.exception
    assert any("Connected" in s.value and "2 models" in s.value for s in at.success)
    assert any("Models served (2)" in e.label for e in at.expander)
    assert llm_endpoint.requests[0].headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in all_page_text(at)


def test_test_connection_warns_about_an_unlisted_model(configured, llm_endpoint):
    llm_endpoint.serve_models("something-else")
    at = run()
    button(at, "Test connection").click().run()
    assert any("not in the list" in w.value for w in at.warning)


@pytest.mark.parametrize(
    "setup,expected",
    [
        (lambda e: e.fail("GET", "/v1/models", 401, f"bad {KEY}"), "rejected the API key"),
        (lambda e: e.fail("GET", "/v1/models", 500), "HTTP 500"),
        (lambda e: None, "404"),  # nothing registered: wrong address
    ],
)
def test_test_connection_errors_are_readable_and_never_show_the_key(configured, llm_endpoint, setup, expected):
    setup(llm_endpoint)
    at = run()
    button(at, "Test connection").click().run()
    assert not at.exception
    assert any(expected in e.value for e in at.error)
    assert KEY not in all_page_text(at)


def test_test_connection_without_a_key_explains_what_to_do():
    at = run()
    at.text_input[0].set_value("")  # nothing configured anywhere
    button(at, "Test connection").click().run()
    assert any("No base URL" in e.value or "No API key" in e.value for e in at.error)


def test_session_key_is_used_but_never_saved(llm_env, llm_endpoint):
    llm_env.update(LLM_BASE_URL=URL, LLM_MODEL="strata-1")  # .env has no key
    llm_endpoint.serve_models("strata-1")
    at = run()
    assert any("not set" in m.value for m in at.markdown)

    at.text_input(key="llm_key_input").set_value(KEY)
    button(at, "Use this key for this session").click().run()
    assert any("typed in this session only" in m.value for m in at.markdown)
    assert at.text_input(key="llm_key_input").value == ""  # the box is cleared
    assert KEY not in all_page_text(at)

    button(at, "Test connection").click().run()
    assert any("Connected" in s.value for s in at.success)
    assert llm_endpoint.requests[-1].headers["authorization"] == f"Bearer {KEY}"

    button(at, "Save settings").click().run()  # saving other settings must not save the key
    assert KEY.encode() not in store.db_path().read_bytes()


def test_forgetting_the_session_key(llm_env):
    llm_env.update(LLM_BASE_URL=URL, LLM_MODEL="strata-1")
    at = run()
    at.text_input(key="llm_key_input").set_value(KEY)
    button(at, "Use this key for this session").click().run()
    button(at, "Forget the session key").click().run()
    assert any("not set" in m.value for m in at.markdown)


def test_empty_session_key_is_ignored(llm_env):
    llm_env.update(LLM_BASE_URL=URL)
    at = run()
    button(at, "Use this key for this session").click().run()
    assert any("not set" in m.value for m in at.markdown)

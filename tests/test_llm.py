"""LLM client tests: request building, configuration, error handling. Mocked at the HTTP layer."""

import json

import httpx2
import pytest

from portfolio import llm, store
from tests.fakes import FakeLLMEndpoint

KEY = "sk-test-SECRET-123456"
URL = FakeLLMEndpoint.BASE_URL


@pytest.fixture
def config():
    return llm.LLMConfig(base_url=URL, model="strata-1", api_key=KEY, key_source="env")


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def body(request):
    return json.loads(request.content)


# ---------------------------------------------------------------- configuration


def test_defaults_when_nothing_is_configured(conn):
    cfg = llm.load_config(conn)
    assert (cfg.base_url, cfg.model, cfg.api_key, cfg.key_source) == ("", "", "", "none")
    assert cfg.temperature == 0.2 and cfg.timeout == 180.0


def test_env_values_are_the_defaults(conn, llm_env):
    llm_env.update(LLM_BASE_URL=URL, LLM_MODEL="strata-1", LLM_API_KEY=KEY)
    cfg = llm.load_config(conn)
    assert (cfg.base_url, cfg.model, cfg.api_key, cfg.key_source) == (URL, "strata-1", KEY, "env")


def test_saved_settings_override_env(conn, llm_env):
    llm_env.update(LLM_BASE_URL=URL, LLM_MODEL="strata-1", LLM_API_KEY=KEY)
    assert llm.save_settings(conn, "http://other:9/v1", "m2", 0.7, 30) == []
    cfg = llm.load_config(conn)
    assert (cfg.base_url, cfg.model, cfg.temperature, cfg.timeout) == ("http://other:9/v1", "m2", 0.7, 30.0)
    assert cfg.api_key == KEY  # the key still comes from .env


def test_reset_brings_back_env_defaults(conn, llm_env):
    llm_env.update(LLM_BASE_URL=URL, LLM_MODEL="strata-1")
    llm.save_settings(conn, "http://other:9/v1", "m2", 0.7, 30)
    llm.reset_settings(conn)
    cfg = llm.load_config(conn)
    assert (cfg.base_url, cfg.model, cfg.temperature, cfg.timeout) == (URL, "strata-1", 0.2, 180.0)


def test_session_key_beats_env_key(conn, llm_env):
    llm_env["LLM_API_KEY"] = KEY
    cfg = llm.load_config(conn, session_key="  sk-session  ")
    assert cfg.api_key == "sk-session" and cfg.key_source == "session"


def test_unedited_example_values_count_as_not_configured(monkeypatch, tmp_path):
    example = tmp_path / ".env"
    example.write_text("LLM_BASE_URL=http://your-llm-host:8080/v1\nLLM_MODEL=your-model-name\n"
                       "LLM_API_KEY=your-api-key\n")
    monkeypatch.undo()  # use the real read_env_defaults for this one test
    monkeypatch.setattr(llm, "ENV_PATH", example)
    for name in llm.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    assert llm.read_env_defaults() == {}


def test_env_file_is_read_without_touching_the_process_environment(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"LLM_BASE_URL={URL}\nLLM_MODEL=strata-1\nLLM_API_KEY={KEY}\n")
    monkeypatch.undo()
    monkeypatch.setattr(llm, "ENV_PATH", env_file)
    for name in llm.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    import os

    assert llm.read_env_defaults() == {"LLM_BASE_URL": URL, "LLM_MODEL": "strata-1", "LLM_API_KEY": KEY}
    assert "LLM_API_KEY" not in os.environ
    monkeypatch.setenv("LLM_MODEL", "from-real-env")  # a real environment variable wins
    assert llm.read_env_defaults()["LLM_MODEL"] == "from-real-env"


def test_bad_saved_numbers_fall_back_to_defaults(conn):
    store.set_setting(conn, "llm_temperature", "hot")
    store.set_setting(conn, "llm_timeout", "")
    cfg = llm.load_config(conn)
    assert cfg.temperature == 0.2 and cfg.timeout == 180.0


@pytest.mark.parametrize(
    "args,expected",
    [
        (("", "m", 0.2, 60), "No base URL"),
        (("ftp://host", "m", 0.2, 60), "http://"),
        (("http://", "m", 0.2, 60), "http://"),
        ((URL, "", 0.2, 60), "No model"),
        ((URL, "m", 3, 60), "Temperature"),
        ((URL, "m", 0.2, 0), "Timeout"),
        ((URL, "m", 0.2, 601), "Timeout"),
    ],
)
def test_invalid_settings_are_rejected_and_not_saved(conn, args, expected):
    problems = llm.save_settings(conn, *args)
    assert any(expected in p for p in problems)
    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0


def test_config_problems_name_what_is_missing():
    assert any("API key" in p for p in llm.LLMConfig(base_url=URL, model="m").problems())
    assert llm.LLMConfig(base_url=URL, api_key=KEY).problems() == []
    assert any("model" in p for p in llm.LLMConfig(base_url=URL, api_key=KEY).problems(need_model=True))


# ---------------------------------------------------------------- the key is never exposed


def test_key_is_hidden_from_repr_and_str(config):
    assert KEY not in repr(config) and KEY not in str(config)


def test_key_is_never_written_to_the_database(conn, llm_env):
    llm_env["LLM_API_KEY"] = KEY
    llm.save_settings(conn, URL, "strata-1", 0.2, 60)
    llm.load_config(conn, session_key=KEY)
    conn.commit()
    path = store.db_path()
    assert KEY.encode() not in path.read_bytes()
    rows = [tuple(r) for r in conn.execute("SELECT key, value FROM settings")]
    assert all(KEY not in v for _, v in rows)


@pytest.mark.parametrize("name", ["llm_api_key", "API_KEY", "openai_apikey", "my_secret", "db_password", "auth_token"])
def test_settings_table_refuses_secret_names(conn, name):
    with pytest.raises(ValueError, match="secret"):
        store.set_setting(conn, name, "x")
    assert conn.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0


def test_settings_roundtrip(conn):
    assert store.get_setting(conn, "llm_model") is None
    assert store.get_setting(conn, "llm_model", "dflt") == "dflt"
    store.set_setting(conn, "llm_model", "a")
    store.set_setting(conn, "llm_model", "b")
    assert store.get_setting(conn, "llm_model") == "b"
    store.delete_setting(conn, "llm_model")
    assert store.get_setting(conn, "llm_model") is None


# ---------------------------------------------------------------- the client


def test_client_uses_base_url_timeout_and_no_retries(config):
    client = llm.make_client(config)
    assert str(client.base_url).startswith(URL)
    assert client.timeout == 180.0 and client.max_retries == 0


# ---------------------------------------------------------------- test connection


def test_connection_lists_models_and_sends_the_key(llm_endpoint, config):
    llm_endpoint.serve_models("strata-2", "strata-1")
    result = llm.check_connection(config)
    assert result.ok and result.method == "models" and result.warning is None
    assert result.models == ["strata-1", "strata-2"]
    assert "2 models" in result.message
    (request,) = llm_endpoint.requests
    assert request.method == "GET" and request.url.path == "/v1/models"
    assert request.headers["authorization"] == f"Bearer {KEY}"


def test_connection_warns_when_the_model_is_not_served(llm_endpoint, config):
    llm_endpoint.serve_models("other-model")
    result = llm.check_connection(config)
    assert result.ok and "'strata-1' is not in the list" in result.warning


def test_connection_works_without_a_model_name(llm_endpoint, config):
    llm_endpoint.serve_models("a")
    result = llm.check_connection(llm.LLMConfig(base_url=URL, api_key=KEY))
    assert result.ok and "No model name" in result.warning


def test_connection_with_an_empty_model_list(llm_endpoint, config):
    llm_endpoint.serve_models()
    result = llm.check_connection(config)
    assert result.ok and "0 models" in result.message


@pytest.mark.parametrize("status", [404, 405])
def test_connection_falls_back_to_a_one_word_prompt(llm_endpoint, config, status):
    llm_endpoint.fail("GET", "/v1/models", status)
    llm_endpoint.serve_chat("ok")
    result = llm.check_connection(config)
    assert result.ok and result.method == "prompt" and result.models == []
    assert "no model list" in result.message and "strata-1" in result.message
    chat = llm_endpoint.requests[-1]
    assert chat.url.path == "/v1/chat/completions"
    sent = body(chat)
    assert sent["model"] == "strata-1" and sent["max_tokens"] == 8
    assert len(sent["messages"]) == 2


def test_fallback_needs_a_model_name(llm_endpoint):
    llm_endpoint.fail("GET", "/v1/models", 404)
    result = llm.check_connection(llm.LLMConfig(base_url=URL, api_key=KEY))
    assert not result.ok and "model name is needed" in result.message


def test_wrong_address_reports_not_found_after_the_fallback_fails_too(llm_endpoint, config):
    result = llm.check_connection(config)  # nothing registered: every route is a 404
    assert not result.ok and "404" in result.message and "/v1" in result.message


def test_rejected_key_does_not_trigger_the_fallback(llm_endpoint, config):
    llm_endpoint.fail("GET", "/v1/models", 401, "Invalid key")
    llm_endpoint.serve_chat("ok")
    result = llm.check_connection(config)
    assert not result.ok and "rejected the API key" in result.message and "401" in result.message
    assert len(llm_endpoint.requests) == 1


@pytest.mark.parametrize(
    "status,expected",
    [(403, "rejected the API key"), (429, "rate limiting"), (500, "HTTP 500"), (503, "HTTP 503")],
)
def test_status_errors_have_readable_messages_and_are_not_retried(llm_endpoint, config, status, expected):
    llm_endpoint.fail("GET", "/v1/models", status)
    result = llm.check_connection(config)
    assert not result.ok and expected in result.message
    assert len(llm_endpoint.requests) == 1  # no automatic retries


def test_timeout_message_names_the_limit(llm_endpoint, config):
    llm_endpoint.raise_error("GET", "/v1/models", httpx2.ReadTimeout("slow"))
    result = llm.check_connection(config)
    assert not result.ok and "timed out after 180 seconds" in result.message


def test_unreachable_server_message(llm_endpoint, config):
    llm_endpoint.raise_error("GET", "/v1/models", httpx2.ConnectError("refused"))
    result = llm.check_connection(config)
    assert not result.ok and "Could not connect" in result.message and URL in result.message


def test_missing_key_is_reported_without_any_request(llm_endpoint):
    result = llm.check_connection(llm.LLMConfig(base_url=URL, model="m"))
    assert not result.ok and "No API key" in result.message
    assert llm_endpoint.requests == []


def test_bad_url_is_reported_without_any_request(llm_endpoint):
    result = llm.check_connection(llm.LLMConfig(base_url="strata.local:8080", model="m", api_key=KEY))
    assert not result.ok and "http://" in result.message
    assert llm_endpoint.requests == []


def test_unexpected_errors_become_messages_not_tracebacks(llm_endpoint, config):
    llm_endpoint.raise_error("GET", "/v1/models", RuntimeError(f"boom {KEY}"))
    result = llm.check_connection(config)
    assert not result.ok and KEY not in result.message and "Traceback" not in result.message


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500])
def test_a_server_that_echoes_the_key_never_leaks_it(llm_endpoint, config, status):
    llm_endpoint.fail("GET", "/v1/models", status, f"bad request with key {KEY} inside")
    llm_endpoint.fail("POST", "/v1/chat/completions", status, f"bad request with key {KEY} inside")
    assert KEY not in llm.check_connection(config).message
    with pytest.raises(llm.LLMError) as caught:
        llm.complete(config, "s", "u")
    assert KEY not in str(caught.value)


def test_long_server_messages_are_shortened(llm_endpoint, config):
    llm_endpoint.fail("GET", "/v1/models", 500, "x" * 5000)
    assert len(llm.check_connection(config).message) < 400


# ---------------------------------------------------------------- complete()


def test_complete_builds_the_request(llm_endpoint, config):
    llm_endpoint.serve_chat("  Hello there.  ")
    assert llm.complete(config, "You explain numbers.", "What is 2+2?") == "Hello there."
    (request,) = llm_endpoint.requests
    assert request.method == "POST" and request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    sent = body(request)
    assert sent["model"] == "strata-1" and sent["temperature"] == 0.2
    assert sent["messages"] == [
        {"role": "system", "content": "You explain numbers."},
        {"role": "user", "content": "What is 2+2?"},
    ]
    assert "max_tokens" not in sent
    assert KEY not in json.dumps(sent)  # the key travels only in the header


def test_complete_uses_the_configured_temperature(llm_endpoint):
    llm_endpoint.serve_chat("ok")
    cfg = llm.LLMConfig(base_url=URL, model="m", api_key=KEY, temperature=0.7)
    llm.complete(cfg, "s", "u")
    assert body(llm_endpoint.requests[0])["temperature"] == 0.7


@pytest.mark.parametrize("content", [None, "", "   \n"])
def test_empty_response_is_an_error(llm_endpoint, config, content):
    llm_endpoint.serve_chat(content)
    with pytest.raises(llm.LLMError, match="empty response"):
        llm.complete(config, "s", "u")


def test_response_without_choices_is_an_error(llm_endpoint, config):
    llm_endpoint.on("POST", "/v1/chat/completions", lambda r: httpx2.Response(
        200, json={"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": []}))
    with pytest.raises(llm.LLMError, match="empty response"):
        llm.complete(config, "s", "u")


@pytest.mark.parametrize(
    "setup,expected",
    [
        (lambda e: e.fail("POST", "/v1/chat/completions", 401), "rejected the API key"),
        (lambda e: e.fail("POST", "/v1/chat/completions", 404), "404"),
        (lambda e: e.fail("POST", "/v1/chat/completions", 429), "rate limiting"),
        (lambda e: e.fail("POST", "/v1/chat/completions", 500), "HTTP 500"),
        (lambda e: e.fail("POST", "/v1/chat/completions", 400, "context too long"), "context too long"),
        (lambda e: e.raise_error("POST", "/v1/chat/completions", httpx2.ReadTimeout("slow")), "timed out"),
        (lambda e: e.raise_error("POST", "/v1/chat/completions", httpx2.ConnectError("x")), "Could not connect"),
    ],
)
def test_complete_errors_are_readable(llm_endpoint, config, setup, expected):
    setup(llm_endpoint)
    with pytest.raises(llm.LLMError, match=expected) as caught:
        llm.complete(config, "s", "u")
    assert caught.value.__cause__ is None  # the raw SDK error is not carried along
    assert len(llm_endpoint.requests) == 1


def test_complete_without_a_key_or_model_makes_no_request(llm_endpoint):
    with pytest.raises(llm.LLMError, match="API key"):
        llm.complete(llm.LLMConfig(base_url=URL, model="m"), "s", "u")
    with pytest.raises(llm.LLMError, match="model name"):
        llm.complete(llm.LLMConfig(base_url=URL, api_key=KEY), "s", "u")
    assert llm_endpoint.requests == []

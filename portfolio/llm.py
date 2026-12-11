"""OpenAI-compatible LLM client, configuration and connection test (SPEC section 11).

Rules this module keeps:
- The API key comes from .env or the session only. It is never stored, logged, or shown;
  it is hidden from repr() and redacted from every error message.
- Any failure becomes one plain-English message (LLMError), never a stack trace.
- No automatic retries, so the timeout the user set is the time they wait.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import openai
from dotenv import dotenv_values

from portfolio import metrics as pm
from portfolio import rating as rt
from portfolio import store

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
DEFAULT_TEMPERATURE = 0.2
DEFAULT_TIMEOUT = 180.0
SESSION_KEY_NAME = "llm_session_api_key"  # st.session_state entry; never persisted

SETTING_NAMES = {
    "base_url": "llm_base_url",
    "model": "llm_model",
    "temperature": "llm_temperature",
    "timeout": "llm_timeout",
}
ENV_NAMES = ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY")


class LLMError(Exception):
    """A readable problem with the LLM connection or response. The message is safe to show."""


# ---------------------------------------------------------------- configuration


@dataclass(frozen=True)
class LLMConfig:
    base_url: str = ""
    model: str = ""
    api_key: str = field(default="", repr=False)  # never shown in repr, logs or messages
    temperature: float = DEFAULT_TEMPERATURE
    timeout: float = DEFAULT_TIMEOUT
    key_source: str = "none"  # "env", "session" or "none"

    def problems(self, *, need_model: bool = False) -> list[str]:
        """Everything that must be fixed before this configuration can be used."""
        found = validate_settings(
            self.base_url, self.model, self.temperature, self.timeout, need_model=need_model
        )
        if not self.api_key:
            found.append(
                "No API key is set. Add LLM_API_KEY to .env, or enter one in Settings "
                "for this session."
            )
        return found


def validate_settings(
    base_url: str, model: str, temperature: float, timeout: float, *, need_model: bool = True
) -> list[str]:
    """Check the non-secret settings. Returns readable problems (empty when fine)."""
    problems = []
    url = (base_url or "").strip()
    parsed = urlparse(url)
    if not url:
        problems.append("No base URL is set.")
    elif parsed.scheme not in ("http", "https") or not parsed.netloc:
        problems.append("The base URL must start with http:// or https:// and include a host.")
    if need_model and not (model or "").strip():
        problems.append("No model name is set.")
    if not 0 <= temperature <= 2:
        problems.append("Temperature must be between 0 and 2.")
    if not 1 <= timeout <= 600:
        problems.append("Timeout must be between 1 and 600 seconds.")
    return problems


def _is_placeholder(value: str) -> bool:
    """Values copied unchanged from .env.example mean "not configured"."""
    return value.startswith("your-") or "your-llm-host" in value


def read_env_defaults() -> dict[str, str]:
    """LLM_* values from .env, overridden by real environment variables.

    Reads the file without adding anything to the process environment.
    """
    values = {k: v for k, v in dotenv_values(ENV_PATH).items() if k in ENV_NAMES and v}
    values.update({k: os.environ[k] for k in ENV_NAMES if os.environ.get(k)})
    return {k: v.strip() for k, v in values.items() if v.strip() and not _is_placeholder(v.strip())}


def _number(text: str | None, default: float) -> float:
    try:
        return float(text) if text is not None else default
    except ValueError:
        return default


def load_config(conn: sqlite3.Connection | None = None, session_key: str = "") -> LLMConfig:
    """Saved Settings win over .env, which wins over built-in defaults.

    The API key is only ever the session key or the .env key.
    """
    env = read_env_defaults()

    def saved(name: str) -> str | None:
        return store.get_setting(conn, SETTING_NAMES[name]) if conn is not None else None

    session_key = (session_key or "").strip()
    api_key = session_key or env.get("LLM_API_KEY", "")
    return LLMConfig(
        base_url=(saved("base_url") or env.get("LLM_BASE_URL", "")).strip(),
        model=(saved("model") or env.get("LLM_MODEL", "")).strip(),
        api_key=api_key,
        temperature=_number(saved("temperature"), DEFAULT_TEMPERATURE),
        timeout=_number(saved("timeout"), DEFAULT_TIMEOUT),
        key_source="session" if session_key else ("env" if api_key else "none"),
    )


def save_settings(
    conn: sqlite3.Connection, base_url: str, model: str, temperature: float, timeout: float
) -> list[str]:
    """Validate and save the non-secret settings. Returns problems, saving nothing if any."""
    problems = validate_settings(base_url, model, temperature, timeout)
    if problems:
        return problems
    values = {"base_url": base_url.strip(), "model": model.strip(),
              "temperature": repr(float(temperature)), "timeout": repr(float(timeout))}
    for name, value in values.items():
        store.set_setting(conn, SETTING_NAMES[name], value)
    return []


def reset_settings(conn: sqlite3.Connection) -> None:
    """Forget the saved values so the .env defaults apply again."""
    for name in SETTING_NAMES.values():
        store.delete_setting(conn, name)


# ---------------------------------------------------------------- client and errors


def get_http_client():
    """The HTTP client handed to the SDK. None means the SDK's own. Tests replace this."""
    return None


def make_client(config: LLMConfig, http_client=None) -> openai.OpenAI:
    return openai.OpenAI(
        api_key=config.api_key,
        base_url=config.base_url,
        timeout=config.timeout,
        max_retries=0,
        http_client=http_client if http_client is not None else get_http_client(),
    )


def _redact(text: str, config: LLMConfig) -> str:
    if config.api_key:
        text = text.replace(config.api_key, "[redacted]")
    text = " ".join(str(text).split())
    return text if len(text) <= 300 else text[:297] + "..."


def explain_error(exc: BaseException, config: LLMConfig) -> str:
    """Turn any SDK or network exception into a one-line message that is safe to show."""
    where = config.base_url or "the endpoint"
    if isinstance(exc, openai.APITimeoutError):
        return (f"The request to {where} timed out after {config.timeout:g} seconds. "
                "The server may be busy; try again or raise the timeout in Settings.")
    if isinstance(exc, openai.APIConnectionError):
        return (f"Could not connect to {where}. Check the base URL, and that the server is "
                "running and reachable from this machine.")
    if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return "The endpoint rejected the API key (HTTP %s). Check the key." % exc.status_code
    if isinstance(exc, openai.NotFoundError):
        return ("The endpoint was reached but this address was not found (HTTP 404). Check the "
                "base URL (it usually ends in /v1) and the model name.")
    if isinstance(exc, openai.RateLimitError):
        return "The endpoint is rate limiting requests (HTTP 429). Wait a moment and try again."
    if isinstance(exc, openai.BadRequestError):
        return f"The endpoint rejected the request (HTTP 400): {_redact(exc.message, config)}"
    if isinstance(exc, openai.APIStatusError):
        return (f"The endpoint returned an error (HTTP {exc.status_code}): "
                f"{_redact(exc.message, config)}")
    if isinstance(exc, openai.OpenAIError):
        return f"The LLM client reported a problem: {_redact(str(exc), config)}"
    return f"Unexpected problem talking to the endpoint ({type(exc).__name__})."


def complete(
    config: LLMConfig,
    system: str,
    user: str,
    *,
    max_tokens: int | None = None,
    http_client=None,
) -> str:
    """One chat completion. Raises LLMError with a readable message on any failure."""
    problems = config.problems(need_model=True)
    if problems:
        raise LLMError(" ".join(problems))
    try:
        response = make_client(config, http_client).chat.completions.create(
            model=config.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=config.temperature,
            **({"max_tokens": max_tokens} if max_tokens else {}),
        )
    except Exception as exc:  # every failure becomes a message; none reaches the UI as a traceback
        raise LLMError(explain_error(exc, config)) from None
    choices = getattr(response, "choices", None) or []
    text = choices[0].message.content if choices and choices[0].message else None
    if not text or not text.strip():
        raise LLMError("The model returned an empty response. Try again, or check the model name.")
    return text.strip()


# ---------------------------------------------------------------- test connection


@dataclass
class ConnectionResult:
    ok: bool
    message: str
    models: list[str] = field(default_factory=list)
    warning: str | None = None
    method: str | None = None  # "models" or "prompt"


def check_connection(config: LLMConfig, http_client=None) -> ConnectionResult:
    """List the models the endpoint serves; if it cannot, send a one-word prompt instead."""
    problems = config.problems()
    if problems:
        return ConnectionResult(False, " ".join(problems))

    try:
        models = sorted(m.id for m in make_client(config, http_client).models.list())
    except openai.APIStatusError as exc:
        if exc.status_code not in (404, 405, 501):
            return ConnectionResult(False, explain_error(exc, config))
        return _test_with_prompt(config, http_client)  # no model list; try a prompt
    except Exception as exc:
        return ConnectionResult(False, explain_error(exc, config))

    warning = None
    if config.model and models and config.model not in models:
        warning = (f"The model '{config.model}' is not in the list this server reports. It may "
                   "still work if the server accepts it as an alias; if an analysis fails, "
                   "check the name.")
    elif not config.model:
        warning = "No model name is set yet."
    count = len(models)
    return ConnectionResult(
        True,
        f"Connected. The server lists {count} model{'s' if count != 1 else ''}.",
        models=models, warning=warning, method="models",
    )


def _test_with_prompt(config: LLMConfig, http_client) -> ConnectionResult:
    if not config.model:
        return ConnectionResult(
            False, "The server has no model list, so a model name is needed to test with a prompt."
        )
    try:
        reply = complete(config, "Reply with a single word.", "Say: ok", max_tokens=8,
                         http_client=http_client)
    except LLMError as exc:
        return ConnectionResult(False, str(exc))
    return ConnectionResult(
        True,
        f"Connected. The server has no model list, but model '{config.model}' answered "
        f"a one-word prompt ({reply[:40]!r}).",
        method="prompt",
    )


# ---------------------------------------------------------------- analysis (SPEC section 11)

DISCLAIMER = "This review is informational only and is not financial advice."

SYSTEM_PROMPT = f"""You are a careful assistant that explains an investment portfolio review to its owner in plain language.

You are given one JSON document. Python has already computed every number in it, including each security's rating. Your job is only to explain what the numbers show.

Rules:
- Use only the numbers in the JSON, exactly as given. Never calculate, estimate, round differently, or invent a figure, and never combine numbers into a new one.
- Fields ending in _pct are percentages and fields ending in _pts are percentage points. "total" figures cover the whole window; "annualized" figures are per year. Each window states which basis its comparison fields use.
- Where a value is text (for example "Insufficient history (since 2021-11-10)" or "Data unavailable"), say that the data is missing or insufficient. Do not guess it. Mention anything listed in data_notes that affects the conclusions.
- Do not predict future returns.
- Do not tell the owner to buy or sell. Phrase every concern as "consider reviewing".
- Ratings are fixed by the JSON. Explain them; do not change them. Ratings compare a security with inflation only; the S&P 500 and Dow Jones comparisons are context.
- Point out concentration, such as one security (total_pct_of_portfolio) or one account holding a large share of the portfolio. State it plainly using the percentages given.
- Only make comparisons that the numbers directly support (for example, one given number being higher than another). Do not invent comparisons, causes or explanations that are not in the JSON.
- Be concise. For each holding write one or two sentences that cite only the few numbers that explain its rating. Do not list every metric, and keep the whole review under about 600 words.

Write the review in Markdown with these parts, in this order:
1. A short portfolio summary (a few sentences).
2. A section for each rating group that has securities: Performing well, Mixed, Underperforming, Insufficient history. Say which holdings are in it and why, using their numbers.
3. A list "Positions to consider reviewing", each with its reason. If there are none, say so.
4. A final line that reads exactly: {DISCLAIMER}
"""


class AnalysisUnavailable(LLMError):
    """There is nothing to analyze yet (for example nothing can be rated)."""


class AnalysisBlocked(LLMError):
    """The analysis was stopped before anything was sent."""


@dataclass
class AnalysisRecord:
    id: int
    snapshot_id: int
    as_of_date: str
    created_at: datetime
    endpoint: str
    model: str
    input_json: str
    response_text: str

    @property
    def display_text(self) -> str:
        return ensure_disclaimer(self.response_text)


def ensure_disclaimer(text: str) -> str:
    """The review must end with the informational-only statement. If the model left it out,
    add the standard one. The stored response is never changed; this is applied for display."""
    text = text.rstrip()
    if "not financial advice" in text[-300:].lower():
        return text
    return f"{text}\n\n{DISCLAIMER}"


def _metric(value: pm.MetricValue, scale: float = 100.0, digits: int = 2):
    """A number (scaled and rounded) or the reason there is none."""
    return round(value.value * scale, digits) if value.ok else value.label


def _security_metrics_json(m: pm.SecurityMetrics) -> dict:
    windows = {}
    for key, w in m.windows.items():
        windows[key] = {
            "comparison_basis": "annualized" if w.window.years else "total",
            "total_return_pct": _metric(w.total_return),
            "annualized_return_pct": _metric(w.annualized_return),
            "inflation_total_pct": _metric(w.inflation_total),
            "inflation_annualized_pct": _metric(w.inflation_annualized),
            "real_return_pct": _metric(w.real_return),
            "vs_sp500_pts": _metric(w.vs_sp500),
            "vs_djia_pts": _metric(w.vs_djia),
        }
    return {
        "windows": windows,
        "volatility_1y_pct": _metric(m.volatility_1y),
        "volatility_5y_pct": _metric(m.volatility_5y),
        "max_drawdown_5y_pct": _metric(m.max_drawdown_5y),
    }


def _snapshot_info(conn: sqlite3.Connection):
    row = conn.execute(
        "SELECT id, as_of_date, as_of_assumed FROM snapshots ORDER BY as_of_date DESC, id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise AnalysisUnavailable("No positions have been imported yet. Upload a positions file first.")
    return row


def build_analysis_input(
    conn: sqlite3.Connection, security_metrics: dict[str, pm.SecurityMetrics] | None = None
) -> tuple[dict, int]:
    """The JSON document sent to the model, and the id of the snapshot it describes.

    Open non-cash positions only. Account names are included; account numbers never are.
    """
    snapshot = _snapshot_info(conn)
    positions = store.current_positions(conn)
    open_rows = positions[positions["status"] == "open"]
    held = open_rows[open_rows["asset_class"] != "cash"]
    if held.empty:
        raise AnalysisUnavailable("There are no open non-cash positions to analyze.")
    security_metrics = security_metrics or pm.load_security_metrics(conn)
    totals = pm.position_totals(positions)
    portfolio_value = totals.total_value

    def pct_of_portfolio(value: float) -> float:
        return round(value / portfolio_value * 100, 2) if portfolio_value else 0.0

    securities, ratings, notes = [], {}, []
    for symbol, group in held.groupby("symbol"):
        m = security_metrics[symbol]
        rating = rt.rate(m)
        ratings[symbol] = rating
        value = float(group["current_value"].sum())
        securities.append(
            {
                "symbol": symbol,
                "description": group["description"].iloc[0],
                "asset_class": group["asset_class"].iloc[0],
                "total_value": round(value, 2),
                "total_pct_of_portfolio": pct_of_portfolio(value),
                "held_in_accounts": sorted(group["account_name"].unique()),
                "rating": rating.label,
                "rating_reason": rating.reason,
                "prices_through": m.last_date.isoformat() if m.last_date else "No market data",
                "metrics": _security_metrics_json(m),
            }
        )
        if m.status == "no_data":
            notes.append(f"No market data for {symbol}, so it has no metrics.")
        elif m.stale:
            notes.append(f"Prices for {symbol} are out of date (through {m.last_date}).")
    securities.sort(key=lambda s: -s["total_value"])

    if not any(r.label in (rt.PERFORMING_WELL, rt.MIXED, rt.UNDERPERFORMING) for r in ratings.values()):
        raise AnalysisUnavailable(
            "Nothing can be rated yet (market data or inflation data is missing, or the "
            "history is under a year). Use \"Refresh market data\" in Settings first."
        )

    inflation_available = any(
        m.status == "ok" and m.windows["1Y"].inflation.ok for m in security_metrics.values()
    )
    if not inflation_available:
        notes.append("Inflation data is unavailable, so inflation figures and ratings are missing.")
    if totals.positions_missing_cost_basis:
        notes.append(
            f"{totals.positions_missing_cost_basis} position(s) have no cost basis and are left "
            "out of the cost basis and unrealized gain totals."
        )
    if snapshot["as_of_assumed"]:
        notes.append("The file had no download date; the upload date is used as the as-of date.")

    position_rows = []
    for p in held.sort_values(["account_name", "current_value"], ascending=[True, False]).itertuples():
        gain = pm.unrealized_gain(p.current_value, p.cost_basis_total)
        position_rows.append(
            {
                "account": p.account_name,
                "symbol": p.symbol,
                "current_value": round(float(p.current_value), 2),
                "pct_of_portfolio": pct_of_portfolio(float(p.current_value)),
                "cost_basis_total": "Not available" if gain is None else round(float(p.cost_basis_total), 2),
                "unrealized_gain_dollars": "Not available" if gain is None else round(gain.dollars, 2),
                "unrealized_gain_pct": (
                    "Not available" if gain is None or gain.percent is None else round(gain.percent, 2)
                ),
            }
        )

    document = {
        "as_of_date": snapshot["as_of_date"],
        "units": "Values are US dollars. *_pct fields are percentages; *_pts fields are percentage points.",
        "portfolio": {
            "total_value": round(totals.total_value, 2),
            "cash": round(totals.cash, 2),
            "invested_cost_basis": round(totals.cost_basis, 2),
            "unrealized_gain_dollars": round(totals.unrealized_gain, 2),
            "unrealized_gain_pct": (
                None if totals.unrealized_gain_percent is None else round(totals.unrealized_gain_percent, 2)
            ),
            "open_non_cash_positions": len(held),
        },
        "rating_counts": {
            label: sum(1 for r in ratings.values() if r.label == label) for label in rt.ALL_RATINGS
        },
        "securities": securities,
        "positions": position_rows,
        "data_notes": notes,
    }
    return document, snapshot["id"]


def serialize_input(document: dict) -> str:
    return json.dumps(document, separators=(",", ":"), ensure_ascii=False)


def assert_no_account_numbers(conn: sqlite3.Connection, text: str) -> None:
    """Refuse to send anything that contains an account number (SPEC section 15)."""
    for (number,) in conn.execute("SELECT account_number FROM accounts"):
        if number and number in text:
            raise AnalysisBlocked(
                "The analysis was not sent because the data contained an account number. "
                "Account numbers are never sent to the model."
            )


def _safe_endpoint(base_url: str) -> str:
    """The endpoint to record, with any user:password@ part removed."""
    parsed = urlparse(base_url)
    if parsed.username or parsed.password:
        host = parsed.hostname or ""
        host += f":{parsed.port}" if parsed.port else ""
        return parsed._replace(netloc=host).geturl()
    return base_url


def _row_to_record(row: sqlite3.Row) -> AnalysisRecord:
    return AnalysisRecord(
        id=row["id"], snapshot_id=row["snapshot_id"], as_of_date=row["as_of_date"],
        created_at=datetime.fromisoformat(row["created_at"]), endpoint=row["endpoint"],
        model=row["model"], input_json=row["input_json"], response_text=row["response_text"],
    )


_RECORD_SQL = (
    "SELECT a.id, a.snapshot_id, s.as_of_date, a.created_at, a.endpoint, a.model,"
    " a.input_json, a.response_text FROM analyses a JOIN snapshots s ON s.id = a.snapshot_id"
)


def list_analyses(conn: sqlite3.Connection) -> list[AnalysisRecord]:
    """Past analyses, newest first."""
    rows = conn.execute(f"{_RECORD_SQL} ORDER BY a.created_at DESC, a.id DESC").fetchall()
    return [_row_to_record(r) for r in rows]


def run_analysis(
    conn: sqlite3.Connection,
    config: LLMConfig,
    security_metrics: dict[str, pm.SecurityMetrics] | None = None,
    *,
    now: datetime | None = None,
    http_client=None,
) -> AnalysisRecord:
    """Build the input, ask the model for a review, and store the run.

    Raises LLMError (or a subclass) with a readable message on any problem; nothing is
    stored unless the model returned a review.
    """
    problems = config.problems(need_model=True)
    if problems:
        raise LLMError(" ".join(problems))

    document, snapshot_id = build_analysis_input(conn, security_metrics)
    input_json = serialize_input(document)
    assert_no_account_numbers(conn, input_json)

    user_message = (
        "Here is the portfolio data as JSON. Write the review as instructed.\n\n" + input_json
    )
    response = complete(config, SYSTEM_PROMPT, user_message, http_client=http_client)

    created_at = (now or datetime.now()).isoformat(timespec="seconds")
    with conn:
        cursor = conn.execute(
            "INSERT INTO analyses (snapshot_id, created_at, endpoint, model, input_json, response_text)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (snapshot_id, created_at, _safe_endpoint(config.base_url), config.model, input_json, response),
        )
    row = conn.execute(f"{_RECORD_SQL} WHERE a.id = ?", (cursor.lastrowid,)).fetchone()
    return _row_to_record(row)

"""Settings page: LLM connection, asset class overrides and market data."""

from __future__ import annotations

import sqlite3

import pandas as pd
import streamlit as st

from portfolio import classification, inflation, llm, market_data, store


def render() -> None:
    st.title("Settings")
    conn = store.connect()
    try:
        flash = st.session_state.pop("settings_flash", None)
        if flash:
            st.success(flash)
        _render_llm(conn)
        st.divider()
        securities = classification.list_securities(conn)
        if securities.empty:
            st.info("No data loaded yet. Upload a positions file on the Positions page first.")
            return
        _render_asset_classes(conn, securities)
        st.divider()
        _render_market_data(conn)
    finally:
        conn.close()


# ---------------------------------------------------------------- LLM connection

KEY_INPUT = "llm_key_input"
KEY_SOURCES = {
    "env": "set (from .env)",
    "session": "set (typed in this session only)",
    "none": "not set",
}


def _use_session_key() -> None:
    """Callback: keep the typed key in session memory only, then clear the input box."""
    st.session_state[llm.SESSION_KEY_NAME] = st.session_state.get(KEY_INPUT, "").strip()
    st.session_state[KEY_INPUT] = ""


def _clear_session_key() -> None:
    st.session_state.pop(llm.SESSION_KEY_NAME, None)


def _render_llm(conn: sqlite3.Connection) -> None:
    st.header("LLM connection")
    st.caption(
        "Any OpenAI-compatible endpoint works. Values you save here override the defaults in "
        "`.env`. The API key is never saved: it comes from `.env` or from this session only."
    )
    config = llm.load_config(conn, st.session_state.get(llm.SESSION_KEY_NAME, ""))

    with st.form("llm_settings"):
        base_url = st.text_input("Base URL", value=config.base_url,
                                 placeholder="http://your-llm-host:8080/v1")
        model = st.text_input("Model", value=config.model)
        left, right = st.columns(2)
        temperature = left.number_input("Temperature", min_value=0.0, max_value=2.0,
                                        value=float(config.temperature), step=0.1)
        timeout = right.number_input("Timeout (seconds)", min_value=1, max_value=600,
                                     value=int(config.timeout), step=5)
        saved = st.form_submit_button("Save settings")
    if saved:
        problems = llm.save_settings(conn, base_url, model, float(temperature), float(timeout))
        if problems:
            st.error("Settings were not saved:\n\n" + "\n".join(f"- {p}" for p in problems))
        else:
            st.session_state["settings_flash"] = "LLM settings saved."
            st.rerun()
    if st.button("Reset to .env defaults"):
        llm.reset_settings(conn)
        st.session_state["settings_flash"] = "Saved LLM settings cleared. The .env defaults apply."
        st.rerun()

    st.subheader("API key")
    st.markdown(f"API key: **{KEY_SOURCES[config.key_source]}**")
    st.text_input("API key for this session only", type="password", key=KEY_INPUT,
                  help="Kept in this browser session's memory. It is not saved anywhere.")
    cols = st.columns(2)
    cols[0].button("Use this key for this session", on_click=_use_session_key)
    if config.key_source == "session":
        cols[1].button("Forget the session key", on_click=_clear_session_key)

    if st.button("Test connection"):
        with st.spinner("Contacting the endpoint..."):
            result = llm.check_connection(config)
        if result.ok:
            st.success(result.message)
            if result.warning:
                st.warning(result.warning)
            if result.models:
                with st.expander(f"Models served ({len(result.models)})"):
                    st.write(result.models)
        else:
            st.error(result.message)
    st.caption("Test connection uses the saved settings shown above.")


# ---------------------------------------------------------------- asset classes


def _render_asset_classes(conn: sqlite3.Connection, securities: pd.DataFrame) -> None:
    st.header("Asset classes")
    st.caption(
        "Funds whose category contains \"Bond\" are bonds; everything else is equity; money "
        "market rows are cash. Change a class here to override the automatic rule. Overrides "
        "are kept when you upload new files."
    )
    view = securities.rename(
        columns={"symbol": "Symbol", "description": "Description",
                 "asset_class": "Asset class", "user_set": "Overridden"}
    )
    view["Overridden"] = view["Overridden"].astype(bool)
    edited = st.data_editor(
        view,
        hide_index=True,
        width="stretch",
        disabled=["Symbol", "Description", "Overridden"],
        column_config={
            "Asset class": st.column_config.SelectboxColumn(
                "Asset class", options=list(classification.ASSET_CLASSES), required=True
            ),
        },
        key="asset_class_editor",
    )
    if st.button("Save asset class changes"):
        changed = [
            (sym, new)
            for sym, new, old in zip(edited["Symbol"], edited["Asset class"], view["Asset class"])
            if new != old
        ]
        for symbol, new_class in changed:
            classification.set_override(conn, symbol, new_class)
        st.session_state["settings_flash"] = (
            f"Saved {len(changed)} override(s)." if changed else "No changes to save."
        )
        st.rerun()

    overridden = list(securities.loc[securities["user_set"] == 1, "symbol"])
    if overridden:
        chosen = st.multiselect("Remove an override (go back to the automatic rule)", overridden)
        if chosen and st.button("Remove selected overrides"):
            provider = market_data.get_provider()
            for symbol in chosen:
                classification.clear_override(conn, symbol, provider)
            st.session_state["settings_flash"] = f"Removed {len(chosen)} override(s)."
            st.rerun()


def _fmt(moment) -> str:
    return "Never" if moment is None else f"{moment:%Y-%m-%d %H:%M}"


def _render_market_data(conn: sqlite3.Connection) -> None:
    st.header("Market data")
    st.caption(
        "Prices come from Yahoo Finance (adjusted close, so dividends and splits are included). "
        "Inflation comes from FRED (CPI-U). Prices are refetched automatically after an import "
        "when the cache is more than one trading day old."
    )
    rows = []
    for symbol in [*market_data.tracked_symbols(conn), *market_data.BENCHMARKS]:
        newest = market_data.newest_price_date(conn, symbol)
        rows.append(
            {
                "Source": symbol + (" (benchmark)" if symbol in market_data.BENCHMARKS else ""),
                "Newest data": "No data" if newest is None else newest.isoformat(),
                "Last updated": _fmt(market_data.last_updated(conn, symbol)),
            }
        )
    month = inflation.latest_month(conn)
    rows.append(
        {
            "Source": "CPI-U (inflation)",
            "Newest data": "No data" if month is None else month.strftime("%Y-%m"),
            "Last updated": _fmt(inflation.last_updated(conn)),
        }
    )
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

    previous = st.session_state.pop("refresh_problems", None)
    if previous is not None:
        if previous:
            st.warning(
                "Some data could not be updated. The last cached data is kept and the affected "
                "metrics will show \"Data unavailable\":\n\n" + "\n".join(f"- {p}" for p in previous)
            )
        else:
            st.success("Market data is up to date.")

    if st.button("Refresh market data"):
        try:
            with st.spinner("Refreshing prices, inflation and asset classes..."):
                report = market_data.refresh_all(
                    conn, market_data.get_provider(), inflation.get_fetcher(), force=True
                )
            st.session_state["refresh_problems"] = report.problems
        except Exception as exc:  # show a readable message, never a stack trace
            st.session_state["refresh_problems"] = [f"Refresh failed: {exc}"]
        st.rerun()

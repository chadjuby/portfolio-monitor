"""Analysis page: ratings table, run the LLM review, and past analyses."""

from __future__ import annotations

import json
import sqlite3

import pandas as pd
import streamlit as st

from portfolio import llm, rating, store
from portfolio.metrics import MetricValue, SecurityMetrics, load_security_metrics

RATING_ORDER = {label: i for i, label in enumerate(rating.ALL_RATINGS)}


def render() -> None:
    st.title("Analysis")
    conn = store.connect()
    try:
        positions = store.current_positions(conn)
        if positions.empty:
            st.info("No data loaded yet. Upload a positions file on the Positions page first.")
            return
        metrics = load_security_metrics(conn)
        flash = st.session_state.pop("analysis_flash", None)
        if flash:
            st.success(flash)
        _render_ratings(positions, metrics)
        st.divider()
        _render_run(conn, metrics)
        st.divider()
        _render_past(conn)
    finally:
        conn.close()


# ---------------------------------------------------------------- ratings table


def _pct(value: MetricValue, *, signed: bool = True) -> str:
    if not value.ok:
        return value.label
    return f"{value.value * 100:+.2f}%" if signed else f"{value.value * 100:.2f}%"


def _ratings_frame(positions: pd.DataFrame, metrics: dict[str, SecurityMetrics]) -> pd.DataFrame:
    held = positions[positions["asset_class"] != "cash"]  # cash is never rated or analyzed
    rows = []
    for symbol, group in held.groupby("symbol"):
        m = metrics[symbol]
        result = rating.rate(m)
        closed = not (group["status"] == "open").any()
        long = m.windows[result.long_window] if result.long_window else None
        rows.append(
            {
                "Security": f"{symbol} - {group['description'].iloc[0]}" + (" (closed)" if closed else ""),
                "Asset class": group["asset_class"].iloc[0],
                "Rating": result.label,
                "Why": result.reason,
                "6-month return": _pct(m.windows["6M"].total_return),
                "Long window": long.window.label if long else "-",
                "Long-window return (annualized)": _pct(long.annualized_return) if long else "-",
                "Inflation (annualized)": _pct(long.inflation_annualized) if long else "-",
                "Volatility (1 yr)": _pct(m.volatility_1y, signed=False),
                "Max drawdown (5 yr)": _pct(m.max_drawdown_5y, signed=False),
                "Prices through": m.last_date.isoformat() if m.last_date else "No market data",
                "_order": (closed, RATING_ORDER[result.label], symbol),
            }
        )
    rows.sort(key=lambda r: r.pop("_order"))  # open before closed, then by rating, then symbol
    return pd.DataFrame(rows)


def _render_ratings(positions: pd.DataFrame, metrics: dict[str, SecurityMetrics]) -> None:
    st.subheader("Ratings")
    frame = _ratings_frame(positions, metrics)
    if frame.empty:
        st.info("There are no non-cash securities to rate.")
        return
    st.caption(
        "Ratings are computed by fixed rules in Python and compare each security with inflation "
        "over 6 months and over the longest long window available (10, else 5, else 1 year). "
        "Cash is not rated."
    )
    held_symbols = set(positions.loc[positions["asset_class"] != "cash", "symbol"])
    stale = [s for s in held_symbols if metrics[s].stale]
    if stale:
        st.warning(
            "Some prices are out of date, so these figures use the last cached data: "
            + ", ".join(sorted(stale)) + ". Use \"Refresh market data\" in Settings to update them."
        )
    st.dataframe(frame, hide_index=True, width="stretch")


# ---------------------------------------------------------------- run analysis


def _render_run(conn: sqlite3.Connection, metrics: dict[str, SecurityMetrics]) -> None:
    st.subheader("Written review")
    config = llm.load_config(conn, st.session_state.get(llm.SESSION_KEY_NAME, ""))
    problems = config.problems(need_model=True)
    st.caption(
        "The model explains the numbers above; it never calculates them. Account numbers are "
        "never sent. "
        + (f"Using model {config.model} at {config.base_url}." if not problems else "")
    )
    if problems:
        st.warning(
            "The LLM is not ready: " + " ".join(problems) + " Fix this on the Settings page."
        )

    if st.button("Run analysis", type="primary", disabled=bool(problems)):
        try:
            with st.spinner("Asking the model for a review. This can take a minute or more..."):
                llm.run_analysis(conn, config, metrics)
        except llm.AnalysisUnavailable as exc:
            st.warning(str(exc))
        except llm.LLMError as exc:
            st.error(str(exc))
        else:
            st.session_state["analysis_flash"] = "Analysis complete and saved."
            st.rerun()


# ---------------------------------------------------------------- past analyses


def _render_past(conn: sqlite3.Connection) -> None:
    st.subheader("Past analyses")
    records = llm.list_analyses(conn)
    if not records:
        st.caption("No analyses yet. Click \"Run analysis\" to create one.")
        return
    for i, record in enumerate(records):
        title = f"{record.created_at:%Y-%m-%d %H:%M} - data as of {record.as_of_date} - {record.model}"
        if i == 0:  # the newest is shown in full, with the input in an expander under it
            st.markdown(f"**{title}** (latest)")
            _show_review(record)
            with st.expander("Input sent to the model"):
                st.json(json.loads(record.input_json), expanded=False)
        else:  # older ones are collapsed; Streamlit cannot nest expanders, so use tabs inside
            with st.expander(title):
                review_tab, input_tab = st.tabs(["Review", "Input sent to the model"])
                with review_tab:
                    _show_review(record)
                with input_tab:
                    st.json(json.loads(record.input_json), expanded=False)


def _show_review(record: llm.AnalysisRecord) -> None:
    st.markdown(record.display_text)
    if record.display_text != record.response_text.rstrip():
        st.caption(
            "The model did not end with the informational-only statement, so it was added here. "
            "The saved response is unchanged."
        )
    st.caption(f"Endpoint: {record.endpoint}")

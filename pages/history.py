"""History page: growth of $10,000 against SPY, DIA and inflation, plus a metrics table."""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from portfolio import inflation, market_data, store
from portfolio.metrics import (
    WINDOW_BY_KEY,
    MetricValue,
    SecurityMetrics,
    cpi_growth_of_10000,
    growth_of_10000,
    load_security_metrics,
)

WINDOW_CHOICES = {"6 months": "6M", "1 year": "1Y", "5 years": "5Y", "10 years": "10Y"}


def render() -> None:
    st.title("History")
    conn = store.connect()
    try:
        positions = store.current_positions(conn)
        invested = positions[positions["asset_class"] != "cash"]
        if invested.empty:
            st.info("No data loaded yet. Upload a positions file on the Positions page first.")
            return
        _render(conn, invested)
    finally:
        conn.close()


def _render(conn, invested: pd.DataFrame) -> None:
    # One entry per security. A security is "closed" only if every position in it is closed.
    securities = (
        invested.groupby("symbol")
        .agg(description=("description", "first"), open_count=("status", lambda s: (s == "open").sum()))
        .reset_index()
    )
    labels = {
        r.symbol: f"{r.symbol} - {r.description}" + ("" if r.open_count else " (closed)")
        for r in securities.itertuples()
    }
    default = list(securities.loc[securities["open_count"] > 0, "symbol"])[:3]

    left, right = st.columns([3, 2])
    chosen = left.multiselect(
        "Securities", list(labels), default=default, format_func=labels.get
    )
    window_label = right.radio("Window", list(WINDOW_CHOICES), index=1, horizontal=True)
    window = WINDOW_BY_KEY[WINDOW_CHOICES[window_label]]
    show_spy = st.checkbox("S&P 500 (SPY)", value=True)
    show_dia = st.checkbox("Dow Jones (DIA)", value=True)
    show_cpi = st.checkbox("Inflation (CPI)", value=True)

    if not chosen:
        st.info("Choose at least one security.")
        return

    metrics = load_security_metrics(conn)
    _render_freshness(conn, chosen, metrics)

    st.subheader(f"Growth of $10,000 over {window_label}")
    _render_chart(conn, chosen, labels, window.months, show_spy, show_dia, show_cpi)

    st.subheader(f"Metrics over {window_label}")
    _render_table(chosen, labels, metrics, window.key)


# ---------------------------------------------------------------- freshness


def _render_freshness(conn, chosen: list[str], metrics: dict[str, SecurityMetrics]) -> None:
    missing = [s for s in chosen if metrics[s].status == "no_data"]
    if missing:
        st.warning(
            "No market data for " + ", ".join(missing) + ". Their metrics show \"No market data\". "
            "Try \"Refresh market data\" in Settings."
        )
    stale = [metrics[s] for s in chosen if metrics[s].stale]
    if stale:
        details = ", ".join(
            f"{m.symbol} (prices through {m.last_date}, updated "
            f"{m.last_updated:%Y-%m-%d %H:%M})" if m.last_updated else f"{m.symbol}"
            for m in stale
        )
        st.warning(
            "Some prices are out of date, so these figures use the last cached data: "
            f"{details}. Use \"Refresh market data\" in Settings to update them."
        )
    if not len(inflation.cpi_series(conn)):
        st.warning("Inflation data is not loaded, so inflation and real return show \"Data unavailable\".")


# ---------------------------------------------------------------- chart


def _render_chart(conn, chosen, labels, months, show_spy, show_dia, show_cpi) -> None:
    fig = go.Figure()
    skipped = []
    for symbol in chosen:
        growth = growth_of_10000(market_data.price_series(conn, symbol), months)
        if growth is None:
            skipped.append(symbol)
            continue
        fig.add_trace(go.Scatter(x=growth.index, y=growth.values, mode="lines", name=symbol))

    benchmarks = []
    if show_spy:
        benchmarks.append(("SPY", "S&P 500 (SPY)", "dash"))
    if show_dia:
        benchmarks.append(("DIA", "Dow Jones (DIA)", "dashdot"))
    for symbol, name, dash in benchmarks:
        growth = growth_of_10000(market_data.price_series(conn, symbol), months)
        if growth is None:
            st.caption(f"{name} is not shown: not enough cached history for this window.")
            continue
        fig.add_trace(
            go.Scatter(x=growth.index, y=growth.values, mode="lines", name=name,
                       line={"dash": dash, "color": "#6b7280"})
        )
    if show_cpi:
        growth = cpi_growth_of_10000(inflation.cpi_series(conn), months)
        if growth is None:
            st.caption("Inflation is not shown: CPI data is not available for this window.")
        else:
            fig.add_trace(
                go.Scatter(x=growth.index, y=growth.values, mode="lines+markers",
                           name="Inflation (CPI)", line={"dash": "dot", "color": "#b45309"})
            )

    if skipped:
        st.info(
            "Not enough price history for this window: " + ", ".join(skipped)
            + ". They are left off the chart."
        )
    if not fig.data:
        st.info("There is nothing to chart for this selection.")
        return
    fig.update_layout(
        yaxis_title="Value of $10,000", xaxis_title=None, hovermode="x unified",
        legend={"orientation": "h", "y": -0.2}, margin={"l": 10, "r": 10, "t": 10, "b": 10},
    )
    st.plotly_chart(fig, width="stretch")
    st.caption(
        "Prices are adjusted closes (dividends and splits included). The inflation line covers "
        "the same number of months as the inflation metric and ends at the latest CPI month."
    )


# ---------------------------------------------------------------- table


def _pct(value: MetricValue, *, signed: bool = True) -> str:
    if not value.ok:
        return value.label
    return f"{value.value * 100:+.2f}%" if signed else f"{value.value * 100:.2f}%"


def _points(value: MetricValue) -> str:
    return value.label if not value.ok else f"{value.value * 100:+.2f} pts"


def _render_table(chosen, labels, metrics, window_key: str) -> None:
    rows = []
    for symbol in chosen:
        m = metrics[symbol]
        w = m.windows[window_key]
        rows.append(
            {
                "Security": labels[symbol],
                "Prices through": m.last_date.isoformat() if m.last_date else "No market data",
                "Total return": _pct(w.total_return),
                "Annualized return": _pct(w.annualized_return),
                "Inflation": _pct(w.inflation),
                "Real return": _pct(w.real_return),
                "vs. S&P 500": _points(w.vs_sp500),
                "vs. DJIA": _points(w.vs_djia),
                "Volatility (1 yr)": _pct(m.volatility_1y, signed=False),
                "Volatility (5 yr)": _pct(m.volatility_5y, signed=False),
                "Max drawdown (5 yr)": _pct(m.max_drawdown_5y, signed=False),
            }
        )
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    st.caption(
        "For 1 year and longer, inflation, real return and the benchmark comparisons use "
        "annualized figures. For 6 months they use total figures. Bond funds are compared with "
        "inflation only. Volatility is the annualized standard deviation of daily returns."
    )

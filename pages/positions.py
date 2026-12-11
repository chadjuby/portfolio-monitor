"""Positions page: upload, validation report, import, and the positions grid."""

from __future__ import annotations

import sqlite3

import pandas as pd
import streamlit as st

from portfolio import market_data, store
from portfolio.metrics import position_totals, unrealized_gain
from portfolio.validation import ValidationReport, validate_file

NOT_AVAILABLE = "Not available"
MUTED = "color: #8a8f98; font-style: italic"


def render() -> None:
    st.title("Positions")
    conn = store.connect()
    try:
        has_data = not store.current_positions(conn).empty
        uploaded = st.file_uploader("Upload a positions CSV", type=["csv"])
        if uploaded is not None:
            _render_upload(conn, uploaded.getvalue(), uploaded.name)
        elif not has_data:
            st.info("No data loaded yet. Upload a positions file on the Positions page first.")
        _render_grid(conn)
    finally:
        conn.close()


# ---------------------------------------------------------------- upload and import


def _render_upload(conn: sqlite3.Connection, content: bytes, name: str) -> None:
    lookup = st.session_state.get("symbol_lookup")
    if lookup is None:
        lookup = market_data.SymbolLookup(market_data.get_provider())
        st.session_state["symbol_lookup"] = lookup
    lookup.known = market_data.cached_symbols(conn)
    with st.spinner("Checking symbols against market data..."):
        report = validate_file(content, name, symbol_checker=lookup)

    if report.file_error:
        st.error(f"This file cannot be imported. {report.file_error}")
        if report.findings and report.parsed is not None:
            st.dataframe(pd.DataFrame(report.to_table()), hide_index=True, width="stretch")
        st.button("Import 0 valid rows", disabled=True, help="The file has a file-level error.")
        return

    st.subheader("Validation report")
    unreachable = sorted(
        {r.symbol for r in report.parsed.rows if r.symbol in lookup.errors}
    )
    if unreachable:
        st.warning(
            "Market data could not be reached for " + ", ".join(unreachable) + ". "
            "Those symbols are reported as not found below. This does not stop the import."
        )
    if report.findings:
        errors = sum(1 for f in report.findings if f.severity == "Error")
        warnings = len(report.findings) - errors
        st.caption(f"{errors} error(s), {warnings} warning(s).")
        st.dataframe(pd.DataFrame(report.to_table()), hide_index=True, width="stretch")
    else:
        st.success("No problems found.")

    imported = st.session_state.setdefault("imported_files", {})
    file_hash = report.parsed.file_hash
    if file_hash in imported:
        _show_result(*imported[file_hash])
        return

    checks = store.check_snapshot(conn, report)
    allow_older = allow_duplicate = False
    if checks.older_than:
        st.warning(
            f"This file's as-of date ({checks.as_of_date:%b %d, %Y}) is older than the latest "
            f"stored snapshot ({checks.older_than:%b %d, %Y}). If you store it, open and "
            "closed positions will not change."
        )
        allow_older = st.checkbox("Store this older snapshot anyway")
    if checks.duplicate_of:
        st.warning(f"This file's content is identical to snapshot #{checks.duplicate_of}.")
        allow_duplicate = st.checkbox("Store a duplicate snapshot anyway")

    blocked = (
        report.n_valid == 0
        or (checks.older_than is not None and not allow_older)
        or (checks.duplicate_of is not None and not allow_duplicate)
    )
    help_text = None
    if report.n_valid == 0:
        help_text = "No valid rows. Importing would close every open position."
    elif blocked:
        help_text = "Confirm the warning above to enable importing."

    if st.button(
        f"Import {report.n_valid} valid rows",
        type="primary",
        disabled=blocked,
        help=help_text,
    ):
        _do_import(conn, report, allow_older, allow_duplicate, imported)


def _do_import(conn, report: ValidationReport, allow_older, allow_duplicate, imported) -> None:
    try:
        result = store.import_snapshot(
            conn, report, allow_older=allow_older, allow_duplicate=allow_duplicate
        )
    except (store.ImportBlocked, store.ConfirmationRequired) as exc:
        st.error(str(exc))
        return
    except sqlite3.Error as exc:
        st.error(f"The snapshot could not be saved, and nothing was changed. ({exc})")
        return
    problems = _refresh_market_data(conn)
    imported[report.parsed.file_hash] = (result, problems)
    st.rerun()


def _refresh_market_data(conn: sqlite3.Connection) -> list[str]:
    """Update prices, CPI and asset classes after an import. The import is already saved,
    so a failure here only produces warnings."""
    try:
        with st.spinner("Updating market data and asset classes..."):
            report = market_data.refresh_all(conn, market_data.get_provider())
    except Exception as exc:  # never show a stack trace; the import itself succeeded
        return [f"Market data could not be updated: {exc}"]
    return report.problems


def _fmt_key(key: store.Key) -> str:
    return f"{key[1]} in …{key[0][-4:]}"


def _show_result(result: store.ImportResult, problems: list[str]) -> None:
    st.success(
        f"Imported snapshot #{result.snapshot_id} (as of {result.as_of_date:%b %d, %Y}): "
        f"{result.rows_imported} rows stored, {result.rows_skipped} skipped."
    )
    if problems:
        st.warning(
            "The snapshot was saved, but some market data could not be updated. Affected "
            "metrics will show \"Data unavailable\" and the last cached data is kept:\n\n"
            + "\n".join(f"- {p}" for p in problems)
        )
    if not result.status_applied:
        st.info("Stored as an older snapshot. Open and closed positions were not changed.")
        return
    lines = []
    if result.opened:
        lines.append("**Opened:** " + ", ".join(_fmt_key(k) for k in result.opened))
    if result.closed:
        lines.append("**Closed:** " + ", ".join(_fmt_key(k) for k in result.closed))
    if result.reopened:
        lines.append("**Reopened:** " + ", ".join(_fmt_key(k) for k in result.reopened))
    if result.quantity_changed:
        lines.append(
            "**Quantity changed:** "
            + ", ".join(f"{_fmt_key(k)} ({old:g} to {new:g})" for k, old, new in result.quantity_changed)
        )
    if result.cash_updated:
        lines.append("**Cash updated:** " + ", ".join(_fmt_key(k) for k in result.cash_updated))
    lines.append(f"**Unchanged:** {result.unchanged}")
    st.markdown("\n\n".join(lines))


# ---------------------------------------------------------------- grid


def _money(value) -> str:
    return NOT_AVAILABLE if pd.isna(value) else f"${value:,.2f}"


def _signed_money(value: float) -> str:
    return f"{'+' if value >= 0 else '-'}${abs(value):,.2f}"


def _percent(value) -> str:
    return NOT_AVAILABLE if value is None or pd.isna(value) else f"{value:+.2f}%"


def _quantity(value) -> str:
    return "" if pd.isna(value) else f"{value:,.4f}".rstrip("0").rstrip(".")


def _price(value) -> str:
    """Up to 4 decimals, but never fewer than 2."""
    if pd.isna(value):
        return ""
    whole, frac = f"{value:,.4f}".split(".")
    return f"${whole}.{frac.rstrip('0').ljust(2, '0')}"


def _grid_frame(positions: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for p in positions.itertuples():
        cash = p.asset_class == "cash"
        gain = None if cash else unrealized_gain(p.current_value, p.cost_basis_total)
        rows.append(
            {
                "Account": p.account_name,
                "Account #": f"…{p.account_number[-4:]}",
                "Symbol": p.symbol,
                "Description": p.description,
                "Asset class": p.asset_class,
                "Quantity": _quantity(p.quantity),
                "Last price": _price(p.last_price),
                "Current value": _money(p.current_value),
                "Cost basis total": "" if cash else _money(p.cost_basis_total),
                "Unrealized gain ($)": "" if cash else (NOT_AVAILABLE if gain is None else _signed_money(gain.dollars)),
                "Unrealized gain (%)": "" if cash else (NOT_AVAILABLE if gain is None else _percent(gain.percent)),
                "Status": p.status.capitalize(),
                "Values as of": p.values_as_of,
                "Closed as of": p.closed_as_of or "",
            }
        )
    return pd.DataFrame(rows)


def _style_closed(frame: pd.DataFrame):
    return frame.style.apply(
        lambda row: [MUTED if row["Status"] == "Closed" else ""] * len(row), axis=1
    )


def _render_grid(conn: sqlite3.Connection) -> None:
    positions = store.current_positions(conn)
    if positions.empty:
        return

    st.divider()
    totals = position_totals(positions)
    st.subheader("Portfolio total (open positions)")
    cols = st.columns(4)
    cols[0].metric("Total value", _money(totals.total_value))
    cols[1].metric("Cash", _money(totals.cash))
    cols[2].metric("Cost basis", _money(totals.cost_basis))
    cols[3].metric(
        "Unrealized gain",
        _signed_money(totals.unrealized_gain),
        _percent(totals.unrealized_gain_percent) if totals.unrealized_gain_percent is not None else None,
    )
    st.caption("Unrealized gain is since purchase (purchase date not in file).")
    if totals.positions_missing_cost_basis:
        st.caption(
            f"{totals.positions_missing_cost_basis} open position(s) have no cost basis and are "
            "left out of the cost basis and gain figures."
        )

    st.subheader("By account")
    summary = []
    for (number, name), group in positions.groupby(["account_number", "account_name"], sort=True):
        t = position_totals(group)
        if t.open_positions == 0:
            continue
        summary.append(
            {
                "Account": name,
                "Account #": f"…{number[-4:]}",
                "Total value": _money(t.total_value),
                "Cash": _money(t.cash),
                "Cost basis": _money(t.cost_basis),
                "Unrealized gain ($)": _signed_money(t.unrealized_gain),
                "Unrealized gain (%)": _percent(t.unrealized_gain_percent),
            }
        )
    st.dataframe(pd.DataFrame(summary), hide_index=True, width="stretch")

    st.subheader("Positions")
    choice = st.radio("Show", ["Open", "Closed", "All"], horizontal=True)
    shown = positions if choice == "All" else positions[positions["status"] == choice.lower()]
    if shown.empty:
        st.info(f"No {choice.lower()} positions.")
        return
    st.dataframe(_style_closed(_grid_frame(shown)), hide_index=True, width="stretch")
    if choice != "Open":
        st.caption("Closed positions are muted. Their values are the last known values, as of the date shown.")

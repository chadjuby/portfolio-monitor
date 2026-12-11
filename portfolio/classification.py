"""Asset class rules and user overrides (SPEC section 7).

- cash:   money market rows (set when the file is imported)
- bond:   the fund category contains "Bond"
- equity: everything else, including target-date funds
A user override is stored with the security and always wins over the automatic rule.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

import pandas as pd

from portfolio.market_data import MarketDataError, PriceProvider

ASSET_CLASSES = ("equity", "bond", "cash")


def classify_category(category: str | None) -> str:
    """Automatic rule for a non-cash security."""
    return "bond" if category and "bond" in category.lower() else "equity"


@dataclass
class ClassificationResult:
    changed: dict[str, str] = field(default_factory=dict)  # symbol -> new class
    failed: dict[str, str] = field(default_factory=dict)  # symbol -> error message
    skipped_overrides: list[str] = field(default_factory=list)


def refresh_asset_classes(conn: sqlite3.Connection, provider: PriceProvider) -> ClassificationResult:
    """Classify every non-cash, non-overridden security from its fund category.

    If a lookup fails, the security keeps its current class and the failure is reported.
    """
    result = ClassificationResult()
    rows = conn.execute(
        "SELECT symbol, asset_class, asset_class_user_set FROM securities ORDER BY symbol"
    ).fetchall()
    for row in rows:
        if row["asset_class_user_set"]:
            result.skipped_overrides.append(row["symbol"])
            continue
        if row["asset_class"] == "cash":
            continue
        try:
            new_class = classify_category(provider.fund_category(row["symbol"]))
        except MarketDataError as exc:
            result.failed[row["symbol"]] = str(exc)
            continue
        if new_class != row["asset_class"]:
            with conn:
                conn.execute(
                    "UPDATE securities SET asset_class = ? WHERE symbol = ?",
                    (new_class, row["symbol"]),
                )
            result.changed[row["symbol"]] = new_class
    return result


def set_override(conn: sqlite3.Connection, symbol: str, asset_class: str) -> None:
    """Pin a security's asset class. Wins over the automatic rule, including on later uploads."""
    if asset_class not in ASSET_CLASSES:
        raise ValueError(f"Asset class must be one of {', '.join(ASSET_CLASSES)}.")
    with conn:
        cursor = conn.execute(
            "UPDATE securities SET asset_class = ?, asset_class_user_set = 1 WHERE symbol = ?",
            (asset_class, symbol),
        )
    if cursor.rowcount == 0:
        raise ValueError(f"Unknown security: {symbol}")


def clear_override(
    conn: sqlite3.Connection, symbol: str, provider: PriceProvider | None = None
) -> str:
    """Remove an override and go back to the automatic rule. Returns the resulting class.

    With a provider, the class comes from the fund category. Without one (or if the lookup
    fails), money market funds go back to cash and everything else to equity until the
    next market data refresh.
    """
    row = conn.execute(
        "SELECT description FROM securities WHERE symbol = ?", (symbol,)
    ).fetchone()
    if row is None:
        raise ValueError(f"Unknown security: {symbol}")
    new_class = "cash" if "MONEY MARKET" in row["description"].upper() else None
    if new_class is None:
        try:
            new_class = classify_category(provider.fund_category(symbol)) if provider else "equity"
        except MarketDataError:
            new_class = "equity"
    with conn:
        conn.execute(
            "UPDATE securities SET asset_class = ?, asset_class_user_set = 0 WHERE symbol = ?",
            (new_class, symbol),
        )
    return new_class


def list_securities(conn: sqlite3.Connection) -> pd.DataFrame:
    """Every security with its asset class and whether the user set it."""
    return pd.read_sql_query(
        "SELECT symbol, description, asset_class, asset_class_user_set AS user_set"
        " FROM securities ORDER BY symbol",
        conn,
    )

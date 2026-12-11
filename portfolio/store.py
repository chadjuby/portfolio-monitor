"""SQLite schema, snapshots and the open/closed position update (SPEC section 6)."""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd

from portfolio.validation import ValidationReport

DEFAULT_DB_PATH = Path("data") / "portfolio.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of_date TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    rows_total INTEGER NOT NULL,
    rows_imported INTEGER NOT NULL,
    rows_skipped INTEGER NOT NULL,
    as_of_assumed INTEGER NOT NULL DEFAULT 0,   -- 1 when the file had no Date downloaded line
    status_applied INTEGER NOT NULL DEFAULT 1   -- 0 when stored as an older snapshot
);
CREATE TABLE IF NOT EXISTS accounts (
    account_number TEXT PRIMARY KEY,
    account_name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS securities (
    symbol TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    asset_class TEXT NOT NULL CHECK (asset_class IN ('equity', 'bond', 'cash')),
    asset_class_user_set INTEGER NOT NULL DEFAULT 0,
    first_trade_date TEXT
);
CREATE TABLE IF NOT EXISTS positions (
    account_number TEXT NOT NULL REFERENCES accounts(account_number),
    symbol TEXT NOT NULL REFERENCES securities(symbol),
    status TEXT NOT NULL CHECK (status IN ('open', 'closed')),
    first_seen_as_of TEXT NOT NULL,
    last_seen_as_of TEXT NOT NULL,
    closed_as_of TEXT,
    PRIMARY KEY (account_number, symbol)
);
CREATE TABLE IF NOT EXISTS position_snapshots (
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
    account_number TEXT NOT NULL,
    symbol TEXT NOT NULL,
    quantity REAL,
    last_price REAL,
    current_value REAL,
    cost_basis_total REAL,
    average_cost_basis REAL,
    PRIMARY KEY (snapshot_id, account_number, symbol)
);
CREATE TABLE IF NOT EXISTS price_history (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    adjusted_close REAL NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (symbol, date)
);
CREATE TABLE IF NOT EXISTS cpi (
    month TEXT PRIMARY KEY,
    value REAL NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
    created_at TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    model TEXT NOT NULL,
    input_json TEXT NOT NULL,
    response_text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

Key = tuple[str, str]  # (account number, symbol)


class ImportBlocked(ValueError):
    """The file cannot be stored (file-level error, or no valid rows)."""


class ConfirmationRequired(Exception):
    """The snapshot needs the user's confirmation before it is stored."""

    def __init__(self, checks: SnapshotChecks):
        super().__init__("This snapshot needs confirmation before it can be stored.")
        self.checks = checks


@dataclass
class SnapshotChecks:
    as_of_date: date
    older_than: date | None = None  # latest stored as-of date, when the new file is older
    duplicate_of: int | None = None  # id of an existing snapshot with identical content

    @property
    def needs_confirmation(self) -> bool:
        return self.older_than is not None or self.duplicate_of is not None


@dataclass
class ImportResult:
    snapshot_id: int
    as_of_date: date
    status_applied: bool
    rows_imported: int
    rows_skipped: int
    opened: list[Key] = field(default_factory=list)
    closed: list[Key] = field(default_factory=list)
    reopened: list[Key] = field(default_factory=list)
    quantity_changed: list[tuple[Key, float, float]] = field(default_factory=list)
    cash_updated: list[Key] = field(default_factory=list)
    unchanged: int = 0


def db_path() -> Path:
    """The database file. PORTFOLIO_DB overrides the default (used by tests)."""
    override = os.environ.get("PORTFOLIO_DB")
    return Path(override) if override else DEFAULT_DB_PATH


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open the database, creating the file and schema when needed."""
    target = Path(path) if path is not None else db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def _num(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _effective_as_of(report: ValidationReport, uploaded_at: datetime) -> date:
    return report.as_of_date or uploaded_at.date()


def check_snapshot(
    conn: sqlite3.Connection, report: ValidationReport, uploaded_at: datetime | None = None
) -> SnapshotChecks:
    """The two database-level checks from SPEC section 5."""
    uploaded_at = uploaded_at or datetime.now()
    as_of = _effective_as_of(report, uploaded_at)
    checks = SnapshotChecks(as_of_date=as_of)

    latest = conn.execute("SELECT MAX(as_of_date) FROM snapshots").fetchone()[0]
    if latest is not None and as_of.isoformat() < latest:
        checks.older_than = date.fromisoformat(latest)

    if report.parsed is not None:
        dup = conn.execute(
            "SELECT id FROM snapshots WHERE file_hash = ? ORDER BY id LIMIT 1",
            (report.parsed.file_hash,),
        ).fetchone()
        if dup is not None:
            checks.duplicate_of = dup["id"]
    return checks


_LATEST_ROWS_SQL = """
SELECT account_number, symbol, quantity, last_price, current_value,
       cost_basis_total, average_cost_basis, snapshot_id, as_of_date
FROM (
    SELECT ps.*, s.as_of_date,
           ROW_NUMBER() OVER (
               PARTITION BY ps.account_number, ps.symbol
               ORDER BY s.as_of_date DESC, s.id DESC
           ) AS rn
    FROM position_snapshots ps
    JOIN snapshots s ON s.id = ps.snapshot_id
)
WHERE rn = 1
"""


def import_snapshot(
    conn: sqlite3.Connection,
    report: ValidationReport,
    *,
    uploaded_at: datetime | None = None,
    allow_older: bool = False,
    allow_duplicate: bool = False,
) -> ImportResult:
    """Store a validated file as a snapshot and update open/closed positions.

    Everything happens in one transaction: on any failure nothing is saved.
    """
    if report.file_error or report.parsed is None:
        raise ImportBlocked(report.file_error or "There is no parsed file to import.")
    if not report.valid_rows:
        raise ImportBlocked("There are no valid rows to import.")

    uploaded_at = uploaded_at or datetime.now()
    checks = check_snapshot(conn, report, uploaded_at)
    if (checks.older_than and not allow_older) or (checks.duplicate_of and not allow_duplicate):
        raise ConfirmationRequired(checks)

    as_of = checks.as_of_date.isoformat()
    status_applied = checks.older_than is None
    rows = report.valid_rows
    result = ImportResult(
        snapshot_id=0,
        as_of_date=checks.as_of_date,
        status_applied=status_applied,
        rows_imported=len(rows),
        rows_skipped=len(report.parsed.rows) - len(rows),
    )

    with conn:  # commits on success, rolls back on any exception
        previous = {
            (r["account_number"], r["symbol"]): r for r in conn.execute(_LATEST_ROWS_SQL)
        }
        existing = {
            (r["account_number"], r["symbol"]): r["status"]
            for r in conn.execute("SELECT account_number, symbol, status FROM positions")
        }

        cursor = conn.execute(
            "INSERT INTO snapshots (as_of_date, uploaded_at, file_name, file_hash, rows_total,"
            " rows_imported, rows_skipped, as_of_assumed, status_applied)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                as_of,
                uploaded_at.isoformat(timespec="seconds"),
                report.parsed.file_name,
                report.parsed.file_hash,
                len(report.parsed.rows),
                result.rows_imported,
                result.rows_skipped,
                int(report.as_of_date is None),
                int(status_applied),
            ),
        )
        result.snapshot_id = cursor.lastrowid

        for row in rows:
            if status_applied:
                conn.execute(
                    "INSERT INTO accounts (account_number, account_name) VALUES (?, ?)"
                    " ON CONFLICT(account_number) DO UPDATE SET account_name = excluded.account_name",
                    (row.account_number, row.account_name),
                )
                conn.execute(
                    "INSERT INTO securities (symbol, description, asset_class) VALUES (?, ?, ?)"
                    " ON CONFLICT(symbol) DO UPDATE SET description = excluded.description,"
                    " asset_class = CASE WHEN excluded.asset_class = 'cash'"
                    "   AND asset_class_user_set = 0 THEN 'cash' ELSE asset_class END",
                    (row.symbol, row.description, "cash" if row.is_cash else "equity"),
                )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO accounts (account_number, account_name) VALUES (?, ?)",
                    (row.account_number, row.account_name),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO securities (symbol, description, asset_class)"
                    " VALUES (?, ?, ?)",
                    (row.symbol, row.description, "cash" if row.is_cash else "equity"),
                )
            conn.execute(
                "INSERT INTO position_snapshots (snapshot_id, account_number, symbol, quantity,"
                " last_price, current_value, cost_basis_total, average_cost_basis)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    result.snapshot_id,
                    row.account_number,
                    row.symbol,
                    _num(row.quantity),
                    _num(row.last_price),
                    _num(row.current_value),
                    _num(row.cost_basis_total),
                    _num(row.average_cost_basis),
                ),
            )

        if status_applied:
            _apply_status_update(conn, rows, existing, previous, as_of, result)
    return result


def _apply_status_update(conn, rows, existing, previous, as_of, result: ImportResult) -> None:
    in_file: set[Key] = set()
    for row in rows:
        key = row.key
        in_file.add(key)
        status = existing.get(key)
        if status is None:
            conn.execute(
                "INSERT INTO positions (account_number, symbol, status, first_seen_as_of,"
                " last_seen_as_of) VALUES (?, ?, 'open', ?, ?)",
                (row.account_number, row.symbol, as_of, as_of),
            )
            result.opened.append(key)
        elif status == "closed":
            conn.execute(
                "UPDATE positions SET status = 'open', last_seen_as_of = ?, closed_as_of = NULL"
                " WHERE account_number = ? AND symbol = ?",
                (as_of, row.account_number, row.symbol),
            )
            result.reopened.append(key)
        else:
            conn.execute(
                "UPDATE positions SET last_seen_as_of = ? WHERE account_number = ? AND symbol = ?",
                (as_of, row.account_number, row.symbol),
            )
            old = previous.get(key)
            if row.is_cash:
                changed = old is None or old["current_value"] != _num(row.current_value)
                if changed:
                    result.cash_updated.append(key)
                else:
                    result.unchanged += 1
            elif old is not None and old["quantity"] != _num(row.quantity):
                result.quantity_changed.append((key, old["quantity"], _num(row.quantity)))
            else:
                result.unchanged += 1

    for key, status in existing.items():
        if status == "open" and key not in in_file:
            conn.execute(
                "UPDATE positions SET status = 'closed', closed_as_of = ?"
                " WHERE account_number = ? AND symbol = ?",
                (as_of, *key),
            )
            result.closed.append(key)


def list_snapshots(conn: sqlite3.Connection) -> pd.DataFrame:
    """All snapshots, newest as-of date first."""
    return pd.read_sql_query(
        "SELECT id, as_of_date, uploaded_at, file_name, rows_total, rows_imported, rows_skipped,"
        " as_of_assumed, status_applied FROM snapshots ORDER BY as_of_date DESC, id DESC",
        conn,
    )


def current_positions(conn: sqlite3.Connection) -> pd.DataFrame:
    """One row per position (open and closed) with its latest known values.

    A closed position shows the values from the last snapshot that contained it.
    """
    return pd.read_sql_query(
        f"""
        SELECT p.account_number, a.account_name, p.symbol, sec.description, sec.asset_class,
               lv.quantity, lv.last_price, lv.current_value, lv.cost_basis_total,
               lv.average_cost_basis, p.status, p.first_seen_as_of, p.last_seen_as_of,
               p.closed_as_of, lv.as_of_date AS values_as_of
        FROM positions p
        JOIN accounts a ON a.account_number = p.account_number
        JOIN securities sec ON sec.symbol = p.symbol
        JOIN ({_LATEST_ROWS_SQL}) lv
          ON lv.account_number = p.account_number AND lv.symbol = p.symbol
        ORDER BY a.account_name, p.account_number, (sec.asset_class = 'cash'), p.symbol
        """,
        conn,
    )


# ---------------------------------------------------------------- settings (non-secret only)

_SECRET_WORDS = ("api_key", "apikey", "secret", "password", "token")


def _check_not_secret(key: str) -> None:
    if any(word in key.lower() for word in _SECRET_WORDS):
        raise ValueError(
            f"'{key}' looks like a secret. Secrets are never stored in the database; "
            "use .env or the session-only field in Settings."
        )


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return default if row is None else row["value"]


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Store a non-secret setting. Refuses names that look like secrets."""
    _check_not_secret(key)
    with conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def delete_setting(conn: sqlite3.Connection, key: str) -> None:
    with conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))

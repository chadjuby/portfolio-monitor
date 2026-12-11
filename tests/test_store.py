"""Store tests (SPEC section 14, item 3). Uses only sample_data/."""

from datetime import date, datetime
from pathlib import Path

import pytest

from portfolio import store
from portfolio.validation import validate_file

SAMPLES = Path(__file__).resolve().parent.parent / "sample_data"
T = datetime(2026, 12, 20, 9, 0)


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def sample_text(name: str) -> str:
    return (SAMPLES / name).read_text()


def load(conn, content: str, name: str = "x.csv", **kwargs):
    report = validate_file(content, name)
    assert report.can_import
    return store.import_snapshot(conn, report, uploaded_at=T, **kwargs)


def statuses(conn) -> dict:
    return {
        (r["account_number"], r["symbol"]): r["status"]
        for r in conn.execute("SELECT account_number, symbol, status FROM positions")
    }


@pytest.fixture
def v1_then_v2(conn):
    r1 = load(conn, sample_text("sample_positions_v1.csv"), "v1.csv")
    r2 = load(conn, sample_text("sample_positions_v2_update.csv"), "v2.csv")
    return r1, r2


def test_schema_has_all_tables(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "snapshots", "accounts", "securities", "positions", "position_snapshots",
        "price_history", "cpi", "analyses", "settings",
    } <= names


def test_first_upload_opens_everything(conn):
    r1 = load(conn, sample_text("sample_positions_v1.csv"), "v1.csv")
    assert len(r1.opened) == 22 and not r1.closed
    assert set(statuses(conn).values()) == {"open"}
    assert r1.as_of_date == date(2026, 12, 10)


def test_v1_then_v2_changes(v1_then_v2):
    _, r2 = v1_then_v2
    assert set(r2.closed) == {("Z10000001", "RIVN"), ("200000004", "VXUS")}
    assert r2.opened == [("Z10000001", "AAPL")]
    assert r2.reopened == []
    assert sorted(r2.quantity_changed) == [
        (("100000003", "MSFT"), 35.0, 40.0),
        (("Z10000001", "VTI"), 30.0, 32.0),
    ]
    assert set(r2.cash_updated) == {
        ("Z10000001", "SPAXX"),
        ("100000003", "SPAXX"),
        ("200000004", "FDRXX"),
    }
    # v2 has 21 rows: 1 opened, 2 quantity changes, 3 cash updates, so 15 are unchanged.
    assert r2.unchanged == 15


def test_v1_then_v2_final_statuses(conn, v1_then_v2):
    s = statuses(conn)
    assert sorted(k for k, v in s.items() if v == "closed") == [
        ("200000004", "VXUS"),
        ("Z10000001", "RIVN"),
    ]
    assert sum(1 for v in s.values() if v == "open") == 21
    assert s[("Z10000001", "AAPL")] == "open"
    assert s[("100000003", "AAPL")] == "open"


def test_closed_positions_stay_viewable_with_last_values(conn, v1_then_v2):
    df = store.current_positions(conn)
    assert len(df) == 23
    rivn = df[df["symbol"] == "RIVN"].iloc[0]
    assert rivn["status"] == "closed"
    assert rivn["closed_as_of"] == "2026-12-17"
    assert rivn["values_as_of"] == "2026-12-10"
    assert rivn["quantity"] == 50
    assert rivn["account_name"] == "Individual - TOD"


def test_open_positions_show_latest_values(conn, v1_then_v2):
    df = store.current_positions(conn)
    vti = df[(df["symbol"] == "VTI") & (df["account_number"] == "Z10000001")].iloc[0]
    assert vti["quantity"] == 32 and vti["values_as_of"] == "2026-12-17"


def test_same_fund_in_two_accounts_is_two_positions(conn, v1_then_v2):
    df = store.current_positions(conn)
    fskax = df[df["symbol"] == "FSKAX"]
    assert sorted(fskax["account_number"]) == ["100000002", "100000003", "Z10000001"]
    assert fskax["cost_basis_total"].nunique() == 3


def test_cash_positions_are_cash_class(conn, v1_then_v2):
    df = store.current_positions(conn)
    cash = df[df["asset_class"] == "cash"]
    assert sorted(cash["symbol"]) == ["FDRXX", "SPAXX", "SPAXX", "SPAXX"]
    assert not any("*" in s for s in df["symbol"])


def test_closed_position_reopens(conn, v1_then_v2):
    later = sample_text("sample_positions_v1.csv").replace("Dec-10-2026", "Dec-24-2026")
    r3 = load(conn, later, "v1-again.csv")
    assert set(r3.reopened) == {("Z10000001", "RIVN"), ("200000004", "VXUS")}
    assert statuses(conn)[("Z10000001", "RIVN")] == "open"
    row = conn.execute(
        "SELECT closed_as_of, first_seen_as_of FROM positions WHERE symbol='RIVN'"
    ).fetchone()
    assert row["closed_as_of"] is None and row["first_seen_as_of"] == "2026-12-10"
    # AAPL in Z10000001 is missing from this file, so it closes.
    assert r3.closed == [("Z10000001", "AAPL")]


def test_older_snapshot_needs_confirmation(conn, v1_then_v2):
    report = validate_file(sample_text("sample_positions_v1.csv").replace("Dec-10-2026", "Dec-12-2026"))
    checks = store.check_snapshot(conn, report, T)
    assert checks.older_than == date(2026, 12, 17) and checks.needs_confirmation
    with pytest.raises(store.ConfirmationRequired):
        store.import_snapshot(conn, report, uploaded_at=T)
    assert len(store.list_snapshots(conn)) == 2


def test_confirmed_older_snapshot_keeps_status(conn, v1_then_v2):
    before = statuses(conn)
    text = sample_text("sample_positions_v1.csv").replace("Dec-10-2026", "Dec-12-2026")
    r = load(conn, text, "older.csv", allow_older=True)
    assert r.status_applied is False
    assert not (r.opened or r.closed or r.reopened)
    assert statuses(conn) == before
    snaps = store.list_snapshots(conn)
    assert len(snaps) == 3
    # The newest as-of date still defines current values.
    vti = store.current_positions(conn)
    vti = vti[(vti["symbol"] == "VTI") & (vti["account_number"] == "Z10000001")].iloc[0]
    assert vti["quantity"] == 32


def test_duplicate_file_needs_confirmation(conn):
    text = sample_text("sample_positions_v1.csv")
    load(conn, text, "v1.csv")
    report = validate_file(text, "copy.csv")
    assert store.check_snapshot(conn, report, T).duplicate_of == 1
    with pytest.raises(store.ConfirmationRequired):
        store.import_snapshot(conn, report, uploaded_at=T)
    r = load(conn, text, "copy.csv", allow_duplicate=True)
    assert r.snapshot_id == 2 and not r.closed and not r.opened
    assert len(store.list_snapshots(conn)) == 2


def test_missing_date_uses_upload_time(conn):
    text = sample_text("sample_positions_v1.csv").split("\n\n")[0]
    r = load(conn, text, "nodate.csv")
    assert r.as_of_date == T.date()
    snap = store.list_snapshots(conn).iloc[0]
    assert snap["as_of_assumed"] == 1


def test_invalid_file_imports_only_valid_rows(conn):
    report = validate_file(sample_text("sample_positions_invalid.csv"), "invalid.csv")
    r = store.import_snapshot(conn, report, uploaded_at=T)
    assert r.rows_imported == 20 and r.rows_skipped == 3
    symbols = set(statuses(conn))
    assert ("Z10000001", "FTIHX") not in symbols and ("Z10000001", "VXUS") not in symbols


def test_failed_import_rolls_back(conn):
    report = validate_file(sample_text("sample_positions_v1.csv"), "v1.csv")
    report.valid_rows[-1].symbol = None  # violates NOT NULL partway through the import
    with pytest.raises(Exception):
        store.import_snapshot(conn, report, uploaded_at=T)
    for table in ("snapshots", "positions", "position_snapshots", "accounts", "securities"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_file_error_and_empty_imports_are_blocked(conn):
    with pytest.raises(store.ImportBlocked):
        store.import_snapshot(conn, validate_file("", "empty.csv"))
    header = (
        "Account number,Account name,Symbol,Description,Quantity,Last price,Current value,"
        "Cost basis total,Average cost basis,\nA1,x,VTI,y,0,$1,$1,$1,$1,\n"
    )
    with pytest.raises(store.ImportBlocked, match="No valid rows"):
        store.import_snapshot(conn, validate_file(header))


def test_account_name_and_description_follow_latest_upload(conn):
    load(conn, sample_text("sample_positions_v1.csv"), "v1.csv")
    renamed = sample_text("sample_positions_v2_update.csv").replace("ROTH IRA", "Roth Retirement")
    load(conn, renamed, "v2.csv")
    row = conn.execute("SELECT account_name FROM accounts WHERE account_number='100000003'").fetchone()
    assert row["account_name"] == "Roth Retirement"

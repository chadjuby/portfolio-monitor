"""Asset classification and overrides (SPEC section 7)."""

from datetime import datetime
from pathlib import Path

import pytest

from portfolio import classification as cl
from portfolio import store
from portfolio.validation import validate_file
from tests.fakes import FakeProvider
from tests.test_store import SAMPLES

NOW = datetime(2026, 12, 14, 10, 0)
CATEGORIES = {"FXNAX": "Intermediate Core Bond", "FFFEX": "Target-Date 2030", "VTI": "Large Blend"}


@pytest.fixture
def conn():
    c = store.connect()
    store.import_snapshot(
        c, validate_file((SAMPLES / "sample_positions_v1.csv").read_text()), uploaded_at=NOW
    )
    yield c
    c.close()


def klass(conn, symbol):
    row = conn.execute(
        "SELECT asset_class, asset_class_user_set FROM securities WHERE symbol = ?", (symbol,)
    ).fetchone()
    return row["asset_class"], row["asset_class_user_set"]


@pytest.mark.parametrize(
    "category,expected",
    [
        ("Intermediate Core Bond", "bond"),
        ("Short-Term Bond", "bond"),
        ("corporate bond", "bond"),
        ("Target-Date 2030", "equity"),
        ("Large Blend", "equity"),
        ("", "equity"),
        (None, "equity"),
    ],
)
def test_classify_category(category, expected):
    assert cl.classify_category(category) == expected


def test_refresh_classifies_bonds_and_target_date_funds(conn):
    provider = FakeProvider(categories=CATEGORIES)
    result = cl.refresh_asset_classes(conn, provider)
    assert klass(conn, "FXNAX") == ("bond", 0)
    assert klass(conn, "FFFEX") == ("equity", 0)
    assert klass(conn, "AAPL") == ("equity", 0)  # a stock has no category
    assert result.changed == {"FXNAX": "bond"}


def test_cash_is_never_looked_up_or_changed(conn):
    provider = FakeProvider(categories={"SPAXX": "Intermediate Core Bond"})
    cl.refresh_asset_classes(conn, provider)
    assert klass(conn, "SPAXX") == ("cash", 0)
    assert "SPAXX" not in provider.category_calls and "FDRXX" not in provider.category_calls


def test_override_wins_over_the_automatic_rule(conn):
    cl.set_override(conn, "FXNAX", "equity")
    provider = FakeProvider(categories=CATEGORIES)
    result = cl.refresh_asset_classes(conn, provider)
    assert klass(conn, "FXNAX") == ("equity", 1)
    assert "FXNAX" in result.skipped_overrides and "FXNAX" not in provider.category_calls


def test_override_survives_a_later_upload(conn):
    cl.set_override(conn, "FSKAX", "bond")
    cl.set_override(conn, "SPAXX", "equity")
    store.import_snapshot(
        conn, validate_file((SAMPLES / "sample_positions_v2_update.csv").read_text()), uploaded_at=NOW
    )
    assert klass(conn, "FSKAX") == ("bond", 1)
    assert klass(conn, "SPAXX") == ("equity", 1)  # even a cash row keeps the user's choice


def test_classification_survives_a_later_upload_without_override(conn):
    cl.refresh_asset_classes(conn, FakeProvider(categories=CATEGORIES))
    store.import_snapshot(
        conn, validate_file((SAMPLES / "sample_positions_v2_update.csv").read_text()), uploaded_at=NOW
    )
    assert klass(conn, "FXNAX") == ("bond", 0)


def test_failed_lookup_keeps_current_class_and_reports(conn):
    cl.refresh_asset_classes(conn, FakeProvider(categories=CATEGORIES))
    result = cl.refresh_asset_classes(conn, FakeProvider(fail={"FXNAX"}, categories={}))
    assert klass(conn, "FXNAX") == ("bond", 0)
    assert list(result.failed) == ["FXNAX"] and "network down" in result.failed["FXNAX"]
    assert klass(conn, "FFFEX") == ("equity", 0)


def test_clear_override_returns_to_the_automatic_rule(conn):
    cl.set_override(conn, "FXNAX", "equity")
    assert cl.clear_override(conn, "FXNAX", FakeProvider(categories=CATEGORIES)) == "bond"
    assert klass(conn, "FXNAX") == ("bond", 0)


def test_clear_override_without_provider_falls_back_safely(conn):
    cl.set_override(conn, "SPAXX", "equity")
    assert cl.clear_override(conn, "SPAXX") == "cash"
    cl.set_override(conn, "FXNAX", "cash")
    assert cl.clear_override(conn, "FXNAX", FakeProvider(fail_all=True)) == "equity"


def test_override_validation(conn):
    with pytest.raises(ValueError, match="Asset class"):
        cl.set_override(conn, "FXNAX", "crypto")
    with pytest.raises(ValueError, match="Unknown security"):
        cl.set_override(conn, "NOPE", "bond")
    with pytest.raises(ValueError, match="Unknown security"):
        cl.clear_override(conn, "NOPE")


def test_list_securities_shows_class_and_override_flag(conn):
    cl.set_override(conn, "FSKAX", "bond")
    df = cl.list_securities(conn)
    row = df[df["symbol"] == "FSKAX"].iloc[0]
    assert row["asset_class"] == "bond" and row["user_set"] == 1
    assert len(df) == df["symbol"].nunique()

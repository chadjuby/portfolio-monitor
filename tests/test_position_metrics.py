"""Unrealized gain and totals (SPEC section 9, position-level metrics)."""

from datetime import datetime

import pytest

from portfolio import store
from portfolio.metrics import position_totals, unrealized_gain
from portfolio.validation import validate_file

from tests.test_store import SAMPLES


def test_unrealized_gain_dollars_and_percent():
    g = unrealized_gain(8026.40, 4820.00)
    assert g.dollars == pytest.approx(3206.40)
    assert g.percent == pytest.approx(66.5228, abs=1e-4)


def test_unrealized_loss_is_negative():
    g = unrealized_gain(550.50, 820.00)
    assert g.dollars == pytest.approx(-269.50) and g.percent < 0


@pytest.mark.parametrize("value,basis", [(100.0, None), (None, 100.0), (float("nan"), 5.0)])
def test_unrealized_gain_not_available(value, basis):
    assert unrealized_gain(value, basis) is None


def test_zero_cost_basis_has_no_percent():
    g = unrealized_gain(100.0, 0.0)
    assert g.dollars == 100.0 and g.percent is None


def test_totals_for_v1_open_positions():
    conn = store.connect()
    report = validate_file((SAMPLES / "sample_positions_v1.csv").read_text())
    store.import_snapshot(conn, report, uploaded_at=datetime(2026, 12, 20))
    t = position_totals(store.current_positions(conn))
    assert t.open_positions == 22
    assert t.cash == pytest.approx(4250.00 + 12.34 + 150.00 + 50.00)
    assert t.positions_missing_cost_basis == 0
    assert t.unrealized_gain == pytest.approx(t.total_value - t.cash - t.cost_basis)
    conn.close()


def test_totals_exclude_closed_and_missing_cost_basis():
    conn = store.connect()
    text = (SAMPLES / "sample_positions_invalid.csv").read_text()
    store.import_snapshot(conn, validate_file(text), uploaded_at=datetime(2026, 12, 20))
    df = store.current_positions(conn)
    t = position_totals(df)
    assert t.positions_missing_cost_basis == 1  # VTI in the invalid sample
    vti_value = df[(df["symbol"] == "VTI") & df["cost_basis_total"].isna()]["current_value"].sum()
    invested = df[df["asset_class"] != "cash"]["current_value"].sum()
    covered = invested - vti_value
    assert t.unrealized_gain == pytest.approx(covered - t.cost_basis)
    conn.close()

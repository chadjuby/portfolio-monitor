"""Parsing tests (SPEC section 14, item 1). Uses only sample_data/."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from portfolio.parsing import (
    FileFormatError,
    parse_money,
    parse_percent,
    parse_positions_csv,
)

SAMPLES = Path(__file__).resolve().parent.parent / "sample_data"


@pytest.fixture(scope="module")
def v1():
    path = SAMPLES / "sample_positions_v1.csv"
    return parse_positions_csv(path.read_bytes(), path.name)


def test_v1_shape(v1):
    assert len(v1.rows) == 22
    assert len(v1.accounts) == 4
    assert len(v1.cash_rows) == 4


def test_v1_as_of_date(v1):
    assert v1.as_of_date == date(2026, 12, 10)


def test_disclaimer_text_is_discarded(v1):
    assert all("SAMPLE DATA" not in r.description for r in v1.rows)


def test_cash_rows_stripped_and_valueless(v1):
    cash = {(r.account_number, r.symbol) for r in v1.cash_rows}
    assert ("Z10000001", "SPAXX") in cash
    assert ("200000004", "FDRXX") in cash
    for r in v1.cash_rows:
        assert r.quantity is None and r.last_price is None and r.cost_basis_total is None
        assert r.current_value is not None
        assert not r.bad_fields


def test_row_values(v1):
    fsk = next(r for r in v1.rows if r.key == ("Z10000001", "FSKAX"))
    assert fsk.quantity == Decimal("40")
    assert fsk.last_price == Decimal("200.66")
    assert fsk.current_value == Decimal("8026.40")
    assert fsk.cost_basis_total == Decimal("4820.00")
    assert fsk.average_cost_basis == Decimal("120.50")
    assert fsk.row_number == 3  # header is row 1, SPAXX row 2


def test_four_decimal_prices_are_exact(v1):
    aapl = next(r for r in v1.rows if r.symbol == "AAPL")
    assert aapl.last_price == Decimal("343.0364")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("$8026.40", "8026.40"),
        ("+$3206.40", "3206.40"),
        ("-$269.50", "-269.50"),
        ("$-269.50", "-269.50"),
        ("$1,234.56", "1234.56"),
        ("0.00", "0.00"),
    ],
)
def test_parse_money(text, expected):
    assert parse_money(text) == Decimal(expected)


@pytest.mark.parametrize(
    "text,expected", [("+66.52%", "66.52"), ("11.39%", "11.39"), ("-2.50%", "-2.50")]
)
def test_parse_percent(text, expected):
    assert parse_percent(text) == Decimal(expected)


def test_parse_blank_is_none_and_garbage_raises():
    assert parse_money("") is None
    assert parse_money(None) is None
    with pytest.raises(ValueError):
        parse_money("abc")
    with pytest.raises(ValueError):
        parse_money("NaN")


def test_missing_date_line():
    text = (SAMPLES / "sample_positions_v1.csv").read_text().split("\n\n")[0]
    parsed = parse_positions_csv(text)
    assert parsed.as_of_date is None


@pytest.mark.parametrize("content", ["", "   \n\n  "])
def test_empty_file_rejected(content):
    with pytest.raises(FileFormatError, match="empty"):
        parse_positions_csv(content)


def test_missing_required_column_rejected():
    with pytest.raises(FileFormatError, match="Cost basis total"):
        parse_positions_csv(
            "Account number,Account name,Symbol,Description,Quantity,Last price,"
            "Current value,Average cost basis,\nA1,x,VTI,y,1,$1,$1,$1,\n"
        )


def test_binary_file_rejected():
    with pytest.raises(FileFormatError):
        parse_positions_csv(b"\xff\xfe\x00\x81\x82")


def test_header_only_rejected():
    with pytest.raises(FileFormatError, match="no position rows"):
        parse_positions_csv(
            "Account number,Account name,Symbol,Description,Quantity,Last price,"
            "Current value,Cost basis total,Average cost basis,\n"
        )

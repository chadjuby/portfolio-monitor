"""CSV parsing and cleanup for brokerage positions exports (SPEC sections 4 and 5)."""

from __future__ import annotations

import csv
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

REQUIRED_COLUMNS = [
    "Account number",
    "Account name",
    "Symbol",
    "Description",
    "Quantity",
    "Last price",
    "Current value",
    "Cost basis total",
    "Average cost basis",
]

# Fields that must be numeric on non-cash rows. Maps parsed attribute -> CSV column.
NUMERIC_FIELDS = {
    "quantity": "Quantity",
    "last_price": "Last price",
    "current_value": "Current value",
}

_DATE_DOWNLOADED = re.compile(r"Date downloaded\s+([A-Za-z]{3}-\d{1,2}-\d{4})")
_MISSING_TOKENS = {"", "--", "n/a", "na", "-"}


class FileFormatError(ValueError):
    """The whole file is unusable (empty, not CSV, or missing a required column)."""


def parse_decimal(text: str | None) -> Decimal | None:
    """Parse a money, percent or plain number string.

    Strips $, +, % and thousands separators; a leading '-' means negative.
    Returns None for an empty or placeholder value. Raises ValueError for garbage.
    """
    if text is None or text.strip().lower() in _MISSING_TOKENS:
        return None
    cleaned = text.strip().replace("$", "").replace("+", "").replace("%", "").replace(",", "")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValueError(f"not a number: {text!r}") from None
    if not value.is_finite():
        raise ValueError(f"not a number: {text!r}")
    return value


def parse_money(text: str | None) -> Decimal | None:
    """'$8026.40' -> 8026.40, '-$269.50' -> -269.50."""
    return parse_decimal(text)


def parse_percent(text: str | None) -> Decimal | None:
    """'+66.52%' -> 66.52 (percentage points, not a fraction)."""
    return parse_decimal(text)


@dataclass
class ParsedRow:
    row_number: int  # line number in the file; the header is row 1
    account_number: str
    account_name: str
    symbol: str
    description: str
    is_cash: bool
    quantity: Decimal | None = None
    last_price: Decimal | None = None
    current_value: Decimal | None = None
    cost_basis_total: Decimal | None = None
    average_cost_basis: Decimal | None = None
    # Required numeric fields that held text that is not a number: column -> raw text.
    bad_fields: dict[str, str] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        return (self.account_number, self.symbol)


@dataclass
class ParsedFile:
    file_name: str
    file_hash: str
    rows: list[ParsedRow]
    as_of_date: date | None  # None when the "Date downloaded" line is missing

    @property
    def accounts(self) -> list[str]:
        return sorted({r.account_number for r in self.rows})

    @property
    def cash_rows(self) -> list[ParsedRow]:
        return [r for r in self.rows if r.is_cash]


def _decode(content: bytes | str) -> str:
    if isinstance(content, str):
        return content
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FileFormatError("The file is not a readable text CSV (it is not UTF-8 text).") from None


def _find_as_of_date(lines: list[str]) -> date | None:
    for line in lines:
        match = _DATE_DOWNLOADED.search(line)
        if match:
            try:
                return datetime.strptime(match.group(1), "%b-%d-%Y").date()
            except ValueError:
                return None
    return None


def _is_cash(symbol: str, description: str) -> bool:
    return symbol.endswith("**") or "MONEY MARKET" in description.upper()


def _parse_optional(raw: str) -> Decimal | None:
    """Parse a value where garbage is treated the same as missing (cost basis)."""
    try:
        return parse_decimal(raw)
    except ValueError:
        return None


def parse_positions_csv(content: bytes | str, file_name: str = "upload.csv") -> ParsedFile:
    """Parse a positions export. Raises FileFormatError if the file is unusable."""
    raw_bytes = content if isinstance(content, bytes) else content.encode("utf-8")
    text = _decode(content)
    if not text.strip():
        raise FileFormatError("The file is empty.")

    lines = text.splitlines()
    # The header is the first non-blank line; data rows end at the first blank line after it.
    start = next(i for i, line in enumerate(lines) if line.strip())
    end = next((i for i in range(start, len(lines)) if not lines[i].strip()), len(lines))
    block = lines[start:end]
    trailing = lines[end:]

    try:
        header_fields = next(csv.reader([block[0]]))
    except csv.Error:
        raise FileFormatError("The file is not a valid CSV.") from None
    header = [h.strip() for h in header_fields]
    # The export puts a trailing comma on every row; drop the resulting empty column.
    while header and header[-1] == "":
        header.pop()

    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise FileFormatError(
            "The file is missing required column(s): " + ", ".join(missing) + "."
        )
    index = {name: header.index(name) for name in REQUIRED_COLUMNS}

    rows: list[ParsedRow] = []
    for offset, line in enumerate(block[1:], start=1):
        try:
            fields = next(csv.reader([line]))
        except csv.Error:
            raise FileFormatError(f"Row {start + offset + 1} is not valid CSV.") from None
        fields = (fields + [""] * len(header))[: len(header)]  # pad short rows, drop extras

        def get(column: str) -> str:
            return fields[index[column]].strip()

        symbol = get("Symbol")
        description = get("Description")
        is_cash = _is_cash(symbol, description)
        if symbol.endswith("**"):
            symbol = symbol.rstrip("*")

        row = ParsedRow(
            row_number=start + offset + 1,
            account_number=get("Account number"),
            account_name=get("Account name"),
            symbol=symbol,
            description=description,
            is_cash=is_cash,
            cost_basis_total=_parse_optional(get("Cost basis total")),
            average_cost_basis=_parse_optional(get("Average cost basis")),
        )
        for attr, column in NUMERIC_FIELDS.items():
            raw = get(column)
            try:
                setattr(row, attr, parse_decimal(raw))
            except ValueError:
                row.bad_fields[column] = raw
        rows.append(row)

    if not rows:
        raise FileFormatError("The file has a header but no position rows.")

    return ParsedFile(
        file_name=file_name,
        file_hash=hashlib.sha256(raw_bytes).hexdigest(),
        rows=rows,
        as_of_date=_find_as_of_date(trailing),
    )

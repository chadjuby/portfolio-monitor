"""Validation rules and report (SPEC section 5).

Snapshot-level checks (older as-of date, duplicate file hash) need the database and
are added in Milestone 3.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from portfolio.parsing import (
    NUMERIC_FIELDS,
    FileFormatError,
    ParsedFile,
    ParsedRow,
    parse_positions_csv,
)

ERROR = "Error"
WARNING = "Warning"

VALUE_TOLERANCE = Decimal("0.01")  # quantity x price may differ from current value by 1%

SymbolChecker = Callable[[str], bool]  # True when market data exists for the symbol


@dataclass
class Finding:
    row_number: int | None  # None for findings about the file as a whole
    field: str
    severity: str
    message: str


@dataclass
class ValidationReport:
    findings: list[Finding] = field(default_factory=list)
    valid_rows: list[ParsedRow] = field(default_factory=list)
    as_of_date: date | None = None
    file_error: str | None = None
    parsed: ParsedFile | None = None

    @property
    def can_import(self) -> bool:
        return self.file_error is None

    @property
    def n_valid(self) -> int:
        return len(self.valid_rows)

    @property
    def row_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.row_number is not None]

    def to_table(self) -> list[dict[str, object]]:
        """Rows for display: row number, field, severity, message."""
        return [
            {
                "Row": f.row_number if f.row_number is not None else "File",
                "Field": f.field,
                "Severity": f.severity,
                "Message": f.message,
            }
            for f in self.findings
        ]


def _label(row: ParsedRow) -> str:
    return f"{row.symbol} in account {row.account_number}"


def validate(parsed: ParsedFile, symbol_checker: SymbolChecker | None = None) -> ValidationReport:
    """Apply the row-level and file-level checks to a parsed file.

    symbol_checker reports whether market data exists for a symbol. When it is None,
    the unknown-symbol check is skipped.
    """
    report = ValidationReport(as_of_date=parsed.as_of_date, parsed=parsed)
    findings = report.findings
    skipped: set[int] = set()  # row numbers that will not be imported

    if parsed.as_of_date is None:
        findings.append(
            Finding(
                None,
                "Date downloaded",
                WARNING,
                "No 'Date downloaded' line found. The upload time will be used as the as-of date.",
            )
        )

    # Duplicates: one finding names every row involved, and all of them are skipped.
    groups: dict[tuple[str, str], list[ParsedRow]] = defaultdict(list)
    for row in parsed.rows:
        groups[row.key].append(row)
    for rows in groups.values():
        if len(rows) > 1:
            numbers = ", ".join(str(r.row_number) for r in rows)
            findings.append(
                Finding(
                    rows[0].row_number,
                    "Symbol",
                    ERROR,
                    f"Duplicate row: {_label(rows[0])} appears {len(rows)} times "
                    f"(rows {numbers}). All of these rows are skipped.",
                )
            )
            skipped.update(r.row_number for r in rows)

    for row in parsed.rows:
        if row.is_cash:
            # Cash rows have no quantity, price or cost basis; only the value matters.
            if "Current value" in row.bad_fields or row.current_value is None:
                findings.append(
                    Finding(row.row_number, "Current value", ERROR,
                            f"Cash row {_label(row)} has no numeric current value. Row skipped.")
                )
                skipped.add(row.row_number)
            continue

        row_ok = True
        for column in NUMERIC_FIELDS.values():
            attr = next(a for a, c in NUMERIC_FIELDS.items() if c == column)
            if column in row.bad_fields:
                findings.append(
                    Finding(row.row_number, column, ERROR,
                            f"{column} '{row.bad_fields[column]}' is not a number for "
                            f"{_label(row)}. Row skipped.")
                )
                row_ok = False
            elif getattr(row, attr) is None:
                findings.append(
                    Finding(row.row_number, column, ERROR,
                            f"{column} is missing for {_label(row)}. Row skipped.")
                )
                row_ok = False

        if row.quantity is not None and row.quantity <= 0:
            findings.append(
                Finding(row.row_number, "Quantity", ERROR,
                        f"Quantity must be greater than zero for {_label(row)} "
                        f"(found {row.quantity}). Row skipped.")
            )
            row_ok = False

        if not row_ok:
            skipped.add(row.row_number)
            continue

        if row.cost_basis_total is None:
            findings.append(
                Finding(row.row_number, "Cost basis total", WARNING,
                        f"Cost basis is missing for {_label(row)}. The row is imported; "
                        "cost-basis metrics will show 'Not available'.")
            )

        expected = row.quantity * row.last_price
        if row.current_value == 0:
            off = expected != 0
        else:
            off = abs(expected - row.current_value) / abs(row.current_value) > VALUE_TOLERANCE
        if off:
            findings.append(
                Finding(row.row_number, "Current value", WARNING,
                        f"Quantity x price ({expected:.2f}) differs from current value "
                        f"({row.current_value:.2f}) by more than 1% for {_label(row)}.")
            )

    if symbol_checker is not None:
        known: dict[str, bool] = {}
        for row in parsed.rows:
            if row.is_cash or row.row_number in skipped:
                continue
            if row.symbol not in known:
                known[row.symbol] = symbol_checker(row.symbol)
            if not known[row.symbol]:
                findings.append(
                    Finding(row.row_number, "Symbol", WARNING,
                            f"Symbol {row.symbol} was not found in market data. The row is "
                            "imported; performance will show 'No market data'.")
                )

    findings.sort(key=lambda f: (f.row_number is not None, f.row_number or 0))
    report.valid_rows = [r for r in parsed.rows if r.row_number not in skipped]
    if not report.valid_rows:
        # Importing nothing would mark every open position closed, so reject the file.
        report.file_error = (
            "No valid rows remain after validation, so nothing can be imported. "
            "See the findings below."
        )
    return report


def validate_file(
    content: bytes | str,
    file_name: str = "upload.csv",
    symbol_checker: SymbolChecker | None = None,
) -> ValidationReport:
    """Parse and validate in one step. File-level problems come back as file_error."""
    try:
        parsed = parse_positions_csv(content, file_name)
    except FileFormatError as exc:
        return ValidationReport(
            findings=[Finding(None, "File", ERROR, str(exc))],
            file_error=str(exc),
        )
    return validate(parsed, symbol_checker)

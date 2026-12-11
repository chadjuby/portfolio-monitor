"""Validation tests (SPEC section 14, item 2). Uses only sample_data/."""

from pathlib import Path

from portfolio.validation import ERROR, WARNING, validate_file

SAMPLES = Path(__file__).resolve().parent.parent / "sample_data"
HEADER = (
    "Account number,Account name,Symbol,Description,Quantity,Last price,Current value,"
    "Cost basis total,Average cost basis,\n"
)


def fake_checker(symbol: str) -> bool:
    return symbol != "ZZZQX"


def run_invalid():
    path = SAMPLES / "sample_positions_invalid.csv"
    return validate_file(path.read_bytes(), path.name, symbol_checker=fake_checker)


def test_invalid_file_has_exactly_four_findings():
    report = run_invalid()
    assert report.file_error is None
    assert len(report.findings) == 4
    found = {(f.field, f.severity) for f in report.findings}
    assert found == {
        ("Quantity", ERROR),  # FTIHX: non-numeric
        ("Symbol", ERROR),  # VXUS: duplicate
        ("Cost basis total", WARNING),  # VTI: missing
        ("Symbol", WARNING),  # ZZZQX: unknown
    }


def test_invalid_file_findings_name_the_right_rows():
    report = run_invalid()
    by_text = {f.message: f for f in report.findings}
    assert any("FTIHX" in m and "'abc'" in m for m in by_text)
    assert any("ZZZQX" in m for m in by_text)
    assert any("VTI" in m and "Cost basis" in m for m in by_text)
    dup = next(f for f in report.findings if "Duplicate" in f.message)
    assert "VXUS" in dup.message and "rows" in dup.message


def test_invalid_file_valid_row_count():
    report = run_invalid()
    imported = {(r.account_number, r.symbol) for r in report.valid_rows}
    # Both duplicate rows and the non-numeric row are gone; ZZZQX and VTI are kept.
    assert ("Z10000001", "VXUS") not in imported
    assert ("Z10000001", "FTIHX") not in imported
    assert ("Z10000001", "ZZZQX") in imported and ("Z10000001", "VTI") in imported
    assert report.n_valid == len(report.parsed.rows) - 3
    assert report.can_import


def test_clean_file_has_no_findings():
    path = SAMPLES / "sample_positions_v1.csv"
    report = validate_file(path.read_bytes(), path.name, symbol_checker=lambda s: True)
    assert report.findings == []
    assert report.n_valid == 22


def test_v2_file_is_clean():
    path = SAMPLES / "sample_positions_v2_update.csv"
    report = validate_file(path.read_bytes(), path.name)
    assert report.findings == []


def test_symbol_check_skipped_without_checker():
    path = SAMPLES / "sample_positions_invalid.csv"
    report = validate_file(path.read_bytes(), path.name)
    assert len(report.findings) == 3


def test_file_level_error_blocks_import():
    report = validate_file("", "empty.csv")
    assert report.file_error and not report.can_import
    assert report.findings[0].row_number is None


def test_zero_and_negative_quantity_are_errors():
    csv = HEADER + "A1,Acct,VTI,x,0,$10,$0,$5,$5,\nA1,Acct,VOO,x,-2,$10,$20,$5,$5,\n"
    report = validate_file(csv + "\nDate downloaded Dec-10-2026 1:44 p.m ET")
    assert [f.field for f in report.findings] == ["Quantity", "Quantity"]
    assert all(f.severity == ERROR for f in report.findings)
    assert report.n_valid == 0


def test_value_mismatch_warning_over_one_percent():
    csv = HEADER + "A1,Acct,VTI,x,10,$10,$110,$5,$5,\nA1,Acct,VOO,x,10,$10,$100.50,$5,$5,\n"
    report = validate_file(csv + "\nDate downloaded Dec-10-2026 1:44 p.m ET")
    assert len(report.findings) == 1
    assert "VTI" in report.findings[0].message and report.findings[0].severity == WARNING
    assert report.n_valid == 2


def test_missing_date_line_warns_and_still_imports():
    report = validate_file(HEADER + "A1,Acct,VTI,x,10,$10,$100,$5,$5,\n")
    assert report.as_of_date is None
    assert [(f.field, f.severity, f.row_number) for f in report.findings] == [
        ("Date downloaded", WARNING, None)
    ]
    assert report.n_valid == 1


def test_cash_without_value_is_error():
    report = validate_file(
        HEADER + "A1,Acct,SPAXX**,HELD IN MONEY MARKET,,,,,,\n\nDate downloaded Dec-10-2026 1:44 p.m ET"
    )
    assert report.findings[0].field == "Current value"
    assert report.n_valid == 0


def test_file_with_no_valid_rows_is_a_file_level_error():
    csv = HEADER + "A1,Acct,VTI,x,0,$10,$0,$5,$5,\nA1,Acct,VOO,x,abc,$10,$20,$5,$5,\n"
    report = validate_file(csv)
    assert report.n_valid == 0
    assert not report.can_import
    assert "No valid rows" in report.file_error
    assert len(report.row_findings) == 2  # the row-level findings are still reported


def test_file_with_some_valid_rows_can_import():
    csv = HEADER + "A1,Acct,VTI,x,0,$10,$0,$5,$5,\nA1,Acct,VOO,x,2,$10,$20,$5,$5,\n"
    report = validate_file(csv)
    assert report.can_import and report.n_valid == 1

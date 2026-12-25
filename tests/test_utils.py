"""Automated tests for parsing and uploaded file validation helpers."""

from decimal import Decimal
import pytest

from utils import (
    FileValidationError,
    parse_date,
    parse_decimal,
    validate_uploaded_file,
)


def test_parse_decimal_handles_missing_currency_and_invalid():
    assert parse_decimal(None) == (None, True)
    assert parse_decimal("  ") == (None, True)
    assert parse_decimal("$1,250.50") == (Decimal("1250.50"), True)
    assert parse_decimal("1.234,56") == (Decimal("1234.56"), True)
    assert parse_decimal("(50.00)") == (Decimal("-50.00"), True)
    assert parse_decimal("unknown") == (None, False)


def test_parse_date_formats():
    d, valid = parse_date("2026-11-10")
    assert valid is True and d.isoformat() == "2026-11-10"
    assert parse_date(None) == (None, True)
    assert parse_date("32/13/2026") == (None, False)


def test_validate_uploaded_file_rejects_bad_inputs():
    with pytest.raises(FileValidationError, match="Unsupported file type"):
        validate_uploaded_file("invoice.docx", b"abc")

    with pytest.raises(FileValidationError, match="empty"):
        validate_uploaded_file("invoice.pdf", b"")

    with pytest.raises(FileValidationError, match="corrupted"):
        validate_uploaded_file("fake.pdf", b"not a real pdf")

    with pytest.raises(FileValidationError, match="corrupted"):
        validate_uploaded_file("fake.png", b"not a real png")

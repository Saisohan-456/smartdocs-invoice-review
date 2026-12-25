"""Automated tests for duplicate detection and identifier normalization."""

import pytest

from database import DuplicateSaveError, find_potential_duplicates, save_invoice
from models import InvoiceData, LineItemSchema
from utils import normalize_identifier
from validation import validate_invoice


def _make_invoice(vendor="ABC Supplies", number="INV-0012", total="220.00") -> InvoiceData:
    return InvoiceData(
        vendor_name=vendor,
        invoice_number=number,
        invoice_date="2026-11-05",
        due_date="2026-12-05",
        currency="USD",
        line_items=[
            LineItemSchema(description="Service", quantity="1", unit_price="200.00", line_total="200.00")
        ],
        subtotal="200.00",
        tax="20.00",
        total=total,
    )


def test_normalize_preserves_leading_zeros_and_punctuation():
    assert normalize_identifier("  INV-0012  ") == "inv-0012"
    assert normalize_identifier("00123") == "00123"
    assert normalize_identifier("ABC   Supplies") == "abc supplies"
    assert normalize_identifier("   ") is None


def test_duplicate_detected_across_case_whitespace_and_different_file_hash(tmp_path):
    db = tmp_path / "dup.db"
    save_invoice(
        invoice=_make_invoice(vendor="ABC Supplies", number="INV-0012"),
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        file_hash="hash_original_pdf",
        submission_token="orig-1",
        db_path=db,
    )

    # Re-scanned copy has a different file hash, altered casing & extra spaces
    rescan = _make_invoice(vendor="  abc   supplies  ", number="inv-0012")
    result = validate_invoice(rescan, file_hash="hash_rescanned_png", db_path=db)

    assert result.overall_status == "HUMAN REVIEW REQUIRED"
    assert result.can_approve is False
    assert len(result.duplicate_matches) == 1
    assert result.duplicate_matches[0].match_reason == "vendor_and_invoice_number"
    dup_check = next(c for c in result.checks if c.code == "duplicate_check")
    assert "Possible duplicate invoice detected" in dup_check.message


def test_different_vendors_with_same_invoice_number_are_allowed(tmp_path):
    db = tmp_path / "dup.db"
    save_invoice(
        invoice=_make_invoice(vendor="Vendor One", number="00101"),
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        file_hash="hash_v1",
        submission_token="v1",
        db_path=db,
    )

    other_vendor = _make_invoice(vendor="Vendor Two", number="00101")
    result = validate_invoice(other_vendor, file_hash="hash_v2", db_path=db)
    assert result.overall_status == "READY FOR CLERK APPROVAL"
    assert result.duplicate_matches == []


def test_leading_zeros_distinguish_invoice_numbers(tmp_path):
    db = tmp_path / "dup.db"
    save_invoice(
        invoice=_make_invoice(vendor="ABC Supplies", number="0012"),
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        submission_token="lz-1",
        db_path=db,
    )
    matches = find_potential_duplicates("ABC Supplies", "12", db_path=db)
    assert matches == []


def test_file_hash_detects_identical_reupload_even_if_fields_differ(tmp_path):
    db = tmp_path / "dup.db"
    save_invoice(
        invoice=_make_invoice(vendor="ABC Supplies", number="INV-1001"),
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        file_hash="exact_same_sha256",
        submission_token="fh-1",
        db_path=db,
    )

    edited_fields = _make_invoice(vendor="Different OCR Name", number="INV-9999")
    result = validate_invoice(edited_fields, file_hash="exact_same_sha256", db_path=db)
    assert result.overall_status == "HUMAN REVIEW REQUIRED"
    assert len(result.duplicate_matches) == 1
    assert result.duplicate_matches[0].match_reason == "file_hash"


def test_approve_duplicate_blocked_at_database_layer(tmp_path):
    db = tmp_path / "dup.db"
    inv = _make_invoice()
    save_invoice(
        invoice=inv,
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        submission_token="first-save",
        db_path=db,
    )

    with pytest.raises(DuplicateSaveError):
        save_invoice(
            invoice=inv,
            review_status="APPROVED_BY_CLERK",
            clerk_confirmed=True,
            validation_warnings=[],
            submission_token="second-save-different-token",
            db_path=db,
        )

    # Saving as HUMAN_REVIEW_REQUIRED is allowed so clerks can log the duplicate for follow-up
    flagged, created = save_invoice(
        invoice=inv,
        review_status="HUMAN_REVIEW_REQUIRED",
        clerk_confirmed=False,
        validation_warnings=["Possible duplicate"],
        submission_token="second-save-flagged",
        db_path=db,
    )
    assert created is True
    assert flagged.review_status == "HUMAN_REVIEW_REQUIRED"

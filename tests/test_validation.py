"""Automated tests for deterministic invoice validation rules."""

from models import InvoiceData, LineItemSchema
from validation import validate_invoice


def _make_valid_invoice(**overrides) -> InvoiceData:
    data = {
        "vendor_name": "Harborview Parks & Landscaping Ltd.",
        "invoice_number": "INV-00412",
        "invoice_date": "2026-11-10",
        "due_date": "2026-12-10",
        "currency": "USD",
        "line_items": [
            LineItemSchema(description="Park maintenance", quantity="1", unit_price="1200.00", line_total="1200.00"),
            LineItemSchema(description="Shrub trimming", quantity="8", unit_price="65.00", line_total="520.00"),
        ],
        "subtotal": "1720.00",
        "tax": "137.60",
        "discount": None,
        "other_charges": "45.00",
        "total": "1902.60",
        "extraction_warnings": [],
        "missing_fields": [],
    }
    data.update(overrides)
    return InvoiceData(**data)


def test_valid_invoice_passes(tmp_path):
    db = tmp_path / "test.db"
    result = validate_invoice(_make_valid_invoice(), db_path=db)
    assert result.overall_status == "READY FOR CLERK APPROVAL"
    assert result.can_approve is True
    assert not any(c.blocks_approval for c in result.checks)


def test_valid_invoice_with_discount_and_tolerance(tmp_path):
    db = tmp_path / "test.db"
    inv = _make_valid_invoice(
        subtotal="1720.00",
        tax="137.60",
        discount="20.00",
        other_charges=None,
        total="1837.61",  # 0.01 rounding diff inside 0.02 tolerance
    )
    result = validate_invoice(inv, db_path=db)
    assert result.overall_status == "READY FOR CLERK APPROVAL"
    assert result.can_approve is True


def test_missing_required_fields_flagged(tmp_path):
    db = tmp_path / "test.db"
    inv = _make_valid_invoice(
        vendor_name=None,
        invoice_number="  ",
        invoice_date=None,
        currency=None,
        total=None,
    )
    result = validate_invoice(inv, db_path=db)
    assert result.overall_status == "HUMAN REVIEW REQUIRED"
    assert result.can_approve is False
    failed_codes = {c.code for c in result.checks if c.status == "FAIL"}
    assert {"vendor_present", "invoice_number_present", "invoice_date", "currency_present", "total_present"}.issubset(
        failed_codes
    )


def test_incorrect_grand_total_detected(tmp_path):
    db = tmp_path / "test.db"
    inv = _make_valid_invoice(total="1962.60")  # off by 60.00
    result = validate_invoice(inv, db_path=db)
    assert result.overall_status == "HUMAN REVIEW REQUIRED"
    assert result.can_approve is False
    total_check = next(c for c in result.checks if c.code == "grand_total_match")
    assert total_check.status == "FAIL"
    assert "does not match" in total_check.message


def test_subtotal_mismatch_detected(tmp_path):
    db = tmp_path / "test.db"
    inv = _make_valid_invoice(subtotal="1800.00", total="1982.60")
    result = validate_invoice(inv, db_path=db)
    assert result.overall_status == "HUMAN REVIEW REQUIRED"
    sub_check = next(c for c in result.checks if c.code == "subtotal_match")
    assert sub_check.status == "FAIL"


def test_line_item_calculation_mismatch_detected(tmp_path):
    db = tmp_path / "test.db"
    inv = _make_valid_invoice(
        line_items=[
            LineItemSchema(description="Shrub trimming", quantity="8", unit_price="65.00", line_total="500.00"),
        ],
        subtotal="500.00",
        tax="40.00",
        other_charges=None,
        total="540.00",
    )
    result = validate_invoice(inv, db_path=db)
    assert result.overall_status == "HUMAN REVIEW REQUIRED"
    line_check = next(c for c in result.checks if c.code == "line_item_math")
    assert line_check.status == "FAIL"


def test_date_format_and_due_before_invoice_date(tmp_path):
    db = tmp_path / "test.db"
    bad_fmt = _make_valid_invoice(invoice_date="not-a-date")
    res_fmt = validate_invoice(bad_fmt, db_path=db)
    assert res_fmt.overall_status == "HUMAN REVIEW REQUIRED"
    assert next(c for c in res_fmt.checks if c.code == "invoice_date").status == "FAIL"

    bad_order = _make_valid_invoice(invoice_date="2026-11-20", due_date="2026-11-10")
    res_order = validate_invoice(bad_order, db_path=db)
    assert res_order.overall_status == "HUMAN REVIEW REQUIRED"
    due_check = next(c for c in res_order.checks if c.code == "due_date")
    assert due_check.status == "FAIL"
    assert "earlier than invoice date" in due_check.message


def test_negative_and_invalid_amounts_flagged(tmp_path):
    db = tmp_path / "test.db"
    inv = _make_valid_invoice(tax="-10.00", total="abc")
    result = validate_invoice(inv, db_path=db)
    assert result.overall_status == "HUMAN REVIEW REQUIRED"
    amt_check = next(c for c in result.checks if c.code == "negative_or_invalid_amounts")
    assert amt_check.status == "FAIL"


def test_missing_subtotal_marks_calculation_not_verified(tmp_path):
    db = tmp_path / "test.db"
    inv = _make_valid_invoice(subtotal=None)
    result = validate_invoice(inv, db_path=db)
    assert result.overall_status == "HUMAN REVIEW REQUIRED"
    total_check = next(c for c in result.checks if c.code == "grand_total_match")
    assert total_check.status == "NOT_VERIFIED"
    assert total_check.blocks_approval is True


def test_extraction_warnings_require_review(tmp_path):
    db = tmp_path / "test.db"
    inv = _make_valid_invoice(extraction_warnings=["Total figure is partially smudged."])
    result = validate_invoice(inv, db_path=db)
    assert result.overall_status == "HUMAN REVIEW REQUIRED"
    warn_check = next(c for c in result.checks if c.code == "extraction_warnings")
    assert warn_check.status == "WARNING"
    assert warn_check.blocks_approval is True


def test_revalidation_passes_after_clerk_edit(tmp_path):
    db = tmp_path / "test.db"
    # Initially broken: missing invoice number and wrong total
    broken = _make_valid_invoice(invoice_number=None, total="2000.00")
    res_before = validate_invoice(broken, db_path=db)
    assert res_before.overall_status == "HUMAN REVIEW REQUIRED"

    # Clerk fixes both values and rechecks
    fixed = broken.model_copy(update={"invoice_number": "INV-00412", "total": "1902.60"})
    res_after = validate_invoice(fixed, db_path=db)
    assert res_after.overall_status == "READY FOR CLERK APPROVAL"
    assert res_after.can_approve is True

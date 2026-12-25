"""Automated tests for SQLite persistence, search, and idempotent saves."""

from database import init_db, list_invoices, save_invoice
from models import InvoiceData, LineItemSchema


def _sample_invoice(vendor="ABC Supplies", number="INV-1001", total="110.00") -> InvoiceData:
    return InvoiceData(
        vendor_name=vendor,
        invoice_number=number,
        invoice_date="2026-11-01",
        due_date="2026-12-01",
        currency="USD",
        line_items=[
            LineItemSchema(description="Paper box", quantity="2", unit_price="50.00", line_total="100.00")
        ],
        subtotal="100.00",
        tax="10.00",
        total=total,
    )


def test_persistence_across_connections(tmp_path):
    db = tmp_path / "invoices.db"
    init_db(db)

    record, created = save_invoice(
        invoice=_sample_invoice(),
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        file_name="abc.pdf",
        file_hash="hash_abc_1",
        submission_token="tok-001",
        db_path=db,
    )
    assert created is True
    assert record.id == 1

    # Query fresh from disk
    rows = list_invoices(db_path=db)
    assert len(rows) == 1
    assert rows[0].vendor_name == "ABC Supplies"
    assert rows[0].invoice_number == "INV-1001"
    assert rows[0].total == "110.00"
    assert len(rows[0].line_items) == 1
    assert rows[0].clerk_confirmed is True


def test_repeated_save_with_same_submission_token_is_idempotent(tmp_path):
    db = tmp_path / "invoices.db"
    inv = _sample_invoice()

    rec1, created1 = save_invoice(
        invoice=inv,
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        submission_token="same-token-123",
        db_path=db,
    )
    rec2, created2 = save_invoice(
        invoice=inv,
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        submission_token="same-token-123",
        db_path=db,
    )

    assert created1 is True
    assert created2 is False
    assert rec1.id == rec2.id
    assert len(list_invoices(db_path=db)) == 1


def test_search_by_vendor_and_invoice_number(tmp_path):
    db = tmp_path / "invoices.db"
    save_invoice(
        invoice=_sample_invoice(vendor="Alpha Lighting", number="AL-009"),
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        submission_token="tok-a",
        db_path=db,
    )
    save_invoice(
        invoice=_sample_invoice(vendor="Beta Roads", number="BR-777"),
        review_status="HUMAN_REVIEW_REQUIRED",
        clerk_confirmed=False,
        validation_warnings=["Missing something"],
        submission_token="tok-b",
        db_path=db,
    )

    assert len(list_invoices(search_query="alpha", db_path=db)) == 1
    assert len(list_invoices(search_query="br-777", db_path=db)) == 1
    assert len(list_invoices(search_query="nonexistent", db_path=db)) == 0

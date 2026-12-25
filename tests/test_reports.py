"""Automated tests for Reports & Export (filtering, summaries, Excel, PDF, security)."""

from __future__ import annotations

import io
import sqlite3
from datetime import date
from decimal import Decimal

from openpyxl import load_workbook
import pymupdf

from database import init_db, list_invoices, save_invoice
from models import InvoiceData, LineItemSchema
from reports import (
    NOT_AVAILABLE,
    build_report_filename,
    build_report_payload,
    filter_rows_by_status,
    generate_excel_report,
    generate_pdf_report,
    sanitize_spreadsheet_text,
    search_records_by_invoice_number,
    select_daily_records,
    select_last_n_records,
)


def _insert_with_timestamp(
    db_path,
    *,
    invoice: InvoiceData,
    review_status: str,
    clerk_confirmed: bool,
    validation_warnings: list[str],
    created_at: str,
    submission_token: str,
    file_hash: str | None = None,
    file_name: str = "sample.pdf",
):
    rec, _ = save_invoice(
        invoice=invoice,
        review_status=review_status,
        clerk_confirmed=clerk_confirmed,
        validation_warnings=validation_warnings,
        file_name=file_name,
        file_hash=file_hash,
        submission_token=submission_token,
        db_path=db_path,
    )
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "UPDATE invoices SET created_at = ?, updated_at = ? WHERE id = ?",
        (created_at, created_at, rec.id),
    )
    conn.commit()
    conn.close()
    return rec.id


def _build_fixture_db(tmp_path):
    db = tmp_path / "reports.db"
    init_db(db)

    # Record 1: Approved USD invoice (late UTC -> next day in Asia/Kolkata IST +05:30!)
    _insert_with_timestamp(
        db,
        invoice=InvoiceData(
            vendor_name="Harborview Parks Ltd.",
            invoice_number="INV-00412",
            invoice_date="2026-11-10",
            due_date="2026-12-10",
            currency="USD",
            line_items=[
                LineItemSchema(description="Park maintenance", quantity="1", unit_price="1000.00", line_total="1000.00"),
                LineItemSchema(description="Trimming", quantity="2", unit_price="50.00", line_total="100.00"),
            ],
            subtotal="1100.00",
            tax="88.00",
            discount=None,
            other_charges="12.00",
            total="1200.00",
        ),
        review_status="APPROVED_BY_CLERK",
        clerk_confirmed=True,
        validation_warnings=[],
        created_at="2026-12-24T20:00:00+00:00",  # 2026-12-25 01:30:00 IST
        submission_token="rep-1",
        file_hash="hash-1",
    )

    # Record 2: Ready for clerk approval (passes all checks, NOT confirmed) GBP
    _insert_with_timestamp(
        db,
        invoice=InvoiceData(
            vendor_name="Bluewater Utilities",
            invoice_number="BW-00819",
            invoice_date="2026-12-01",
            due_date="2026-12-31",
            currency="GBP",
            line_items=[
                LineItemSchema(description="Water calibration", quantity="2", unit_price="250.00", line_total="500.00"),
            ],
            subtotal="500.00",
            tax="100.00",
            discount="20.00",
            total="580.00",
        ),
        review_status="HUMAN_REVIEW_REQUIRED",
        clerk_confirmed=False,
        validation_warnings=[],
        created_at="2026-12-25T09:00:00+00:00",
        submission_token="rep-2",
        file_hash="hash-2",
    )

    # Record 3: Duplicate of Record 1 (same vendor & invoice number, different casing/hash)
    _insert_with_timestamp(
        db,
        invoice=InvoiceData(
            vendor_name="  harborview parks ltd. ",
            invoice_number="INV-00412",
            invoice_date="2026-11-10",
            due_date="2026-12-10",
            currency="USD",
            line_items=[
                LineItemSchema(description="Park maintenance", quantity="1", unit_price="1000.00", line_total="1000.00"),
            ],
            subtotal="1100.00",
            tax="88.00",
            other_charges="12.00",
            total="1200.00",
        ),
        review_status="HUMAN_REVIEW_REQUIRED",
        clerk_confirmed=False,
        validation_warnings=["Possible duplicate invoice detected."],
        created_at="2026-12-25T10:00:00+00:00",
        submission_token="rep-3",
        file_hash="hash-3-rescan",
    )

    # Record 4: Formula injection attempt + wrong total + missing due date
    _insert_with_timestamp(
        db,
        invoice=InvoiceData(
            vendor_name="=CMD|'/C calc'!A0",
            invoice_number="00999",
            invoice_date="2026-12-10",
            due_date=None,
            currency="USD",
            line_items=[
                LineItemSchema(description="@SUM(1+1) service", quantity="1", unit_price="100.00", line_total="100.00"),
            ],
            subtotal="100.00",
            tax="10.00",
            total="150.00",  # Wrong total
        ),
        review_status="HUMAN_REVIEW_REQUIRED",
        clerk_confirmed=False,
        validation_warnings=["Grand total does not match."],
        created_at="2026-12-25T10:00:00+00:00",  # Same timestamp as #3 -> tie-break by ID desc
        submission_token="rep-4",
        file_hash="hash-4",
    )

    # Record 5: Missing invoice number & missing total (different vendor/fields)
    _insert_with_timestamp(
        db,
        invoice=InvoiceData(
            vendor_name="MetroClean",
            invoice_number=None,
            invoice_date="2026-12-20",
            due_date=None,
            currency=None,
            line_items=[],
            subtotal=None,
            tax=None,
            total=None,
        ),
        review_status="HUMAN_REVIEW_REQUIRED",
        clerk_confirmed=False,
        validation_warnings=["Invoice number is missing."],
        created_at="2026-12-26T08:00:00+00:00",
        submission_token="rep-5",
        file_hash="hash-5",
    )
    return db


def test_daily_report_timezone_boundaries(tmp_path):
    db = _build_fixture_db(tmp_path)
    all_recs = list_invoices(db_path=db)

    # Record 1 is 2026-12-24 20:00 UTC == 2026-12-25 01:30 IST
    utc_day25 = select_daily_records(all_recs, date(2026, 12, 25), tz_name="UTC")
    assert {r.id for r in utc_day25} == {2, 3, 4}

    ist_day25 = select_daily_records(all_recs, date(2026, 12, 25), tz_name="Asia/Kolkata")
    assert {r.id for r in ist_day25} == {1, 2, 3, 4}

    empty_day = select_daily_records(all_recs, date(2025, 1, 1), tz_name="UTC")
    assert empty_day == []


def test_last_n_selection_and_tie_breaker(tmp_path):
    db = _build_fixture_db(tmp_path)
    all_recs = list_invoices(db_path=db)

    last_3 = select_last_n_records(all_recs, 3)
    # Record 5 (2026-12-26), then Record 4 & Record 3 tied at 2026-12-25T10:00 -> ID DESC
    assert [r.id for r in last_3] == [5, 4, 3]

    # Request more than exist
    last_50 = select_last_n_records(all_recs, 50)
    assert len(last_50) == 5


def test_specific_invoice_search_handles_duplicates(tmp_path):
    db = _build_fixture_db(tmp_path)
    all_recs = list_invoices(db_path=db)

    matches = search_records_by_invoice_number(all_recs, "inv-00412")
    assert [r.id for r in matches] == [3, 1]  # Both matching records returned with IDs & vendors

    # Leading zeros preserved in matched invoice number
    sub_matches = search_records_by_invoice_number(all_recs, "00999")
    assert len(sub_matches) == 1 and sub_matches[0].id == 4 and sub_matches[0].invoice_number == "00999"


def test_summary_status_distinction_duplicates_and_currencies(tmp_path):
    db = _build_fixture_db(tmp_path)
    all_recs = list_invoices(db_path=db)

    payload = build_report_payload(
        report_type="Last N Invoices",
        filters_label="Last 5",
        selected_records=all_recs,
        all_records=all_recs,
        tz_name="UTC",
    )
    s = payload.summary
    assert s.total_records == 5
    assert s.approved_count == 1  # Only Record 1
    assert s.ready_for_approval_count == 1  # Record 2 (passes checks, not confirmed)
    assert s.human_review_count == 3  # Records 3, 4, 5
    assert s.approved_count + s.ready_for_approval_count + s.human_review_count == s.total_records
    assert s.duplicate_flagged_count == 1  # Only Record 3 (Record 1 is the original!)

    # Multi-currency totals never combined
    assert s.currency_totals == {
        "GBP": Decimal("580.00"),
        "USD": Decimal("2550.00"),  # 1200 + 1200 + 150
    }

    # Status filters
    assert [r.record_id for r in filter_rows_by_status(payload.rows, "Approved by Clerk")] == [1]
    assert [r.record_id for r in filter_rows_by_status(payload.rows, "Ready for Clerk Approval")] == [2]
    assert {r.record_id for r in filter_rows_by_status(payload.rows, "Human Review Required")} == {3, 4, 5}

    # Missing fields show "Not available"
    rec5 = next(r for r in payload.rows if r.record_id == 5)
    assert rec5.invoice_number == NOT_AVAILABLE
    assert rec5.po_number == NOT_AVAILABLE
    assert rec5.due_date == NOT_AVAILABLE
    assert rec5.currency == NOT_AVAILABLE

    # Deterministic reasons populated
    rec4 = next(r for r in payload.rows if r.record_id == 4)
    assert "does not match" in rec4.decision_reason.lower()
    rec3 = next(r for r in payload.rows if r.record_id == 3)
    assert "duplicate" in rec3.duplicate_result.lower()


def test_formula_injection_sanitizer():
    assert sanitize_spreadsheet_text("=SUM(A1:A2)").startswith("'")
    assert sanitize_spreadsheet_text("+1+2").startswith("'")
    assert sanitize_spreadsheet_text("-10").startswith("'")
    assert sanitize_spreadsheet_text("@cmd").startswith("'")
    assert sanitize_spreadsheet_text("  =HYPERLINK('http://evil')").startswith("'")
    assert sanitize_spreadsheet_text("Normal Vendor") == "Normal Vendor"
    assert sanitize_spreadsheet_text(None) == NOT_AVAILABLE


def test_excel_export_contents_formatting_and_security(tmp_path):
    db = _build_fixture_db(tmp_path)
    all_recs = list_invoices(db_path=db)
    payload = build_report_payload(
        report_type="Daily",
        filters_label="All test",
        selected_records=all_recs,
        all_records=all_recs,
        tz_name="UTC",
    )

    xlsx_bytes = generate_excel_report(payload)
    assert len(xlsx_bytes) > 1000
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    assert wb.sheetnames == ["Summary", "Invoice Details", "Validation Issues", "Line Items"]

    ws_det = wb["Invoice Details"]
    assert ws_det.freeze_panes == "A2"
    assert ws_det.auto_filter.ref is not None

    # Find Record 4 row and verify formula injection neutralized & leading zeros preserved as text
    row4 = next(
        r for r in ws_det.iter_rows(min_row=2, values_only=False) if r[0].value == 4
    )
    inv_num_cell = row4[1]
    vendor_cell = row4[2]
    assert inv_num_cell.value == "00999"
    assert inv_num_cell.number_format == "@"
    assert str(vendor_cell.value).startswith("'=CMD")

    ws_li = wb["Line Items"]
    assert ws_li.max_row >= 5
    descs = [ws_li.cell(row=i, column=6).value for i in range(2, ws_li.max_row + 1)]
    assert any(str(d).startswith("'@SUM") for d in descs)

    fname = build_report_filename(payload, "xlsx", selected_date=date(2026, 12, 25))
    assert fname == "SmartDocs_Daily_2026-12-25.xlsx"


def test_pdf_export_multi_page_and_single_invoice(tmp_path):
    db = _build_fixture_db(tmp_path)
    # Add extra records with long wrapped text to force multi-page layout
    for i in range(18):
        _insert_with_timestamp(
            db,
            invoice=InvoiceData(
                vendor_name=f"Vendor Long Name Testing Pagination Services Ltd. #{i}",
                invoice_number=f"LP-{i:04d}",
                invoice_date="2026-12-20",
                due_date="2027-01-20",
                currency="USD",
                line_items=[
                    LineItemSchema(
                        description="Detailed municipal consulting & inspection services " * 3,
                        quantity="1",
                        unit_price="100.00",
                        line_total="100.00",
                    )
                ],
                subtotal="100.00",
                tax="10.00",
                total="110.00",
            ),
            review_status="HUMAN_REVIEW_REQUIRED",
            clerk_confirmed=False,
            validation_warnings=["Long review note " * 8],
            created_at=f"2026-12-25T11:{i:02d}:00+00:00",
            submission_token=f"lp-{i}",
            file_hash=f"lp-hash-{i}",
        )

    all_recs = list_invoices(db_path=db)
    multi_payload = build_report_payload(
        report_type="Last N Invoices",
        filters_label="Last 25",
        selected_records=all_recs,
        all_records=all_recs,
        tz_name="Asia/Kolkata",
    )
    pdf_bytes = generate_pdf_report(multi_payload)
    assert pdf_bytes.startswith(b"%PDF")
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert len(doc) >= 2
        all_text = "\n".join(page.get_text() for page in doc)
        assert "SmartDocs Invoice Processing Report" in all_text
        assert "Page 1 of" in all_text
        assert f"Page {len(doc)} of {len(doc)}" in all_text
        assert "Asia/Kolkata" in all_text

    # Single-invoice PDF includes line items section
    single_rec = [r for r in all_recs if r.id == 1]
    single_payload = build_report_payload(
        report_type="Specific Invoice",
        filters_label="Invoice #: INV-00412 (Record #1)",
        selected_records=single_rec,
        all_records=all_recs,
        tz_name="UTC",
        is_single_invoice=True,
    )
    single_pdf = generate_pdf_report(single_payload)
    with pymupdf.open(stream=single_pdf, filetype="pdf") as doc:
        txt = "\n".join(page.get_text() for page in doc)
        assert "Line Items" in txt
        assert "Park maintenance" in txt
        assert "INV-00412" in txt
    assert build_report_filename(single_payload, "pdf") == "SmartDocs_Invoice_INV-00412_ID1.pdf"


def test_empty_report_exports_cleanly(tmp_path):
    db = _build_fixture_db(tmp_path)
    all_recs = list_invoices(db_path=db)
    empty_payload = build_report_payload(
        report_type="Daily",
        filters_label="2025-01-01 (UTC)",
        selected_records=[],
        all_records=all_recs,
        tz_name="UTC",
    )
    assert empty_payload.summary.total_records == 0
    assert generate_excel_report(empty_payload)
    pdf_bytes = generate_pdf_report(empty_payload)
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert "No invoice records matched" in doc[0].get_text()

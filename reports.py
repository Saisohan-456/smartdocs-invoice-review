"""Deterministic reporting, Excel (.xlsx) export, and PDF (.pdf) export.

Uses the existing SQLite invoice history as the single source of truth.
Never calls the Gemini API and never modifies invoice approval status.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from models import DuplicateMatch, InvoiceData, LineItemSchema, SavedInvoiceRecord
from utils import clean_text, normalize_currency, normalize_identifier, parse_decimal
from validation import validate_invoice

NOT_AVAILABLE = "Not available"
DEFAULT_TIMEZONE = "UTC"
AVAILABLE_TIMEZONES = [
    "UTC",
    "Asia/Kolkata",
    "Europe/London",
    "America/New_York",
    "America/Los_Angeles",
]

STATUS_FILTERS = [
    "All",
    "Approved by Clerk",
    "Ready for Clerk Approval",
    "Human Review Required",
]

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@dataclass
class ReportRow:
    """Enriched, deterministic invoice row for preview, Excel, and PDF reports."""

    record_id: int
    invoice_number: str
    vendor_name: str
    invoice_date: str
    due_date: str
    po_number: str
    currency: str
    subtotal_raw: Optional[str]
    discount_raw: Optional[str]
    other_charges_raw: Optional[str]
    tax_raw: Optional[str]
    total_raw: Optional[str]
    processed_at_utc: str
    processed_at_local: str
    validation_status: str
    clerk_approval_status: str
    lifecycle_bucket: str  # "APPROVED", "READY_FOR_APPROVAL", or "HUMAN_REVIEW_REQUIRED"
    clerk_confirmed: bool
    duplicate_flagged: bool
    duplicate_result: str
    validation_issues: list[str] = field(default_factory=list)
    decision_reason: str = ""
    recommended_action: str = ""
    line_items: list[LineItemSchema] = field(default_factory=list)
    data_source: str = ""
    file_name: str = ""


@dataclass
class ReportSummary:
    """Aggregated non-overlapping status counts and currency-grouped totals."""

    total_records: int
    approved_count: int
    ready_for_approval_count: int
    human_review_count: int
    duplicate_flagged_count: int
    currency_totals: dict[str, Decimal]


@dataclass
class ReportPayload:
    """Complete self-contained report ready for preview and binary export."""

    report_type: str
    filters_label: str
    timezone_name: str
    generated_at_label: str
    rows: list[ReportRow]
    summary: ReportSummary
    is_single_invoice: bool = False


def sanitize_spreadsheet_text(value: Optional[str]) -> str:
    """Neutralize spreadsheet formula injection in untrusted text values.

    Any text beginning with '=', '+', '-', '@', tab, or carriage return is prefixed
    with a single quote so Excel/Sheets treats it strictly as literal text.
    """
    if value is None:
        return NOT_AVAILABLE
    text = str(value)
    if not text.strip():
        return NOT_AVAILABLE
    stripped_leading = text.lstrip(" ")
    if text.startswith(_FORMULA_PREFIXES) or stripped_leading.startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def sanitize_filename_part(value: Optional[str], fallback: str = "record") -> str:
    """Convert arbitrary text into a safe filename segment."""
    cleaned = clean_text(value)
    if not cleaned:
        return fallback
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", cleaned).strip("_.")
    return safe[:50] or fallback


def parse_processing_timestamp(timestamp_str: str) -> datetime:
    """Parse a stored ISO-8601 timestamp into a timezone-aware UTC datetime."""
    raw = timestamp_str.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_timestamp_in_tz(timestamp_str: str, tz_name: str = DEFAULT_TIMEZONE) -> str:
    """Format a stored UTC timestamp in the requested IANA timezone."""
    tz = ZoneInfo(tz_name)
    dt_utc = parse_processing_timestamp(timestamp_str)
    local_dt = dt_utc.astimezone(tz)
    return f"{local_dt.strftime('%Y-%m-%d %H:%M:%S')} {tz_name}"


def _prior_duplicate_matches(
    record: SavedInvoiceRecord,
    prior_records: list[SavedInvoiceRecord],
) -> list[DuplicateMatch]:
    """Check whether `record` duplicates any record saved earlier (`id < record.id`).

    Evaluating only against earlier records prevents retroactively marking the
    original invoice as a duplicate just because a duplicate was uploaded later.
    """
    norm_vendor = normalize_identifier(record.vendor_name)
    norm_number = normalize_identifier(record.invoice_number)
    cleaned_hash = clean_text(record.file_hash)

    matches: list[DuplicateMatch] = []
    for other in prior_records:
        if other.id >= record.id:
            continue
        id_match = (
            bool(norm_vendor and norm_number)
            and normalize_identifier(other.vendor_name) == norm_vendor
            and normalize_identifier(other.invoice_number) == norm_number
        )
        hash_match = bool(cleaned_hash) and clean_text(other.file_hash) == cleaned_hash
        if not (id_match or hash_match):
            continue
        if id_match and hash_match:
            reason = "both"
        elif id_match:
            reason = "vendor_and_invoice_number"
        else:
            reason = "file_hash"
        matches.append(
            DuplicateMatch(
                id=other.id,
                vendor_name=other.vendor_name,
                invoice_number=other.invoice_number,
                invoice_date=other.invoice_date,
                total=other.total,
                currency=other.currency,
                review_status=other.review_status,
                match_reason=reason,
                file_name=other.file_name,
                created_at=other.created_at,
            )
        )
    return matches


def _dedupe_messages(messages: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for msg in messages:
        cleaned = msg.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def enrich_records(
    selected_records: list[SavedInvoiceRecord],
    all_records: list[SavedInvoiceRecord],
    tz_name: str = DEFAULT_TIMEZONE,
) -> list[ReportRow]:
    """Deterministically enrich stored SQLite records with validation reasons and actions."""
    # Sort reference list oldest-first for chronological duplicate checking.
    sorted_all = sorted(all_records, key=lambda r: r.id)
    rows: list[ReportRow] = []

    for rec in selected_records:
        inv_data = InvoiceData(
            vendor_name=rec.vendor_name,
            invoice_number=rec.invoice_number,
            invoice_date=rec.invoice_date,
            due_date=rec.due_date,
            currency=rec.currency,
            line_items=rec.line_items,
            subtotal=rec.subtotal,
            tax=rec.tax,
            discount=rec.discount,
            other_charges=rec.other_charges,
            total=rec.total,
            extraction_warnings=list(rec.extraction_warnings),
        )

        dup_matches = _prior_duplicate_matches(rec, sorted_all)
        val_result = validate_invoice(
            inv_data,
            file_hash=rec.file_hash,
            duplicate_matches=dup_matches,
        )

        # Also respect duplicate warnings captured at save time (even if original was later deleted).
        saved_dup_warning = any(
            ("duplicate" in w.lower() or "sha-256 hash" in w.lower())
            for w in rec.validation_warnings
        )
        duplicate_flagged = bool(dup_matches) or saved_dup_warning

        if dup_matches:
            parts = []
            for m in dup_matches:
                parts.append(f"Record #{m.id} ({m.match_reason.replace('_', ' ')})")
            duplicate_result = f"Possible duplicate detected — matched {', '.join(parts)}"
        elif saved_dup_warning:
            duplicate_result = "Possible duplicate flagged at save time"
        else:
            duplicate_result = "No duplicate detected"

        issue_messages = [
            c.message
            for c in val_result.checks
            if c.status in ("FAIL", "WARNING", "NOT_VERIFIED")
        ]
        # Include any historical warnings stored at save time not already listed.
        issue_messages.extend(rec.validation_warnings)
        issues = _dedupe_messages(issue_messages)

        is_approved = rec.review_status == "APPROVED_BY_CLERK" and rec.clerk_confirmed
        validation_status = val_result.overall_status
        if duplicate_flagged and validation_status == "READY FOR CLERK APPROVAL":
            validation_status = "HUMAN REVIEW REQUIRED"

        if is_approved:
            clerk_approval_status = "Approved by Clerk"
            lifecycle_bucket = "APPROVED"
            decision_reason = (
                "All deterministic validation checks passed and clerk explicitly confirmed the record."
            )
            recommended_action = (
                "Record approved for review history only. No payment was initiated by this application."
            )
        elif validation_status == "READY FOR CLERK APPROVAL":
            clerk_approval_status = "Human Review Required"
            lifecycle_bucket = "READY_FOR_APPROVAL"
            decision_reason = (
                "Automated checks passed, but clerk has not confirmed/approved this record."
            )
            recommended_action = (
                "Review the original invoice and complete explicit clerk confirmation to approve."
            )
        else:
            clerk_approval_status = "Human Review Required"
            lifecycle_bucket = "HUMAN_REVIEW_REQUIRED"
            blocking_msgs = [c.message for c in val_result.checks if c.blocks_approval]
            if not blocking_msgs and rec.validation_warnings:
                blocking_msgs = list(rec.validation_warnings)
            if blocking_msgs:
                decision_reason = "; ".join(_dedupe_messages(blocking_msgs))
            elif rec.review_status == "APPROVED_BY_CLERK" and not rec.clerk_confirmed:
                decision_reason = "Record lacks explicit clerk confirmation flag."
            else:
                decision_reason = "Flagged for human review before approval."

            if duplicate_flagged:
                recommended_action = (
                    "Verify against the existing matching record in Invoice History before any payment action."
                )
            elif any("missing" in m.lower() for m in blocking_msgs):
                recommended_action = (
                    "Obtain missing invoice information from the supplier or inspect the original document."
                )
            elif any("does not match" in m.lower() or "mismatch" in m.lower() for m in blocking_msgs):
                recommended_action = (
                    "Recheck extracted numbers against the original invoice or contact the supplier for correction."
                )
            else:
                recommended_action = (
                    "Manually review flagged issues against the original invoice before approving."
                )

        rows.append(
            ReportRow(
                record_id=rec.id,
                invoice_number=clean_text(rec.invoice_number) or NOT_AVAILABLE,
                vendor_name=clean_text(rec.vendor_name) or NOT_AVAILABLE,
                invoice_date=clean_text(rec.invoice_date) or NOT_AVAILABLE,
                due_date=clean_text(rec.due_date) or NOT_AVAILABLE,
                # Purchase order number is not stored in the current SQLite schema.
                po_number=NOT_AVAILABLE,
                currency=normalize_currency(rec.currency) or NOT_AVAILABLE,
                subtotal_raw=clean_text(rec.subtotal),
                discount_raw=clean_text(rec.discount),
                other_charges_raw=clean_text(rec.other_charges),
                tax_raw=clean_text(rec.tax),
                total_raw=clean_text(rec.total),
                processed_at_utc=rec.created_at,
                processed_at_local=format_timestamp_in_tz(rec.created_at, tz_name),
                validation_status=validation_status,
                clerk_approval_status=clerk_approval_status,
                lifecycle_bucket=lifecycle_bucket,
                clerk_confirmed=rec.clerk_confirmed,
                duplicate_flagged=duplicate_flagged,
                duplicate_result=duplicate_result,
                validation_issues=issues,
                decision_reason=decision_reason,
                recommended_action=recommended_action,
                line_items=list(rec.line_items),
                data_source=rec.data_source,
                file_name=clean_text(rec.file_name) or NOT_AVAILABLE,
            )
        )
    return rows


def sort_records_by_processing_time(records: list[SavedInvoiceRecord]) -> list[SavedInvoiceRecord]:
    """Sort newest processed first with stable record ID tie-breaker."""
    return sorted(
        records,
        key=lambda r: (parse_processing_timestamp(r.created_at), r.id),
        reverse=True,
    )


def select_daily_records(
    records: list[SavedInvoiceRecord],
    target_date: date,
    tz_name: str = DEFAULT_TIMEZONE,
) -> list[SavedInvoiceRecord]:
    """Return records processed on `target_date` in the specified timezone."""
    tz = ZoneInfo(tz_name)
    matched = [
        rec
        for rec in records
        if parse_processing_timestamp(rec.created_at).astimezone(tz).date() == target_date
    ]
    return sort_records_by_processing_time(matched)


def select_last_n_records(
    records: list[SavedInvoiceRecord],
    n: int,
) -> list[SavedInvoiceRecord]:
    """Return the `n` most recently processed records (handles fewer available records)."""
    if n < 1:
        raise ValueError("Number of invoices (N) must be at least 1.")
    return sort_records_by_processing_time(records)[:n]


def search_records_by_invoice_number(
    records: list[SavedInvoiceRecord],
    invoice_number_query: str,
) -> list[SavedInvoiceRecord]:
    """Find records matching an invoice number query, preserving leading zeros."""
    norm_query = normalize_identifier(invoice_number_query)
    if not norm_query:
        return []
    matched = [
        rec
        for rec in records
        if norm_query in (normalize_identifier(rec.invoice_number) or "")
    ]
    return sort_records_by_processing_time(matched)


def filter_rows_by_status(rows: list[ReportRow], status_filter: str) -> list[ReportRow]:
    """Filter enriched report rows using only statuses supported by the application."""
    if status_filter == "All":
        return list(rows)
    if status_filter == "Approved by Clerk":
        return [r for r in rows if r.lifecycle_bucket == "APPROVED"]
    if status_filter == "Ready for Clerk Approval":
        return [r for r in rows if r.lifecycle_bucket == "READY_FOR_APPROVAL"]
    if status_filter == "Human Review Required":
        return [r for r in rows if r.lifecycle_bucket == "HUMAN_REVIEW_REQUIRED"]
    raise ValueError(f"Unsupported status filter: {status_filter}")


def compute_summary(rows: list[ReportRow]) -> ReportSummary:
    """Compute mutually exclusive status counts and currency-grouped totals."""
    approved = sum(1 for r in rows if r.lifecycle_bucket == "APPROVED")
    ready = sum(1 for r in rows if r.lifecycle_bucket == "READY_FOR_APPROVAL")
    human_review = sum(1 for r in rows if r.lifecycle_bucket == "HUMAN_REVIEW_REQUIRED")
    duplicates = sum(1 for r in rows if r.duplicate_flagged)

    currency_totals: dict[str, Decimal] = {}
    for row in rows:
        dec_total, is_valid = parse_decimal(row.total_raw)
        if dec_total is None or not is_valid:
            continue
        cur_key = row.currency if row.currency != NOT_AVAILABLE else "Unspecified"
        currency_totals[cur_key] = currency_totals.get(cur_key, Decimal("0")) + dec_total

    sorted_totals = dict(sorted(currency_totals.items()))
    return ReportSummary(
        total_records=len(rows),
        approved_count=approved,
        ready_for_approval_count=ready,
        human_review_count=human_review,
        duplicate_flagged_count=duplicates,
        currency_totals=sorted_totals,
    )


def build_report_payload(
    *,
    report_type: str,
    filters_label: str,
    selected_records: list[SavedInvoiceRecord],
    all_records: list[SavedInvoiceRecord],
    tz_name: str = DEFAULT_TIMEZONE,
    status_filter: str = "All",
    is_single_invoice: bool = False,
) -> ReportPayload:
    """Assemble a complete ReportPayload ready for UI preview and binary exports."""
    tz = ZoneInfo(tz_name)
    now_label = f"{datetime.now(tz).strftime('%Y-%m-%d %H:%M:%S')} {tz_name}"
    enriched = enrich_records(selected_records, all_records, tz_name=tz_name)
    filtered = filter_rows_by_status(enriched, status_filter)
    summary = compute_summary(filtered)
    return ReportPayload(
        report_type=report_type,
        filters_label=filters_label,
        timezone_name=tz_name,
        generated_at_label=now_label,
        rows=filtered,
        summary=summary,
        is_single_invoice=is_single_invoice,
    )


def build_report_filename(
    payload: ReportPayload,
    extension: str,
    selected_date: Optional[date] = None,
    last_n: Optional[int] = None,
) -> str:
    """Create a descriptive, filesystem-safe filename for Excel/PDF downloads."""
    ext = extension.lstrip(".").lower()
    today_str = datetime.now(ZoneInfo(payload.timezone_name)).strftime("%Y-%m-%d")

    if payload.report_type == "Daily" and selected_date is not None:
        stem = f"SmartDocs_Daily_{selected_date.isoformat()}"
    elif payload.report_type == "Last N Invoices" and last_n is not None:
        stem = f"SmartDocs_Last_{last_n}_Invoices_{today_str}"
    elif payload.is_single_invoice and payload.rows:
        row = payload.rows[0]
        inv_part = sanitize_filename_part(row.invoice_number, "NoNumber")
        stem = f"SmartDocs_Invoice_{inv_part}_ID{row.record_id}"
    else:
        stem = f"SmartDocs_Report_{today_str}"
    return f"{stem}.{ext}"


def _format_amount_text(raw: Optional[str]) -> str:
    if raw is None or not str(raw).strip():
        return NOT_AVAILABLE
    dec, is_valid = parse_decimal(raw)
    if dec is not None and is_valid:
        return f"{dec:,.2f}"
    return str(raw)


def _write_excel_amount(cell, raw: Optional[str]) -> None:
    """Write a numeric amount safely as a number if valid, else sanitized text."""
    if raw is None or not str(raw).strip():
        cell.value = NOT_AVAILABLE
        cell.number_format = "@"
        return
    dec, is_valid = parse_decimal(raw)
    if dec is not None and is_valid:
        cell.value = float(dec)
        cell.number_format = "#,##0.00"
        return
    cell.value = sanitize_spreadsheet_text(raw)
    cell.number_format = "@"


def _auto_fit_columns(ws, min_width: int = 12, max_width: int = 48) -> None:
    for col_idx in range(1, ws.max_column + 1):
        col_letter = get_column_letter(col_idx)
        longest = min_width
        for row_idx in range(1, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            first_line = max((len(line) for line in str(val).splitlines()), default=0)
            longest = max(longest, min(first_line + 3, max_width))
        ws.column_dimensions[col_letter].width = longest


def generate_excel_report(payload: ReportPayload) -> bytes:
    """Generate a professionally formatted .xlsx workbook in memory (BytesIO)."""
    wb = Workbook()

    navy_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    sub_fill = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    green_fill = PatternFill(start_color="ECFDF5", end_color="ECFDF5", fill_type="solid")
    amber_fill = PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid")
    red_fill = PatternFill(start_color="FEF2F2", end_color="FEF2F2", fill_type="solid")

    header_font = Font(bold=True, color="FFFFFF", size=10.5)
    title_font = Font(bold=True, color="1E3A8A", size=14)
    bold_font = Font(bold=True, color="0F172A", size=10)
    thin_border = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )
    wrap_top = Alignment(wrap_text=True, vertical="top")

    # ------------------------------------------------------------------
    # Sheet 1: Summary
    # ------------------------------------------------------------------
    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum["A1"] = "SmartDocs Invoice Processing Report"
    ws_sum["A1"].font = title_font
    ws_sum.merge_cells("A1:B1")

    meta_rows = [
        ("Report Type", payload.report_type),
        ("Filters Applied", payload.filters_label),
        ("Timezone", payload.timezone_name),
        ("Generated At", payload.generated_at_label),
        ("Source of Truth", "Local SQLite Invoice History (fictional demo records)"),
    ]
    row_cursor = 3
    for label, value in meta_rows:
        c1 = ws_sum.cell(row=row_cursor, column=1, value=label)
        c2 = ws_sum.cell(row=row_cursor, column=2, value=sanitize_spreadsheet_text(value))
        c1.font = bold_font
        c1.fill = sub_fill
        c1.border = thin_border
        c2.border = thin_border
        c2.alignment = wrap_top
        row_cursor += 1

    row_cursor += 1
    ws_sum.cell(row=row_cursor, column=1, value="Metric").font = header_font
    ws_sum.cell(row=row_cursor, column=1).fill = navy_fill
    ws_sum.cell(row=row_cursor, column=2, value="Count").font = header_font
    ws_sum.cell(row=row_cursor, column=2).fill = navy_fill
    row_cursor += 1

    s = payload.summary
    stat_rows = [
        ("Total Selected Invoice Records", s.total_records),
        ("Approved by Clerk (Confirmed)", s.approved_count),
        ("Ready for Clerk Approval (Not Yet Approved)", s.ready_for_approval_count),
        ("Human Review Required", s.human_review_count),
        ("Duplicate-Flagged Records (may overlap with Human Review)", s.duplicate_flagged_count),
    ]
    for label, count in stat_rows:
        c1 = ws_sum.cell(row=row_cursor, column=1, value=label)
        c2 = ws_sum.cell(row=row_cursor, column=2, value=count)
        c1.border = thin_border
        c2.border = thin_border
        c2.number_format = "#,##0"
        row_cursor += 1

    row_cursor += 1
    ws_sum.cell(row=row_cursor, column=1, value="Currency").font = header_font
    ws_sum.cell(row=row_cursor, column=1).fill = navy_fill
    ws_sum.cell(row=row_cursor, column=2, value="Total Amount").font = header_font
    ws_sum.cell(row=row_cursor, column=2).fill = navy_fill
    row_cursor += 1

    if s.currency_totals:
        for cur, amt in s.currency_totals.items():
            c1 = ws_sum.cell(row=row_cursor, column=1, value=sanitize_spreadsheet_text(cur))
            c2 = ws_sum.cell(row=row_cursor, column=2, value=float(amt))
            c1.border = thin_border
            c2.border = thin_border
            c2.number_format = "#,##0.00"
            row_cursor += 1
    else:
        c1 = ws_sum.cell(row=row_cursor, column=1, value=NOT_AVAILABLE)
        c2 = ws_sum.cell(row=row_cursor, column=2, value="No numeric totals available")
        c1.border = thin_border
        c2.border = thin_border
        row_cursor += 1

    row_cursor += 1
    note = ws_sum.cell(
        row=row_cursor,
        column=1,
        value=(
            "Notes: Different currencies are never combined into a single total. "
            "Approved + Ready for Clerk Approval + Human Review Required = Total Selected Records "
            "(no double-counting). Duplicate-flagged records may overlap with Human Review Required. "
            "Automated validation status is distinct from explicit clerk approval. "
            "This application never initiates real payments."
        ),
    )
    ws_sum.merge_cells(start_row=row_cursor, start_column=1, end_row=row_cursor, end_column=2)
    note.alignment = wrap_top
    note.font = Font(italic=True, color="475569", size=9)

    ws_sum.column_dimensions["A"].width = 50
    ws_sum.column_dimensions["B"].width = 38

    # ------------------------------------------------------------------
    # Sheet 2: Invoice Details
    # ------------------------------------------------------------------
    ws_det = wb.create_sheet("Invoice Details")
    det_headers = [
        "Record ID",
        "Invoice Number",
        "Vendor Name",
        "Invoice Date",
        "Due Date",
        "PO Number",
        "Currency",
        "Subtotal",
        "Discount",
        "Shipping / Other Charges",
        "Tax",
        "Total Amount",
        f"Processed At ({payload.timezone_name})",
        "Validation Status",
        "Clerk Approval Status",
        "Duplicate Flagged",
        "Duplicate Detection Result",
        "Reason for Approval / Human Review",
        "Recommended Next Action",
        "Validation Issues",
        "Data Source",
        "Source File",
    ]
    ws_det.append(det_headers)
    for col_idx in range(1, len(det_headers) + 1):
        cell = ws_det.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = navy_fill
        cell.border = thin_border
        cell.alignment = Alignment(wrap_text=True, vertical="center")

    for row_offset, r in enumerate(payload.rows, start=2):
        ws_det.cell(row=row_offset, column=1, value=r.record_id).number_format = "0"

        inv_cell = ws_det.cell(row=row_offset, column=2, value=sanitize_spreadsheet_text(r.invoice_number))
        inv_cell.data_type = "s"
        inv_cell.number_format = "@"

        ws_det.cell(row=row_offset, column=3, value=sanitize_spreadsheet_text(r.vendor_name))
        ws_det.cell(row=row_offset, column=4, value=sanitize_spreadsheet_text(r.invoice_date)).number_format = "@"
        ws_det.cell(row=row_offset, column=5, value=sanitize_spreadsheet_text(r.due_date)).number_format = "@"
        ws_det.cell(row=row_offset, column=6, value=sanitize_spreadsheet_text(r.po_number)).number_format = "@"
        ws_det.cell(row=row_offset, column=7, value=sanitize_spreadsheet_text(r.currency)).number_format = "@"

        _write_excel_amount(ws_det.cell(row=row_offset, column=8), r.subtotal_raw)
        _write_excel_amount(ws_det.cell(row=row_offset, column=9), r.discount_raw)
        _write_excel_amount(ws_det.cell(row=row_offset, column=10), r.other_charges_raw)
        _write_excel_amount(ws_det.cell(row=row_offset, column=11), r.tax_raw)
        _write_excel_amount(ws_det.cell(row=row_offset, column=12), r.total_raw)

        ws_det.cell(row=row_offset, column=13, value=r.processed_at_local).number_format = "@"
        val_cell = ws_det.cell(row=row_offset, column=14, value=r.validation_status)
        clerk_cell = ws_det.cell(row=row_offset, column=15, value=r.clerk_approval_status)
        dup_flag_cell = ws_det.cell(row=row_offset, column=16, value="Yes" if r.duplicate_flagged else "No")
        ws_det.cell(row=row_offset, column=17, value=sanitize_spreadsheet_text(r.duplicate_result))
        ws_det.cell(row=row_offset, column=18, value=sanitize_spreadsheet_text(r.decision_reason))
        ws_det.cell(row=row_offset, column=19, value=sanitize_spreadsheet_text(r.recommended_action))
        issues_joined = "\n".join(r.validation_issues) if r.validation_issues else "None"
        ws_det.cell(row=row_offset, column=20, value=sanitize_spreadsheet_text(issues_joined))
        ws_det.cell(row=row_offset, column=21, value=sanitize_spreadsheet_text(r.data_source))
        ws_det.cell(row=row_offset, column=22, value=sanitize_spreadsheet_text(r.file_name))

        for col_idx in range(1, len(det_headers) + 1):
            c = ws_det.cell(row=row_offset, column=col_idx)
            c.border = thin_border
            c.alignment = wrap_top
            if row_offset % 2 == 1:
                c.fill = zebra_fill

        if r.lifecycle_bucket == "APPROVED":
            clerk_cell.fill = green_fill
        else:
            clerk_cell.fill = amber_fill
        if r.validation_status == "READY FOR CLERK APPROVAL":
            val_cell.fill = green_fill
        else:
            val_cell.fill = amber_fill
        if r.duplicate_flagged:
            dup_flag_cell.fill = red_fill

    ws_det.freeze_panes = "A2"
    ws_det.auto_filter.ref = f"A1:{get_column_letter(len(det_headers))}{max(1, ws_det.max_row)}"
    _auto_fit_columns(ws_det, min_width=12, max_width=45)

    # ------------------------------------------------------------------
    # Sheet 3: Validation Issues
    # ------------------------------------------------------------------
    ws_iss = wb.create_sheet("Validation Issues")
    iss_headers = [
        "Record ID",
        "Invoice Number",
        "Vendor Name",
        "Validation Status",
        "Duplicate Flagged",
        "Issue Detail",
        "Recommended Next Action",
    ]
    ws_iss.append(iss_headers)
    for col_idx in range(1, len(iss_headers) + 1):
        c = ws_iss.cell(row=1, column=col_idx)
        c.font = header_font
        c.fill = navy_fill
        c.border = thin_border

    iss_row = 2
    for r in payload.rows:
        issues_list = r.validation_issues if r.validation_issues else []
        for issue_text in issues_list:
            ws_iss.cell(row=iss_row, column=1, value=r.record_id).number_format = "0"
            inv_c = ws_iss.cell(row=iss_row, column=2, value=sanitize_spreadsheet_text(r.invoice_number))
            inv_c.data_type = "s"
            inv_c.number_format = "@"
            ws_iss.cell(row=iss_row, column=3, value=sanitize_spreadsheet_text(r.vendor_name))
            ws_iss.cell(row=iss_row, column=4, value=r.validation_status)
            ws_iss.cell(row=iss_row, column=5, value="Yes" if r.duplicate_flagged else "No")
            ws_iss.cell(row=iss_row, column=6, value=sanitize_spreadsheet_text(issue_text))
            ws_iss.cell(row=iss_row, column=7, value=sanitize_spreadsheet_text(r.recommended_action))
            for col_idx in range(1, len(iss_headers) + 1):
                cell = ws_iss.cell(row=iss_row, column=col_idx)
                cell.border = thin_border
                cell.alignment = wrap_top
            iss_row += 1

    ws_iss.freeze_panes = "A2"
    ws_iss.auto_filter.ref = f"A1:{get_column_letter(len(iss_headers))}{max(1, ws_iss.max_row)}"
    _auto_fit_columns(ws_iss, min_width=14, max_width=52)

    # ------------------------------------------------------------------
    # Sheet 4: Line Items
    # ------------------------------------------------------------------
    ws_li = wb.create_sheet("Line Items")
    li_headers = [
        "Record ID",
        "Invoice Number",
        "Vendor Name",
        "Currency",
        "Line #",
        "Description",
        "Quantity",
        "Unit Price",
        "Line Total",
    ]
    ws_li.append(li_headers)
    for col_idx in range(1, len(li_headers) + 1):
        c = ws_li.cell(row=1, column=col_idx)
        c.font = header_font
        c.fill = navy_fill
        c.border = thin_border

    li_row = 2
    for r in payload.rows:
        for idx, item in enumerate(r.line_items, start=1):
            ws_li.cell(row=li_row, column=1, value=r.record_id).number_format = "0"
            inv_c = ws_li.cell(row=li_row, column=2, value=sanitize_spreadsheet_text(r.invoice_number))
            inv_c.data_type = "s"
            inv_c.number_format = "@"
            ws_li.cell(row=li_row, column=3, value=sanitize_spreadsheet_text(r.vendor_name))
            ws_li.cell(row=li_row, column=4, value=sanitize_spreadsheet_text(r.currency)).number_format = "@"
            ws_li.cell(row=li_row, column=5, value=idx).number_format = "0"
            ws_li.cell(row=li_row, column=6, value=sanitize_spreadsheet_text(item.description))
            _write_excel_amount(ws_li.cell(row=li_row, column=7), item.quantity)
            _write_excel_amount(ws_li.cell(row=li_row, column=8), item.unit_price)
            _write_excel_amount(ws_li.cell(row=li_row, column=9), item.line_total)
            for col_idx in range(1, len(li_headers) + 1):
                cell = ws_li.cell(row=li_row, column=col_idx)
                cell.border = thin_border
                cell.alignment = wrap_top
            li_row += 1

    ws_li.freeze_panes = "A2"
    ws_li.auto_filter.ref = f"A1:{get_column_letter(len(li_headers))}{max(1, ws_li.max_row)}"
    _auto_fit_columns(ws_li, min_width=12, max_width=50)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class _NumberedCanvas(Canvas):
    """Canvas subclass that prints 'Page X of Y' in the footer of every page."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(num_pages)
            super().showPage()
        super().save()

    def _draw_footer(self, page_count: int):
        page_w, _ = self._pagesize
        self.saveState()
        self.setStrokeColor(colors.HexColor("#CBD5E1"))
        self.line(15 * mm, 13 * mm, page_w - 15 * mm, 13 * mm)
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748B"))
        self.drawString(
            15 * mm,
            8 * mm,
            "SmartDocs Invoice Review — Fictional Prototype Data | Never initiates real payments",
        )
        self.drawRightString(
            page_w - 15 * mm,
            8 * mm,
            f"Page {self._pageNumber} of {page_count}",
        )
        self.restoreState()


def _pdf_p(text: Optional[str], style: ParagraphStyle) -> Paragraph:
    safe = escape(text if (text is not None and str(text).strip()) else NOT_AVAILABLE)
    safe = safe.replace("\n", "<br/>")
    return Paragraph(safe, style)


def generate_pdf_report(payload: ReportPayload) -> bytes:
    """Generate a multi-page, professionally formatted PDF report in memory."""
    buf = io.BytesIO()
    pagesize = A4 if payload.is_single_invoice else landscape(A4)
    doc = SimpleDocTemplate(
        buf,
        pagesize=pagesize,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=18 * mm,
        title="SmartDocs Invoice Processing Report",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontSize=16,
        textColor=colors.HexColor("#1E3A8A"),
        spaceAfter=4,
    )
    h2_style = ParagraphStyle(
        "SectionH2",
        parent=styles["Heading2"],
        fontSize=11,
        textColor=colors.HexColor("#1E3A8A"),
        spaceBefore=10,
        spaceAfter=4,
    )
    meta_style = ParagraphStyle(
        "Meta",
        parent=styles["Normal"],
        fontSize=8.5,
        textColor=colors.HexColor("#334155"),
        leading=11,
    )
    cell_style = ParagraphStyle(
        "Cell",
        parent=styles["Normal"],
        fontSize=7.4,
        textColor=colors.HexColor("#0F172A"),
        leading=9.2,
    )
    hdr_style = ParagraphStyle(
        "Hdr",
        parent=styles["Normal"],
        fontSize=7.6,
        fontName="Helvetica-Bold",
        textColor=colors.white,
        leading=9.4,
    )

    navy = colors.HexColor("#1E3A8A")
    light_bg = colors.HexColor("#F1F5F9")
    border_col = colors.HexColor("#CBD5E1")
    usable_width = pagesize[0] - doc.leftMargin - doc.rightMargin

    story: list = []

    story.append(Paragraph("SmartDocs Invoice Processing Report", title_style))
    meta_html = (
        f"<b>Report Type:</b> {escape(payload.report_type)} &nbsp;|&nbsp; "
        f"<b>Filters:</b> {escape(payload.filters_label)}<br/>"
        f"<b>Generated:</b> {escape(payload.generated_at_label)} &nbsp;|&nbsp; "
        f"<b>Timezone:</b> {escape(payload.timezone_name)}"
    )
    story.append(Paragraph(meta_html, meta_style))
    story.append(Spacer(1, 6))

    # Summary Statistics
    s = payload.summary
    story.append(Paragraph("Summary Statistics", h2_style))
    summary_data = [
        [_pdf_p("Metric", hdr_style), _pdf_p("Value", hdr_style)],
        [_pdf_p("Total Selected Invoice Records", cell_style), _pdf_p(str(s.total_records), cell_style)],
        [_pdf_p("Approved by Clerk (Confirmed)", cell_style), _pdf_p(str(s.approved_count), cell_style)],
        [
            _pdf_p("Ready for Clerk Approval (Not Yet Approved)", cell_style),
            _pdf_p(str(s.ready_for_approval_count), cell_style),
        ],
        [_pdf_p("Human Review Required", cell_style), _pdf_p(str(s.human_review_count), cell_style)],
        [
            _pdf_p("Duplicate-Flagged Records (may overlap with Human Review)", cell_style),
            _pdf_p(str(s.duplicate_flagged_count), cell_style),
        ],
    ]
    if s.currency_totals:
        for cur, amt in s.currency_totals.items():
            summary_data.append(
                [
                    _pdf_p(f"Total Amount ({cur})", cell_style),
                    _pdf_p(f"{cur} {amt:,.2f}", cell_style),
                ]
            )
    else:
        summary_data.append([_pdf_p("Total Amount by Currency", cell_style), _pdf_p(NOT_AVAILABLE, cell_style)])

    sum_table = Table(summary_data, colWidths=[usable_width * 0.65, usable_width * 0.35], repeatRows=1)
    sum_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), navy),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, light_bg]),
                ("GRID", (0, 0), (-1, -1), 0.4, border_col),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(sum_table)
    story.append(
        Paragraph(
            "<i>Note: Different currencies are never combined. Status counts do not double-count records "
            "(Approved + Ready + Human Review = Total). Duplicate flags may overlap with Human Review Required.</i>",
            meta_style,
        )
    )

    if not payload.rows:
        story.append(Spacer(1, 10))
        story.append(Paragraph("No invoice records matched the selected filters.", meta_style))
        doc.build(story, canvasmaker=_NumberedCanvas)
        return buf.getvalue()

    if payload.is_single_invoice:
        # Detailed individual invoice view with full fields & line items
        r = payload.rows[0]
        story.append(Paragraph(f"Invoice Details — Record #{r.record_id}", h2_style))
        detail_pairs = [
            ("Record ID", str(r.record_id)),
            ("Invoice Number", r.invoice_number),
            ("Vendor Name", r.vendor_name),
            ("Invoice Date", r.invoice_date),
            ("Due Date", r.due_date),
            ("Purchase Order Number", r.po_number),
            ("Currency", r.currency),
            ("Subtotal", _format_amount_text(r.subtotal_raw)),
            ("Discount", _format_amount_text(r.discount_raw)),
            ("Shipping / Other Charges", _format_amount_text(r.other_charges_raw)),
            ("Tax", _format_amount_text(r.tax_raw)),
            ("Total Amount", _format_amount_text(r.total_raw)),
            ("Processed At", r.processed_at_local),
            ("Automated Validation Status", r.validation_status),
            ("Clerk Approval Status", r.clerk_approval_status),
            ("Duplicate Detection Result", r.duplicate_result),
            ("Reason for Decision", r.decision_reason),
            ("Recommended Next Action", r.recommended_action),
            ("Validation Issues", "\n".join(r.validation_issues) if r.validation_issues else "None"),
            ("Source File", r.file_name),
        ]
        det_table_data = [[_pdf_p("Field", hdr_style), _pdf_p("Value", hdr_style)]] + [
            [_pdf_p(k, cell_style), _pdf_p(v, cell_style)] for k, v in detail_pairs
        ]
        det_table = Table(
            det_table_data, colWidths=[usable_width * 0.30, usable_width * 0.70], repeatRows=1
        )
        det_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), navy),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, light_bg]),
                    ("GRID", (0, 0), (-1, -1), 0.4, border_col),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.append(det_table)

        story.append(Paragraph("Line Items", h2_style))
        if r.line_items:
            li_data = [
                [
                    _pdf_p("#", hdr_style),
                    _pdf_p("Description", hdr_style),
                    _pdf_p("Qty", hdr_style),
                    _pdf_p("Unit Price", hdr_style),
                    _pdf_p("Line Total", hdr_style),
                ]
            ]
            for idx, item in enumerate(r.line_items, start=1):
                li_data.append(
                    [
                        _pdf_p(str(idx), cell_style),
                        _pdf_p(item.description, cell_style),
                        _pdf_p(_format_amount_text(item.quantity), cell_style),
                        _pdf_p(_format_amount_text(item.unit_price), cell_style),
                        _pdf_p(_format_amount_text(item.line_total), cell_style),
                    ]
                )
            li_table = Table(
                li_data,
                colWidths=[
                    usable_width * 0.06,
                    usable_width * 0.50,
                    usable_width * 0.12,
                    usable_width * 0.16,
                    usable_width * 0.16,
                ],
                repeatRows=1,
            )
            li_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), navy),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, light_bg]),
                        ("GRID", (0, 0), (-1, -1), 0.4, border_col),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            story.append(li_table)
        else:
            story.append(Paragraph("No line items available for this invoice.", meta_style))
    else:
        # Multi-invoice readable summary table (landscape A4)
        story.append(Paragraph("Invoice Processing Details", h2_style))
        col_headers = [
            "ID",
            "Invoice #",
            "Vendor",
            "Inv Date",
            "Currency",
            "Total",
            "Processed",
            "Validation Status",
            "Clerk Status",
            "Duplicate",
        ]
        col_widths = [
            usable_width * 0.04,
            usable_width * 0.11,
            usable_width * 0.18,
            usable_width * 0.08,
            usable_width * 0.07,
            usable_width * 0.09,
            usable_width * 0.13,
            usable_width * 0.12,
            usable_width * 0.11,
            usable_width * 0.07,
        ]
        table_data = [[_pdf_p(h, hdr_style) for h in col_headers]]
        for r in payload.rows:
            table_data.append(
                [
                    _pdf_p(str(r.record_id), cell_style),
                    _pdf_p(r.invoice_number, cell_style),
                    _pdf_p(r.vendor_name, cell_style),
                    _pdf_p(r.invoice_date, cell_style),
                    _pdf_p(r.currency, cell_style),
                    _pdf_p(_format_amount_text(r.total_raw), cell_style),
                    _pdf_p(r.processed_at_local, cell_style),
                    _pdf_p(r.validation_status, cell_style),
                    _pdf_p(r.clerk_approval_status, cell_style),
                    _pdf_p("Yes" if r.duplicate_flagged else "No", cell_style),
                ]
            )
        tbl = Table(table_data, colWidths=col_widths, repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), navy),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, light_bg]),
                    ("GRID", (0, 0), (-1, -1), 0.35, border_col),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        story.append(tbl)

        # Detailed reasons & recommended actions section
        story.append(Paragraph("Decision Reasons, Issues & Recommended Actions", h2_style))
        reason_data = [
            [
                _pdf_p("ID / Invoice #", hdr_style),
                _pdf_p("Decision Reason & Duplicate Result", hdr_style),
                _pdf_p("Validation Issues", hdr_style),
                _pdf_p("Recommended Next Action", hdr_style),
            ]
        ]
        for r in payload.rows:
            issues_txt = "\n".join(r.validation_issues) if r.validation_issues else "None"
            reason_txt = f"{r.decision_reason}\nDuplicate check: {r.duplicate_result}"
            reason_data.append(
                [
                    _pdf_p(f"#{r.record_id}\n{r.invoice_number}", cell_style),
                    _pdf_p(reason_txt, cell_style),
                    _pdf_p(issues_txt, cell_style),
                    _pdf_p(r.recommended_action, cell_style),
                ]
            )
        rtbl = Table(
            reason_data,
            colWidths=[
                usable_width * 0.13,
                usable_width * 0.31,
                usable_width * 0.31,
                usable_width * 0.25,
            ],
            repeatRows=1,
        )
        rtbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), navy),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, light_bg]),
                    ("GRID", (0, 0), (-1, -1), 0.35, border_col),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                ]
            )
        )
        story.append(rtbl)

    doc.build(story, canvasmaker=_NumberedCanvas)
    return buf.getvalue()

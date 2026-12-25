"""Deterministic invoice validation independent of the AI model.

All monetary math uses Python's Decimal type with a documented rounding
tolerance of 0.02 in the invoice currency.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Optional

from database import find_potential_duplicates
from models import DuplicateMatch, InvoiceData, ValidationCheck, ValidationResult
from utils import clean_text, format_decimal, parse_date, parse_decimal

ROUNDING_TOLERANCE = Decimal("0.02")

DUPLICATE_MESSAGE = (
    "Possible duplicate invoice detected. An invoice with this vendor and invoice number "
    "already exists. Human verification is required."
)


def validate_invoice(
    invoice: InvoiceData,
    file_hash: Optional[str] = None,
    db_path: Optional[str | Path] = None,
    duplicate_matches: Optional[list[DuplicateMatch]] = None,
) -> ValidationResult:
    """Run all deterministic validation checks on an InvoiceData object.

    If ``duplicate_matches`` is not supplied, this function queries SQLite via
    ``find_potential_duplicates``.
    """
    checks: list[ValidationCheck] = []

    vendor = clean_text(invoice.vendor_name)
    inv_number = clean_text(invoice.invoice_number)
    inv_date_raw = clean_text(invoice.invoice_date)
    due_date_raw = clean_text(invoice.due_date)
    currency = clean_text(invoice.currency)

    # 1. Missing vendor name
    if vendor:
        checks.append(
            ValidationCheck(
                code="vendor_present",
                label="Vendor Name",
                status="PASS",
                message=f"Vendor name is present: {vendor}.",
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="vendor_present",
                label="Vendor Name",
                status="FAIL",
                message="Vendor name is missing.",
                blocks_approval=True,
            )
        )

    # 2. Missing invoice number
    if inv_number:
        checks.append(
            ValidationCheck(
                code="invoice_number_present",
                label="Invoice Number",
                status="PASS",
                message=f"Invoice number is present: {inv_number}.",
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="invoice_number_present",
                label="Invoice Number",
                status="FAIL",
                message="Invoice number is missing.",
                blocks_approval=True,
            )
        )

    # 3 & 7. Invoice date presence and format
    inv_date, inv_date_valid = parse_date(inv_date_raw)
    if not inv_date_raw:
        checks.append(
            ValidationCheck(
                code="invoice_date",
                label="Invoice Date",
                status="FAIL",
                message="Invoice date is missing.",
                blocks_approval=True,
            )
        )
    elif not inv_date_valid:
        checks.append(
            ValidationCheck(
                code="invoice_date",
                label="Invoice Date",
                status="FAIL",
                message=f"Invoice date format is invalid: '{inv_date_raw}'. Use YYYY-MM-DD.",
                blocks_approval=True,
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="invoice_date",
                label="Invoice Date",
                status="PASS",
                message=f"Invoice date is valid: {inv_date.isoformat()}.",
            )
        )

    # 7 & 8. Due date format and consistency with invoice date
    due_date, due_date_valid = parse_date(due_date_raw)
    if not due_date_raw:
        checks.append(
            ValidationCheck(
                code="due_date",
                label="Due Date",
                status="WARNING",
                message="Due date is not provided on the invoice.",
                blocks_approval=False,
            )
        )
    elif not due_date_valid:
        checks.append(
            ValidationCheck(
                code="due_date",
                label="Due Date",
                status="FAIL",
                message=f"Due date format is invalid: '{due_date_raw}'. Use YYYY-MM-DD.",
                blocks_approval=True,
            )
        )
    elif inv_date and due_date and due_date < inv_date:
        checks.append(
            ValidationCheck(
                code="due_date",
                label="Due Date",
                status="FAIL",
                message=(
                    f"Due date ({due_date.isoformat()}) is earlier than invoice date "
                    f"({inv_date.isoformat()})."
                ),
                blocks_approval=True,
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="due_date",
                label="Due Date",
                status="PASS",
                message=f"Due date is valid: {due_date.isoformat()}.",
            )
        )

    # 5. Missing currency
    if currency:
        checks.append(
            ValidationCheck(
                code="currency_present",
                label="Currency",
                status="PASS",
                message=f"Currency is present: {currency}.",
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="currency_present",
                label="Currency",
                status="FAIL",
                message="Currency is missing.",
                blocks_approval=True,
            )
        )

    # Parse monetary amounts strictly using Decimal
    subtotal, subtotal_valid = parse_decimal(invoice.subtotal)
    tax, tax_valid = parse_decimal(invoice.tax)
    discount, discount_valid = parse_decimal(invoice.discount)
    other_charges, other_valid = parse_decimal(invoice.other_charges)
    total, total_valid = parse_decimal(invoice.total)

    # 4. Missing or invalid grand total
    if not clean_text(invoice.total):
        checks.append(
            ValidationCheck(
                code="total_present",
                label="Grand Total",
                status="FAIL",
                message="Grand total is missing.",
                blocks_approval=True,
            )
        )
    elif not total_valid:
        checks.append(
            ValidationCheck(
                code="total_present",
                label="Grand Total",
                status="FAIL",
                message=f"Grand total is invalid: '{invoice.total}'.",
                blocks_approval=True,
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="total_present",
                label="Grand Total",
                status="PASS",
                message=f"Grand total parsed successfully: {format_decimal(total)}.",
            )
        )

    # 9. Negative or invalid amounts requiring review
    amount_issues: list[str] = []
    amount_fields = [
        ("Subtotal", invoice.subtotal, subtotal, subtotal_valid),
        ("Tax", invoice.tax, tax, tax_valid),
        ("Discount", invoice.discount, discount, discount_valid),
        ("Other charges", invoice.other_charges, other_charges, other_valid),
        ("Grand total", invoice.total, total, total_valid),
    ]
    for label, raw_val, dec_val, is_valid in amount_fields:
        if not is_valid:
            amount_issues.append(f"{label} has an invalid numeric value ('{raw_val}').")
        elif dec_val is not None and dec_val < Decimal("0"):
            amount_issues.append(
                f"{label} is negative ({format_decimal(dec_val)}) and requires human review."
            )

    parsed_line_totals: list[Decimal] = []
    line_item_issues: list[str] = []
    line_items_unverified = False

    for idx, item in enumerate(invoice.line_items, start=1):
        qty, qty_valid = parse_decimal(item.quantity)
        unit_price, unit_valid = parse_decimal(item.unit_price)
        line_total, line_valid = parse_decimal(item.line_total)

        if not qty_valid:
            amount_issues.append(f"Line {idx} quantity is invalid ('{item.quantity}').")
        elif qty is not None and qty < Decimal("0"):
            amount_issues.append(f"Line {idx} quantity is negative ({qty}).")

        if not unit_valid:
            amount_issues.append(f"Line {idx} unit price is invalid ('{item.unit_price}').")
        elif unit_price is not None and unit_price < Decimal("0"):
            amount_issues.append(f"Line {idx} unit price is negative ({format_decimal(unit_price)}).")

        if not line_valid:
            amount_issues.append(f"Line {idx} total is invalid ('{item.line_total}').")
        elif line_total is not None and line_total < Decimal("0"):
            amount_issues.append(f"Line {idx} total is negative ({format_decimal(line_total)}).")

        if line_total is not None and line_valid:
            parsed_line_totals.append(line_total)

        # 10. Line item calculation check: quantity * unit_price == line_total
        if qty is not None and unit_price is not None and line_total is not None and qty_valid and unit_valid and line_valid:
            expected_line = qty * unit_price
            diff = abs(expected_line - line_total)
            if diff > ROUNDING_TOLERANCE:
                line_item_issues.append(
                    f"Line {idx}: {qty} x {format_decimal(unit_price)} = "
                    f"{format_decimal(expected_line)}, but line total is {format_decimal(line_total)}."
                )
        elif qty is not None or unit_price is not None or line_total is not None:
            line_items_unverified = True

    if amount_issues:
        checks.append(
            ValidationCheck(
                code="negative_or_invalid_amounts",
                label="Amount Sanity",
                status="FAIL",
                message=" ".join(amount_issues),
                blocks_approval=True,
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="negative_or_invalid_amounts",
                label="Amount Sanity",
                status="PASS",
                message="No negative or invalid monetary values detected.",
            )
        )

    # 10. Line item calculation check summary
    if not invoice.line_items:
        checks.append(
            ValidationCheck(
                code="line_item_math",
                label="Line Item Calculations",
                status="NOT_VERIFIED",
                message="No line items available; line item calculations could not be verified.",
                blocks_approval=False,
            )
        )
    elif line_item_issues:
        checks.append(
            ValidationCheck(
                code="line_item_math",
                label="Line Item Calculations",
                status="FAIL",
                message="Line item calculation mismatch: " + " ".join(line_item_issues),
                blocks_approval=True,
            )
        )
    elif line_items_unverified:
        checks.append(
            ValidationCheck(
                code="line_item_math",
                label="Line Item Calculations",
                status="NOT_VERIFIED",
                message=(
                    "One or more line items are missing quantity, unit price, or line total, "
                    "so line item math could not be fully verified."
                ),
                blocks_approval=False,
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="line_item_math",
                label="Line Item Calculations",
                status="PASS",
                message=f"All {len(invoice.line_items)} line item(s) match quantity × unit price within ±{ROUNDING_TOLERANCE}.",
            )
        )

    # 11. Subtotal vs sum of line items
    if not invoice.line_items or len(parsed_line_totals) != len(invoice.line_items) or subtotal is None or not subtotal_valid:
        checks.append(
            ValidationCheck(
                code="subtotal_match",
                label="Subtotal Match",
                status="NOT_VERIFIED",
                message=(
                    "Subtotal cannot be verified against line items because subtotal or "
                    "complete line item totals are missing or invalid."
                ),
                blocks_approval=subtotal is None or not subtotal_valid,
            )
        )
    else:
        line_sum = sum(parsed_line_totals, Decimal("0"))
        diff = abs(line_sum - subtotal)
        if diff > ROUNDING_TOLERANCE:
            checks.append(
                ValidationCheck(
                    code="subtotal_match",
                    label="Subtotal Match",
                    status="FAIL",
                    message=(
                        f"Subtotal ({format_decimal(subtotal)}) does not match the sum of line items "
                        f"({format_decimal(line_sum)}); difference is {format_decimal(diff)}."
                    ),
                    blocks_approval=True,
                )
            )
        else:
            checks.append(
                ValidationCheck(
                    code="subtotal_match",
                    label="Subtotal Match",
                    status="PASS",
                    message=(
                        f"Subtotal ({format_decimal(subtotal)}) matches line items sum "
                        f"({format_decimal(line_sum)}) within ±{ROUNDING_TOLERANCE}."
                    ),
                )
            )

    # 12. Grand total formula check: Subtotal + Tax + Other Charges - Discount
    if subtotal is None or not subtotal_valid or total is None or not total_valid:
        checks.append(
            ValidationCheck(
                code="grand_total_match",
                label="Grand Total Match",
                status="NOT_VERIFIED",
                message=(
                    "Grand total calculation could not be verified because subtotal or grand total "
                    "is missing or invalid."
                ),
                blocks_approval=True,
            )
        )
    elif not tax_valid or not discount_valid or not other_valid:
        checks.append(
            ValidationCheck(
                code="grand_total_match",
                label="Grand Total Match",
                status="NOT_VERIFIED",
                message=(
                    "Grand total calculation could not be verified because tax, discount, or "
                    "other charges contain invalid values."
                ),
                blocks_approval=True,
            )
        )
    else:
        tax_eff = tax if tax is not None else Decimal("0")
        other_eff = other_charges if other_charges is not None else Decimal("0")
        discount_eff = discount if discount is not None else Decimal("0")

        expected_total = subtotal + tax_eff + other_eff - discount_eff
        diff = abs(expected_total - total)

        omitted_notes = []
        if tax is None:
            omitted_notes.append("tax not listed (treated as 0.00)")
        if other_charges is None:
            omitted_notes.append("other charges not listed (treated as 0.00)")
        if discount is None:
            omitted_notes.append("discount not listed (treated as 0.00)")
        omitted_suffix = f" Note: {', '.join(omitted_notes)}." if omitted_notes else ""

        if diff > ROUNDING_TOLERANCE:
            checks.append(
                ValidationCheck(
                    code="grand_total_match",
                    label="Grand Total Match",
                    status="FAIL",
                    message=(
                        f"Grand total does not match the calculated total. "
                        f"Expected {format_decimal(expected_total)} "
                        f"({format_decimal(subtotal)} + {format_decimal(tax_eff)} + "
                        f"{format_decimal(other_eff)} - {format_decimal(discount_eff)}), "
                        f"but invoice shows {format_decimal(total)} "
                        f"(difference: {format_decimal(diff)}).{omitted_suffix}"
                    ),
                    blocks_approval=True,
                )
            )
        else:
            checks.append(
                ValidationCheck(
                    code="grand_total_match",
                    label="Grand Total Match",
                    status="PASS",
                    message=(
                        f"Grand total ({format_decimal(total)}) matches calculated total "
                        f"({format_decimal(expected_total)}) within ±{ROUNDING_TOLERANCE}.{omitted_suffix}"
                    ),
                )
            )

    # 6. Duplicate detection (vendor + invoice number, plus secondary file hash)
    matches = (
        duplicate_matches
        if duplicate_matches is not None
        else find_potential_duplicates(
            vendor_name=vendor,
            invoice_number=inv_number,
            file_hash=file_hash,
            db_path=db_path,
        )
    )
    if matches:
        id_match = any(m.match_reason in ("vendor_and_invoice_number", "both") for m in matches)
        if id_match:
            msg = DUPLICATE_MESSAGE
        else:
            msg = (
                "An identical uploaded file (same SHA-256 hash) already exists in the database. "
                "Human verification is required."
            )
        checks.append(
            ValidationCheck(
                code="duplicate_check",
                label="Duplicate Check",
                status="FAIL",
                message=msg,
                blocks_approval=True,
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="duplicate_check",
                label="Duplicate Check",
                status="PASS",
                message="No matching invoice found in local records.",
            )
        )

    # Extraction warnings from AI (unreadable/ambiguous text, prompt injection notices)
    if invoice.extraction_warnings:
        joined = " | ".join(invoice.extraction_warnings)
        checks.append(
            ValidationCheck(
                code="extraction_warnings",
                label="Extraction Reliability Warnings",
                status="WARNING",
                message=f"Some invoice text could not be read reliably or needs review: {joined}",
                blocks_approval=True,
            )
        )
    else:
        checks.append(
            ValidationCheck(
                code="extraction_warnings",
                label="Extraction Reliability Warnings",
                status="PASS",
                message="No readability or ambiguity warnings reported during extraction.",
            )
        )

    blocking = [c for c in checks if c.blocks_approval]
    if blocking:
        overall = "HUMAN REVIEW REQUIRED"
        can_approve = False
        summary = (
            f"{len(blocking)} check(s) require human review before this invoice can be approved."
        )
    else:
        overall = "READY FOR CLERK APPROVAL"
        can_approve = True
        summary = (
            "All required automated checks passed. Clerk review and confirmation are still required "
            "before approval — this tool does not guarantee an invoice is safe to pay."
        )

    return ValidationResult(
        overall_status=overall,
        checks=checks,
        duplicate_matches=matches,
        can_approve=can_approve,
        summary_message=summary,
    )

"""SmartDocs Invoice Review — Streamlit web application.

AI-assisted invoice extraction, deterministic validation, duplicate detection,
and clerk review with local SQLite persistence.

This application NEVER initiates or executes real payments.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from database import DuplicateSaveError, init_db, list_invoices, save_invoice
from extraction import (
    extract_invoice_with_gemini,
    get_gemini_api_key,
    get_gemini_model,
)
from models import InvoiceData, LineItemSchema, ValidationResult
from reports import (
    AVAILABLE_TIMEZONES,
    DEFAULT_TIMEZONE,
    NOT_AVAILABLE,
    STATUS_FILTERS,
    build_report_filename,
    build_report_payload,
    generate_excel_report,
    generate_pdf_report,
    search_records_by_invoice_number,
    select_daily_records,
    select_last_n_records,
)
from utils import (
    MAX_FILE_SIZE_MB,
    MAX_PDF_PAGES,
    FileValidationError,
    clean_text,
    compute_file_hash,
    render_invoice_pages,
    validate_uploaded_file,
)
from validation import validate_invoice

st.set_page_config(
    page_title="SmartDocs Invoice Review",
    page_icon="📄",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Professional blue, white, and neutral styling
st.markdown(
    """
    <style>
        .main .block-container {
            padding-top: 1.5rem;
            padding-bottom: 2.5rem;
            max-width: 1280px;
        }
        .app-header {
            background: linear-gradient(135deg, #1E3A8A 0%, #2563EB 100%);
            color: #FFFFFF;
            padding: 1.25rem 1.75rem;
            border-radius: 12px;
            margin-bottom: 1.25rem;
            box-shadow: 0 2px 8px rgba(30, 58, 138, 0.15);
        }
        .app-header h1 {
            margin: 0;
            font-size: 1.8rem;
            font-weight: 700;
            color: #FFFFFF;
        }
        .app-header p {
            margin: 0.35rem 0 0 0;
            font-size: 0.98rem;
            color: #DBEAFE;
        }
        .status-banner {
            padding: 0.9rem 1.1rem;
            border-radius: 10px;
            border-left: 6px solid;
            margin: 0.75rem 0 1rem 0;
            font-weight: 600;
        }
        .status-ready {
            background-color: #ECFDF5;
            border-color: #059669;
            color: #065F46;
        }
        .status-review {
            background-color: #FFFBEB;
            border-color: #D97706;
            color: #92400E;
        }
        .status-failed {
            background-color: #FEF2F2;
            border-color: #DC2626;
            color: #991B1B;
        }
        .info-card {
            background-color: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-radius: 10px;
            padding: 0.9rem 1.1rem;
            margin-bottom: 0.75rem;
        }
        .duplicate-card {
            background-color: #FEF2F2;
            border: 1px solid #FCA5A5;
            border-left: 5px solid #DC2626;
            border-radius: 8px;
            padding: 0.85rem 1rem;
            margin: 0.5rem 0 0.75rem 0;
            color: #7F1D1D;
        }
        .section-title {
            font-size: 1.1rem;
            font-weight: 700;
            color: #1E3A8A;
            margin-top: 0.4rem;
            margin-bottom: 0.4rem;
        }
        .muted-caption {
            font-size: 0.84rem;
            color: #475569;
        }
    </style>
    """,
    unsafe_allow_html=True,
)


def _get_secret_value(key: str) -> Optional[str]:
    """Safely read a Streamlit secret without failing when secrets.toml is absent."""
    try:
        if key in st.secrets:
            val = st.secrets[key]
            return str(val).strip() if val is not None else None
    except Exception:
        return None
    return None


def _init_session_state() -> None:
    defaults = {
        "invoice_data": None,
        "validation_result": None,
        "extraction_failed": False,
        "extraction_error": None,
        "current_file_name": None,
        "current_file_bytes": None,
        "current_file_hash": None,
        "current_data_source": "gemini_ai",
        "current_model_used": None,
        "submission_token": None,
        "saved_banner": None,
        "form_version": 0,
        "extraction_count": 0,
        "last_extraction_ts": 0.0,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


MAX_EXTRACTIONS_PER_SESSION = 15
EXTRACTION_COOLDOWN_SECONDS = 5


def _load_sample_ground_truth() -> dict:
    gt_path = Path(__file__).resolve().parent / "sample_invoices" / "ground_truth.json"
    if not gt_path.exists():
        return {}
    try:
        return json.loads(gt_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _line_items_to_df(items: list[LineItemSchema]) -> pd.DataFrame:
    if not items:
        return pd.DataFrame(
            columns=["Description", "Quantity", "Unit price", "Line total"]
        )
    rows = [
        {
            "Description": item.description or "",
            "Quantity": item.quantity or "",
            "Unit price": item.unit_price or "",
            "Line total": item.line_total or "",
        }
        for item in items
    ]
    return pd.DataFrame(rows)


def _df_to_line_items(df: pd.DataFrame) -> list[LineItemSchema]:
    items: list[LineItemSchema] = []
    if df is None or df.empty:
        return items
    for _, row in df.iterrows():
        desc = clean_text(None if pd.isna(row.get("Description")) else str(row.get("Description")))
        qty = clean_text(None if pd.isna(row.get("Quantity")) else str(row.get("Quantity")))
        unit_price = clean_text(None if pd.isna(row.get("Unit price")) else str(row.get("Unit price")))
        line_total = clean_text(None if pd.isna(row.get("Line total")) else str(row.get("Line total")))
        if desc is None and qty is None and unit_price is None and line_total is None:
            continue
        items.append(
            LineItemSchema(
                description=desc,
                quantity=qty,
                unit_price=unit_price,
                line_total=line_total,
            )
        )
    return items


def _render_status_banner(status: str, message: str) -> None:
    if status == "READY FOR CLERK APPROVAL":
        css = "status-ready"
        icon = "✅"
    elif status == "EXTRACTION FAILED":
        css = "status-failed"
        icon = "❌"
    else:
        css = "status-review"
        icon = "⚠️"
    st.markdown(
        f'<div class="status-banner {css}">{icon} {status}'
        f'<div style="font-weight:400;font-size:0.92rem;margin-top:0.25rem;">{message}</div></div>',
        unsafe_allow_html=True,
    )


def _format_check_icon(status: str) -> str:
    return {
        "PASS": "✅ PASS",
        "WARNING": "⚠️ WARNING",
        "FAIL": "❌ FAIL",
        "NOT_VERIFIED": "❔ NOT VERIFIED",
    }.get(status, status)


def _collect_edited_invoice(existing: InvoiceData, version: int) -> InvoiceData:
    """Build InvoiceData from the current Streamlit input widgets."""
    vendor_val = clean_text(st.session_state.get(f"vendor_{version}"))
    inv_num_val = clean_text(st.session_state.get(f"inv_num_{version}"))
    inv_date_val = clean_text(st.session_state.get(f"inv_date_{version}"))
    due_date_val = clean_text(st.session_state.get(f"due_date_{version}"))
    currency_val = clean_text(st.session_state.get(f"currency_{version}"))
    subtotal_val = clean_text(st.session_state.get(f"subtotal_{version}"))
    tax_val = clean_text(st.session_state.get(f"tax_{version}"))
    discount_val = clean_text(st.session_state.get(f"discount_{version}"))
    other_val = clean_text(st.session_state.get(f"other_{version}"))
    total_val = clean_text(st.session_state.get(f"total_{version}"))

    edited_df = st.session_state.get(f"edited_line_items_df_{version}")
    line_items = _df_to_line_items(edited_df) if edited_df is not None else existing.line_items

    return InvoiceData(
        vendor_name=vendor_val,
        invoice_number=inv_num_val,
        invoice_date=inv_date_val,
        due_date=due_date_val,
        currency=currency_val,
        line_items=line_items,
        subtotal=subtotal_val,
        tax=tax_val,
        discount=discount_val,
        other_charges=other_val,
        total=total_val,
        extraction_warnings=list(existing.extraction_warnings),
        missing_fields=list(existing.missing_fields),
    )


def _set_active_invoice(
    invoice_data: InvoiceData,
    file_name: Optional[str],
    file_bytes: Optional[bytes],
    file_hash: Optional[str],
    data_source: str,
    model_used: Optional[str] = None,
) -> None:
    st.session_state["invoice_data"] = invoice_data
    st.session_state["extraction_failed"] = False
    st.session_state["extraction_error"] = None
    st.session_state["current_file_name"] = file_name
    st.session_state["current_file_bytes"] = file_bytes
    st.session_state["current_file_hash"] = file_hash
    st.session_state["current_data_source"] = data_source
    st.session_state["current_model_used"] = model_used
    st.session_state["submission_token"] = str(uuid.uuid4())
    st.session_state["saved_banner"] = None
    st.session_state["form_version"] += 1
    st.session_state["validation_result"] = validate_invoice(
        invoice_data, file_hash=file_hash
    )


def main() -> None:
    init_db()
    _init_session_state()

    secret_api_key = _get_secret_value("GEMINI_API_KEY")
    secret_model = _get_secret_value("GEMINI_MODEL")
    resolved_api_key = get_gemini_api_key(secret_api_key)
    resolved_model = get_gemini_model(secret_model)

    # Header
    st.markdown(
        """
        <div class="app-header">
            <h1>SmartDocs Invoice Review</h1>
            <p>AI-assisted invoice extraction and verification — human review required before approval</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.info(
        "**Hiring-Assessment Prototype:** Upload any **fictional or non-sensitive** invoice PDF or image below "
        "(content is sent to the configured Google Gemini API for extraction). "
        "Review and edit extracted fields, inspect deterministic checks, and save records locally. "
        "**No real payments are ever initiated.**"
    )
    with st.expander("How to use this app (quick guide)", expanded=False):
        st.markdown(
            "1. **Upload** a PDF, PNG, JPG, or JPEG invoice (max "
            f"{MAX_FILE_SIZE_MB} MB, max {MAX_PDF_PAGES} PDF pages).\n"
            "2. **Preview** the rendered document and click **Extract Invoice**.\n"
            "3. **Review and edit** extracted fields and line items if needed.\n"
            "4. Click **Recheck Invoice** to re-run deterministic math, date, and duplicate checks.\n"
            "5. Tick the **clerk confirmation** checkbox to save as `APPROVED_BY_CLERK`, "
            "or log flagged/duplicate invoices as `HUMAN_REVIEW_REQUIRED`.\n"
            "6. Open **Invoice History** to search saved records and verify duplicate detection."
        )

    # Sidebar status and optional clearly-labeled Demo Mode
    with st.sidebar:
        st.subheader("System Status")
        if resolved_api_key:
            st.success("Gemini API key detected.")
        else:
            st.warning(
                "Gemini API key not configured. Add `GEMINI_API_KEY` to `.env` "
                "or Streamlit secrets to run real AI extraction."
            )
        st.caption(f"Model: `{resolved_model}`")
        st.caption(f"Limits: PDF/PNG/JPG/JPEG, max {MAX_FILE_SIZE_MB} MB, max {MAX_PDF_PAGES} PDF pages.")

        st.divider()
        with st.expander("Demo Mode (Sample Data — NOT AI)", expanded=False):
            st.caption(
                "Loads fictional ground-truth JSON from `sample_invoices/ground_truth.json` "
                "without calling Gemini. Use this ONLY to test editing, validation, "
                "and duplicate detection offline."
            )
            gt_data = _load_sample_ground_truth()
            samples = gt_data.get("invoices", [])
            if samples:
                sample_labels = [
                    f"{s['test_id']}: {s['filename']}" for s in samples
                ]
                selected_idx = st.selectbox(
                    "Choose a fictional sample",
                    range(len(sample_labels)),
                    format_func=lambda i: sample_labels[i],
                )
                if st.button("Load Sample (Demo Mode)", width="stretch"):
                    chosen = samples[selected_idx]
                    sample_path = Path(__file__).resolve().parent / "sample_invoices" / chosen["filename"]
                    sample_bytes = sample_path.read_bytes() if sample_path.exists() else None
                    sample_hash = compute_file_hash(sample_bytes) if sample_bytes else None
                    expected = chosen["expected_fields"]
                    demo_invoice = InvoiceData(
                        vendor_name=expected.get("vendor_name"),
                        invoice_number=expected.get("invoice_number"),
                        invoice_date=expected.get("invoice_date"),
                        due_date=expected.get("due_date"),
                        currency=expected.get("currency"),
                        line_items=[
                            LineItemSchema(**li) for li in expected.get("line_items", [])
                        ],
                        subtotal=expected.get("subtotal"),
                        tax=expected.get("tax"),
                        discount=expected.get("discount"),
                        other_charges=expected.get("other_charges"),
                        total=expected.get("total"),
                        extraction_warnings=list(expected.get("extraction_warnings", [])),
                        missing_fields=list(expected.get("missing_fields", [])),
                    )
                    _set_active_invoice(
                        invoice_data=demo_invoice,
                        file_name=chosen["filename"],
                        file_bytes=sample_bytes,
                        file_hash=sample_hash,
                        data_source="demo_mode",
                        model_used="None (Demo Mode Ground Truth)",
                    )
                    st.rerun()
            else:
                st.caption("No ground_truth.json found in `sample_invoices/`.")

        st.divider()
        st.warning(
            "**Prototype & Privacy Notice:** Use **fictional or non-sensitive invoices only**. "
            "Uploaded content is sent to the configured Google Gemini API for extraction. "
            "This app **never** initiates or executes real payments."
        )
        st.caption(
            "Hosted SQLite records may be visible to other demo visitors and may reset "
            "when the app restarts or redeploys."
        )
        st.caption(
            f"Session extraction quota: {st.session_state['extraction_count']}/{MAX_EXTRACTIONS_PER_SESSION}"
        )

    tab_review, tab_history, tab_reports = st.tabs(
        ["Review Invoice", "Invoice History", "Reports & Export"]
    )

    # ------------------------------------------------------------------
    # TAB 1: UPLOAD -> EXTRACT -> EDIT -> VALIDATE -> CLERK REVIEW
    # ------------------------------------------------------------------
    with tab_review:
        # Section 1: Upload Invoice
        st.markdown('<div class="section-title">1. Upload Invoice</div>', unsafe_allow_html=True)

        uploaded_file = st.file_uploader(
            "Upload any supplier invoice (PDF, PNG, JPG, JPEG) — fictional/non-sensitive data only",
            type=["pdf", "png", "jpg", "jpeg"],
            help=f"Accepted formats: PDF, PNG, JPG, JPEG. Maximum {MAX_FILE_SIZE_MB} MB and {MAX_PDF_PAGES} PDF pages.",
        )

        valid_upload = False
        upload_bytes: Optional[bytes] = None
        upload_hash: Optional[str] = None
        upload_name: Optional[str] = None
        page_count = 0

        if uploaded_file is not None:
            upload_name = uploaded_file.name
            upload_bytes = uploaded_file.getvalue()
            st.write(f"**Selected file:** `{upload_name}` ({len(upload_bytes) / 1024:.1f} KB)")

            try:
                _, page_count = validate_uploaded_file(upload_name, upload_bytes)
                valid_upload = True
                upload_hash = compute_file_hash(upload_bytes)
                st.caption(f"Pages: {page_count} | SHA-256: `{upload_hash[:16]}...`")
            except FileValidationError as exc:
                st.error(f"Invalid file: {exc}")

            if valid_upload and upload_bytes is not None:
                col_prev, col_action = st.columns([2.2, 1.2], gap="large")
                with col_prev:
                    st.markdown('<div class="section-title">2. Invoice Preview</div>', unsafe_allow_html=True)
                    with st.expander("Preview Uploaded Invoice", expanded=True):
                        try:
                            pages = render_invoice_pages(upload_name, upload_bytes)
                            for idx, img in enumerate(pages, start=1):
                                if len(pages) > 1:
                                    st.caption(f"Page {idx} of {len(pages)}")
                                st.image(img, width="stretch")
                        except Exception as exc:
                            st.error(f"Could not render invoice preview: {exc}")

                with col_action:
                    st.markdown('<div class="section-title">3. Extract Invoice</div>', unsafe_allow_html=True)
                    st.markdown('<div class="info-card">', unsafe_allow_html=True)
                    st.write("**Run AI Extraction**")
                    st.caption(
                        "Sends the uploaded document to Google Gemini only when you click the button "
                        "(never automatically on rerun). Invoice contents are treated strictly as data."
                    )
                    remaining = MAX_EXTRACTIONS_PER_SESSION - st.session_state["extraction_count"]
                    st.caption(f"Remaining extractions this session: **{max(0, remaining)}/{MAX_EXTRACTIONS_PER_SESSION}**")
                    if st.button("Extract Invoice", type="primary", width="stretch", disabled=remaining <= 0):
                        now_ts = time.monotonic()
                        elapsed = now_ts - st.session_state["last_extraction_ts"]
                        if elapsed < EXTRACTION_COOLDOWN_SECONDS and st.session_state["extraction_count"] > 0:
                            wait_s = int(EXTRACTION_COOLDOWN_SECONDS - elapsed) + 1
                            st.warning(f"Please wait {wait_s} second(s) before starting another extraction.")
                        else:
                            st.session_state["extraction_count"] += 1
                            st.session_state["last_extraction_ts"] = now_ts
                            with st.spinner("Extracting invoice details with Gemini AI..."):
                                result = extract_invoice_with_gemini(
                                    filename=upload_name,
                                    file_bytes=upload_bytes,
                                    api_key=resolved_api_key,
                                    model_name=resolved_model,
                                )
                            if result.success and result.invoice_data is not None:
                                _set_active_invoice(
                                    invoice_data=result.invoice_data,
                                    file_name=upload_name,
                                    file_bytes=upload_bytes,
                                    file_hash=upload_hash,
                                    data_source="gemini_ai",
                                    model_used=result.model_used,
                                )
                                st.rerun()
                            else:
                                st.session_state["invoice_data"] = None
                                st.session_state["validation_result"] = None
                                st.session_state["extraction_failed"] = True
                                st.session_state["extraction_error"] = result.error_message
                                st.session_state["current_file_name"] = upload_name
                                st.session_state["current_file_hash"] = upload_hash
                                st.session_state["saved_banner"] = None
                    if remaining <= 0:
                        st.warning("Session extraction limit reached to protect API quota. Refresh the page to start a new session.")
                    st.markdown("</div>", unsafe_allow_html=True)

        # Show extraction failure clearly without fabricating results
        if st.session_state.get("extraction_failed"):
            _render_status_banner(
                "EXTRACTION FAILED",
                st.session_state.get("extraction_error")
                or "Invoice extraction failed. No fabricated values were generated.",
            )

        if st.session_state.get("saved_banner"):
            st.success(st.session_state["saved_banner"])

        # Sections B, C, D only when an invoice is loaded
        invoice_data: Optional[InvoiceData] = st.session_state.get("invoice_data")
        validation_result: Optional[ValidationResult] = st.session_state.get("validation_result")

        if invoice_data is not None and validation_result is not None:
            v = st.session_state["form_version"]
            data_source = st.session_state.get("current_data_source", "gemini_ai")

            st.divider()
            if data_source == "demo_mode":
                st.warning(
                    "**DEMO MODE ACTIVE:** These fields were loaded from fictional ground-truth "
                    "JSON (`sample_invoices/ground_truth.json`), **not** extracted by Gemini AI."
                )
            else:
                st.caption(
                    f"Active file: `{st.session_state.get('current_file_name')}` | "
                    f"Source: Gemini AI (`{st.session_state.get('current_model_used')}`)"
                )

            # Section C preview banner at the top so clerk immediately sees status
            _render_status_banner(
                validation_result.overall_status,
                validation_result.summary_message,
            )

            # Section 4: Review and Edit Fields
            st.markdown(
                '<div class="section-title">4. Review and Edit Fields</div>',
                unsafe_allow_html=True,
            )
            st.caption(
                "Review every field carefully against the invoice image. Leave a field blank if it "
                "is not present on the invoice — do not invent values. Click **Recheck Invoice** "
                "after making edits."
            )

            if invoice_data.missing_fields:
                st.caption(
                    "AI flagged missing/unreadable fields: "
                    + ", ".join(f"`{f}`" for f in invoice_data.missing_fields)
                )

            c1, c2, c3 = st.columns(3)
            with c1:
                st.text_input(
                    "Vendor name",
                    value=invoice_data.vendor_name or "",
                    placeholder="Missing",
                    key=f"vendor_{v}",
                )
                st.text_input(
                    "Invoice date (YYYY-MM-DD)",
                    value=invoice_data.invoice_date or "",
                    placeholder="Missing",
                    key=f"inv_date_{v}",
                )
                st.text_input(
                    "Currency",
                    value=invoice_data.currency or "",
                    placeholder="Missing (e.g. USD)",
                    key=f"currency_{v}",
                )
            with c2:
                st.text_input(
                    "Invoice number",
                    value=invoice_data.invoice_number or "",
                    placeholder="Missing",
                    key=f"inv_num_{v}",
                )
                st.text_input(
                    "Due date (YYYY-MM-DD)",
                    value=invoice_data.due_date or "",
                    placeholder="Not provided",
                    key=f"due_date_{v}",
                )
                st.text_input(
                    "Subtotal",
                    value=invoice_data.subtotal or "",
                    placeholder="Missing",
                    key=f"subtotal_{v}",
                )
            with c3:
                st.text_input(
                    "Tax amount",
                    value=invoice_data.tax or "",
                    placeholder="Not listed",
                    key=f"tax_{v}",
                )
                st.text_input(
                    "Discount (positive amount, if applicable)",
                    value=invoice_data.discount or "",
                    placeholder="Not listed",
                    key=f"discount_{v}",
                )
                st.text_input(
                    "Other charges (if applicable)",
                    value=invoice_data.other_charges or "",
                    placeholder="Not listed",
                    key=f"other_{v}",
                )

            st.text_input(
                "Grand total",
                value=invoice_data.total or "",
                placeholder="Missing",
                key=f"total_{v}",
            )

            st.write("**Line Items** (add, edit, or delete rows directly)")
            items_df = _line_items_to_df(invoice_data.line_items)
            edited_df = st.data_editor(
                items_df,
                num_rows="dynamic",
                width="stretch",
                key=f"line_items_editor_{v}",
                column_config={
                    "Description": st.column_config.TextColumn("Description", width="large"),
                    "Quantity": st.column_config.TextColumn("Quantity", width="small"),
                    "Unit price": st.column_config.TextColumn("Unit price", width="small"),
                    "Line total": st.column_config.TextColumn("Line total", width="small"),
                },
            )
            st.session_state[f"edited_line_items_df_{v}"] = edited_df

            st.divider()

            # Section 5: Validation Results
            st.markdown(
                '<div class="section-title">5. Validation Results</div>',
                unsafe_allow_html=True,
            )

            if validation_result.duplicate_matches:
                st.error(
                    "**Possible duplicate invoice detected.** Human verification is required "
                    "before any action is taken. Duplicates cannot be approved automatically."
                )
                for match in validation_result.duplicate_matches:
                    reason_label = {
                        "both": "Vendor + Invoice Number AND identical file hash",
                        "vendor_and_invoice_number": "Normalized Vendor + Invoice Number",
                        "file_hash": "Identical uploaded file (SHA-256 hash)",
                    }.get(match.match_reason, match.match_reason)
                    st.markdown(
                        f"""
                        <div class="duplicate-card">
                            <strong>Existing Record #{match.id}</strong> &nbsp;({reason_label})<br/>
                            <strong>Vendor:</strong> {match.vendor_name or 'N/A'} &nbsp;|&nbsp;
                            <strong>Invoice #:</strong> {match.invoice_number or 'N/A'} &nbsp;|&nbsp;
                            <strong>Date:</strong> {match.invoice_date or 'N/A'}<br/>
                            <strong>Total:</strong> {match.currency or ''} {match.total or 'N/A'} &nbsp;|&nbsp;
                            <strong>Review Status:</strong> {match.review_status} &nbsp;|&nbsp;
                            <strong>Saved:</strong> {match.created_at}
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

            checks_df = pd.DataFrame(
                [
                    {
                        "Check": c.label,
                        "Status": _format_check_icon(c.status),
                        "Blocks Approval": "Yes" if c.blocks_approval else "No",
                        "Details": c.message,
                    }
                    for c in validation_result.checks
                ]
            )
            st.dataframe(checks_df, width="stretch", hide_index=True)
            st.caption(
                "Calculations use exact Decimal arithmetic with a rounding tolerance of ±0.02. "
                "No AI confidence score is fabricated — status is based purely on observable "
                "checks and reported extraction warnings."
            )

            st.divider()

            # Section 6: Clerk Confirmation
            st.markdown(
                '<div class="section-title">6. Clerk Confirmation & Save</div>',
                unsafe_allow_html=True,
            )

            if st.button("Recheck Invoice", width="content"):
                updated_invoice = _collect_edited_invoice(invoice_data, v)
                st.session_state["invoice_data"] = updated_invoice
                st.session_state["validation_result"] = validate_invoice(
                    updated_invoice,
                    file_hash=st.session_state.get("current_file_hash"),
                )
                st.session_state["saved_banner"] = None
                st.rerun()

            st.caption(
                "Always click **Recheck Invoice** after editing fields so all rules "
                "and duplicate checks run against your latest values."
            )

            clerk_confirmed = st.checkbox(
                "I have reviewed the original invoice and confirm these extracted details "
                "are accurate to the best of my knowledge. I understand this application does "
                "NOT initiate or authorize payment.",
                key=f"clerk_confirm_{v}",
            )

            col_approve, col_flag = st.columns(2)

            with col_approve:
                approve_disabled = not (validation_result.can_approve and clerk_confirmed)
                if st.button(
                    "Save as Approved Record",
                    type="primary",
                    disabled=approve_disabled,
                    width="stretch",
                ):
                    current_invoice = _collect_edited_invoice(invoice_data, v)
                    # Always revalidate immediately before saving!
                    fresh_validation = validate_invoice(
                        current_invoice,
                        file_hash=st.session_state.get("current_file_hash"),
                    )
                    st.session_state["invoice_data"] = current_invoice
                    st.session_state["validation_result"] = fresh_validation

                    if not fresh_validation.can_approve:
                        st.error(
                            "Cannot approve: validation checks changed or issues remain. "
                            "Review the updated checks above."
                        )
                    else:
                        warnings = [
                            c.message
                            for c in fresh_validation.checks
                            if c.status in ("WARNING", "FAIL", "NOT_VERIFIED")
                        ]
                        try:
                            record, created = save_invoice(
                                invoice=current_invoice,
                                review_status="APPROVED_BY_CLERK",
                                clerk_confirmed=True,
                                validation_warnings=warnings,
                                file_name=st.session_state.get("current_file_name"),
                                file_hash=st.session_state.get("current_file_hash"),
                                data_source=data_source,
                                submission_token=st.session_state.get("submission_token"),
                            )
                            if created:
                                st.session_state["saved_banner"] = (
                                    f"Saved Record #{record.id} as APPROVED_BY_CLERK "
                                    f"({record.vendor_name} / {record.invoice_number}). "
                                    "No payment was initiated."
                                )
                            else:
                                st.session_state["saved_banner"] = (
                                    f"This submission was already saved as Record #{record.id} "
                                    "(duplicate save prevented)."
                                )
                            st.rerun()
                        except DuplicateSaveError as exc:
                            st.error(str(exc))

                if not validation_result.can_approve:
                    st.caption("Disabled until all blocking checks pass.")
                elif not clerk_confirmed:
                    st.caption("Tick the confirmation checkbox above to enable approval.")

            with col_flag:
                if st.button(
                    "Save as Human Review Required",
                    width="stretch",
                ):
                    current_invoice = _collect_edited_invoice(invoice_data, v)
                    fresh_validation = validate_invoice(
                        current_invoice,
                        file_hash=st.session_state.get("current_file_hash"),
                    )
                    st.session_state["invoice_data"] = current_invoice
                    st.session_state["validation_result"] = fresh_validation
                    warnings = [
                        c.message
                        for c in fresh_validation.checks
                        if c.status in ("WARNING", "FAIL", "NOT_VERIFIED")
                    ]
                    record, created = save_invoice(
                        invoice=current_invoice,
                        review_status="HUMAN_REVIEW_REQUIRED",
                        clerk_confirmed=bool(clerk_confirmed),
                        validation_warnings=warnings,
                        file_name=st.session_state.get("current_file_name"),
                        file_hash=st.session_state.get("current_file_hash"),
                        data_source=data_source,
                        submission_token=st.session_state.get("submission_token"),
                    )
                    if created:
                        st.session_state["saved_banner"] = (
                            f"Saved Record #{record.id} as HUMAN_REVIEW_REQUIRED for follow-up."
                        )
                    else:
                        st.session_state["saved_banner"] = (
                            f"This submission was already saved as Record #{record.id} "
                            "(duplicate save prevented)."
                        )
                    st.rerun()
                st.caption("Logs problematic, missing-field, or duplicate invoices without approving them.")

    # ------------------------------------------------------------------
    # TAB 2: INVOICE HISTORY (Section 7)
    # ------------------------------------------------------------------
    with tab_history:
        st.markdown('<div class="section-title">7. Invoice History</div>', unsafe_allow_html=True)
        st.caption(
            "Note: On free cloud hosting, SQLite records are shared across demo visitors and may reset "
            "on app restart or redeployment. Do not enter real or sensitive data."
        )
        search_query = st.text_input(
            "Search by vendor name or invoice number",
            placeholder="e.g. Harborview or INV-2026-001",
        )
        records = list_invoices(search_query=search_query)

        if not records:
            st.info("No saved invoice records match your search yet.")
        else:
            st.caption(f"Showing {len(records)} saved record(s).")
            history_rows = [
                {
                    "ID": r.id,
                    "Vendor": r.vendor_name or "Missing",
                    "Invoice #": r.invoice_number or "Missing",
                    "Invoice Date": r.invoice_date or "Missing",
                    "Total": r.total or "Missing",
                    "Currency": r.currency or "Missing",
                    "Review Status": r.review_status,
                    "Source": "Demo Mode" if r.data_source == "demo_mode" else "Gemini AI",
                    "File": r.file_name or "",
                    "Saved (UTC)": r.created_at,
                }
                for r in records
            ]
            st.dataframe(pd.DataFrame(history_rows), width="stretch", hide_index=True)

            st.write("**Inspect Saved Record**")
            record_options = {
                f"#{r.id} — {r.vendor_name or 'Unknown vendor'} / {r.invoice_number or 'No number'} ({r.review_status})": r
                for r in records
            }
            selected_label = st.selectbox("Select record", list(record_options.keys()))
            selected = record_options[selected_label]

            with st.container(border=True):
                d1, d2, d3 = st.columns(3)
                d1.write(f"**Vendor:** {selected.vendor_name or 'Missing'}")
                d1.write(f"**Invoice #:** {selected.invoice_number or 'Missing'}")
                d1.write(f"**Date:** {selected.invoice_date or 'Missing'}")
                d2.write(f"**Due Date:** {selected.due_date or 'Not provided'}")
                d2.write(f"**Subtotal:** {selected.subtotal or 'Missing'}")
                d2.write(f"**Tax:** {selected.tax or 'Not listed'}")
                d3.write(f"**Discount:** {selected.discount or 'Not listed'}")
                d3.write(f"**Other Charges:** {selected.other_charges or 'Not listed'}")
                d3.write(f"**Total:** {selected.currency or ''} {selected.total or 'Missing'}")
                st.caption(
                    f"Clerk confirmed: {'Yes' if selected.clerk_confirmed else 'No'} | "
                    f"SHA-256: `{selected.file_hash[:16] + '...' if selected.file_hash else 'N/A'}`"
                )
                if selected.line_items:
                    st.dataframe(
                        _line_items_to_df(selected.line_items),
                        width="stretch",
                        hide_index=True,
                    )
                if selected.validation_warnings:
                    st.write("**Validation warnings at save time:**")
                    for w in selected.validation_warnings:
                        st.write(f"- {w}")
                if selected.extraction_warnings:
                    st.write("**Extraction warnings:**")
                    for w in selected.extraction_warnings:
                        st.write(f"- {w}")

    # ------------------------------------------------------------------
    # TAB 3: REPORTS & EXPORT (Feature 1–7)
    # ------------------------------------------------------------------
    with tab_reports:
        st.markdown('<div class="section-title">Reports & Export</div>', unsafe_allow_html=True)
        st.caption(
            "Generate deterministic **Excel (.xlsx)** and **PDF (.pdf)** reports directly from "
            "the local SQLite invoice history. Exporting never calls the Gemini API and never "
            "modifies invoice approval status."
        )
        st.info(
            "**Access & Storage Notice:** This public demo has no user login/authorization layer, "
            "so reports reflect all fictional records currently stored in this SQLite database. "
            "On free Streamlit Cloud hosting, SQLite records may reset on restart or redeployment. "
            "Use fictional or non-sensitive invoice data only."
        )

        try:
            all_saved_records = list_invoices()
        except Exception as exc:
            st.error(f"Could not read invoice history from SQLite: {exc}")
            all_saved_records = None

        if all_saved_records is not None:
            ctrl1, ctrl2, ctrl3 = st.columns([1.3, 1.2, 1.1])
            with ctrl1:
                report_type = st.radio(
                    "Report type",
                    ["Daily", "Last N Invoices", "Specific Invoice"],
                    horizontal=False,
                    key="report_type_choice",
                )
            with ctrl2:
                tz_name = st.selectbox(
                    "Processing timestamp timezone",
                    AVAILABLE_TIMEZONES,
                    index=AVAILABLE_TIMEZONES.index(DEFAULT_TIMEZONE),
                    help="Daily report filtering uses the invoice processing timestamp (created_at), NOT the invoice issue date.",
                    key="report_tz_choice",
                )
            with ctrl3:
                status_filter = st.selectbox(
                    "Status filter",
                    STATUS_FILTERS,
                    help="Uses only statuses supported by this application.",
                    key="report_status_filter",
                )

            selected_date = None
            last_n = None
            selected_records = []
            filters_label = ""
            is_single_invoice = False
            selection_valid = True

            if report_type == "Daily":
                today_in_tz = datetime.now(ZoneInfo(tz_name)).date()
                selected_date = st.date_input(
                    f"Select processing date ({tz_name})",
                    value=today_in_tz,
                    help="Matches invoices processed on this date according to their processing timestamp.",
                    key="report_daily_date",
                )
                st.caption(
                    f"Filtering by processing timestamp (`created_at`) in **{tz_name}**, "
                    "not the printed invoice issue date."
                )
                selected_records = select_daily_records(
                    all_saved_records, selected_date, tz_name=tz_name
                )
                filters_label = (
                    f"Processing Date: {selected_date.isoformat()} ({tz_name}) | Status: {status_filter}"
                )

            elif report_type == "Last N Invoices":
                preset_col, custom_col = st.columns([1, 1])
                with preset_col:
                    preset = st.selectbox(
                        "Quick preset",
                        ["5", "10", "20", "Custom"],
                        index=1,
                        key="report_last_n_preset",
                    )
                with custom_col:
                    if preset == "Custom":
                        last_n = int(
                            st.number_input(
                                "Custom number of invoices (N)",
                                min_value=1,
                                max_value=500,
                                value=15,
                                step=1,
                                key="report_last_n_custom",
                            )
                        )
                    else:
                        last_n = int(preset)
                        st.number_input(
                            "Number of invoices (N)",
                            value=last_n,
                            disabled=True,
                            key=f"report_last_n_display_{last_n}",
                        )
                try:
                    selected_records = select_last_n_records(all_saved_records, last_n)
                    if len(all_saved_records) < last_n:
                        st.caption(
                            f"Requested last **{last_n}** invoices; only **{len(all_saved_records)}** "
                            "record(s) exist in history."
                        )
                    filters_label = (
                        f"Most recent {last_n} invoice(s) (sorted by processing time) | Status: {status_filter}"
                    )
                except ValueError as exc:
                    st.error(str(exc))
                    selection_valid = False

            else:  # Specific Invoice
                inv_query = st.text_input(
                    "Search by invoice number",
                    placeholder="e.g. INV-00412",
                    key="report_specific_inv_query",
                )
                if not clean_text(inv_query):
                    st.info("Enter an invoice number above to search saved records.")
                    selection_valid = False
                else:
                    matches = search_records_by_invoice_number(all_saved_records, inv_query)
                    if not matches:
                        st.warning(f"No saved invoice matched invoice number `{inv_query.strip()}`.")
                        selection_valid = False
                    else:
                        is_single_invoice = True
                        if len(matches) > 1:
                            st.caption(
                                f"Found **{len(matches)}** matching records. Select the correct "
                                "vendor and record ID below:"
                            )
                        option_map = {
                            f"Record #{m.id} — {m.vendor_name or NOT_AVAILABLE} | "
                            f"{m.invoice_number or NOT_AVAILABLE} ({m.review_status})": m
                            for m in matches
                        }
                        chosen_label = st.selectbox(
                            "Select matching invoice record",
                            list(option_map.keys()),
                            key="report_specific_match_select",
                        )
                        chosen_record = option_map[chosen_label]
                        selected_records = [chosen_record]
                        filters_label = (
                            f"Invoice #: {chosen_record.invoice_number or NOT_AVAILABLE} "
                            f"(Record #{chosen_record.id}) | Status: {status_filter}"
                        )

            if selection_valid:
                payload = build_report_payload(
                    report_type=report_type,
                    filters_label=filters_label,
                    selected_records=selected_records,
                    all_records=all_saved_records,
                    tz_name=tz_name,
                    status_filter=status_filter,
                    is_single_invoice=is_single_invoice,
                )

                st.divider()
                st.write("**Report Summary & Preview**")
                st.caption(
                    f"Report generated: **{payload.generated_at_label}** | "
                    f"Timezone: **{payload.timezone_name}**"
                )

                s = payload.summary
                m1, m2, m3, m4, m5 = st.columns(5)
                m1.metric("Total Selected", s.total_records)
                m2.metric("Approved by Clerk", s.approved_count)
                m3.metric("Ready for Approval", s.ready_for_approval_count)
                m4.metric("Human Review", s.human_review_count)
                m5.metric("Duplicate-Flagged", s.duplicate_flagged_count)

                st.caption(
                    "Status counts are mutually exclusive (**Approved + Ready for Approval + "
                    "Human Review = Total Selected** — no double-counting). "
                    "Duplicate-flagged records may overlap with **Human Review**."
                )

                if s.currency_totals:
                    cur_items = [
                        {"Currency": cur, "Total Amount": f"{amt:,.2f}"}
                        for cur, amt in s.currency_totals.items()
                    ]
                    st.write("**Total Amounts by Currency** *(never combined across currencies)*")
                    st.dataframe(pd.DataFrame(cur_items), width="stretch", hide_index=True)

                if not payload.rows:
                    st.info("No invoice records matched the selected report filters.")
                else:
                    preview_rows = [
                        {
                            "ID": r.record_id,
                            "Invoice #": r.invoice_number,
                            "Vendor": r.vendor_name,
                            "Invoice Date": r.invoice_date,
                            "Due Date": r.due_date,
                            "PO #": r.po_number,
                            "Currency": r.currency,
                            "Subtotal": r.subtotal_raw or NOT_AVAILABLE,
                            "Discount": r.discount_raw or NOT_AVAILABLE,
                            "Other Charges": r.other_charges_raw or NOT_AVAILABLE,
                            "Tax": r.tax_raw or NOT_AVAILABLE,
                            "Total": r.total_raw or NOT_AVAILABLE,
                            f"Processed ({payload.timezone_name})": r.processed_at_local,
                            "Validation Status": r.validation_status,
                            "Clerk Approval": r.clerk_approval_status,
                            "Duplicate": "Yes" if r.duplicate_flagged else "No",
                            "Decision Reason": r.decision_reason,
                            "Recommended Next Action": r.recommended_action,
                        }
                        for r in payload.rows
                    ]
                    st.dataframe(pd.DataFrame(preview_rows), width="stretch", hide_index=True)

                    if is_single_invoice and payload.rows:
                        single_row = payload.rows[0]
                        st.write("**Line Items for Selected Invoice**")
                        if single_row.line_items:
                            st.dataframe(
                                _line_items_to_df(single_row.line_items),
                                width="stretch",
                                hide_index=True,
                            )
                        else:
                            st.caption("No line items available for this invoice.")

                    try:
                        excel_bytes = generate_excel_report(payload)
                        pdf_bytes = generate_pdf_report(payload)
                        excel_name = build_report_filename(
                            payload, "xlsx", selected_date=selected_date, last_n=last_n
                        )
                        pdf_name = build_report_filename(
                            payload, "pdf", selected_date=selected_date, last_n=last_n
                        )
                        dl1, dl2 = st.columns(2)
                        with dl1:
                            st.download_button(
                                label="Download Excel (.xlsx)",
                                data=excel_bytes,
                                file_name=excel_name,
                                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                type="primary",
                                width="stretch",
                            )
                        with dl2:
                            st.download_button(
                                label="Download PDF (.pdf)",
                                data=pdf_bytes,
                                file_name=pdf_name,
                                mime="application/pdf",
                                width="stretch",
                            )
                        st.caption(f"Files: `{excel_name}` | `{pdf_name}`")
                    except Exception as exc:
                        st.error(f"Failed to generate export file: {exc}")


if __name__ == "__main__":
    main()

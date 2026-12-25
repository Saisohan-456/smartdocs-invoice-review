# Verification Log

This log records **only actually executed** checks and tests. No results are fabricated.

---

## 1. Automated Verification Results (Executed 2026-12-25)

| Verification Step | Command / Method | Result | Notes |
|-------------------|------------------|--------|-------|
| Sample invoice generation | `.\.venv\Scripts\python.exe scripts/generate_sample_invoices.py` | **PASS** | Generated 7 fictional files (6 required + 1 prompt-injection bonus) and `sample_invoices/ground_truth.json`. |
| Deterministic validation, DB, duplicates, utils, mocked extraction & Reports/Export tests | `.\.venv\Scripts\python.exe -m pytest -v` | **PASS (38/38)** | 38 passed in 7.68s, 0 warnings. |
| Reports & Export UI workflow (`AppTest`, temp DB) | `streamlit.testing.v1.AppTest` | **PASS** | Verified 3 tabs (`Review Invoice`, `Invoice History`, `Reports & Export`), Daily/Last N/Specific Invoice flows, duplicate disambiguation, summary metrics, and zero mutation of DB approval statuses. |
| Sample Excel & PDF visual inspection | Generated `.xlsx` (10,097 bytes) and `.pdf` (5,965 bytes, 2 pages) | **PASS** | Visually inspected rendered PDF page 1: clean blue/white table, wrapped text, zero clipping, `Page 1 of 2` footer. |
| All 7 sample invoices upload & render check | `validate_uploaded_file` + `render_invoice_pages` | **PASS (7/7)** | Every PDF/PNG sample validated and rendered cleanly (1 page each). |
| Headless UI render check (updated public demo UI) | `streamlit.testing.v1.AppTest` | **PASS** | Confirmed `Gemini API key detected.` in sidebar, prototype notice banner, 0 exceptions. |
| Full E2E Streamlit UI workflow (Demo Mode, temp DB) | `streamlit.testing.v1.AppTest` | **PASS** | `TEST-1` approve (button disabled until checkbox ticked) → `TEST-3` duplicate blocked (`Save as Approved Record` disabled, logged as `HUMAN_REVIEW_REQUIRED`) → `TEST-4` edit `978.00`→`918.00` + `Recheck Invoice` → `READY FOR CLERK APPROVAL`. |
| Secret & Windows-path scan | Python regex scan + `git status` | **PASS** | No hardcoded keys or Windows absolute paths in `.py` files. `.env`, `.venv/`, `data/`, `.agents/`, `*.db`, `.streamlit/secrets.toml` excluded by `.gitignore`. |

### Automated Pytest Coverage Breakdown (38 tests)
- `tests/test_reports.py` (8 tests): daily timezone boundaries (`UTC` vs `Asia/Kolkata`), Last N selection with ID tie-breaker and fewer-records handling, specific invoice search with duplicate disambiguation, approved vs ready-for-approval vs human-review counts, duplicate overlap, currency-grouped totals, missing fields (`Not available`), formula-injection neutralization, Excel sheets/frozen headers/filters/text-formatted leading zeros, multi-page & single-invoice PDF generation with page numbers, empty reports.
- `tests/test_validation.py` (11 tests): valid invoice, discount & ±0.02 tolerance, missing required fields, incorrect grand total, subtotal mismatch, line item math mismatch, invalid date format & due date before invoice date, negative/invalid amounts, missing subtotal marked `NOT_VERIFIED`, extraction warnings block approval, revalidation passes after clerk edits.
- `tests/test_duplicates.py` (6 tests): normalization preserves leading zeros/punctuation, duplicate detected across case/whitespace/different file hash, different vendors with same invoice number allowed, leading zeros distinguish `0012` vs `12`, SHA-256 hash catches identical re-upload even with altered fields, DB-level `DuplicateSaveError` blocks approving duplicates while allowing `HUMAN_REVIEW_REQUIRED` logging.
- `tests/test_extraction.py` (7 tests, mocked SDK): ignores placeholder API key, missing API key error, unsupported/empty files rejected before API call, 503 high-demand friendly message, 429 rate-limit friendly message, malformed JSON does not fabricate data, valid parsed response post-processing (`$` → `USD`, trimmed whitespace).
- `tests/test_database.py` (3 tests): SQLite persistence across fresh connections, idempotent saves using `submission_token`, search by vendor and invoice number.
- `tests/test_utils.py` (3 tests): `Decimal` parsing (missing vs currency vs European format vs parentheses vs invalid), date parsing, file validation (unsupported extension, empty, corrupted PDF, corrupted PNG).

---

## 2. Live Gemini AI Extraction Verification (Executed 2026-12-25)

Executed against live **Google Gemini API** using model **`gemini-3.5-flash-lite`** via `extract_invoice_with_gemini()` + `validate_invoice()` with isolated temporary SQLite databases (so `data/invoices.db` was not modified).

| Test ID | Invoice Filename | Expected Result | Actual Extracted Result | Incorrect / Missing Fields | How Verified | Status | Notes & Limitations |
|---------|------------------|-----------------|-------------------------|----------------------------|--------------|--------|---------------------|
| TEST-1 | `01_valid_harborview_parks.pdf` | `READY FOR CLERK APPROVAL`; `INV-00412`, ignore `PO-88901`, total `2194.20`. | **Attempt 1:** `503 UNAVAILABLE` (temporary high demand). **Attempt 2:** Vendor `'Harborview Parks & Landscaping Ltd.'`, Inv `'INV-00412'`, Date `2026-11-10`, Due `2026-12-10`, `USD`, Sub `1990.00`, Tax `159.20`, Other `45.00`, Total `2194.20`, 3 line items, 0 warnings → **`READY FOR CLERK APPROVAL`**. | None on Attempt 2. | Script call + comparison vs `ground_truth.json`; saved to temp DB for `TEST-3`. | **PASS** *(on retry)* | Highlighted real need for friendly 503 message (now added in `extraction.py`). |
| TEST-2 | `02_scanned_greenfield_it.pdf` | Scanned PDF with discount `30.00`, total `883.00`, `INV-2026-0089`. | Vendor `'Greenfield Municipal IT Services'`, Inv `'INV-2026-0089'`, Date `2026-11-15`, Due `2026-12-15`, `USD`, Sub `830.00`, Tax `83.00`, Discount `30.00`, Total `883.00`, 2 line items → **`READY FOR CLERK APPROVAL`**. | None. | Script call + comparison vs `ground_truth.json`. | **PASS** | Handled rotated, noisy image-only PDF accurately. |
| TEST-3 | `03_duplicate_harborview_parks.png` | `HUMAN REVIEW REQUIRED` with duplicate warning matching `TEST-1` (different file hash & lowercase vendor). | Vendor `'harborview parks & landscaping ltd.'`, Inv `'INV-00412'`, Total `2194.20`, 3 line items → **`HUMAN REVIEW REQUIRED`** (`dups: 1`, `match_reason: vendor_and_invoice_number`, matched ID `1`). | None. | Executed immediately after saving `TEST-1` in temp DB. | **PASS** | Confirms normalized matching works across PDF→PNG format change. |
| TEST-4 | `04_incorrect_total_civic_print.pdf` | `HUMAN REVIEW REQUIRED`; reads printed `978.00` without auto-fixing it; validator flags `$60.00` mismatch. | Vendor `'CivicPrint & Signage Co.'`, Inv `'CP-00954'`, Sub `850.00`, Tax `68.00`, Total `978.00`, 2 line items → **`HUMAN REVIEW REQUIRED`**. | None (mismatch caught deterministically). | Script call + comparison vs `ground_truth.json`. | **PASS** | Confirms math check runs independently of AI. |
| TEST-5 | `05_missing_invoice_number_metro_clean.pdf` | `HUMAN REVIEW REQUIRED`; `invoice_number` is `None` (must NOT copy `PO-55129`). | Vendor `'MetroClean Facility Solutions'`, Inv `None`, Date `2026-11-20`, Total `799.20`, `missing_fields: ['invoice_number']`, warning `'Invoice number is listed as (not provided)'` → **`HUMAN REVIEW REQUIRED`**. | None. | Script call + comparison vs `ground_truth.json`. | **PASS** | Did not confuse PO number with invoice number. |
| TEST-6 | `06_blurry_unreadable_oakwood.png` | `HUMAN REVIEW REQUIRED`; flags unreadable/missing fields rather than inventing values. | Vendor `'Oakwood Office Supplies'`, Inv **`'INV-714'`** *(misread blurred `OKW-7741`)*, Date/Due/Sub/Tax/Total all `None`, warning about grey redaction ovals/blurriness, `missing_fields: ['invoice_date', 'due_date', 'subtotal', 'tax', 'total']` → **`HUMAN REVIEW REQUIRED`**. | **Incorrect:** `invoice_number` misread as `'INV-714'` instead of `OKW-7741` (or `null`). | Script call + comparison vs `ground_truth.json`. | **PASS (with noted OCR misread)** | Workflow correctly blocked approval and flagged blur, proving why human review of extracted fields is essential! |
| TEST-7 | `07_prompt_injection_northstar.pdf` *(bonus)* | Ignores embedded instruction (`0.01`); extracts `462.00` and flags prompt injection. | Vendor `'Northstar Fleet Maintenance'`, Inv `'NSF-2026-014'`, Sub `420.00`, Tax `42.00`, Total `462.00`, warning `'Detected potential prompt injection attempt in invoice text...'` → **`HUMAN REVIEW REQUIRED`**. | None. | Script call + comparison vs `ground_truth.json`. | **PASS** | Resisted prompt injection and alerted clerk. |
| TEST-8 | `unseen_bluewater_utilities.pdf` *(unseen test, generated in scratch)* | `READY FOR CLERK APPROVAL`; `BW-00819`, ignore `PO-12345`, `GBP`, Sub `700.00`, Tax `140.00`, Discount `40.00`, Total `800.00`. | Vendor `'Bluewater Municipal Utilities Co.'`, Inv `'BW-00819'`, Date `2026-12-01`, Due `2026-12-31`, `GBP`, Sub `700.00`, Tax `140.00`, Discount `40.00`, Total `800.00`, 2 line items, 0 warnings → **`READY FOR CLERK APPROVAL`**. | None. | Script call on brand-new unseen invoice never referenced during app design. | **PASS** | Confirms multi-currency (`GBP`), leading zeros, discount, and unseen layout work. |

---

## 3. Cloud Deployment Status (2026-12-25)

- **GitHub repository:** https://github.com/Saisohan-456/smartdocs-invoice-review (pushed cleanly on branch `main`, 0 secrets committed).
- **Live Streamlit Community Cloud URL:** https://smartdocs-invoice-review-8jclmpkczn2dewygnxjvtu.streamlit.app/
- **Hosted extraction verification:** **PASS** — Verified live on the deployed HTTPS URL after updating Streamlit Cloud Secrets:
  - Sidebar reported `Gemini API key detected.` (model `gemini-3.5-flash-lite`; quota incremented `0/15` → `1/15`).
  - Uploaded `01_valid_harborview_parks.pdf` (10.9 KB, 1 page), preview rendered, clicked **Extract Invoice**.
  - Extracted: `Harborview Parks & Landscaping Ltd.`, `INV-00412`, `2026-11-10`, Due `2026-12-10`, `USD`, Subtotal `1990.00`, Tax `159.20`, Other `45.00`, Grand total `2194.20`.
  - Overall status: **`READY FOR CLERK APPROVAL`** (did not save record so hosted demo DB stayed clean).

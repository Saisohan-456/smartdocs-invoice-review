# The Invoice That Almost Got Paid: Sai Sohan Kumar Kankanala

**SmartDocs Invoice Review** is a lightweight, AI-assisted invoice extraction and verification web application built with **Python**, **Streamlit**, **Google Gemini**, **Pydantic**, **PyMuPDF**, **Pillow**, and **SQLite**.

> **Safety notice:** This prototype uses **fictional invoice data only**. It **never** initiates or executes real payments, and it **never** claims an invoice is guaranteed safe to pay.

---

## The problem, in my words

A city council processes hundreds of supplier invoices every week arriving as digital PDFs and scanned images. Clerks manually re-type vendor names, invoice numbers, dates, line items, and totals into their payment system. That manual workflow is slow and error-prone — and one of the most expensive mistakes is **paying the same invoice twice** (for example, when a supplier emails a PDF and later sends a scanned copy).

This application gives a clerk one simple workspace to:
1. Upload a PDF or image invoice and preview it.
2. Extract structured fields using Google Gemini (without guessing missing values).
3. Review and edit every extracted field and line item.
4. Run deterministic Python checks (missing fields, date rules, exact `Decimal` math, and duplicate detection) completely independent of the AI.
5. Save reviewed records locally to SQLite — blocking approval whenever issues or duplicates exist.

---

## Questions I asked (and the answers), and questions I'd still ask

No council stakeholder provided confirmed answers during this hiring assessment, so **every item below is an open discovery question** paired with the prototype assumption I used. See [QUESTIONS_AND_ASSUMPTIONS.md](QUESTIONS_AND_ASSUMPTIONS.md) for the full table.

Key questions I would ask before a real rollout:
- What file formats, page counts, and maximum file sizes do suppliers send?
- How does the council officially define a duplicate invoice (e.g., vendor + invoice number, credit notes, amended invoices)?
- Can two different suppliers share the same invoice number?
- Which fields are mandatory for approval, and how should tax, discounts, and rounding tolerances be handled?
- Should historical invoices from the current payment system be imported for duplicate checking?
- Who is authorized to approve invoices, and how long must records and audit logs be retained?
- **Are there legal, privacy, or data-residency restrictions on sending real council invoices to an external AI API?**

---

## Assumptions I made

- Accepted files: PDF, PNG, JPG, JPEG up to **10 MB** and **10 PDF pages**.
- Different suppliers may reuse the same invoice number, so duplicate detection matches **normalized vendor name + normalized invoice number** (case-insensitive, whitespace trimmed/collapsed, preserving leading zeros and punctuation).
- A **SHA-256 file hash** is used as a secondary check for identical re-uploaded files, never as the sole duplicate check.
- Monetary math uses Python `Decimal` with a **±0.02** rounding tolerance. Missing optional fields (`tax`, `discount`, `other_charges`) remain `null` in storage and are distinguished from zero.
- Expected total formula: `Subtotal + Tax + Other Charges - Discount`.
- No fabricated numeric AI confidence scores — reliability is shown through observable validation checks and extraction warnings.
- No automatic fallback to fake data if AI extraction fails; failures report `EXTRACTION FAILED`.
- Fictional test data only; explicit customer sign-off is required before sending real invoices to an external AI provider.

---

## What I built and how to run it

### Project Structure

```text
The Invoice That Almost Got Paid/
├── app.py                        # Streamlit web UI ("SmartDocs Invoice Review")
├── extraction.py                 # Real Gemini multimodal extraction (google-genai + Pydantic)
├── models.py                     # Pydantic schemas and data models
├── validation.py                 # Deterministic Python validation (independent of AI)
├── database.py                   # SQLite persistence, parameterized SQL, duplicate checks
├── reports.py                    # Deterministic reporting, Excel (.xlsx) & PDF (.pdf) exports
├── utils.py                      # Normalization, Decimal/date parsing, hashing, PDF/image handling
├── requirements.txt              # Python dependencies
├── .env.example                  # Placeholder for GEMINI_API_KEY and optional settings
├── .gitignore                    # Ignores .env, .venv, *.db, secrets.toml, caches
├── .streamlit/
│   ├── config.toml               # Blue/white/neutral theme and upload limit
│   └── secrets.toml.example      # Placeholder secrets template for Streamlit Cloud
├── scripts/
│   └── generate_sample_invoices.py  # Generates 7 fictional sample invoices + ground_truth.json
├── sample_invoices/              # Ready-to-upload fictional test PDFs/PNGs
├── tests/
│   ├── conftest.py
│   ├── test_validation.py
│   ├── test_database.py
│   ├── test_duplicates.py
│   ├── test_extraction.py
│   ├── test_reports.py
│   └── test_utils.py
├── QUESTIONS_AND_ASSUMPTIONS.md
├── VERIFICATION_LOG.md
└── AI_USAGE.md
```

### Architecture & Data Flow

```text
Upload (PDF/PNG/JPG)
   │
   ▼
File validation (type, size, page count, integrity) + SHA-256 hash
   │
   ▼
Gemini Multimodal API (google-genai SDK, structured JSON -> Pydantic)
   │  (Prompt treats invoice content strictly as untrusted data)
   ▼
Editable Streamlit Form & Line Items Table (Review Invoice tab)
   │
   ▼
Deterministic Python Validator (Decimal math ±0.02, dates, required fields)
   + SQLite Duplicate Checker (normalized vendor + invoice #, plus file hash)
   │
   ▼
Clerk Review (Recheck Invoice -> explicit checkbox -> Save)
   │  (Submission UUID prevents rerun/double-click duplicate inserts)
   ▼
SQLite Database (data/invoices.db) -> Invoice History tab & search
```

### Key Features
- **A. Upload Invoice:** Drag-and-drop PDF/PNG/JPG/JPEG, file validation, page rendering preview via PyMuPDF/Pillow, loading spinner during extraction.
- **B. Extracted Invoice Details:** Editable header fields (`vendor_name`, `invoice_number`, `invoice_date`, `due_date`, `currency`, `subtotal`, `tax`, `discount`, `other_charges`, `total`) and dynamic line items editor.
- **C. Validation Results:** Clear individual checks and three overall statuses: `READY FOR CLERK APPROVAL`, `HUMAN REVIEW REQUIRED`, `EXTRACTION FAILED`.
- **D. Clerk Review:** **Recheck Invoice** button, explicit confirmation checkbox, **Save as Approved Record** (disabled if any blocking check fails), and **Save as Human Review Required** (logs flagged/duplicate invoices safely).
- **E. Invoice History:** Search saved records by vendor or invoice number and inspect line items and warnings.
- **F. Reports & Export:** Generate **Daily** (filtered by processing timestamp in a selectable timezone such as `UTC` or `Asia/Kolkata`, not invoice issue date), **Last N Invoices** (presets `5`, `10`, `20`, or custom), and **Specific Invoice** (search by invoice number with disambiguation by vendor & record ID) reports. Includes status filtering (`All`, `Approved by Clerk`, `Ready for Clerk Approval`, `Human Review Required`), non-overlapping summary counts (with duplicate overlap noted), currency-grouped totals (never combined), live preview, and in-memory **Excel (`.xlsx` — Summary, Invoice Details, Validation Issues, Line Items, formula-injection protection, leading zeros preserved as text)** and **PDF (`.pdf` — multi-page landscape summary + portrait single-invoice with line items + page numbers)** downloads without calling Gemini or altering approval statuses.
- **Clearly separated Demo Mode (optional sidebar tool):** Loads fictional ground-truth JSON from `sample_invoices/ground_truth.json` without calling Gemini — explicitly labeled as **NOT AI**.

### Technology Stack
- Python 3.11+
- Streamlit
- Google Gemini API via the official `google-genai` SDK (default model: `gemini-3.5-flash-lite`, configurable via `GEMINI_MODEL`)
- SQLite (`sqlite3` standard library)
- PyMuPDF (`fitz`) and Pillow
- Pydantic v2
- `python-dotenv`
- `openpyxl` (formatted `.xlsx` report export) and `reportlab` (multi-page `.pdf` report export)
- `tzdata` (IANA timezone support for daily report filtering on Windows/Linux)
- `pytest`

### Running Locally on Windows (PowerShell)

1. **Open PowerShell in the project folder:**
   ```powershell
   cd "C:\Users\bhAAi SOhan\Downloads\The Invoice That Almost Got Paid"
   ```

2. **Create and activate a virtual environment:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```
   *(If PowerShell blocks script execution, run `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` once.)*

3. **Install dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```

4. **Configure your Gemini API key:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Open `.env` in a text editor and replace `your_api_key_here` with your key from Google AI Studio:
   ```env
   GEMINI_API_KEY=your_real_key_here
   GEMINI_MODEL=gemini-3.5-flash-lite
   ```
   Never commit `.env` to GitHub.

5. **Run the Streamlit app:**
   ```powershell
   streamlit run app.py
   ```
   Open the local URL printed in the terminal (usually `http://localhost:8501`).

6. **Run the automated tests:**
   ```powershell
   pytest -v
   ```

7. **(Optional) Regenerate the sample invoices:**
   ```powershell
   python scripts/generate_sample_invoices.py
   ```

### Duplicate Detection Logic
1. Normalize vendor name and invoice number by trimming leading/trailing whitespace, collapsing repeated spaces, and applying `.casefold()` while **preserving hyphens, slashes, and leading zeros** (`INV-00412` ≠ `INV-412`).
2. Match against existing records in SQLite where both normalized vendor name and normalized invoice number match.
3. Also check the uploaded file's **SHA-256 hash** as a secondary check for exact re-uploads.
4. Recheck duplicates immediately inside `database.save_invoice()` before inserting an `APPROVED_BY_CLERK` record — blocking approval even if the UI state was stale.
5. Protect against Streamlit reruns and double-clicks with a unique `submission_token` per upload session.

### Deployment (GitHub + Streamlit Community Cloud)

#### 1. Initialize Git and Push to GitHub
Create an empty repository on GitHub (e.g. `smartdocs-invoice-review`), then run:
```powershell
git init
git status
git add .
git commit -m "Initial SmartDocs Invoice Review prototype"
git branch -M main
git remote add origin https://github.com/<your-username>/<your-repo-name>.git
git push -u origin main
```
Double-check `git status` before committing to ensure `.env`, `*.db`, `.venv/`, and `.streamlit/secrets.toml` are **not** staged.

#### 2. Deploy on Streamlit Community Cloud
1. Sign in at https://share.streamlit.io with GitHub.
2. Click **New app**, pick your repository, branch `main`, and main file path `app.py`.
3. Open **Advanced settings → Secrets** and add:
   ```toml
   GEMINI_API_KEY = "your_real_key_here"
   GEMINI_MODEL = "gemini-3.5-flash-lite"
   ```
4. Click **Deploy**.

> **Hosting limitation:** On free Streamlit Community Cloud instances, the local filesystem (including `data/invoices.db`) is **ephemeral** and may reset on restarts or redeployments. For durable production storage, replace SQLite with a managed database (e.g., PostgreSQL). For this hiring assessment, a local demonstration or screen recording is recommended alongside any live link.

- **GitHub Repository URL:** https://github.com/Saisohan-456/smartdocs-invoice-review
- **Live URL:** https://smartdocs-invoice-review-8jclmpkczn2dewygnxjvtu.streamlit.app/

### Data Privacy & Public Hosting Considerations
- **Use fictional or non-sensitive invoices only.** Uploaded invoice documents are transmitted to the configured **Google Gemini API** for structured extraction.
- **Hosted SQLite limitation:** On free Streamlit Community Cloud instances, the local filesystem (including `data/invoices.db`) is **ephemeral** and may reset on restarts or redeployments. Additionally, records stored in a single hosted SQLite file may be visible to other demo visitors in the **Invoice History** tab. For durable, tenant-isolated production storage, replace SQLite with an authenticated managed database (e.g., PostgreSQL).
- **Cost & abuse guardrails:** Extractions run **only** on explicit button click (never on reruns), with per-session quota (`15` extractions/session) and a `5`-second cooldown, plus file-type, size (`10 MB`), and page-count (`10` pages) limits.
- **No real payments:** The application never connects to any bank, ERP, or payment gateway.
- **No destructive schema changes:** Existing SQLite records are preserved as-is; because the current schema does not store a Purchase Order (PO) number column, exported reports display `Not available` for PO Number rather than inventing data.
- **Public report access limitation:** Because this prototype has no authentication layer, the **Reports & Export** tab reads all fictional records currently in the demo SQLite database. Never upload confidential council invoices to the public demo.

### Design Decisions & Trade-offs
- **Why Streamlit?** Fastest clean UI for a 4–6 hour Python prototype without adding React/Node build overhead.
- **Why SQLite?** Zero setup, parameterized SQL, local persistence, easy to inspect and explain.
- **Why `Optional[str]` in the Gemini Pydantic schema for numbers?** Avoids floating-point rounding during JSON decoding and lets Python parse exact `Decimal` values strictly while distinguishing `null` from `0`.
- **Why omit `temperature` for Gemini 3.5+?** Newer Gemini 3.5+ models deprecate manual `temperature`/`top_p`/`top_k` sampling settings; relying on strong system instructions and `response_schema` keeps the integration clean and forward-compatible.
- **Why keep Demo Mode separate?** So reviewers without an API key can test editing, validation, and duplicate detection offline without ever confusing mock data with real AI extraction.

---

## How I checked it works

- **Automated unit & integration tests (`pytest`):** 38 passing tests covering validation rules, rounding tolerance, duplicate detection, SQLite persistence, idempotent saves, file/amount/date parsing, mocked extraction error handling (`503`, `429`, missing key, malformed JSON), and **Reports & Export** (timezone boundaries, Last N tie-breaking, specific invoice disambiguation, status distinction, duplicate overlap, multi-currency totals, formula-injection protection, Excel workbook sheets/formatting, multi-page & single-invoice PDF generation, and empty reports).
- **Live Gemini AI verification (`gemini-3.5-flash-lite`):** Tested all 7 fictional sample invoices in `sample_invoices/` plus 1 unseen multi-currency (`GBP`) invoice (`unseen_bluewater_utilities.pdf`). Verified duplicate detection across PDF→PNG format change, prompt-injection detection, and honest OCR misread logging on the blurry image (`TEST-6`). Full table in [VERIFICATION_LOG.md](VERIFICATION_LOG.md).
- **End-to-end UI flow check (`AppTest`):** Verified Demo Mode workflow with a temporary SQLite database: `TEST-1` approval gated by checkbox → `TEST-3` duplicate detected & approval disabled → `TEST-4` edit & `Recheck Invoice` transitions to `READY FOR CLERK APPROVAL`.
- **Sample invoices:** 7 fictional test files (6 required scenarios + 1 bonus prompt-injection invoice) generated in `sample_invoices/` with `sample_invoices/ground_truth.json`.
- **Honest verification status:** See [VERIFICATION_LOG.md](VERIFICATION_LOG.md) for the exact automated test results and which live Gemini AI extraction tests are still pending manual run with an API key.

---

## How I used AI tools

Full details (including tool roles, what was AI-assisted vs reviewed, catches made during development, and transcript attachment links) are documented in [AI_USAGE.md](AI_USAGE.md).

---

## What I'd do next with more time

1. **Managed database & audit trail:** Move from local SQLite to PostgreSQL with immutable approval/edit audit logs and user authentication (clerk vs manager roles).
2. **Fuzzy duplicate detection:** Catch near-duplicate invoice numbers (e.g., `INV-00412` vs `INV00412` or `I` vs `1` OCR typos) and similar vendor names (e.g., `Ltd.` vs `Limited`).
3. **Structured evaluation harness:** Run a larger benchmark of real-world anonymized invoices to measure field-level precision/recall across Gemini models.
4. **ERP / accounting export:** Export clerk-approved records as a review CSV/JSON batch for downstream finance import (still without auto-executing payments).
5. **PO matching & supplier allow-list:** Check invoice totals against approved purchase orders and flag unknown vendor bank details or tax IDs.

---

## Demo: `<link to a 3–5 minute video>`

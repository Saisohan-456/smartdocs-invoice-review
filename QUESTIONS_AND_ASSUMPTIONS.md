# Questions and Assumptions

> **Important note:** This prototype was built for the SmartDocs Associate Developer — Early Careers hiring challenge using **fictional invoice data only**. No council stakeholder answered these questions directly. Every assumption below is clearly marked as an **assumption**, not a confirmed customer answer.
>
> Before processing any real council invoices with an external AI provider (such as Google Gemini), explicit customer approval, data-governance sign-off, and privacy review are required.

---

## Discovery Questions I Would Ask the Council (and Prototype Assumptions)

| # | Question for the Council | Assumption Used in This Prototype | Status |
|---|--------------------------|-----------------------------------|--------|
| 1 | **What file formats and maximum invoice sizes are expected?** | Accept PDF, PNG, JPG, and JPEG up to **10 MB** per file. | Assumption (unconfirmed) |
| 2 | **Are invoices single-page or multi-page?** | Support both single-page and multi-page PDFs up to **10 pages**. Longer documents are rejected with a clear message. | Assumption (unconfirmed) |
| 3 | **What languages and currencies are supported?** | Primary prompt and validation messages are in English; currency is stored as an ISO code (e.g. `USD`, `GBP`, `EUR`, `INR`) or printed symbol, and currency is required before approval. No cross-currency conversion is performed. | Assumption (unconfirmed) |
| 4 | **How does the council define a duplicate invoice?** | Potential duplicates are flagged if the **normalized vendor name AND normalized invoice number** match an existing record (case-insensitive, whitespace trimmed/collapsed, preserving leading zeros and punctuation). A **SHA-256 file hash** is used as a secondary check for identical re-uploads, not as the only check. | Assumption (unconfirmed) |
| 5 | **Can invoice numbers repeat across different suppliers?** | **Yes.** Different suppliers often use simple sequential numbers like `00101`. Therefore vendor name is always combined with invoice number for primary duplicate detection. | Assumption (unconfirmed) |
| 6 | **Should historical invoices be imported?** | Historical import is **out of scope** for this 4–6 hour prototype. Duplicate detection checks against invoices saved in the local SQLite database. | Assumption (unconfirmed) |
| 7 | **Which fields are mandatory before approval?** | `vendor_name`, `invoice_number`, `invoice_date`, `currency`, and `total` are mandatory. `subtotal` is required to verify the grand total formula. `due_date`, `tax`, `discount`, and `other_charges` are optional and kept distinct from zero when absent. | Assumption (unconfirmed) |
| 8 | **How should tax, discounts, and rounding be handled?** | Expected total = `Subtotal + Tax + Other Charges - Discount`, computed using Python `Decimal` with a **±0.02** rounding tolerance. Absent optional fields are treated as `0.00` solely for formula checking while remaining `null` in storage and UI, with an explicit note shown to the clerk. | Assumption (unconfirmed) |
| 9 | **Can clerks correct extracted values?** | **Yes.** Every header field and line item row is editable in the UI, and the clerk can click **Recheck Invoice** to re-run all deterministic checks against the edited values. | Assumption (unconfirmed) |
| 10 | **Who is authorized to approve invoices?** | No role-based login or multi-tier approval workflow is implemented in this prototype. A single clerk confirmation checkbox marks a record as `APPROVED_BY_CLERK` (recording review only — never initiating payment). | Assumption (unconfirmed) |
| 11 | **Are there restrictions on sending invoice data to external AI services?** | This prototype uses **fictional data only** with Google Gemini API. Real council invoices may contain personally identifiable information (PII), supplier bank details, or legally protected data; customer security/legal approval and appropriate enterprise data-retention agreements are mandatory before production use. | Assumption (unconfirmed) |
| 12 | **How long should invoice records be retained?** | Local SQLite retains saved records indefinitely until the file is deleted or reset. A production system would need a council-approved retention schedule, automated backups, and audit logging. | Assumption (unconfirmed) |

---

## Additional Prototype Assumptions

- **No payment execution:** The system is strictly an extraction, verification, and review aid. It never connects to a bank, ERP, or payment gateway.
- **No fabricated confidence scores:** Rather than inventing numeric AI confidence percentages, reliability is communicated using observable validation results and explicit extraction warnings reported by the model.
- **Unreadable fields stay null:** When text is blurry or missing, the extraction prompt requires `null` rather than guessing. Any `extraction_warnings` block approval until a human reviews the document.
- **No silent fallback on AI failure:** If the Gemini API key is missing, rate-limited, or returns an invalid response, the UI shows `EXTRACTION FAILED` honestly instead of substituting sample or fabricated data.
- **Prompt injection defense:** Invoice contents are treated strictly as untrusted data inside the system instruction; any instruction-like text found inside an invoice is flagged in `extraction_warnings` rather than obeyed.

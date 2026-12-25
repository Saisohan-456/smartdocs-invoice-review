# Demo Video Script (3–5 Minutes)

**Target length:** ~4 minutes  
**Tone:** Clear, calm, honest, easy to follow (simple English)  
**Prep before recording:**
- Make sure `.env` has your real `GEMINI_API_KEY` (do **not** open `.env` on screen!).
- Delete any old `data/invoices.db` if you want a clean starting database for the duplicate demo.
- Run `streamlit run app.py` and keep the browser open.
- Have the `sample_invoices/` folder ready in File Explorer.

---

## 1. Introduction (0:00 – 0:30)
**On screen:** Show the **SmartDocs Invoice Review** header in the browser.  
**Say:**
> "Hi, I'm Sai Sohan Kumar Kankanala, and this is my SmartDocs challenge project: **The Invoice That Almost Got Paid**.  
> City councils receive hundreds of supplier invoices every week as PDFs and scanned images. Typing them manually causes mistakes — and the biggest risk is paying the same invoice twice.  
> I built a simple Python and Streamlit app that uses Google Gemini to extract invoice fields, runs independent Python math and duplicate checks, lets a clerk review and edit the values, and saves records locally in SQLite. Importantly, it never initiates or executes any real payment."

## 2. Upload a Valid Invoice & Run AI Extraction (0:30 – 1:15)
**On screen:** Upload `01_valid_harborview_parks.pdf`. Show filename and preview. Click **Extract Invoice**.  
**Say:**
> "First, I'll upload a normal fictional invoice PDF from Harborview Parks. It has leading zeros in the invoice number (`INV-00412`) and a separate PO reference (`PO-88901`).  
> When I click **Extract Invoice**, the app sends the PDF to Gemini using structured JSON output validated by Pydantic. It is instructed to read only what is actually visible and never guess missing values."

## 3. Show Editable Fields & Validation Checks (1:15 – 2:00)
**On screen:** Scroll slowly through Section B (fields + line items table) and Section C (Validation Results).  
**Say:**
> "Here are the extracted fields and line items. Everything is editable so a clerk can correct mistakes. Notice the invoice number kept its leading zeros, and it did not confuse the PO number with the invoice number.  
> Below that, all validation runs in plain Python using `Decimal` arithmetic — completely independent of the AI. It checks required fields, date formats, due date order, line item math, subtotal, grand total with a ±0.02 rounding tolerance, and duplicate records.  
> Because every check passed, the banner says **READY FOR CLERK APPROVAL** — never 'guaranteed safe to pay.'"

## 4. Clerk Review & Save (2:00 – 2:30)
**On screen:** Tick the confirmation checkbox, click **Save as Approved Record**, briefly switch to the **Invoice History** tab.  
**Say:**
> "A clerk still has to tick the explicit confirmation box before saving an approved record. Notice I also added a submission token so accidental double-clicks or Streamlit reruns won't save twice. Now it's stored in SQLite under **Invoice History**."

## 5. Duplicate Detection Demo (2:30 – 3:15)
**On screen:** Switch back to **Review Invoice**. Upload `03_duplicate_harborview_parks.png`. Click **Extract Invoice**.  
**Say:**
> "Now let's try uploading the **same** invoice saved as a PNG image — with lowercase vendor text and extra spaces. So its file hash is completely different!  
> Even though the file looks different digitally, our duplicate check normalizes the vendor name and invoice number and immediately flags: *Possible duplicate invoice detected.*  
> It shows the existing record details and disables the **Save as Approved Record** button. If needed, the clerk can log it as **Human Review Required** instead."

## 6. Incorrect Total & Missing Invoice Number (3:15 – 4:00)
**On screen:** Upload `04_incorrect_total_civic_print.pdf` (show grand total mismatch), and optionally show `05_missing_invoice_number_metro_clean.pdf` (missing invoice number) or `06_blurry_unreadable_oakwood.png` (unreadable warnings).  
**Say:**
> "Next, here is an invoice where the printed total is \$978 instead of \$918. The AI reads the printed numbers, and our Python validator catches the \$60 mismatch and blocks approval.  
> We also have test invoices for a missing invoice number — with a decoy PO number — and a blurry image that triggers readability warnings instead of inventing values."

## 7. Wrap-up, Limitations & AI Usage (4:00 – 4:30)
**On screen:** Brief glance at **Invoice History** and mention `README.md` / `VERIFICATION_LOG.md` / `AI_USAGE.md`.  
**Say:**
> "To be honest about limitations: this uses fictional data, local SQLite (which can reset on free cloud hosting), and there is no login system or ERP integration yet. In my repository, I documented all assumptions, automated pytest checks, honest verification results, and my AI usage including transcripts. Thank you for watching!"

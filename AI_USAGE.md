# AI Usage Documentation

## Tools Used

1. **Antigravity (Google DeepMind coding assistant)**
   - **What it helped with:**
     - Inspecting the workspace and Python environment.
     - Checking current Google GenAI SDK (`google-genai`) and active Gemini model naming (`gemini-3.5-flash-lite`) via web search before coding, which caught the deprecation of `gemini-2.5-flash` and the deprecation of manual `temperature` parameters on Gemini 3.5+ models.
     - Generating the application modules (`app.py`, `models.py`, `utils.py`, `extraction.py`, `validation.py`, `database.py`), sample invoice generator (`scripts/generate_sample_invoices.py`), automated pytest suite (`tests/`), and documentation drafts.
     - Running the sample generator and automated test suite and checking for errors.
2. **ChatGPT** *(fill in if used)*
   - If you also used ChatGPT (for brainstorming, understanding concepts, practicing interview answers, or reviewing wording), briefly list what it helped with here. Remove this entry if you did not use it.
3. **Google Gemini API (`google-genai` SDK, default model `gemini-3.5-flash-lite`)**
   - Used inside the application itself (at runtime) to perform multimodal structured invoice extraction into JSON validated by Pydantic.

---

## Which Parts Were AI-Assisted vs Reviewed by Me

- **AI-assisted generation:** Initial code structure, Pydantic models, SQLite helpers, validation logic, Streamlit UI layout, sample invoice PDF/PNG generator, unit tests, and documentation templates were generated with Antigravity.
- **My review & verification checklist (complete before submitting):**
  - [ ] Read through `models.py`, `utils.py`, `extraction.py`, `validation.py`, `database.py`, and `app.py` so I can explain how each file works.
  - [ ] Ran `pytest` locally and confirmed the test results in `VERIFICATION_LOG.md`.
  - [ ] Added my own `GEMINI_API_KEY` to `.env` (never committed) and manually tested the real Gemini extraction against all sample invoices in `sample_invoices/`.
  - [ ] Updated `VERIFICATION_LOG.md` with the real extraction results and any mistakes or missing fields I observed.
  - [ ] Recorded a 3–5 minute demo video following `DEMO_SCRIPT.md`.

---

## Issues, Limitations, or Corrections Caught During Development

- **Deprecated model / parameter catch:** While checking current Gemini API documentation, we found that `gemini-2.5-flash` is deprecated and rerouted, and custom sampling parameters (`temperature`, `top_p`, `top_k`) are deprecated on Gemini 3.5+ models. The code defaults to `gemini-3.5-flash-lite` (configurable via `GEMINI_MODEL`) and omits `temperature`, relying on strong `system_instruction` and Pydantic `response_schema` instead.
- **`.env` path fix for Streamlit:** Updated `extraction.py` to load `.env` from `Path(__file__).resolve().parent / ".env"` after the user's valid `.env` file wasn't picked up reliably during Streamlit reruns.
- **Transient `503 UNAVAILABLE` caught during live test:** On Attempt 1 of `TEST-1`, Gemini returned `503 UNAVAILABLE` due to temporary high demand. Added a clear, user-friendly `503` retry message in `extraction.py` (with unit test) and confirmed Attempt 2 succeeded.
- **Real OCR misread on blurry image (`TEST-6`):** Live Gemini extraction misread blurred `OKW-7741` as `INV-714` while accurately returning `null` for occluded dates/totals and flagging blurriness warnings. Recorded honestly in `VERIFICATION_LOG.md` as concrete proof of why human verification is required.
- **Cloud-readiness updates (Antigravity):** Added `.streamlit/secrets.toml.example`, anchored `DEFAULT_DB_PATH` relative to `database.py`, pinned major-version bounds in `requirements.txt`, added `.agents/` and credential patterns to `.gitignore`, added per-session extraction quota/cooldown and public demo privacy notices in `app.py`, and initialized a clean local Git repository on `main`.

---

## AI Conversation Transcripts (Required by SmartDocs)

SmartDocs explicitly requests AI conversation transcripts with the submission.

> **Reminder before submitting:** Export or attach the actual conversation links/transcripts from **Antigravity** (and **ChatGPT**, if used) here or in your submission email/form. Do **not** edit out errors or fabricate transcripts.

- **Antigravity transcript / link:** `<attach exported transcript or share link here>`
- **ChatGPT transcript / link (if used):** `<attach exported transcript or share link here>`

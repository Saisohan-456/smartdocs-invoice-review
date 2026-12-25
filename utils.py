"""Utility helpers for normalization, exact Decimal parsing, dates, hashing, and files."""

from __future__ import annotations

import hashlib
import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Optional

import pymupdf as fitz  # PyMuPDF
from PIL import Image, UnidentifiedImageError

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg"}
MAX_FILE_SIZE_MB = 10
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024
MAX_PDF_PAGES = 10
PREVIEW_DPI = 150
EXTRACTION_PDF_DPI = 180

SUPPORTED_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%m/%d/%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
)

CURRENCY_MAP = {
    "$": "USD",
    "£": "GBP",
    "€": "EUR",
    "₹": "INR",
    "US$": "USD",
    "A$": "AUD",
    "C$": "CAD",
}


class FileValidationError(ValueError):
    """Raised when an uploaded file fails type, size, or integrity checks."""


def clean_text(value: Optional[str]) -> Optional[str]:
    """Strip surrounding whitespace and convert blank strings to None."""
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped if stripped else None


def normalize_identifier(value: Optional[str]) -> Optional[str]:
    """Normalize vendor names and invoice numbers for duplicate matching.

    Rules:
    - Strip leading/trailing whitespace.
    - Collapse repeated internal whitespace to a single space.
    - Convert to case-insensitive lowercase using casefold().
    - Preserve meaningful characters, hyphens, slashes, and leading zeros.
    """
    cleaned = clean_text(value)
    if cleaned is None:
        return None
    collapsed = re.sub(r"\s+", " ", cleaned)
    return collapsed.casefold()


def normalize_currency(value: Optional[str]) -> Optional[str]:
    """Return a clean uppercase currency code/label while keeping symbols mapped."""
    cleaned = clean_text(value)
    if cleaned is None:
        return None
    if cleaned in CURRENCY_MAP:
        return CURRENCY_MAP[cleaned]
    upper = cleaned.upper()
    if upper in CURRENCY_MAP:
        return CURRENCY_MAP[upper]
    return upper


def compute_file_hash(file_bytes: bytes) -> str:
    """Return the SHA-256 hex digest for raw uploaded invoice bytes."""
    return hashlib.sha256(file_bytes).hexdigest()


def parse_decimal(value: Optional[str | int | float | Decimal]) -> tuple[Optional[Decimal], bool]:
    """Parse a numeric string into a Decimal.

    Returns a tuple of ``(decimal_value, is_valid)``:
    - Blank / None -> ``(None, True)``  (missing, NOT zero)
    - Valid number -> ``(Decimal(...), True)``
    - Unparseable text -> ``(None, False)``
    """
    if value is None:
        return None, True
    if isinstance(value, Decimal):
        return (value, True) if value.is_finite() else (None, False)
    if isinstance(value, (int, float)):
        try:
            d = Decimal(str(value))
            return (d, True) if d.is_finite() else (None, False)
        except InvalidOperation:
            return None, False

    raw = str(value).strip()
    if not raw:
        return None, True

    # Remove common currency symbols and internal spaces/commas used as thousand separators.
    cleaned = raw
    for symbol in ("US$", "C$", "A$", "Rs.", "Rs", "INR", "USD", "GBP", "EUR", "$", "£", "€", "₹"):
        cleaned = cleaned.replace(symbol, "")
    cleaned = cleaned.strip().replace(" ", "")

    # Handle accounting-style negative numbers such as (125.00).
    negative_parens = cleaned.startswith("(") and cleaned.endswith(")")
    if negative_parens:
        cleaned = cleaned[1:-1].strip()

    # Reject ambiguous leftover alphabetic characters.
    if re.search(r"[A-Za-z]", cleaned):
        return None, False

    # Remove thousands separators when formatted like 1,234.56.
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") < cleaned.rfind("."):
            cleaned = cleaned.replace(",", "")
        else:
            # European format 1.234,56
            cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        # Either thousands separator (1,200) or decimal comma (12,50).
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            cleaned = cleaned.replace(",", ".")
        elif all(len(p) == 3 for p in parts[1:]):
            cleaned = cleaned.replace(",", "")
        else:
            return None, False

    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None, False

    if not dec.is_finite():
        return None, False
    if negative_parens:
        dec = -abs(dec)
    return dec, True


def format_decimal(value: Optional[Decimal]) -> Optional[str]:
    """Format a Decimal with two decimal places for display/storage."""
    if value is None:
        return None
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def parse_date(value: Optional[str]) -> tuple[Optional[date], bool]:
    """Parse an invoice date string into a Python date.

    Returns ``(parsed_date, is_valid)``:
    - Blank / None -> ``(None, True)`` (missing, checked separately)
    - Valid date -> ``(date_obj, True)``
    - Invalid/unparseable date -> ``(None, False)``
    """
    cleaned = clean_text(value)
    if cleaned is None:
        return None, True

    # Prefer strict ISO YYYY-MM-DD first.
    for fmt in SUPPORTED_DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).date(), True
        except ValueError:
            continue
    return None, False


def get_file_extension(filename: str) -> str:
    """Return lowercase file extension including leading dot."""
    return Path(filename).suffix.lower()


def get_mime_type(filename: str) -> str:
    """Return the MIME type for a supported invoice filename."""
    ext = get_file_extension(filename)
    return {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }.get(ext, "application/octet-stream")


def validate_uploaded_file(filename: str, file_bytes: bytes) -> tuple[str, int]:
    """Validate uploaded invoice file extension, size, and basic readability.

    Returns ``(extension, page_count)``.
    Raises ``FileValidationError`` with a user-friendly message on failure.
    """
    if not filename:
        raise FileValidationError("No filename was provided.")

    ext = get_file_extension(filename)
    if ext not in ALLOWED_EXTENSIONS:
        allowed_list = ", ".join(sorted(e.lstrip(".").upper() for e in ALLOWED_EXTENSIONS))
        raise FileValidationError(
            f"Unsupported file type '{ext or 'unknown'}'. Please upload one of: {allowed_list}."
        )

    if not file_bytes:
        raise FileValidationError("The uploaded file is empty (0 bytes).")

    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        size_mb = len(file_bytes) / (1024 * 1024)
        raise FileValidationError(
            f"File size ({size_mb:.2f} MB) exceeds the {MAX_FILE_SIZE_MB} MB limit."
        )

    if ext == ".pdf":
        try:
            with fitz.open(stream=file_bytes, filetype="pdf") as doc:
                if doc.needs_pass:
                    raise FileValidationError(
                        "This PDF is password-protected. Please upload an unlocked copy."
                    )
                page_count = len(doc)
                if page_count == 0:
                    raise FileValidationError("The uploaded PDF contains no pages.")
                if page_count > MAX_PDF_PAGES:
                    raise FileValidationError(
                        f"This PDF has {page_count} pages. The maximum supported limit is {MAX_PDF_PAGES} pages."
                    )
                return ext, page_count
        except FileValidationError:
            raise
        except Exception as exc:
            raise FileValidationError(
                "The uploaded PDF appears corrupted or unreadable."
            ) from exc

    # Image validation (PNG, JPG, JPEG)
    try:
        with Image.open(io.BytesIO(file_bytes)) as img:
            img.verify()
        return ext, 1
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise FileValidationError(
            "The uploaded image appears corrupted or is not a valid PNG/JPG file."
        ) from exc


def render_invoice_pages(
    filename: str,
    file_bytes: bytes,
    dpi: int = PREVIEW_DPI,
    max_pages: int = MAX_PDF_PAGES,
) -> list[Image.Image]:
    """Render an invoice PDF or image file into a list of RGB PIL Images."""
    ext = get_file_extension(filename)
    if ext == ".pdf":
        images: list[Image.Image] = []
        zoom = dpi / 72.0
        matrix = fitz.Matrix(zoom, zoom)
        with fitz.open(stream=file_bytes, filetype="pdf") as doc:
            pages_to_render = min(len(doc), max_pages)
            for page_index in range(pages_to_render):
                page = doc.load_page(page_index)
                pix = page.get_pixmap(matrix=matrix, alpha=False)
                img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                images.append(img)
        return images

    with Image.open(io.BytesIO(file_bytes)) as img:
        return [img.convert("RGB").copy()]

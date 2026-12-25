"""SQLite persistence and duplicate detection, kept strictly separate from UI code."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from models import (
    DuplicateMatch,
    InvoiceData,
    LineItemSchema,
    ReviewStatus,
    SavedInvoiceRecord,
)
from utils import clean_text, normalize_currency, normalize_identifier

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "invoices.db"


class DuplicateSaveError(ValueError):
    """Raised when attempting to approve a record that duplicates an existing invoice."""

    def __init__(self, message: str, matches: list[DuplicateMatch]):
        super().__init__(message)
        self.matches = matches


def get_database_path(db_path: Optional[str | Path] = None) -> Path:
    """Resolve the SQLite database path from argument, env var, or default."""
    if db_path is not None:
        return Path(db_path)
    env_path = os.getenv("DATABASE_PATH")
    if env_path and env_path.strip():
        return Path(env_path.strip())
    return DEFAULT_DB_PATH


@contextmanager
def _connect(db_path: Path) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Optional[str | Path] = None) -> Path:
    """Create the SQLite invoices table and indexes if they do not exist."""
    resolved = get_database_path(db_path)
    with _connect(resolved) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS invoices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                submission_token TEXT UNIQUE,
                vendor_name TEXT,
                normalized_vendor_name TEXT,
                invoice_number TEXT,
                normalized_invoice_number TEXT,
                invoice_date TEXT,
                due_date TEXT,
                currency TEXT,
                line_items_json TEXT NOT NULL DEFAULT '[]',
                subtotal TEXT,
                tax TEXT,
                discount TEXT,
                other_charges TEXT,
                total TEXT,
                review_status TEXT NOT NULL,
                clerk_confirmed INTEGER NOT NULL DEFAULT 0,
                validation_warnings_json TEXT NOT NULL DEFAULT '[]',
                extraction_warnings_json TEXT NOT NULL DEFAULT '[]',
                file_name TEXT,
                file_hash TEXT,
                data_source TEXT NOT NULL DEFAULT 'gemini_ai',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_invoices_vendor_number
            ON invoices (normalized_vendor_name, normalized_invoice_number)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_invoices_file_hash
            ON invoices (file_hash)
            """
        )
    return resolved


def _row_to_record(row: sqlite3.Row) -> SavedInvoiceRecord:
    raw_items = json.loads(row["line_items_json"] or "[]")
    line_items = [LineItemSchema(**item) for item in raw_items]
    return SavedInvoiceRecord(
        id=row["id"],
        submission_token=row["submission_token"],
        vendor_name=row["vendor_name"],
        normalized_vendor_name=row["normalized_vendor_name"],
        invoice_number=row["invoice_number"],
        normalized_invoice_number=row["normalized_invoice_number"],
        invoice_date=row["invoice_date"],
        due_date=row["due_date"],
        currency=row["currency"],
        line_items=line_items,
        subtotal=row["subtotal"],
        tax=row["tax"],
        discount=row["discount"],
        other_charges=row["other_charges"],
        total=row["total"],
        review_status=row["review_status"],
        clerk_confirmed=bool(row["clerk_confirmed"]),
        validation_warnings=json.loads(row["validation_warnings_json"] or "[]"),
        extraction_warnings=json.loads(row["extraction_warnings_json"] or "[]"),
        file_name=row["file_name"],
        file_hash=row["file_hash"],
        data_source=row["data_source"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def find_potential_duplicates(
    vendor_name: Optional[str],
    invoice_number: Optional[str],
    file_hash: Optional[str] = None,
    db_path: Optional[str | Path] = None,
    exclude_id: Optional[int] = None,
) -> list[DuplicateMatch]:
    """Find saved invoices matching normalized (vendor, invoice_number) or file hash.

    File hash is a secondary signal and never replaces vendor + invoice number matching,
    because the same invoice can be re-scanned or saved in a different format.
    """
    resolved = init_db(db_path)
    norm_vendor = normalize_identifier(vendor_name)
    norm_number = normalize_identifier(invoice_number)
    cleaned_hash = clean_text(file_hash)

    clauses: list[str] = []
    params: list[object] = []

    if norm_vendor and norm_number:
        clauses.append("(normalized_vendor_name = ? AND normalized_invoice_number = ?)")
        params.extend([norm_vendor, norm_number])

    if cleaned_hash:
        clauses.append("(file_hash = ?)")
        params.append(cleaned_hash)

    if not clauses:
        return []

    where_sql = " OR ".join(clauses)
    if exclude_id is not None:
        where_sql = f"({where_sql}) AND id != ?"
        params.append(exclude_id)

    query = f"SELECT * FROM invoices WHERE {where_sql} ORDER BY id DESC"

    matches: list[DuplicateMatch] = []
    with _connect(resolved) as conn:
        rows = conn.execute(query, params).fetchall()
        for row in rows:
            id_match = (
                bool(norm_vendor and norm_number)
                and row["normalized_vendor_name"] == norm_vendor
                and row["normalized_invoice_number"] == norm_number
            )
            hash_match = bool(cleaned_hash) and row["file_hash"] == cleaned_hash
            if id_match and hash_match:
                reason = "both"
            elif id_match:
                reason = "vendor_and_invoice_number"
            else:
                reason = "file_hash"

            matches.append(
                DuplicateMatch(
                    id=row["id"],
                    vendor_name=row["vendor_name"],
                    invoice_number=row["invoice_number"],
                    invoice_date=row["invoice_date"],
                    total=row["total"],
                    currency=row["currency"],
                    review_status=row["review_status"],
                    match_reason=reason,
                    file_name=row["file_name"],
                    created_at=row["created_at"],
                )
            )
    return matches


def get_invoice_by_token(
    submission_token: str,
    db_path: Optional[str | Path] = None,
) -> Optional[SavedInvoiceRecord]:
    """Return an existing record by its idempotent submission token, if present."""
    if not submission_token:
        return None
    resolved = init_db(db_path)
    with _connect(resolved) as conn:
        row = conn.execute(
            "SELECT * FROM invoices WHERE submission_token = ?",
            (submission_token,),
        ).fetchone()
    return _row_to_record(row) if row else None


def save_invoice(
    invoice: InvoiceData,
    review_status: ReviewStatus,
    clerk_confirmed: bool,
    validation_warnings: list[str],
    file_name: Optional[str] = None,
    file_hash: Optional[str] = None,
    data_source: str = "gemini_ai",
    submission_token: Optional[str] = None,
    db_path: Optional[str | Path] = None,
) -> tuple[SavedInvoiceRecord, bool]:
    """Persist a reviewed invoice record to SQLite.

    Returns ``(record, created)`` where ``created`` is False if an identical
    ``submission_token`` was already saved (protecting against Streamlit reruns
    or accidental double-clicks).

    Immediately rechecks duplicates before inserting an approved record and
    raises ``DuplicateSaveError`` if a duplicate exists.
    """
    resolved = init_db(db_path)

    # Idempotency check prevents duplicate inserts from repeated clicks or reruns.
    if submission_token:
        existing = get_invoice_by_token(submission_token, db_path=resolved)
        if existing is not None:
            return existing, False

    vendor_clean = clean_text(invoice.vendor_name)
    number_clean = clean_text(invoice.invoice_number)
    norm_vendor = normalize_identifier(vendor_clean)
    norm_number = normalize_identifier(number_clean)

    # Mandatory duplicate recheck immediately before saving an approved record.
    if review_status == "APPROVED_BY_CLERK":
        matches = find_potential_duplicates(
            vendor_name=vendor_clean,
            invoice_number=number_clean,
            file_hash=file_hash,
            db_path=resolved,
        )
        if matches:
            raise DuplicateSaveError(
                "Possible duplicate invoice detected. An invoice with this vendor "
                "and invoice number (or identical file) already exists. Human verification is required.",
                matches=matches,
            )

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    line_items_json = json.dumps([item.model_dump() for item in invoice.line_items])
    validation_warnings_json = json.dumps(validation_warnings)
    extraction_warnings_json = json.dumps(invoice.extraction_warnings)

    with _connect(resolved) as conn:
        try:
            cursor = conn.execute(
                """
                INSERT INTO invoices (
                    submission_token,
                    vendor_name,
                    normalized_vendor_name,
                    invoice_number,
                    normalized_invoice_number,
                    invoice_date,
                    due_date,
                    currency,
                    line_items_json,
                    subtotal,
                    tax,
                    discount,
                    other_charges,
                    total,
                    review_status,
                    clerk_confirmed,
                    validation_warnings_json,
                    extraction_warnings_json,
                    file_name,
                    file_hash,
                    data_source,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    submission_token,
                    vendor_clean,
                    norm_vendor,
                    number_clean,
                    norm_number,
                    clean_text(invoice.invoice_date),
                    clean_text(invoice.due_date),
                    normalize_currency(invoice.currency),
                    line_items_json,
                    clean_text(invoice.subtotal),
                    clean_text(invoice.tax),
                    clean_text(invoice.discount),
                    clean_text(invoice.other_charges),
                    clean_text(invoice.total),
                    review_status,
                    1 if clerk_confirmed else 0,
                    validation_warnings_json,
                    extraction_warnings_json,
                    clean_text(file_name),
                    clean_text(file_hash),
                    data_source,
                    now_iso,
                    now_iso,
                ),
            )
            record_id = cursor.lastrowid
        except sqlite3.IntegrityError:
            # Concurrent/repeated insert with the same submission_token.
            if submission_token:
                row = conn.execute(
                    "SELECT * FROM invoices WHERE submission_token = ?",
                    (submission_token,),
                ).fetchone()
                if row is not None:
                    return _row_to_record(row), False
            raise

        row = conn.execute("SELECT * FROM invoices WHERE id = ?", (record_id,)).fetchone()
    return _row_to_record(row), True


def list_invoices(
    search_query: Optional[str] = None,
    db_path: Optional[str | Path] = None,
) -> list[SavedInvoiceRecord]:
    """List saved invoices ordered newest first, optionally filtered by vendor or invoice number."""
    resolved = init_db(db_path)
    cleaned_query = normalize_identifier(search_query)

    with _connect(resolved) as conn:
        if cleaned_query:
            pattern = f"%{cleaned_query}%"
            rows = conn.execute(
                """
                SELECT * FROM invoices
                WHERE normalized_vendor_name LIKE ?
                   OR normalized_invoice_number LIKE ?
                ORDER BY id DESC
                """,
                (pattern, pattern),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM invoices ORDER BY id DESC").fetchall()

    return [_row_to_record(row) for row in rows]

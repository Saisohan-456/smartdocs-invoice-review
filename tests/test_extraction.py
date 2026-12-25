"""Unit tests for extraction.py error handling and response parsing (mocked SDK)."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from extraction import extract_invoice_with_gemini, get_gemini_api_key
from models import InvoiceExtractionSchema, LineItemSchema


def test_get_gemini_api_key_ignores_placeholder(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "your_api_key_here")
    assert get_gemini_api_key() is None
    monkeypatch.setenv("GEMINI_API_KEY", "your_real_key_here")
    assert get_gemini_api_key() is None
    monkeypatch.setenv("GEMINI_API_KEY", "   ")
    assert get_gemini_api_key() is None
    monkeypatch.setenv("GEMINI_API_KEY", '"fake-test-key"')
    assert get_gemini_api_key() == "fake-test-key"
    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-key")
    assert get_gemini_api_key() == "fake-test-key"


def test_missing_api_key_returns_clear_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    sample = open("sample_invoices/01_valid_harborview_parks.pdf", "rb").read()
    with patch("extraction.load_dotenv"):
        result = extract_invoice_with_gemini("invoice.pdf", sample, api_key=None)
    assert result.success is False
    assert result.invoice_data is None
    assert "GEMINI_API_KEY" in (result.error_message or "")


def test_unsupported_and_empty_files_fail_before_api_call():
    res_ext = extract_invoice_with_gemini("notes.txt", b"hello", api_key="dummy-key")
    assert res_ext.success is False
    assert "Unsupported file type" in (res_ext.error_message or "")

    res_empty = extract_invoice_with_gemini("empty.pdf", b"", api_key="dummy-key")
    assert res_empty.success is False
    assert "empty" in (res_empty.error_message or "").lower()


def test_service_unavailable_503_returns_friendly_message():
    sample = open("sample_invoices/01_valid_harborview_parks.pdf", "rb").read()
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = RuntimeError("503 UNAVAILABLE high demand")

    with patch("extraction.genai.Client", return_value=mock_client):
        result = extract_invoice_with_gemini("invoice.pdf", sample, api_key="dummy-key")

    assert result.success is False
    assert result.invoice_data is None
    assert "high demand" in (result.error_message or "").lower()


def test_rate_limit_error_returns_friendly_message():
    sample = open("sample_invoices/01_valid_harborview_parks.pdf", "rb").read()
    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")

    with patch("extraction.genai.Client", return_value=mock_client):
        result = extract_invoice_with_gemini("invoice.pdf", sample, api_key="dummy-key")

    assert result.success is False
    assert result.invoice_data is None
    assert "rate limit" in (result.error_message or "").lower()


def test_invalid_json_response_does_not_fabricate_data():
    sample = open("sample_invoices/01_valid_harborview_parks.pdf", "rb").read()
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(
        parsed=None,
        text="Sorry, I cannot output JSON here.",
    )

    with patch("extraction.genai.Client", return_value=mock_client):
        result = extract_invoice_with_gemini("invoice.pdf", sample, api_key="dummy-key")

    assert result.success is False
    assert result.invoice_data is None
    assert "required invoice schema" in (result.error_message or "").lower()


def test_valid_parsed_response_is_post_processed():
    sample = open("sample_invoices/01_valid_harborview_parks.pdf", "rb").read()
    parsed = InvoiceExtractionSchema(
        vendor_name="  Harborview Parks Ltd.  ",
        invoice_number="  INV-00412  ",
        invoice_date="2026-11-10",
        due_date="2026-12-10",
        currency="$",
        line_items=[
            LineItemSchema(description="Park maintenance", quantity="1", unit_price="100.00", line_total="100.00")
        ],
        subtotal="100.00",
        tax="8.00",
        discount=None,
        other_charges=None,
        total="108.00",
        extraction_warnings=["  "],
        missing_fields=[],
    )
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = SimpleNamespace(parsed=parsed, text=None)

    with patch("extraction.genai.Client", return_value=mock_client):
        result = extract_invoice_with_gemini("invoice.pdf", sample, api_key="dummy-key")

    assert result.success is True
    assert result.invoice_data is not None
    assert result.invoice_data.vendor_name == "Harborview Parks Ltd."
    assert result.invoice_data.invoice_number == "INV-00412"
    assert result.invoice_data.currency == "USD"
    assert result.invoice_data.extraction_warnings == []

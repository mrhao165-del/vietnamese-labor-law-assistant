"""Offline unit tests for DocumentAnalysisService rollback, spans, and zero-PII logging."""

from __future__ import annotations

import io
import time
from pathlib import Path

import pymupdf
import pytest
import structlog
from docx import Document

from vietnamese_labor_law_assistant.document_analysis.models import (
    DocumentSecurityPolicy,
    DocumentType,
    ExtractionQuality,
    RawParseOutput,
    UploadRejectionCode,
)
from vietnamese_labor_law_assistant.document_analysis.security import (
    ALLOWED_MEDIA_TYPES,
    DocumentSecurityError,
    LocalSafeDocumentStorage,
)
from vietnamese_labor_law_assistant.document_analysis.service import DocumentAnalysisService


def _docx_bytes_from_paragraphs(paragraphs: list[str]) -> bytes:
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_service_ingests_docx_and_pdf_with_exact_spans_and_zero_raw_pii_in_logs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    storage = LocalSafeDocumentStorage(tmp_path / "uploads")
    service = DocumentAnalysisService(storage=storage)

    pii_cccd = "079200012345"
    pii_salary = "35.000.000 VNĐ"
    pii_address = "123 Đường Lê Lợi, Quận 1"
    raw_docx = _docx_bytes_from_paragraphs(
        [
            f"Người lao động có số CCCD {pii_cccd}, địa chỉ {pii_address}.",
            f"Mức lương tháng là {pii_salary}, ngày ký 2025-03-01.",
        ]
    )

    with structlog.testing.capture_logs() as captured:
        parsed_docx = service.ingest_and_parse(
            case_id="case-pii",
            filename="ho_so_nhan_su_079200012345.docx",
            content_type=ALLOWED_MEDIA_TYPES[DocumentType.DOCX],
            raw_bytes=raw_docx,
        )

    assert parsed_docx.extraction_quality is ExtractionQuality.OK
    assert parsed_docx.ocr_attempted is False
    assert len(parsed_docx.evidences) == 2
    assert storage.resolve_safe_path(parsed_docx.stored_filename).is_file()
    assert parsed_docx.retention_expires_at is not None

    captured_io = capsys.readouterr()
    log_blob = f"{repr(captured)}\n{captured_io.out}\n{captured_io.err}"
    assert pii_cccd not in log_blob
    assert pii_salary not in log_blob
    assert pii_address not in log_blob
    assert "document_analysis_completed" in log_blob

    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_htmlbox(
        pymupdf.Rect(50, 50, 500, 150),
        "<p>Hợp đồng xác định thời hạn 12 tháng.</p>",
    )
    pdf_bytes = bytes(pdf_doc.tobytes())
    pdf_doc.close()

    parsed_pdf = service.ingest_and_parse(
        case_id="case-pdf",
        filename="contract.pdf",
        content_type="application/pdf",
        raw_bytes=pdf_bytes,
    )
    assert parsed_pdf.extraction_quality is ExtractionQuality.OK
    assert len(parsed_pdf.evidences) == 1
    assert service.delete_stored_artifact(parsed_docx.stored_filename) is True
    assert service.delete_stored_artifact(parsed_pdf.stored_filename) is True
    assert list((tmp_path / "uploads").iterdir()) == []


def test_service_rolls_back_stored_file_when_parser_times_out_or_fails(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    storage = LocalSafeDocumentStorage(uploads)

    class _SlowDocxParser:
        def parse(self, file_path: Path, *, deadline: float | None = None) -> RawParseOutput:
            _ = (file_path, deadline)
            time.sleep(0.5)
            return RawParseOutput(extraction_quality=ExtractionQuality.UNSUPPORTED)

    service = DocumentAnalysisService(
        storage=storage,
        policy=DocumentSecurityPolicy(parse_timeout_seconds=0.05),
        docx_parser=_SlowDocxParser(),
    )
    raw_docx = _docx_bytes_from_paragraphs(["Nội dung hợp đồng."])
    with pytest.raises(DocumentSecurityError) as exc_info:
        service.ingest_and_parse(
            case_id="case-timeout",
            filename="slow.docx",
            content_type=None,
            raw_bytes=raw_docx,
        )
    assert exc_info.value.code is UploadRejectionCode.DOCUMENT_PARSE_TIMEOUT
    assert list(uploads.iterdir()) == []

    class _CrashPdfParser:
        def parse(
            self, file_path: Path, *, max_pages: int = 200, deadline: float | None = None
        ) -> RawParseOutput:
            _ = (file_path, max_pages, deadline)
            raise RuntimeError("unexpected C parser failure")

    crash_service = DocumentAnalysisService(storage=storage, pdf_parser=_CrashPdfParser())
    with pytest.raises(DocumentSecurityError) as crash_err:
        crash_service.ingest_and_parse(
            case_id="case-crash",
            filename="crash.pdf",
            content_type="application/pdf",
            raw_bytes=b"%PDF-1.4\n%%EOF\n",
        )
    assert crash_err.value.code is UploadRejectionCode.MALFORMED_DOCUMENT
    assert list(uploads.iterdir()) == []

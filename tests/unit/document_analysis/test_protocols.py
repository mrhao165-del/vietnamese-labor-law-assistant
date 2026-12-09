"""Offline protocol compatibility tests for document_analysis ports."""

from __future__ import annotations

from pathlib import Path

from vietnamese_labor_law_assistant.document_analysis.models import (
    DocumentSecurityPolicy,
    ExtractionQuality,
    RawParseOutput,
)
from vietnamese_labor_law_assistant.document_analysis.protocols import (
    DocumentStoragePort,
    DocxParserPort,
    PdfParserPort,
)
from vietnamese_labor_law_assistant.document_analysis.security import LocalSafeDocumentStorage


class _DummyDocxParser:
    def parse(self, file_path: Path, *, deadline: float | None = None) -> RawParseOutput:
        _ = (file_path, deadline)
        return RawParseOutput(extraction_quality=ExtractionQuality.UNSUPPORTED)


class _DummyPdfParser:
    def parse(
        self,
        file_path: Path,
        *,
        max_pages: int = 200,
        deadline: float | None = None,
    ) -> RawParseOutput:
        _ = (file_path, max_pages, deadline)
        return RawParseOutput(extraction_quality=ExtractionQuality.NEEDS_OCR)


def test_ports_bind_cleanly_to_concrete_adapters(tmp_path: Path) -> None:
    docx_port: DocxParserPort = _DummyDocxParser()
    pdf_port: PdfParserPort = _DummyPdfParser()
    storage_port: DocumentStoragePort = LocalSafeDocumentStorage(tmp_path)
    policy = DocumentSecurityPolicy()

    assert docx_port.parse(tmp_path / "x.docx").ocr_attempted is False
    assert pdf_port.parse(tmp_path / "x.pdf", max_pages=policy.max_pdf_pages).ocr_attempted is False
    saved = storage_port.save_bytes("pdf", b"%PDF-1.4\n%%EOF\n")
    assert storage_port.resolve_safe_path(saved.stored_filename).is_file()
    assert storage_port.delete_stored_filename(saved.stored_filename) is True

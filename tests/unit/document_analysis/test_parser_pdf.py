"""Offline unit tests for PyMuPdfParser verifying zero silent OCR and layout gates."""

from __future__ import annotations

import inspect
import time
from pathlib import Path
from typing import Any, cast

import pymupdf
import pytest

from vietnamese_labor_law_assistant.document_analysis import parser_pdf
from vietnamese_labor_law_assistant.document_analysis.models import (
    ExtractionMethod,
    ExtractionQuality,
    UploadRejectionCode,
)
from vietnamese_labor_law_assistant.document_analysis.parser_pdf import PyMuPdfParser
from vietnamese_labor_law_assistant.document_analysis.security import DocumentSecurityError


def _tiny_png_bytes() -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
    pixmap.clear_with(220)
    return bytes(pixmap.tobytes("png"))


def test_parser_pdf_contains_zero_implicit_ocr_calls() -> None:
    source = inspect.getsource(parser_pdf)
    lowered = source.casefold()
    assert "get_textpage_ocr" not in lowered
    assert "tesseract" not in lowered


def test_parse_text_pdf_extracts_vietnamese_blocks_and_bounding_boxes(tmp_path: Path) -> None:
    doc = pymupdf.open()
    page1 = doc.new_page()
    page1.insert_htmlbox(
        pymupdf.Rect(50, 50, 500, 120),
        "<p>Hợp đồng lao động xác định thời hạn 24 tháng.</p>",
    )
    page2 = doc.new_page()
    page2.insert_htmlbox(
        pymupdf.Rect(50, 50, 500, 120),
        "<p>Mức lương chính là 18.000.000 VNĐ/tháng.</p>",
    )
    pdf_path = tmp_path / "clean_contract.pdf"
    doc.save(str(pdf_path))
    doc.close()

    parsed = PyMuPdfParser().parse(pdf_path)
    assert parsed.extraction_quality is ExtractionQuality.OK
    assert parsed.page_count == 2
    assert parsed.scan_only_pages == ()
    assert parsed.ocr_attempted is False
    assert len(parsed.blocks) == 2
    assert parsed.blocks[0].extraction_method is ExtractionMethod.PYMUPDF_TEXT_LAYER
    assert parsed.blocks[0].page_number == 1
    assert parsed.blocks[0].block_index == 0
    assert parsed.blocks[0].bbox is not None
    assert "Hợp đồng lao động" in parsed.blocks[0].text
    assert parsed.blocks[1].page_number == 2


def test_parse_pdf_returns_needs_ocr_on_scanned_and_low_confidence_on_hybrid_or_multicolumn(
    tmp_path: Path,
) -> None:
    # 1. Pure scan-only image PDF -> NEEDS_OCR, 0 blocks, ocr_attempted=False
    scan_doc = pymupdf.open()
    scan_page = scan_doc.new_page()
    scan_page.insert_image(pymupdf.Rect(50, 50, 300, 300), stream=_tiny_png_bytes())
    scan_path = tmp_path / "scanned.pdf"
    scan_doc.save(str(scan_path))
    scan_doc.close()

    scan_out = PyMuPdfParser().parse(scan_path)
    assert scan_out.extraction_quality is ExtractionQuality.NEEDS_OCR
    assert scan_out.blocks == ()
    assert scan_out.scan_only_pages == (1,)
    assert scan_out.ocr_attempted is False
    assert scan_out.image_count >= 1

    # 2. Hybrid PDF (page 1 text, page 2 image scan) -> LOW_CONFIDENCE_LAYOUT
    hybrid = pymupdf.open()
    p1 = hybrid.new_page()
    p1.insert_htmlbox(pymupdf.Rect(50, 50, 500, 120), "<p>Trang 1 có text hợp đồng.</p>")
    p2 = hybrid.new_page()
    p2.insert_image(pymupdf.Rect(50, 50, 300, 300), stream=_tiny_png_bytes())
    hybrid_path = tmp_path / "hybrid.pdf"
    hybrid.save(str(hybrid_path))
    hybrid.close()

    hybrid_out = PyMuPdfParser().parse(hybrid_path)
    assert hybrid_out.extraction_quality is ExtractionQuality.LOW_CONFIDENCE_LAYOUT
    assert hybrid_out.scan_only_pages == (2,)
    assert hybrid_out.ocr_attempted is False

    # 3. Multi-column PDF -> LOW_CONFIDENCE_LAYOUT
    multi = pymupdf.open()
    mp = multi.new_page()
    mp.insert_htmlbox(pymupdf.Rect(40, 60, 220, 120), "<p>Cột trái dòng 1</p>")
    mp.insert_htmlbox(pymupdf.Rect(310, 60, 520, 120), "<p>Cột phải dòng 1</p>")
    mp.insert_htmlbox(pymupdf.Rect(40, 150, 220, 210), "<p>Cột trái dòng 2</p>")
    mp.insert_htmlbox(pymupdf.Rect(310, 150, 520, 210), "<p>Cột phải dòng 2</p>")
    multi_path = tmp_path / "multicolumn.pdf"
    multi.save(str(multi_path))
    multi.close()

    multi_out = PyMuPdfParser().parse(multi_path)
    assert multi_out.extraction_quality is ExtractionQuality.LOW_CONFIDENCE_LAYOUT
    assert multi_out.complex_layout is True

    # 4. Garbled (cid:) PDF -> GARBLED_TEXT
    garb = pymupdf.open()
    gp = garb.new_page()
    gp.insert_htmlbox(
        pymupdf.Rect(50, 50, 500, 120),
        "<p>(cid:12) (cid:45) (cid:77) (cid:99) ký ngày 2025-01-01</p>",
    )
    garb_path = tmp_path / "garbled.pdf"
    garb.save(str(garb_path))
    garb.close()

    garb_out = PyMuPdfParser().parse(garb_path)
    assert garb_out.extraction_quality is ExtractionQuality.GARBLED_TEXT


def test_parse_pdf_rejects_encrypted_malformed_page_limit_and_timeout(tmp_path: Path) -> None:
    enc_src = pymupdf.open()
    enc_src.new_page().insert_htmlbox(pymupdf.Rect(50, 50, 300, 100), "<p>Secret contract</p>")
    enc_path = tmp_path / "encrypted.pdf"
    enc_src.save(
        str(enc_path),
        encryption=int(cast(Any, pymupdf).PDF_ENCRYPT_AES_256),
        user_pw="user123",
        owner_pw="owner123",
    )
    enc_src.close()

    with pytest.raises(DocumentSecurityError) as enc_err:
        PyMuPdfParser().parse(enc_path)
    assert enc_err.value.code is UploadRejectionCode.ENCRYPTED_DOCUMENT

    bad_path = tmp_path / "corrupt.pdf"
    bad_path.write_bytes(b"%PDF-1.4\n%%corrupted-stream")
    with pytest.raises(DocumentSecurityError) as bad_err:
        PyMuPdfParser().parse(bad_path)
    assert bad_err.value.code is UploadRejectionCode.MALFORMED_DOCUMENT

    many = pymupdf.open()
    for idx in range(3):
        many.new_page().insert_htmlbox(pymupdf.Rect(50, 50, 300, 100), f"<p>Page {idx + 1}</p>")
    many_path = tmp_path / "many.pdf"
    many.save(str(many_path))
    many.close()

    with pytest.raises(DocumentSecurityError) as page_err:
        PyMuPdfParser().parse(many_path, max_pages=2)
    assert page_err.value.code is UploadRejectionCode.ARCHIVE_EXPANSION_LIMIT_EXCEEDED

    with pytest.raises(DocumentSecurityError) as to_err:
        PyMuPdfParser().parse(many_path, deadline=time.monotonic() - 1.0)
    assert to_err.value.code is UploadRejectionCode.DOCUMENT_PARSE_TIMEOUT

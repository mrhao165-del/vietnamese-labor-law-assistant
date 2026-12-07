"""Offline unit tests for PythonDocxParser."""

from __future__ import annotations

import io
import struct
import time
import zipfile
from pathlib import Path

import pytest
from docx import Document

from vietnamese_labor_law_assistant.document_analysis.models import (
    ExtractionMethod,
    ExtractionQuality,
    UploadRejectionCode,
)
from vietnamese_labor_law_assistant.document_analysis.parser_docx import PythonDocxParser
from vietnamese_labor_law_assistant.document_analysis.security import DocumentSecurityError


def _tiny_png_bytes() -> bytes:
    import zlib

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return (
        b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    )


def test_parse_docx_extracts_paragraphs_and_tables_in_order(tmp_path: Path) -> None:
    doc = Document()
    doc.add_paragraph("Hợp đồng lao động xác định thời hạn")
    doc.add_paragraph("   ")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Mức lương"
    table.cell(0, 1).text = "25.000.000 VNĐ"
    table.cell(1, 0).text = "Ngày ký"
    table.cell(1, 1).text = "2025-02-01"
    doc.add_paragraph("Điều khoản thử việc 60 ngày.")

    path = tmp_path / "clean.docx"
    doc.save(str(path))

    result = PythonDocxParser().parse(path)
    assert result.extraction_quality is ExtractionQuality.OK
    assert result.ocr_attempted is False
    assert [b.extraction_method for b in result.blocks] == [
        ExtractionMethod.PYTHON_DOCX_PARAGRAPH,
        ExtractionMethod.PYTHON_DOCX_TABLE,
        ExtractionMethod.PYTHON_DOCX_TABLE,
        ExtractionMethod.PYTHON_DOCX_TABLE,
        ExtractionMethod.PYTHON_DOCX_TABLE,
        ExtractionMethod.PYTHON_DOCX_PARAGRAPH,
    ]
    assert result.blocks[0].paragraph_index == 0
    assert result.blocks[1].table_index == 0
    assert (result.blocks[1].row_index, result.blocks[1].col_index) == (0, 0)
    assert result.blocks[-1].paragraph_index == 2


def test_parse_docx_dedups_merged_cells_and_flags_low_confidence_or_garbled_or_needs_ocr(
    tmp_path: Path,
) -> None:
    # Merged table -> deduplicated cell & LOW_CONFIDENCE_LAYOUT
    merged_doc = Document()
    tbl = merged_doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).merge(tbl.cell(0, 1))
    tbl.cell(0, 0).text = "Tiêu đề gộp"
    tbl.cell(1, 0).text = "Mục 1"
    tbl.cell(1, 1).text = "Giá trị 1"
    merged_path = tmp_path / "merged.docx"
    merged_doc.save(str(merged_path))

    merged_out = PythonDocxParser().parse(merged_path)
    assert merged_out.extraction_quality is ExtractionQuality.LOW_CONFIDENCE_LAYOUT
    assert merged_out.complex_layout is True
    assert sum(1 for b in merged_out.blocks if b.text == "Tiêu đề gộp") == 1

    # Garbled text DOCX
    garbled_doc = Document()
    garbled_doc.add_paragraph("Hợp đồng \ufffd\ufffd\ufffd bị lỗi encoding \ue001\ue002\ue003")
    garbled_path = tmp_path / "garbled.docx"
    garbled_doc.save(str(garbled_path))
    garbled_out = PythonDocxParser().parse(garbled_path)
    assert garbled_out.extraction_quality is ExtractionQuality.GARBLED_TEXT

    # Image-only DOCX -> NEEDS_OCR
    img_doc = Document()
    img_doc.add_picture(io.BytesIO(_tiny_png_bytes()))
    img_path = tmp_path / "scan_img.docx"
    img_doc.save(str(img_path))
    img_out = PythonDocxParser().parse(img_path)
    assert img_out.extraction_quality is ExtractionQuality.NEEDS_OCR
    assert img_out.image_count >= 1
    assert img_out.blocks == ()
    assert img_out.ocr_attempted is False

    # Empty DOCX (no text, no images) -> UNSUPPORTED
    empty_doc = Document()
    empty_path = tmp_path / "empty.docx"
    empty_doc.save(str(empty_path))
    empty_out = PythonDocxParser().parse(empty_path)
    assert empty_out.extraction_quality is ExtractionQuality.UNSUPPORTED


def test_parse_docx_handles_malformed_and_timeout_cleanly(tmp_path: Path) -> None:
    bad_zip = tmp_path / "corrupt.docx"
    bad_zip.write_bytes(b"not-a-zip-archive")
    with pytest.raises(DocumentSecurityError) as err1:
        PythonDocxParser().parse(bad_zip)
    assert err1.value.code is UploadRejectionCode.MALFORMED_DOCUMENT

    broken_xml = tmp_path / "broken_xml.docx"
    with zipfile.ZipFile(broken_xml, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document><unclosed")
    with pytest.raises(DocumentSecurityError) as err2:
        PythonDocxParser().parse(broken_xml)
    assert err2.value.code is UploadRejectionCode.MALFORMED_DOCUMENT

    valid_doc = Document()
    valid_doc.add_paragraph("Nội dung hợp lệ")
    ok_path = tmp_path / "ok.docx"
    valid_doc.save(str(ok_path))
    with pytest.raises(DocumentSecurityError) as err3:
        PythonDocxParser().parse(ok_path, deadline=time.monotonic() - 1.0)
    assert err3.value.code is UploadRejectionCode.DOCUMENT_PARSE_TIMEOUT

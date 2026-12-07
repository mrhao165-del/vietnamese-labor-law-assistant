"""Untrusted DOCX parser using python-docx without touching canonical ingestion/."""

from __future__ import annotations

import time
import zipfile
from pathlib import Path
from typing import Any

from docx import Document as open_docx_document
from docx.opc.exceptions import OpcError

from .models import (
    ExtractionMethod,
    ExtractionQuality,
    RawParsedBlock,
    RawParseOutput,
    UploadRejectionCode,
    assess_text_quality,
)
from .security import DocumentSecurityError

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W_P_TAG = f"{{{_W_NS}}}p"
_W_TBL_TAG = f"{{{_W_NS}}}tbl"
_W_GRID_SPAN_TAG = f"{{{_W_NS}}}gridSpan"
_W_VMERGE_TAG = f"{{{_W_NS}}}vMerge"


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise DocumentSecurityError(
            UploadRejectionCode.DOCUMENT_PARSE_TIMEOUT,
            "Quá thời gian xử lý tài liệu DOCX.",
        )


def _count_docx_media_images(file_path: Path) -> int:
    try:
        with zipfile.ZipFile(file_path, mode="r") as archive:
            return sum(
                1
                for info in archive.infolist()
                if info.filename.startswith("word/media/") and not info.is_dir()
            )
    except (zipfile.BadZipFile, OSError) as exc:
        raise DocumentSecurityError(
            UploadRejectionCode.MALFORMED_DOCUMENT,
            "Không thể đọc tệp DOCX do cấu trúc ZIP không hợp lệ.",
        ) from exc


def _table_has_complex_structure(table_elem: Any, max_cols: int, merged_seen: bool) -> bool:
    if merged_seen or max_cols >= 6:
        return True
    if len(table_elem.findall(f".//{_W_TBL_TAG}")) > 0:
        return True
    if table_elem.findall(f".//{_W_GRID_SPAN_TAG}") or table_elem.findall(f".//{_W_VMERGE_TAG}"):
        return True
    return False


class PythonDocxParser:
    """Extract paragraph and table provenance from untrusted DOCX files."""

    def parse(self, file_path: Path, *, deadline: float | None = None) -> RawParseOutput:
        _check_deadline(deadline)
        image_count = _count_docx_media_images(file_path)

        try:
            doc = open_docx_document(str(file_path))
        except (
            OpcError,
            AttributeError,
            ValueError,
            KeyError,
            OSError,
            UnicodeDecodeError,
            zipfile.BadZipFile,
        ) as exc:
            raise DocumentSecurityError(
                UploadRejectionCode.MALFORMED_DOCUMENT,
                "Không thể mở nội dung tài liệu DOCX.",
            ) from exc
        except Exception as exc:
            if type(exc).__module__.startswith("lxml"):
                raise DocumentSecurityError(
                    UploadRejectionCode.MALFORMED_DOCUMENT,
                    "XML bên trong tài liệu DOCX không hợp lệ.",
                ) from exc
            raise

        para_by_elem: dict[Any, tuple[int, str]] = {
            para._element: (idx, para.text) for idx, para in enumerate(doc.paragraphs)
        }
        table_by_elem: dict[Any, tuple[int, Any]] = {
            tbl._element: (idx, tbl) for idx, tbl in enumerate(doc.tables)
        }

        blocks: list[RawParsedBlock] = []
        complex_layout = False

        for child in doc.element.body:
            _check_deadline(deadline)
            tag = getattr(child, "tag", "")
            if tag == _W_P_TAG:
                para_entry = para_by_elem.get(child)
                if para_entry is None:
                    continue
                para_idx, raw_text = para_entry
                stripped = raw_text.strip()
                if stripped:
                    blocks.append(
                        RawParsedBlock(
                            text=stripped,
                            extraction_method=ExtractionMethod.PYTHON_DOCX_PARAGRAPH,
                            paragraph_index=para_idx,
                        )
                    )
            elif tag == _W_TBL_TAG:
                table_entry = table_by_elem.get(child)
                if table_entry is None:
                    continue
                table_idx, table = table_entry
                seen_tcs: set[Any] = set()
                merged_seen = False
                max_cols = 0
                for row_idx, row in enumerate(table.rows):
                    _check_deadline(deadline)
                    max_cols = max(max_cols, len(row.cells))
                    for col_idx, cell in enumerate(row.cells):
                        tc = cell._tc
                        if tc in seen_tcs:
                            merged_seen = True
                            continue
                        seen_tcs.add(tc)
                        cell_text = " ".join(
                            part.strip() for part in cell.text.splitlines() if part.strip()
                        )
                        if cell_text:
                            blocks.append(
                                RawParsedBlock(
                                    text=cell_text,
                                    extraction_method=ExtractionMethod.PYTHON_DOCX_TABLE,
                                    table_index=table_idx,
                                    row_index=row_idx,
                                    col_index=col_idx,
                                )
                            )
                if _table_has_complex_structure(child, max_cols, merged_seen):
                    complex_layout = True

        warnings: list[str] = []
        if not blocks:
            if image_count > 0:
                warnings.append(
                    "DOCX chỉ chứa hình ảnh nhúng, không có văn bản text layer; không OCR ngầm."
                )
                return RawParseOutput(
                    blocks=(),
                    extraction_quality=ExtractionQuality.NEEDS_OCR,
                    image_count=image_count,
                    complex_layout=False,
                    ocr_attempted=False,
                    warnings_vi=tuple(warnings),
                )
            warnings.append("Tài liệu DOCX không chứa đoạn văn bản hoặc bảng có nội dung.")
            return RawParseOutput(
                blocks=(),
                extraction_quality=ExtractionQuality.UNSUPPORTED,
                image_count=0,
                complex_layout=False,
                ocr_attempted=False,
                warnings_vi=tuple(warnings),
            )

        joined_text = "\n".join(block.text for block in blocks)
        is_garbled, garbled_reasons = assess_text_quality(joined_text)
        if is_garbled:
            warnings.append(f"Phát hiện lỗi mã hóa hoặc ký tự rác ({', '.join(garbled_reasons)}).")
            return RawParseOutput(
                blocks=tuple(blocks),
                extraction_quality=ExtractionQuality.GARBLED_TEXT,
                image_count=image_count,
                complex_layout=complex_layout,
                ocr_attempted=False,
                warnings_vi=tuple(warnings),
            )

        if complex_layout:
            warnings.append(
                "Tài liệu DOCX có bảng nhiều cột, ô gộp hoặc bảng lồng nhau "
                "(LOW_CONFIDENCE_LAYOUT)."
            )
            return RawParseOutput(
                blocks=tuple(blocks),
                extraction_quality=ExtractionQuality.LOW_CONFIDENCE_LAYOUT,
                image_count=image_count,
                complex_layout=True,
                ocr_attempted=False,
                warnings_vi=tuple(warnings),
            )

        return RawParseOutput(
            blocks=tuple(blocks),
            extraction_quality=ExtractionQuality.OK,
            image_count=image_count,
            complex_layout=False,
            ocr_attempted=False,
            warnings_vi=(),
        )

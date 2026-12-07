"""Untrusted text-PDF parser using PyMuPDF strictly without implicit image recognition."""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any, cast

import pymupdf

from .models import (
    DocumentBoundingBox,
    ExtractionMethod,
    ExtractionQuality,
    RawParsedBlock,
    RawParseOutput,
    UploadRejectionCode,
    assess_text_quality,
)
from .security import DocumentSecurityError


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise DocumentSecurityError(
            UploadRejectionCode.DOCUMENT_PARSE_TIMEOUT,
            "Quá thời gian xử lý tài liệu PDF.",
        )


def _finite_bbox(x0: float, y0: float, x1: float, y1: float) -> DocumentBoundingBox | None:
    vals = (x0, y0, x1, y1)
    if not all(math.isfinite(v) for v in vals):
        return None
    return DocumentBoundingBox(
        x0=round(x0, 2),
        y0=round(y0, 2),
        x1=round(max(x0, x1), 2),
        y1=round(max(y0, y1), 2),
    )


def _is_multicolumn_page(boxes: list[DocumentBoundingBox]) -> bool:
    if len(boxes) < 4:
        return False
    side_by_side_pairs = 0
    for idx, left in enumerate(boxes):
        height_a = left.y1 - left.y0
        if height_a <= 0:
            continue
        for right in boxes[idx + 1 :]:
            height_b = right.y1 - right.y0
            if height_b <= 0:
                continue
            overlap_y = min(left.y1, right.y1) - max(left.y0, right.y0)
            if overlap_y <= 0.5 * min(height_a, height_b):
                continue
            gap_x = max(right.x0 - left.x1, left.x0 - right.x1)
            if gap_x > 20.0:
                side_by_side_pairs += 1
                if side_by_side_pairs >= 2:
                    return True
    return False


class PyMuPdfParser:
    """Extract PDF text layers and bounding boxes, refusing scanned PDFs cleanly."""

    def parse(
        self,
        file_path: Path,
        *,
        max_pages: int = 200,
        deadline: float | None = None,
    ) -> RawParseOutput:
        _check_deadline(deadline)
        doc: Any = None
        try:
            doc = pymupdf.open(str(file_path))
        except (pymupdf.FileDataError, RuntimeError, ValueError, OSError) as exc:
            raise DocumentSecurityError(
                UploadRejectionCode.MALFORMED_DOCUMENT,
                "Tệp PDF bị hỏng hoặc không đúng cấu trúc.",
            ) from exc

        try:
            if bool(getattr(doc, "needs_pass", False)):
                raise DocumentSecurityError(
                    UploadRejectionCode.ENCRYPTED_DOCUMENT,
                    "Tài liệu PDF được bảo vệ bằng mật khẩu.",
                )
            page_count = int(len(doc))
            if page_count <= 0:
                raise DocumentSecurityError(
                    UploadRejectionCode.MALFORMED_DOCUMENT,
                    "Tài liệu PDF không có trang nào.",
                )
            if page_count > max_pages:
                raise DocumentSecurityError(
                    UploadRejectionCode.ARCHIVE_EXPANSION_LIMIT_EXCEEDED,
                    "Số trang tài liệu PDF vượt quá giới hạn an toàn.",
                )

            blocks: list[RawParsedBlock] = []
            scan_only_pages: list[int] = []
            total_images = 0
            complex_layout = False

            for page_index in range(page_count):
                _check_deadline(deadline)
                page: Any = doc.load_page(page_index)
                page_number = page_index + 1

                raw_blocks = cast(list[tuple[Any, ...]], page.get_text("blocks"))
                sorted_blocks = sorted(
                    raw_blocks,
                    key=lambda item: (round(float(item[1]), 1), round(float(item[0]), 1)),
                )

                page_text_blocks: list[RawParsedBlock] = []
                page_boxes: list[DocumentBoundingBox] = []
                image_block_count = 0

                for item in sorted_blocks:
                    block_type = int(item[6])
                    if block_type == 1:
                        image_block_count += 1
                        continue
                    if block_type != 0:
                        continue
                    stripped = str(item[4]).strip()
                    if not stripped:
                        continue
                    bbox = _finite_bbox(
                        float(item[0]),
                        float(item[1]),
                        float(item[2]),
                        float(item[3]),
                    )
                    if bbox is not None:
                        page_boxes.append(bbox)
                    page_text_blocks.append(
                        RawParsedBlock(
                            text=stripped,
                            extraction_method=ExtractionMethod.PYMUPDF_TEXT_LAYER,
                            page_number=page_number,
                            block_index=len(page_text_blocks),
                            bbox=bbox,
                        )
                    )

                embedded_images = len(cast(list[Any], page.get_images(full=False)))
                total_images += max(embedded_images, image_block_count)

                if not page_text_blocks:
                    scan_only_pages.append(page_number)
                else:
                    blocks.extend(page_text_blocks)
                    line_boxes: list[DocumentBoundingBox] = []
                    page_dict = cast(dict[str, Any], page.get_text("dict"))
                    for dict_block in cast(list[dict[str, Any]], page_dict.get("blocks", ())):
                        if dict_block.get("type") != 0:
                            continue
                        for line in cast(list[dict[str, Any]], dict_block.get("lines", ())):
                            spans = cast(list[dict[str, Any]], line.get("spans", ()))
                            if not any(str(sp.get("text", "")).strip() for sp in spans):
                                continue
                            lb = line.get("bbox")
                            if isinstance(lb, (list, tuple)) and len(lb) == 4:
                                line_box = _finite_bbox(
                                    float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3])
                                )
                                if line_box is not None:
                                    line_boxes.append(line_box)
                    if _is_multicolumn_page(page_boxes) or _is_multicolumn_page(line_boxes):
                        complex_layout = True

            warnings: list[str] = []
            joined_text = "\n".join(block.text for block in blocks)
            non_ws_len = sum(1 for ch in joined_text if not ch.isspace())

            if not blocks or (non_ws_len < 10 and (scan_only_pages or total_images > 0)):
                warnings.append(
                    "PDF chỉ chứa ảnh scan hoặc không có text layer; hệ thống từ chối chuyển đổi "
                    "ngầm sang text và yêu cầu bản PDF có text layer."
                )
                return RawParseOutput(
                    blocks=(),
                    extraction_quality=ExtractionQuality.NEEDS_OCR,
                    page_count=page_count,
                    scan_only_pages=tuple(scan_only_pages),
                    image_count=total_images,
                    complex_layout=False,
                    ocr_attempted=False,
                    warnings_vi=tuple(warnings),
                )

            is_garbled, garbled_reasons = assess_text_quality(joined_text)
            if is_garbled:
                warnings.append(f"Văn bản PDF bị lỗi font/mã hóa ({', '.join(garbled_reasons)}).")
                return RawParseOutput(
                    blocks=tuple(blocks),
                    extraction_quality=ExtractionQuality.GARBLED_TEXT,
                    page_count=page_count,
                    scan_only_pages=tuple(scan_only_pages),
                    image_count=total_images,
                    complex_layout=complex_layout,
                    ocr_attempted=False,
                    warnings_vi=tuple(warnings),
                )

            if complex_layout or scan_only_pages:
                if complex_layout:
                    warnings.append("PDF có bố cục nhiều cột song song (LOW_CONFIDENCE_LAYOUT).")
                if scan_only_pages:
                    pages_label = ", ".join(str(p) for p in scan_only_pages)
                    warnings.append(
                        f"Các trang {pages_label} không có text layer (ảnh scan); "
                        "không tự động xử lý ảnh."
                    )
                return RawParseOutput(
                    blocks=tuple(blocks),
                    extraction_quality=ExtractionQuality.LOW_CONFIDENCE_LAYOUT,
                    page_count=page_count,
                    scan_only_pages=tuple(scan_only_pages),
                    image_count=total_images,
                    complex_layout=True,
                    ocr_attempted=False,
                    warnings_vi=tuple(warnings),
                )

            return RawParseOutput(
                blocks=tuple(blocks),
                extraction_quality=ExtractionQuality.OK,
                page_count=page_count,
                scan_only_pages=(),
                image_count=total_images,
                complex_layout=False,
                ocr_attempted=False,
                warnings_vi=(),
            )
        finally:
            if doc is not None:
                doc.close()

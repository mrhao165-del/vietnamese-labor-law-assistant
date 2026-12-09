"""Strict Pydantic contracts and quality policy for Week-11 document analysis."""

from __future__ import annotations

import math
import re
import unicodedata
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vietnamese_labor_law_assistant.common.settings import Settings

_CID_GLYPH_RE = re.compile(r"\(cid:\d+\)", re.IGNORECASE)
_COMMON_SAFE_SYMBOLS: frozenset[str] = frozenset("%₫$€.,:;/-()[]\"'–—•+*=@&#~?!|\\_°")


class _StrictDocumentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be blank")
    return value


class ExtractionQuality(StrEnum):
    """Extraction reliability levels governing fact eligibility and warnings."""

    OK = "OK"
    LOW_CONFIDENCE_LAYOUT = "LOW_CONFIDENCE_LAYOUT"
    GARBLED_TEXT = "GARBLED_TEXT"
    NEEDS_OCR = "NEEDS_OCR"
    UNSUPPORTED = "UNSUPPORTED"


class DocumentType(StrEnum):
    """Allowlisted uploaded document formats."""

    DOCX = "DOCX"
    PDF = "PDF"


class ExtractionMethod(StrEnum):
    """Concrete parser mechanism used to extract an evidence block."""

    PYTHON_DOCX_PARAGRAPH = "PYTHON_DOCX_PARAGRAPH"
    PYTHON_DOCX_TABLE = "PYTHON_DOCX_TABLE"
    PYMUPDF_TEXT_LAYER = "PYMUPDF_TEXT_LAYER"


class UploadRejectionCode(StrEnum):
    """Stable error codes returned when upload security or parsing fails closed."""

    UNSUPPORTED_FILE_TYPE = "UNSUPPORTED_FILE_TYPE"
    FILE_SIGNATURE_MISMATCH = "FILE_SIGNATURE_MISMATCH"
    INVALID_STORAGE_PATH = "INVALID_STORAGE_PATH"
    PATH_TRAVERSAL_REJECTED = "PATH_TRAVERSAL_REJECTED"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    ARCHIVE_EXPANSION_LIMIT_EXCEEDED = "ARCHIVE_EXPANSION_LIMIT_EXCEEDED"
    DOCUMENT_PARSE_TIMEOUT = "DOCUMENT_PARSE_TIMEOUT"
    MALFORMED_DOCUMENT = "MALFORMED_DOCUMENT"
    ENCRYPTED_DOCUMENT = "ENCRYPTED_DOCUMENT"
    EMPTY_DOCUMENT = "EMPTY_DOCUMENT"
    PUBLIC_UPLOAD_DISABLED = "PUBLIC_UPLOAD_DISABLED"


class DocumentBoundingBox(_StrictDocumentModel):
    """Page bounding box in PDF points for one extracted text block."""

    x0: float
    y0: float
    x1: float
    y1: float

    @model_validator(mode="after")
    def validate_ordered_finite_coordinates(self) -> DocumentBoundingBox:
        for name in ("x0", "y0", "x1", "y1"):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(f"bounding box {name} must be finite")
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError("bounding box coordinates must satisfy x1 >= x0 and y1 >= y0")
        return self


class DocumentSourceSpan(_StrictDocumentModel):
    """Exact code-point span bounding one verbatim extract inside parsed full_text."""

    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=20000)

    @field_validator("text")
    @classmethod
    def require_non_blank_text(cls, value: str) -> str:
        return _require_non_blank(value, "source span text")

    @model_validator(mode="after")
    def validate_offsets_bound_text(self) -> DocumentSourceSpan:
        if self.end_offset - self.start_offset != len(self.text):
            raise ValueError("source_span offsets must match exact Unicode length of text")
        return self


class DocumentEvidence(_StrictDocumentModel):
    """Location-grounded extract from an untrusted user document."""

    evidence_id: str = Field(pattern=r"^DE-[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    document_id: str = Field(min_length=1, max_length=120)
    document_type: DocumentType
    page_number: int | None = Field(default=None, ge=1)
    paragraph_index: int | None = Field(default=None, ge=0)
    table_index: int | None = Field(default=None, ge=0)
    row_index: int | None = Field(default=None, ge=0)
    col_index: int | None = Field(default=None, ge=0)
    block_index: int | None = Field(default=None, ge=0)
    bbox: DocumentBoundingBox | None = None
    text: str = Field(min_length=1, max_length=20000)
    source_span: DocumentSourceSpan
    extraction_method: ExtractionMethod
    extraction_quality: ExtractionQuality
    prompt_injection_signals: tuple[str, ...] = ()

    @field_validator("document_id", "text")
    @classmethod
    def require_non_blank_fields(cls, value: str) -> str:
        return _require_non_blank(value, "evidence field")

    @model_validator(mode="after")
    def validate_method_coordinates_and_span(self) -> DocumentEvidence:
        if self.source_span.text != self.text:
            raise ValueError("DocumentEvidence.source_span.text must match text literally")
        if self.extraction_method is ExtractionMethod.PYTHON_DOCX_PARAGRAPH:
            if self.paragraph_index is None:
                raise ValueError("PYTHON_DOCX_PARAGRAPH requires paragraph_index")
        elif self.extraction_method is ExtractionMethod.PYTHON_DOCX_TABLE:
            if self.table_index is None or self.row_index is None or self.col_index is None:
                raise ValueError("PYTHON_DOCX_TABLE requires table_index, row_index, and col_index")
        elif self.extraction_method is ExtractionMethod.PYMUPDF_TEXT_LAYER:
            if self.page_number is None or self.block_index is None:
                raise ValueError("PYMUPDF_TEXT_LAYER requires page_number and block_index")
        return self


class DocumentFactPolicy(_StrictDocumentModel):
    """Policy governing whether and how extracted text may feed downstream CaseFacts."""

    extraction_quality: ExtractionQuality
    fact_extraction_allowed: bool
    reference_only: bool
    rule_critical_eligible: bool
    requires_user_confirmation: bool
    default_verification_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    warning_vi: str | None = None


def evaluate_fact_extraction_policy(quality: ExtractionQuality) -> DocumentFactPolicy:
    """Enforce fail-closed Week-11 fact promotion rules per ExtractionQuality."""
    if quality is ExtractionQuality.OK:
        return DocumentFactPolicy(
            extraction_quality=quality,
            fact_extraction_allowed=True,
            reference_only=False,
            rule_critical_eligible=True,
            requires_user_confirmation=False,
            warning_vi=None,
        )
    if quality is ExtractionQuality.LOW_CONFIDENCE_LAYOUT:
        return DocumentFactPolicy(
            extraction_quality=quality,
            fact_extraction_allowed=True,
            reference_only=True,
            rule_critical_eligible=False,
            requires_user_confirmation=True,
            warning_vi=(
                "Tài liệu có bố cục bảng/nhiều cột phức tạp hoặc trang scan xen kẽ "
                "(LOW_CONFIDENCE_LAYOUT); chỉ dùng tham khảo và không tự động nâng thành "
                "dữ kiện pháp lý trọng yếu khi chưa có xác nhận của người dùng."
            ),
        )
    if quality is ExtractionQuality.GARBLED_TEXT:
        return DocumentFactPolicy(
            extraction_quality=quality,
            fact_extraction_allowed=False,
            reference_only=False,
            rule_critical_eligible=False,
            requires_user_confirmation=True,
            warning_vi=(
                "Văn bản trích xuất bị lỗi mã hóa font hoặc chứa nhiều ký tự rác "
                "(GARBLED_TEXT); hệ thống chặn tự động trích xuất dữ kiện."
            ),
        )
    if quality is ExtractionQuality.NEEDS_OCR:
        return DocumentFactPolicy(
            extraction_quality=quality,
            fact_extraction_allowed=False,
            reference_only=False,
            rule_critical_eligible=False,
            requires_user_confirmation=True,
            warning_vi=(
                "Tài liệu PDF/DOCX không có lớp văn bản (chỉ chứa ảnh scan). Hệ thống không "
                "tự động OCR ngầm; vui lòng cung cấp bản có text layer hoặc nhập thông tin."
            ),
        )
    return DocumentFactPolicy(
        extraction_quality=quality,
        fact_extraction_allowed=False,
        reference_only=False,
        rule_critical_eligible=False,
        requires_user_confirmation=True,
        warning_vi="Định dạng hoặc cấu trúc tài liệu không được hỗ trợ để trích xuất dữ kiện.",
    )


class RawParsedBlock(_StrictDocumentModel):
    """Parser-level extracted text segment prior to full_text offset indexing."""

    text: str = Field(min_length=1, max_length=20000)
    extraction_method: ExtractionMethod
    page_number: int | None = Field(default=None, ge=1)
    paragraph_index: int | None = Field(default=None, ge=0)
    table_index: int | None = Field(default=None, ge=0)
    row_index: int | None = Field(default=None, ge=0)
    col_index: int | None = Field(default=None, ge=0)
    block_index: int | None = Field(default=None, ge=0)
    bbox: DocumentBoundingBox | None = None

    @field_validator("text")
    @classmethod
    def require_non_blank_text(cls, value: str) -> str:
        return _require_non_blank(value, "raw parsed block text")


class RawParseOutput(_StrictDocumentModel):
    """Format parser return contract enforcing ocr_attempted=False."""

    blocks: tuple[RawParsedBlock, ...] = ()
    extraction_quality: ExtractionQuality
    page_count: int | None = Field(default=None, ge=0)
    scan_only_pages: tuple[int, ...] = ()
    image_count: int = Field(default=0, ge=0)
    complex_layout: bool = False
    ocr_attempted: Literal[False] = False
    warnings_vi: tuple[str, ...] = ()


class DocumentSecurityPolicy(_StrictDocumentModel):
    """Size, expansion, timeout, and retention thresholds for untrusted uploads."""

    max_compressed_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    max_expanded_bytes: int = Field(default=50 * 1024 * 1024, ge=1024, le=200 * 1024 * 1024)
    max_archive_entries: int = Field(default=1000, ge=1, le=10000)
    max_compression_ratio: float = Field(default=100.0, ge=1.0, le=500.0)
    max_pdf_pages: int = Field(default=200, ge=1, le=2000)
    parse_timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    retention_hours: int | None = Field(default=168, ge=1, le=8760)

    @model_validator(mode="after")
    def validate_bounds(self) -> DocumentSecurityPolicy:
        if self.max_expanded_bytes < self.max_compressed_bytes:
            raise ValueError("max_expanded_bytes must be >= max_compressed_bytes")
        return self

    @classmethod
    def from_settings(cls, settings: Settings) -> DocumentSecurityPolicy:
        """Build policy directly from runtime application settings."""
        return cls(
            max_compressed_bytes=settings.document_max_compressed_bytes,
            max_expanded_bytes=settings.document_max_expanded_bytes,
            max_archive_entries=settings.document_max_archive_entries,
            max_compression_ratio=settings.document_max_compression_ratio,
            max_pdf_pages=settings.document_max_pdf_pages,
            parse_timeout_seconds=settings.document_parse_timeout_seconds,
            retention_hours=settings.document_retention_hours,
        )


class ValidatedUpload(_StrictDocumentModel):
    """Pre-storage security inspection outcome for one uploaded file."""

    document_type: DocumentType
    extension: Literal["docx", "pdf"]
    display_name_sanitized: str = Field(min_length=1, max_length=255)
    media_type: str = Field(min_length=1, max_length=120)
    compressed_size_bytes: int = Field(ge=1)
    expanded_size_bytes: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class StoredDocumentArtifact(_StrictDocumentModel):
    """UUID-keyed on-disk file persisted inside LocalSafeDocumentStorage."""

    stored_filename: str = Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(docx|pdf)$"
    )
    resolved_path: str = Field(min_length=1)


class ParsedUserDocument(_StrictDocumentModel):
    """Complete immutable output of untrusted document ingestion and parsing."""

    document_id: str = Field(min_length=1, max_length=80)
    case_id: str = Field(min_length=1, max_length=80)
    owner_id: str | None = Field(default=None, min_length=1, max_length=120)
    stored_filename: str = Field(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(docx|pdf)$"
    )
    display_name_sanitized: str = Field(min_length=1, max_length=255)
    document_type: DocumentType
    media_type: str = Field(min_length=1, max_length=120)
    compressed_size_bytes: int = Field(ge=1)
    expanded_size_bytes: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    extraction_quality: ExtractionQuality
    fact_policy: DocumentFactPolicy
    page_count: int | None = Field(default=None, ge=0)
    scan_only_pages: tuple[int, ...] = ()
    ocr_attempted: Literal[False] = False
    full_text: str = ""
    evidences: tuple[DocumentEvidence, ...] = ()
    prompt_injection_signals: tuple[str, ...] = ()
    warnings_vi: tuple[str, ...] = ()
    retention_expires_at: str | None = Field(default=None, max_length=64)
    created_at: str = Field(min_length=1, max_length=64)
    parse_latency_ms: float = Field(ge=0.0)

    @model_validator(mode="after")
    def validate_spans_match_full_text(self) -> ParsedUserDocument:
        for ev in self.evidences:
            if ev.document_id != self.document_id:
                raise ValueError(
                    "every evidence item must belong to ParsedUserDocument.document_id"
                )
            if ev.source_span.end_offset > len(self.full_text):
                raise ValueError(f"evidence {ev.evidence_id} offset exceeds full_text length")
            sliced = self.full_text[ev.source_span.start_offset : ev.source_span.end_offset]
            if sliced != ev.source_span.text or sliced != ev.text:
                raise ValueError(
                    f"evidence {ev.evidence_id} source_span slice does not match text verbatim"
                )
        return self


def assess_text_quality(text: str) -> tuple[bool, tuple[str, ...]]:
    """Detect replacement glyphs, CID tokens, PUA code points, and garbled encoding."""
    if not text.strip():
        return False, ()
    reasons: list[str] = []
    non_ws = [ch for ch in text if not ch.isspace()]
    total_non_ws = len(non_ws)
    if total_non_ws == 0:
        return False, ()

    replacement_count = text.count("\ufffd")
    if replacement_count >= 2 or (replacement_count / total_non_ws) >= 0.02:
        reasons.append("REPLACEMENT_CHAR")

    cid_matches = _CID_GLYPH_RE.findall(text)
    token_count = max(1, len(text.split()))
    if len(cid_matches) >= 2 or (len(cid_matches) / token_count) >= 0.05:
        reasons.append("CID_GLYPH_TOKEN")

    pua_count = sum(1 for ch in non_ws if 0xE000 <= ord(ch) <= 0xF8FF)
    if pua_count >= 3 or (pua_count / total_non_ws) >= 0.02:
        reasons.append("PRIVATE_USE_CHAR")

    control_count = sum(
        1
        for ch in text
        if (ord(ch) < 0x20 and ch not in ("\t", "\n", "\r")) or (0x7F <= ord(ch) <= 0x9F)
    )
    if control_count >= 2 or (control_count / total_non_ws) >= 0.01:
        reasons.append("CONTROL_CHAR")

    valid_count = 0
    for ch in non_ws:
        cat = unicodedata.category(ch)
        # Count Unicode combining marks (Mn) so NFD Vietnamese diacritics stay valid.
        if cat.startswith(("L", "N")) or cat == "Mn" or ch in _COMMON_SAFE_SYMBOLS:
            valid_count += 1
    if total_non_ws >= 20 and (valid_count / total_non_ws) < 0.55:
        reasons.append("LOW_ALPHANUMERIC_RATIO")

    return bool(reasons), tuple(sorted(set(reasons)))

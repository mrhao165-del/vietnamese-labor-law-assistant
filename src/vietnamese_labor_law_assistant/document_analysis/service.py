"""Service facade orchestrating validate -> store -> timed parse -> quality & audit log."""

from __future__ import annotations

import hashlib
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import structlog

from .contract_extractor import ContractExtractionResult, extract_contract_clauses
from .models import (
    DocumentEvidence,
    DocumentSecurityPolicy,
    DocumentSourceSpan,
    DocumentType,
    ExtractionMethod,
    ExtractionQuality,
    ParsedUserDocument,
    RawParsedBlock,
    UploadRejectionCode,
    evaluate_fact_extraction_policy,
)
from .parser_docx import PythonDocxParser
from .parser_pdf import PyMuPdfParser
from .protocols import DocumentStoragePort, DocxParserPort, PdfParserPort
from .security import (
    DocumentSecurityError,
    detect_prompt_injection_signals,
    run_with_timeout,
    validate_upload_bytes,
)

_logger = structlog.get_logger(__name__)


def _mint_base_evidence_id(block: RawParsedBlock) -> str:
    if block.extraction_method is ExtractionMethod.PYTHON_DOCX_PARAGRAPH:
        return f"DE-P{block.paragraph_index:04d}"
    if block.extraction_method is ExtractionMethod.PYTHON_DOCX_TABLE:
        return f"DE-T{block.table_index:03d}-R{block.row_index:03d}-C{block.col_index:03d}"
    return f"DE-PG{block.page_number:03d}-B{block.block_index:03d}"


def _build_evidences(
    *,
    document_id: str,
    document_type: DocumentType,
    extraction_quality: ExtractionQuality,
    raw_blocks: tuple[RawParsedBlock, ...],
) -> tuple[str, tuple[DocumentEvidence, ...], tuple[str, ...]]:
    if not raw_blocks:
        return "", (), ()
    full_text = "\n".join(block.text for block in raw_blocks)
    cursor = 0
    used_ids: set[str] = set()
    evidences: list[DocumentEvidence] = []
    doc_signals: list[str] = []

    for block in raw_blocks:
        start = cursor
        end = start + len(block.text)
        cursor = end + 1

        base_id = _mint_base_evidence_id(block)
        candidate_id = base_id
        suffix = 1
        while candidate_id in used_ids:
            suffix += 1
            candidate_id = f"{base_id}-{suffix}"
        used_ids.add(candidate_id)

        signals = detect_prompt_injection_signals(block.text)
        doc_signals.extend(signals)

        evidences.append(
            DocumentEvidence(
                evidence_id=candidate_id,
                document_id=document_id,
                document_type=document_type,
                page_number=block.page_number,
                paragraph_index=block.paragraph_index,
                table_index=block.table_index,
                row_index=block.row_index,
                col_index=block.col_index,
                block_index=block.block_index,
                bbox=block.bbox,
                text=block.text,
                source_span=DocumentSourceSpan(start_offset=start, end_offset=end, text=block.text),
                extraction_method=block.extraction_method,
                extraction_quality=extraction_quality,
                prompt_injection_signals=signals,
            )
        )

    return full_text, tuple(evidences), tuple(sorted(set(doc_signals)))


class DocumentAnalysisService:
    """Secure facade isolating untrusted DOCX/PDF validation, parsing, and cleanup."""

    def __init__(
        self,
        storage: DocumentStoragePort,
        policy: DocumentSecurityPolicy | None = None,
        *,
        docx_parser: DocxParserPort | None = None,
        pdf_parser: PdfParserPort | None = None,
    ) -> None:
        self.storage = storage
        self.policy = policy or DocumentSecurityPolicy()
        self.docx_parser: DocxParserPort = docx_parser or PythonDocxParser()
        self.pdf_parser: PdfParserPort = pdf_parser or PyMuPdfParser()

    def ingest_and_parse(
        self,
        *,
        case_id: str,
        filename: str | None,
        content_type: str | None,
        raw_bytes: bytes,
        owner_id: str | None = None,
    ) -> ParsedUserDocument:
        """Validate upload security gates, persist via UUID, parse under timeout, and audit."""
        started = time.perf_counter()
        try:
            validated = validate_upload_bytes(
                filename=filename,
                content_type=content_type,
                raw_bytes=raw_bytes,
                policy=self.policy,
            )
        except DocumentSecurityError as exc:
            _logger.warning(
                "document_analysis_rejected",
                case_id=case_id,
                rejection_code=exc.code.value,
                compressed_size_bytes=len(raw_bytes),
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
            )
            raise

        stored = self.storage.save_bytes(validated.extension, raw_bytes)
        stored_path = Path(stored.resolved_path)

        try:
            deadline = time.monotonic() + self.policy.parse_timeout_seconds
            if validated.document_type is DocumentType.DOCX:
                raw_output = run_with_timeout(
                    lambda: self.docx_parser.parse(stored_path, deadline=deadline),
                    self.policy.parse_timeout_seconds,
                )
            else:
                raw_output = run_with_timeout(
                    lambda: self.pdf_parser.parse(
                        stored_path,
                        max_pages=self.policy.max_pdf_pages,
                        deadline=deadline,
                    ),
                    self.policy.parse_timeout_seconds,
                )
        except DocumentSecurityError as exc:
            self.storage.delete_stored_filename(stored.stored_filename)
            _logger.warning(
                "document_analysis_rejected",
                case_id=case_id,
                sha256_prefix=validated.sha256[:16],
                compressed_size_bytes=validated.compressed_size_bytes,
                rejection_code=exc.code.value,
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
            )
            raise
        except Exception as exc:
            self.storage.delete_stored_filename(stored.stored_filename)
            _logger.warning(
                "document_analysis_rejected",
                case_id=case_id,
                sha256_prefix=validated.sha256[:16],
                compressed_size_bytes=validated.compressed_size_bytes,
                rejection_code=UploadRejectionCode.MALFORMED_DOCUMENT.value,
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
            )
            raise DocumentSecurityError(
                UploadRejectionCode.MALFORMED_DOCUMENT,
                "Không thể phân tích nội dung tài liệu.",
            ) from exc

        document_id = f"doc_{uuid.uuid4().hex[:16]}"
        full_text, evidences, injection_signals = _build_evidences(
            document_id=document_id,
            document_type=validated.document_type,
            extraction_quality=raw_output.extraction_quality,
            raw_blocks=raw_output.blocks,
        )
        fact_policy = evaluate_fact_extraction_policy(raw_output.extraction_quality)
        warning_items = list(raw_output.warnings_vi)
        if fact_policy.warning_vi is not None:
            warning_items.append(fact_policy.warning_vi)
        deduped_warnings = tuple(dict.fromkeys(warning_items))

        now_dt = datetime.now(UTC)
        retention_expires_at = (
            (now_dt + timedelta(hours=self.policy.retention_hours)).isoformat()
            if self.policy.retention_hours is not None
            else None
        )
        latency_ms = round((time.perf_counter() - started) * 1000, 3)

        _logger.info(
            "document_analysis_completed",
            document_id=document_id,
            case_id=case_id,
            sha256_prefix=validated.sha256[:16],
            document_type=validated.document_type.value,
            compressed_size_bytes=validated.compressed_size_bytes,
            expanded_size_bytes=validated.expanded_size_bytes,
            extraction_quality=raw_output.extraction_quality.value,
            evidence_count=len(evidences),
            injection_signal_count=len(injection_signals),
            ocr_attempted=False,
            latency_ms=latency_ms,
        )

        return ParsedUserDocument(
            document_id=document_id,
            case_id=case_id,
            owner_id=owner_id,
            stored_filename=stored.stored_filename,
            display_name_sanitized=validated.display_name_sanitized,
            document_type=validated.document_type,
            media_type=validated.media_type,
            compressed_size_bytes=validated.compressed_size_bytes,
            expanded_size_bytes=validated.expanded_size_bytes,
            sha256=validated.sha256,
            extraction_quality=raw_output.extraction_quality,
            fact_policy=fact_policy,
            page_count=raw_output.page_count,
            scan_only_pages=raw_output.scan_only_pages,
            ocr_attempted=False,
            full_text=full_text,
            evidences=evidences,
            prompt_injection_signals=injection_signals,
            warnings_vi=deduped_warnings,
            retention_expires_at=retention_expires_at,
            created_at=now_dt.isoformat(),
            parse_latency_ms=latency_ms,
        )

    def delete_stored_artifact(self, stored_filename: str) -> bool:
        """Delete one persisted document file safely through LocalSafeDocumentStorage."""
        return self.storage.delete_stored_filename(stored_filename)

    def extract_contract_clauses(self, parsed: ParsedUserDocument) -> ContractExtractionResult:
        """Deterministically extract UNVERIFIED USER_DOCUMENT contract clauses."""
        return extract_contract_clauses(parsed)

    def reparse_stored_document(
        self,
        *,
        document_id: str,
        case_id: str,
        stored_filename: str,
        display_name_sanitized: str,
        media_type: str,
        compressed_size_bytes: int,
        expanded_size_bytes: int,
        sha256: str,
        created_at: str,
        retention_expires_at: str | None = None,
        owner_id: str | None = None,
    ) -> ParsedUserDocument:
        """Re-parse a persisted UUID upload inside safe storage retaining its document_id."""
        del compressed_size_bytes, expanded_size_bytes
        started = time.perf_counter()
        stored_path = self.storage.resolve_safe_path(stored_filename)
        if not stored_path.is_file():
            raise DocumentSecurityError(
                UploadRejectionCode.EMPTY_DOCUMENT,
                "Tệp tài liệu không còn tồn tại trong kho lưu trữ.",
            )
        raw_bytes = stored_path.read_bytes()
        actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha256 != sha256:
            raise DocumentSecurityError(
                UploadRejectionCode.FILE_SIGNATURE_MISMATCH,
                "Checksum tệp lưu trữ không khớp với hồ sơ tài liệu.",
            )
        validated = validate_upload_bytes(
            filename=display_name_sanitized,
            content_type=media_type,
            raw_bytes=raw_bytes,
            policy=self.policy,
        )
        deadline = time.monotonic() + self.policy.parse_timeout_seconds
        if validated.document_type is DocumentType.DOCX:
            raw_output = run_with_timeout(
                lambda: self.docx_parser.parse(stored_path, deadline=deadline),
                self.policy.parse_timeout_seconds,
            )
        else:
            raw_output = run_with_timeout(
                lambda: self.pdf_parser.parse(
                    stored_path,
                    max_pages=self.policy.max_pdf_pages,
                    deadline=deadline,
                ),
                self.policy.parse_timeout_seconds,
            )

        full_text, evidences, injection_signals = _build_evidences(
            document_id=document_id,
            document_type=validated.document_type,
            extraction_quality=raw_output.extraction_quality,
            raw_blocks=raw_output.blocks,
        )
        fact_policy = evaluate_fact_extraction_policy(raw_output.extraction_quality)
        warning_items = list(raw_output.warnings_vi)
        if fact_policy.warning_vi is not None:
            warning_items.append(fact_policy.warning_vi)
        deduped_warnings = tuple(dict.fromkeys(warning_items))
        latency_ms = round((time.perf_counter() - started) * 1000, 3)

        return ParsedUserDocument(
            document_id=document_id,
            case_id=case_id,
            owner_id=owner_id,
            stored_filename=stored_filename,
            display_name_sanitized=validated.display_name_sanitized,
            document_type=validated.document_type,
            media_type=validated.media_type,
            compressed_size_bytes=validated.compressed_size_bytes,
            expanded_size_bytes=validated.expanded_size_bytes,
            sha256=validated.sha256,
            extraction_quality=raw_output.extraction_quality,
            fact_policy=fact_policy,
            page_count=raw_output.page_count,
            scan_only_pages=raw_output.scan_only_pages,
            ocr_attempted=False,
            full_text=full_text,
            evidences=evidences,
            prompt_injection_signals=injection_signals,
            warnings_vi=deduped_warnings,
            retention_expires_at=retention_expires_at,
            created_at=created_at,
            parse_latency_ms=latency_ms,
        )

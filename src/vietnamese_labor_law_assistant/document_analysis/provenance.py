"""Guardrail v2 provenance mapping bridging untrusted document extracts to UserDocumentRef."""

from __future__ import annotations

from vietnamese_labor_law_assistant.guardrails.provenance import (
    DocumentExtractionQuality,
    UserDocumentRef,
)
from vietnamese_labor_law_assistant.guardrails.verifier_registry import DocumentSourceRecord

from .models import (
    DocumentEvidence,
    ExtractionMethod,
    ExtractionQuality,
    ParsedUserDocument,
)

_MAX_USER_DOCUMENT_QUOTE_CHARS = 2000
_MAX_DOCUMENT_SOURCE_RECORD_CHARS = 16000

_QUALITY_TO_GUARDRAIL: dict[ExtractionQuality, DocumentExtractionQuality] = {
    ExtractionQuality.OK: DocumentExtractionQuality.HIGH_TEXT,
    ExtractionQuality.LOW_CONFIDENCE_LAYOUT: DocumentExtractionQuality.LOW_CONFIDENCE_LAYOUT,
    ExtractionQuality.GARBLED_TEXT: DocumentExtractionQuality.GARBLED_TEXT,
    ExtractionQuality.NEEDS_OCR: DocumentExtractionQuality.NEEDS_OCR,
}


def format_page_or_block(evidence: DocumentEvidence) -> str:
    """Format stable human- and verifier-auditable coordinate label for one DocumentEvidence."""
    if evidence.extraction_method is ExtractionMethod.PYTHON_DOCX_PARAGRAPH:
        return f"paragraph:{evidence.paragraph_index}"
    if evidence.extraction_method is ExtractionMethod.PYTHON_DOCX_TABLE:
        return f"table:{evidence.table_index}:row:{evidence.row_index}:col:{evidence.col_index}"
    return f"page:{evidence.page_number}:block:{evidence.block_index}"


def map_extraction_quality_to_guardrail(quality: ExtractionQuality) -> DocumentExtractionQuality:
    """Map Week-11 ExtractionQuality into Guardrail v2 DocumentExtractionQuality fail-closed."""
    mapped = _QUALITY_TO_GUARDRAIL.get(quality)
    if mapped is None:
        raise ValueError("UNSUPPORTED document extraction quality has no guardrail mapping")
    return mapped


def to_user_document_ref(
    evidence: DocumentEvidence,
    *,
    quote: str | None = None,
) -> UserDocumentRef:
    """Build a strict UserDocumentRef bound to one verbatim quote inside evidence.text."""
    if quote is not None:
        if not quote.strip():
            raise ValueError("custom document quote must not be blank")
        if quote not in evidence.text:
            raise ValueError("custom document quote must occur verbatim inside evidence.text")
        target_quote = quote
    else:
        target_quote = evidence.text[:_MAX_USER_DOCUMENT_QUOTE_CHARS].strip()
        if not target_quote:
            target_quote = evidence.text[:_MAX_USER_DOCUMENT_QUOTE_CHARS]
    return UserDocumentRef(
        document_id=evidence.document_id,
        evidence_id=evidence.evidence_id,
        page_or_block=format_page_or_block(evidence),
        extraction_quality=map_extraction_quality_to_guardrail(evidence.extraction_quality),
        quote=target_quote,
    )


def to_document_source_record(evidence: DocumentEvidence) -> DocumentSourceRecord:
    """Build a read-only DocumentSourceRecord consumed by Guardrail v2 FactClaimVerifier."""
    return DocumentSourceRecord(
        document_id=evidence.document_id,
        evidence_id=evidence.evidence_id,
        page_or_block=format_page_or_block(evidence),
        extraction_quality=map_extraction_quality_to_guardrail(evidence.extraction_quality),
        text=evidence.text[:_MAX_DOCUMENT_SOURCE_RECORD_CHARS],
    )


def build_guardrail_document_artifacts(
    parsed: ParsedUserDocument,
) -> tuple[tuple[UserDocumentRef, ...], tuple[DocumentSourceRecord, ...]]:
    """Build aligned Guardrail v2 UserDocumentRef and DocumentSourceRecord tuples for one file."""
    if parsed.extraction_quality is ExtractionQuality.UNSUPPORTED:
        return (), ()
    refs = tuple(to_user_document_ref(ev) for ev in parsed.evidences)
    records = tuple(to_document_source_record(ev) for ev in parsed.evidences)
    return refs, records

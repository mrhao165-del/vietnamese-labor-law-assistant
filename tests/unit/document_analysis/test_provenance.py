"""Offline unit tests mapping DocumentEvidence to Guardrail v2 FactClaimVerifier."""

from __future__ import annotations

import pytest

from vietnamese_labor_law_assistant.document_analysis.models import (
    DocumentEvidence,
    DocumentSourceSpan,
    DocumentType,
    ExtractionMethod,
    ExtractionQuality,
    ParsedUserDocument,
    evaluate_fact_extraction_policy,
)
from vietnamese_labor_law_assistant.document_analysis.provenance import (
    build_guardrail_document_artifacts,
    format_page_or_block,
    map_extraction_quality_to_guardrail,
    to_document_source_record,
    to_user_document_ref,
)
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.provenance import (
    CanonicalLawRef,
    DocumentExtractionQuality,
)
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    FactClaimVerifier,
    GuardrailV2Context,
)


def test_quality_and_coordinate_mapping_covers_docx_and_pdf() -> None:
    assert (
        map_extraction_quality_to_guardrail(ExtractionQuality.OK)
        is DocumentExtractionQuality.HIGH_TEXT
    )
    assert (
        map_extraction_quality_to_guardrail(ExtractionQuality.LOW_CONFIDENCE_LAYOUT)
        is DocumentExtractionQuality.LOW_CONFIDENCE_LAYOUT
    )
    assert (
        map_extraction_quality_to_guardrail(ExtractionQuality.GARBLED_TEXT)
        is DocumentExtractionQuality.GARBLED_TEXT
    )
    assert (
        map_extraction_quality_to_guardrail(ExtractionQuality.NEEDS_OCR)
        is DocumentExtractionQuality.NEEDS_OCR
    )
    with pytest.raises(ValueError, match="UNSUPPORTED"):
        map_extraction_quality_to_guardrail(ExtractionQuality.UNSUPPORTED)

    text_tbl = "Lương cơ bản 22.000.000 VNĐ"
    ev_tbl = DocumentEvidence(
        evidence_id="DE-T000-R001-C001",
        document_id="doc-1",
        document_type=DocumentType.DOCX,
        table_index=0,
        row_index=1,
        col_index=1,
        text=text_tbl,
        source_span=DocumentSourceSpan(start_offset=0, end_offset=len(text_tbl), text=text_tbl),
        extraction_method=ExtractionMethod.PYTHON_DOCX_TABLE,
        extraction_quality=ExtractionQuality.OK,
    )
    assert format_page_or_block(ev_tbl) == "table:0:row:1:col:1"
    custom_ref = to_user_document_ref(ev_tbl, quote="22.000.000 VNĐ")
    assert custom_ref.quote == "22.000.000 VNĐ"
    with pytest.raises(ValueError, match="blank"):
        to_user_document_ref(ev_tbl, quote="   ")
    with pytest.raises(ValueError, match="verbatim"):
        to_user_document_ref(ev_tbl, quote="99.000.000 VNĐ")

    long_text = "Điều khoản hợp đồng lao động. " * 100
    ev_para = DocumentEvidence(
        evidence_id="DE-P0003",
        document_id="doc-1",
        document_type=DocumentType.DOCX,
        paragraph_index=3,
        text=long_text,
        source_span=DocumentSourceSpan(start_offset=0, end_offset=len(long_text), text=long_text),
        extraction_method=ExtractionMethod.PYTHON_DOCX_PARAGRAPH,
        extraction_quality=ExtractionQuality.OK,
    )
    assert format_page_or_block(ev_para) == "paragraph:3"
    assert len(to_user_document_ref(ev_para).quote) <= 2000


def test_guardrail_fact_verifier_accepts_ok_and_blocks_low_quality_and_spoofed_quotes() -> None:
    ok_text = "Theo Điều 3 hợp đồng, mức lương hàng tháng là 22.000.000 VNĐ."
    ok_ev = DocumentEvidence(
        evidence_id="DE-PG001-B000",
        document_id="doc-ok",
        document_type=DocumentType.PDF,
        page_number=1,
        block_index=0,
        text=ok_text,
        source_span=DocumentSourceSpan(start_offset=0, end_offset=len(ok_text), text=ok_text),
        extraction_method=ExtractionMethod.PYMUPDF_TEXT_LAYER,
        extraction_quality=ExtractionQuality.OK,
    )
    parsed_ok = ParsedUserDocument(
        document_id="doc-ok",
        case_id="case-1",
        stored_filename="11111111-1111-4111-8111-111111111111.pdf",
        display_name_sanitized="hop_dong.pdf",
        document_type=DocumentType.PDF,
        media_type="application/pdf",
        compressed_size_bytes=1200,
        expanded_size_bytes=1200,
        sha256="c" * 64,
        extraction_quality=ExtractionQuality.OK,
        fact_policy=evaluate_fact_extraction_policy(ExtractionQuality.OK),
        page_count=1,
        full_text=ok_text,
        evidences=(ok_ev,),
        created_at="2026-12-07T00:00:00Z",
        parse_latency_ms=1.0,
    )
    refs_ok, records_ok = build_guardrail_document_artifacts(parsed_ok)
    assert len(refs_ok) == 1
    assert refs_ok[0].page_or_block == "page:1:block:0"

    verifier = FactClaimVerifier()
    ctx = GuardrailV2Context(documents=records_ok)
    supported_claim = TypedClaim(
        claim_id="C1",
        kind=ClaimKind.FACT,
        text="Hợp đồng upload ghi mức lương hàng tháng là 22.000.000 VNĐ.",
        provenance_refs=refs_ok,
    )
    ver = verifier.verify(supported_claim, ctx)
    assert ver.status is VerificationStatus.SUPPORTED

    # Cross-domain canonical citation on a FACT claim must fail closed.
    conflated_claim = TypedClaim(
        claim_id="C2",
        kind=ClaimKind.FACT,
        text="Theo luật mức lương là 22.000.000 VNĐ.",
        provenance_refs=(
            CanonicalLawRef(
                chunk_id="ll_dummy",
                article_number=35,
                content_sha256="d" * 64,
            ),
        ),
    )
    conflated_ver = verifier.verify(conflated_claim, ctx)
    assert conflated_ver.status is VerificationStatus.UNSUPPORTED
    assert GuardrailV2ReasonCode.INVALID_PROVENANCE_DOMAIN in conflated_ver.reason_codes

    # Low-confidence / garbled extraction cannot be promoted to SUPPORTED facts.
    low_text = "Lương 22.000.000 VNĐ trong bảng gộp"
    for low_quality in (
        ExtractionQuality.LOW_CONFIDENCE_LAYOUT,
        ExtractionQuality.GARBLED_TEXT,
        ExtractionQuality.NEEDS_OCR,
    ):
        low_ev = DocumentEvidence(
            evidence_id="DE-P0000",
            document_id=f"doc-{low_quality.value}",
            document_type=DocumentType.DOCX,
            paragraph_index=0,
            text=low_text,
            source_span=DocumentSourceSpan(start_offset=0, end_offset=len(low_text), text=low_text),
            extraction_method=ExtractionMethod.PYTHON_DOCX_PARAGRAPH,
            extraction_quality=low_quality,
        )
        low_ref = to_user_document_ref(low_ev)
        low_rec = to_document_source_record(low_ev)
        low_ver = verifier.verify(
            TypedClaim(
                claim_id="C3",
                kind=ClaimKind.FACT,
                text="Mức lương 22.000.000 VNĐ.",
                provenance_refs=(low_ref,),
            ),
            GuardrailV2Context(documents=(low_rec,)),
        )
        assert low_ver.status is VerificationStatus.UNSUPPORTED
        assert GuardrailV2ReasonCode.DOCUMENT_LOW_QUALITY in low_ver.reason_codes

    # Unsupported parsed document produces empty Guardrail artifacts
    unsupported_doc = parsed_ok.model_copy(
        update={
            "extraction_quality": ExtractionQuality.UNSUPPORTED,
            "fact_policy": evaluate_fact_extraction_policy(ExtractionQuality.UNSUPPORTED),
            "evidences": (),
            "full_text": "",
        }
    )
    assert build_guardrail_document_artifacts(unsupported_doc) == ((), ())

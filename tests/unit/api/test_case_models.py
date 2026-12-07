"""Offline unit tests for strict Pydantic Case Memory boundary schemas."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.api.case_models import (
    CaseCreateRequest,
    CaseDocumentRecord,
    CaseFactCorrectionRequest,
)


def test_case_create_and_correction_requests_enforce_strict_validation() -> None:
    req = CaseCreateRequest(title="  Hồ sơ tranh chấp  ")
    assert req.title == "Hồ sơ tranh chấp"

    with pytest.raises(ValidationError):
        CaseCreateRequest(title="   ")
    with pytest.raises(ValidationError):
        CaseCreateRequest.model_validate({"title": "ok", "extra": 1})

    corr = CaseFactCorrectionRequest(
        fact_key="CONTRACT_TYPE",
        raw_value="không xác định thời hạn",
        normalized_value="INDEFINITE",
    )
    assert corr.fact_key == "CONTRACT_TYPE"

    with pytest.raises(ValidationError):
        CaseFactCorrectionRequest(
            fact_key="invalid_lower",
            raw_value="x",
            normalized_value="y",
        )
    with pytest.raises(ValidationError):
        CaseFactCorrectionRequest(
            fact_key="CONTRACT_TYPE",
            raw_value="   ",
            normalized_value="x",
        )
    with pytest.raises(ValidationError):
        CaseFactCorrectionRequest(
            fact_key="CONTRACT_TYPE",
            raw_value="x",
            normalized_value="   ",
        )
    with pytest.raises(ValidationError):
        CaseFactCorrectionRequest(
            fact_key="CONTRACT_TYPE",
            raw_value="x",
            normalized_value=float("nan"),
        )


def test_case_document_record_rejects_non_uuid_and_path_traversal() -> None:
    valid = CaseDocumentRecord(
        id="doc-1",
        case_id="case-1",
        stored_filename="11111111-1111-4111-8111-111111111111.pdf",
        display_name_sanitized="hop_dong_lao_dong.pdf",
        media_type="application/pdf",
        compressed_size_bytes=120,
        expanded_size_bytes=120,
        sha256="a" * 64,
        extraction_quality="HIGH_TEXT",
        created_at="2026-12-07T00:00:00+00:00",
    )
    assert valid.stored_filename.endswith(".pdf")

    for bad_stored in (
        "../../secret.pdf",
        "plain-name.pdf",
        "/etc/passwd",
        "11111111-1111-4111-8111-111111111111.exe!",
    ):
        with pytest.raises(ValidationError):
            CaseDocumentRecord(
                id="doc-1",
                case_id="case-1",
                stored_filename=bad_stored,
                display_name_sanitized="safe.pdf",
                media_type="application/pdf",
                compressed_size_bytes=10,
                expanded_size_bytes=10,
                sha256="a" * 64,
                extraction_quality="HIGH_TEXT",
                created_at="2026-12-07T00:00:00+00:00",
            )

    for bad_display in ("../hop_dong.pdf", "a/b.pdf", "a\\b.pdf", "   "):
        with pytest.raises(ValidationError):
            CaseDocumentRecord(
                id="doc-1",
                case_id="case-1",
                stored_filename="11111111-1111-4111-8111-111111111111.pdf",
                display_name_sanitized=bad_display,
                media_type="application/pdf",
                compressed_size_bytes=10,
                expanded_size_bytes=10,
                sha256="a" * 64,
                extraction_quality="HIGH_TEXT",
                created_at="2026-12-07T00:00:00+00:00",
            )

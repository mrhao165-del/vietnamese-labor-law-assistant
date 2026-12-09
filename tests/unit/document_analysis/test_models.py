"""Offline unit tests for Week-11 document_analysis contracts and AST boundaries."""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.document_analysis.models import (
    DocumentBoundingBox,
    DocumentEvidence,
    DocumentSecurityPolicy,
    DocumentSourceSpan,
    DocumentType,
    ExtractionMethod,
    ExtractionQuality,
    ParsedUserDocument,
    UploadRejectionCode,
    assess_text_quality,
    evaluate_fact_extraction_policy,
)


def _package_root() -> Path:
    spec = importlib.util.find_spec("vietnamese_labor_law_assistant.document_analysis")
    assert spec is not None and spec.origin is not None
    return Path(spec.origin).parent


def test_document_analysis_package_import_is_inert() -> None:
    completed = subprocess.run(
        [sys.executable, "-c", "import vietnamese_labor_law_assistant.document_analysis"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_document_analysis_has_acyclic_imports_and_zero_ingestion_coupling() -> None:
    pkg_dir = _package_root()
    forbidden_areas = {
        "ingestion",
        "api",
        "agent",
        "decision_support",
        "retrieval",
        "calculator",
        "generation",
        "mcp_servers",
        "mcp_clients",
        "qdrant_client",
        "openai",
    }
    for py_file in sorted(pkg_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split(".")
                    root_mod = (
                        parts[1] if parts[0] == "vietnamese_labor_law_assistant" else parts[0]
                    )
                    assert root_mod not in forbidden_areas, f"{py_file.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                parts = node.module.split(".")
                root_mod = parts[1] if parts[0] == "vietnamese_labor_law_assistant" else parts[0]
                assert root_mod not in forbidden_areas, f"{py_file.name} imports {node.module}"
                assert parts[0] != "src", f"{py_file.name} must not import from src"

    ingestion_dir = pkg_dir.parent / "ingestion"
    for py_file in sorted(ingestion_dir.glob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        assert "document_analysis" not in source


def test_fact_extraction_policy_enforces_quality_gates() -> None:
    ok_policy = evaluate_fact_extraction_policy(ExtractionQuality.OK)
    assert ok_policy.fact_extraction_allowed is True
    assert ok_policy.rule_critical_eligible is True
    assert ok_policy.default_verification_status == "UNVERIFIED"
    assert ok_policy.warning_vi is None

    low_policy = evaluate_fact_extraction_policy(ExtractionQuality.LOW_CONFIDENCE_LAYOUT)
    assert low_policy.fact_extraction_allowed is True
    assert low_policy.reference_only is True
    assert low_policy.rule_critical_eligible is False
    assert low_policy.requires_user_confirmation is True

    for blocked in (
        ExtractionQuality.GARBLED_TEXT,
        ExtractionQuality.NEEDS_OCR,
        ExtractionQuality.UNSUPPORTED,
    ):
        pol = evaluate_fact_extraction_policy(blocked)
        assert pol.fact_extraction_allowed is False
        assert pol.rule_critical_eligible is False
        assert pol.requires_user_confirmation is True
        assert pol.warning_vi is not None


def test_evidence_and_parsed_document_validate_spans_and_coordinates() -> None:
    text = "Hợp đồng lao động số 01 ký ngày 2025-01-01."
    span = DocumentSourceSpan(start_offset=0, end_offset=len(text), text=text)
    ev = DocumentEvidence(
        evidence_id="DE-P0001",
        document_id="doc-1",
        document_type=DocumentType.PDF,
        page_number=1,
        block_index=0,
        bbox=DocumentBoundingBox(x0=10.0, y0=20.0, x1=100.0, y1=40.0),
        text=text,
        source_span=span,
        extraction_method=ExtractionMethod.PYMUPDF_TEXT_LAYER,
        extraction_quality=ExtractionQuality.OK,
    )
    parsed = ParsedUserDocument(
        document_id="doc-1",
        case_id="case-1",
        stored_filename="11111111-1111-4111-8111-111111111111.pdf",
        display_name_sanitized="hop_dong.pdf",
        document_type=DocumentType.PDF,
        media_type="application/pdf",
        compressed_size_bytes=1024,
        expanded_size_bytes=1024,
        sha256="a" * 64,
        extraction_quality=ExtractionQuality.OK,
        fact_policy=evaluate_fact_extraction_policy(ExtractionQuality.OK),
        page_count=1,
        full_text=text,
        evidences=(ev,),
        created_at="2026-12-07T00:00:00Z",
        parse_latency_ms=1.5,
    )
    assert parsed.ocr_attempted is False

    with pytest.raises(ValidationError):
        DocumentBoundingBox(x0=10.0, y0=0.0, x1=5.0, y1=10.0)
    with pytest.raises(ValidationError):
        DocumentEvidence(
            evidence_id="DE-P0002",
            document_id="doc-1",
            document_type=DocumentType.DOCX,
            text=text,
            source_span=span,
            extraction_method=ExtractionMethod.PYTHON_DOCX_TABLE,
            extraction_quality=ExtractionQuality.OK,
        )
    with pytest.raises(ValidationError):
        ParsedUserDocument(
            document_id="doc-1",
            case_id="case-1",
            stored_filename="11111111-1111-4111-8111-111111111111.pdf",
            display_name_sanitized="hop_dong.pdf",
            document_type=DocumentType.PDF,
            media_type="application/pdf",
            compressed_size_bytes=1024,
            expanded_size_bytes=1024,
            sha256="a" * 64,
            extraction_quality=ExtractionQuality.OK,
            fact_policy=evaluate_fact_extraction_policy(ExtractionQuality.OK),
            full_text="Completely different text content.",
            evidences=(ev,),
            created_at="2026-12-07T00:00:00Z",
            parse_latency_ms=1.0,
        )


def test_assess_text_quality_preserves_vietnamese_diacritics_and_flags_garbled() -> None:
    clean_nfc = "Người lao động hưởng lương 18.500.000 VNĐ/tháng tại TP. Hồ Chí Minh."
    clean_nfd = "Hợp đồng lao động xác định thời hạn 24 tháng."
    assert assess_text_quality(clean_nfc) == (False, ())
    assert assess_text_quality(clean_nfd) == (False, ())

    garbled_rep = "Hợp đồng \ufffd\ufffd lao động bị lỗi font \ufffd"
    is_bad, reasons = assess_text_quality(garbled_rep)
    assert is_bad is True
    assert "REPLACEMENT_CHAR" in reasons

    garbled_cid = "(cid:12) (cid:45) (cid:99) ký ngày"
    is_cid, cid_reasons = assess_text_quality(garbled_cid)
    assert is_cid is True
    assert "CID_GLYPH_TOKEN" in cid_reasons

    garbled_pua = "Văn bản lỗi \ue001\ue002\ue003\ue004 font."
    is_pua, pua_reasons = assess_text_quality(garbled_pua)
    assert is_pua is True
    assert "PRIVATE_USE_CHAR" in pua_reasons


def test_security_policy_and_settings_block_public_upload_until_week15() -> None:
    policy = DocumentSecurityPolicy.from_settings(Settings())
    assert policy.max_compressed_bytes == 10 * 1024 * 1024
    assert UploadRejectionCode.PUBLIC_UPLOAD_DISABLED.value == "PUBLIC_UPLOAD_DISABLED"

    with pytest.raises(ValidationError, match="PUBLIC_UPLOAD_REQUIRES_AUTH_AND_RATE_LIMIT"):
        Settings(deployment_profile="public", document_public_upload_enabled=True)

    with pytest.raises(ValidationError, match="DOCUMENT_MAX_EXPANDED_BYTES"):
        Settings(document_max_compressed_bytes=10240, document_max_expanded_bytes=2048)

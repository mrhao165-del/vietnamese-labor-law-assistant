"""Offline unit tests for Week-7 Guardrail v2 ProvenanceRef schemas and trust boundaries."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from vietnamese_labor_law_assistant.decision_support.rules import SHA256_ARTICLE_20_CLAUSE_1
from vietnamese_labor_law_assistant.guardrails.provenance import (
    LOW_QUALITY_DOCUMENT_EXTRACTIONS,
    CalculatorRef,
    CanonicalLawRef,
    DecisionRuleRef,
    DocumentExtractionQuality,
    ProvenanceRef,
    ProvenanceTrustDomain,
    ProvenanceValidationIssue,
    UserDocumentRef,
    UserMessageRef,
    provenance_trust_domain,
)

GUARDRAILS_DIR = (
    Path(__file__).resolve().parents[3] / "src" / "vietnamese_labor_law_assistant" / "guardrails"
)


def test_provenance_ref_discriminated_union_and_trust_domains() -> None:
    adapter = TypeAdapter(ProvenanceRef)

    user_ref = adapter.validate_python(
        {
            "ref_type": "user_message",
            "source_ref": "user_message:t1",
            "fact_id": "CF-1",
            "start_offset": 0,
            "end_offset": 5,
            "quote": "hello",
        }
    )
    assert isinstance(user_ref, UserMessageRef)
    assert provenance_trust_domain(user_ref) is ProvenanceTrustDomain.UNTRUSTED_USER

    doc_ref = UserDocumentRef(
        document_id="doc-1",
        evidence_id="ev-1",
        page_or_block="page:1",
        extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
        quote="Điều khoản 1",
    )
    assert provenance_trust_domain(doc_ref) is ProvenanceTrustDomain.UNTRUSTED_USER
    assert DocumentExtractionQuality.NEEDS_OCR in LOW_QUALITY_DOCUMENT_EXTRACTIONS

    law_ref = CanonicalLawRef(
        chunk_id="ll_d0c5f537983c0aad635529f412e426f5",
        article_number=20,
        clause_number=1,
        point_label="a",
        content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
    )
    assert provenance_trust_domain(law_ref) is ProvenanceTrustDomain.TRUSTED_CANONICAL_LAW

    calc_ref = CalculatorRef(
        call_id="EVI-001",
        tool_name="calculate_notice_period",
        rule_id="NOTICE_ART35_1_A_INDEFINITE",
        result_field="notice_days",
    )
    assert provenance_trust_domain(calc_ref) is ProvenanceTrustDomain.DETERMINISTIC_TOOL

    rule_ref = DecisionRuleRef(
        rule_id="DS_ART20_1_A_INDEFINITE",
        rule_version="1.0.0",
        application_id="APP-001",
    )
    assert provenance_trust_domain(rule_ref) is ProvenanceTrustDomain.DETERMINISTIC_RULE

    issue = ProvenanceValidationIssue(
        claim_id="C1",
        ref_index=0,
        ref_type="canonical_law",
        reason_code="CANONICAL_SHA256_MISMATCH",
        detail="sha mismatch",
    )
    assert issue.ref_index == 0


def test_provenance_ref_validators_reject_blank_or_mismatched_spans() -> None:
    with pytest.raises(ValidationError):
        UserMessageRef(
            source_ref="user_message:t1",
            fact_id="CF-1",
            start_offset=0,
            end_offset=3,
            quote="hello",
        )
    with pytest.raises(ValidationError):
        UserMessageRef(
            source_ref="user_message:t1",
            fact_id="CF-1",
            start_offset=0,
            end_offset=3,
            quote="   ",
        )
    with pytest.raises(ValidationError):
        UserDocumentRef(
            document_id="   ",
            evidence_id="ev-1",
            page_or_block="p1",
            extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
            quote="abc",
        )
    with pytest.raises(ValidationError):
        CanonicalLawRef(
            chunk_id="   ",
            article_number=20,
            content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
        )
    with pytest.raises(ValidationError):
        CanonicalLawRef(
            chunk_id="c1",
            article_number=20,
            point_label=" ",
            content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
        )
    with pytest.raises(ValidationError):
        CalculatorRef(
            call_id=" ",
            tool_name="calculate_notice_period",
            result_field="notice_days",
        )
    with pytest.raises(ValidationError):
        CalculatorRef(
            call_id="EVI-1",
            tool_name="calculate_notice_period",
            rule_id="   ",
            result_field="notice_days",
        )


def test_guardrails_package_never_imports_decision_support_agent_or_api() -> None:
    forbidden = (
        "openai",
        "httpx",
        "vietnamese_labor_law_assistant.decision_support",
        "vietnamese_labor_law_assistant.agent",
        "vietnamese_labor_law_assistant.api",
        "vietnamese_labor_law_assistant.calculator",
        "vietnamese_labor_law_assistant.generation",
        "vietnamese_labor_law_assistant.mcp_clients",
        "vietnamese_labor_law_assistant.mcp_servers",
    )
    for py_file in sorted(GUARDRAILS_DIR.glob("*.py")):
        if py_file.name == "judge.py":
            # Existing Week-10 OpenAIStructuredClaimJudge imports OpenAI intentionally.
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden), f"{py_file.name}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                assert not node.module.startswith(forbidden), f"{py_file.name}: {node.module}"

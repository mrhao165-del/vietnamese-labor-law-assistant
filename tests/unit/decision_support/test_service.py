"""Offline unit tests for DecisionSupportRuleService fail-closed init and evaluation."""

from __future__ import annotations

from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.provenance import RuleProvenanceError
from vietnamese_labor_law_assistant.decision_support.rules import (
    DEFAULT_DECISION_RULES,
    DecisionRuleRegistry,
)
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry

CANONICAL_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "processed" / "labor_law_clauses.jsonl"
)


def test_service_fails_closed_on_tampered_provenance_and_evaluates_with_canonical_registry() -> (
    None
):
    bad_rule = DEFAULT_DECISION_RULES[0].model_copy(
        update={
            "legal_basis": (
                DEFAULT_DECISION_RULES[0]
                .legal_basis[0]
                .model_copy(update={"content_sha256": "0" * 64}),
            )
        }
    )
    bad_registry = DecisionRuleRegistry(rules=(bad_rule, *DEFAULT_DECISION_RULES[1:]))
    with pytest.raises(RuleProvenanceError, match="CONTENT_SHA256_MISMATCH"):
        DecisionSupportRuleService(rule_registry=bad_registry, verify_provenance_on_init=True)

    service = DecisionSupportRuleService(
        canonical_registry=CanonicalSourceRegistry(CANONICAL_PATH),
        verify_provenance_on_init=True,
    )
    assert service.provenance_report is not None
    assert service.provenance_report.valid is True

    intake = CaseIntakeResult(
        facts=[
            CaseFact(
                fact_id="CF-1",
                fact_key="CONTRACT_TYPE",
                fact_type="TEXT",
                raw_value="INDEFINITE",
                normalized_value="INDEFINITE",
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref="user_message:svc",
                source_span=SourceSpan(start_offset=0, end_offset=10, text="INDEFINITE"),
            ),
            CaseFact(
                fact_id="CF-2",
                fact_key="CONTRACT_START_DATE",
                fact_type="DATE",
                raw_value="2024-03-01",
                normalized_value="2024-03-01",
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref="user_message:svc",
                source_span=SourceSpan(start_offset=0, end_offset=10, text="2024-03-01"),
            ),
        ],
        candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
    )
    refined = [
        RefinedIssue(
            issue_code=IssueCode.CONTRACT_TERM,
            status=RefinedIssueStatus.ACTIVE,
            supporting_fact_ids=("CF-1", "CF-2"),
            rationale_code="OK",
        )
    ]
    res = service.evaluate_case(
        intake,
        refined,
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_20_CLAUSE_1],
    )
    assert res.provenance_verified is True
    assert res.llm_call_count == 0
    assert res.applications[0].rule_id == "DS_ART20_1_A_INDEFINITE"

"""Offline tests for Week 3 IssueRegistry contracts, isolation, and canonical provenance."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,
    SOURCE_CHUNK_ARTICLE_97_CLAUSE_4,
    AcceptancePolicy,
    CalculatorRequirement,
    EvidenceRequirement,
    FactCriticality,
    FactRequirement,
    IssueDefinition,
    IssueRegistry,
    default_issue_registry,
    validate_registry_provenance,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode

DECISION_SUPPORT_DIR = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "vietnamese_labor_law_assistant"
    / "decision_support"
)


def test_default_registry_covers_all_issue_codes_and_validates_provenance() -> None:
    registry = default_issue_registry()
    assert registry.version == "v1.1"
    assert registry.issue_codes() == frozenset(IssueCode)
    assert registry.contains(IssueCode.CONTRACT_TERM)
    assert registry.contains(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)

    report = validate_registry_provenance(registry)
    assert report.valid is True
    assert report.checked_evidence_count == 4
    assert report.errors == ()
    assert set(report.checked_chunk_ids) == {
        SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
        SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
        SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,
        SOURCE_CHUNK_ARTICLE_97_CLAUSE_4,
    }


def test_registry_lookup_and_unregistered_error() -> None:
    registry = default_issue_registry()
    defn = registry.get(IssueCode.CONTRACT_TERM)
    assert defn.requirement_for("CONTRACT_TYPE") is not None
    assert defn.requirement_for("UNKNOWN_KEY") is None

    subset_registry = IssueRegistry(version="subset", issues=(defn,))
    assert subset_registry.contains(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION) is False
    with pytest.raises(KeyError):
        subset_registry.get(IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)


def test_provenance_validation_reports_synthetic_mismatches() -> None:
    registry = default_issue_registry()
    missing_report = validate_registry_provenance(registry, canonical_records=[])
    assert missing_report.valid is False
    assert len(missing_report.errors) == 4

    wrong_records = [
        {
            "chunk_id": SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
            "article_number": 999,
            "clause_number": 9,
            "point_labels": ["x"],
        }
    ]
    mismatch_report = validate_registry_provenance(registry, canonical_records=wrong_records)
    assert mismatch_report.valid is False
    assert any("article_number=999" in err for err in mismatch_report.errors)
    assert any("clause_number=9" in err for err in mismatch_report.errors)
    assert any("missing point_labels" in err for err in mismatch_report.errors)


def test_registry_schema_validators_enforce_consistency() -> None:
    with pytest.raises(ValidationError):
        FactRequirement(
            fact_key="CONTRACT_TYPE",
            accepted_fact_types=("TEXT",),
            criticality=FactCriticality.CRITICAL,
            acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
            information_value=90,
            satisfied_by_any_of=("CONTRACT_TYPE",),
            prompt_hint_vi="Prompt?",
        )

    with pytest.raises(ValidationError):
        FactRequirement(
            fact_key="CONTRACT_TYPE",
            accepted_fact_types=("TEXT", "TEXT"),
            criticality=FactCriticality.CRITICAL,
            information_value=90,
            prompt_hint_vi="Prompt?",
        )

    with pytest.raises(ValidationError):
        FactRequirement(
            fact_key="CONTRACT_TYPE",
            accepted_fact_types=("TEXT",),
            criticality=FactCriticality.CRITICAL,
            information_value=90,
            non_exact_fact_keys=("invalid_key",),
            prompt_hint_vi="Prompt?",
        )

    base_req = FactRequirement(
        fact_key="CONTRACT_TYPE",
        accepted_fact_types=("TEXT",),
        criticality=FactCriticality.CRITICAL,
        information_value=90,
        prompt_hint_vi="Loại hợp đồng?",
    )
    base_ev = EvidenceRequirement(
        evidence_id="EVR-1",
        article_number=20,
        clause_number=1,
        canonical_chunk_ids=(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,),
        description_vi="Điều 20",
    )

    with pytest.raises(ValidationError):
        IssueDefinition(
            issue_code=IssueCode.CONTRACT_TERM,
            title_vi="Title",
            applicability_scope_vi="Scope",
            fact_requirements=(base_req, base_req),
            evidence_requirements=(base_ev,),
        )

    with pytest.raises(ValidationError):
        IssueDefinition(
            issue_code=IssueCode.CONTRACT_TERM,
            title_vi="Title",
            applicability_scope_vi="Scope",
            fact_requirements=(
                FactRequirement(
                    fact_key="CONTRACT_TYPE",
                    accepted_fact_types=("TEXT",),
                    criticality=FactCriticality.CRITICAL,
                    information_value=90,
                    satisfied_by_any_of=("UNDEFINED_FACT",),
                    prompt_hint_vi="Prompt?",
                ),
            ),
            evidence_requirements=(base_ev,),
        )

    with pytest.raises(ValidationError):
        IssueDefinition(
            issue_code=IssueCode.CONTRACT_TERM,
            title_vi="Title",
            applicability_scope_vi="Scope",
            fact_requirements=(base_req,),
            evidence_requirements=(base_ev,),
            calculator_requirements=(
                CalculatorRequirement(
                    tool_name="calculate_notice_period",
                    required_fact_keys=("MISSING_REQ_KEY",),
                ),
            ),
        )


def test_week3_modules_stay_isolated_from_runtime_and_llm_packages() -> None:
    forbidden_prefixes = (
        "openai",
        "vietnamese_labor_law_assistant.agent",
        "vietnamese_labor_law_assistant.api",
        "vietnamese_labor_law_assistant.calculator",
        "vietnamese_labor_law_assistant.mcp_clients",
        "vietnamese_labor_law_assistant.mcp_servers",
    )
    for filename in ("issue_registry.py", "missing_facts.py", "clarification.py"):
        tree = ast.parse((DECISION_SUPPORT_DIR / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), (filename, alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                assert not node.module.startswith(forbidden_prefixes), (filename, node.module)

"""Offline unit tests for Week-8 immutable controlled What-If comparison."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.decision_support.application import CalculatorOutputRecord
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    CANONICAL_CLAUSES_PATH,
    SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,
    SOURCE_CHUNK_ARTICLE_97_CLAUSE_4,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.decision_support.what_if import (
    WhatIfOverride,
    compare_what_if,
)
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry


def _fact(
    fid: str,
    key: str,
    val: NormalizedValue,
    *,
    ftype: str = "TEXT",
    raw: str | None = None,
) -> CaseFact:
    text = str(val) if raw is None else raw
    return CaseFact(
        fact_id=fid,
        fact_key=key,
        fact_type=ftype,
        raw_value=text,
        normalized_value=val,
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:wi",
        source_span=SourceSpan(start_offset=0, end_offset=len(text), text=text),
    )


def test_what_if_validation_rejects_bad_inputs_and_preserves_base_immutability() -> None:
    with pytest.raises(ValidationError):
        WhatIfOverride(
            fact_key="UNLISTED_FACT_KEY",
            override_value="ANY",
            source_ref="user_message:wi1",
        )
    with pytest.raises(ValidationError):
        WhatIfOverride(
            fact_key="CONTRACT_TYPE",
            override_value=float("nan"),
            source_ref="user_message:wi1",
        )
    with pytest.raises(ValidationError):
        WhatIfOverride(
            fact_key="CONTRACT_TYPE",
            override_value="   ",
            source_ref="user_message:wi1",
        )
    with pytest.raises(ValidationError):
        WhatIfOverride(
            fact_key="CONTRACT_START_DATE",
            override_value="2025-05-01",
            override_raw_value="01/05/2025",
            source_ref="user_message:wi1",
        )
    with pytest.raises(ValidationError):
        WhatIfOverride(
            fact_key="CONTRACT_TYPE",
            override_value="FIXED_TERM",
            override_raw_value="   ",
            source_ref="user_message:wi1",
        )

    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    rule_service = DecisionSupportRuleService(canonical_registry=canonical)
    base_intake = CaseIntakeResult(
        facts=[
            _fact("CF-WHATIF-001", "CONTRACT_TYPE", "INDEFINITE"),
            _fact("CF-2", "TERMINATION_SPECIAL_CASE", "NONE", ftype="ENUM"),
            _fact("CF-3", "EMPLOYEE_ROLE", "STANDARD"),
        ],
        candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
    )
    before_json = base_intake.model_dump_json()

    with pytest.raises(ValueError, match="at least one"):
        compare_what_if(base_intake, (), rule_service=rule_service)

    with pytest.raises(ValueError, match="duplicate"):
        compare_what_if(
            base_intake,
            (
                WhatIfOverride(
                    fact_key="CONTRACT_TYPE",
                    override_value="FIXED_TERM",
                    source_ref="user_message:wi1",
                ),
                WhatIfOverride(
                    fact_key="CONTRACT_TYPE",
                    override_value="INDEFINITE",
                    source_ref="user_message:wi2",
                ),
            ),
            rule_service=rule_service,
        )

    # Override INDEFINITE -> FIXED_TERM alone returns INSUFFICIENT_FACTS without guessing bucket.
    no_bucket = compare_what_if(
        base_intake,
        (
            WhatIfOverride(
                fact_key="CONTRACT_TYPE",
                override_value="FIXED_TERM",
                override_raw_value="xác định thời hạn",
                fact_type="TEXT",
                source_ref="user_message:wi1",
            ),
        ),
        rule_service=rule_service,
        base_calculator_outputs=(
            CalculatorOutputRecord(
                call_id="EVI-001",
                tool_name="calculate_notice_period",
                ok=True,
                rule_id="NOTICE_ART35_1_A_INDEFINITE",
                notice_days=45,
                unit="CALENDAR_DAYS",
                source_chunk_ids=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,),
            ),
        ),
        retrieved_evidence=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,),
    )
    assert base_intake.model_dump_json() == before_json
    assert no_bucket.hidden_assumption_count == 0
    assert no_bucket.recalculated_calculator_required is True
    assert no_bucket.dropped_stale_calculator_call_ids == ("EVI-001",)
    assert no_bucket.override_applications[0].outcome_code == "CONTRACT_DURATION_BUCKET_UNKNOWN"
    assert no_bucket.override_options == ()


def test_what_if_switches_force_majeure_and_keeps_unrelated_assumptions() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    rule_service = DecisionSupportRuleService(canonical_registry=canonical)
    base_intake = CaseIntakeResult(
        facts=[
            _fact("CF-1", "TERMINATION_SPECIAL_CASE", "UNPAID_OR_LATE_WAGES", ftype="ENUM"),
            _fact("CF-2", "FORCE_MAJEURE_WAGE_DELAY", False, ftype="BOOLEAN", raw="không"),
            _fact("CF-3", "EMPLOYEE_ROLE", "STANDARD"),
        ],
        candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
    )
    comp = compare_what_if(
        base_intake,
        (
            WhatIfOverride(
                fact_key="FORCE_MAJEURE_WAGE_DELAY",
                override_value=True,
                override_raw_value="có bất khả kháng",
                source_ref="user_message:wi_fm",
            ),
        ),
        rule_service=rule_service,
        retrieved_evidence=(
            SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,
            SOURCE_CHUNK_ARTICLE_97_CLAUSE_4,
            SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
        ),
    )
    assert comp.hidden_assumption_count == 0
    assert comp.base_applications[0].rule_id == "DS_ART35_2_B_UNPAID_WAGES_NO_FORCE_MAJEURE"
    assert (
        comp.override_applications[0].rule_id == "DS_ART35_2_B_UNPAID_WAGES_FORCE_MAJEURE_EXCEPTION"
    )
    assert comp.outcome_deltas
    assert comp.unchanged_assumptions
    assert len(comp.override_options) == 2

    # Idempotent override yields no outcome deltas.
    same = compare_what_if(
        base_intake,
        (
            WhatIfOverride(
                fact_key="FORCE_MAJEURE_WAGE_DELAY",
                override_value=False,
                source_ref="user_message:wi_same",
            ),
        ),
        rule_service=rule_service,
        retrieved_evidence=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,),
    )
    assert same.changed_outcomes == ()
    assert same.hidden_assumption_count == 0

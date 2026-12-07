from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.calculator.enums import (
    ProbationComplianceStatus,
    ProbationDurationUnit,
    ProbationJobLevel,
    ProbationWageStatus,
    RuleSupportStatus,
)
from vietnamese_labor_law_assistant.calculator.errors import InvalidInputCombinationError
from vietnamese_labor_law_assistant.calculator.models import ProbationTermsInput
from vietnamese_labor_law_assistant.calculator.probation import calculate_probation_terms


@pytest.mark.parametrize(
    ("job_level", "expected_max", "expected_unit", "proposed", "proposed_unit", "expected_status"),
    [
        (
            ProbationJobLevel.ENTERPRISE_MANAGER,
            180,
            ProbationDurationUnit.CALENDAR_DAYS,
            180,
            ProbationDurationUnit.CALENDAR_DAYS,
            ProbationComplianceStatus.AT_LIMIT,
        ),
        (
            ProbationJobLevel.ENTERPRISE_MANAGER,
            180,
            ProbationDurationUnit.CALENDAR_DAYS,
            181,
            ProbationDurationUnit.CALENDAR_DAYS,
            ProbationComplianceStatus.EXCEEDS_LIMIT,
        ),
        (
            ProbationJobLevel.COLLEGE_OR_HIGHER,
            60,
            ProbationDurationUnit.CALENDAR_DAYS,
            45,
            ProbationDurationUnit.CALENDAR_DAYS,
            ProbationComplianceStatus.WITHIN_LIMIT,
        ),
        (
            ProbationJobLevel.COLLEGE_OR_HIGHER,
            60,
            ProbationDurationUnit.CALENDAR_DAYS,
            60,
            ProbationDurationUnit.CALENDAR_DAYS,
            ProbationComplianceStatus.AT_LIMIT,
        ),
        (
            ProbationJobLevel.COLLEGE_OR_HIGHER,
            60,
            ProbationDurationUnit.CALENDAR_DAYS,
            90,
            ProbationDurationUnit.CALENDAR_DAYS,
            ProbationComplianceStatus.EXCEEDS_LIMIT,
        ),
        (
            ProbationJobLevel.INTERMEDIATE_OR_TECHNICAL,
            30,
            ProbationDurationUnit.CALENDAR_DAYS,
            30,
            ProbationDurationUnit.CALENDAR_DAYS,
            ProbationComplianceStatus.AT_LIMIT,
        ),
        (
            ProbationJobLevel.INTERMEDIATE_OR_TECHNICAL,
            30,
            ProbationDurationUnit.CALENDAR_DAYS,
            31,
            ProbationDurationUnit.CALENDAR_DAYS,
            ProbationComplianceStatus.EXCEEDS_LIMIT,
        ),
        (
            ProbationJobLevel.OTHER_WORK,
            6,
            ProbationDurationUnit.WORKING_DAYS,
            6,
            ProbationDurationUnit.WORKING_DAYS,
            ProbationComplianceStatus.AT_LIMIT,
        ),
        (
            ProbationJobLevel.OTHER_WORK,
            6,
            ProbationDurationUnit.WORKING_DAYS,
            7,
            ProbationDurationUnit.WORKING_DAYS,
            ProbationComplianceStatus.EXCEEDS_LIMIT,
        ),
    ],
)
def test_article_25_probation_duration_tiers_and_boundaries(
    job_level: ProbationJobLevel,
    expected_max: int,
    expected_unit: ProbationDurationUnit,
    proposed: int,
    proposed_unit: ProbationDurationUnit,
    expected_status: ProbationComplianceStatus,
) -> None:
    result = calculate_probation_terms(
        ProbationTermsInput(
            job_level=job_level,
            proposed_duration_value=proposed,
            proposed_duration_unit=proposed_unit,
        )
    )
    assert result.max_probation_duration == expected_max
    assert result.max_probation_unit == expected_unit
    assert result.duration_status == expected_status
    assert result.wage_status == ProbationWageStatus.NOT_EVALUATED
    assert result.support_status == RuleSupportStatus.SUPPORTED
    assert result.legal_basis[0].article == 25
    assert result.legal_basis[0].content_sha256 is not None


def test_other_work_does_not_convert_calendar_days_to_working_days() -> None:
    result = calculate_probation_terms(
        ProbationTermsInput(
            job_level=ProbationJobLevel.OTHER_WORK,
            proposed_duration_value=6,
            proposed_duration_unit=ProbationDurationUnit.CALENDAR_DAYS,
        )
    )
    assert result.duration_status == ProbationComplianceStatus.UNIT_MISMATCH_REQUIRES_VERIFICATION
    assert result.support_status == RuleSupportStatus.INSUFFICIENT_INFORMATION
    assert any("không tự quy đổi" in note for note in result.assumptions)


def test_enterprise_manager_includes_external_law_caveat() -> None:
    result = calculate_probation_terms(
        ProbationTermsInput(job_level=ProbationJobLevel.ENTERPRISE_MANAGER)
    )
    assert result.duration_status == ProbationComplianceStatus.NOT_EVALUATED
    assert any("Luật Doanh nghiệp" in note for note in result.assumptions)


@pytest.mark.parametrize(
    ("probation_wage", "official_wage", "expected_status", "expected_min_vnd"),
    [
        (16_999_999, 20_000_000, ProbationWageStatus.BELOW_MINIMUM, 17_000_000),
        (17_000_000, 20_000_000, ProbationWageStatus.AT_MINIMUM, 17_000_000),
        (18_000_000, 20_000_000, ProbationWageStatus.MEETS_MINIMUM, 17_000_000),
        (850, 1001, ProbationWageStatus.BELOW_MINIMUM, 851),
        (851, 1001, ProbationWageStatus.MEETS_MINIMUM, 851),
    ],
)
def test_article_26_probation_wage_exact_vnd_arithmetic(
    probation_wage: int,
    official_wage: int,
    expected_status: ProbationWageStatus,
    expected_min_vnd: int,
) -> None:
    result = calculate_probation_terms(
        ProbationTermsInput(
            job_level=ProbationJobLevel.COLLEGE_OR_HIGHER,
            probation_wage_vnd=probation_wage,
            official_wage_vnd=official_wage,
        )
    )
    assert result.wage_status == expected_status
    assert result.minimum_probation_wage_vnd == expected_min_vnd
    assert result.wage_rule_id == "PROBATION_ART26_MIN_85_PERCENT"
    assert any(b.article == 26 and b.clause is None for b in result.legal_basis)


def test_article_26_probation_wage_percent_input() -> None:
    below = calculate_probation_terms(
        ProbationTermsInput(
            job_level=ProbationJobLevel.COLLEGE_OR_HIGHER,
            probation_wage_percent=84.9,
        )
    )
    exact = calculate_probation_terms(
        ProbationTermsInput(
            job_level=ProbationJobLevel.COLLEGE_OR_HIGHER,
            probation_wage_percent=85.0,
        )
    )
    assert below.wage_status == ProbationWageStatus.BELOW_MINIMUM
    assert exact.wage_status == ProbationWageStatus.AT_MINIMUM


@pytest.mark.parametrize(
    "kwargs",
    [
        {"job_level": ProbationJobLevel.COLLEGE_OR_HIGHER, "proposed_duration_value": 30},
        {
            "job_level": ProbationJobLevel.COLLEGE_OR_HIGHER,
            "proposed_duration_unit": ProbationDurationUnit.CALENDAR_DAYS,
        },
        {"job_level": ProbationJobLevel.COLLEGE_OR_HIGHER, "probation_wage_vnd": 15_000_000},
        {"job_level": ProbationJobLevel.COLLEGE_OR_HIGHER, "official_wage_vnd": 20_000_000},
        {
            "job_level": ProbationJobLevel.COLLEGE_OR_HIGHER,
            "probation_wage_vnd": 17_000_000,
            "official_wage_vnd": 20_000_000,
            "probation_wage_percent": 85.0,
        },
    ],
)
def test_invalid_probation_input_combinations_rejected(kwargs: dict[str, object]) -> None:
    payload = ProbationTermsInput(**kwargs)  # type: ignore[arg-type]
    with pytest.raises(InvalidInputCombinationError):
        calculate_probation_terms(payload)


def test_boolean_and_non_finite_numeric_inputs_rejected() -> None:
    with pytest.raises(ValidationError):
        ProbationTermsInput.model_validate(
            {
                "job_level": "COLLEGE_OR_HIGHER",
                "proposed_duration_value": True,
                "proposed_duration_unit": "calendar_days",
            }
        )
    with pytest.raises(ValidationError):
        ProbationTermsInput.model_validate(
            {"job_level": "COLLEGE_OR_HIGHER", "probation_wage_percent": float("nan")}
        )


def test_probation_result_is_deterministic() -> None:
    payload = ProbationTermsInput(
        job_level=ProbationJobLevel.COLLEGE_OR_HIGHER,
        proposed_duration_value=90,
        proposed_duration_unit=ProbationDurationUnit.CALENDAR_DAYS,
        probation_wage_vnd=15_000_000,
        official_wage_vnd=20_000_000,
    )
    digests = {
        hashlib.sha256(
            calculate_probation_terms(payload).model_dump_json().encode("utf-8")
        ).hexdigest()
        for _ in range(10)
    }
    assert len(digests) == 1

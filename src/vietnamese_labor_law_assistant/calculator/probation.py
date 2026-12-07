"""Deterministic Articles 25 & 26 probation duration and minimum-wage evaluator."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .enums import (
    ProbationComplianceStatus,
    ProbationWageStatus,
    RuleSupportStatus,
)
from .errors import InvalidInputCombinationError
from .models import DISCLAIMER, ProbationTermsInput, ProbationTermsResult
from .rules import PROBATION_WAGE_RULE, select_probation_duration_rule

_UNIT_MISMATCH_ASSUMPTION = (
    "Đơn vị thời gian thử việc được cung cấp khác với đơn vị quy định tại Điều 25; "
    "hệ thống không tự quy đổi giữa ngày làm việc và ngày lịch."
)


def calculate_probation_terms(payload: ProbationTermsInput) -> ProbationTermsResult:
    """Evaluate statutory maximum probation duration (Art. 25) and 85% wage floor (Art. 26)."""
    if (payload.proposed_duration_value is None) != (payload.proposed_duration_unit is None):
        raise InvalidInputCombinationError(
            "proposed_duration_value and proposed_duration_unit must be supplied together"
        )
    if (payload.probation_wage_vnd is None) != (payload.official_wage_vnd is None):
        raise InvalidInputCombinationError(
            "probation_wage_vnd and official_wage_vnd must be supplied together"
        )
    if payload.probation_wage_vnd is not None and payload.probation_wage_percent is not None:
        raise InvalidInputCombinationError(
            "supply either VND wage pair or probation_wage_percent, not both"
        )

    duration_rule = select_probation_duration_rule(payload.job_level)
    assumptions = list(duration_rule.assumptions)
    legal_basis = list(duration_rule.legal_basis)
    support_status = RuleSupportStatus.SUPPORTED

    if payload.proposed_duration_value is None:
        duration_status = ProbationComplianceStatus.NOT_EVALUATED
    elif payload.proposed_duration_unit != duration_rule.unit:
        duration_status = ProbationComplianceStatus.UNIT_MISMATCH_REQUIRES_VERIFICATION
        support_status = RuleSupportStatus.INSUFFICIENT_INFORMATION
        assumptions.append(_UNIT_MISMATCH_ASSUMPTION)
    elif payload.proposed_duration_value < duration_rule.max_duration:
        duration_status = ProbationComplianceStatus.WITHIN_LIMIT
    elif payload.proposed_duration_value == duration_rule.max_duration:
        duration_status = ProbationComplianceStatus.AT_LIMIT
    else:
        duration_status = ProbationComplianceStatus.EXCEEDS_LIMIT

    computed_wage_percent: float | None = None
    minimum_probation_wage_vnd: int | None = None
    wage_rule_id: str | None = None

    if payload.probation_wage_vnd is not None and payload.official_wage_vnd is not None:
        lhs = payload.probation_wage_vnd * 100
        rhs = payload.official_wage_vnd * PROBATION_WAGE_RULE.minimum_wage_percent
        if lhs > rhs:
            wage_status = ProbationWageStatus.MEETS_MINIMUM
        elif lhs == rhs:
            wage_status = ProbationWageStatus.AT_MINIMUM
        else:
            wage_status = ProbationWageStatus.BELOW_MINIMUM
        minimum_probation_wage_vnd = (
            payload.official_wage_vnd * PROBATION_WAGE_RULE.minimum_wage_percent + 99
        ) // 100
        pct = (Decimal(payload.probation_wage_vnd) * Decimal("100")) / Decimal(
            payload.official_wage_vnd
        )
        computed_wage_percent = float(pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        wage_rule_id = PROBATION_WAGE_RULE.rule_id
        legal_basis.extend(PROBATION_WAGE_RULE.legal_basis)
    elif payload.probation_wage_percent is not None:
        pct = Decimal(str(payload.probation_wage_percent))
        min_pct = Decimal(PROBATION_WAGE_RULE.minimum_wage_percent)
        if pct > min_pct:
            wage_status = ProbationWageStatus.MEETS_MINIMUM
        elif pct == min_pct:
            wage_status = ProbationWageStatus.AT_MINIMUM
        else:
            wage_status = ProbationWageStatus.BELOW_MINIMUM
        computed_wage_percent = float(pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        wage_rule_id = PROBATION_WAGE_RULE.rule_id
        legal_basis.extend(PROBATION_WAGE_RULE.legal_basis)
    else:
        wage_status = ProbationWageStatus.NOT_EVALUATED

    return ProbationTermsResult(
        job_level=payload.job_level,
        max_probation_duration=duration_rule.max_duration,
        max_probation_unit=duration_rule.unit,
        proposed_duration_value=payload.proposed_duration_value,
        proposed_duration_unit=payload.proposed_duration_unit,
        duration_status=duration_status,
        minimum_wage_percent=PROBATION_WAGE_RULE.minimum_wage_percent,
        computed_wage_percent=computed_wage_percent,
        minimum_probation_wage_vnd=minimum_probation_wage_vnd,
        wage_status=wage_status,
        support_status=support_status,
        rule_id=duration_rule.rule_id,
        rule_version=duration_rule.rule_version,
        wage_rule_id=wage_rule_id,
        legal_basis=tuple(legal_basis),
        assumptions=tuple(dict.fromkeys(assumptions)),
        warning=DISCLAIMER,
    )

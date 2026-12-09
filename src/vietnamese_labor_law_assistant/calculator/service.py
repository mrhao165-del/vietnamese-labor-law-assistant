"""Small application service that keeps adapters independent from calculator functions."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from .contract_duration import calculate_contract_duration
from .enums import ContractDurationType
from .models import (
    ContractDurationInput,
    ContractDurationResult,
    NoticePeriodInput,
    NoticePeriodResult,
    ProbationTermsInput,
    ProbationTermsResult,
)
from .notice_period import calculate_notice_period
from .probation import calculate_probation_terms
from .rule_resolver import CalculatorProvisionSnapshot, CalculatorRuleResolver
from .rules import ContractDurationRule, NoticeRule, ProbationDurationRule, ProbationWageRule


class CalculatorService:
    """Stateless facade over deterministic calculator operations and v2 RuleResolver."""

    def __init__(self, rule_resolver: CalculatorRuleResolver | None = None) -> None:
        self.rule_resolver = CalculatorRuleResolver() if rule_resolver is None else rule_resolver

    def calculate_notice_period(self, payload: NoticePeriodInput) -> NoticePeriodResult:
        return calculate_notice_period(payload)

    def calculate_contract_duration(self, payload: ContractDurationInput) -> ContractDurationResult:
        return calculate_contract_duration(payload)

    def calculate_probation_terms(self, payload: ProbationTermsInput) -> ProbationTermsResult:
        return calculate_probation_terms(payload)

    def resolve_notice_rule(
        self,
        payload: NoticePeriodInput,
        *,
        as_of_date: date,
        active_provisions: Sequence[CalculatorProvisionSnapshot],
        require_explicit_provision_version_id: bool = False,
    ) -> NoticeRule:
        return self.rule_resolver.resolve_notice_rule(
            payload,
            as_of_date=as_of_date,
            active_provisions=active_provisions,
            require_explicit_provision_version_id=require_explicit_provision_version_id,
        )

    def resolve_contract_duration_rule(
        self,
        contract_type: ContractDurationType,
        *,
        as_of_date: date,
        active_provisions: Sequence[CalculatorProvisionSnapshot],
        require_explicit_provision_version_id: bool = False,
    ) -> ContractDurationRule:
        return self.rule_resolver.resolve_contract_duration_rule(
            contract_type,
            as_of_date=as_of_date,
            active_provisions=active_provisions,
            require_explicit_provision_version_id=require_explicit_provision_version_id,
        )

    def resolve_probation_rules(
        self,
        payload: ProbationTermsInput,
        *,
        as_of_date: date,
        active_provisions: Sequence[CalculatorProvisionSnapshot],
        require_explicit_provision_version_id: bool = False,
    ) -> tuple[ProbationDurationRule, ProbationWageRule | None]:
        return self.rule_resolver.resolve_probation_rules(
            payload,
            as_of_date=as_of_date,
            active_provisions=active_provisions,
            require_explicit_provision_version_id=require_explicit_provision_version_id,
        )

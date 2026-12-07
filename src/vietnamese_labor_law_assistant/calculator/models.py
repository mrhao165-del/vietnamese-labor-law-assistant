"""Pydantic domain contracts for deterministic legal calculations."""

from __future__ import annotations

import math
import re
from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .enums import (
    ContractDurationType,
    ContractLimitStatus,
    ContractType,
    DurationUnit,
    EmployeeRole,
    NoticeOutcome,
    NoticeSpecialCase,
    ProbationComplianceStatus,
    ProbationDurationUnit,
    ProbationJobLevel,
    ProbationWageStatus,
    RuleSupportStatus,
)

ISO_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DISCLAIMER = (
    "Kết quả chỉ có tính chất hỗ trợ tra cứu và không thay thế tư vấn pháp lý chuyên nghiệp."
)


class LegalBasis(BaseModel):
    """Allowlisted provenance for a rule selected from the local source snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: str
    document_name: str
    article: int = Field(gt=0)
    clause: int | None = Field(default=None, gt=0)
    point: str | None = None
    source_chunk_id: str
    source_label: str
    source_snapshot_date: str
    content_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    rule_version: str = Field(default="1.0.0", pattern=r"^\d+\.\d+\.\d+$")


class NoticePeriodInput(BaseModel):
    """Closed inputs for employee unilateral-termination notice calculation."""

    model_config = ConfigDict(extra="forbid")

    contract_type: ContractType | None = None
    special_case: NoticeSpecialCase = NoticeSpecialCase.NONE
    employee_role: EmployeeRole = EmployeeRole.STANDARD


class CalendarPeriod(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    years: int = Field(ge=0)
    months: int = Field(ge=0, le=11)
    days: int = Field(ge=0)


class ContractDurationInput(BaseModel):
    """Strict ISO-calendar-date inputs; datetime and locale strings are not accepted."""

    model_config = ConfigDict(extra="forbid")

    contract_type: ContractDurationType
    start_date: date
    end_date: date | None = None

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def require_iso_calendar_date(cls, value: object) -> object:
        if value is None:
            return value
        if not isinstance(value, str) or not ISO_DATE_PATTERN.fullmatch(value):
            raise ValueError("date must use YYYY-MM-DD")
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("date must be a valid ISO calendar date") from exc


class NoticePeriodResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: str = "employee_unilateral_termination"
    contract_type: ContractType | None
    special_case: NoticeSpecialCase
    employee_role: EmployeeRole
    outcome: NoticeOutcome
    notice_required: bool | None
    notice_days: int | None = Field(default=None, ge=0)
    unit: DurationUnit
    support_status: RuleSupportStatus
    rule_id: str | None
    legal_basis: tuple[LegalBasis, ...]
    assumptions: tuple[str, ...] = ()
    warning: str = DISCLAIMER


class ContractDurationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_type: ContractDurationType
    start_date: date
    end_date: date
    elapsed_days: int = Field(ge=0)
    calendar_period: CalendarPeriod
    maximum_allowed_months: int | None = Field(default=None, ge=0)
    maximum_allowed_end_date: date | None = None
    limit_status: ContractLimitStatus
    rule_id: str
    calculation_convention: str
    legal_basis: tuple[LegalBasis, ...]
    assumptions: tuple[str, ...] = ()
    warning: str = DISCLAIMER


def _reject_bool_numeric(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("boolean values are not accepted for numeric inputs")
    return value


class ProbationTermsInput(BaseModel):
    """Closed deterministic inputs for Articles 25 & 26 probation verification."""

    model_config = ConfigDict(extra="forbid")

    job_level: ProbationJobLevel
    proposed_duration_value: int | None = Field(default=None, gt=0, le=3650)
    proposed_duration_unit: ProbationDurationUnit | None = None
    probation_wage_vnd: int | None = Field(default=None, gt=0)
    official_wage_vnd: int | None = Field(default=None, gt=0)
    probation_wage_percent: float | None = Field(default=None, gt=0.0, le=1000.0)

    @field_validator(
        "proposed_duration_value",
        "probation_wage_vnd",
        "official_wage_vnd",
        "probation_wage_percent",
        mode="before",
    )
    @classmethod
    def reject_booleans(cls, value: object) -> object:
        return _reject_bool_numeric(value)

    @field_validator("probation_wage_percent")
    @classmethod
    def require_finite_percent(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("probation_wage_percent must be finite")
        return value


class ProbationTermsResult(BaseModel):
    """Source-backed Articles 25 & 26 probation limits and compliance result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: str = "probation_terms"
    job_level: ProbationJobLevel
    max_probation_duration: int = Field(gt=0)
    max_probation_unit: ProbationDurationUnit
    proposed_duration_value: int | None = Field(default=None, gt=0)
    proposed_duration_unit: ProbationDurationUnit | None = None
    duration_status: ProbationComplianceStatus
    minimum_wage_percent: int = 85
    computed_wage_percent: float | None = None
    minimum_probation_wage_vnd: int | None = None
    wage_status: ProbationWageStatus
    support_status: RuleSupportStatus
    rule_id: str
    rule_version: str = "1.0.0"
    wage_rule_id: str | None = None
    legal_basis: tuple[LegalBasis, ...]
    assumptions: tuple[str, ...] = ()
    warning: str = DISCLAIMER

"""Immutable source-backed rule registry; selection contains no legal text inference."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from .enums import (
    ContractDurationType,
    ContractType,
    DurationUnit,
    EmployeeRole,
    NoticeSpecialCase,
    ProbationDurationUnit,
    ProbationJobLevel,
    RuleSupportStatus,
)
from .errors import InvalidInputCombinationError, RuleNotFoundError
from .models import LegalBasis, NoticePeriodInput

SOURCE_CHUNK_ARTICLE_20 = "ll_d0c5f537983c0aad635529f412e426f5"
SOURCE_CHUNK_ARTICLE_25_1 = "ll_2b3bba91b4c4a9ce4d2b537ae3c939c1"
SOURCE_CHUNK_ARTICLE_25_2 = "ll_d2c1ebbda5fe10338e6a7e906891a94c"
SOURCE_CHUNK_ARTICLE_25_3 = "ll_841140438496ae53c44d57f327ada7fa"
SOURCE_CHUNK_ARTICLE_25_4 = "ll_3c1f3fbdd5d55bc9eed53940b2dee224"
SOURCE_CHUNK_ARTICLE_26 = "ll_72b73fd9ca58ebaafbee2d223a7f5875"
SOURCE_CHUNK_ARTICLE_35_NOTICE = "ll_6af59ba448952c1c927978713d34d984"
SOURCE_CHUNK_ARTICLE_35_NO_NOTICE = "ll_610e9077fc973dabc980978eb3f3da54"
SOURCE_CHUNK_ARTICLE_97_WAGE_DELAY = "ll_637097a07e629f3154a38864853c6790"
SOURCE_SNAPSHOT_DATE = "2026-07-10"

_CHUNK_SHA256: dict[str, str] = {
    SOURCE_CHUNK_ARTICLE_20: ("f48ab9ffee77e7c439dfd0ba82c2a9c6447a65aedbfc9c547168e9befe726647"),
    SOURCE_CHUNK_ARTICLE_25_1: ("f52b118175f9a46b341fd82bdee61c500d5559ba199e388f724911b9e7c00996"),
    SOURCE_CHUNK_ARTICLE_25_2: ("dfc1307a7176d9dcc234b685494a80c1630f3c7a1d203f0ae25f4d6dc6bed15c"),
    SOURCE_CHUNK_ARTICLE_25_3: ("8b7afcce077ace62e85e69836c22f74e8dc7b775dc8b43880498b78766cd3bfe"),
    SOURCE_CHUNK_ARTICLE_25_4: ("381fb144f3df890cae3e4608e94a0308dcf6bff17ad95788b0bb62fcf58943bb"),
    SOURCE_CHUNK_ARTICLE_26: ("79e7d41e013763cc49584ae983d5b221b6a3ff76ea754704359bb9c4e8d908fa"),
    SOURCE_CHUNK_ARTICLE_35_NOTICE: (
        "4eca02e1d518da815fc03a42b0bce261ca96a36d384651a00782074f6d4a6e71"
    ),
    SOURCE_CHUNK_ARTICLE_35_NO_NOTICE: (
        "7e7aab648068f8ad82bc75fa1aa74a65c1e88cee70ae2a54a4d662b1af0ca1fd"
    ),
    SOURCE_CHUNK_ARTICLE_97_WAGE_DELAY: (
        "b48e7c0f3102eb1b1f5d5ef99e1b16aaab29ad038b683a87b7827ad48116381b"
    ),
}

STANDARD_NOTICE_WARNING = (
    "Kết quả chỉ áp dụng cho người lao động đơn phương chấm dứt hợp đồng trong phạm vi "
    "source snapshot hiện có và không thay thế tư vấn pháp lý chuyên nghiệp."
)
WORKING_DAY_WARNING = (
    "03 ngày làm việc không được quy đổi sang ngày lịch và tool không tính ngày làm việc cuối "
    "do không có lịch nghỉ lễ trong phạm vi Week 8; kết quả không thay thế tư vấn pháp lý "
    "chuyên nghiệp."
)
EXTERNAL_REGULATION_WARNING = (
    "Thời hạn đối với ngành, nghề hoặc công việc đặc thù cần quy định của Chính phủ ngoài corpus; "
    "tool không suy đoán số ngày và không thay thế tư vấn pháp lý chuyên nghiệp."
)


def _basis(article: int, clause: int | None, point: str | None, source_chunk_id: str) -> LegalBasis:
    return LegalBasis(
        document_id="labor_law",
        document_name="labor_law",
        article=article,
        clause=clause,
        point=point,
        source_chunk_id=source_chunk_id,
        source_label="labor_law.docx",
        source_snapshot_date=SOURCE_SNAPSHOT_DATE,
        content_sha256=_CHUNK_SHA256[source_chunk_id],
        rule_version="1.0.0",
    )


@dataclass(frozen=True)
class ProbationDurationRule:
    rule_id: str
    job_level: ProbationJobLevel
    max_duration: int
    unit: ProbationDurationUnit
    legal_basis: tuple[LegalBasis, ...]
    assumptions: tuple[str, ...] = ()
    rule_version: str = "1.0.0"
    valid_from: date = date(2021, 1, 1)
    valid_to: date | None = None
    review_status: Literal["DRAFT", "REVIEWED_ACTIVE", "DEPRECATED"] = "REVIEWED_ACTIVE"


@dataclass(frozen=True)
class ProbationWageRule:
    rule_id: str
    minimum_wage_percent: int
    legal_basis: tuple[LegalBasis, ...]
    rule_version: str = "1.0.0"
    valid_from: date = date(2021, 1, 1)
    valid_to: date | None = None
    review_status: Literal["DRAFT", "REVIEWED_ACTIVE", "DEPRECATED"] = "REVIEWED_ACTIVE"


@dataclass(frozen=True)
class NoticeRule:
    rule_id: str
    contract_type: ContractType | None
    special_case: NoticeSpecialCase
    employee_role: EmployeeRole
    notice_required: bool
    notice_days: int | None
    unit: DurationUnit
    support_status: RuleSupportStatus
    legal_basis: tuple[LegalBasis, ...]
    warning: str
    assumptions: tuple[str, ...] = ()
    rule_version: str = "1.0.0"
    valid_from: date = date(2021, 1, 1)
    valid_to: date | None = None
    review_status: Literal["DRAFT", "REVIEWED_ACTIVE", "DEPRECATED"] = "REVIEWED_ACTIVE"


@dataclass(frozen=True)
class ContractDurationRule:
    rule_id: str
    contract_type: ContractDurationType
    maximum_allowed_months: int | None
    legal_basis: tuple[LegalBasis, ...]
    rule_version: str = "1.0.0"
    valid_from: date = date(2021, 1, 1)
    valid_to: date | None = None
    review_status: Literal["DRAFT", "REVIEWED_ACTIVE", "DEPRECATED"] = "REVIEWED_ACTIVE"


NOTICE_RULES: tuple[NoticeRule, ...] = (
    NoticeRule(
        "NOTICE_ART35_1_A_INDEFINITE",
        ContractType.INDEFINITE,
        NoticeSpecialCase.NONE,
        EmployeeRole.STANDARD,
        True,
        45,
        DurationUnit.CALENDAR_DAYS,
        RuleSupportStatus.SUPPORTED,
        (_basis(35, 1, "a", SOURCE_CHUNK_ARTICLE_35_NOTICE),),
        STANDARD_NOTICE_WARNING,
    ),
    NoticeRule(
        "NOTICE_ART35_1_B_FIXED_12_TO_36",
        ContractType.FIXED_TERM_12_TO_36_MONTHS,
        NoticeSpecialCase.NONE,
        EmployeeRole.STANDARD,
        True,
        30,
        DurationUnit.CALENDAR_DAYS,
        RuleSupportStatus.SUPPORTED,
        (_basis(35, 1, "b", SOURCE_CHUNK_ARTICLE_35_NOTICE),),
        STANDARD_NOTICE_WARNING,
    ),
    NoticeRule(
        "NOTICE_ART35_1_C_FIXED_UNDER_12",
        ContractType.FIXED_TERM_UNDER_12_MONTHS,
        NoticeSpecialCase.NONE,
        EmployeeRole.STANDARD,
        True,
        3,
        DurationUnit.WORKING_DAYS,
        RuleSupportStatus.SUPPORTED,
        (_basis(35, 1, "c", SOURCE_CHUNK_ARTICLE_35_NOTICE),),
        WORKING_DAY_WARNING,
    ),
    NoticeRule(
        "NOTICE_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL",
        None,
        NoticeSpecialCase.SPECIAL_OCCUPATION_EXTERNAL_REGULATION,
        EmployeeRole.SPECIAL_OCCUPATION,
        True,
        None,
        DurationUnit.CALENDAR_DAYS,
        RuleSupportStatus.EXTERNAL_REGULATION_REQUIRED,
        (_basis(35, 1, "d", SOURCE_CHUNK_ARTICLE_35_NOTICE),),
        EXTERNAL_REGULATION_WARNING,
        ("Cần đối chiếu quy định của Chính phủ không có trong corpus hiện tại.",),
    ),
    NoticeRule(
        "NOTICE_ART35_2_A_NO_AGREED_WORK",
        None,
        NoticeSpecialCase.WORK_OR_LOCATION_NOT_AS_AGREED,
        EmployeeRole.STANDARD,
        False,
        0,
        DurationUnit.NO_NOTICE,
        RuleSupportStatus.SUPPORTED,
        (_basis(35, 2, "a", SOURCE_CHUNK_ARTICLE_35_NO_NOTICE),),
        STANDARD_NOTICE_WARNING,
    ),
    NoticeRule(
        "NOTICE_ART35_2_B_UNPAID_OR_LATE_WAGES",
        None,
        NoticeSpecialCase.UNPAID_OR_LATE_WAGES,
        EmployeeRole.STANDARD,
        False,
        0,
        DurationUnit.NO_NOTICE,
        RuleSupportStatus.SUPPORTED,
        (
            _basis(35, 2, "b", SOURCE_CHUNK_ARTICLE_35_NO_NOTICE),
            LegalBasis(
                document_id="labor_law",
                document_name="labor_law",
                article=97,
                clause=4,
                point=None,
                source_chunk_id=SOURCE_CHUNK_ARTICLE_97_WAGE_DELAY,
                source_label="labor_law.docx",
                source_snapshot_date=SOURCE_SNAPSHOT_DATE,
                content_sha256=_CHUNK_SHA256[SOURCE_CHUNK_ARTICLE_97_WAGE_DELAY],
                rule_version="1.0.0",
            ),
        ),
        STANDARD_NOTICE_WARNING,
        (
            "Cần làm rõ liệu việc trả lương chậm có thuộc ngoại lệ bất khả kháng "
            "tại khoản 4 Điều 97 hay không.",
        ),
    ),
    NoticeRule(
        "NOTICE_ART35_2_C_MISTREATMENT_OR_FORCED_LABOR",
        None,
        NoticeSpecialCase.MISTREATMENT_OR_FORCED_LABOR,
        EmployeeRole.STANDARD,
        False,
        0,
        DurationUnit.NO_NOTICE,
        RuleSupportStatus.SUPPORTED,
        (_basis(35, 2, "c", SOURCE_CHUNK_ARTICLE_35_NO_NOTICE),),
        STANDARD_NOTICE_WARNING,
    ),
    NoticeRule(
        "NOTICE_ART35_2_D_WORKPLACE_SEXUAL_HARASSMENT",
        None,
        NoticeSpecialCase.WORKPLACE_SEXUAL_HARASSMENT,
        EmployeeRole.STANDARD,
        False,
        0,
        DurationUnit.NO_NOTICE,
        RuleSupportStatus.SUPPORTED,
        (_basis(35, 2, "d", SOURCE_CHUNK_ARTICLE_35_NO_NOTICE),),
        STANDARD_NOTICE_WARNING,
    ),
    NoticeRule(
        "NOTICE_ART35_2_DD_PREGNANT_MEDICAL",
        None,
        NoticeSpecialCase.PREGNANT_WORKER_MEDICAL_CERTIFICATION,
        EmployeeRole.STANDARD,
        False,
        0,
        DurationUnit.NO_NOTICE,
        RuleSupportStatus.SUPPORTED,
        (_basis(35, 2, "đ", SOURCE_CHUNK_ARTICLE_35_NO_NOTICE),),
        STANDARD_NOTICE_WARNING,
    ),
    NoticeRule(
        "NOTICE_ART35_2_E_RETIREMENT_AGE",
        None,
        NoticeSpecialCase.RETIREMENT_AGE_MET,
        EmployeeRole.STANDARD,
        False,
        0,
        DurationUnit.NO_NOTICE,
        RuleSupportStatus.SUPPORTED,
        (_basis(35, 2, "e", SOURCE_CHUNK_ARTICLE_35_NO_NOTICE),),
        STANDARD_NOTICE_WARNING,
    ),
    NoticeRule(
        "NOTICE_ART35_2_G_DISHONEST_INFORMATION",
        None,
        NoticeSpecialCase.EMPLOYER_DISHONEST_INFORMATION,
        EmployeeRole.STANDARD,
        False,
        0,
        DurationUnit.NO_NOTICE,
        RuleSupportStatus.SUPPORTED,
        (_basis(35, 2, "g", SOURCE_CHUNK_ARTICLE_35_NO_NOTICE),),
        STANDARD_NOTICE_WARNING,
    ),
)

DURATION_RULES: tuple[ContractDurationRule, ...] = (
    ContractDurationRule(
        "CONTRACT_ART20_1_A_INDEFINITE",
        ContractDurationType.INDEFINITE,
        None,
        (_basis(20, 1, "a", SOURCE_CHUNK_ARTICLE_20),),
    ),
    ContractDurationRule(
        "CONTRACT_ART20_1_B_FIXED_MAX_36_MONTHS",
        ContractDurationType.FIXED_TERM,
        36,
        (_basis(20, 1, "b", SOURCE_CHUNK_ARTICLE_20),),
    ),
)


def select_notice_rule(payload: NoticePeriodInput) -> NoticeRule:
    """Select one exact immutable notice rule without interpreting free-form scenarios."""
    if (
        payload.special_case == NoticeSpecialCase.SPECIAL_OCCUPATION_EXTERNAL_REGULATION
        and payload.employee_role != EmployeeRole.SPECIAL_OCCUPATION
    ):
        raise InvalidInputCombinationError("special occupation requires SPECIAL_OCCUPATION role")
    if (
        payload.special_case != NoticeSpecialCase.SPECIAL_OCCUPATION_EXTERNAL_REGULATION
        and payload.employee_role != EmployeeRole.STANDARD
    ):
        raise InvalidInputCombinationError("standard scope requires STANDARD role")
    for rule in NOTICE_RULES:
        if (
            rule.special_case == payload.special_case
            and rule.employee_role == payload.employee_role
            and (
                rule.contract_type is None
                or (
                    payload.contract_type is not None
                    and rule.contract_type == payload.contract_type
                )
            )
        ):
            return rule
    raise RuleNotFoundError("no notice-period rule matches the validated inputs")


def select_contract_duration_rule(contract_type: ContractDurationType) -> ContractDurationRule:
    for rule in DURATION_RULES:
        if rule.contract_type == contract_type:
            return rule
    raise RuleNotFoundError("no contract-duration rule matches the validated inputs")


PROBATION_DURATION_RULES: tuple[ProbationDurationRule, ...] = (
    ProbationDurationRule(
        "PROBATION_ART25_1_ENTERPRISE_MANAGER",
        ProbationJobLevel.ENTERPRISE_MANAGER,
        180,
        ProbationDurationUnit.CALENDAR_DAYS,
        (_basis(25, 1, None, SOURCE_CHUNK_ARTICLE_25_1),),
        assumptions=(
            "Đối với công việc của người quản lý doanh nghiệp cần đối chiếu thêm định nghĩa tại "
            "Luật Doanh nghiệp / Luật Quản lý, sử dụng vốn nhà nước ngoài snapshot hiện tại.",
        ),
    ),
    ProbationDurationRule(
        "PROBATION_ART25_2_COLLEGE_OR_HIGHER",
        ProbationJobLevel.COLLEGE_OR_HIGHER,
        60,
        ProbationDurationUnit.CALENDAR_DAYS,
        (_basis(25, 2, None, SOURCE_CHUNK_ARTICLE_25_2),),
    ),
    ProbationDurationRule(
        "PROBATION_ART25_3_INTERMEDIATE_OR_TECHNICAL",
        ProbationJobLevel.INTERMEDIATE_OR_TECHNICAL,
        30,
        ProbationDurationUnit.CALENDAR_DAYS,
        (_basis(25, 3, None, SOURCE_CHUNK_ARTICLE_25_3),),
    ),
    ProbationDurationRule(
        "PROBATION_ART25_4_OTHER_WORK",
        ProbationJobLevel.OTHER_WORK,
        6,
        ProbationDurationUnit.WORKING_DAYS,
        (_basis(25, 4, None, SOURCE_CHUNK_ARTICLE_25_4),),
        assumptions=(
            "06 ngày làm việc theo khoản 4 Điều 25 không được tự quy đổi sang ngày lịch.",
        ),
    ),
)

PROBATION_WAGE_RULE = ProbationWageRule(
    "PROBATION_ART26_MIN_85_PERCENT",
    85,
    (_basis(26, None, None, SOURCE_CHUNK_ARTICLE_26),),
)


def select_probation_duration_rule(job_level: ProbationJobLevel) -> ProbationDurationRule:
    for rule in PROBATION_DURATION_RULES:
        if rule.job_level == job_level:
            return rule
    raise RuleNotFoundError("no probation duration rule matches the validated job level")

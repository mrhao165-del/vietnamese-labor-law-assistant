"""Immutable, version-ready Week-6 DecisionRule contracts and canonical 16-rule matrix."""

from __future__ import annotations

import math
from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    FACT_KEY_PATTERN,
    SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,
    SOURCE_CHUNK_ARTICLE_97_CLAUSE_4,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode

DEFAULT_DOCUMENT_ID = "labor_law"
DEFAULT_DOCUMENT_VERSION_ID = "labor_law@snapshot-2026-07-10"
DEFAULT_SOURCE_SNAPSHOT_DATE = date(2026, 7, 10)

SHA256_ARTICLE_20_CLAUSE_1 = "f48ab9ffee77e7c439dfd0ba82c2a9c6447a65aedbfc9c547168e9befe726647"
SHA256_ARTICLE_35_CLAUSE_1 = "4eca02e1d518da815fc03a42b0bce261ca96a36d384651a00782074f6d4a6e71"
SHA256_ARTICLE_35_CLAUSE_2 = "7e7aab648068f8ad82bc75fa1aa74a65c1e88cee70ae2a54a4d662b1af0ca1fd"
SHA256_ARTICLE_97_CLAUSE_4 = "b48e7c0f3102eb1b1f5d5ef99e1b16aaab29ad038b683a87b7827ad48116381b"

ConditionOperator = Literal["eq", "ne", "in", "lt", "lte", "gt", "gte", "exists", "absent"]
ConditionScalar = str | int | float | bool


class _StrictRuleModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RuleReviewStatus(StrEnum):
    """Lifecycle review state preventing unreviewed or deprecated rules from executing."""

    DRAFT = "DRAFT"
    REVIEWED_ACTIVE = "REVIEWED_ACTIVE"
    DEPRECATED = "DEPRECATED"


class ConclusionStrength(StrEnum):
    """Explicit qualification ceiling aligned with UNVERIFIED user facts in v1.2."""

    CONDITIONAL_SUPPORTED = "CONDITIONAL_SUPPORTED"
    QUALIFIED_EXCEPTION = "QUALIFIED_EXCEPTION"
    EXTERNAL_REGULATION_REQUIRED = "EXTERNAL_REGULATION_REQUIRED"
    INSUFFICIENT_FACTS = "INSUFFICIENT_FACTS"
    UNSUPPORTED_SCOPE = "UNSUPPORTED_SCOPE"


class VersionedLegalBasis(_StrictRuleModel):
    """Canonical law anchor carrying SHA-256 content checksum and v2.0 version hooks."""

    document_id: str = Field(default=DEFAULT_DOCUMENT_ID, min_length=1, max_length=80)
    document_version_id: str = Field(
        default=DEFAULT_DOCUMENT_VERSION_ID, min_length=1, max_length=120
    )
    provision_version_id: str | None = Field(default=None, min_length=1, max_length=160)
    article: int = Field(gt=0)
    clause: int | None = Field(default=None, gt=0)
    point: str | None = None
    source_chunk_id: str = Field(min_length=1, max_length=120)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_snapshot_date: date = DEFAULT_SOURCE_SNAPSHOT_DATE

    @field_validator("point")
    @classmethod
    def reject_blank_point(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("point must not be blank when provided")
        return value


def _is_finite_scalar(value: ConditionScalar) -> bool:
    return not (isinstance(value, float) and not math.isfinite(value))


class RuleCondition(_StrictRuleModel):
    """Single deterministic predicate evaluated against explicit case/calculator context."""

    fact_key: str = Field(pattern=FACT_KEY_PATTERN)
    operator: ConditionOperator
    expected: ConditionScalar | tuple[ConditionScalar, ...] | None = None
    require_explicit: bool = True

    @model_validator(mode="after")
    def validate_operator_and_expected(self) -> RuleCondition:
        """Ensure expected matches the operator kind and excludes non-finite floats."""
        exp = self.expected
        if isinstance(exp, tuple):
            if any(not _is_finite_scalar(item) for item in exp):
                raise ValueError("expected tuple must contain only finite scalars")
        elif exp is not None and not _is_finite_scalar(exp):
            raise ValueError("expected float must be finite")

        if self.operator in {"exists", "absent"}:
            if exp is not None:
                raise ValueError(f"operator {self.operator!r} requires expected=None")
        elif self.operator == "in":
            if not isinstance(exp, tuple) or not exp:
                raise ValueError("operator 'in' requires a non-empty tuple of scalars")
        elif self.operator in {"lt", "lte", "gt", "gte"}:
            if isinstance(exp, bool) or not isinstance(exp, (int, float)):
                raise ValueError(f"operator {self.operator!r} requires a numeric scalar")
        else:
            if exp is None or isinstance(exp, tuple):
                raise ValueError(f"operator {self.operator!r} requires a single scalar")
        return self


class DecisionRule(_StrictRuleModel):
    """Immutable pure-Python legal application rule backed by verified SHA-256 provenance."""

    rule_id: str = Field(pattern=r"^DS_[A-Z0-9_]{2,77}$")
    rule_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    issue_code: IssueCode
    conditions: tuple[RuleCondition, ...] = Field(min_length=1)
    required_facts: tuple[str, ...] = ()
    outcome_code: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,79}$")
    outcome_summary_vi: str = Field(min_length=1, max_length=1000)
    default_strength: ConclusionStrength
    caveats_vi: tuple[str, ...] = ()
    default_assumptions_vi: tuple[str, ...] = ()
    legal_basis: tuple[VersionedLegalBasis, ...] = Field(min_length=1)
    expected_calculator_rule_id: str | None = Field(default=None, min_length=1, max_length=120)
    valid_from: date | None = None
    valid_to: date | None = None
    review_status: RuleReviewStatus

    @field_validator("outcome_summary_vi")
    @classmethod
    def require_non_blank_summary(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("outcome_summary_vi must not be blank")
        return stripped

    @model_validator(mode="after")
    def validate_rule_invariants(self) -> DecisionRule:
        """Validate temporal half-open intervals and required_facts uniqueness."""
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_to <= self.valid_from
        ):
            raise ValueError("valid_to must be strictly after valid_from")
        if len(set(self.required_facts)) != len(self.required_facts):
            raise ValueError("required_facts must not contain duplicates")
        return self


def _windows_overlap(
    start_a: date | None,
    end_a: date | None,
    start_b: date | None,
    end_b: date | None,
) -> bool:
    if end_a is not None and start_b is not None and end_a <= start_b:
        return False
    if end_b is not None and start_a is not None and end_b <= start_a:
        return False
    return True


class DecisionRuleRegistry(_StrictRuleModel):
    """Closed catalog of immutable DecisionRules indexed by rule_id and version."""

    version: str = Field(default="v1.2", min_length=1)
    rules: tuple[DecisionRule, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_rules(self) -> DecisionRuleRegistry:
        """Prevent duplicate rule_version tuples and overlapping active windows."""
        seen_versions: set[tuple[str, str]] = set()
        active_by_id: dict[str, list[DecisionRule]] = {}
        for rule in self.rules:
            key = (rule.rule_id, rule.rule_version)
            if key in seen_versions:
                raise ValueError(f"duplicate rule version: {rule.rule_id}@{rule.rule_version}")
            seen_versions.add(key)
            if rule.review_status is RuleReviewStatus.REVIEWED_ACTIVE:
                for prev in active_by_id.get(rule.rule_id, []):
                    if _windows_overlap(
                        prev.valid_from, prev.valid_to, rule.valid_from, rule.valid_to
                    ):
                        raise ValueError(
                            f"overlapping REVIEWED_ACTIVE windows for rule_id={rule.rule_id}"
                        )
                active_by_id.setdefault(rule.rule_id, []).append(rule)
        return self

    def active_rules(self, issue_code: IssueCode | None = None) -> tuple[DecisionRule, ...]:
        """Return only REVIEWED_ACTIVE rules, optionally filtered by IssueCode."""
        return tuple(
            rule
            for rule in self.rules
            if rule.review_status is RuleReviewStatus.REVIEWED_ACTIVE
            and (issue_code is None or rule.issue_code is issue_code)
        )

    def get(self, rule_id: str, rule_version: str | None = None) -> DecisionRule:
        """Return the matching DecisionRule by ID (and optional semver)."""
        for rule in self.rules:
            if rule.rule_id == rule_id and (
                rule_version is None or rule.rule_version == rule_version
            ):
                return rule
        raise KeyError(rule_id if rule_version is None else f"{rule_id}@{rule_version}")


def _basis_art20_1(point: Literal["a", "b"]) -> VersionedLegalBasis:
    return VersionedLegalBasis(
        article=20,
        clause=1,
        point=point,
        source_chunk_id=SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
        content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
    )


def _basis_art35_1(point: Literal["a", "b", "c", "d"]) -> VersionedLegalBasis:
    return VersionedLegalBasis(
        article=35,
        clause=1,
        point=point,
        source_chunk_id=SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
    )


def _basis_art35_2(point: Literal["a", "b", "c", "d", "đ", "e", "g"]) -> VersionedLegalBasis:
    return VersionedLegalBasis(
        article=35,
        clause=2,
        point=point,
        source_chunk_id=SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,
        content_sha256=SHA256_ARTICLE_35_CLAUSE_2,
    )


def _basis_art97_4() -> VersionedLegalBasis:
    return VersionedLegalBasis(
        article=97,
        clause=4,
        point=None,
        source_chunk_id=SOURCE_CHUNK_ARTICLE_97_CLAUSE_4,
        content_sha256=SHA256_ARTICLE_97_CLAUSE_4,
    )


_COND_STANDARD_ROLE = RuleCondition(
    fact_key="EFFECTIVE_SPECIAL_OCCUPATION",
    operator="eq",
    expected=False,
)


DEFAULT_DECISION_RULES: tuple[DecisionRule, ...] = (
    # --- CONTRACT_TERM (Điều 20 Khoản 1 điểm a, b) ---
    DecisionRule(
        rule_id="DS_ART20_1_A_INDEFINITE",
        rule_version="1.0.0",
        issue_code=IssueCode.CONTRACT_TERM,
        conditions=(
            RuleCondition(fact_key="CONTRACT_DURATION_KIND", operator="eq", expected="INDEFINITE"),
        ),
        required_facts=("CONTRACT_TYPE", "CONTRACT_START_DATE"),
        outcome_code="CONTRACT_TERM_INDEFINITE_VALID",
        outcome_summary_vi=(
            "Nếu các tình tiết bạn nêu là chính xác, hợp đồng lao động không xác định thời hạn "
            "phù hợp với quy định tại điểm a khoản 1 Điều 20 Bộ luật Lao động 2019 (hai bên "
            "không xác định thời hạn, thời điểm chấm dứt hiệu lực)."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=(
            "Kết quả áp dụng quy tắc chỉ căn cứ trên tình tiết người dùng tự khai báo và không "
            "thay thế thẩm định hồ sơ hợp đồng thực tế.",
        ),
        legal_basis=(_basis_art20_1("a"),),
        expected_calculator_rule_id=None,
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART20_1_B_FIXED_WITHIN_LIMIT",
        rule_version="1.0.0",
        issue_code=IssueCode.CONTRACT_TERM,
        conditions=(
            RuleCondition(fact_key="CONTRACT_DURATION_KIND", operator="eq", expected="FIXED_TERM"),
            RuleCondition(
                fact_key="CALC_DURATION_LIMIT_STATUS",
                operator="eq",
                expected="WITHIN_LIMIT",
            ),
        ),
        required_facts=("CONTRACT_TYPE", "CONTRACT_START_DATE", "CONTRACT_END_DATE"),
        outcome_code="CONTRACT_TERM_FIXED_WITHIN_36_MONTHS",
        outcome_summary_vi=(
            "Nếu các mốc ngày bạn nêu là chính xác, thời hạn hợp đồng xác định thời hạn nằm "
            "dưới trần tối đa 36 tháng theo điểm b khoản 1 Điều 20 Bộ luật Lao động 2019."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=(
            "Phép tính thời hạn căn cứ quy ước dương lịch của công cụ calculator; các quy định "
            "liên quan về gia hạn hoặc ký lại hợp đồng cần đối chiếu thêm theo hoàn cảnh cụ thể.",
        ),
        legal_basis=(_basis_art20_1("b"),),
        expected_calculator_rule_id="CONTRACT_ART20_1_B_FIXED_MAX_36_MONTHS",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART20_1_B_FIXED_AT_LIMIT",
        rule_version="1.0.0",
        issue_code=IssueCode.CONTRACT_TERM,
        conditions=(
            RuleCondition(fact_key="CONTRACT_DURATION_KIND", operator="eq", expected="FIXED_TERM"),
            RuleCondition(
                fact_key="CALC_DURATION_LIMIT_STATUS",
                operator="eq",
                expected="AT_LIMIT",
            ),
        ),
        required_facts=("CONTRACT_TYPE", "CONTRACT_START_DATE", "CONTRACT_END_DATE"),
        outcome_code="CONTRACT_TERM_FIXED_AT_36_MONTH_LIMIT",
        outcome_summary_vi=(
            "Nếu các mốc ngày bạn nêu là chính xác, thời hạn hợp đồng xác định thời hạn chạm "
            "đúng mốc tối đa 36 tháng theo điểm b khoản 1 Điều 20 Bộ luật Lao động 2019."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=(
            "Vì thời hạn chạm đúng giới hạn 36 tháng, cách tính ngày có hiệu lực/ngày kết thúc "
            "bao gồm hay không bao gồm ngày biên trên hợp đồng gốc cần được rà soát kỹ.",
        ),
        legal_basis=(_basis_art20_1("b"),),
        expected_calculator_rule_id="CONTRACT_ART20_1_B_FIXED_MAX_36_MONTHS",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART20_1_B_FIXED_EXCEEDS_LIMIT",
        rule_version="1.0.0",
        issue_code=IssueCode.CONTRACT_TERM,
        conditions=(
            RuleCondition(fact_key="CONTRACT_DURATION_KIND", operator="eq", expected="FIXED_TERM"),
            RuleCondition(
                fact_key="CALC_DURATION_LIMIT_STATUS",
                operator="eq",
                expected="EXCEEDS_LIMIT",
            ),
        ),
        required_facts=("CONTRACT_TYPE", "CONTRACT_START_DATE", "CONTRACT_END_DATE"),
        outcome_code="CONTRACT_TERM_FIXED_EXCEEDS_36_MONTHS",
        outcome_summary_vi=(
            "Nếu các mốc ngày bạn nêu là chính xác, khoảng thời gian ghi nhận vượt quá giới hạn "
            "tối đa 36 tháng đối với hợp đồng lao động xác định thời hạn tại điểm b khoản 1 "
            "Điều 20 Bộ luật Lao động 2019."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=(
            "Hệ quả pháp lý cụ thể đối với điều khoản thời hạn vượt trần 36 tháng phụ thuộc "
            "nội dung hợp đồng và thẩm quyền giải quyết tranh chấp, cần tham vấn chuyên môn.",
        ),
        legal_basis=(_basis_art20_1("b"),),
        expected_calculator_rule_id="CONTRACT_ART20_1_B_FIXED_MAX_36_MONTHS",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    # --- EMPLOYEE_UNILATERAL_TERMINATION (Điều 35 Khoản 1 điểm a, b, c, d) ---
    DecisionRule(
        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(fact_key="TERMINATION_SPECIAL_CASE", operator="eq", expected="NONE"),
            RuleCondition(fact_key="CONTRACT_NOTICE_BUCKET", operator="eq", expected="INDEFINITE"),
        ),
        required_facts=("CONTRACT_TYPE",),
        outcome_code="NOTICE_REQUIRED_45_CALENDAR_DAYS",
        outcome_summary_vi=(
            "Nếu hợp đồng là không xác định thời hạn và không thuộc trường hợp đặc biệt tại "
            "khoản 2 Điều 35 hay ngành nghề đặc thù, người lao động phải báo trước ít nhất "
            "45 ngày theo điểm a khoản 1 Điều 35."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=(
            "Áp dụng với giả định vị trí công việc không thuộc danh mục ngành, nghề, công việc "
            "đặc thù theo quy định riêng của Chính phủ.",
        ),
        legal_basis=(_basis_art35_1("a"),),
        expected_calculator_rule_id="NOTICE_ART35_1_A_INDEFINITE",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_1_B_FIXED_12_36_NOTICE_30D",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(fact_key="TERMINATION_SPECIAL_CASE", operator="eq", expected="NONE"),
            RuleCondition(
                fact_key="CONTRACT_NOTICE_BUCKET",
                operator="eq",
                expected="FIXED_TERM_12_TO_36_MONTHS",
            ),
        ),
        required_facts=("CONTRACT_TYPE",),
        outcome_code="NOTICE_REQUIRED_30_CALENDAR_DAYS",
        outcome_summary_vi=(
            "Nếu hợp đồng xác định thời hạn từ 12 tháng đến 36 tháng và không thuộc trường hợp "
            "đặc biệt, người lao động phải báo trước ít nhất 30 ngày theo điểm b khoản 1 Điều 35."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=(
            "Áp dụng với giả định vị trí công việc không thuộc ngành, nghề, công việc đặc thù.",
        ),
        legal_basis=(_basis_art35_1("b"),),
        expected_calculator_rule_id="NOTICE_ART35_1_B_FIXED_12_TO_36",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_1_C_FIXED_UNDER_12_NOTICE_3WD",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(fact_key="TERMINATION_SPECIAL_CASE", operator="eq", expected="NONE"),
            RuleCondition(
                fact_key="CONTRACT_NOTICE_BUCKET",
                operator="eq",
                expected="FIXED_TERM_UNDER_12_MONTHS",
            ),
        ),
        required_facts=("CONTRACT_TYPE",),
        outcome_code="NOTICE_REQUIRED_3_WORKING_DAYS",
        outcome_summary_vi=(
            "Nếu hợp đồng xác định thời hạn dưới 12 tháng và không thuộc trường hợp đặc biệt, "
            "người lao động phải báo trước ít nhất 03 ngày làm việc theo điểm c khoản 1 Điều 35."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=(
            "03 ngày làm việc không được tự quy đổi sang ngày lịch; cần tính theo lịch làm việc "
            "và ngày nghỉ lễ thực tế tại đơn vị.",
        ),
        legal_basis=(_basis_art35_1("c"),),
        expected_calculator_rule_id="NOTICE_ART35_1_C_FIXED_UNDER_12",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            RuleCondition(fact_key="EFFECTIVE_SPECIAL_OCCUPATION", operator="eq", expected=True),
        ),
        required_facts=("EMPLOYEE_ROLE",),
        outcome_code="NOTICE_PERIOD_EXTERNAL_REGULATION_REQUIRED",
        outcome_summary_vi=(
            "Với ngành, nghề hoặc công việc đặc thù, thời hạn báo trước thực hiện theo quy định "
            "riêng của Chính phủ theo điểm d khoản 1 Điều 35; văn bản nghị định chi tiết nằm "
            "ngoài phạm vi dữ liệu luật hiện tại."
        ),
        default_strength=ConclusionStrength.EXTERNAL_REGULATION_REQUIRED,
        caveats_vi=(
            "Hệ thống không suy đoán số ngày báo trước khi chưa có văn bản quy định chi tiết "
            "của Chính phủ trong cơ sở dữ liệu canonical.",
        ),
        legal_basis=(_basis_art35_1("d"),),
        expected_calculator_rule_id="NOTICE_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    # --- EMPLOYEE_UNILATERAL_TERMINATION (Điều 35 Khoản 2 + Điều 97 Khoản 4) ---
    DecisionRule(
        rule_id="DS_ART35_2_A_WORK_OR_LOCATION_NOT_AS_AGREED",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(
                fact_key="TERMINATION_SPECIAL_CASE",
                operator="eq",
                expected="WORK_OR_LOCATION_NOT_AS_AGREED",
            ),
        ),
        required_facts=("TERMINATION_SPECIAL_CASE",),
        outcome_code="NO_NOTICE_WORK_OR_LOCATION_NOT_AS_AGREED",
        outcome_summary_vi=(
            "Nếu người lao động không được bố trí đúng công việc, địa điểm hoặc không được bảo "
            "đảm điều kiện làm việc theo thỏa thuận (và không thuộc trường hợp điều chuyển tạm "
            "thời theo Điều 29), người lao động có quyền đơn phương chấm dứt không cần báo trước "
            "theo điểm a khoản 2 Điều 35."
        ),
        default_strength=ConclusionStrength.QUALIFIED_EXCEPTION,
        caveats_vi=(
            "Cần đối chiếu thêm xem người sử dụng lao động có áp dụng điều chuyển tạm thời hợp "
            "lệ theo Điều 29 (ngoài phạm vi dữ liệu đang truy xuất) hay không.",
        ),
        legal_basis=(_basis_art35_2("a"),),
        expected_calculator_rule_id="NOTICE_ART35_2_A_NO_AGREED_WORK",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_2_B_UNPAID_WAGES_NO_FORCE_MAJEURE",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(
                fact_key="TERMINATION_SPECIAL_CASE",
                operator="eq",
                expected="UNPAID_OR_LATE_WAGES",
            ),
            RuleCondition(
                fact_key="FORCE_MAJEURE_WAGE_DELAY",
                operator="eq",
                expected=False,
            ),
        ),
        required_facts=("TERMINATION_SPECIAL_CASE", "FORCE_MAJEURE_WAGE_DELAY"),
        outcome_code="NO_NOTICE_UNPAID_WAGES_CONFIRMED",
        outcome_summary_vi=(
            "Nếu người lao động không được trả đủ hoặc trả lương không đúng thời hạn và việc "
            "chậm trả không thuộc ngoại lệ bất khả kháng tại khoản 4 Điều 97, người lao động "
            "có quyền đơn phương chấm dứt không cần báo trước theo điểm b khoản 2 Điều 35."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=(
            "Cần lưu giữ chứng cứ bảng lương, sao kê hoặc thông báo trả lương chậm để chứng minh "
            "tình trạng trả lương không đúng hạn.",
        ),
        legal_basis=(_basis_art35_2("b"), _basis_art97_4()),
        expected_calculator_rule_id="NOTICE_ART35_2_B_UNPAID_OR_LATE_WAGES",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_2_B_UNPAID_WAGES_FORCE_MAJEURE_EXCEPTION",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(
                fact_key="TERMINATION_SPECIAL_CASE",
                operator="eq",
                expected="UNPAID_OR_LATE_WAGES",
            ),
            RuleCondition(
                fact_key="FORCE_MAJEURE_WAGE_DELAY",
                operator="eq",
                expected=True,
            ),
        ),
        required_facts=("TERMINATION_SPECIAL_CASE", "FORCE_MAJEURE_WAGE_DELAY"),
        outcome_code="UNPAID_WAGES_SUBJECT_TO_ART97_4_FORCE_MAJEURE",
        outcome_summary_vi=(
            "Do có yếu tố lý do bất khả kháng, quyền nghỉ ngay không báo trước theo điểm b "
            "khoản 2 Điều 35 chịu sự điều chỉnh của ngoại lệ tại khoản 4 Điều 97: người sử dụng "
            "lao động đã tìm mọi biện pháp khắc phục thì không được trả chậm quá 30 ngày, và "
            "nếu chậm từ 15 ngày trở lên phải đền bù ít nhất bằng tiền lãi kỳ hạn 01 tháng."
        ),
        default_strength=ConclusionStrength.QUALIFIED_EXCEPTION,
        caveats_vi=(
            "Công cụ calculator Điều 35 không tự đánh giá ngoại lệ Điều 97.4; nếu việc chậm "
            "lương thỏa mãn đầy đủ điều kiện khoản 4 Điều 97 (bất khả kháng, đã khắc phục tối "
            "đa, chưa quá 30 ngày) thì không mặc nhiên được nghỉ không báo trước.",
        ),
        legal_basis=(_basis_art35_2("b"), _basis_art97_4()),
        expected_calculator_rule_id="NOTICE_ART35_2_B_UNPAID_OR_LATE_WAGES",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_2_C_MISTREATMENT_OR_FORCED_LABOR",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(
                fact_key="TERMINATION_SPECIAL_CASE",
                operator="eq",
                expected="MISTREATMENT_OR_FORCED_LABOR",
            ),
        ),
        required_facts=("TERMINATION_SPECIAL_CASE",),
        outcome_code="NO_NOTICE_MISTREATMENT_OR_FORCED_LABOR",
        outcome_summary_vi=(
            "Nếu người lao động bị ngược đãi, đánh đập, nhục mạ hoặc cưỡng bức lao động theo "
            "điểm c khoản 2 Điều 35, người lao động có quyền đơn phương chấm dứt hợp đồng lao "
            "động không cần báo trước."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=(
            "Cần bảo đảm chứng cứ khách quan về hành vi vi phạm khi phát sinh tranh chấp.",
        ),
        legal_basis=(_basis_art35_2("c"),),
        expected_calculator_rule_id="NOTICE_ART35_2_C_MISTREATMENT_OR_FORCED_LABOR",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_2_D_WORKPLACE_SEXUAL_HARASSMENT",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(
                fact_key="TERMINATION_SPECIAL_CASE",
                operator="eq",
                expected="WORKPLACE_SEXUAL_HARASSMENT",
            ),
        ),
        required_facts=("TERMINATION_SPECIAL_CASE",),
        outcome_code="NO_NOTICE_WORKPLACE_SEXUAL_HARASSMENT",
        outcome_summary_vi=(
            "Nếu người lao động bị quấy rối tình dục tại nơi làm việc theo điểm d khoản 2 Điều "
            "35, người lao động có quyền đơn phương chấm dứt hợp đồng không cần báo trước."
        ),
        default_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        caveats_vi=("Cần lưu giữ tài liệu, tin nhắn hoặc biên bản xác nhận liên quan làm căn cứ.",),
        legal_basis=(_basis_art35_2("d"),),
        expected_calculator_rule_id="NOTICE_ART35_2_D_WORKPLACE_SEXUAL_HARASSMENT",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_2_DD_PREGNANT_MEDICAL",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(
                fact_key="TERMINATION_SPECIAL_CASE",
                operator="eq",
                expected="PREGNANT_WORKER_MEDICAL_CERTIFICATION",
            ),
        ),
        required_facts=("TERMINATION_SPECIAL_CASE",),
        outcome_code="NO_NOTICE_PREGNANT_MEDICAL_QUALIFIED",
        outcome_summary_vi=(
            "Lao động nữ mang thai phải nghỉ việc theo quy định tại khoản 1 Điều 138 có quyền "
            "đơn phương chấm dứt hợp đồng không cần báo trước theo điểm đ khoản 2 Điều 35."
        ),
        default_strength=ConclusionStrength.QUALIFIED_EXCEPTION,
        caveats_vi=(
            "Cần có xác nhận của cơ sở khám bệnh, chữa bệnh có thẩm quyền theo khoản 1 Điều 138 "
            "(chỉ định công việc ảnh hưởng xấu tới thai nhi).",
        ),
        legal_basis=(_basis_art35_2("đ"),),
        expected_calculator_rule_id="NOTICE_ART35_2_DD_PREGNANT_MEDICAL",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_2_E_RETIREMENT_AGE",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(
                fact_key="TERMINATION_SPECIAL_CASE",
                operator="eq",
                expected="RETIREMENT_AGE_MET",
            ),
        ),
        required_facts=("TERMINATION_SPECIAL_CASE",),
        outcome_code="NO_NOTICE_RETIREMENT_AGE_QUALIFIED",
        outcome_summary_vi=(
            "Nếu người lao động đủ tuổi nghỉ hưu theo Điều 169 và các bên không có thỏa thuận "
            "khác, người lao động có quyền đơn phương chấm dứt hợp đồng không cần báo trước theo "
            "điểm e khoản 2 Điều 35."
        ),
        default_strength=ConclusionStrength.QUALIFIED_EXCEPTION,
        caveats_vi=(
            "Quyền này phụ thuộc điều kiện đủ tuổi nghỉ hưu theo Điều 169 và việc không tồn tại "
            "thỏa thuận khác giữa hai bên.",
        ),
        legal_basis=(_basis_art35_2("e"),),
        expected_calculator_rule_id="NOTICE_ART35_2_E_RETIREMENT_AGE",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
    DecisionRule(
        rule_id="DS_ART35_2_G_DISHONEST_INFORMATION",
        rule_version="1.0.0",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        conditions=(
            _COND_STANDARD_ROLE,
            RuleCondition(
                fact_key="TERMINATION_SPECIAL_CASE",
                operator="eq",
                expected="EMPLOYER_DISHONEST_INFORMATION",
            ),
        ),
        required_facts=("TERMINATION_SPECIAL_CASE",),
        outcome_code="NO_NOTICE_DISHONEST_INFORMATION_QUALIFIED",
        outcome_summary_vi=(
            "Nếu người sử dụng lao động cung cấp thông tin không trung thực theo khoản 1 Điều 16 "
            "làm ảnh hưởng đến việc thực hiện hợp đồng, người lao động có quyền đơn phương chấm "
            "dứt không cần báo trước theo điểm g khoản 2 Điều 35."
        ),
        default_strength=ConclusionStrength.QUALIFIED_EXCEPTION,
        caveats_vi=(
            "Cần đối chiếu phạm vi thông tin theo khoản 1 Điều 16 và mối liên hệ ảnh hưởng đến "
            "việc thực hiện hợp đồng lao động.",
        ),
        legal_basis=(_basis_art35_2("g"),),
        expected_calculator_rule_id="NOTICE_ART35_2_G_DISHONEST_INFORMATION",
        valid_from=DEFAULT_SOURCE_SNAPSHOT_DATE,
        review_status=RuleReviewStatus.REVIEWED_ACTIVE,
    ),
)


def default_decision_rule_registry() -> DecisionRuleRegistry:
    """Return the immutable canonical Week-6 registry of 16 REVIEWED_ACTIVE rules."""
    return DecisionRuleRegistry(version="v1.2", rules=DEFAULT_DECISION_RULES)

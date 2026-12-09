"""Issue-driven fact, evidence, and calculator requirement registry."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vietnamese_labor_law_assistant.decision_support.issues import IssueCode

FACT_KEY_PATTERN = r"^[A-Z][A-Z0-9_]{0,79}$"
_FACT_KEY_RE = re.compile(FACT_KEY_PATTERN)

CANONICAL_CLAUSES_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "processed" / "labor_law_clauses.jsonl"
)

SOURCE_CHUNK_ARTICLE_20_CLAUSE_1 = "ll_d0c5f537983c0aad635529f412e426f5"
SOURCE_CHUNK_ARTICLE_35_CLAUSE_1 = "ll_6af59ba448952c1c927978713d34d984"
SOURCE_CHUNK_ARTICLE_35_CLAUSE_2 = "ll_610e9077fc973dabc980978eb3f3da54"
SOURCE_CHUNK_ARTICLE_97_CLAUSE_4 = "ll_637097a07e629f3154a38864853c6790"

ARTICLE_35_2_NO_NOTICE_CASES: tuple[str, ...] = (
    "WORK_OR_LOCATION_NOT_AS_AGREED",
    "UNPAID_OR_LATE_WAGES",
    "MISTREATMENT_OR_FORCED_LABOR",
    "WORKPLACE_SEXUAL_HARASSMENT",
    "PREGNANT_WORKER_MEDICAL_CERTIFICATION",
    "RETIREMENT_AGE_MET",
    "EMPLOYER_DISHONEST_INFORMATION",
)

SPECIAL_OCCUPATION_CASES: tuple[str, ...] = (
    "SPECIAL_OCCUPATION",
    "SPECIAL_OCCUPATION_EXTERNAL_REGULATION",
)

INDEFINITE_CONTRACT_VALUES: tuple[str, ...] = (
    "INDEFINITE",
    "không xác định thời hạn",
    "hợp đồng không xác định thời hạn",
    "hợp đồng lao động không xác định thời hạn",
)


class _StrictRegistryModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FactCriticality(StrEnum):
    """How strongly a missing fact affects downstream legal rule execution."""

    CRITICAL = "CRITICAL"
    IMPORTANT = "IMPORTANT"
    OPTIONAL = "OPTIONAL"


class AcceptancePolicy(StrEnum):
    """Whether an inferred extraction may satisfy a requirement."""

    EXPLICIT_ONLY = "EXPLICIT_ONLY"
    EXPLICIT_OR_INFERRED = "EXPLICIT_OR_INFERRED"


class FactTrigger(_StrictRegistryModel):
    """Condition on an observed fact key that activates or bypasses a requirement."""

    fact_key: str = Field(pattern=FACT_KEY_PATTERN)
    match_values: tuple[str | bool | int, ...] = ()


class FactRequirement(_StrictRegistryModel):
    """Single fact requirement attached to one legal issue."""

    fact_key: str = Field(pattern=FACT_KEY_PATTERN)
    accepted_fact_types: tuple[str, ...] = Field(min_length=1)
    criticality: FactCriticality
    acceptance_policy: AcceptancePolicy = AcceptancePolicy.EXPLICIT_ONLY
    information_value: int = Field(ge=1, le=100)
    satisfied_by_any_of: tuple[str, ...] = ()
    non_exact_fact_keys: tuple[str, ...] = ()
    prompt_hint_vi: str = Field(min_length=1)
    requires_exact_value: bool = False
    activation_triggers: tuple[FactTrigger, ...] = ()
    bypass_triggers: tuple[FactTrigger, ...] = ()

    @model_validator(mode="after")
    def validate_related_fact_keys(self) -> FactRequirement:
        """Ensure related fact keys follow naming rules and do not self-reference."""
        for label, keys in (
            ("satisfied_by_any_of", self.satisfied_by_any_of),
            ("non_exact_fact_keys", self.non_exact_fact_keys),
        ):
            for key in keys:
                if not _FACT_KEY_RE.fullmatch(key):
                    raise ValueError(f"{label} contains invalid fact key {key!r}")
                if key == self.fact_key:
                    raise ValueError(f"{label} must not repeat fact_key {self.fact_key!r}")
        if len(set(self.accepted_fact_types)) != len(self.accepted_fact_types):
            raise ValueError("accepted_fact_types must not contain duplicates")
        return self


class EvidenceRequirement(_StrictRegistryModel):
    """Canonical statute evidence anchored in the local processed corpus snapshot."""

    evidence_id: str = Field(min_length=1)
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    point_labels: tuple[str, ...] = ()
    canonical_chunk_ids: tuple[str, ...] = Field(min_length=1)
    required: bool = True
    description_vi: str = Field(min_length=1)


class CalculatorRequirement(_StrictRegistryModel):
    """Deterministic calculator dependency declared for an issue."""

    tool_name: Literal["calculate_notice_period", "calculate_contract_duration"]
    required_fact_keys: tuple[str, ...] = Field(min_length=1)
    optional_fact_keys: tuple[str, ...] = ()


class IssueDefinition(_StrictRegistryModel):
    """Closed requirement specification for one preliminary issue code."""

    issue_code: IssueCode
    title_vi: str = Field(min_length=1)
    applicability_scope_vi: str = Field(min_length=1)
    fact_requirements: tuple[FactRequirement, ...] = Field(min_length=1)
    evidence_requirements: tuple[EvidenceRequirement, ...] = Field(min_length=1)
    calculator_requirements: tuple[CalculatorRequirement, ...] = ()
    allow_rule_bypass_fact_keys: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_internal_references(self) -> IssueDefinition:
        """Verify unique keys and consistent internal requirement references."""
        fact_keys = [req.fact_key for req in self.fact_requirements]
        if len(set(fact_keys)) != len(fact_keys):
            raise ValueError(f"duplicate fact_key in issue {self.issue_code}")
        defined_keys = set(fact_keys)

        evidence_ids = [ev.evidence_id for ev in self.evidence_requirements]
        if len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError(f"duplicate evidence_id in issue {self.issue_code}")

        for req in self.fact_requirements:
            unknown_alt = set(req.satisfied_by_any_of) - defined_keys
            if unknown_alt:
                raise ValueError(
                    f"satisfied_by_any_of references undefined fact keys: {sorted(unknown_alt)}"
                )

        unknown_bypass = set(self.allow_rule_bypass_fact_keys) - defined_keys
        if unknown_bypass:
            raise ValueError(
                "allow_rule_bypass_fact_keys references undefined fact keys: "
                f"{sorted(unknown_bypass)}"
            )

        for calc in self.calculator_requirements:
            unknown_calc = (
                set(calc.required_fact_keys) | set(calc.optional_fact_keys)
            ) - defined_keys
            if unknown_calc:
                raise ValueError(
                    f"calculator requirement references undefined fact keys: {sorted(unknown_calc)}"
                )
        return self

    def requirement_for(self, fact_key: str) -> FactRequirement | None:
        """Return the matching FactRequirement for ``fact_key`` if registered."""
        for req in self.fact_requirements:
            if req.fact_key == fact_key:
                return req
        return None


class IssueRegistry(_StrictRegistryModel):
    """Immutable collection of issue definitions indexed by IssueCode."""

    version: str = Field(min_length=1)
    issues: tuple[IssueDefinition, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_issues(self) -> IssueRegistry:
        """Reject duplicate IssueCode definitions within one registry."""
        codes = [defn.issue_code for defn in self.issues]
        if len(set(codes)) != len(codes):
            raise ValueError("IssueRegistry contains duplicate issue_code entries")
        return self

    def get(self, issue_code: IssueCode) -> IssueDefinition:
        """Return the definition for ``issue_code`` or raise KeyError."""
        for defn in self.issues:
            if defn.issue_code == issue_code:
                return defn
        raise KeyError(f"IssueCode {issue_code!r} is not registered")

    def contains(self, issue_code: IssueCode) -> bool:
        """Return whether ``issue_code`` exists in the registry."""
        return any(defn.issue_code == issue_code for defn in self.issues)

    def issue_codes(self) -> frozenset[IssueCode]:
        """Return the set of registered IssueCode values."""
        return frozenset(defn.issue_code for defn in self.issues)


class RegistryProvenanceReport(_StrictRegistryModel):
    """Verification outcome of checking canonical chunk IDs against the corpus."""

    valid: bool
    checked_evidence_count: int = Field(ge=0)
    checked_chunk_ids: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


def default_issue_registry() -> IssueRegistry:
    """Build the locked v1.1 issue registry aligned with Articles 20, 35, and 97."""
    contract_term = IssueDefinition(
        issue_code=IssueCode.CONTRACT_TERM,
        title_vi="Loại và thời hạn hợp đồng lao động (Điều 20)",
        applicability_scope_vi=(
            "Áp dụng cho phân loại hợp đồng không xác định thời hạn / xác định thời hạn tối đa "
            "36 tháng và kiểm tra thời hạn theo Điều 20 Khoản 1 Bộ luật Lao động 2019."
        ),
        fact_requirements=(
            FactRequirement(
                fact_key="CONTRACT_TYPE",
                accepted_fact_types=("TEXT", "ENUM"),
                criticality=FactCriticality.CRITICAL,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=95,
                satisfied_by_any_of=("CONTRACT_DURATION",),
                prompt_hint_vi=(
                    "Hợp đồng lao động của bạn là hợp đồng xác định thời hạn (bao nhiêu tháng) "
                    "hay hợp đồng không xác định thời hạn?"
                ),
            ),
            FactRequirement(
                fact_key="CONTRACT_START_DATE",
                accepted_fact_types=("DATE",),
                criticality=FactCriticality.CRITICAL,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=90,
                prompt_hint_vi="Ngày bắt đầu có hiệu lực của hợp đồng là ngày nào (DD/MM/YYYY)?",
                requires_exact_value=True,
            ),
            FactRequirement(
                fact_key="CONTRACT_END_DATE",
                accepted_fact_types=("DATE",),
                criticality=FactCriticality.CRITICAL,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=90,
                non_exact_fact_keys=("CONTRACT_EXPIRY_STATEMENT",),
                prompt_hint_vi=(
                    "Ngày kết thúc ghi trên hợp đồng xác định thời hạn là ngày nào (DD/MM/YYYY)?"
                ),
                requires_exact_value=True,
                bypass_triggers=(
                    FactTrigger(
                        fact_key="CONTRACT_TYPE",
                        match_values=INDEFINITE_CONTRACT_VALUES,
                    ),
                ),
            ),
            FactRequirement(
                fact_key="CONTRACT_DURATION",
                accepted_fact_types=("DURATION", "TEXT"),
                criticality=FactCriticality.IMPORTANT,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=75,
                prompt_hint_vi="Thời hạn ghi trong hợp đồng là bao nhiêu tháng hoặc năm?",
                bypass_triggers=(
                    FactTrigger(
                        fact_key="CONTRACT_TYPE",
                        match_values=INDEFINITE_CONTRACT_VALUES,
                    ),
                ),
            ),
            FactRequirement(
                fact_key="CONTRACT_RENEWAL_COUNT",
                accepted_fact_types=("NUMBER", "COUNT", "TEXT"),
                criticality=FactCriticality.OPTIONAL,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=40,
                prompt_hint_vi="Hợp đồng này đã được ký lại hoặc gia hạn bao nhiêu lần?",
            ),
        ),
        evidence_requirements=(
            EvidenceRequirement(
                evidence_id="EVR-ART20-1",
                article_number=20,
                clause_number=1,
                point_labels=("a", "b"),
                canonical_chunk_ids=(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,),
                required=True,
                description_vi=(
                    "Điều 20 Khoản 1 điểm a, b Bộ luật Lao động 2019 về loại và thời hạn hợp đồng."
                ),
            ),
        ),
        calculator_requirements=(
            CalculatorRequirement(
                tool_name="calculate_contract_duration",
                required_fact_keys=("CONTRACT_TYPE", "CONTRACT_START_DATE"),
                optional_fact_keys=("CONTRACT_END_DATE", "CONTRACT_DURATION"),
            ),
        ),
    )

    unilateral_termination = IssueDefinition(
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        title_vi="Quyền và thời hạn báo trước khi người lao động đơn phương chấm dứt hợp đồng",
        applicability_scope_vi=(
            "Áp dụng cho người lao động đơn phương chấm dứt hợp đồng lao động theo Điều 35 "
            "(thời hạn báo trước và trường hợp không cần báo trước) và Điều 97 Khoản 4 khi có "
            "nợ/chậm trả lương."
        ),
        fact_requirements=(
            FactRequirement(
                fact_key="CONTRACT_TYPE",
                accepted_fact_types=("TEXT", "ENUM"),
                criticality=FactCriticality.CRITICAL,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=95,
                satisfied_by_any_of=("CONTRACT_DURATION",),
                prompt_hint_vi=(
                    "Loại hợp đồng lao động hiện tại của bạn là hợp đồng không xác định thời hạn, "
                    "xác định thời hạn từ 12 đến 36 tháng, hay dưới 12 tháng?"
                ),
                bypass_triggers=(
                    FactTrigger(
                        fact_key="TERMINATION_SPECIAL_CASE",
                        match_values=ARTICLE_35_2_NO_NOTICE_CASES,
                    ),
                    FactTrigger(
                        fact_key="EMPLOYEE_ROLE",
                        match_values=SPECIAL_OCCUPATION_CASES,
                    ),
                    FactTrigger(
                        fact_key="TERMINATION_SPECIAL_CASE",
                        match_values=("SPECIAL_OCCUPATION_EXTERNAL_REGULATION",),
                    ),
                ),
            ),
            FactRequirement(
                fact_key="TERMINATION_SPECIAL_CASE",
                accepted_fact_types=("TEXT", "ENUM"),
                criticality=FactCriticality.IMPORTANT,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=92,
                prompt_hint_vi=(
                    "Bạn có thuộc một trong các trường hợp đặc biệt theo Điều 35 Khoản 2 (như "
                    "không trả đủ lương, bị ngược đãi/quấy rối, bố trí sai công việc...) không?"
                ),
            ),
            FactRequirement(
                fact_key="FORCE_MAJEURE_WAGE_DELAY",
                accepted_fact_types=("BOOLEAN", "TEXT", "ENUM"),
                criticality=FactCriticality.CRITICAL,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=88,
                prompt_hint_vi=(
                    "Việc chậm trả lương có xuất phát từ lý do bất khả kháng mà người sử dụng "
                    "lao động đã tìm mọi biện pháp khắc phục theo Điều 97 Khoản 4 hay không?"
                ),
                activation_triggers=(
                    FactTrigger(
                        fact_key="TERMINATION_SPECIAL_CASE",
                        match_values=("UNPAID_OR_LATE_WAGES",),
                    ),
                    FactTrigger(fact_key="UNPAID_WAGES_AMOUNT"),
                    FactTrigger(fact_key="UNPAID_WAGES_DURATION"),
                ),
            ),
            FactRequirement(
                fact_key="EMPLOYEE_ROLE",
                accepted_fact_types=("TEXT", "ENUM"),
                criticality=FactCriticality.IMPORTANT,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=65,
                prompt_hint_vi=(
                    "Công việc hiện tại của bạn có thuộc ngành, nghề hoặc công việc đặc thù theo "
                    "quy định riêng của Chính phủ hay là vị trí lao động thông thường?"
                ),
            ),
            FactRequirement(
                fact_key="CONTRACT_DURATION",
                accepted_fact_types=("DURATION", "TEXT"),
                criticality=FactCriticality.OPTIONAL,
                acceptance_policy=AcceptancePolicy.EXPLICIT_ONLY,
                information_value=60,
                prompt_hint_vi="Thời hạn ghi trong hợp đồng lao động là bao nhiêu tháng?",
            ),
        ),
        evidence_requirements=(
            EvidenceRequirement(
                evidence_id="EVR-ART35-1",
                article_number=35,
                clause_number=1,
                point_labels=("a", "b", "c", "d"),
                canonical_chunk_ids=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,),
                required=True,
                description_vi="Điều 35 Khoản 1 về thời hạn báo trước và nghề đặc thù.",
            ),
            EvidenceRequirement(
                evidence_id="EVR-ART35-2",
                article_number=35,
                clause_number=2,
                point_labels=("a", "b", "c", "d", "đ", "e", "g"),
                canonical_chunk_ids=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,),
                required=True,
                description_vi=(
                    "Điều 35 Khoản 2 về các trường hợp người lao động được nghỉ không cần báo "
                    "trước."
                ),
            ),
            EvidenceRequirement(
                evidence_id="EVR-ART97-4",
                article_number=97,
                clause_number=4,
                point_labels=(),
                canonical_chunk_ids=(SOURCE_CHUNK_ARTICLE_97_CLAUSE_4,),
                required=False,
                description_vi="Điều 97 Khoản 4 về ngoại lệ bất khả kháng khi chậm trả lương.",
            ),
        ),
        calculator_requirements=(
            CalculatorRequirement(
                tool_name="calculate_notice_period",
                required_fact_keys=("CONTRACT_TYPE",),
                optional_fact_keys=(
                    "TERMINATION_SPECIAL_CASE",
                    "EMPLOYEE_ROLE",
                    "FORCE_MAJEURE_WAGE_DELAY",
                ),
            ),
        ),
        allow_rule_bypass_fact_keys=("TERMINATION_SPECIAL_CASE", "EMPLOYEE_ROLE"),
    )

    return IssueRegistry(
        version="v1.1",
        issues=(contract_term, unilateral_termination),
    )


def _load_canonical_records() -> Sequence[Mapping[str, object]]:
    records: list[dict[str, object]] = []
    with CANONICAL_CLAUSES_PATH.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if stripped:
                records.append(json.loads(stripped))
    return records


def _validate_evidence_chunk(
    ev: EvidenceRequirement,
    chunk_id: str,
    records_by_id: Mapping[str, Mapping[str, object]],
) -> list[str]:
    errors: list[str] = []
    record = records_by_id.get(chunk_id)
    if record is None:
        return [f"{ev.evidence_id}: missing canonical chunk_id {chunk_id!r}"]

    if record.get("article_number") != ev.article_number:
        actual_article = record.get("article_number")
        errors.append(
            f"{ev.evidence_id}: chunk {chunk_id} has article_number={actual_article!r}, "
            f"expected {ev.article_number}"
        )
    if ev.clause_number is not None and record.get("clause_number") != ev.clause_number:
        actual_clause = record.get("clause_number")
        errors.append(
            f"{ev.evidence_id}: chunk {chunk_id} has clause_number={actual_clause!r}, "
            f"expected {ev.clause_number}"
        )

    raw_points = record.get("point_labels")
    record_points = set(raw_points) if isinstance(raw_points, (list, tuple, set)) else set()
    missing_points = [label for label in ev.point_labels if label not in record_points]
    if missing_points:
        errors.append(f"{ev.evidence_id}: chunk {chunk_id} missing point_labels {missing_points}")
    return errors


def validate_registry_provenance(
    registry: IssueRegistry | None = None,
    *,
    canonical_records: Sequence[Mapping[str, object]] | None = None,
) -> RegistryProvenanceReport:
    """Verify every EvidenceRequirement's canonical chunk IDs against the local snapshot."""
    target_registry = default_issue_registry() if registry is None else registry

    if canonical_records is None:
        if not CANONICAL_CLAUSES_PATH.exists():
            return RegistryProvenanceReport(
                valid=False,
                checked_evidence_count=0,
                checked_chunk_ids=(),
                errors=(f"canonical corpus file not found: {CANONICAL_CLAUSES_PATH}",),
            )
        records = _load_canonical_records()
    else:
        records = canonical_records

    records_by_id: dict[str, Mapping[str, object]] = {}
    for record in records:
        chunk_id = record.get("chunk_id")
        if isinstance(chunk_id, str) and chunk_id:
            records_by_id[chunk_id] = record

    errors: list[str] = []
    checked_chunks: list[str] = []
    evidence_count = 0

    for defn in target_registry.issues:
        for ev in defn.evidence_requirements:
            evidence_count += 1
            for chunk_id in ev.canonical_chunk_ids:
                checked_chunks.append(chunk_id)
                errors.extend(_validate_evidence_chunk(ev, chunk_id, records_by_id))

    return RegistryProvenanceReport(
        valid=not errors,
        checked_evidence_count=evidence_count,
        checked_chunk_ids=tuple(dict.fromkeys(checked_chunks)),
        errors=tuple(errors),
    )

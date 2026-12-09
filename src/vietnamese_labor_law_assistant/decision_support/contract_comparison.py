"""Contract clause vs canonical labor law comparison with zero provenance conflation."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.calculator.enums import (
    ContractDurationType,
    ContractLimitStatus,
    ContractType,
    ProbationComplianceStatus,
    ProbationDurationUnit,
    ProbationJobLevel,
    ProbationWageStatus,
)
from vietnamese_labor_law_assistant.calculator.errors import (
    EndDateBeforeStartDateError,
    InvalidDateRangeError,
)
from vietnamese_labor_law_assistant.calculator.models import (
    ContractDurationInput,
    NoticePeriodInput,
    ProbationTermsInput,
)
from vietnamese_labor_law_assistant.calculator.rules import (
    SOURCE_CHUNK_ARTICLE_20,
    SOURCE_CHUNK_ARTICLE_25_1,
    SOURCE_CHUNK_ARTICLE_25_2,
    SOURCE_CHUNK_ARTICLE_25_3,
    SOURCE_CHUNK_ARTICLE_25_4,
    SOURCE_CHUNK_ARTICLE_26,
    SOURCE_CHUNK_ARTICLE_35_NOTICE,
)
from vietnamese_labor_law_assistant.calculator.service import CalculatorService
from vietnamese_labor_law_assistant.document_analysis.contract_extractor import (
    ContractClauseKind,
    ContractExtractionResult,
    ExtractedContractClause,
)
from vietnamese_labor_law_assistant.document_analysis.models import (
    ExtractionQuality,
    ParsedUserDocument,
)
from vietnamese_labor_law_assistant.document_analysis.provenance import to_document_source_record
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimConclusionStrength,
    ClaimKind,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DEFAULT_CASE_DISCLAIMER_VI,
    DecisionSupportGuardrailService,
    GuardrailV2Result,
)
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import EvidenceContext
from vietnamese_labor_law_assistant.guardrails.provenance import (
    LOW_QUALITY_DOCUMENT_EXTRACTIONS,
    CalculatorRef,
    CanonicalLawRef,
    DecisionRuleRef,
    ProvenanceRef,
    UserDocumentRef,
    UserMessageRef,
)
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    CalculatorCallRecord,
    DocumentSourceRecord,
    GuardrailV2Context,
    LegalApplicationRecord,
)

from .issue_registry import CANONICAL_CLAUSES_PATH


class _StrictCompareModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ContractComparisonStatus(StrEnum):
    """Finite comparison statuses separating untrusted contract text from canonical law."""

    CONFLICT_WITH_LAW = "CONFLICT_WITH_LAW"
    CONSISTENT_WITH_LAW = "CONSISTENT_WITH_LAW"
    REQUIRES_CLARIFICATION = "REQUIRES_CLARIFICATION"
    LOW_QUALITY_BLOCKED = "LOW_QUALITY_BLOCKED"
    INSUFFICIENT_CONTRACT_DATA = "INSUFFICIENT_CONTRACT_DATA"


class ContractComparisonFinding(_StrictCompareModel):
    """Single clause comparison holding disjoint contract_refs and law_refs."""

    finding_id: str = Field(pattern=r"^CMP-\d{3}$")
    topic: Literal[
        "CONTRACT_DURATION",
        "PROBATION_DURATION",
        "PROBATION_WAGE",
        "NOTICE_PERIOD",
    ]
    status: ContractComparisonStatus
    contract_clause_summary_vi: str = Field(min_length=1, max_length=1200)
    statutory_rule_summary_vi: str = Field(min_length=1, max_length=1200)
    comparison_summary_vi: str = Field(min_length=1, max_length=1200)
    contract_refs: tuple[UserDocumentRef, ...] = ()
    law_refs: tuple[CanonicalLawRef, ...] = ()
    calculator_tool: str | None = None
    calculator_rule_id: str | None = None
    calculator_values: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    caveats_vi: tuple[str, ...] = ()


class ProvenanceConflationIssue(_StrictCompareModel):
    """Audit defect raised if user document text is ever conflated with canonical law."""

    claim_id: str = Field(min_length=1, max_length=80)
    code: str = Field(min_length=1, max_length=80)
    detail: str = Field(min_length=1, max_length=400)


class ContractComparisonResult(_StrictCompareModel):
    """Full Contract-vs-Law comparison and Guardrail v2 verification artifact."""

    document_id: str
    extraction_quality: ExtractionQuality
    comparison_allowed: bool
    findings: tuple[ContractComparisonFinding, ...] = ()
    typed_claims: tuple[TypedClaim, ...] = ()
    guardrail_result: GuardrailV2Result | None = None
    conflation_issues: tuple[ProvenanceConflationIssue, ...] = ()
    warnings_vi: tuple[str, ...] = ()
    disclaimer_vi: str = DEFAULT_CASE_DISCLAIMER_VI


_PROBATION_CHUNK_BY_LEVEL: dict[ProbationJobLevel, tuple[str, int]] = {
    ProbationJobLevel.ENTERPRISE_MANAGER: (SOURCE_CHUNK_ARTICLE_25_1, 1),
    ProbationJobLevel.COLLEGE_OR_HIGHER: (SOURCE_CHUNK_ARTICLE_25_2, 2),
    ProbationJobLevel.INTERMEDIATE_OR_TECHNICAL: (SOURCE_CHUNK_ARTICLE_25_3, 3),
    ProbationJobLevel.OTHER_WORK: (SOURCE_CHUNK_ARTICLE_25_4, 4),
}

_DOC_AS_LAW_PHRASE_RE = re.compile(
    r"(?:theo\s+bộ\s+luật\s+lao\s+động|là\s+quy\s+định\s+(?:của\s+)?pháp\s+luật)",
    re.IGNORECASE,
)


def _canonical_law_ref_and_context(
    registry: CanonicalSourceRegistry,
    chunk_id: str,
    *,
    clause_override: int | None = None,
    point_override: str | None = None,
) -> tuple[CanonicalLawRef, EvidenceContext]:
    chunk = registry.get(chunk_id)
    if chunk is None:
        raise KeyError(f"Canonical chunk {chunk_id} not found in snapshot")
    clause = clause_override if clause_override is not None else chunk.clause_number
    point = point_override if point_override is not None else chunk.point_label
    law_ref = CanonicalLawRef(
        chunk_id=chunk.chunk_id,
        article_number=chunk.article_number,
        clause_number=clause,
        point_label=point,
        content_sha256=chunk.content_sha256,
    )
    ev = EvidenceContext(
        chunk_id=chunk.chunk_id,
        content=chunk.content,
        article_number=chunk.article_number,
        clause_number=clause,
        point_label=point,
        point_labels=list(chunk.point_labels),
        source_kind="canonical_snapshot",
        origin_call_ids=["canonical_snapshot"],
        origin_tool_names=["canonical_snapshot"],
        target_article_numbers=[chunk.article_number],
    )
    return law_ref, ev


def _first_clause(
    clauses: Sequence[ExtractedContractClause],
    kind: ContractClauseKind,
) -> ExtractedContractClause | None:
    for item in clauses:
        if item.clause_kind is kind and item.eligible_for_comparison:
            return item
    return None


def _unit_label_vi(unit: str | None) -> str:
    if unit == "working_days":
        return "ngày làm việc"
    if unit == "calendar_days":
        return "ngày"
    if unit == "months":
        return "tháng"
    if unit == "percent":
        return "%"
    if unit == "vnd":
        return "đồng"
    return ""


def _resolve_contract_type_for_notice(
    contract_type_cl: ExtractedContractClause | None,
    duration_months_cl: ExtractedContractClause | None,
    elapsed_days: int | None,
) -> ContractType | None:
    if contract_type_cl is not None and contract_type_cl.normalized_value == "INDEFINITE":
        return ContractType.INDEFINITE
    if duration_months_cl is not None and isinstance(duration_months_cl.normalized_value, int):
        months = duration_months_cl.normalized_value
        if months < 12:
            return ContractType.FIXED_TERM_UNDER_12_MONTHS
        if months <= 36:
            return ContractType.FIXED_TERM_12_TO_36_MONTHS
        return ContractType.FIXED_TERM_12_TO_36_MONTHS
    if elapsed_days is not None:
        return (
            ContractType.FIXED_TERM_UNDER_12_MONTHS
            if elapsed_days < 365
            else ContractType.FIXED_TERM_12_TO_36_MONTHS
        )
    return None


def detect_provenance_conflations(
    claims: Sequence[TypedClaim],
    comparison: ContractComparisonResult | None = None,
    *,
    canonical_chunk_ids: AbstractSet[str] = frozenset(),
) -> tuple[ProvenanceConflationIssue, ...]:
    """Audit typed claims and comparison findings for USER_DOCUMENT vs CANONICAL_LAW leaks."""
    issues: list[ProvenanceConflationIssue] = []

    known_doc_identifiers: set[str] = set()
    if comparison is not None:
        known_doc_identifiers.add(comparison.document_id)
        for finding in comparison.findings:
            for doc_ref in finding.contract_refs:
                known_doc_identifiers.add(doc_ref.document_id)
                known_doc_identifiers.add(doc_ref.evidence_id)

    for claim in claims:
        has_user_doc = any(isinstance(r, UserDocumentRef) for r in claim.provenance_refs)
        has_user_msg = any(isinstance(r, UserMessageRef) for r in claim.provenance_refs)
        has_canonical = any(isinstance(r, CanonicalLawRef) for r in claim.provenance_refs)

        if claim.kind is ClaimKind.FACT:
            if has_canonical or any(
                isinstance(r, (CalculatorRef, DecisionRuleRef)) for r in claim.provenance_refs
            ):
                issues.append(
                    ProvenanceConflationIssue(
                        claim_id=claim.claim_id,
                        code="CASE_FACT_HAS_LAW_REF",
                        detail=(
                            "FACT claim cannot attach CanonicalLawRef, CalculatorRef, "
                            "or DecisionRuleRef."
                        ),
                    )
                )
            norm_text = unicodedata.normalize("NFC", claim.text)
            if has_user_doc and _DOC_AS_LAW_PHRASE_RE.search(norm_text):
                issues.append(
                    ProvenanceConflationIssue(
                        claim_id=claim.claim_id,
                        code="USER_DOC_LABELED_AS_LAW",
                        detail=(
                            "FACT claim presents uploaded USER_DOCUMENT clause as statutory law."
                        ),
                    )
                )

        if claim.kind is ClaimKind.LEGAL and (has_user_doc or has_user_msg):
            issues.append(
                ProvenanceConflationIssue(
                    claim_id=claim.claim_id,
                    code="LEGAL_RULE_HAS_DOC_REF",
                    detail="LEGAL claim cannot cite UNTRUSTED USER_DOCUMENT or USER_MESSAGE.",
                )
            )

        if claim.kind is ClaimKind.CALCULATION and (has_user_doc or has_user_msg):
            issues.append(
                ProvenanceConflationIssue(
                    claim_id=claim.claim_id,
                    code="CALCULATION_HAS_USER_REF",
                    detail="CALCULATION claim must cite only CalculatorRef and CanonicalLawRef.",
                )
            )

        for ref in claim.provenance_refs:
            if isinstance(ref, CanonicalLawRef):
                if ref.chunk_id in known_doc_identifiers:
                    issues.append(
                        ProvenanceConflationIssue(
                            claim_id=claim.claim_id,
                            code="USER_DOC_LABELED_AS_LAW",
                            detail=(
                                f"CanonicalLawRef.chunk_id collides with doc ID {ref.chunk_id}."
                            ),
                        )
                    )
                if canonical_chunk_ids and ref.chunk_id not in canonical_chunk_ids:
                    issues.append(
                        ProvenanceConflationIssue(
                            claim_id=claim.claim_id,
                            code="UNKNOWN_CANONICAL_CHUNK",
                            detail=(
                                f"CanonicalLawRef.chunk_id {ref.chunk_id} not in canonical "
                                "registry."
                            ),
                        )
                    )
            if (
                claim.kind is ClaimKind.APPLICATION
                and isinstance(ref, UserDocumentRef)
                and ref.extraction_quality in LOW_QUALITY_DOCUMENT_EXTRACTIONS
            ):
                issues.append(
                    ProvenanceConflationIssue(
                        claim_id=claim.claim_id,
                        code="LOW_QUALITY_PROMOTED",
                        detail=(
                            f"Low-quality extract ({ref.extraction_quality.value}) "
                            "promoted into APPLICATION claim."
                        ),
                    )
                )

    if comparison is not None:
        for finding in comparison.findings:
            for ref in finding.contract_refs:
                if not isinstance(ref, UserDocumentRef):
                    issues.append(
                        ProvenanceConflationIssue(
                            claim_id=finding.finding_id,
                            code="CONTRACT_REF_DOMAIN_MISMATCH",
                            detail="contract_refs must hold only UserDocumentRef.",
                        )
                    )
                elif (
                    finding.status
                    in {
                        ContractComparisonStatus.CONFLICT_WITH_LAW,
                        ContractComparisonStatus.CONSISTENT_WITH_LAW,
                    }
                    and ref.extraction_quality in LOW_QUALITY_DOCUMENT_EXTRACTIONS
                ):
                    issues.append(
                        ProvenanceConflationIssue(
                            claim_id=finding.finding_id,
                            code="LOW_QUALITY_PROMOTED",
                            detail=(
                                "Low-confidence document finding cannot be promoted to legal "
                                "comparison."
                            ),
                        )
                    )
            for lref in finding.law_refs:
                if not isinstance(lref, CanonicalLawRef):
                    issues.append(
                        ProvenanceConflationIssue(
                            claim_id=finding.finding_id,
                            code="LAW_REF_DOMAIN_MISMATCH",
                            detail="law_refs must hold only CanonicalLawRef.",
                        )
                    )
                elif canonical_chunk_ids and lref.chunk_id not in canonical_chunk_ids:
                    issues.append(
                        ProvenanceConflationIssue(
                            claim_id=finding.finding_id,
                            code="UNKNOWN_CANONICAL_CHUNK",
                            detail=f"Finding cites unknown canonical chunk {lref.chunk_id}.",
                        )
                    )
            if finding.status in {
                ContractComparisonStatus.CONFLICT_WITH_LAW,
                ContractComparisonStatus.CONSISTENT_WITH_LAW,
            } and (not finding.contract_refs or not finding.law_refs):
                issues.append(
                    ProvenanceConflationIssue(
                        claim_id=finding.finding_id,
                        code="MISSING_SEPARATE_PROVENANCE",
                        detail=(
                            "Active comparison finding must carry disjoint contract_refs "
                            "and law_refs."
                        ),
                    )
                )

    return tuple(issues)


def compare_contract_with_labor_law(
    parsed: ParsedUserDocument,
    extraction: ContractExtractionResult,
    *,
    canonical_registry: CanonicalSourceRegistry | None = None,
    calculator_service: CalculatorService | None = None,
    guardrail_service: DecisionSupportGuardrailService | None = None,
    clauses_path: Path = CANONICAL_CLAUSES_PATH,
) -> ContractComparisonResult:
    """Compare extracted USER_DOCUMENT contract clauses against canonical Vietnamese labor law."""
    warnings: list[str] = list(dict.fromkeys([*parsed.warnings_vi, *extraction.warnings_vi]))
    if parsed.extraction_quality is not ExtractionQuality.OK:
        blocked_finding = ContractComparisonFinding(
            finding_id="CMP-001",
            topic="CONTRACT_DURATION",
            status=ContractComparisonStatus.LOW_QUALITY_BLOCKED,
            contract_clause_summary_vi=(
                f"Tài liệu tải lên có chất lượng trích xuất {parsed.extraction_quality.value}; "
                "hệ thống không tự động sử dụng làm căn cứ đối chiếu."
            ),
            statutory_rule_summary_vi="Chưa thực hiện đối chiếu quy định Bộ luật Lao động.",
            comparison_summary_vi=(
                parsed.fact_policy.warning_vi
                or "Tài liệu không đạt ngưỡng OK để tự động đối chiếu điều khoản hợp đồng."
            ),
            contract_refs=(),
            law_refs=(),
        )
        return ContractComparisonResult(
            document_id=parsed.document_id,
            extraction_quality=parsed.extraction_quality,
            comparison_allowed=False,
            findings=(blocked_finding,),
            typed_claims=(),
            guardrail_result=None,
            conflation_issues=(),
            warnings_vi=tuple(warnings),
        )

    registry = canonical_registry or CanonicalSourceRegistry(clauses_path)
    calc = calculator_service or CalculatorService()
    gv2 = guardrail_service or DecisionSupportGuardrailService(CitationGuardrailService(registry))

    clauses = tuple(c for c in extraction.clauses if c.eligible_for_comparison)
    contract_type_cl = _first_clause(clauses, ContractClauseKind.CONTRACT_TYPE)
    duration_months_cl = _first_clause(clauses, ContractClauseKind.CONTRACT_DURATION_MONTHS)
    start_date_cl = _first_clause(clauses, ContractClauseKind.CONTRACT_START_DATE)
    end_date_cl = _first_clause(clauses, ContractClauseKind.CONTRACT_END_DATE)
    official_wage_cl = _first_clause(clauses, ContractClauseKind.OFFICIAL_WAGE_VND)
    job_level_cl = _first_clause(clauses, ContractClauseKind.PROBATION_JOB_LEVEL)
    prob_duration_cl = _first_clause(clauses, ContractClauseKind.PROBATION_DURATION)
    prob_wage_cl = _first_clause(clauses, ContractClauseKind.PROBATION_WAGE)
    notice_cl = _first_clause(clauses, ContractClauseKind.NOTICE_PERIOD_CLAUSE)

    findings: list[ContractComparisonFinding] = []
    evidence_contexts_by_chunk: dict[str, EvidenceContext] = {}
    calc_records: list[CalculatorCallRecord] = []
    app_records: list[LegalApplicationRecord] = []
    claims: list[TypedClaim] = []
    used_doc_refs: dict[tuple[str, str, str], UserDocumentRef] = {}
    law_refs_seen: dict[str, CanonicalLawRef] = {}
    calc_claim_specs: list[tuple[str, str, str, CanonicalLawRef, CalculatorRef]] = []
    app_claim_specs: list[
        tuple[
            LegalApplicationRecord,
            tuple[UserDocumentRef, ...],
            tuple[CanonicalLawRef, ...],
            tuple[CalculatorRef, ...],
        ]
    ] = []

    def _register_law(
        chunk_id: str,
        *,
        clause_override: int | None = None,
        point_override: str | None = None,
    ) -> CanonicalLawRef:
        law_ref, ev = _canonical_law_ref_and_context(
            registry,
            chunk_id,
            clause_override=clause_override,
            point_override=point_override,
        )
        evidence_contexts_by_chunk.setdefault(law_ref.chunk_id, ev)
        law_refs_seen.setdefault(law_ref.chunk_id, law_ref)
        return law_ref

    def _register_doc_ref(clause_item: ExtractedContractClause) -> UserDocumentRef:
        ref = clause_item.user_document_ref
        used_doc_refs[(ref.document_id, ref.evidence_id, ref.quote)] = ref
        return ref

    elapsed_days_measured: int | None = None

    # 1. CONTRACT_DURATION comparison (Article 20)
    if (
        contract_type_cl is not None
        or duration_months_cl is not None
        or (start_date_cl is not None and end_date_cl is not None)
    ):
        finding_id = f"CMP-{len(findings) + 1:03d}"
        if contract_type_cl is not None and contract_type_cl.normalized_value == "INDEFINITE":
            doc_refs = tuple(
                _register_doc_ref(c)
                for c in (contract_type_cl, duration_months_cl)
                if c is not None
            )
            law_ref = _register_law(SOURCE_CHUNK_ARTICLE_20, clause_override=1, point_override="a")
            if duration_months_cl is not None:
                status = ContractComparisonStatus.REQUIRES_CLARIFICATION
                strength = ClaimConclusionStrength.INSUFFICIENT_FACTS
                comp_summary = (
                    "Theo hợp đồng bạn cung cấp, văn bản vừa ghi hợp đồng không xác định "
                    "thời hạn vừa nêu thời hạn theo tháng; cần làm rõ theo điểm a khoản 1 "
                    "Điều 20 Bộ luật Lao động."
                )
            else:
                status = ContractComparisonStatus.CONSISTENT_WITH_LAW
                strength = ClaimConclusionStrength.CONDITIONAL_SUPPORTED
                comp_summary = (
                    "Theo hợp đồng bạn cung cấp, hợp đồng ghi nhận là không xác định thời hạn; "
                    "quy định tại điểm a khoản 1 Điều 20 Bộ luật Lao động cho phép loại hợp đồng "
                    "này không giới hạn thời điểm kết thúc."
                )
            findings.append(
                ContractComparisonFinding(
                    finding_id=finding_id,
                    topic="CONTRACT_DURATION",
                    status=status,
                    contract_clause_summary_vi=(
                        f"Theo hợp đồng bạn cung cấp: {doc_refs[0].quote}."
                    ),
                    statutory_rule_summary_vi=(
                        "Theo điểm a khoản 1 Điều 20 Bộ luật Lao động 2019: Hợp đồng lao động "
                        "không xác định thời hạn không xác định thời điểm chấm dứt hiệu lực."
                    ),
                    comparison_summary_vi=comp_summary,
                    contract_refs=doc_refs,
                    law_refs=(law_ref,),
                )
            )
            app_id = f"APP-{len(app_records) + 1:03d}"
            app_rec = LegalApplicationRecord(
                application_id=app_id,
                issue_code="CONTRACT_TERM",
                rule_id="DS_CONTRACT_ART20_1_A",
                rule_version="1.0.0",
                facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                evidence_chunk_ids=(law_ref.chunk_id,),
                outcome_code=status.value,
                outcome_summary_vi=comp_summary,
                conclusion_strength=strength,
                legal_basis_chunk_ids=(law_ref.chunk_id,),
            )
            app_records.append(app_rec)
            app_claim_specs.append((app_rec, doc_refs, (law_ref,), ()))
        elif start_date_cl is not None and end_date_cl is not None:
            doc_refs = tuple(
                _register_doc_ref(c)
                for c in (contract_type_cl, start_date_cl, end_date_cl)
                if c is not None
            )
            law_ref = _register_law(SOURCE_CHUNK_ARTICLE_20, clause_override=1, point_override="b")
            start_str = str(start_date_cl.normalized_value)
            end_str = str(end_date_cl.normalized_value)
            try:
                dur_res = calc.calculate_contract_duration(
                    ContractDurationInput.model_validate(
                        {
                            "contract_type": ContractDurationType.FIXED_TERM.value,
                            "start_date": start_str,
                            "end_date": end_str,
                        }
                    )
                )
                elapsed_days_measured = dur_res.elapsed_days
                call_id = f"CALC-DOC-{len(calc_records) + 1:03d}"
                calc_values: dict[str, str | int | float | bool | None] = {
                    "rule_id": dur_res.rule_id,
                    "limit_status": dur_res.limit_status.value,
                    "elapsed_days": dur_res.elapsed_days,
                    "maximum_allowed_months": dur_res.maximum_allowed_months,
                }
                calc_records.append(
                    CalculatorCallRecord(
                        call_id=call_id,
                        tool_name="calculate_contract_duration",
                        status="ok",
                        rule_id=dur_res.rule_id,
                        values=calc_values,
                        legal_chunk_ids=(law_ref.chunk_id,),
                    )
                )
                calc_ref = CalculatorRef(
                    call_id=call_id,
                    tool_name="calculate_contract_duration",
                    rule_id=dur_res.rule_id,
                    result_field="limit_status",
                )
                status = (
                    ContractComparisonStatus.CONFLICT_WITH_LAW
                    if dur_res.limit_status is ContractLimitStatus.EXCEEDS_LIMIT
                    else ContractComparisonStatus.CONSISTENT_WITH_LAW
                )
                comp_summary = (
                    f"Theo hợp đồng bạn cung cấp (chưa xác minh), thời gian từ {start_str} đến "
                    f"{end_str} là {dur_res.elapsed_days} ngày; đối chiếu điểm b khoản 1 Điều 20 "
                    f"Bộ luật Lao động cho phép hợp đồng xác định thời hạn tối đa 36 tháng "
                    f"({dur_res.limit_status.value})."
                )
                calc_claim_text = (
                    f"Công cụ tính toán xác định khoảng thời gian hợp đồng là "
                    f"{dur_res.elapsed_days} ngày so với trần {dur_res.maximum_allowed_months} "
                    f"tháng tại điểm b khoản 1 Điều 20 ({dur_res.limit_status.value})."
                )
                calc_claim_specs.append(
                    (
                        f"CLM-CALC-{len(calc_claim_specs) + 1:03d}",
                        calc_claim_text,
                        call_id,
                        law_ref,
                        calc_ref,
                    )
                )
                findings.append(
                    ContractComparisonFinding(
                        finding_id=finding_id,
                        topic="CONTRACT_DURATION",
                        status=status,
                        contract_clause_summary_vi=(
                            f"Theo hợp đồng bạn cung cấp: từ {start_str} đến {end_str}."
                        ),
                        statutory_rule_summary_vi=(
                            "Theo điểm b khoản 1 Điều 20 Bộ luật Lao động 2019: Hợp đồng lao động "
                            "xác định thời hạn không quá 36 tháng."
                        ),
                        comparison_summary_vi=comp_summary,
                        contract_refs=doc_refs,
                        law_refs=(law_ref,),
                        calculator_tool="calculate_contract_duration",
                        calculator_rule_id=dur_res.rule_id,
                        calculator_values=calc_values,
                    )
                )
                app_id = f"APP-{len(app_records) + 1:03d}"
                app_rec = LegalApplicationRecord(
                    application_id=app_id,
                    issue_code="CONTRACT_TERM",
                    rule_id="DS_CONTRACT_ART20_1_B_DATES",
                    rule_version="1.0.0",
                    facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                    evidence_chunk_ids=(law_ref.chunk_id,),
                    calculator_call_ids=(call_id,),
                    outcome_code=status.value,
                    outcome_summary_vi=comp_summary,
                    conclusion_strength=ClaimConclusionStrength.CONDITIONAL_SUPPORTED,
                    legal_basis_chunk_ids=(law_ref.chunk_id,),
                )
                app_records.append(app_rec)
                app_claim_specs.append((app_rec, doc_refs, (law_ref,), (calc_ref,)))
            except (EndDateBeforeStartDateError, InvalidDateRangeError):
                status = ContractComparisonStatus.REQUIRES_CLARIFICATION
                comp_summary = (
                    f"Theo hợp đồng bạn cung cấp (chưa xác minh), ngày kết thúc {end_str} sớm "
                    f"hơn ngày bắt đầu {start_str}; không thể đối chiếu với điểm b khoản 1 Điều 20."
                )
                findings.append(
                    ContractComparisonFinding(
                        finding_id=finding_id,
                        topic="CONTRACT_DURATION",
                        status=status,
                        contract_clause_summary_vi=(
                            f"Theo hợp đồng bạn cung cấp: từ {start_str} đến {end_str}."
                        ),
                        statutory_rule_summary_vi=(
                            "Theo điểm b khoản 1 Điều 20 Bộ luật Lao động 2019: Hợp đồng lao động "
                            "xác định thời hạn không quá 36 tháng."
                        ),
                        comparison_summary_vi=comp_summary,
                        contract_refs=doc_refs,
                        law_refs=(law_ref,),
                    )
                )
        elif duration_months_cl is not None and isinstance(
            duration_months_cl.normalized_value, int
        ):
            months = duration_months_cl.normalized_value
            doc_refs = tuple(
                _register_doc_ref(c)
                for c in (contract_type_cl, duration_months_cl)
                if c is not None
            )
            law_ref = _register_law(SOURCE_CHUNK_ARTICLE_20, clause_override=1, point_override="b")
            exceeds = months > 36
            status = (
                ContractComparisonStatus.CONFLICT_WITH_LAW
                if exceeds
                else ContractComparisonStatus.CONSISTENT_WITH_LAW
            )
            comp_summary = (
                f"Theo hợp đồng bạn cung cấp (chưa xác minh), thời hạn hợp đồng ghi nhận là "
                f"{months} tháng; đối chiếu điểm b khoản 1 Điều 20 Bộ luật Lao động 2019 quy định "
                f"hợp đồng xác định thời hạn không quá 36 tháng "
                f"({'vượt trần luật định' if exceeds else 'trong khung tối đa 36 tháng'})."
            )
            findings.append(
                ContractComparisonFinding(
                    finding_id=finding_id,
                    topic="CONTRACT_DURATION",
                    status=status,
                    contract_clause_summary_vi=(
                        f"Theo hợp đồng bạn cung cấp: {duration_months_cl.raw_value}."
                    ),
                    statutory_rule_summary_vi=(
                        "Theo điểm b khoản 1 Điều 20 Bộ luật Lao động 2019: "
                        "Hợp đồng lao động xác định thời hạn không quá 36 tháng."
                    ),
                    comparison_summary_vi=comp_summary,
                    contract_refs=doc_refs,
                    law_refs=(law_ref,),
                )
            )
            app_id = f"APP-{len(app_records) + 1:03d}"
            app_rec = LegalApplicationRecord(
                application_id=app_id,
                issue_code="CONTRACT_TERM",
                rule_id="DS_CONTRACT_ART20_1_B_MONTHS",
                rule_version="1.0.0",
                facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                evidence_chunk_ids=(law_ref.chunk_id,),
                outcome_code=status.value,
                outcome_summary_vi=comp_summary,
                conclusion_strength=ClaimConclusionStrength.CONDITIONAL_SUPPORTED,
                legal_basis_chunk_ids=(law_ref.chunk_id,),
            )
            app_records.append(app_rec)
            app_claim_specs.append((app_rec, doc_refs, (law_ref,), ()))

    # 2. PROBATION_DURATION comparison (Article 25)
    if prob_duration_cl is not None and isinstance(prob_duration_cl.normalized_value, int):
        finding_id = f"CMP-{len(findings) + 1:03d}"
        dur_val = prob_duration_cl.normalized_value
        dur_unit = prob_duration_cl.unit
        doc_refs = tuple(
            _register_doc_ref(c) for c in (prob_duration_cl, job_level_cl) if c is not None
        )
        if dur_unit == "months":
            law_ref = _register_law(SOURCE_CHUNK_ARTICLE_25_2, clause_override=2)
            status = ContractComparisonStatus.REQUIRES_CLARIFICATION
            comp_summary = (
                f"Theo hợp đồng bạn cung cấp (chưa xác minh), thời gian thử việc ghi là {dur_val} "
                "tháng; khoản 2 Điều 25 và các khoản Điều 25 Bộ luật Lao động quy định trần "
                "thử việc tính theo ngày (180, 60, 30 ngày) hoặc 06 ngày làm việc nên cần làm rõ."
            )
            findings.append(
                ContractComparisonFinding(
                    finding_id=finding_id,
                    topic="PROBATION_DURATION",
                    status=status,
                    contract_clause_summary_vi=(
                        f"Theo hợp đồng bạn cung cấp: {prob_duration_cl.raw_value}."
                    ),
                    statutory_rule_summary_vi=(
                        "Theo Điều 25 Bộ luật Lao động 2019: Thời gian thử việc tối đa "
                        "180/60/30 ngày hoặc 06 ngày làm việc tùy trình độ công việc."
                    ),
                    comparison_summary_vi=comp_summary,
                    contract_refs=doc_refs,
                    law_refs=(law_ref,),
                )
            )
            app_id = f"APP-{len(app_records) + 1:03d}"
            app_rec = LegalApplicationRecord(
                application_id=app_id,
                issue_code="CONTRACT_TERM",
                rule_id="DS_CONTRACT_ART25_MONTHS_CLARIFY",
                rule_version="1.0.0",
                facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                evidence_chunk_ids=(law_ref.chunk_id,),
                outcome_code=status.value,
                outcome_summary_vi=comp_summary,
                conclusion_strength=ClaimConclusionStrength.INSUFFICIENT_FACTS,
                legal_basis_chunk_ids=(law_ref.chunk_id,),
            )
            app_records.append(app_rec)
            app_claim_specs.append((app_rec, doc_refs, (law_ref,), ()))
        elif job_level_cl is not None and dur_unit in {"calendar_days", "working_days"}:
            job_level = ProbationJobLevel(str(job_level_cl.normalized_value))
            chunk_id, clause_num = _PROBATION_CHUNK_BY_LEVEL[job_level]
            law_ref = _register_law(chunk_id, clause_override=clause_num)
            prob_res = calc.calculate_probation_terms(
                ProbationTermsInput(
                    job_level=job_level,
                    proposed_duration_value=dur_val,
                    proposed_duration_unit=ProbationDurationUnit(dur_unit),
                )
            )
            call_id = f"CALC-DOC-{len(calc_records) + 1:03d}"
            calc_values = {
                "rule_id": prob_res.rule_id,
                "duration_status": prob_res.duration_status.value,
                "max_probation_duration": prob_res.max_probation_duration,
                "proposed_duration_value": prob_res.proposed_duration_value,
                "support_status": prob_res.support_status.value,
            }
            calc_records.append(
                CalculatorCallRecord(
                    call_id=call_id,
                    tool_name="calculate_probation_terms",
                    status="ok",
                    rule_id=prob_res.rule_id,
                    values=calc_values,
                    legal_chunk_ids=(law_ref.chunk_id,),
                )
            )
            calc_ref = CalculatorRef(
                call_id=call_id,
                tool_name="calculate_probation_terms",
                rule_id=prob_res.rule_id,
                result_field="duration_status",
            )
            if prob_res.duration_status is ProbationComplianceStatus.EXCEEDS_LIMIT:
                status = ContractComparisonStatus.CONFLICT_WITH_LAW
                strength = ClaimConclusionStrength.CONDITIONAL_SUPPORTED
            elif prob_res.duration_status in {
                ProbationComplianceStatus.WITHIN_LIMIT,
                ProbationComplianceStatus.AT_LIMIT,
            }:
                status = ContractComparisonStatus.CONSISTENT_WITH_LAW
                strength = ClaimConclusionStrength.CONDITIONAL_SUPPORTED
            else:
                status = ContractComparisonStatus.REQUIRES_CLARIFICATION
                strength = ClaimConclusionStrength.INSUFFICIENT_FACTS

            unit_vi = _unit_label_vi(dur_unit)
            max_unit_vi = _unit_label_vi(prob_res.max_probation_unit.value)
            comp_summary = (
                f"Theo hợp đồng bạn cung cấp (chưa xác minh), thời gian thử việc là {dur_val} "
                f"{unit_vi} đối với nhóm {job_level.value}; đối chiếu khoản {clause_num} Điều 25 "
                f"Bộ luật Lao động 2019 cho phép tối đa {prob_res.max_probation_duration} "
                f"{max_unit_vi} ({prob_res.duration_status.value})."
            )
            if (
                prob_res.duration_status
                is ProbationComplianceStatus.UNIT_MISMATCH_REQUIRES_VERIFICATION
            ):
                comp_summary += " Hệ thống không được tự quy đổi sang ngày lịch."

            calc_claim_text = (
                f"Công cụ tính toán xác định đề xuất {dur_val} {unit_vi} so với giới hạn "
                f"{prob_res.max_probation_duration} {max_unit_vi} tại khoản {clause_num} Điều 25 "
                f"({prob_res.duration_status.value})."
            )
            calc_claim_specs.append(
                (
                    f"CLM-CALC-{len(calc_claim_specs) + 1:03d}",
                    calc_claim_text,
                    call_id,
                    law_ref,
                    calc_ref,
                )
            )
            findings.append(
                ContractComparisonFinding(
                    finding_id=finding_id,
                    topic="PROBATION_DURATION",
                    status=status,
                    contract_clause_summary_vi=(
                        f"Theo hợp đồng bạn cung cấp: {prob_duration_cl.raw_value}."
                    ),
                    statutory_rule_summary_vi=(
                        f"Theo khoản {clause_num} Điều 25 Bộ luật Lao động 2019: Thời gian thử "
                        f"việc tối đa {prob_res.max_probation_duration} {max_unit_vi}."
                    ),
                    comparison_summary_vi=comp_summary,
                    contract_refs=doc_refs,
                    law_refs=(law_ref,),
                    calculator_tool="calculate_probation_terms",
                    calculator_rule_id=prob_res.rule_id,
                    calculator_values=calc_values,
                    caveats_vi=prob_res.assumptions,
                )
            )
            app_id = f"APP-{len(app_records) + 1:03d}"
            app_rec = LegalApplicationRecord(
                application_id=app_id,
                issue_code="CONTRACT_TERM",
                rule_id=f"DS_{prob_res.rule_id}",
                rule_version="1.0.0",
                facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                evidence_chunk_ids=(law_ref.chunk_id,),
                calculator_call_ids=(call_id,),
                outcome_code=status.value,
                outcome_summary_vi=comp_summary,
                conclusion_strength=strength,
                caveats=prob_res.assumptions,
                legal_basis_chunk_ids=(law_ref.chunk_id,),
            )
            app_records.append(app_rec)
            app_claim_specs.append((app_rec, doc_refs, (law_ref,), (calc_ref,)))
        else:
            unit_vi = _unit_label_vi(dur_unit)
            if dur_unit == "calendar_days" and dur_val > 180:
                law_ref = _register_law(SOURCE_CHUNK_ARTICLE_25_1, clause_override=1)
                status = ContractComparisonStatus.CONFLICT_WITH_LAW
                strength = ClaimConclusionStrength.CONDITIONAL_SUPPORTED
                comp_summary = (
                    f"Theo hợp đồng bạn cung cấp (chưa xác minh), thời gian thử việc là {dur_val} "
                    "ngày; đối chiếu khoản 1 Điều 25 Bộ luật Lao động 2019, mức trần cao nhất (cho "
                    "người quản lý doanh nghiệp) là 180 ngày nên thời hạn này vượt mức tối đa."
                )
            else:
                law_ref = _register_law(SOURCE_CHUNK_ARTICLE_25_2, clause_override=2)
                status = ContractComparisonStatus.REQUIRES_CLARIFICATION
                strength = ClaimConclusionStrength.INSUFFICIENT_FACTS
                comp_summary = (
                    f"Theo hợp đồng bạn cung cấp (chưa xác minh), thời gian thử việc là {dur_val} "
                    f"{unit_vi} nhưng chưa nêu rõ trình độ/vị trí công việc; khoản 2 Điều 25 quy "
                    "định tối đa 60 ngày đối với trình độ từ cao đẳng trở lên (các khoản khác là "
                    "180 ngày, 30 ngày hoặc 06 ngày làm việc), cần bổ sung trình độ công việc."
                )
            findings.append(
                ContractComparisonFinding(
                    finding_id=finding_id,
                    topic="PROBATION_DURATION",
                    status=status,
                    contract_clause_summary_vi=(
                        f"Theo hợp đồng bạn cung cấp: {prob_duration_cl.raw_value}."
                    ),
                    statutory_rule_summary_vi=(
                        "Theo Điều 25 Bộ luật Lao động 2019: Thời gian thử việc tối đa phụ "
                        "thuộc tính chất/trình độ công việc (180, 60, 30 ngày hoặc 06 ngày "
                        "làm việc)."
                    ),
                    comparison_summary_vi=comp_summary,
                    contract_refs=doc_refs,
                    law_refs=(law_ref,),
                )
            )
            app_id = f"APP-{len(app_records) + 1:03d}"
            app_rec = LegalApplicationRecord(
                application_id=app_id,
                issue_code="CONTRACT_TERM",
                rule_id="DS_CONTRACT_ART25_PROBATION_NO_LEVEL",
                rule_version="1.0.0",
                facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                evidence_chunk_ids=(law_ref.chunk_id,),
                outcome_code=status.value,
                outcome_summary_vi=comp_summary,
                conclusion_strength=strength,
                legal_basis_chunk_ids=(law_ref.chunk_id,),
            )
            app_records.append(app_rec)
            app_claim_specs.append((app_rec, doc_refs, (law_ref,), ()))

    # 3. PROBATION_WAGE comparison (Article 26)
    if prob_wage_cl is not None:
        finding_id = f"CMP-{len(findings) + 1:03d}"
        law_ref = _register_law(SOURCE_CHUNK_ARTICLE_26)
        effective_level = (
            ProbationJobLevel(str(job_level_cl.normalized_value))
            if job_level_cl is not None
            else ProbationJobLevel.COLLEGE_OR_HIGHER
        )
        can_eval_pct = prob_wage_cl.unit == "percent"
        can_eval_vnd = prob_wage_cl.unit == "vnd" and official_wage_cl is not None
        if can_eval_pct or can_eval_vnd:
            doc_refs = tuple(
                _register_doc_ref(c) for c in (prob_wage_cl, official_wage_cl) if c is not None
            )
            if can_eval_pct:
                prob_res = calc.calculate_probation_terms(
                    ProbationTermsInput(
                        job_level=effective_level,
                        probation_wage_percent=float(prob_wage_cl.normalized_value),
                    )
                )
            else:
                assert official_wage_cl is not None
                prob_res = calc.calculate_probation_terms(
                    ProbationTermsInput(
                        job_level=effective_level,
                        probation_wage_vnd=int(prob_wage_cl.normalized_value),
                        official_wage_vnd=int(official_wage_cl.normalized_value),
                    )
                )
            call_id = f"CALC-DOC-{len(calc_records) + 1:03d}"
            calc_values = {
                "rule_id": prob_res.wage_rule_id,
                "wage_status": prob_res.wage_status.value,
                "minimum_wage_percent": prob_res.minimum_wage_percent,
                "computed_wage_percent": prob_res.computed_wage_percent,
                "minimum_probation_wage_vnd": prob_res.minimum_probation_wage_vnd,
            }
            calc_records.append(
                CalculatorCallRecord(
                    call_id=call_id,
                    tool_name="calculate_probation_terms",
                    status="ok",
                    rule_id=prob_res.wage_rule_id,
                    values=calc_values,
                    legal_chunk_ids=(law_ref.chunk_id,),
                )
            )
            calc_ref = CalculatorRef(
                call_id=call_id,
                tool_name="calculate_probation_terms",
                rule_id=prob_res.wage_rule_id,
                result_field="wage_status",
            )
            below = prob_res.wage_status is ProbationWageStatus.BELOW_MINIMUM
            status = (
                ContractComparisonStatus.CONFLICT_WITH_LAW
                if below
                else ContractComparisonStatus.CONSISTENT_WITH_LAW
            )
            pct_display = (
                f"{prob_res.computed_wage_percent:g}"
                if prob_res.computed_wage_percent is not None
                else ""
            )
            comp_summary = (
                f"Theo hợp đồng bạn cung cấp (chưa xác minh), mức lương thử việc tương ứng khoảng "
                f"{pct_display}% mức lương công việc đó; đối chiếu Điều 26 Bộ luật Lao động 2019 "
                f"yêu cầu tiền lương thử việc ít nhất bằng 85% mức lương của công việc đó "
                f"({prob_res.wage_status.value})."
            )
            calc_claim_text = (
                f"Công cụ tính toán xác định tỷ lệ tiền lương thử việc là {pct_display}% so với "
                f"mức tối thiểu 85% tại Điều 26 ({prob_res.wage_status.value})."
            )
            calc_claim_specs.append(
                (
                    f"CLM-CALC-{len(calc_claim_specs) + 1:03d}",
                    calc_claim_text,
                    call_id,
                    law_ref,
                    calc_ref,
                )
            )
            findings.append(
                ContractComparisonFinding(
                    finding_id=finding_id,
                    topic="PROBATION_WAGE",
                    status=status,
                    contract_clause_summary_vi=(
                        f"Theo hợp đồng bạn cung cấp: {prob_wage_cl.raw_value}."
                    ),
                    statutory_rule_summary_vi=(
                        "Theo Điều 26 Bộ luật Lao động 2019: Tiền lương thử việc ít nhất "
                        "phải bằng 85% mức lương của công việc đó."
                    ),
                    comparison_summary_vi=comp_summary,
                    contract_refs=doc_refs,
                    law_refs=(law_ref,),
                    calculator_tool="calculate_probation_terms",
                    calculator_rule_id=prob_res.wage_rule_id,
                    calculator_values=calc_values,
                )
            )
            app_id = f"APP-{len(app_records) + 1:03d}"
            app_rec = LegalApplicationRecord(
                application_id=app_id,
                issue_code="CONTRACT_TERM",
                rule_id="DS_PROBATION_ART26_MIN_85",
                rule_version="1.0.0",
                facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                evidence_chunk_ids=(law_ref.chunk_id,),
                calculator_call_ids=(call_id,),
                outcome_code=status.value,
                outcome_summary_vi=comp_summary,
                conclusion_strength=ClaimConclusionStrength.CONDITIONAL_SUPPORTED,
                legal_basis_chunk_ids=(law_ref.chunk_id,),
            )
            app_records.append(app_rec)
            app_claim_specs.append((app_rec, doc_refs, (law_ref,), (calc_ref,)))
        else:
            doc_refs = (_register_doc_ref(prob_wage_cl),)
            status = ContractComparisonStatus.REQUIRES_CLARIFICATION
            comp_summary = (
                f"Theo hợp đồng bạn cung cấp (chưa xác minh), lương thử việc ghi nhận là "
                f"{prob_wage_cl.normalized_value} đồng nhưng chưa có mức lương chính thức của công "
                "việc đó để đối chiếu ngưỡng ít nhất 85% tại Điều 26 Bộ luật Lao động 2019."
            )
            findings.append(
                ContractComparisonFinding(
                    finding_id=finding_id,
                    topic="PROBATION_WAGE",
                    status=status,
                    contract_clause_summary_vi=(
                        f"Theo hợp đồng bạn cung cấp: {prob_wage_cl.raw_value}."
                    ),
                    statutory_rule_summary_vi=(
                        "Theo Điều 26 Bộ luật Lao động 2019: Tiền lương thử việc ít nhất "
                        "phải bằng 85% mức lương của công việc đó."
                    ),
                    comparison_summary_vi=comp_summary,
                    contract_refs=doc_refs,
                    law_refs=(law_ref,),
                )
            )
            app_id = f"APP-{len(app_records) + 1:03d}"
            app_rec = LegalApplicationRecord(
                application_id=app_id,
                issue_code="CONTRACT_TERM",
                rule_id="DS_PROBATION_ART26_CLARIFY",
                rule_version="1.0.0",
                facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                evidence_chunk_ids=(law_ref.chunk_id,),
                outcome_code=status.value,
                outcome_summary_vi=comp_summary,
                conclusion_strength=ClaimConclusionStrength.INSUFFICIENT_FACTS,
                legal_basis_chunk_ids=(law_ref.chunk_id,),
            )
            app_records.append(app_rec)
            app_claim_specs.append((app_rec, doc_refs, (law_ref,), ()))

    # 4. NOTICE_PERIOD comparison (Article 35.1)
    if notice_cl is not None and isinstance(notice_cl.normalized_value, int):
        finding_id = f"CMP-{len(findings) + 1:03d}"
        notice_val = notice_cl.normalized_value
        notice_unit = notice_cl.unit
        doc_refs = tuple(
            _register_doc_ref(c) for c in (notice_cl, contract_type_cl) if c is not None
        )
        mapped_ct = _resolve_contract_type_for_notice(
            contract_type_cl, duration_months_cl, elapsed_days_measured
        )
        if mapped_ct is None:
            law_ref = _register_law(SOURCE_CHUNK_ARTICLE_35_NOTICE, clause_override=1)
            status = ContractComparisonStatus.REQUIRES_CLARIFICATION
            comp_summary = (
                f"Theo hợp đồng bạn cung cấp (chưa xác minh), điều khoản báo trước ghi "
                f"{notice_val} {_unit_label_vi(notice_unit)}; cần làm rõ loại hợp đồng theo "
                "khoản 1 Điều 35 Bộ luật Lao động 2019 (45 ngày, 30 ngày hoặc 03 ngày làm việc)."
            )
            findings.append(
                ContractComparisonFinding(
                    finding_id=finding_id,
                    topic="NOTICE_PERIOD",
                    status=status,
                    contract_clause_summary_vi=(
                        f"Theo hợp đồng bạn cung cấp: {notice_cl.raw_value}."
                    ),
                    statutory_rule_summary_vi=(
                        "Theo khoản 1 Điều 35 Bộ luật Lao động 2019: Thời hạn báo trước phụ "
                        "thuộc loại hợp đồng."
                    ),
                    comparison_summary_vi=comp_summary,
                    contract_refs=doc_refs,
                    law_refs=(law_ref,),
                )
            )
            app_id = f"APP-{len(app_records) + 1:03d}"
            app_rec = LegalApplicationRecord(
                application_id=app_id,
                issue_code="EMPLOYEE_UNILATERAL_TERMINATION",
                rule_id="DS_NOTICE_ART35_1_CLARIFY",
                rule_version="1.0.0",
                facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                evidence_chunk_ids=(law_ref.chunk_id,),
                outcome_code=status.value,
                outcome_summary_vi=comp_summary,
                conclusion_strength=ClaimConclusionStrength.INSUFFICIENT_FACTS,
                legal_basis_chunk_ids=(law_ref.chunk_id,),
            )
            app_records.append(app_rec)
            app_claim_specs.append((app_rec, doc_refs, (law_ref,), ()))
        else:
            notice_res = calc.calculate_notice_period(NoticePeriodInput(contract_type=mapped_ct))
            first_basis = notice_res.legal_basis[0]
            law_ref = _register_law(
                first_basis.source_chunk_id,
                clause_override=first_basis.clause,
                point_override=first_basis.point,
            )
            call_id = f"CALC-DOC-{len(calc_records) + 1:03d}"
            calc_values = {
                "rule_id": notice_res.rule_id,
                "notice_required": notice_res.notice_required,
                "notice_days": notice_res.notice_days,
                "unit": notice_res.unit.value,
            }
            calc_records.append(
                CalculatorCallRecord(
                    call_id=call_id,
                    tool_name="calculate_notice_period",
                    status="ok",
                    rule_id=notice_res.rule_id,
                    values=calc_values,
                    legal_chunk_ids=(law_ref.chunk_id,),
                )
            )
            calc_ref = CalculatorRef(
                call_id=call_id,
                tool_name="calculate_notice_period",
                rule_id=notice_res.rule_id,
                result_field="notice_days",
            )
            statutory_days = notice_res.notice_days
            statutory_unit = notice_res.unit.value
            point_label_vi = (
                f"điểm {first_basis.point} khoản 1 Điều 35"
                if first_basis.point
                else "khoản 1 Điều 35"
            )
            if notice_unit != statutory_unit or statutory_days is None:
                status = ContractComparisonStatus.REQUIRES_CLARIFICATION
                strength = ClaimConclusionStrength.INSUFFICIENT_FACTS
                comp_summary = (
                    f"Theo hợp đồng bạn cung cấp (chưa xác minh), báo trước là {notice_val} "
                    f"{_unit_label_vi(notice_unit)}, khác đơn vị với {statutory_days} "
                    f"{_unit_label_vi(statutory_unit)} tại {point_label_vi}; "
                    "hệ thống không tự quy đổi sang ngày lịch."
                )
            elif notice_val > statutory_days:
                status = ContractComparisonStatus.CONFLICT_WITH_LAW
                strength = ClaimConclusionStrength.CONDITIONAL_SUPPORTED
                comp_summary = (
                    f"Theo hợp đồng bạn cung cấp (chưa xác minh), điều khoản báo trước yêu cầu "
                    f"{notice_val} {_unit_label_vi(notice_unit)}, cao hơn mức {statutory_days} "
                    f"{_unit_label_vi(statutory_unit)} khi người lao động đơn phương chấm dứt tại "
                    f"{point_label_vi} Bộ luật Lao động 2019 (chưa xét ngoại lệ ngành nghề đặc "
                    "thù Điều 35.1.d; nếu áp dụng cho phía người sử dụng lao động báo trước thì "
                    "đối chiếu Điều 36.2)."
                )
            else:
                status = ContractComparisonStatus.CONSISTENT_WITH_LAW
                strength = ClaimConclusionStrength.CONDITIONAL_SUPPORTED
                comp_summary = (
                    f"Theo hợp đồng bạn cung cấp (chưa xác minh), điều khoản báo trước "
                    f"{notice_val} {_unit_label_vi(notice_unit)} không vượt quá mức "
                    f"{statutory_days} {_unit_label_vi(statutory_unit)} tại {point_label_vi} "
                    "Bộ luật Lao động 2019."
                )

            calc_claim_text = (
                f"Công cụ tính toán xác định thời hạn báo trước theo {point_label_vi} là "
                f"{statutory_days} ({statutory_unit})."
            )
            calc_claim_specs.append(
                (
                    f"CLM-CALC-{len(calc_claim_specs) + 1:03d}",
                    calc_claim_text,
                    call_id,
                    law_ref,
                    calc_ref,
                )
            )
            findings.append(
                ContractComparisonFinding(
                    finding_id=finding_id,
                    topic="NOTICE_PERIOD",
                    status=status,
                    contract_clause_summary_vi=(
                        f"Theo hợp đồng bạn cung cấp: {notice_cl.raw_value}."
                    ),
                    statutory_rule_summary_vi=(
                        f"Theo {point_label_vi} Bộ luật Lao động 2019: Báo trước ít nhất "
                        f"{statutory_days} {_unit_label_vi(statutory_unit)}."
                    ),
                    comparison_summary_vi=comp_summary,
                    contract_refs=doc_refs,
                    law_refs=(law_ref,),
                    calculator_tool="calculate_notice_period",
                    calculator_rule_id=notice_res.rule_id,
                    calculator_values=calc_values,
                )
            )
            app_id = f"APP-{len(app_records) + 1:03d}"
            assert notice_res.rule_id is not None
            app_rec = LegalApplicationRecord(
                application_id=app_id,
                issue_code="EMPLOYEE_UNILATERAL_TERMINATION",
                rule_id=f"DS_{notice_res.rule_id}",
                rule_version="1.0.0",
                facts_used=tuple(dict.fromkeys(r.evidence_id for r in doc_refs)),
                evidence_chunk_ids=(law_ref.chunk_id,),
                calculator_call_ids=(call_id,),
                outcome_code=status.value,
                outcome_summary_vi=comp_summary,
                conclusion_strength=strength,
                legal_basis_chunk_ids=(law_ref.chunk_id,),
            )
            app_records.append(app_rec)
            app_claim_specs.append((app_rec, doc_refs, (law_ref,), (calc_ref,)))

    if not findings:
        warnings.append(
            "Không nhận diện được điều khoản hợp đồng cụ thể trong phạm vi Điều 20, 25, 26 hoặc 35."
        )
        return ContractComparisonResult(
            document_id=parsed.document_id,
            extraction_quality=parsed.extraction_quality,
            comparison_allowed=True,
            findings=(),
            typed_claims=(),
            guardrail_result=None,
            conflation_issues=(),
            warnings_vi=tuple(dict.fromkeys(warnings)),
        )

    # Build strictly separated TypedClaims for Guardrail v2 verification
    for idx, doc_ref in enumerate(used_doc_refs.values(), start=1):
        claims.append(
            TypedClaim(
                claim_id=f"CLM-DOCFACT-{idx:03d}",
                kind=ClaimKind.FACT,
                text=f'Theo hợp đồng bạn cung cấp (chưa xác minh): "{doc_ref.quote[:950]}".',
                provenance_refs=(doc_ref,),
            )
        )

    for idx, law_ref in enumerate(law_refs_seen.values(), start=1):
        ev = evidence_contexts_by_chunk[law_ref.chunk_id]
        claims.append(
            TypedClaim(
                claim_id=f"CLM-LAW-{idx:03d}",
                kind=ClaimKind.LEGAL,
                text=ev.content[:1200],
                provenance_refs=(law_ref,),
                parse_inline_references=False,
                target_article_number=law_ref.article_number,
            )
        )

    for calc_cid, calc_text, _call_id, law_ref, calc_ref in calc_claim_specs:
        claims.append(
            TypedClaim(
                claim_id=calc_cid,
                kind=ClaimKind.CALCULATION,
                text=calc_text[:1200],
                provenance_refs=(calc_ref, law_ref),
                parse_inline_references=False,
                target_article_number=law_ref.article_number,
            )
        )

    for idx, (app_rec, doc_refs, l_refs, c_refs) in enumerate(app_claim_specs, start=1):
        assert app_rec.rule_id is not None and app_rec.rule_version is not None
        seen_eids: set[str] = set()
        unique_doc_refs: list[UserDocumentRef] = []
        for dref in doc_refs:
            if dref.evidence_id not in seen_eids:
                seen_eids.add(dref.evidence_id)
                unique_doc_refs.append(dref)
        refs: list[ProvenanceRef] = [
            DecisionRuleRef(
                rule_id=app_rec.rule_id,
                rule_version=app_rec.rule_version,
                application_id=app_rec.application_id,
            ),
            *unique_doc_refs,
            *l_refs,
            *c_refs,
        ]
        claims.append(
            TypedClaim(
                claim_id=f"CLM-CMPAPP-{idx:03d}",
                kind=ClaimKind.APPLICATION,
                text=app_rec.outcome_summary_vi[:1200],
                provenance_refs=tuple(refs),
                claimed_strength=app_rec.conclusion_strength,
                parse_inline_references=False,
            )
        )

    first_app = app_records[0]
    assert first_app.rule_id is not None and first_app.rule_version is not None
    claims.append(
        TypedClaim(
            claim_id="CLM-CMPREC-001",
            kind=ClaimKind.RECOMMENDATION,
            text=(
                "Bạn nên đối chiếu bản gốc hợp đồng lao động với toàn văn Điều 20, 25, 26 và 35 "
                "Bộ luật Lao động 2019 và cân nhắc tham vấn chuyên gia pháp lý."
            ),
            provenance_refs=(
                DecisionRuleRef(
                    rule_id=first_app.rule_id,
                    rule_version=first_app.rule_version,
                    application_id=first_app.application_id,
                ),
            ),
            action_category="VERIFY_CONTRACT",
        )
    )

    doc_records = tuple(to_document_source_record(ev) for ev in parsed.evidences)
    v2_context = GuardrailV2Context(
        documents=doc_records,
        calculator_calls=tuple(calc_records),
        legal_applications=tuple(app_records),
        evidence_contexts=tuple(evidence_contexts_by_chunk.values()),
    )
    guardrail_result = gv2.verify_claims(claims, v2_context)

    if guardrail_result.status not in {
        VerificationStatus.SUPPORTED,
        VerificationStatus.PARTIALLY_SUPPORTED,
    }:
        warnings.append(
            "Một số nhận định đối chiếu chưa vượt qua kiểm chứng Guardrail v2 và bị chặn an toàn."
        )

    conflations = detect_provenance_conflations(
        claims,
        ContractComparisonResult(
            document_id=parsed.document_id,
            extraction_quality=parsed.extraction_quality,
            comparison_allowed=True,
            findings=tuple(findings),
            typed_claims=tuple(claims),
            guardrail_result=guardrail_result,
            warnings_vi=(),
        ),
        canonical_chunk_ids=set(registry.records()),
    )

    return ContractComparisonResult(
        document_id=parsed.document_id,
        extraction_quality=parsed.extraction_quality,
        comparison_allowed=True,
        findings=tuple(findings),
        typed_claims=tuple(claims),
        guardrail_result=guardrail_result,
        conflation_issues=conflations,
        warnings_vi=tuple(dict.fromkeys(warnings)),
    )


def build_document_source_records_for_case(
    parsed_docs: Sequence[ParsedUserDocument],
) -> tuple[DocumentSourceRecord, ...]:
    """Project verified-parse documents into Guardrail v2 DocumentSourceRecords."""
    records: list[DocumentSourceRecord] = []
    for parsed in parsed_docs:
        if parsed.extraction_quality is ExtractionQuality.UNSUPPORTED:
            continue
        for ev in parsed.evidences:
            records.append(to_document_source_record(ev))
    return tuple(records)

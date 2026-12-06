"""Offline evaluator for Week-7 Guardrail v2 across 6 ClaimKinds and 5 ProvenanceRefs."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vietnamese_labor_law_assistant.decision_support.issue_registry import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.guardrails.claim_kinds import ClaimKind, TypedClaim
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DecisionSupportGuardrailPolicy,
    DecisionSupportGuardrailService,
)
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.similarity import SemanticScorer, TokenCosineScorer
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.guardrails.verifier_registry import GuardrailV2Context

_REQUIRED_TAGS: frozenset[str] = frozenset(
    {
        "fact_valid",
        "fact_unverified_overclaim",
        "fact_span_mismatch",
        "user_document_valid",
        "user_document_low_quality",
        "legal_supported",
        "legal_partial",
        "legal_low_semantic",
        "legal_sha256_mismatch",
        "legal_cross_domain",
        "calc_valid",
        "calc_numeric_mismatch",
        "calc_failed_call",
        "app_valid",
        "app_missing_fact",
        "app_strength_overclaim",
        "app_caveat_contradiction",
        "app_unauthorized_citation",
        "option_valid",
        "option_partial",
        "option_overclaim",
        "rec_valid",
        "rec_hedging_violation",
        "rec_unbounded_action",
        "mixed_batch_filter",
        "empty_claims",
    }
)


class _StrictEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _ConstantSemanticScorer:
    def __init__(self, score_value: float) -> None:
        self._score_value = score_value

    def score(self, claim: str, evidence: str) -> float:
        del claim, evidence
        return self._score_value


class GuardrailV2EvalCase(_StrictEvalModel):
    """Single deterministic offline evaluation case for Week-7 Guardrail v2."""

    case_id: str = Field(min_length=1, max_length=64)
    category: str = Field(min_length=1, max_length=80)
    claims: tuple[TypedClaim, ...] = ()
    context: GuardrailV2Context
    policy: DecisionSupportGuardrailPolicy = Field(default_factory=DecisionSupportGuardrailPolicy)
    custom_semantic_score: float | None = Field(default=None, ge=0.0, le=1.0)
    expected_overall_status: VerificationStatus
    expected_claim_statuses: dict[str, VerificationStatus] = Field(default_factory=dict)
    expected_required_reason_codes: tuple[str, ...] = ()
    expected_released_claim_ids: tuple[str, ...] = ()
    expected_has_provenance_issues: bool = False
    tags: list[str] = Field(default_factory=list, max_length=12)
    frozen_final: bool = False
    notes: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_case_links(self) -> GuardrailV2EvalCase:
        """Ensure expected status/release mappings reference declared case claim_ids."""
        claim_ids = {c.claim_id for c in self.claims}
        if not set(self.expected_claim_statuses).issubset(claim_ids):
            raise ValueError("expected_claim_statuses must reference declared claims")
        if not set(self.expected_released_claim_ids).issubset(claim_ids):
            raise ValueError("expected_released_claim_ids must reference declared claims")
        return self


class GuardrailV2CaseOutcome(_StrictEvalModel):
    """Per-case actual verification metrics compared against expectations."""

    case_id: str
    actual_overall_status: VerificationStatus
    actual_claim_statuses: dict[str, VerificationStatus]
    actual_released_claim_ids: tuple[str, ...]
    actual_reason_codes: tuple[str, ...]
    has_provenance_issues: bool
    unsupported_application_claim_released: int
    matched: bool


class GuardrailV2Metrics(_StrictEvalModel):
    """Aggregate Week-7 Guardrail v2 metrics; zero denominators return None."""

    case_count: int
    exact_case_match_count: int
    case_exact_match_rate: float | None
    claim_count: int
    correct_claim_status_count: int
    guardrail_v2_claim_status_accuracy: float | None
    non_supported_claim_count: int
    false_supported_count: int
    guardrail_v2_false_supported_rate: float | None
    unsupported_application_claim_total: int
    unsupported_application_claim_released: int
    released_provenance_ref_count: int
    released_provenance_valid_count: int
    provenance_integrity_rate: float | None
    adversarial_invalid_ref_case_count: int
    adversarial_invalid_ref_detected_count: int
    adversarial_provenance_detection_rate: float | None
    required_reason_miss_count: int
    per_kind_claim_counts: dict[str, int]
    per_ref_type_counts: dict[str, int]


class GuardrailV2EvalRun(_StrictEvalModel):
    """Complete offline evaluation result for Week-7 Guardrail v2."""

    outcomes: tuple[GuardrailV2CaseOutcome, ...]
    metrics: GuardrailV2Metrics
    mismatched_case_ids: tuple[str, ...]


def _ratio(numerator: int, denominator: int) -> float | None:
    return (numerator / denominator) if denominator > 0 else None


def load_guardrail_v2_eval_cases(path: Path) -> list[GuardrailV2EvalCase]:
    """Load and validate an offline Week-7 Guardrail v2 evaluation JSONL file."""
    cases = [
        GuardrailV2EvalCase.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    validate_guardrail_v2_eval_cases(cases)
    return cases


def validate_guardrail_v2_eval_cases(cases: Sequence[GuardrailV2EvalCase]) -> None:
    """Enforce unique IDs, all 6 ClaimKinds, all 5 ProvenanceRefs, and scenario tags."""
    ids = [c.case_id for c in cases]
    if not cases or len(ids) != len(set(ids)):
        raise ValueError("Guardrail v2 evaluation cases require unique non-empty IDs")

    seen_kinds = {claim.kind for case in cases for claim in case.claims}
    missing_kinds = sorted(kind.value for kind in ClaimKind if kind not in seen_kinds)
    if missing_kinds:
        raise ValueError(f"Week-7 dataset missing ClaimKind coverage: {missing_kinds}")

    seen_ref_types = {
        ref.ref_type for case in cases for claim in case.claims for ref in claim.provenance_refs
    }
    expected_ref_types = {
        "user_message",
        "user_document",
        "canonical_law",
        "calculator",
        "decision_rule",
    }
    missing_refs = sorted(expected_ref_types - seen_ref_types)
    if missing_refs:
        raise ValueError(f"Week-7 dataset missing ProvenanceRef type coverage: {missing_refs}")

    all_tags = {tag for case in cases for tag in case.tags}
    missing_tags = sorted(_REQUIRED_TAGS - all_tags)
    if missing_tags:
        raise ValueError(f"Week-7 dataset missing required tag coverage: {missing_tags}")


def evaluate_guardrail_v2(
    cases: Sequence[GuardrailV2EvalCase],
    *,
    canonical_registry: CanonicalSourceRegistry | None = None,
    scorer: SemanticScorer | None = None,
) -> GuardrailV2EvalRun:
    """Deterministically evaluate Week-7 Guardrail v2 without LLM or network calls."""
    registry = (
        CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
        if canonical_registry is None
        else canonical_registry
    )
    default_scorer: SemanticScorer = TokenCosineScorer() if scorer is None else scorer
    default_service = DecisionSupportGuardrailService(
        CitationGuardrailService(registry, default_scorer)
    )

    outcomes: list[GuardrailV2CaseOutcome] = []
    mismatched_ids: list[str] = []
    claim_count = 0
    correct_claim_status = 0
    non_supported_count = 0
    false_supported_count = 0
    unsupported_app_total = 0
    unsupported_app_released = 0
    released_ref_total = 0
    released_ref_valid = 0
    adv_ref_cases = 0
    adv_ref_detected = 0
    required_reason_misses = 0
    kind_counts: Counter[str] = Counter()
    ref_counts: Counter[str] = Counter()

    for case in cases:
        for claim in case.claims:
            kind_counts[claim.kind.value] += 1
            for ref in claim.provenance_refs:
                ref_counts[ref.ref_type] += 1

        service = (
            default_service
            if case.custom_semantic_score is None
            else DecisionSupportGuardrailService(
                CitationGuardrailService(
                    registry, _ConstantSemanticScorer(case.custom_semantic_score)
                )
            )
        )
        res = service.verify_claims(case.claims, case.context, policy=case.policy)
        actual_statuses = {v.claim_id: v.status for v in res.claims}
        actual_released_ids = tuple(c.claim_id for c in res.released_claims)
        all_reasons_set: set[str] = set(res.warnings)
        for v in res.claims:
            all_reasons_set.update(r.value for r in v.reason_codes)
            all_reasons_set.update(r.value for r in v.legacy_reason_codes)
        actual_reasons = tuple(sorted(all_reasons_set))

        for claim_id, expected_status in case.expected_claim_statuses.items():
            claim_count += 1
            actual_st = actual_statuses.get(claim_id)
            if actual_st is expected_status:
                correct_claim_status += 1
            if expected_status is not VerificationStatus.SUPPORTED:
                non_supported_count += 1
                if actual_st is VerificationStatus.SUPPORTED:
                    false_supported_count += 1

        unsupported_app_total += res.unsupported_application_claim_count
        unsupported_app_released += res.unsupported_application_claim_released
        released_ref_total += res.released_total_provenance_refs
        released_ref_valid += res.released_valid_provenance_refs

        has_issues = bool(res.provenance_issues)
        if case.expected_has_provenance_issues:
            adv_ref_cases += 1
            if has_issues and res.status is not VerificationStatus.SUPPORTED:
                adv_ref_detected += 1

        missing_reasons = [
            req for req in case.expected_required_reason_codes if req not in all_reasons_set
        ]
        required_reason_misses += len(missing_reasons)

        matched = (
            res.status is case.expected_overall_status
            and actual_statuses == case.expected_claim_statuses
            and actual_released_ids == tuple(case.expected_released_claim_ids)
            and has_issues == case.expected_has_provenance_issues
            and not missing_reasons
            and res.unsupported_application_claim_released == 0
        )
        if not matched:
            mismatched_ids.append(case.case_id)

        outcomes.append(
            GuardrailV2CaseOutcome(
                case_id=case.case_id,
                actual_overall_status=res.status,
                actual_claim_statuses=actual_statuses,
                actual_released_claim_ids=actual_released_ids,
                actual_reason_codes=actual_reasons,
                has_provenance_issues=has_issues,
                unsupported_application_claim_released=res.unsupported_application_claim_released,
                matched=matched,
            )
        )

    matched_cases = len(cases) - len(mismatched_ids)
    metrics = GuardrailV2Metrics(
        case_count=len(cases),
        exact_case_match_count=matched_cases,
        case_exact_match_rate=_ratio(matched_cases, len(cases)),
        claim_count=claim_count,
        correct_claim_status_count=correct_claim_status,
        guardrail_v2_claim_status_accuracy=_ratio(correct_claim_status, claim_count),
        non_supported_claim_count=non_supported_count,
        false_supported_count=false_supported_count,
        guardrail_v2_false_supported_rate=_ratio(false_supported_count, non_supported_count),
        unsupported_application_claim_total=unsupported_app_total,
        unsupported_application_claim_released=unsupported_app_released,
        released_provenance_ref_count=released_ref_total,
        released_provenance_valid_count=released_ref_valid,
        provenance_integrity_rate=_ratio(released_ref_valid, released_ref_total),
        adversarial_invalid_ref_case_count=adv_ref_cases,
        adversarial_invalid_ref_detected_count=adv_ref_detected,
        adversarial_provenance_detection_rate=_ratio(adv_ref_detected, adv_ref_cases),
        required_reason_miss_count=required_reason_misses,
        per_kind_claim_counts=dict(sorted(kind_counts.items())),
        per_ref_type_counts=dict(sorted(ref_counts.items())),
    )
    return GuardrailV2EvalRun(
        outcomes=tuple(outcomes),
        metrics=metrics,
        mismatched_case_ids=tuple(mismatched_ids),
    )

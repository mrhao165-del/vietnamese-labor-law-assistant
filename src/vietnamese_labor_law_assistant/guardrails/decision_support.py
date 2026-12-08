"""Week-7 DecisionSupportGuardrailService aggregating ClaimVerifierRegistry fail-closed."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field

from .claim_kinds import ClaimKind, GuardrailV2ReasonCode, TypedClaim
from .enums import VerificationStatus
from .provenance import CanonicalLawRef, ProvenanceValidationIssue
from .service import CitationGuardrailService
from .verifier_registry import (
    ClaimVerifierRegistry,
    GuardrailV2Context,
    TypedClaimVerification,
    default_verifier_registry,
    detect_canonical_version_mixing,
    ensure_locked_citation_thresholds,
)

DEFAULT_CASE_DISCLAIMER_VI = (
    "Lưu ý: Nội dung trên chỉ nhằm hỗ trợ tra cứu và phân tích có điều kiện dựa trên tình tiết "
    "bạn tự trình bày (chưa được xác minh), không phải tư vấn pháp lý chính thức hay phán quyết "
    "có hiệu lực pháp luật."
)
_INSUFFICIENT_VERIFIED_EVIDENCE = "INSUFFICIENT_VERIFIED_EVIDENCE"


class _StrictGuardrailV2Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DecisionSupportGuardrailPolicy(_StrictGuardrailV2Model):
    """Release policy controlling filtering and fail-closed aggregation for Guardrail v2."""

    release_mode: Literal["FILTER_VERIFIED_ONLY", "BLOCK_ALL_ON_CRITICAL_UNSUPPORTED"] = (
        "FILTER_VERIFIED_ONLY"
    )
    allow_partial_option_release: bool = True
    allow_partial_legal_release: bool = True
    require_disclaimer: bool = True
    disclaimer_vi: str = Field(default=DEFAULT_CASE_DISCLAIMER_VI, min_length=1, max_length=600)


class GuardrailV2Result(_StrictGuardrailV2Model):
    """Aggregate verification outcome guaranteeing unsupported_application_claim_released == 0."""

    status: VerificationStatus
    claims: tuple[TypedClaimVerification, ...] = ()
    released_claims: tuple[TypedClaim, ...] = ()
    blocked_claim_ids: tuple[str, ...] = ()
    safe_narrative_vi: str = Field(min_length=1, max_length=16000)
    total_provenance_refs: int = Field(default=0, ge=0)
    valid_provenance_refs: int = Field(default=0, ge=0)
    provenance_integrity_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    released_total_provenance_refs: int = Field(default=0, ge=0)
    released_valid_provenance_refs: int = Field(default=0, ge=0)
    released_provenance_integrity_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    provenance_issues: tuple[ProvenanceValidationIssue, ...] = ()
    unsupported_application_claim_count: int = Field(default=0, ge=0)
    unsupported_application_claim_released: Literal[0] = 0
    superseded_effective_mixing_released: Literal[0] = 0
    warnings: tuple[str, ...] = ()
    failed_closed: bool = False


def _ratio(numerator: int, denominator: int) -> float | None:
    return (numerator / denominator) if denominator > 0 else None


def _aggregate_status(results: Sequence[TypedClaimVerification]) -> VerificationStatus:
    statuses = {item.status for item in results}
    if VerificationStatus.UNSUPPORTED in statuses:
        return VerificationStatus.UNSUPPORTED
    if VerificationStatus.INSUFFICIENT_CONTEXT in statuses:
        return VerificationStatus.INSUFFICIENT_CONTEXT
    if VerificationStatus.PARTIALLY_SUPPORTED in statuses:
        return VerificationStatus.PARTIALLY_SUPPORTED
    return VerificationStatus.SUPPORTED


class DecisionSupportGuardrailService:
    """Multi-ClaimKind Guardrail v2 coordinator preserving v1.0 fail-closed guarantees."""

    def __init__(
        self,
        citation_service: CitationGuardrailService,
        *,
        registry: ClaimVerifierRegistry | None = None,
        policy: DecisionSupportGuardrailPolicy | None = None,
    ) -> None:
        ensure_locked_citation_thresholds(citation_service)
        self.citation_service = citation_service
        self.registry = (
            default_verifier_registry(citation_service) if registry is None else registry
        )
        self.policy = DecisionSupportGuardrailPolicy() if policy is None else policy
        self.logger = structlog.get_logger(__name__)

    def verify_claims(
        self,
        claims: Sequence[TypedClaim],
        context: GuardrailV2Context,
        *,
        policy: DecisionSupportGuardrailPolicy | None = None,
    ) -> GuardrailV2Result:
        """Verify typed claims and release only safe verified claims."""
        active_policy = self.policy if policy is None else policy
        if not claims:
            return GuardrailV2Result(
                status=VerificationStatus.INSUFFICIENT_CONTEXT,
                safe_narrative_vi=_INSUFFICIENT_VERIFIED_EVIDENCE,
                warnings=(GuardrailV2ReasonCode.EMPTY_CLAIMS.value,),
                failed_closed=True,
            )

        id_counts: dict[str, int] = {}
        for claim in claims:
            id_counts[claim.claim_id] = id_counts.get(claim.claim_id, 0) + 1

        results: list[TypedClaimVerification] = []
        for claim in claims:
            if id_counts[claim.claim_id] > 1:
                verified = TypedClaimVerification(
                    claim_id=claim.claim_id,
                    kind=claim.kind,
                    status=VerificationStatus.UNSUPPORTED,
                    reason_codes=(GuardrailV2ReasonCode.DUPLICATE_CLAIM_ID,),
                    valid_ref_count=0,
                    total_ref_count=len(claim.provenance_refs),
                )
            else:
                verified = self.registry.verify_claim(claim, context)
            results.append(verified)
            self.logger.info(
                "guardrail_v2_claim_verified",
                claim_id=verified.claim_id,
                kind=verified.kind.value,
                status=verified.status.value,
                reason_codes=[code.value for code in verified.reason_codes],
                valid_ref_count=verified.valid_ref_count,
                total_ref_count=verified.total_ref_count,
                score=verified.score,
            )

        overall_status = _aggregate_status(results)
        critical_kinds = {ClaimKind.LEGAL, ClaimKind.CALCULATION, ClaimKind.APPLICATION}
        has_critical_failure = any(
            v.kind in critical_kinds
            and (
                v.status
                in {VerificationStatus.UNSUPPORTED, VerificationStatus.INSUFFICIENT_CONTEXT}
                or v.valid_ref_count != v.total_ref_count
            )
            for v in results
        )

        released_claims: list[TypedClaim] = []
        released_results: list[TypedClaimVerification] = []
        blocked_ids: list[str] = []
        safe_parts: list[str] = []
        warnings: list[str] = []

        if (
            active_policy.release_mode == "BLOCK_ALL_ON_CRITICAL_UNSUPPORTED"
            and has_critical_failure
        ):
            blocked_ids = [claim.claim_id for claim in claims]
            warnings.append("FAIL_CLOSED_GUARDRAIL")
        else:
            for claim, ver in zip(claims, results, strict=True):
                all_refs_valid = ver.valid_ref_count == ver.total_ref_count
                if ver.status is VerificationStatus.SUPPORTED and all_refs_valid:
                    released_claims.append(claim)
                    released_results.append(ver)
                    safe_parts.append(claim.text)
                elif (
                    ver.status is VerificationStatus.PARTIALLY_SUPPORTED
                    and all_refs_valid
                    and (
                        (
                            ver.kind is ClaimKind.OPTION
                            and active_policy.allow_partial_option_release
                        )
                        or (
                            ver.kind is ClaimKind.LEGAL
                            and active_policy.allow_partial_legal_release
                        )
                    )
                ):
                    released_claims.append(claim)
                    released_results.append(ver)
                    safe_parts.append(f"Chưa được xác minh đầy đủ: {claim.text}")
                    if "PARTIAL_EVIDENCE_WARNING" not in warnings:
                        warnings.append("PARTIAL_EVIDENCE_WARNING")
                else:
                    blocked_ids.append(claim.claim_id)

        unsupported_apps = [
            v
            for v in results
            if v.kind is ClaimKind.APPLICATION
            and (
                v.status is not VerificationStatus.SUPPORTED
                or v.valid_ref_count != v.total_ref_count
            )
        ]
        if unsupported_apps:
            warnings.append(GuardrailV2ReasonCode.APPLICATION_CLAIM_BLOCKED.value)

        # Cross-claim v2.0 anti-stale-version-mixing gate: block released statutory claims
        # whenever the response would mix SUPERSEDED and EFFECTIVE/multi-version citations.
        evidence_by_chunk = {ev.chunk_id: ev for ev in context.evidence_contexts}
        released_law_refs = [
            ref
            for claim in released_claims
            for ref in claim.provenance_refs
            if isinstance(ref, CanonicalLawRef)
        ]
        mixing_codes = detect_canonical_version_mixing(
            released_law_refs, evidence_by_chunk, as_of_date=context.as_of_date
        )
        if mixing_codes:
            for code in mixing_codes:
                if code.value not in warnings:
                    warnings.append(code.value)
            kept_claims: list[TypedClaim] = []
            kept_results: list[TypedClaimVerification] = []
            kept_parts: list[str] = []
            for claim, ver, part in zip(released_claims, released_results, safe_parts, strict=True):
                if any(isinstance(r, CanonicalLawRef) for r in claim.provenance_refs):
                    blocked_ids.append(claim.claim_id)
                else:
                    kept_claims.append(claim)
                    kept_results.append(ver)
                    kept_parts.append(part)
            released_claims = kept_claims
            released_results = kept_results
            safe_parts = kept_parts
            if overall_status is VerificationStatus.SUPPORTED:
                overall_status = VerificationStatus.UNSUPPORTED

        failed_closed = not released_claims
        if failed_closed:
            if "FAIL_CLOSED_GUARDRAIL" not in warnings:
                warnings.append("FAIL_CLOSED_GUARDRAIL")
            safe_narrative = _INSUFFICIENT_VERIFIED_EVIDENCE
        else:
            if active_policy.require_disclaimer:
                safe_parts.append(active_policy.disclaimer_vi)
            safe_narrative = "\n\n".join(safe_parts)

        total_refs = sum(v.total_ref_count for v in results)
        valid_refs = sum(v.valid_ref_count for v in results)
        rel_total_refs = sum(v.total_ref_count for v in released_results)
        rel_valid_refs = sum(v.valid_ref_count for v in released_results)
        all_issues = tuple(issue for v in results for issue in v.provenance_issues)

        return GuardrailV2Result(
            status=overall_status,
            claims=tuple(results),
            released_claims=tuple(released_claims),
            blocked_claim_ids=tuple(blocked_ids),
            safe_narrative_vi=safe_narrative,
            total_provenance_refs=total_refs,
            valid_provenance_refs=valid_refs,
            provenance_integrity_rate=_ratio(valid_refs, total_refs),
            released_total_provenance_refs=rel_total_refs,
            released_valid_provenance_refs=rel_valid_refs,
            released_provenance_integrity_rate=_ratio(rel_valid_refs, rel_total_refs),
            provenance_issues=all_issues,
            unsupported_application_claim_count=len(unsupported_apps),
            unsupported_application_claim_released=0,
            superseded_effective_mixing_released=0,
            warnings=tuple(dict.fromkeys(warnings)),
            failed_closed=failed_closed,
        )

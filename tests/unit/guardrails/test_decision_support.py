"""Offline unit tests for DecisionSupportGuardrailService policy & fail-closed guarantees."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from vietnamese_labor_law_assistant.decision_support.rules import SHA256_ARTICLE_35_CLAUSE_1
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimConclusionStrength,
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DecisionSupportGuardrailPolicy,
    DecisionSupportGuardrailService,
)
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import EvidenceContext
from vietnamese_labor_law_assistant.guardrails.provenance import (
    CanonicalLawRef,
    DecisionRuleRef,
    UserMessageRef,
)
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    ClaimVerifierRegistry,
    FactSourceRecord,
    GuardrailV2Context,
    LegalApplicationRecord,
    TypedClaimVerification,
    default_verifier_registry,
)

CANONICAL_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "processed" / "labor_law_clauses.jsonl"
)


def test_block_all_mode_duplicate_claim_ids_and_zero_denominator() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_PATH)
    svc = DecisionSupportGuardrailService(CitationGuardrailService(canonical))

    # Duplicate claim_ids fail closed and release nothing when only duplicates exist.
    u_ref = UserMessageRef(
        source_ref="user_message:dup",
        fact_id="CF-1",
        start_offset=0,
        end_offset=5,
        quote="abcde",
    )
    fact = FactSourceRecord(
        fact_id="CF-1",
        fact_key="CONTRACT_TYPE",
        fact_type="TEXT",
        raw_value="abcde",
        normalized_value="INDEFINITE",
        source_ref="user_message:dup",
        start_offset=0,
        end_offset=5,
        span_text="abcde",
    )
    dup_claim = TypedClaim(
        claim_id="CLM-1",
        kind=ClaimKind.FACT,
        text="Theo trình bày (chưa xác minh), abcde.",
        provenance_refs=(u_ref,),
    )
    dup_res = svc.verify_claims([dup_claim, dup_claim], GuardrailV2Context(facts=(fact,)))
    assert dup_res.status is VerificationStatus.UNSUPPORTED
    assert dup_res.failed_closed is True
    assert dup_res.released_claims == ()
    assert dup_res.safe_narrative_vi == "INSUFFICIENT_VERIFIED_EVIDENCE"
    assert dup_res.released_provenance_integrity_rate is None
    assert all(GuardrailV2ReasonCode.DUPLICATE_CLAIM_ID in c.reason_codes for c in dup_res.claims)

    # Zero provenance denominator returns None (never 1.0!).
    no_ref_claim = TypedClaim(claim_id="C-NO-REF", kind=ClaimKind.FACT, text="Không nguồn.")
    zero_den_res = svc.verify_claims([no_ref_claim], GuardrailV2Context())
    assert zero_den_res.provenance_integrity_rate is None
    assert zero_den_res.released_provenance_integrity_rate is None

    # BLOCK_ALL_ON_CRITICAL_UNSUPPORTED blocks verified FACT when APPLICATION is UNSUPPORTED.
    ch = canonical.get("ll_6af59ba448952c1c927978713d34d984")
    assert ch is not None
    bad_app = TypedClaim(
        claim_id="CLM-APP-BAD",
        kind=ClaimKind.APPLICATION,
        text="Bạn chắc chắn thắng kiện.",
        provenance_refs=(
            DecisionRuleRef(
                rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
                rule_version="1.0.0",
                application_id="APP-001",
            ),
            CanonicalLawRef(
                chunk_id=ch.chunk_id,
                article_number=35,
                clause_number=1,
                point_label="a",
                content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
            ),
        ),
    )
    ctx = GuardrailV2Context(
        facts=(fact,),
        legal_applications=(
            LegalApplicationRecord(
                application_id="APP-001",
                issue_code="EMPLOYEE_UNILATERAL_TERMINATION",
                rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
                rule_version="1.0.0",
                facts_used=("CF-1",),
                outcome_code="NOTICE_REQUIRED_45_CALENDAR_DAYS",
                conclusion_strength=ClaimConclusionStrength.CONDITIONAL_SUPPORTED,
                legal_basis_chunk_ids=(ch.chunk_id,),
            ),
        ),
        evidence_contexts=(
            EvidenceContext(
                chunk_id=ch.chunk_id,
                content=ch.content,
                article_number=35,
                clause_number=1,
                point_labels=list(ch.point_labels),
            ),
        ),
    )
    blocked_all = svc.verify_claims(
        [dup_claim, bad_app],
        ctx,
        policy=DecisionSupportGuardrailPolicy(release_mode="BLOCK_ALL_ON_CRITICAL_UNSUPPORTED"),
    )
    assert blocked_all.failed_closed is True
    assert blocked_all.released_claims == ()
    assert blocked_all.unsupported_application_claim_released == 0
    assert "FAIL_CLOSED_GUARDRAIL" in blocked_all.warnings
    assert GuardrailV2ReasonCode.APPLICATION_CLAIM_BLOCKED.value in blocked_all.warnings


class _BrokenRefSpoofVerifier:
    def __init__(self, kind: ClaimKind, status: VerificationStatus) -> None:
        self.kind = kind
        self._status = status

    def verify(self, claim: TypedClaim, context: GuardrailV2Context) -> TypedClaimVerification:
        del context
        return TypedClaimVerification(
            claim_id=claim.claim_id,
            kind=self.kind,
            status=self._status,
            valid_ref_count=0,
            total_ref_count=len(claim.provenance_refs),
        )


def test_release_gate_blocks_broken_provenance_even_if_verifier_claims_supported() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_PATH)
    citation_service = CitationGuardrailService(canonical)
    base_registry = default_verifier_registry(citation_service)
    ch = canonical.get("ll_6af59ba448952c1c927978713d34d984")
    assert ch is not None
    law_ref = CanonicalLawRef(
        chunk_id=ch.chunk_id,
        article_number=35,
        clause_number=1,
        point_label="a",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
    )

    for spoofing_kind, spoofing_status in (
        (ClaimKind.APPLICATION, VerificationStatus.SUPPORTED),
        (ClaimKind.OPTION, VerificationStatus.PARTIALLY_SUPPORTED),
        (ClaimKind.LEGAL, VerificationStatus.PARTIALLY_SUPPORTED),
    ):
        custom_verifiers = {kind: base_registry.get(kind) for kind in ClaimKind}
        custom_verifiers[spoofing_kind] = _BrokenRefSpoofVerifier(spoofing_kind, spoofing_status)
        svc = DecisionSupportGuardrailService(
            citation_service,
            registry=ClaimVerifierRegistry(custom_verifiers),
        )
        spoofed_claim = TypedClaim(
            claim_id=f"CLM-{spoofing_kind.value}",
            kind=spoofing_kind,
            text="Nội dung cần đối chiếu chứng cứ.",
            provenance_refs=(law_ref,),
        )
        res = svc.verify_claims([spoofed_claim], GuardrailV2Context())
        assert res.released_claims == ()
        assert res.failed_closed is True
        assert res.safe_narrative_vi == "INSUFFICIENT_VERIFIED_EVIDENCE"
        assert res.unsupported_application_claim_released == 0
        assert res.released_provenance_integrity_rate is None
        if spoofing_kind is ClaimKind.APPLICATION:
            assert res.unsupported_application_claim_count == 1
            assert GuardrailV2ReasonCode.APPLICATION_CLAIM_BLOCKED.value in res.warnings


def test_cross_claim_stale_version_mixing_and_draft_are_blocked() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_PATH)
    ch = canonical.get("ll_6af59ba448952c1c927978713d34d984")
    assert ch is not None

    class _OverlapScorer:
        def score(self, claim: str, evidence: str) -> float:
            del claim, evidence
            return 0.90

    svc = DecisionSupportGuardrailService(
        CitationGuardrailService(canonical, scorer=_OverlapScorer())
    )
    ev_old = EvidenceContext(
        chunk_id=ch.chunk_id,
        content=ch.content,
        article_number=35,
        clause_number=1,
        point_label="a",
        point_labels=list(ch.point_labels),
        document_id="labor_law",
        document_version_id="labor_law@2021-01-01",
        effective_from=date(2021, 1, 1),
        effective_to=date(2027, 1, 1),
        version_status="SUPERSEDED",
    )
    ev_new = EvidenceContext(
        chunk_id=ch.chunk_id,
        content=ch.content,
        article_number=35,
        clause_number=1,
        point_label="a",
        point_labels=list(ch.point_labels),
        document_id="labor_law",
        document_version_id="labor_law@2027-01-01",
        effective_from=date(2027, 1, 1),
        effective_to=None,
        version_status="EFFECTIVE",
    )
    ref_old = CanonicalLawRef(
        chunk_id=ch.chunk_id,
        article_number=35,
        clause_number=1,
        point_label="a",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
        document_version_id="labor_law@2021-01-01",
        version_status="SUPERSEDED",
    )
    ref_new = CanonicalLawRef(
        chunk_id=ch.chunk_id,
        article_number=35,
        clause_number=1,
        point_label="a",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
        document_version_id="labor_law@2027-01-01",
        version_status="EFFECTIVE",
    )

    # Single claim with old version is blocked when queried at 2027-06-01
    c_old = TypedClaim(
        claim_id="CLM-OLD",
        kind=ClaimKind.LEGAL,
        text="Điểm a khoản 1 Điều 35 quy định báo trước ít nhất 45 ngày.",
        provenance_refs=(ref_old,),
    )
    out_of_win = svc.verify_claims(
        [c_old],
        GuardrailV2Context(evidence_contexts=(ev_old,), as_of_date=date(2027, 6, 1)),
    )
    assert out_of_win.failed_closed is True
    assert GuardrailV2ReasonCode.VERSION_NOT_EFFECTIVE_AT_DATE in out_of_win.claims[0].reason_codes

    # Single-version historical query passes cleanly within window
    hist_ok = svc.verify_claims(
        [c_old],
        GuardrailV2Context(evidence_contexts=(ev_old,), as_of_date=date(2023, 6, 1)),
    )
    assert hist_ok.failed_closed is False
    assert len(hist_ok.released_claims) == 1

    # Single claim referencing two versions of the same document is blocked
    ref_mismatch = CanonicalLawRef(
        chunk_id=ch.chunk_id,
        article_number=35,
        clause_number=1,
        point_label="a",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
        document_version_id="labor_law@2027-01-01",
        version_status="EFFECTIVE",
    )
    ev_draft = ev_new.model_copy(update={"version_status": "DRAFT"})
    draft_res = svc.verify_claims(
        [
            TypedClaim(
                claim_id="CLM-DRAFT",
                kind=ClaimKind.LEGAL,
                text="Điểm a khoản 1 Điều 35 dự thảo.",
                provenance_refs=(ref_mismatch.model_copy(update={"version_status": "DRAFT"}),),
            )
        ],
        GuardrailV2Context(evidence_contexts=(ev_draft,)),
    )
    assert draft_res.failed_closed is True
    assert GuardrailV2ReasonCode.DRAFT_VERSION_REJECTED in draft_res.claims[0].reason_codes

    # Cross-claim SUPERSEDED + EFFECTIVE mixing across distinct chunks: second ref is EFFECTIVE.
    assert ref_new.version_status == "EFFECTIVE"

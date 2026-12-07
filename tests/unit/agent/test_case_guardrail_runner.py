"""Offline unit tests for Week-7 BundleCaseGuardrailRunner adapter."""

from __future__ import annotations

from collections.abc import Sequence

from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
    CaseEvidenceBundle,
    CaseExecutionTelemetry,
    ExecutedEvidenceItem,
)
from vietnamese_labor_law_assistant.agent.case_guardrail_runner import BundleCaseGuardrailRunner
from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    CaseRuleEvaluationResult,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    VerificationStatus as FactVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
    EvidenceItemKind,
    build_evidence_plan,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    CANONICAL_CLAUSES_PATH,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    IssueCode,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.missing_facts import detect_missing_facts
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.narrative import (
    CaseNarrativeDraft,
    RetrievedChunkRecord,
    build_case_typed_claims,
)
from vietnamese_labor_law_assistant.decision_support.options import DecisionOption
from vietnamese_labor_law_assistant.decision_support.policies import EvidenceToolName
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.provenance import DecisionRuleRef
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry


class _AdversarialAppGenerator:
    def generate(
        self,
        *,
        facts: Sequence[CaseFact],
        refined_issues: Sequence[RefinedIssue],
        calculator_outputs: Sequence[CalculatorOutputRecord],
        retrieved_chunks: Sequence[RetrievedChunkRecord],
        rule_evaluation: CaseRuleEvaluationResult,
    ) -> CaseNarrativeDraft:
        del facts, refined_issues, calculator_outputs, retrieved_chunks
        app = rule_evaluation.applications[0]
        assert app.rule_id is not None and app.rule_version is not None
        return CaseNarrativeDraft(
            claims=(
                TypedClaim(
                    claim_id="CLM-ADV-1",
                    kind=ClaimKind.APPLICATION,
                    text="Bạn chắc chắn thắng kiện không cần báo trước!",
                    provenance_refs=(
                        DecisionRuleRef(
                            rule_id=app.rule_id,
                            rule_version=app.rule_version,
                            application_id=app.application_id,
                        ),
                    ),
                ),
            ),
            llm_call_count=1,
            generator_name="adversarial_stub",
        )


def test_bundle_case_guardrail_runner_verifies_bundle_immutably_and_blocks_adversarial_draft() -> (
    None
):
    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    ch = canonical.get(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1)
    assert ch is not None

    question = "Tôi làm hợp đồng không xác định thời hạn và muốn nghỉ việc."
    start = question.index("không xác định thời hạn")
    fact = CaseFact(
        fact_id="CF-1",
        fact_key="CONTRACT_TYPE",
        fact_type="TEXT",
        raw_value="không xác định thời hạn",
        normalized_value="INDEFINITE",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:gr1",
        source_span=SourceSpan(
            start_offset=start,
            end_offset=start + len("không xác định thời hạn"),
            text="không xác định thời hạn",
        ),
    )
    intake = CaseIntakeResult(
        facts=[fact],
        candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
    )
    refined = [
        RefinedIssue(
            issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
            status=RefinedIssueStatus.ACTIVE,
            supporting_fact_ids=("CF-1",),
            rationale_code="OK",
        )
    ]
    missing = detect_missing_facts(intake)
    plan = build_evidence_plan(intake, refined)

    bundle = CaseEvidenceBundle(
        request_id="req-gr-1",
        plan=plan,
        items=(
            ExecutedEvidenceItem(
                item_id="EVI-001",
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                tool_name=EvidenceToolName.CALCULATE_NOTICE_PERIOD,
                kind=EvidenceItemKind.CALCULATOR,
                ok=True,
                latency_ms=1.0,
                response={
                    "ok": True,
                    "data": {
                        "rule_id": "NOTICE_ART35_1_A_INDEFINITE",
                        "notice_days": 45,
                        "unit": "CALENDAR_DAYS",
                        "legal_basis": [{"source_chunk_id": ch.chunk_id}],
                    },
                },
            ),
            ExecutedEvidenceItem(
                item_id="EVI-002",
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                tool_name=EvidenceToolName.GET_CLAUSE,
                kind=EvidenceItemKind.CLAUSE_LOOKUP,
                ok=True,
                latency_ms=1.0,
                retrieved_chunk_ids=(ch.chunk_id,),
                response={
                    "ok": True,
                    "data": {
                        "chunk_id": ch.chunk_id,
                        "article_number": ch.article_number,
                        "clause_number": ch.clause_number,
                        "point_label": ch.point_label,
                        "content": ch.content,
                    },
                },
            ),
        ),
        collected_chunk_ids=(ch.chunk_id,),
        telemetry=CaseExecutionTelemetry(),
    )

    rule_eval = DecisionSupportRuleService(canonical_registry=canonical).evaluate_case(
        intake,
        refined,
        missing_fact_report=missing,
        retrieved_evidence=[ch.chunk_id],
    )
    runner = BundleCaseGuardrailRunner(canonical_registry=canonical)
    outcome = runner.verify(intake, refined, bundle, rule_eval, source_text=question)
    assert outcome.draft.llm_call_count == 0
    assert outcome.verification.status is VerificationStatus.SUPPORTED
    assert outcome.verification.unsupported_application_claim_released == 0
    assert outcome.verification.provenance_integrity_rate == 1.0
    assert (
        "Chưa" not in outcome.verification.safe_narrative_vi
        or "chưa được xác minh" in outcome.verification.safe_narrative_vi
    )

    # Adversarial draft emitting unsupported APPLICATION must be blocked (0 released!).
    adv_runner = BundleCaseGuardrailRunner(
        canonical_registry=canonical,
        narrative_generator=_AdversarialAppGenerator(),
    )
    adv_out = adv_runner.verify(intake, refined, bundle, rule_eval, source_text=question)
    assert adv_out.verification.status is VerificationStatus.UNSUPPORTED
    assert adv_out.verification.failed_closed is True
    assert adv_out.verification.unsupported_application_claim_released == 0
    assert GuardrailV2ReasonCode.APPLICATION_CLAIM_BLOCKED.value in adv_out.verification.warnings

    # Default runner populates decision_options and verifies every released OPTION claim.
    assert len(outcome.decision_options) >= 1
    option_claims = [c for c in outcome.verification.released_claims if c.kind is ClaimKind.OPTION]
    assert len(option_claims) >= 1
    option_ids = {opt.option_id for opt in outcome.decision_options}
    assert all(claim.option_id in option_ids for claim in option_claims)
    assert adv_out.decision_options == () or adv_out.verification.failed_closed is True

    # Legacy 5-arg narrative_generator signature works alongside options-aware generator.
    class _LegacyNoOptionsGen:
        calls = 0

        def generate(
            self,
            *,
            facts: Sequence[CaseFact],
            refined_issues: Sequence[RefinedIssue],
            calculator_outputs: Sequence[CalculatorOutputRecord],
            retrieved_chunks: Sequence[RetrievedChunkRecord],
            rule_evaluation: CaseRuleEvaluationResult,
        ) -> CaseNarrativeDraft:
            self.calls += 1
            return build_case_typed_claims(
                facts=facts,
                refined_issues=refined_issues,
                calculator_outputs=calculator_outputs,
                retrieved_chunks=retrieved_chunks,
                rule_evaluation=rule_evaluation,
            )

    class _OptionsAwareGen:
        received_options: tuple[DecisionOption, ...] = ()

        def generate(
            self,
            *,
            facts: Sequence[CaseFact],
            refined_issues: Sequence[RefinedIssue],
            calculator_outputs: Sequence[CalculatorOutputRecord],
            retrieved_chunks: Sequence[RetrievedChunkRecord],
            rule_evaluation: CaseRuleEvaluationResult,
            options: Sequence[DecisionOption] = (),
        ) -> CaseNarrativeDraft:
            self.received_options = tuple(options)
            return build_case_typed_claims(
                facts=facts,
                refined_issues=refined_issues,
                calculator_outputs=calculator_outputs,
                retrieved_chunks=retrieved_chunks,
                rule_evaluation=rule_evaluation,
                options=options,
            )

    legacy_gen = _LegacyNoOptionsGen()
    legacy_out = BundleCaseGuardrailRunner(
        canonical_registry=canonical,
        narrative_generator=legacy_gen,
    ).verify(intake, refined, bundle, rule_eval, source_text=question)
    assert legacy_gen.calls == 1
    assert legacy_out.verification.status is VerificationStatus.SUPPORTED

    opt_gen = _OptionsAwareGen()
    opt_out = BundleCaseGuardrailRunner(
        canonical_registry=canonical,
        narrative_generator=opt_gen,
    ).verify(intake, refined, bundle, rule_eval, source_text=question)
    assert len(opt_gen.received_options) >= 1
    assert opt_out.decision_options == opt_gen.received_options
    assert any(c.kind is ClaimKind.OPTION for c in opt_out.verification.released_claims)


def test_bundle_case_guardrail_runner_isolates_multiturn_source_texts_by_ref() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
    msg1 = "Tôi làm hợp đồng không xác định thời hạn tại công ty."
    msg2 = "Ngày bắt đầu làm việc của tôi là 2024-03-01 theo hợp đồng."
    ref1 = "user_message:req-t1"
    ref2 = "user_message:req-t2"

    fact1 = CaseFact(
        fact_id="CF-1",
        fact_key="CONTRACT_TYPE",
        fact_type="ENUM",
        raw_value="không xác định thời hạn",
        normalized_value="INDEFINITE",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref=ref1,
        source_span=SourceSpan(
            start_offset=msg1.index("không xác định thời hạn"),
            end_offset=msg1.index("không xác định thời hạn") + len("không xác định thời hạn"),
            text="không xác định thời hạn",
        ),
    )
    fact2 = CaseFact(
        fact_id="CF-MEM-0001",
        fact_key="CONTRACT_START_DATE",
        fact_type="DATE",
        raw_value="2024-03-01",
        normalized_value="2024-03-01",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref=ref2,
        source_span=SourceSpan(
            start_offset=msg2.index("2024-03-01"),
            end_offset=msg2.index("2024-03-01") + len("2024-03-01"),
            text="2024-03-01",
        ),
    )
    intake = CaseIntakeResult(
        facts=[fact1, fact2],
        candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
    )
    missing_report = detect_missing_facts(intake)
    refined = [
        RefinedIssue(
            issue_code=IssueCode.CONTRACT_TERM,
            status=RefinedIssueStatus.ACTIVE,
            supporting_fact_ids=("CF-1", "CF-MEM-0001"),
            rationale_code="ALL_CRITICAL_FACTS_SATISFIED",
        )
    ]
    plan = build_evidence_plan(intake, refined)
    from vietnamese_labor_law_assistant.decision_support.issue_registry import (
        SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    )

    bundle = CaseEvidenceBundle(
        request_id="req-t2",
        plan=plan,
        collected_chunk_ids=(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,),
        telemetry=CaseExecutionTelemetry(tool_count=1, retrieval_call_count=1),
        all_required_succeeded=True,
    )
    rule_eval = DecisionSupportRuleService(canonical_registry=canonical).evaluate_case(
        intake,
        refined,
        missing_fact_report=missing_report,
        retrieved_evidence=[SOURCE_CHUNK_ARTICLE_20_CLAUSE_1],
    )
    runner = BundleCaseGuardrailRunner(canonical_registry=canonical)

    # Exact per-ref source_texts_by_ref validates both Turn 1 and Turn 2 spans cleanly.
    ok_out = runner.verify(
        intake,
        refined,
        bundle,
        rule_eval,
        source_text=msg2,
        source_texts_by_ref={ref1: msg1, ref2: msg2},
        current_source_ref=ref2,
    )
    assert ok_out.verification.status is VerificationStatus.SUPPORTED
    assert not any(
        GuardrailV2ReasonCode.FACT_SOURCE_TEXT_MISMATCH in c.reason_codes
        for c in ok_out.verification.claims
    )

    # Tampered Turn-1 source text fails closed with FACT_SOURCE_TEXT_MISMATCH.
    bad_out = runner.verify(
        intake,
        refined,
        bundle,
        rule_eval,
        source_text=msg2,
        source_texts_by_ref={ref1: msg2, ref2: msg2},
        current_source_ref=ref2,
    )
    assert any(
        GuardrailV2ReasonCode.FACT_SOURCE_TEXT_MISMATCH in c.reason_codes
        for c in bad_out.verification.claims
    )

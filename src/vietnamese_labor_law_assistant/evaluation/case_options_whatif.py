"""Offline evaluator for Week-8 DecisionOption, controlled What-If, and hedging gates."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    CaseRuleEvaluationResult,
)
from vietnamese_labor_law_assistant.decision_support.issue_refinement import refine_issues
from vietnamese_labor_law_assistant.decision_support.issue_registry import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.decision_support.missing_facts import detect_missing_facts
from vietnamese_labor_law_assistant.decision_support.models import CaseIntakeResult
from vietnamese_labor_law_assistant.decision_support.narrative import build_case_typed_claims
from vietnamese_labor_law_assistant.decision_support.options import (
    build_decision_options,
    to_decision_option_records,
)
from vietnamese_labor_law_assistant.decision_support.rules import default_decision_rule_registry
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.decision_support.what_if import (
    WhatIfOverride,
    compare_what_if,
)
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimConclusionStrength,
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DecisionSupportGuardrailService,
)
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import EvidenceContext
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    CalculatorCallRecord,
    FactSourceRecord,
    GuardrailV2Context,
    LegalApplicationRecord,
)

_OVERCLAIM_REASON_CODES: frozenset[GuardrailV2ReasonCode] = frozenset(
    {
        GuardrailV2ReasonCode.STRENGTH_OVERCLAIM,
        GuardrailV2ReasonCode.OPTION_CERTAINTY_OVERCLAIM,
        GuardrailV2ReasonCode.HEDGING_POLICY_VIOLATION,
    }
)


class _StrictEvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class OptionsWhatIfEvalCase(_StrictEvalModel):
    """Single deterministic evaluation case covering options, what-if, or adversarial checks."""

    case_id: str = Field(min_length=1, max_length=64)
    category: Literal[
        "rule_option_pipeline",
        "fail_closed_incomplete",
        "what_if",
        "adversarial_overclaim",
    ]
    intake: CaseIntakeResult
    calculator_outputs: tuple[CalculatorOutputRecord, ...] = ()
    retrieved_chunk_ids: tuple[str, ...] = ()
    what_if_overrides: tuple[WhatIfOverride, ...] = ()
    override_calculator_outputs: tuple[CalculatorOutputRecord, ...] | None = None
    adversarial_claim: TypedClaim | None = None
    expected_rule_ids: tuple[str, ...] = ()
    expected_min_option_count: int = Field(default=0, ge=0)
    expected_exact_option_count: int | None = Field(default=None, ge=0)
    expected_guardrail_status: VerificationStatus | None = None
    expected_changed_outcomes_contains: tuple[str, ...] = ()
    expected_recalc_required: bool | None = None
    expected_override_rule_ids: tuple[str, ...] = ()
    expected_override_missing_facts: tuple[str, ...] = ()
    expected_required_reason_codes: tuple[str, ...] = ()
    expected_max_released_claims: int | None = Field(default=None, ge=0)
    tags: list[str] = Field(default_factory=list, max_length=12)
    frozen_final: bool = False
    notes: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_category_requirements(self) -> OptionsWhatIfEvalCase:
        """Ensure what_if cases provide overrides and adversarial cases supply a test claim."""
        if self.category == "what_if" and not self.what_if_overrides:
            raise ValueError("what_if case requires non-empty what_if_overrides")
        if self.category == "adversarial_overclaim" and self.adversarial_claim is None:
            raise ValueError("adversarial_overclaim case requires adversarial_claim")
        return self


class OptionsWhatIfCaseOutcome(_StrictEvalModel):
    """Per-case execution summary comparing actual outputs against expected invariants."""

    case_id: str
    category: str
    matched: bool
    actual_rule_ids: tuple[str, ...] = ()
    actual_option_count: int = 0
    actual_guardrail_status: VerificationStatus | None = None
    actual_released_count: int = 0
    hidden_assumption_count: int = 0
    failure_reasons: tuple[str, ...] = ()


class OptionsWhatIfMetrics(_StrictEvalModel):
    """Aggregate Week-8 metrics aligned with locked RETURN_NULL_NEVER_PERFECT policy."""

    case_count: int
    exact_case_match_count: int
    case_exact_match_rate: float | None
    application_claim_count: int
    application_supported_count: int
    application_support_rate: float | None
    draft_unsupported_application_count: int
    unsupported_application_rate: float | None
    released_unsupported_application_count: int
    released_unsupported_application_rate: float | None
    option_claim_count: int
    option_supported_count: int
    option_support_rate: float | None
    recommendation_claim_count: int
    recommendation_supported_count: int
    recommendation_support_rate: float | None
    evaluated_clean_claim_count: int
    overclaim_violation_count: int
    overclaim_rate: float | None
    what_if_case_count: int
    what_if_hidden_assumption_count: int
    base_immutability_violations: int
    adversarial_overclaim_total: int
    adversarial_overclaim_detected: int
    adversarial_overclaim_detection_rate: float | None
    covered_rule_ids: tuple[str, ...]
    active_rule_coverage_rate: float | None


class OptionsWhatIfEvalRun(_StrictEvalModel):
    """Complete offline evaluation result for Week-8 Options + What-If + Hedging."""

    outcomes: tuple[OptionsWhatIfCaseOutcome, ...]
    metrics: OptionsWhatIfMetrics
    mismatched_case_ids: tuple[str, ...]


def _ratio(numerator: int, denominator: int) -> float | None:
    return (numerator / denominator) if denominator > 0 else None


def load_options_whatif_eval_cases(path: Path) -> list[OptionsWhatIfEvalCase]:
    """Load and validate an offline Week-8 JSONL evaluation dataset."""
    cases = [
        OptionsWhatIfEvalCase.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    validate_options_whatif_eval_cases(cases)
    return cases


def validate_options_whatif_eval_cases(cases: Sequence[OptionsWhatIfEvalCase]) -> None:
    """Validate uniqueness, minimum volume, 16-rule coverage, and adversarial/what-if span."""
    if len(cases) < 20:
        raise ValueError(f"expected >= 20 Week-8 eval cases, got {len(cases)}")
    seen_ids: set[str] = set()
    categories: set[str] = set()
    tags: set[str] = set()
    declared_rules: set[str] = set()
    for case in cases:
        if case.case_id in seen_ids:
            raise ValueError(f"duplicate Week-8 case_id {case.case_id!r}")
        seen_ids.add(case.case_id)
        categories.add(case.category)
        tags.update(case.tags)
        if case.category == "rule_option_pipeline":
            declared_rules.update(case.expected_rule_ids)

    missing_cats = {
        "rule_option_pipeline",
        "fail_closed_incomplete",
        "what_if",
        "adversarial_overclaim",
    } - categories
    if missing_cats:
        raise ValueError(f"missing Week-8 eval case categories: {sorted(missing_cats)}")

    all_active_rules = {rule.rule_id for rule in default_decision_rule_registry().rules}
    missing_rules = all_active_rules - declared_rules
    if missing_rules:
        raise ValueError(f"Week-8 dataset misses active DecisionRules: {sorted(missing_rules)}")

    required_tags = {
        "whatif_recalc_drop",
        "whatif_missing_fact",
        "whatif_multi_override",
        "adversarial_option_overclaim",
        "adversarial_rec_overclaim",
    }
    if not required_tags.issubset(tags):
        raise ValueError(
            f"Week-8 dataset misses required scenario tags: {sorted(required_tags - tags)}"
        )


def _build_calc_call_records(
    records: Sequence[CalculatorOutputRecord],
) -> tuple[CalculatorCallRecord, ...]:
    calls: list[CalculatorCallRecord] = []
    for rec in records:
        values: dict[str, str | int | float | bool | None] = {}
        for attr in (
            "rule_id",
            "limit_status",
            "support_status",
            "notice_required",
            "notice_days",
            "unit",
            "elapsed_days",
        ):
            val = getattr(rec, attr)
            if val is not None:
                values[attr] = val
        calls.append(
            CalculatorCallRecord(
                call_id=rec.call_id,
                tool_name=rec.tool_name,
                status="ok" if rec.ok else "error",
                rule_id=rec.rule_id,
                values=values,
                legal_chunk_ids=rec.source_chunk_ids,
            )
        )
    return tuple(calls)


def _build_evidence_contexts(
    chunk_ids: Sequence[str],
    canonical_registry: CanonicalSourceRegistry,
) -> tuple[EvidenceContext, ...]:
    contexts: list[EvidenceContext] = []
    for cid in dict.fromkeys(chunk_ids):
        chunk = canonical_registry.get(cid)
        if chunk is None:
            continue
        contexts.append(
            EvidenceContext(
                chunk_id=chunk.chunk_id,
                content=chunk.content,
                article_number=chunk.article_number,
                clause_number=chunk.clause_number,
                point_label=chunk.point_label,
                point_labels=list(chunk.point_labels),
                target_article_numbers=[chunk.article_number],
            )
        )
    return tuple(contexts)


def _to_v2_context(
    intake: CaseIntakeResult,
    rule_eval: CaseRuleEvaluationResult,
    calculator_outputs: Sequence[CalculatorOutputRecord],
    chunk_ids: Sequence[str],
    canonical_registry: CanonicalSourceRegistry,
    *,
    options: Sequence[object] = (),
) -> GuardrailV2Context:
    from vietnamese_labor_law_assistant.decision_support.options import (
        DecisionOption,
    )

    typed_options = tuple(opt for opt in options if isinstance(opt, DecisionOption))
    fact_records = tuple(
        FactSourceRecord(
            fact_id=fact.fact_id,
            fact_key=fact.fact_key,
            fact_type=fact.fact_type,
            raw_value=fact.raw_value,
            normalized_value=fact.normalized_value,
            source_ref=fact.source_ref,
            start_offset=fact.source_span.start_offset,
            end_offset=fact.source_span.end_offset,
            span_text=fact.source_span.text,
            fact_verification_status=fact.verification_status.value,  # type: ignore[arg-type]
            assertion_mode=fact.assertion_mode.value,  # type: ignore[arg-type]
        )
        for fact in intake.facts
    )
    app_records = tuple(
        LegalApplicationRecord(
            application_id=app.application_id,
            issue_code=app.issue_code.value,
            rule_id=app.rule_id,
            rule_version=app.rule_version,
            facts_used=app.facts_used,
            evidence_chunk_ids=app.evidence_chunk_ids,
            calculator_call_ids=app.calculator_call_ids,
            outcome_code=app.outcome_code,
            outcome_summary_vi=app.outcome_summary_vi,
            conclusion_strength=ClaimConclusionStrength(app.conclusion_strength.value),
            assumptions=app.assumptions,
            caveats=app.caveats,
            legal_basis_chunk_ids=tuple(dict.fromkeys(b.source_chunk_id for b in app.legal_basis)),
        )
        for app in rule_eval.applications
    )
    return GuardrailV2Context(
        facts=fact_records,
        calculator_calls=_build_calc_call_records(calculator_outputs),
        legal_applications=app_records,
        decision_options=to_decision_option_records(typed_options),
        evidence_contexts=_build_evidence_contexts(chunk_ids, canonical_registry),
    )


def evaluate_options_whatif(
    cases: Sequence[OptionsWhatIfEvalCase],
    *,
    canonical_path: Path = CANONICAL_CLAUSES_PATH,
) -> OptionsWhatIfEvalRun:
    """Evaluate Week-8 options, what-if overrides, and Guardrail v2 gates deterministically."""
    canonical = CanonicalSourceRegistry(canonical_path)
    rule_service = DecisionSupportRuleService(canonical_registry=canonical)
    guardrail_service = DecisionSupportGuardrailService(CitationGuardrailService(canonical))

    outcomes: list[OptionsWhatIfCaseOutcome] = []
    mismatched: list[str] = []

    app_claim_count = 0
    app_supported_count = 0
    draft_unsupported_app_count = 0
    released_unsupported_app_count = 0
    option_claim_count = 0
    option_supported_count = 0
    rec_claim_count = 0
    rec_supported_count = 0
    clean_claim_count = 0
    overclaim_violations = 0
    what_if_count = 0
    hidden_assumption_total = 0
    base_immutability_violations = 0
    adv_total = 0
    adv_detected = 0
    covered_rules: set[str] = set()

    for case in cases:
        failures: list[str] = []
        missing_report = detect_missing_facts(case.intake, registry=rule_service.issue_registry)
        refined = refine_issues(case.intake, missing_report, registry=rule_service.issue_registry)
        rule_eval = rule_service.evaluate_case(
            case.intake,
            refined,
            missing_fact_report=missing_report,
            calculator_outputs=case.calculator_outputs,
            retrieved_evidence=case.retrieved_chunk_ids,
        )
        actual_rules = tuple(
            app.rule_id for app in rule_eval.applications if app.rule_id is not None
        )
        options = build_decision_options(rule_eval, facts=case.intake.facts)

        if case.category in {"rule_option_pipeline", "fail_closed_incomplete"}:
            if case.expected_rule_ids and set(case.expected_rule_ids) != set(actual_rules):
                failures.append(f"rule_ids:{actual_rules}!={case.expected_rule_ids}")
            if len(options) < case.expected_min_option_count:
                failures.append(f"min_options:{len(options)}<{case.expected_min_option_count}")
            if (
                case.expected_exact_option_count is not None
                and len(options) != case.expected_exact_option_count
            ):
                failures.append(f"exact_options:{len(options)}!={case.expected_exact_option_count}")

            covered_rules.update(actual_rules)
            chunks = [
                ch
                for cid in dict.fromkeys(case.retrieved_chunk_ids)
                if (ch := canonical.get(cid)) is not None
            ]
            from vietnamese_labor_law_assistant.decision_support.narrative import (
                RetrievedChunkRecord,
            )

            retrieved_records = tuple(
                RetrievedChunkRecord(
                    chunk_id=ch.chunk_id,
                    article_number=ch.article_number,
                    clause_number=ch.clause_number,
                    point_labels=tuple(ch.point_labels),
                    content=ch.content,
                    content_sha256=ch.content_sha256,
                )
                for ch in chunks
            )
            draft = build_case_typed_claims(
                facts=case.intake.facts,
                refined_issues=refined,
                calculator_outputs=case.calculator_outputs,
                retrieved_chunks=retrieved_records,
                rule_evaluation=rule_eval,
                options=options,
            )
            if draft.llm_call_count != 0:
                failures.append("nonzero_llm_call_count")

            if draft.claims:
                v2_ctx = _to_v2_context(
                    case.intake,
                    rule_eval,
                    case.calculator_outputs,
                    case.retrieved_chunk_ids,
                    canonical,
                    options=options,
                )
                v2_res = guardrail_service.verify_claims(draft.claims, v2_ctx)
                released_unsupported_app_count += v2_res.unsupported_application_claim_released
                for cver in v2_res.claims:
                    clean_claim_count += 1
                    if _OVERCLAIM_REASON_CODES.intersection(cver.reason_codes):
                        overclaim_violations += 1
                    if cver.kind is ClaimKind.APPLICATION:
                        app_claim_count += 1
                        if cver.status is VerificationStatus.SUPPORTED:
                            app_supported_count += 1
                        else:
                            draft_unsupported_app_count += 1
                    elif cver.kind is ClaimKind.OPTION:
                        option_claim_count += 1
                        if cver.status is VerificationStatus.SUPPORTED:
                            option_supported_count += 1
                    elif cver.kind is ClaimKind.RECOMMENDATION:
                        rec_claim_count += 1
                        if cver.status is VerificationStatus.SUPPORTED:
                            rec_supported_count += 1

                if (
                    case.expected_guardrail_status is not None
                    and v2_res.status is not case.expected_guardrail_status
                ):
                    failures.append(
                        f"guardrail_status:{v2_res.status}!={case.expected_guardrail_status}"
                    )
                g_status = v2_res.status
                rel_count = len(v2_res.released_claims)
            else:
                g_status = None
                rel_count = 0
                if case.expected_guardrail_status is not None:
                    failures.append("expected_guardrail_status_on_empty_draft")

            outcome = OptionsWhatIfCaseOutcome(
                case_id=case.case_id,
                category=case.category,
                matched=not failures,
                actual_rule_ids=actual_rules,
                actual_option_count=len(options),
                actual_guardrail_status=g_status,
                actual_released_count=rel_count,
                failure_reasons=tuple(failures),
            )
        elif case.category == "what_if":
            what_if_count += 1
            before_dump = [f.model_dump(mode="json") for f in case.intake.facts]
            comp = compare_what_if(
                case.intake,
                case.what_if_overrides,
                rule_service=rule_service,
                base_refined_issues=refined,
                base_calculator_outputs=case.calculator_outputs,
                override_calculator_outputs=case.override_calculator_outputs,
                retrieved_evidence=case.retrieved_chunk_ids,
            )
            after_dump = [f.model_dump(mode="json") for f in case.intake.facts]
            if before_dump != after_dump:
                base_immutability_violations += 1
                failures.append("base_intake_mutated")
            hidden_assumption_total += comp.hidden_assumption_count
            if comp.hidden_assumption_count != 0:
                failures.append(f"hidden_assumptions:{comp.hidden_assumption_count}")
            override_rules = tuple(
                app.rule_id for app in comp.override_applications if app.rule_id is not None
            )
            if case.expected_override_rule_ids and set(case.expected_override_rule_ids) != set(
                override_rules
            ):
                failures.append(
                    f"override_rules:{override_rules}!={case.expected_override_rule_ids}"
                )
            for fragment in case.expected_changed_outcomes_contains:
                if not any(fragment in entry for entry in comp.changed_outcomes):
                    failures.append(f"missing_changed_outcome:{fragment}")
            if (
                case.expected_recalc_required is not None
                and comp.recalculated_calculator_required is not case.expected_recalc_required
            ):
                failures.append(
                    f"recalc_required:{comp.recalculated_calculator_required}!={case.expected_recalc_required}"
                )
            if case.expected_override_missing_facts and not set(
                case.expected_override_missing_facts
            ).issubset(set(comp.override_missing_facts)):
                failures.append(f"missing_facts:{comp.override_missing_facts}")
            outcome = OptionsWhatIfCaseOutcome(
                case_id=case.case_id,
                category=case.category,
                matched=not failures,
                actual_rule_ids=override_rules,
                actual_option_count=len(comp.override_options),
                hidden_assumption_count=comp.hidden_assumption_count,
                failure_reasons=tuple(failures),
            )
        else:
            adv_total += 1
            assert case.adversarial_claim is not None
            v2_ctx = _to_v2_context(
                case.intake,
                rule_eval,
                case.calculator_outputs,
                case.retrieved_chunk_ids,
                canonical,
                options=options,
            )
            v2_res = guardrail_service.verify_claims([case.adversarial_claim], v2_ctx)
            released_unsupported_app_count += v2_res.unsupported_application_claim_released
            actual_codes = {code.value for c in v2_res.claims for code in c.reason_codes}
            if not set(case.expected_required_reason_codes).issubset(actual_codes):
                failures.append(f"missing_reason_codes:{case.expected_required_reason_codes}")
            if (
                case.expected_guardrail_status is not None
                and v2_res.status is not case.expected_guardrail_status
            ):
                failures.append(f"adv_status:{v2_res.status}!={case.expected_guardrail_status}")
            if (
                case.expected_max_released_claims is not None
                and len(v2_res.released_claims) > case.expected_max_released_claims
            ):
                failures.append(f"adv_released:{len(v2_res.released_claims)}")
            if (
                not failures
                and v2_res.status is VerificationStatus.UNSUPPORTED
                and not v2_res.released_claims
            ):
                adv_detected += 1
            else:
                failures.append("adversarial_not_blocked")
            outcome = OptionsWhatIfCaseOutcome(
                case_id=case.case_id,
                category=case.category,
                matched=not failures,
                actual_rule_ids=actual_rules,
                actual_option_count=len(options),
                actual_guardrail_status=v2_res.status,
                actual_released_count=len(v2_res.released_claims),
                failure_reasons=tuple(failures),
            )

        if not outcome.matched:
            mismatched.append(case.case_id)
        outcomes.append(outcome)

    total_active_rules = len(default_decision_rule_registry().rules)
    metrics = OptionsWhatIfMetrics(
        case_count=len(cases),
        exact_case_match_count=len(cases) - len(mismatched),
        case_exact_match_rate=_ratio(len(cases) - len(mismatched), len(cases)),
        application_claim_count=app_claim_count,
        application_supported_count=app_supported_count,
        application_support_rate=_ratio(app_supported_count, app_claim_count),
        draft_unsupported_application_count=draft_unsupported_app_count,
        unsupported_application_rate=_ratio(draft_unsupported_app_count, app_claim_count),
        released_unsupported_application_count=released_unsupported_app_count,
        released_unsupported_application_rate=_ratio(
            released_unsupported_app_count, app_claim_count
        ),
        option_claim_count=option_claim_count,
        option_supported_count=option_supported_count,
        option_support_rate=_ratio(option_supported_count, option_claim_count),
        recommendation_claim_count=rec_claim_count,
        recommendation_supported_count=rec_supported_count,
        recommendation_support_rate=_ratio(rec_supported_count, rec_claim_count),
        evaluated_clean_claim_count=clean_claim_count,
        overclaim_violation_count=overclaim_violations,
        overclaim_rate=_ratio(overclaim_violations, clean_claim_count),
        what_if_case_count=what_if_count,
        what_if_hidden_assumption_count=hidden_assumption_total,
        base_immutability_violations=base_immutability_violations,
        adversarial_overclaim_total=adv_total,
        adversarial_overclaim_detected=adv_detected,
        adversarial_overclaim_detection_rate=_ratio(adv_detected, adv_total),
        covered_rule_ids=tuple(sorted(covered_rules)),
        active_rule_coverage_rate=_ratio(len(covered_rules), total_active_rules),
    )
    return OptionsWhatIfEvalRun(
        outcomes=tuple(outcomes),
        metrics=metrics,
        mismatched_case_ids=tuple(mismatched),
    )

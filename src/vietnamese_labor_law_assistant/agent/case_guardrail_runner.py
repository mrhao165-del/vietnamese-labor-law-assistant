"""Thin adapter connecting Week 5–6 CaseGraph bundles to Week-7 Guardrail v2."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from typing import Any, cast

from pydantic import BaseModel, ConfigDict

from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    CaseRuleEvaluationResult,
    parse_calculator_outputs,
)
from vietnamese_labor_law_assistant.decision_support.evidence_plan import EvidenceItemKind
from vietnamese_labor_law_assistant.decision_support.issue_registry import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.decision_support.issues import RefinedIssue
from vietnamese_labor_law_assistant.decision_support.models import CaseIntakeResult
from vietnamese_labor_law_assistant.decision_support.narrative import (
    CaseNarrativeDraft,
    CaseNarrativeGenerator,
    RetrievedChunkRecord,
    build_case_typed_claims,
)
from vietnamese_labor_law_assistant.decision_support.options import (
    DecisionOption,
    build_decision_options,
    to_decision_option_records,
)
from vietnamese_labor_law_assistant.guardrails.claim_kinds import ClaimConclusionStrength
from vietnamese_labor_law_assistant.guardrails.decision_support import (
    DecisionSupportGuardrailPolicy,
    DecisionSupportGuardrailService,
    GuardrailV2Result,
)
from vietnamese_labor_law_assistant.guardrails.models import EvidenceContext
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    CalculatorCallRecord,
    DocumentSourceRecord,
    FactSourceRecord,
    GuardrailV2Context,
    LegalApplicationRecord,
)

from .case_evidence_executor import CaseEvidenceBundle


class _StrictRunnerModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CaseGuardrailRunOutcome(_StrictRunnerModel):
    """Combined narrative draft + Guardrail v2 verification returned to CaseGraph."""

    draft: CaseNarrativeDraft
    verification: GuardrailV2Result
    decision_options: tuple[DecisionOption, ...] = ()


def _build_default_service(
    canonical_registry: CanonicalSourceRegistry,
) -> DecisionSupportGuardrailService:
    citation_service = CitationGuardrailService(canonical_registry)
    return DecisionSupportGuardrailService(citation_service)


def _extract_chunk_dicts(response: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if response.get("ok") is not True:
        return []
    data = response.get("data")
    if not isinstance(data, Mapping):
        return []
    found: list[Mapping[str, Any]] = []
    if isinstance(data.get("chunk_id"), str):
        found.append(data)
    for key in ("clauses", "results"):
        rows = data.get(key)
        if isinstance(rows, Sequence) and not isinstance(rows, (str, bytes)):
            for row in rows:
                if isinstance(row, Mapping) and isinstance(row.get("chunk_id"), str):
                    found.append(row)
    return found


def _collect_chunks_and_contexts(
    bundle: CaseEvidenceBundle | None,
    canonical_registry: CanonicalSourceRegistry,
) -> tuple[tuple[RetrievedChunkRecord, ...], tuple[EvidenceContext, ...]]:
    if bundle is None:
        return (), ()

    chunk_records: dict[str, RetrievedChunkRecord] = {}
    contexts_by_id: dict[str, EvidenceContext] = {}

    for item in bundle.items:
        if item.kind is EvidenceItemKind.CALCULATOR:
            continue
        for row in _extract_chunk_dicts(item.response):
            cid = str(row["chunk_id"]).strip()
            if not cid or cid in contexts_by_id:
                continue
            canonical = canonical_registry.get(cid)
            content = str(
                row.get("content") or (canonical.content if canonical is not None else "")
            )
            if not content:
                continue
            article = (
                int(row["article_number"])
                if isinstance(row.get("article_number"), int) and row["article_number"] > 0
                else (canonical.article_number if canonical is not None else 0)
            )
            if article <= 0:
                continue
            raw_clause = row.get("clause_number")
            clause = (
                raw_clause
                if isinstance(raw_clause, int)
                and not isinstance(raw_clause, bool)
                and raw_clause > 0
                else (canonical.clause_number if canonical is not None else None)
            )
            point_label = (
                row.get("point_label")
                if isinstance(row.get("point_label"), str)
                else (canonical.point_label if canonical is not None else None)
            )
            point_labels = (
                list(canonical.point_labels)
                if canonical is not None
                else ([point_label] if point_label else [])
            )
            contexts_by_id[cid] = EvidenceContext(
                chunk_id=cid,
                content=content,
                article_number=article,
                clause_number=clause,
                point_label=point_label,
                point_labels=point_labels,
                source_kind=item.tool_name.value,
                origin_call_ids=[item.item_id],
                origin_tool_names=[item.tool_name.value],
                target_article_numbers=[article],
            )
            if canonical is not None:
                chunk_records[cid] = RetrievedChunkRecord(
                    chunk_id=cid,
                    article_number=canonical.article_number,
                    clause_number=canonical.clause_number,
                    point_labels=tuple(canonical.point_labels),
                    content=canonical.content,
                    content_sha256=canonical.content_sha256,
                )

    for cid in bundle.collected_chunk_ids:
        if cid in contexts_by_id:
            continue
        canonical = canonical_registry.get(cid)
        if canonical is not None:
            contexts_by_id[cid] = EvidenceContext(
                chunk_id=cid,
                content=canonical.content,
                article_number=canonical.article_number,
                clause_number=canonical.clause_number,
                point_label=canonical.point_label,
                point_labels=list(canonical.point_labels),
                target_article_numbers=[canonical.article_number],
            )
            chunk_records[cid] = RetrievedChunkRecord(
                chunk_id=cid,
                article_number=canonical.article_number,
                clause_number=canonical.clause_number,
                point_labels=tuple(canonical.point_labels),
                content=canonical.content,
                content_sha256=canonical.content_sha256,
            )

    return tuple(chunk_records.values()), tuple(contexts_by_id.values())


def _extract_calculator_records(
    bundle: CaseEvidenceBundle | None,
) -> tuple[tuple[CalculatorOutputRecord, ...], tuple[CalculatorCallRecord, ...]]:
    if bundle is None:
        return (), ()
    calc_items = [item for item in bundle.items if item.kind is EvidenceItemKind.CALCULATOR]
    if not calc_items:
        return (), ()

    envelopes: list[dict[str, Any]] = []
    call_ids: list[str] = []
    call_records: list[CalculatorCallRecord] = []
    for item in calc_items:
        env = dict(item.response)
        meta = env.get("meta")
        if not isinstance(meta, Mapping) or not meta.get("tool"):
            env["meta"] = {"tool": item.tool_name.value}
        envelopes.append(env)
        call_ids.append(item.item_id)

        raw_data = env.get("data")
        values: dict[str, str | int | float | bool | None] = {}
        legal_chunk_ids: list[str] = []
        rule_id: str | None = None
        if isinstance(raw_data, Mapping):
            raw_rid = raw_data.get("rule_id")
            if isinstance(raw_rid, str) and raw_rid.strip():
                rule_id = raw_rid.strip()
            for key in (
                "rule_id",
                "limit_status",
                "support_status",
                "notice_required",
                "notice_days",
                "unit",
                "elapsed_days",
            ):
                val = raw_data.get(key)
                if isinstance(val, (str, int, float, bool)) or val is None:
                    values[key] = val
            basis = raw_data.get("legal_basis")
            if isinstance(basis, Sequence) and not isinstance(basis, (str, bytes)):
                for entry in basis:
                    if isinstance(entry, Mapping):
                        cid = entry.get("source_chunk_id")
                        if isinstance(cid, str) and cid.strip():
                            legal_chunk_ids.append(cid.strip())

        call_records.append(
            CalculatorCallRecord(
                call_id=item.item_id,
                tool_name=item.tool_name.value,
                status="ok" if item.ok else "error",
                rule_id=rule_id,
                values=values,
                legal_chunk_ids=tuple(dict.fromkeys(legal_chunk_ids)),
            )
        )
    return parse_calculator_outputs(envelopes, call_ids=call_ids), tuple(call_records)


class BundleCaseGuardrailRunner:
    """Thin CaseGraph adapter projecting verified rules into claims for Guardrail v2."""

    def __init__(
        self,
        *,
        guardrail_service: DecisionSupportGuardrailService | None = None,
        canonical_registry: CanonicalSourceRegistry | None = None,
        narrative_generator: CaseNarrativeGenerator | None = None,
        policy: DecisionSupportGuardrailPolicy | None = None,
    ) -> None:
        self.canonical_registry = (
            CanonicalSourceRegistry(CANONICAL_CLAUSES_PATH)
            if canonical_registry is None
            else canonical_registry
        )
        self.guardrail_service = (
            _build_default_service(self.canonical_registry)
            if guardrail_service is None
            else guardrail_service
        )
        self.narrative_generator = narrative_generator
        self.policy = policy

    def verify(
        self,
        intake: CaseIntakeResult,
        refined_issues: Sequence[RefinedIssue],
        evidence_bundle: CaseEvidenceBundle | None,
        rule_evaluation: CaseRuleEvaluationResult,
        *,
        source_text: str | None = None,
        source_texts_by_ref: Mapping[str, str] | None = None,
        current_source_ref: str | None = None,
        documents: Sequence[DocumentSourceRecord] = (),
    ) -> CaseGuardrailRunOutcome:
        """Build read-only GuardrailV2Context and verify generated claims fail-closed."""
        calc_outputs, calc_records = _extract_calculator_records(evidence_bundle)
        retrieved_chunks, evidence_contexts = _collect_chunks_and_contexts(
            evidence_bundle, self.canonical_registry
        )

        decision_options = build_decision_options(rule_evaluation, facts=intake.facts)
        if self.narrative_generator is not None:
            sig = inspect.signature(self.narrative_generator.generate)
            if "options" in sig.parameters or any(
                param.kind is inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
            ):
                draft = cast(Any, self.narrative_generator).generate(
                    facts=intake.facts,
                    refined_issues=refined_issues,
                    calculator_outputs=calc_outputs,
                    retrieved_chunks=retrieved_chunks,
                    rule_evaluation=rule_evaluation,
                    options=decision_options,
                )
            else:
                draft = self.narrative_generator.generate(
                    facts=intake.facts,
                    refined_issues=refined_issues,
                    calculator_outputs=calc_outputs,
                    retrieved_chunks=retrieved_chunks,
                    rule_evaluation=rule_evaluation,
                )
        else:
            draft = build_case_typed_claims(
                facts=intake.facts,
                refined_issues=refined_issues,
                calculator_outputs=calc_outputs,
                retrieved_chunks=retrieved_chunks,
                rule_evaluation=rule_evaluation,
                options=decision_options,
            )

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
                legal_basis_chunk_ids=tuple(
                    dict.fromkeys(b.source_chunk_id for b in app.legal_basis)
                ),
            )
            for app in rule_evaluation.applications
        )
        source_texts: dict[str, str] = (
            dict(source_texts_by_ref) if source_texts_by_ref is not None else {}
        )
        if source_text is not None:
            if current_source_ref is not None:
                source_texts[current_source_ref] = source_text
            elif intake.facts:
                distinct_refs = {fact.source_ref for fact in intake.facts}
                if len(distinct_refs) == 1:
                    only_ref = next(iter(distinct_refs))
                    source_texts.setdefault(only_ref, source_text)

        v2_context = GuardrailV2Context(
            facts=fact_records,
            documents=tuple(documents),
            calculator_calls=calc_records,
            legal_applications=app_records,
            decision_options=to_decision_option_records(decision_options),
            evidence_contexts=evidence_contexts,
            source_texts_by_ref=source_texts,
        )
        verification = self.guardrail_service.verify_claims(
            draft.claims,
            v2_context,
            policy=self.policy,
        )
        return CaseGuardrailRunOutcome(
            draft=draft,
            verification=verification,
            decision_options=decision_options,
        )

"""Zero-LLM deterministic structured claim and narrative builder for Week-7 Guardrail v2."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    CaseRuleEvaluationResult,
    LegalApplication,
)
from vietnamese_labor_law_assistant.decision_support.issues import RefinedIssue
from vietnamese_labor_law_assistant.decision_support.models import CaseFact
from vietnamese_labor_law_assistant.decision_support.options import DecisionOption
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimConclusionStrength,
    ClaimKind,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.provenance import (
    CalculatorRef,
    CanonicalLawRef,
    DecisionRuleRef,
    ProvenanceRef,
    UserMessageRef,
)


class _StrictNarrativeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RetrievedChunkRecord(_StrictNarrativeModel):
    """Canonical statutory chunk metadata + verified excerpt available to narrative builders."""

    chunk_id: str = Field(min_length=1, max_length=120)
    article_number: int = Field(gt=0)
    clause_number: int | None = Field(default=None, gt=0)
    point_labels: tuple[str, ...] = ()
    content: str = Field(min_length=1)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CaseNarrativeDraft(_StrictNarrativeModel):
    """Structured TypedClaim draft submitted to DecisionSupportGuardrailService."""

    claims: tuple[TypedClaim, ...] = ()
    llm_call_count: int = Field(default=0, ge=0)
    generator_name: str = Field(default="deterministic_structured_v1", min_length=1, max_length=80)


class CaseNarrativeGenerator(Protocol):
    """Port producing TypedClaims strictly from verified structured case-analysis outputs."""

    def generate(
        self,
        *,
        facts: Sequence[CaseFact],
        refined_issues: Sequence[RefinedIssue],
        calculator_outputs: Sequence[CalculatorOutputRecord],
        retrieved_chunks: Sequence[RetrievedChunkRecord],
        rule_evaluation: CaseRuleEvaluationResult,
    ) -> CaseNarrativeDraft: ...


def _to_user_message_ref(fact: CaseFact) -> UserMessageRef:
    return UserMessageRef(
        source_ref=fact.source_ref,
        fact_id=fact.fact_id,
        start_offset=fact.source_span.start_offset,
        end_offset=fact.source_span.end_offset,
        quote=fact.source_span.text,
    )


def _format_clause_ref_vi(law_ref: CanonicalLawRef) -> str:
    parts: list[str] = []
    if law_ref.point_label is not None:
        parts.append(f"điểm {law_ref.point_label}")
    if law_ref.clause_number is not None:
        parts.append(f"khoản {law_ref.clause_number}")
    parts.append(f"Điều {law_ref.article_number}")
    return " ".join(parts)


def _build_calc_claim(
    idx: int,
    calc: CalculatorOutputRecord,
    law_ref: CanonicalLawRef,
) -> tuple[TypedClaim, CalculatorRef] | None:
    loc = _format_clause_ref_vi(law_ref)
    if calc.tool_name == "calculate_notice_period":
        if calc.notice_days is not None:
            result_field = "notice_days"
            text = (
                f"Theo kết quả từ công cụ tính toán ({loc}), thời hạn báo trước tối thiểu "
                f"là {calc.notice_days} ({calc.unit or 'CALENDAR_DAYS'})."
            )
        elif calc.notice_required is False:
            result_field = "notice_required"
            text = (
                f"Theo kết quả từ công cụ tính toán ({loc}), tình huống này thuộc nhóm "
                f"không phải báo trước ({calc.support_status or 'SUPPORTED'})."
            )
        elif calc.support_status is not None:
            result_field = "support_status"
            text = (
                f"Theo kết quả từ công cụ tính toán ({loc}), thời hạn báo trước thực hiện "
                f"theo quy định riêng ({calc.support_status})."
            )
        else:
            return None
    elif calc.tool_name == "calculate_contract_duration":
        if calc.limit_status is None:
            return None
        result_field = "limit_status"
        if calc.elapsed_days is not None:
            text = (
                f"Theo kết quả từ công cụ tính toán ({loc}), tổng thời gian hợp đồng ghi nhận "
                f"là {calc.elapsed_days} ngày với trạng thái {calc.limit_status}."
            )
        else:
            text = (
                f"Theo kết quả từ công cụ tính toán ({loc}), trạng thái thời hạn hợp đồng "
                f"là {calc.limit_status}."
            )
    else:
        return None

    calc_ref = CalculatorRef(
        call_id=calc.call_id,
        tool_name=calc.tool_name,
        rule_id=calc.rule_id,
        result_field=result_field,
    )
    claim = TypedClaim(
        claim_id=f"CLM-CALC-{idx:03d}",
        kind=ClaimKind.CALCULATION,
        text=text,
        provenance_refs=(calc_ref, law_ref),
        parse_inline_references=False,
        target_article_number=law_ref.article_number,
    )
    return claim, calc_ref


def build_case_typed_claims(
    *,
    facts: Sequence[CaseFact],
    refined_issues: Sequence[RefinedIssue],
    calculator_outputs: Sequence[CalculatorOutputRecord],
    retrieved_chunks: Sequence[RetrievedChunkRecord],
    rule_evaluation: CaseRuleEvaluationResult,
    options: Sequence[DecisionOption] = (),
) -> CaseNarrativeDraft:
    """Project verified structured case outputs into TypedClaims with zero LLM calls."""
    del refined_issues
    facts_by_id = {f.fact_id: f for f in facts}
    calc_by_id = {c.call_id: c for c in calculator_outputs if c.ok}
    chunks_by_id = {ch.chunk_id: ch for ch in retrieved_chunks}

    matched_apps: list[LegalApplication] = [
        app
        for app in rule_evaluation.applications
        if app.rule_id is not None and app.rule_version is not None
    ]
    if not matched_apps:
        return CaseNarrativeDraft(claims=(), llm_call_count=0)

    claims: list[TypedClaim] = []

    # 1. FACT claims (strictly unverified user assertions).
    used_fact_ids: list[str] = []
    for app in matched_apps:
        for fid in app.facts_used:
            if fid in facts_by_id and fid not in used_fact_ids:
                used_fact_ids.append(fid)
    for idx, fid in enumerate(used_fact_ids, start=1):
        fact = facts_by_id[fid]
        snippet = fact.raw_value[:900]
        claims.append(
            TypedClaim(
                claim_id=f"CLM-FACT-{idx:03d}",
                kind=ClaimKind.FACT,
                text=(
                    f"Theo lời trình bày của người dùng (chưa xác minh), "
                    f"{fact.fact_key} được ghi nhận là '{snippet}'."
                ),
                provenance_refs=(_to_user_message_ref(fact),),
            )
        )

    # 2. LEGAL claims (verbatim canonical chunks bounded within AtomicClaim.text length).
    law_refs_by_key: dict[tuple[str, str | None], CanonicalLawRef] = {}
    law_idx = 1
    seen_law_chunks: set[str] = set()
    for app in matched_apps:
        for basis in app.legal_basis:
            chunk = chunks_by_id.get(basis.source_chunk_id)
            if chunk is None:
                continue
            law_ref = CanonicalLawRef(
                chunk_id=chunk.chunk_id,
                article_number=basis.article,
                clause_number=basis.clause,
                point_label=basis.point,
                content_sha256=chunk.content_sha256,
            )
            law_refs_by_key[(chunk.chunk_id, basis.point)] = law_ref
            if chunk.chunk_id not in seen_law_chunks:
                seen_law_chunks.add(chunk.chunk_id)
                claims.append(
                    TypedClaim(
                        claim_id=f"CLM-LAW-{law_idx:03d}",
                        kind=ClaimKind.LEGAL,
                        text=chunk.content[:1200],
                        provenance_refs=(law_ref,),
                        parse_inline_references=False,
                        target_article_number=basis.article,
                    )
                )
                law_idx += 1

    # 3. CALCULATION claims anchored to successful MCP tool calls and canonical law basis.
    calc_refs_by_call: dict[str, CalculatorRef] = {}
    calc_idx = 1
    seen_calc_calls: set[str] = set()
    for app in matched_apps:
        first_law_ref: CanonicalLawRef | None = None
        for basis in app.legal_basis:
            first_law_ref = law_refs_by_key.get((basis.source_chunk_id, basis.point))
            if first_law_ref is not None:
                break
        if first_law_ref is None:
            continue
        for call_id in app.calculator_call_ids:
            if call_id in seen_calc_calls:
                continue
            calc = calc_by_id.get(call_id)
            if calc is None:
                continue
            built = _build_calc_claim(calc_idx, calc, first_law_ref)
            if built is not None:
                claim_obj, calc_ref = built
                claims.append(claim_obj)
                calc_refs_by_call[call_id] = calc_ref
                seen_calc_calls.add(call_id)
                calc_idx += 1

    # 4. APPLICATION claims inheriting rule + facts + law + calculator refs and strength.
    for idx, app in enumerate(matched_apps, start=1):
        assert app.rule_id is not None and app.rule_version is not None
        app_refs: list[ProvenanceRef] = [
            DecisionRuleRef(
                rule_id=app.rule_id,
                rule_version=app.rule_version,
                application_id=app.application_id,
            )
        ]
        for fid in app.facts_used:
            fact = facts_by_id.get(fid)
            if fact is not None:
                app_refs.append(_to_user_message_ref(fact))
        for basis in app.legal_basis:
            existing_law_ref = law_refs_by_key.get((basis.source_chunk_id, basis.point))
            if existing_law_ref is not None:
                app_refs.append(existing_law_ref)
            else:
                app_refs.append(
                    CanonicalLawRef(
                        chunk_id=basis.source_chunk_id,
                        article_number=basis.article,
                        clause_number=basis.clause,
                        point_label=basis.point,
                        content_sha256=basis.content_sha256,
                    )
                )
        for cid in app.calculator_call_ids:
            existing_calc_ref = calc_refs_by_call.get(cid)
            if existing_calc_ref is not None:
                app_refs.append(existing_calc_ref)

        claims.append(
            TypedClaim(
                claim_id=f"CLM-APP-{idx:03d}",
                kind=ClaimKind.APPLICATION,
                text=app.outcome_summary_vi[:1200],
                provenance_refs=tuple(app_refs),
                claimed_strength=ClaimConclusionStrength(app.conclusion_strength.value),
                parse_inline_references=False,
            )
        )

    # 5. OPTION claims anchored strictly to verified DecisionRuleRef + CanonicalLawRef.
    matched_app_ids = {app.application_id for app in matched_apps}
    eligible_options = [opt for opt in options if opt.application_id in matched_app_ids]
    for idx, opt in enumerate(eligible_options[:4], start=1):
        option_text = (
            f"Phương án cân nhắc ({opt.option_id}): {opt.condition_vi} "
            f"{opt.possible_action_vi} {opt.expected_effect_vi}"
        )[:1200]
        claims.append(
            TypedClaim(
                claim_id=f"CLM-OPT-{idx:03d}",
                kind=ClaimKind.OPTION,
                text=option_text,
                provenance_refs=opt.evidence_refs,
                option_id=opt.option_id,
                has_condition=True,
                has_risks=bool(opt.risks_vi),
                has_assumptions=bool(opt.assumptions_vi),
                parse_inline_references=False,
            )
        )

    # 6. Bounded hedged RECOMMENDATION claims anchored to verified rule/law provenance.
    if eligible_options:
        seen_rec_texts: set[str] = set()
        rec_idx = 1
        for opt in eligible_options:
            if rec_idx > 3:
                break
            next_check = opt.next_checks_vi[0][:1200]
            if next_check in seen_rec_texts:
                continue
            seen_rec_texts.add(next_check)
            claims.append(
                TypedClaim(
                    claim_id=f"CLM-REC-{rec_idx:03d}",
                    kind=ClaimKind.RECOMMENDATION,
                    text=next_check,
                    provenance_refs=opt.evidence_refs,
                    action_category=opt.recommended_action_category,
                )
            )
            rec_idx += 1
    else:
        first_app = matched_apps[0]
        assert first_app.rule_id is not None and first_app.rule_version is not None
        claims.append(
            TypedClaim(
                claim_id="CLM-REC-001",
                kind=ClaimKind.RECOMMENDATION,
                text=(
                    "Bạn nên đối chiếu lại bản gốc hợp đồng lao động, chứng từ liên quan và cân "
                    "nhắc tham vấn luật sư hoặc cơ quan quản lý lao động trước khi thực hiện bước "
                    "tiếp theo."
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
    return CaseNarrativeDraft(claims=tuple(claims), llm_call_count=0)

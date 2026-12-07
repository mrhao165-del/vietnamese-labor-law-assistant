"""Offline unit tests for ClaimVerifierRegistry and all 6 ClaimKind verifiers."""

from __future__ import annotations

from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.decision_support.rules import (
    SHA256_ARTICLE_20_CLAUSE_1,
    SHA256_ARTICLE_35_CLAUSE_1,
    SHA256_ARTICLE_35_CLAUSE_2,
)
from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
    ClaimConclusionStrength,
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)
from vietnamese_labor_law_assistant.guardrails.enums import ReasonCode, VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import EvidenceContext
from vietnamese_labor_law_assistant.guardrails.provenance import (
    CalculatorRef,
    CanonicalLawRef,
    DecisionRuleRef,
    DocumentExtractionQuality,
    UserDocumentRef,
    UserMessageRef,
)
from vietnamese_labor_law_assistant.guardrails.service import CitationGuardrailService
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.guardrails.verifier_registry import (
    CalculatorCallRecord,
    ClaimVerifierRegistry,
    DecisionOptionRecord,
    DocumentSourceRecord,
    FactSourceRecord,
    GuardrailV2Context,
    LegalApplicationRecord,
    _get_field,
    _value_date_tuples,
    _value_num_tokens,
    default_verifier_registry,
)

CANONICAL_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "processed" / "labor_law_clauses.jsonl"
)


def _ev_for(reg: CanonicalSourceRegistry, chunk_id: str) -> EvidenceContext:
    ch = reg.get(chunk_id)
    assert ch is not None
    return EvidenceContext(
        chunk_id=ch.chunk_id,
        content=ch.content,
        article_number=ch.article_number,
        clause_number=ch.clause_number,
        point_label=ch.point_label,
        point_labels=list(ch.point_labels),
        target_article_numbers=[ch.article_number],
    )


def test_registry_blocks_lowered_thresholds_missing_kinds_and_duplicates() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_PATH)
    low_lower = CitationGuardrailService(canonical, lower_threshold=0.20, high_threshold=0.75)
    low_high = CitationGuardrailService(canonical, lower_threshold=0.35, high_threshold=0.60)
    with pytest.raises(ValueError, match="LOWERED_THRESHOLD_REJECTED"):
        default_verifier_registry(low_lower)
    with pytest.raises(ValueError, match="LOWERED_THRESHOLD_REJECTED"):
        default_verifier_registry(low_high)

    with pytest.raises(ValueError, match="missing ClaimVerifier"):
        ClaimVerifierRegistry({})

    reg = default_verifier_registry(CitationGuardrailService(canonical))
    u_ref = UserMessageRef(
        source_ref="user_message:t1",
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
        source_ref="user_message:t1",
        start_offset=0,
        end_offset=5,
        span_text="abcde",
    )
    dup_claim = TypedClaim(
        claim_id="C-DUP",
        kind=ClaimKind.FACT,
        text="Theo trình bày (chưa xác minh), abcde.",
        provenance_refs=(u_ref, u_ref),
    )
    dup_res = reg.verify_claim(dup_claim, GuardrailV2Context(facts=(fact,)))
    assert dup_res.status is VerificationStatus.UNSUPPORTED
    assert GuardrailV2ReasonCode.DUPLICATE_PROVENANCE_REF in dup_res.reason_codes


def test_fact_legal_calc_verifiers_cover_error_and_boundary_cases() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_PATH)
    reg = default_verifier_registry(CitationGuardrailService(canonical))

    # Missing provenance on FACT / CALC / OPTION / RECOMMENDATION -> UNSUPPORTED.
    for kind in (
        ClaimKind.FACT,
        ClaimKind.CALCULATION,
        ClaimKind.APPLICATION,
        ClaimKind.OPTION,
        ClaimKind.RECOMMENDATION,
    ):
        empty_res = reg.verify_claim(
            TypedClaim(claim_id="C0", kind=kind, text="Văn bản thử nghiệm."), GuardrailV2Context()
        )
        assert empty_res.status is VerificationStatus.UNSUPPORTED
        assert GuardrailV2ReasonCode.MISSING_PROVENANCE in empty_res.reason_codes

    # FACT citing CanonicalLawRef -> INVALID_PROVENANCE_DOMAIN; unknown fact/doc -> NOT_FOUND.
    bad_fact_dom = reg.verify_claim(
        TypedClaim(
            claim_id="CF-DOM",
            kind=ClaimKind.FACT,
            text="Không phải fact",
            provenance_refs=(
                CanonicalLawRef(
                    chunk_id="ll_d0c5f537983c0aad635529f412e426f5",
                    article_number=20,
                    clause_number=1,
                    content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
                ),
            ),
        ),
        GuardrailV2Context(),
    )
    assert GuardrailV2ReasonCode.INVALID_PROVENANCE_DOMAIN in bad_fact_dom.reason_codes

    doc_not_found = reg.verify_claim(
        TypedClaim(
            claim_id="CF-DOC-MISS",
            kind=ClaimKind.FACT,
            text="Từ tài liệu",
            provenance_refs=(
                UserDocumentRef(
                    document_id="d1",
                    evidence_id="e-missing",
                    page_or_block="p1",
                    extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
                    quote="quote",
                ),
            ),
        ),
        GuardrailV2Context(),
    )
    assert GuardrailV2ReasonCode.DOCUMENT_EVIDENCE_NOT_FOUND in doc_not_found.reason_codes

    doc_quote_miss = reg.verify_claim(
        TypedClaim(
            claim_id="CF-DOC-QM",
            kind=ClaimKind.FACT,
            text="Từ tài liệu",
            provenance_refs=(
                UserDocumentRef(
                    document_id="d1",
                    evidence_id="e1",
                    page_or_block="p1",
                    extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
                    quote="quote-khác",
                ),
            ),
        ),
        GuardrailV2Context(
            documents=(
                DocumentSourceRecord(
                    document_id="d1",
                    evidence_id="e1",
                    page_or_block="p1",
                    extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
                    text="Nội dung thật",
                ),
            )
        ),
    )
    assert GuardrailV2ReasonCode.DOCUMENT_QUOTE_MISMATCH in doc_quote_miss.reason_codes

    # LEGAL nonexistent chunk + inline reference mismatch.
    nonexist_law = reg.verify_claim(
        TypedClaim(
            claim_id="CL-NO",
            kind=ClaimKind.LEGAL,
            text="Điều 35",
            provenance_refs=(
                CanonicalLawRef(
                    chunk_id="ll_missing_chunk",
                    article_number=35,
                    content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
                ),
            ),
        ),
        GuardrailV2Context(),
    )
    assert GuardrailV2ReasonCode.CANONICAL_CHUNK_NOT_FOUND in nonexist_law.reason_codes

    # CALCULATION missing tool, tool mismatch, rule_id mismatch, missing field, wrong domain.
    calc_call = CalculatorCallRecord(
        call_id="EVI-001",
        tool_name="calculate_notice_period",
        status="ok",
        rule_id="NOTICE_ART35_1_A_INDEFINITE",
        values={"notice_days": 45},
        legal_chunk_ids=("ll_6af59ba448952c1c927978713d34d984",),
    )
    law_35 = CanonicalLawRef(
        chunk_id="ll_6af59ba448952c1c927978713d34d984",
        article_number=35,
        clause_number=1,
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
    )
    ev_35 = _ev_for(canonical, "ll_6af59ba448952c1c927978713d34d984")
    for ref_bad, expected_code in (
        (
            CalculatorRef(
                call_id="EVI-MISS", tool_name="calculate_notice_period", result_field="notice_days"
            ),
            GuardrailV2ReasonCode.CALCULATOR_CALL_NOT_FOUND,
        ),
        (
            CalculatorRef(
                call_id="EVI-001",
                tool_name="calculate_contract_duration",
                result_field="notice_days",
            ),
            GuardrailV2ReasonCode.CALCULATOR_TOOL_MISMATCH,
        ),
        (
            CalculatorRef(
                call_id="EVI-001",
                tool_name="calculate_notice_period",
                rule_id="OTHER_RULE",
                result_field="notice_days",
            ),
            GuardrailV2ReasonCode.CALCULATOR_RULE_MISMATCH,
        ),
        (
            CalculatorRef(
                call_id="EVI-001", tool_name="calculate_notice_period", result_field="missing_f"
            ),
            GuardrailV2ReasonCode.CALCULATOR_FIELD_MISSING,
        ),
    ):
        c_res = reg.verify_claim(
            TypedClaim(
                claim_id="CC-BAD",
                kind=ClaimKind.CALCULATION,
                text="Báo trước 45 ngày theo Điều 35 khoản 1.",
                provenance_refs=(ref_bad, law_35),
            ),
            GuardrailV2Context(calculator_calls=(calc_call,), evidence_contexts=(ev_35,)),
        )
        assert expected_code in c_res.reason_codes

    # Verify CitationGuardrailService legacy reason codes propagate on LEGAL.
    bad_num_law = reg.verify_claim(
        TypedClaim(
            claim_id="CL-NUM",
            kind=ClaimKind.LEGAL,
            text="Phải báo trước 99 ngày theo khoản 1 Điều 35.",
            provenance_refs=(law_35,),
            parse_inline_references=False,
            target_article_number=35,
        ),
        GuardrailV2Context(evidence_contexts=(ev_35,)),
    )
    assert bad_num_law.status is VerificationStatus.UNSUPPORTED
    assert ReasonCode.NUMERIC_CONTRADICTION in bad_num_law.legacy_reason_codes


def test_application_option_and_recommendation_verifiers_cover_remaining_branches() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_PATH)
    reg = default_verifier_registry(CitationGuardrailService(canonical))

    ev_35_2 = _ev_for(canonical, "ll_610e9077fc973dabc980978eb3f3da54")
    ev_97_4 = _ev_for(canonical, "ll_637097a07e629f3154a38864853c6790")
    u_ref = UserMessageRef(
        source_ref="user_message:t2", fact_id="CF-1", start_offset=0, end_offset=4, quote="debt"
    )
    fact = FactSourceRecord(
        fact_id="CF-1",
        fact_key="TERMINATION_SPECIAL_CASE",
        fact_type="ENUM",
        raw_value="debt",
        normalized_value="UNPAID_OR_LATE_WAGES",
        source_ref="user_message:t2",
        start_offset=0,
        end_offset=4,
        span_text="debt",
    )
    app_rec = LegalApplicationRecord(
        application_id="APP-001",
        issue_code="EMPLOYEE_UNILATERAL_TERMINATION",
        rule_id="DS_ART35_2_B_UNPAID_WAGES_FORCE_MAJEURE_EXCEPTION",
        rule_version="1.0.0",
        facts_used=("CF-1",),
        calculator_call_ids=("EVI-001",),
        outcome_code="UNPAID_WAGES_SUBJECT_TO_ART97_4_FORCE_MAJEURE",
        conclusion_strength=ClaimConclusionStrength.QUALIFIED_EXCEPTION,
        legal_basis_chunk_ids=(ev_35_2.chunk_id, ev_97_4.chunk_id),
    )
    calc_rec = CalculatorCallRecord(
        call_id="EVI-001",
        tool_name="calculate_notice_period",
        status="ok",
        rule_id="NOTICE_ART35_2_B_UNPAID_OR_LATE_WAGES",
        values={"notice_required": False},
    )
    law_35_2 = CanonicalLawRef(
        chunk_id=ev_35_2.chunk_id,
        article_number=35,
        clause_number=2,
        point_label="b",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_2,
    )
    rule_ref = DecisionRuleRef(
        rule_id="DS_ART35_2_B_UNPAID_WAGES_FORCE_MAJEURE_EXCEPTION",
        rule_version="1.0.0",
        application_id="APP-001",
    )
    calc_ref = CalculatorRef(
        call_id="EVI-001",
        tool_name="calculate_notice_period",
        rule_id="NOTICE_ART35_2_B_UNPAID_OR_LATE_WAGES",
        result_field="notice_required",
    )
    ctx = GuardrailV2Context(
        facts=(fact,),
        calculator_calls=(calc_rec,),
        legal_applications=(app_rec,),
        decision_options=(
            DecisionOptionRecord(option_id="OPT-BAD", condition_vi=""),
            DecisionOptionRecord(option_id="OPT-NA", condition_vi="Nếu thỏa điều kiện."),
        ),
        evidence_contexts=(ev_35_2, ev_97_4),
    )

    # Missing required 97.4 law ref + missing calc ref + inline unauthorized Điều 99 (when True)
    bad_app = reg.verify_claim(
        TypedClaim(
            claim_id="CA-1",
            kind=ClaimKind.APPLICATION,
            text="Theo Điều 99, các tình tiết đã được chứng minh hoàn toàn.",
            provenance_refs=(rule_ref, u_ref, law_35_2),
            parse_inline_references=True,
        ),
        ctx,
    )
    assert {
        GuardrailV2ReasonCode.APPLICATION_MISSING_REQUIRED_LAW_REFS,
        GuardrailV2ReasonCode.APPLICATION_MISSING_CALCULATOR_REF,
        GuardrailV2ReasonCode.UNVERIFIED_FACT_CLAIMED_VERIFIED,
        GuardrailV2ReasonCode.UNAUTHORIZED_LEGAL_CITATION,
    }.issubset(bad_app.reason_codes)

    # Nonexistent option_id / empty condition / cross-domain UserMessageRef on OPTION.
    opt_miss = reg.verify_claim(
        TypedClaim(
            claim_id="CO-1",
            kind=ClaimKind.OPTION,
            text="Phương án X",
            provenance_refs=(rule_ref, u_ref),
            option_id="OPT-MISSING",
        ),
        ctx,
    )
    assert {
        GuardrailV2ReasonCode.OPTION_NOT_FOUND,
        GuardrailV2ReasonCode.CROSS_DOMAIN_PROVENANCE_CONFLATION,
    }.issubset(opt_miss.reason_codes)

    opt_no_cond = reg.verify_claim(
        TypedClaim(
            claim_id="CO-2",
            kind=ClaimKind.OPTION,
            text="Phương án thiếu điều kiện",
            provenance_refs=(rule_ref,),
            option_id="OPT-BAD",
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.MISSING_OPTION_CONDITION in opt_no_cond.reason_codes
    assert calc_ref.call_id == "EVI-001"


def test_pass2_hardening_date_numeric_doc_bypass_and_branch_coverage() -> None:
    canonical = CanonicalSourceRegistry(CANONICAL_PATH)
    reg = default_verifier_registry(CitationGuardrailService(canonical))

    ch_35_1 = canonical.get("ll_6af59ba448952c1c927978713d34d984")
    ch_20_1 = canonical.get("ll_d0c5f537983c0aad635529f412e426f5")
    assert ch_35_1 is not None and ch_20_1 is not None
    ev_35_1 = _ev_for(canonical, ch_35_1.chunk_id)
    ev_20_1 = _ev_for(canonical, ch_20_1.chunk_id)
    law_35_1 = CanonicalLawRef(
        chunk_id=ch_35_1.chunk_id,
        article_number=35,
        clause_number=1,
        point_label="a",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
    )
    law_20_1 = CanonicalLawRef(
        chunk_id=ch_20_1.chunk_id,
        article_number=20,
        clause_number=1,
        point_label="a",
        content_sha256=SHA256_ARTICLE_20_CLAUSE_1,
    )

    # Helpers: finite float, non-finite floats, None/bool date helper, dict _get_field.
    assert _value_num_tokens(45.5) == {"45", "5"}
    assert _value_num_tokens(float("nan")) == set()
    assert _value_num_tokens(float("inf")) == set()
    assert _value_date_tuples(None) == set()
    assert _value_date_tuples(True) == set()
    assert _get_field({"chunk_id": "c1"}, "chunk_id") == "c1"
    assert _get_field({"chunk_id": "c1"}, "missing", "fallback") == "fallback"

    # FACT: missing fact_id -> FACT_NOT_FOUND.
    u_missing = UserMessageRef(
        source_ref="user_message:m",
        fact_id="CF-MISSING",
        start_offset=0,
        end_offset=3,
        quote="abc",
    )
    u_ok = UserMessageRef(
        source_ref="user_message:m",
        fact_id="CF-DATE",
        start_offset=0,
        end_offset=10,
        quote="01/03/2025",
    )
    fact_date = FactSourceRecord(
        fact_id="CF-DATE",
        fact_key="CONTRACT_START_DATE",
        fact_type="DATE",
        raw_value="01/03/2025",
        normalized_value="2025-03-01",
        source_ref="user_message:m",
        start_offset=0,
        end_offset=10,
        span_text="01/03/2025",
    )
    fact_iso = FactSourceRecord(
        fact_id="CF-ISO",
        fact_key="CONTRACT_START_DATE",
        fact_type="DATE",
        raw_value="2025-04-15",
        normalized_value="2025-04-15",
        source_ref="user_message:m",
        start_offset=0,
        end_offset=10,
        span_text="2025-04-15",
    )
    u_iso = UserMessageRef(
        source_ref="user_message:m",
        fact_id="CF-ISO",
        start_offset=0,
        end_offset=10,
        quote="2025-04-15",
    )
    doc_rec = DocumentSourceRecord(
        document_id="doc-1",
        evidence_id="EVI-DOC-1",
        page_or_block="p1",
        extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
        text="Hợp đồng có hiệu lực từ ngày 01/03/2025 theo thỏa thuận.",
    )
    doc_ref_valid = UserDocumentRef(
        document_id="doc-1",
        evidence_id="EVI-DOC-1",
        page_or_block="p1",
        extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
        quote="01/03/2025",
    )
    doc_ref_missing = UserDocumentRef(
        document_id="doc-1",
        evidence_id="EVI-DOC-MISS",
        page_or_block="p1",
        extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
        quote="01/03/2025",
    )
    calc_date_ok = CalculatorCallRecord(
        call_id="EVI-CALC-45",
        tool_name="calculate_notice_period",
        status="ok",
        rule_id="NOTICE_ART35_1_A_INDEFINITE",
        values={"notice_days": 45, "effective_date": "2025-03-01"},
        legal_chunk_ids=(ch_35_1.chunk_id,),
    )
    calc_ref_ok = CalculatorRef(
        call_id="EVI-CALC-45",
        tool_name="calculate_notice_period",
        rule_id="NOTICE_ART35_1_A_INDEFINITE",
        result_field="notice_days",
    )
    calc_ref_missing = CalculatorRef(
        call_id="EVI-CALC-MISS",
        tool_name="calculate_notice_period",
        rule_id="NOTICE_ART35_1_A_INDEFINITE",
        result_field="notice_days",
    )
    app_45 = LegalApplicationRecord(
        application_id="APP-001",
        issue_code="EMPLOYEE_UNILATERAL_TERMINATION",
        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        rule_version="1.0.0",
        facts_used=("CF-DATE", "EVI-DOC-1"),
        calculator_call_ids=("EVI-CALC-45",),
        outcome_code="NOTICE_REQUIRED_45_CALENDAR_DAYS",
        outcome_summary_vi=(
            "Nếu hợp đồng không xác định thời hạn, người lao động báo trước ít nhất 45 ngày "
            "theo điểm a khoản 1 Điều 35."
        ),
        conclusion_strength=ClaimConclusionStrength.CONDITIONAL_SUPPORTED,
        legal_basis_chunk_ids=(ch_35_1.chunk_id,),
    )
    app_ext = LegalApplicationRecord(
        application_id="APP-002",
        issue_code="EMPLOYEE_UNILATERAL_TERMINATION",
        rule_id="DS_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL",
        rule_version="1.0.0",
        facts_used=(),
        calculator_call_ids=(),
        outcome_code="EXTERNAL_REGULATION_REQUIRED",
        outcome_summary_vi=(
            "Hợp đồng ngành nghề đặc thù thực hiện theo quy định riêng theo điểm d khoản 1 Điều 35."
        ),
        conclusion_strength=ClaimConclusionStrength.EXTERNAL_REGULATION_REQUIRED,
        legal_basis_chunk_ids=(ch_35_1.chunk_id,),
    )
    app_no_calc = LegalApplicationRecord(
        application_id="APP-003",
        issue_code="CONTRACT_TERM",
        rule_id="DS_ART20_1_A_INDEFINITE",
        rule_version="1.0.0",
        facts_used=("EVI-DOC-1",),
        calculator_call_ids=(),
        outcome_code="INDEFINITE_CONTRACT_VALID",
        outcome_summary_vi=(
            "Hợp đồng không xác định thời hạn phù hợp điểm a khoản 1 Điều 20 Bộ luật Lao động 2019."
        ),
        conclusion_strength=ClaimConclusionStrength.CONDITIONAL_SUPPORTED,
        legal_basis_chunk_ids=(ch_20_1.chunk_id,),
    )
    rule_ref_45 = DecisionRuleRef(
        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        rule_version="1.0.0",
        application_id="APP-001",
    )
    rule_ref_ext = DecisionRuleRef(
        rule_id="DS_ART35_1_D_SPECIAL_OCCUPATION_EXTERNAL",
        rule_version="1.0.0",
        application_id="APP-002",
    )
    rule_ref_no_calc = DecisionRuleRef(
        rule_id="DS_ART20_1_A_INDEFINITE",
        rule_version="1.0.0",
        application_id="APP-003",
    )
    rule_ref_missing = DecisionRuleRef(
        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        rule_version="1.0.0",
        application_id="APP-999",
    )
    law_missing = CanonicalLawRef(
        chunk_id="ll_not_in_registry",
        article_number=35,
        clause_number=1,
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
    )
    ctx = GuardrailV2Context(
        facts=(fact_date, fact_iso),
        documents=(doc_rec,),
        calculator_calls=(calc_date_ok,),
        legal_applications=(app_45, app_ext, app_no_calc),
        evidence_contexts=(ev_35_1, ev_20_1),
    )

    # FACT_NOT_FOUND + swapped DMY date vs DMY/ISO date + valid prose equivalence.
    miss_fact = reg.verify_claim(
        TypedClaim(
            claim_id="F-MISS", kind=ClaimKind.FACT, text="N/A", provenance_refs=(u_missing,)
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.FACT_NOT_FOUND in miss_fact.reason_codes

    swapped_dmy = reg.verify_claim(
        TypedClaim(
            claim_id="F-SWAP-1",
            kind=ClaimKind.FACT,
            text="Theo trình bày (chưa xác minh), ngày bắt đầu là 03/01/2025.",
            provenance_refs=(u_ok,),
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.FACT_VALUE_MISMATCH in swapped_dmy.reason_codes

    swapped_mdy = reg.verify_claim(
        TypedClaim(
            claim_id="F-SWAP-2",
            kind=ClaimKind.FACT,
            text="Theo trình bày (chưa xác minh), ngày ký là 04/15/2025.",
            provenance_refs=(u_iso,),
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.FACT_VALUE_MISMATCH in swapped_mdy.reason_codes

    equiv_prose = reg.verify_claim(
        TypedClaim(
            claim_id="F-EQUIV-1",
            kind=ClaimKind.FACT,
            text="Theo trình bày (chưa xác minh), ngày ký là ngày 15 tháng 4 năm 2025.",
            provenance_refs=(u_iso,),
        ),
        ctx,
    )
    assert equiv_prose.status is VerificationStatus.SUPPORTED

    equiv_dmy = reg.verify_claim(
        TypedClaim(
            claim_id="F-EQUIV-2",
            kind=ClaimKind.FACT,
            text="Theo trình bày (chưa xác minh), ngày ký là 15/04/2025.",
            provenance_refs=(u_iso,),
        ),
        ctx,
    )
    assert equiv_dmy.status is VerificationStatus.SUPPORTED

    # LEGAL duplicate ref.
    dup_law = reg.verify_claim(
        TypedClaim(
            claim_id="L-DUP",
            kind=ClaimKind.LEGAL,
            text=ch_35_1.content,
            provenance_refs=(law_35_1, law_35_1),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.DUPLICATE_PROVENANCE_REF in dup_law.reason_codes

    # CALCULATION: swapped date, missing calculator/law ref, wrong chunk, wrong domain, duplicate.
    calc_swapped = reg.verify_claim(
        TypedClaim(
            claim_id="C-SWAP",
            kind=ClaimKind.CALCULATION,
            text="Báo trước 45 ngày tính từ 03/01/2025 theo khoản 1 Điều 35.",
            provenance_refs=(calc_ref_ok, law_35_1),
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.CALCULATION_NUMERIC_MISMATCH in calc_swapped.reason_codes

    calc_wrong_chunk = reg.verify_claim(
        TypedClaim(
            claim_id="C-WCHUNK",
            kind=ClaimKind.CALCULATION,
            text="Báo trước 45 ngày theo Điều 20 khoản 1.",
            provenance_refs=(calc_ref_ok, law_20_1),
        ),
        ctx,
    )
    assert (
        GuardrailV2ReasonCode.APPLICATION_MISSING_REQUIRED_LAW_REFS in calc_wrong_chunk.reason_codes
    )

    calc_bad_dom_dup = reg.verify_claim(
        TypedClaim(
            claim_id="C-BDOM",
            kind=ClaimKind.CALCULATION,
            text="Báo trước 45 ngày.",
            provenance_refs=(calc_ref_ok, calc_ref_ok, law_missing, rule_ref_45),
        ),
        ctx,
    )
    assert {
        GuardrailV2ReasonCode.DUPLICATE_PROVENANCE_REF,
        GuardrailV2ReasonCode.CANONICAL_CHUNK_NOT_FOUND,
        GuardrailV2ReasonCode.INVALID_PROVENANCE_DOMAIN,
    }.issubset(calc_bad_dom_dup.reason_codes)

    calc_no_law = reg.verify_claim(
        TypedClaim(
            claim_id="C-NOLAW",
            kind=ClaimKind.CALCULATION,
            text="Báo trước 45 ngày.",
            provenance_refs=(calc_ref_ok,),
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.MISSING_PROVENANCE in calc_no_law.reason_codes

    # APPLICATION Finding 1: unrelated UserDocumentRef CANNOT bypass missing app.facts_used.
    doc_other = DocumentSourceRecord(
        document_id="doc-other",
        evidence_id="EVI-OTHER",
        page_or_block="p1",
        extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
        text="Tài liệu khác.",
    )
    app_bypass = reg.verify_claim(
        TypedClaim(
            claim_id="A-BYPASS",
            kind=ClaimKind.APPLICATION,
            text="Nếu hợp đồng không xác định thời hạn, người lao động báo trước ít nhất 45 ngày.",
            provenance_refs=(
                rule_ref_45,
                law_35_1,
                calc_ref_ok,
                UserDocumentRef(
                    document_id="doc-other",
                    evidence_id="EVI-OTHER",
                    page_or_block="p1",
                    extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
                    quote="Tài liệu khác.",
                ),
            ),
            parse_inline_references=False,
        ),
        GuardrailV2Context(
            facts=(fact_date,),
            documents=(doc_rec, doc_other),
            calculator_calls=(calc_date_ok,),
            legal_applications=(app_45,),
            evidence_contexts=(ev_35_1,),
        ),
    )
    assert GuardrailV2ReasonCode.APPLICATION_MISSING_REQUIRED_FACTS in app_bypass.reason_codes

    # APPLICATION: UserDocumentRef matching app.facts_used works cleanly on app_no_calc.
    app_doc_ok = reg.verify_claim(
        TypedClaim(
            claim_id="A-DOC-OK",
            kind=ClaimKind.APPLICATION,
            text=(
                "Hợp đồng không xác định thời hạn từ 01/03/2025 phù hợp điểm a khoản 1 Điều 20 "
                "Bộ luật Lao động 2019."
            ),
            provenance_refs=(rule_ref_no_calc, doc_ref_valid, law_20_1),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert app_doc_ok.status is VerificationStatus.SUPPORTED

    # APPLICATION: unverified UserDocumentRef + verified phrasing.
    app_doc_over = reg.verify_claim(
        TypedClaim(
            claim_id="A-DOC-OVER",
            kind=ClaimKind.APPLICATION,
            text="Tài liệu đã được xác minh: hợp đồng phù hợp điểm a khoản 1 Điều 20.",
            provenance_refs=(rule_ref_no_calc, doc_ref_valid, law_20_1),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.UNVERIFIED_FACT_CLAIMED_VERIFIED in app_doc_over.reason_codes

    # APPLICATION Finding 3: hallucinated "15 ngày" on 45-day rule (parse_inline=False) -> blocked!
    app_halluc_15 = reg.verify_claim(
        TypedClaim(
            claim_id="A-NUM-15",
            kind=ClaimKind.APPLICATION,
            text="Theo điểm a khoản 1 Điều 35, người lao động chỉ cần báo trước 15 ngày.",
            provenance_refs=(rule_ref_45, u_ok, doc_ref_valid, law_35_1, calc_ref_ok),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert app_halluc_15.status is VerificationStatus.UNSUPPORTED
    assert GuardrailV2ReasonCode.CALCULATION_NUMERIC_MISMATCH in app_halluc_15.reason_codes

    # APPLICATION non-calc numeric mismatch -> FACT_VALUE_MISMATCH.
    app_halluc_noncalc = reg.verify_claim(
        TypedClaim(
            claim_id="A-NUM-12",
            kind=ClaimKind.APPLICATION,
            text="Hợp đồng có thời hạn 12 tháng theo điểm a khoản 1 Điều 20.",
            provenance_refs=(rule_ref_no_calc, doc_ref_valid, law_20_1),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.FACT_VALUE_MISMATCH in app_halluc_noncalc.reason_codes

    # APPLICATION non-calc swapped date -> FACT_VALUE_MISMATCH.
    app_swap_noncalc = reg.verify_claim(
        TypedClaim(
            claim_id="A-SWAP-NONCALC",
            kind=ClaimKind.APPLICATION,
            text="Hợp đồng có hiệu lực ngày 03/01/2025 theo điểm a khoản 1 Điều 20.",
            provenance_refs=(rule_ref_no_calc, doc_ref_valid, law_20_1),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert GuardrailV2ReasonCode.FACT_VALUE_MISMATCH in app_swap_noncalc.reason_codes

    # APPLICATION: EXTERNAL_REGULATION_REQUIRED notice days + bad refs + malformed cite.
    app_ext_bad = reg.verify_claim(
        TypedClaim(
            claim_id="A-EXT-BAD",
            kind=ClaimKind.APPLICATION,
            text="Theo Điều một, bạn báo trước 30 ngày.",
            provenance_refs=(
                rule_ref_ext,
                rule_ref_ext,
                u_missing,
                doc_ref_missing,
                law_missing,
                calc_ref_missing,
            ),
        ),
        ctx,
    )
    assert {
        GuardrailV2ReasonCode.DUPLICATE_PROVENANCE_REF,
        GuardrailV2ReasonCode.FACT_NOT_FOUND,
        GuardrailV2ReasonCode.DOCUMENT_EVIDENCE_NOT_FOUND,
        GuardrailV2ReasonCode.CANONICAL_CHUNK_NOT_FOUND,
        GuardrailV2ReasonCode.CALCULATOR_CALL_NOT_FOUND,
        GuardrailV2ReasonCode.CAVEAT_CONTRADICTION,
        GuardrailV2ReasonCode.UNAUTHORIZED_LEGAL_CITATION,
    }.issubset(app_ext_bad.reason_codes)

    # OPTION: inline flags without option_id (SUPPORTED vs PARTIALLY_SUPPORTED) & broken refs.
    opt_inline_partial = reg.verify_claim(
        TypedClaim(
            claim_id="O-PARTIAL",
            kind=ClaimKind.OPTION,
            text="Phương án có điều kiện rõ ràng.",
            provenance_refs=(law_35_1,),
            has_condition=True,
            has_risks=False,
            has_assumptions=False,
        ),
        ctx,
    )
    assert opt_inline_partial.status is VerificationStatus.PARTIALLY_SUPPORTED
    assert {
        GuardrailV2ReasonCode.MISSING_OPTION_RISKS,
        GuardrailV2ReasonCode.MISSING_OPTION_ASSUMPTIONS,
    }.issubset(opt_inline_partial.reason_codes)

    opt_inline_ok = reg.verify_claim(
        TypedClaim(
            claim_id="O-OK",
            kind=ClaimKind.OPTION,
            text="Phương án đầy đủ điều kiện, rủi ro và giả định.",
            provenance_refs=(law_35_1,),
            has_condition=True,
            has_risks=True,
            has_assumptions=True,
        ),
        ctx,
    )
    assert opt_inline_ok.status is VerificationStatus.SUPPORTED

    opt_all_bad = reg.verify_claim(
        TypedClaim(
            claim_id="O-BADREFS",
            kind=ClaimKind.OPTION,
            text="Phương án thiếu liên kết.",
            provenance_refs=(rule_ref_missing, rule_ref_missing, law_missing),
        ),
        ctx,
    )
    assert {
        GuardrailV2ReasonCode.DUPLICATE_PROVENANCE_REF,
        GuardrailV2ReasonCode.APPLICATION_NOT_FOUND,
        GuardrailV2ReasonCode.CANONICAL_CHUNK_NOT_FOUND,
        GuardrailV2ReasonCode.MISSING_PROVENANCE,
    }.issubset(opt_all_bad.reason_codes)

    # RECOMMENDATION: all 5 valid ref types + bad ref + duplicate ref.
    rec_ok = reg.verify_claim(
        TypedClaim(
            claim_id="R-OK",
            kind=ClaimKind.RECOMMENDATION,
            text="Bạn nên đối chiếu lại hợp đồng và cân nhắc tham vấn luật sư.",
            provenance_refs=(u_ok, doc_ref_valid, law_35_1, calc_ref_ok, rule_ref_45),
            action_category="VERIFY_CONTRACT",
        ),
        ctx,
    )
    assert rec_ok.status is VerificationStatus.SUPPORTED
    assert rec_ok.valid_ref_count == 5

    rec_bad = reg.verify_claim(
        TypedClaim(
            claim_id="R-BAD",
            kind=ClaimKind.RECOMMENDATION,
            text="Bạn nên kiểm tra lại hồ sơ.",
            provenance_refs=(doc_ref_valid, doc_ref_valid, u_missing),
            action_category="VERIFY_CONTRACT",
        ),
        ctx,
    )
    assert {
        GuardrailV2ReasonCode.DUPLICATE_PROVENANCE_REF,
        GuardrailV2ReasonCode.FACT_NOT_FOUND,
    }.issubset(rec_bad.reason_codes)


def test_option_claim_verifier_enforces_linked_rule_and_chunk_refs() -> None:
    from vietnamese_labor_law_assistant.decision_support.issue_registry import (
        SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
        SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
    )

    registry = CanonicalSourceRegistry(CANONICAL_PATH)
    ch_35_1 = registry.get(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1)
    ch_20_1 = registry.get(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1)
    assert ch_35_1 is not None and ch_20_1 is not None

    verifier_registry = default_verifier_registry(CitationGuardrailService(registry))
    law_35_1 = CanonicalLawRef(
        chunk_id=ch_35_1.chunk_id,
        article_number=ch_35_1.article_number,
        clause_number=ch_35_1.clause_number,
        point_label=ch_35_1.point_label,
        content_sha256=ch_35_1.content_sha256,
    )
    law_20_1 = CanonicalLawRef(
        chunk_id=ch_20_1.chunk_id,
        article_number=ch_20_1.article_number,
        clause_number=ch_20_1.clause_number,
        point_label=ch_20_1.point_label,
        content_sha256=ch_20_1.content_sha256,
    )
    app_35 = LegalApplicationRecord(
        application_id="APP-001",
        issue_code="EMPLOYEE_UNILATERAL_TERMINATION",
        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        rule_version="1.0.0",
        facts_used=(),
        calculator_call_ids=(),
        outcome_code="NOTICE_REQUIRED_45_CALENDAR_DAYS",
        outcome_summary_vi="Báo trước ít nhất 45 ngày theo khoản 1 Điều 35.",
        conclusion_strength=ClaimConclusionStrength.CONDITIONAL_SUPPORTED,
        legal_basis_chunk_ids=(ch_35_1.chunk_id,),
    )
    app_20 = LegalApplicationRecord(
        application_id="APP-002",
        issue_code="CONTRACT_TERM",
        rule_id="DS_ART20_1_A_INDEFINITE",
        rule_version="1.0.0",
        facts_used=(),
        calculator_call_ids=(),
        outcome_code="INDEFINITE_CONTRACT_VALID",
        outcome_summary_vi="Hợp đồng không xác định thời hạn theo khoản 1 Điều 20.",
        conclusion_strength=ClaimConclusionStrength.CONDITIONAL_SUPPORTED,
        legal_basis_chunk_ids=(ch_20_1.chunk_id,),
    )
    rule_ref_35 = DecisionRuleRef(
        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        rule_version="1.0.0",
        application_id="APP-001",
    )
    rule_ref_20 = DecisionRuleRef(
        rule_id="DS_ART20_1_A_INDEFINITE",
        rule_version="1.0.0",
        application_id="APP-002",
    )
    opt_rec = DecisionOptionRecord(
        option_id="OPT-001",
        condition_vi="Nếu hợp đồng không xác định thời hạn",
        risks_vi=("Rủi ro thiếu bằng chứng gửi thông báo",),
        assumptions_vi=("Tình tiết chưa được xác minh",),
        next_checks_vi=("Đối chiếu hợp đồng",),
        linked_rule_ids=("DS_ART35_1_A_INDEFINITE_NOTICE_45D",),
        linked_chunk_ids=(ch_35_1.chunk_id,),
    )
    ctx = GuardrailV2Context(
        legal_applications=(app_35, app_20),
        decision_options=(opt_rec,),
        evidence_contexts=(
            _ev_for(registry, ch_35_1.chunk_id),
            _ev_for(registry, ch_20_1.chunk_id),
        ),
    )

    ok_res = verifier_registry.verify_claim(
        TypedClaim(
            claim_id="OPT-MATCH-OK",
            kind=ClaimKind.OPTION,
            option_id="OPT-001",
            text="Nếu hợp đồng không xác định thời hạn, cần báo trước 45 ngày.",
            provenance_refs=(rule_ref_35, law_35_1),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert ok_res.status is VerificationStatus.SUPPORTED

    wrong_rule = verifier_registry.verify_claim(
        TypedClaim(
            claim_id="OPT-WRONG-RULE",
            kind=ClaimKind.OPTION,
            option_id="OPT-001",
            text="Phương án liên kết nhầm quy tắc.",
            provenance_refs=(rule_ref_20, law_35_1),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert wrong_rule.status is VerificationStatus.UNSUPPORTED
    assert GuardrailV2ReasonCode.APPLICATION_RULE_MISMATCH in wrong_rule.reason_codes

    missing_chunk = verifier_registry.verify_claim(
        TypedClaim(
            claim_id="OPT-MISS-CHUNK",
            kind=ClaimKind.OPTION,
            option_id="OPT-001",
            text="Phương án thiếu chunk bắt buộc của option.",
            provenance_refs=(rule_ref_35, law_20_1),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert missing_chunk.status is VerificationStatus.UNSUPPORTED
    assert GuardrailV2ReasonCode.APPLICATION_MISSING_REQUIRED_LAW_REFS in missing_chunk.reason_codes

    unknown_opt = verifier_registry.verify_claim(
        TypedClaim(
            claim_id="OPT-NOT-FOUND",
            kind=ClaimKind.OPTION,
            option_id="OPT-999",
            text="Phương án không tồn tại trong context.",
            provenance_refs=(rule_ref_35, law_35_1),
            parse_inline_references=False,
        ),
        ctx,
    )
    assert unknown_opt.status is VerificationStatus.UNSUPPORTED
    assert GuardrailV2ReasonCode.OPTION_NOT_FOUND in unknown_opt.reason_codes

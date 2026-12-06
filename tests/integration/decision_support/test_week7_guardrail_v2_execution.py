"""Offline real stdio MCP integration tests from intake to Week-7 Guardrail v2."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
    BundleCaseRuleRunner,
    CaseEvidenceExecutor,
)
from vietnamese_labor_law_assistant.agent.case_graph import CaseAnalysisStatus, CaseGraph
from vietnamese_labor_law_assistant.agent.case_guardrail_runner import BundleCaseGuardrailRunner
from vietnamese_labor_law_assistant.agent.mcp_gateways import (
    CalculatorMcpGateway,
    RetrievalMcpGateway,
)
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
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
    SOURCE_CHUNK_ARTICLE_35_CLAUSE_2,
    SOURCE_CHUNK_ARTICLE_97_CLAUSE_4,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode, RefinedIssue
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeInput,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)
from vietnamese_labor_law_assistant.decision_support.narrative import (
    CaseNarrativeDraft,
    RetrievedChunkRecord,
)
from vietnamese_labor_law_assistant.decision_support.policies import CaseAnalysisPolicy
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
from vietnamese_labor_law_assistant.guardrails.claim_kinds import ClaimKind, TypedClaim
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.provenance import DecisionRuleRef
from vietnamese_labor_law_assistant.mcp_clients.legal_calculator import LegalCalculatorMcpClient
from vietnamese_labor_law_assistant.mcp_clients.legal_retrieval import LegalRetrievalMcpClient

ROOT = Path(__file__).resolve().parents[3]


def _make_fact(
    case_input: CaseIntakeInput,
    fid: str,
    key: str,
    needle: str,
    val: NormalizedValue,
    ftype: str = "TEXT",
) -> CaseFact:
    start = case_input.source_text.index(needle)
    return CaseFact(
        fact_id=fid,
        fact_key=key,
        fact_type=ftype,
        raw_value=needle,
        normalized_value=val,
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactVerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref=case_input.source_ref,
        source_span=SourceSpan(start_offset=start, end_offset=start + len(needle), text=needle),
    )


class _NoticeIntake:
    async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _make_fact(
                    case_input, "CF-1", "CONTRACT_TYPE", "không xác định thời hạn", "INDEFINITE"
                ),
                _make_fact(
                    case_input,
                    "CF-2",
                    "TERMINATION_SPECIAL_CASE",
                    "không thuộc ngoại lệ",
                    "NONE",
                    "ENUM",
                ),
                _make_fact(
                    case_input, "CF-3", "EMPLOYEE_ROLE", "lao động thông thường", "STANDARD"
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )


class _DurationIntake:
    async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _make_fact(
                    case_input, "CF-1", "CONTRACT_TYPE", "hợp đồng xác định thời hạn", "FIXED_TERM"
                ),
                _make_fact(
                    case_input, "CF-2", "CONTRACT_START_DATE", "2025-01-01", "2025-01-01", "DATE"
                ),
                _make_fact(
                    case_input, "CF-3", "CONTRACT_END_DATE", "2026-07-01", "2026-07-01", "DATE"
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        )


class _ForceMajeureIntake:
    async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _make_fact(
                    case_input,
                    "CF-1",
                    "TERMINATION_SPECIAL_CASE",
                    "bị nợ lương",
                    "UNPAID_OR_LATE_WAGES",
                    "ENUM",
                ),
                _make_fact(
                    case_input,
                    "CF-2",
                    "FORCE_MAJEURE_WAGE_DELAY",
                    "lý do bất khả kháng",
                    True,
                    "BOOLEAN",
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )


class _SpoofedNarrativeGenerator:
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
                    claim_id="CLM-SPOOF-1",
                    kind=ClaimKind.APPLICATION,
                    text="Bạn chắc chắn thắng kiện theo Điều 99.",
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
            generator_name="spoof_test_generator",
        )


def _stdio_graph(extractor: object, *, adversarial: bool = False) -> CaseGraph:
    calc_client = LegalCalculatorMcpClient(timeout_seconds=15.0, cwd=ROOT)
    ret_client = LegalRetrievalMcpClient(
        timeout_seconds=15.0,
        server_command=sys.executable,
        server_args=["-m", "tests.integration.decision_support.canonical_mcp_test_server"],
        cwd=ROOT,
    )
    executor = CaseEvidenceExecutor(
        RetrievalMcpGateway(ret_client),
        CalculatorMcpGateway(calc_client),
        policy=CaseAnalysisPolicy(),
    )
    guardrail_runner = BundleCaseGuardrailRunner(
        narrative_generator=_SpoofedNarrativeGenerator() if adversarial else None
    )
    return CaseGraph(
        extractor=extractor,  # type: ignore[arg-type]
        policy=CaseAnalysisPolicy(),
        evidence_executor=executor,
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
        guardrail_runner=guardrail_runner,
    )


@pytest.mark.asyncio
async def test_case_graph_end_to_end_real_stdio_mcp_to_week7_guardrail_v2() -> None:
    # 1. Article 35.1.a notice period verified end-to-end.
    res_notice = await _stdio_graph(_NoticeIntake()).run(
        "Tôi làm hợp đồng không xác định thời hạn, lao động thông thường, "
        "không thuộc ngoại lệ và muốn nghỉ việc."
    )
    assert res_notice.status is CaseAnalysisStatus.EVIDENCE_SKELETON_READY
    assert res_notice.reason_code == "GUARDRAIL_V2_VERIFIED"
    assert res_notice.guardrail_v2_result is not None
    assert res_notice.guardrail_v2_result.status is VerificationStatus.SUPPORTED
    assert res_notice.guardrail_v2_result.unsupported_application_claim_released == 0
    assert res_notice.guardrail_v2_result.provenance_integrity_rate == pytest.approx(1.0)
    assert SOURCE_CHUNK_ARTICLE_35_CLAUSE_1 in res_notice.guardrail_v2_result.claims[
        3
    ].evidence_ids or any(c.kind is ClaimKind.LEGAL for c in res_notice.typed_claims)

    # 2. Article 20.1.b fixed-term duration verified end-to-end.
    res_dur = await _stdio_graph(_DurationIntake()).run(
        "Kiểm tra thời hạn hợp đồng xác định thời hạn từ 2025-01-01 đến 2026-07-01."
    )
    assert res_dur.reason_code == "GUARDRAIL_V2_VERIFIED"
    assert res_dur.guardrail_v2_result is not None
    assert res_dur.guardrail_v2_result.unsupported_application_claim_released == 0
    assert any(
        c.kind is ClaimKind.APPLICATION
        and SOURCE_CHUNK_ARTICLE_20_CLAUSE_1 in str(c.provenance_refs)
        for c in res_dur.typed_claims
    )

    # 3. Article 35.2.b + Article 97.4 force majeure qualified exception verified end-to-end.
    res_fm = await _stdio_graph(_ForceMajeureIntake()).run(
        "Công ty tôi bị nợ lương do lý do bất khả kháng thì tôi có được nghỉ ngay không?"
    )
    assert res_fm.reason_code == "GUARDRAIL_V2_VERIFIED"
    assert res_fm.guardrail_v2_result is not None
    fm_app = next(c for c in res_fm.typed_claims if c.kind is ClaimKind.APPLICATION)
    fm_chunks = {r.chunk_id for r in fm_app.provenance_refs if r.ref_type == "canonical_law"}
    assert {SOURCE_CHUNK_ARTICLE_35_CLAUSE_2, SOURCE_CHUNK_ARTICLE_97_CLAUSE_4}.issubset(fm_chunks)

    # 4. Adversarial generator trying to emit unsupported APPLICATION is blocked (0 released!).
    res_adv = await _stdio_graph(_NoticeIntake(), adversarial=True).run(
        "Tôi làm hợp đồng không xác định thời hạn, lao động thông thường, "
        "không thuộc ngoại lệ và muốn nghỉ việc."
    )
    assert res_adv.reason_code == "GUARDRAIL_V2_BLOCKED"
    assert res_adv.message == "INSUFFICIENT_VERIFIED_EVIDENCE"
    assert res_adv.typed_claims == ()
    assert res_adv.guardrail_v2_result is not None
    assert res_adv.guardrail_v2_result.unsupported_application_claim_released == 0
    assert res_adv.guardrail_v2_result.unsupported_application_claim_count == 1

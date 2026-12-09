from typing import Any, cast

import pytest

from vietnamese_labor_law_assistant.agent.case_graph import (
    CaseAnalysisResult,
    CaseAnalysisStatus,
)
from vietnamese_labor_law_assistant.agent.enums import AgentIntent, ToolName, WorkflowStatus
from vietnamese_labor_law_assistant.agent.models import AgentResult, ToolTrace
from vietnamese_labor_law_assistant.api.public_mapper import (
    case_summary_for,
    citations_for,
    previously_asked_fact_keys_from_messages,
    public_answer,
    public_message_content,
    tool_trace_for,
    verification_code,
    verification_for,
)
from vietnamese_labor_law_assistant.decision_support.clarification import (
    ClarificationPlan,
    ClarificationQuestion,
    ClarificationReasonCode,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import FactCriticality
from vietnamese_labor_law_assistant.decision_support.issues import (
    EvidenceRequestSkeleton,
    IssueCode,
    PlannedEvidenceItem,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    MissingFactItem,
    MissingFactReason,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    SourceSpan,
)
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry


class Chunk:
    chunk_id = "chunk-1"
    article_number = 35
    clause_number = 1
    point_label = "a"
    content = "Nguồn luật"
    document_name = "Bộ luật Lao động"
    source_file = "law.docx"


class Registry:
    def get(self, chunk_id: str) -> Chunk | None:
        return Chunk() if chunk_id == "chunk-1" else None


def result(
    intent: AgentIntent | None = AgentIntent.RETRIEVAL_ONLY,
    verification: dict[str, Any] | None = None,
) -> AgentResult:
    return AgentResult(
        request_id="request",
        question="question",
        intent=intent,
        status=WorkflowStatus.WORKFLOW_VALID,
        answer="safe answer",
        disclaimer="d",
        citations=[{"chunk_id": "chunk-1"}, {"chunk_id": "chunk-1"}, {"chunk_id": "missing"}],
        tool_trace=[
            ToolTrace(
                request_id="request",
                sequence=1,
                server="legal-retrieval",
                tool_name=ToolName.SEARCH_LABOR_LAW,
                sanitized_arguments={
                    "query": "secret",
                    "api_key": "no",
                    "nested": {"token": "no", "limit": 5},
                },
                started_at="x",
                completed_at="y",
                latency_ms=1,
                status="ok",
                retry_count=0,
            )
        ],
        workflow_verification={"status": "PASS"},
        verification=verification,
        latency_ms=1,
    )


@pytest.mark.parametrize("intent", list(AgentIntent))
def test_mapper_handles_all_routes_without_fabricating_trace(intent: AgentIntent) -> None:
    item = result(intent)
    traces = tool_trace_for(item)
    assert traces[0].tool_name == "search_labor_law"
    assert "api_key" not in traces[0].parameters and "token" not in traces[0].parameters["nested"]
    if intent is AgentIntent.OUT_OF_SCOPE:
        item.tool_trace = []
        assert tool_trace_for(item) == []


@pytest.mark.parametrize(
    "status", ["SUPPORTED", "PARTIALLY_SUPPORTED", "UNSUPPORTED", "INSUFFICIENT_CONTEXT"]
)
def test_verification_statuses_and_canonical_citations(status: str) -> None:
    item = result(
        verification={
            "status": status,
            "warnings": ["safe"],
            "claims": [{"claim_id": "c", "status": status}],
        }
    )
    citations = citations_for(item, cast(CanonicalSourceRegistry, Registry()))
    assert len(citations) == 1 and citations[0].article_number == 35
    verification = verification_for(item)
    assert verification is not None and verification.status == status
    assert verification.checks[0]["passed"] is (status in {"SUPPORTED", "PARTIALLY_SUPPORTED"})


def test_mapper_handles_optional_fields_and_does_not_expose_raw_values() -> None:
    item = result(verification=None)
    assert verification_for(item) is None
    parameters = tool_trace_for(item)[0].parameters
    assert "question" not in parameters and parameters["query"] == "secret"


def test_public_mapper_hides_internal_fail_closed_answer() -> None:
    verification = {"status": "INSUFFICIENT_CONTEXT", "reason": "NO_EVIDENCE"}
    assert public_answer("INSUFFICIENT_VERIFIED_EVIDENCE", verification) == (
        "Chưa đủ căn cứ pháp lý đã kiểm chứng để trả lời an toàn."
    )
    assert verification_code(verification) == "NO_EVIDENCE"
    content = public_message_content(
        "INSUFFICIENT_VERIFIED_EVIDENCE", {"verification": verification}
    )
    assert content != "INSUFFICIENT_VERIFIED_EVIDENCE"


@pytest.mark.parametrize(
    ("workflow_status", "reason"),
    [
        (WorkflowStatus.CLARIFICATION_REQUIRED, "CLARIFICATION_REQUIRED"),
        (WorkflowStatus.INSUFFICIENT_CONTEXT, "ARTICLE_NOT_FOUND"),
        (WorkflowStatus.WORKFLOW_VALID, "UNSUPPORTED"),
        (WorkflowStatus.OUTPUT_INVALID, "OUTPUT_INVALID"),
    ],
)
def test_public_failures_have_distinct_safe_messages(
    workflow_status: WorkflowStatus, reason: str
) -> None:
    answer = public_answer(
        "INSUFFICIENT_VERIFIED_EVIDENCE",
        {"status": "UNSUPPORTED", "reason": reason},
        workflow_status,
    )
    assert answer != "INSUFFICIENT_VERIFIED_EVIDENCE"
    assert len(answer) > 20


def test_public_mapping_distinguishes_all_terminal_outcomes() -> None:
    reasons = [
        "CLARIFICATION_REQUIRED",
        "INSUFFICIENT_CONTEXT",
        "ARTICLE_NOT_FOUND",
        "OUT_OF_SCOPE",
        "UNSUPPORTED",
        "OUTPUT_INVALID",
    ]
    messages = {
        reason: public_answer(
            "INSUFFICIENT_VERIFIED_EVIDENCE",
            {"status": reason, "reason": reason},
            reason,
        )
        for reason in reasons
    }
    assert len(set(messages.values())) == len(messages)
    assert all(value != "INSUFFICIENT_VERIFIED_EVIDENCE" for value in messages.values())


def test_case_summary_for_and_previously_asked_accumulation() -> None:
    assert case_summary_for(None) is None

    case_result = CaseAnalysisResult(
        request_id="req-case",
        status=CaseAnalysisStatus.EVIDENCE_SKELETON_READY,
        reason_code="EVIDENCE_RETRIEVAL_PENDING_V1_2",
        message="Tóm tắt v1.1.",
        facts=(
            CaseFact(
                fact_id="CF-1",
                fact_key="CONTRACT_TYPE",
                fact_type="TEXT",
                raw_value="không xác định thời hạn",
                normalized_value="INDEFINITE",
                assertion_mode=AssertionMode.EXPLICIT,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref="user_message:req-case",
                source_span=SourceSpan(
                    start_offset=0, end_offset=23, text="không xác định thời hạn"
                ),
            ),
        ),
        candidate_issues=(CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),),
        missing_facts=(
            MissingFactItem(
                issue_code=IssueCode.CONTRACT_TERM,
                fact_key="CONTRACT_RENEWAL_COUNT",
                criticality=FactCriticality.OPTIONAL,
                reason=MissingFactReason.ABSENT,
                information_value=40,
            ),
        ),
        refined_issues=(
            RefinedIssue(
                issue_code=IssueCode.CONTRACT_TERM,
                status=RefinedIssueStatus.ACTIVE,
                supporting_fact_ids=("CF-1",),
                missing_fact_keys=(),
                rationale_code="CRITICAL_FACTS_SATISFIED",
            ),
        ),
        clarification_plan=ClarificationPlan(
            requires_clarification=True,
            reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
            fields_needed=("CONTRACT_START_DATE",),
            questions=(
                ClarificationQuestion(
                    fact_key="CONTRACT_START_DATE",
                    issue_codes=(IssueCode.CONTRACT_TERM,),
                    reason_code=ClarificationReasonCode.MISSING_CRITICAL_FACTS,
                    priority=1,
                    question_vi="Ngày bắt đầu là ngày nào?",
                ),
            ),
            formatted_message_vi="Vui lòng cung cấp ngày bắt đầu.",
        ),
        evidence_skeleton=EvidenceRequestSkeleton(
            active_issue_codes=(IssueCode.CONTRACT_TERM,),
            evidence_items=(
                PlannedEvidenceItem(
                    evidence_id="EVR-ART20-1",
                    issue_code=IssueCode.CONTRACT_TERM,
                    article_number=20,
                    clause_number=1,
                    canonical_chunk_ids=("ll_d0c5f537983c0aad635529f412e426f5",),
                    description_vi="Điều 20 Khoản 1.",
                ),
            ),
            scope_caveats=("Lưu ý phạm vi.",),
        ),
    )

    summary = case_summary_for(case_result)
    assert summary is not None
    assert summary.known_facts[0].verification_status == "UNVERIFIED"
    assert summary.refined_issues[0].status == "ACTIVE"
    assert summary.fields_needed == ["CONTRACT_START_DATE"]
    assert summary.planned_evidence[0].article_number == 20

    history = [
        {
            "role": "assistant",
            "metadata": {"route": "RETRIEVAL_ONLY", "final_status": "WORKFLOW_VALID"},
        },
        {"role": "user", "metadata": {}},
        {
            "role": "assistant",
            "metadata": {
                "route": "CASE_ANALYSIS",
                "final_status": "CLARIFICATION_REQUIRED",
                "case_summary": {"fields_needed": ["CONTRACT_TYPE"]},
            },
        },
        {"role": "user", "metadata": {}},
        {
            "role": "assistant",
            "metadata": {
                "route": "CASE_ANALYSIS",
                "final_status": "CLARIFICATION_REQUIRED",
                "case_summary": {"fields_needed": ["CONTRACT_START_DATE"]},
            },
        },
    ]
    assert previously_asked_fact_keys_from_messages(history) == frozenset(
        {"CONTRACT_TYPE", "CONTRACT_START_DATE"}
    )

    reset_history = history + [
        {
            "role": "assistant",
            "metadata": {
                "route": "CASE_ANALYSIS",
                "final_status": "WORKFLOW_VALID",
                "case_summary": {"fields_needed": []},
            },
        }
    ]
    assert previously_asked_fact_keys_from_messages(reset_history) == frozenset()


def test_case_intake_safe_failure_messages() -> None:
    msg = public_answer(
        "INSUFFICIENT_VERIFIED_EVIDENCE",
        {"status": "INSUFFICIENT_CONTEXT", "reason": "CASE_INTAKE_TIMEOUT"},
    )
    assert msg != "INSUFFICIENT_VERIFIED_EVIDENCE"
    assert "thời gian" in msg
    assert "vượt quá thời gian" in public_answer(
        "INSUFFICIENT_VERIFIED_EVIDENCE",
        {"status": "INSUFFICIENT_CONTEXT", "reason": "EVIDENCE_EXECUTION_TIMEOUT"},
    )
    for code in (
        "GUARDRAIL_V2_BLOCKED",
        "RULE_APPLICATION_ERROR",
        "EVIDENCE_EXECUTION_INVALID_STATE",
    ):
        mapped = public_answer(
            "INSUFFICIENT_VERIFIED_EVIDENCE",
            {"status": "INSUFFICIENT_CONTEXT", "reason": code},
        )
        assert mapped != "INSUFFICIENT_VERIFIED_EVIDENCE"
        assert "Chưa đủ căn cứ" in mapped


def test_case_summary_for_v1_2_groups_and_fail_closed_anti_leakage() -> None:
    from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
        CaseEvidenceBundle,
        CaseExecutionTelemetry,
        ExecutedEvidenceItem,
    )
    from vietnamese_labor_law_assistant.decision_support.application import LegalApplication
    from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
        EvidenceItemKind,
        EvidencePlan,
        EvidencePlanItem,
    )
    from vietnamese_labor_law_assistant.decision_support.issue_registry import (
        SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
    )
    from vietnamese_labor_law_assistant.decision_support.options import DecisionOption
    from vietnamese_labor_law_assistant.decision_support.policies import EvidenceToolName
    from vietnamese_labor_law_assistant.decision_support.rules import (
        SHA256_ARTICLE_35_CLAUSE_1,
        ConclusionStrength,
        default_decision_rule_registry,
    )
    from vietnamese_labor_law_assistant.guardrails.claim_kinds import (
        ClaimKind,
        GuardrailV2ReasonCode,
        TypedClaim,
    )
    from vietnamese_labor_law_assistant.guardrails.decision_support import (
        DEFAULT_CASE_DISCLAIMER_VI,
        GuardrailV2Result,
    )
    from vietnamese_labor_law_assistant.guardrails.enums import (
        VerificationStatus as GuardrailVerificationStatus,
    )
    from vietnamese_labor_law_assistant.guardrails.provenance import (
        CanonicalLawRef,
        DecisionRuleRef,
    )
    from vietnamese_labor_law_assistant.guardrails.verifier_registry import TypedClaimVerification

    plan = EvidencePlan(
        items=(
            EvidencePlanItem(
                item_id="EVI-001",
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                kind=EvidenceItemKind.CALCULATOR,
                tool_name=EvidenceToolName.CALCULATE_NOTICE_PERIOD,
                arguments={"contract_type": "INDEFINITE"},
                required=True,
                reason_code="CALC_NOTICE",
                priority=1,
            ),
        )
    )
    bundle = CaseEvidenceBundle(
        request_id="req-v12",
        plan=plan,
        items=(
            ExecutedEvidenceItem(
                item_id="EVI-001",
                issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
                tool_name=EvidenceToolName.CALCULATE_NOTICE_PERIOD,
                kind=EvidenceItemKind.CALCULATOR,
                ok=True,
                latency_ms=2.0,
                response={
                    "ok": True,
                    "data": {
                        "rule_id": "NOTICE_ART35_1_A_INDEFINITE",
                        "notice_days": 45,
                        "unit": "CALENDAR_DAYS",
                        "legal_basis": [{"source_chunk_id": SOURCE_CHUNK_ARTICLE_35_CLAUSE_1}],
                    },
                },
            ),
            ExecutedEvidenceItem(
                item_id="EVI-002",
                issue_code=IssueCode.CONTRACT_TERM,
                tool_name=EvidenceToolName.CALCULATE_CONTRACT_DURATION,
                kind=EvidenceItemKind.CALCULATOR,
                ok=False,
                error_code="MCP_CALL_FAILED",
                latency_ms=1.5,
                response={"ok": False},
            ),
        ),
        telemetry=CaseExecutionTelemetry(
            tool_count=2,
            retrieval_call_count=1,
            calculator_call_count=2,
            llm_call_count=1,
            context_chars_used=450,
        ),
    )
    rule_35 = default_decision_rule_registry().get("DS_ART35_1_A_INDEFINITE_NOTICE_45D")
    app_released = LegalApplication(
        application_id="APP-001",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        rule_version="1.0.0",
        facts_used=("CF-1",),
        evidence_chunk_ids=(SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,),
        calculator_call_ids=("EVI-001",),
        outcome_code="NOTICE_REQUIRED_45_CALENDAR_DAYS",
        outcome_summary_vi="Báo trước ít nhất 45 ngày theo điểm a khoản 1 Điều 35.",
        conclusion_strength=ConclusionStrength.CONDITIONAL_SUPPORTED,
        legal_basis=rule_35.legal_basis,
    )
    app_unreleased = app_released.model_copy(
        update={
            "application_id": "APP-002",
            "rule_id": "DS_ART35_1_B_FIXED_12_TO_36_NOTICE_30D",
        }
    )
    law_ref = CanonicalLawRef(
        chunk_id=SOURCE_CHUNK_ARTICLE_35_CLAUSE_1,
        article_number=35,
        clause_number=1,
        point_label="a",
        content_sha256=SHA256_ARTICLE_35_CLAUSE_1,
    )
    rule_ref_1 = DecisionRuleRef(
        rule_id="DS_ART35_1_A_INDEFINITE_NOTICE_45D",
        rule_version="1.0.0",
        application_id="APP-001",
    )
    opt_released = DecisionOption(
        option_id="OPT-001",
        application_id="APP-001",
        issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION,
        condition_vi="Nếu hợp đồng là không xác định thời hạn",
        possible_action_vi="Chuẩn bị thông báo nghỉ việc bằng văn bản trước 45 ngày.",
        expected_effect_vi="Đáp ứng điều kiện báo trước theo Điều 35.",
        risks_vi=("Rủi ro thiếu xác nhận ngày nộp thông báo",),
        evidence_refs=(rule_ref_1, law_ref),
        assumptions_vi=("Tình tiết chưa được xác minh",),
        next_checks_vi=("Đối chiếu lại hợp đồng lao động",),
        recommended_action_category="PREPARE_NOTICE",
    )
    opt_unreleased = opt_released.model_copy(
        update={"option_id": "OPT-002", "application_id": "APP-002"}
    )
    gv2_partial = GuardrailV2Result(
        status=GuardrailVerificationStatus.PARTIALLY_SUPPORTED,
        claims=(
            TypedClaimVerification(
                claim_id="CLM-APP-001",
                kind=ClaimKind.APPLICATION,
                status=GuardrailVerificationStatus.SUPPORTED,
                valid_ref_count=2,
                total_ref_count=2,
            ),
            TypedClaimVerification(
                claim_id="CLM-OPT-001",
                kind=ClaimKind.OPTION,
                status=GuardrailVerificationStatus.SUPPORTED,
                valid_ref_count=2,
                total_ref_count=2,
            ),
            TypedClaimVerification(
                claim_id="CLM-OPT-002",
                kind=ClaimKind.OPTION,
                status=GuardrailVerificationStatus.UNSUPPORTED,
                reason_codes=(GuardrailV2ReasonCode.OPTION_NOT_FOUND,),
            ),
        ),
        released_claims=(
            TypedClaim(
                claim_id="CLM-APP-001",
                kind=ClaimKind.APPLICATION,
                text=app_released.outcome_summary_vi,
                provenance_refs=(rule_ref_1, law_ref),
            ),
            TypedClaim(
                claim_id="CLM-OPT-001",
                kind=ClaimKind.OPTION,
                option_id="OPT-001",
                text=opt_released.possible_action_vi,
                provenance_refs=(rule_ref_1, law_ref),
                has_condition=True,
                has_risks=True,
                has_assumptions=True,
            ),
        ),
        blocked_claim_ids=("CLM-OPT-002",),
        safe_narrative_vi="Phân tích có điều kiện.",
        provenance_integrity_rate=0.9,
        released_provenance_integrity_rate=1.0,
        failed_closed=False,
    )
    partial_case = CaseAnalysisResult(
        request_id="req-v12",
        status=CaseAnalysisStatus.EVIDENCE_SKELETON_READY,
        reason_code="GUARDRAIL_V2_PARTIAL",
        message="Phân tích có điều kiện.",
        evidence_bundle=bundle,
        legal_applications=(app_released, app_unreleased),
        decision_options=(opt_released, opt_unreleased),
        guardrail_v2_result=gv2_partial,
        telemetry=bundle.telemetry,
    )

    summary = case_summary_for(partial_case)
    assert summary is not None
    assert len(summary.calculator_results) == 2
    assert summary.calculator_results[0].values["notice_days"] == 45
    assert summary.calculator_results[1].status == "error"
    assert [app.application_id for app in summary.legal_applications] == ["APP-001"]
    assert [opt.option_id for opt in summary.decision_options] == ["OPT-001"]
    assert len(summary.guardrail_claims) == 3
    assert summary.guardrail_summary is not None
    assert summary.guardrail_summary.released_claim_count == 2
    assert summary.guardrail_summary.blocked_claim_count == 1
    assert summary.telemetry is not None
    assert summary.telemetry.calculator_call_count == 2
    assert summary.disclaimer_vi == DEFAULT_CASE_DISCLAIMER_VI

    # Extended verification_for retains kind/status/reason_codes on checks.
    verif_resp = verification_for(
        AgentResult(
            request_id="req-v12",
            question="test",
            status=WorkflowStatus.WORKFLOW_VALID,
            answer="ok",
            disclaimer="disc",
            workflow_verification={"status": "PASS"},
            verification={
                "status": "PARTIALLY_SUPPORTED",
                "warnings": ["w1"],
                "claims": [
                    {
                        "claim_id": "CLM-OPT-001",
                        "kind": "OPTION",
                        "status": "SUPPORTED",
                        "reason_codes": ["OPTION_CONDITION_OK"],
                    }
                ],
            },
            latency_ms=1.0,
        )
    )
    assert verif_resp is not None
    assert verif_resp.checks[0]["kind"] == "OPTION"
    assert verif_resp.checks[0]["status"] == "SUPPORTED"
    assert verif_resp.checks[0]["reason_codes"] == ["OPTION_CONDITION_OK"]

    # Defense-in-depth anti-leakage: blocked, UNSUPPORTED, or GUARDRAIL_V2_ERROR leaks nothing.
    blocked_cases = [
        partial_case.model_copy(
            update={
                "reason_code": "GUARDRAIL_V2_BLOCKED",
                "guardrail_v2_result": gv2_partial.model_copy(
                    update={
                        "status": GuardrailVerificationStatus.UNSUPPORTED,
                        "failed_closed": True,
                    }
                ),
            }
        ),
        partial_case.model_copy(
            update={
                "reason_code": "GUARDRAIL_V2_PARTIAL",
                "guardrail_v2_result": gv2_partial.model_copy(
                    update={
                        "status": GuardrailVerificationStatus.UNSUPPORTED,
                        "failed_closed": False,
                    }
                ),
            }
        ),
        partial_case.model_copy(
            update={
                "reason_code": "GUARDRAIL_V2_ERROR",
                "guardrail_v2_result": None,
            }
        ),
    ]
    for blocked in blocked_cases:
        blocked_summary = case_summary_for(blocked)
        assert blocked_summary is not None
        assert blocked_summary.calculator_results == []
        assert blocked_summary.legal_applications == []
        assert blocked_summary.decision_options == []


def test_case_summary_maps_timeline_events_and_temporal_conflicts() -> None:
    from vietnamese_labor_law_assistant.decision_support.models import SourceSpan
    from vietnamese_labor_law_assistant.decision_support.timeline import (
        CaseEvent,
        CaseEventType,
        DatePrecision,
        build_timeline_from_events,
    )

    empty_summary = case_summary_for(
        CaseAnalysisResult(
            request_id="req-empty-tl",
            status=CaseAnalysisStatus.CLARIFICATION_REQUIRED,
            message="Cần thêm thông tin.",
        )
    )
    assert empty_summary is not None
    assert empty_summary.timeline_events == []

    tl = build_timeline_from_events(
        [
            CaseEvent(
                event_id="EVT-001",
                event_type=CaseEventType.CONTRACT_START,
                date_value="2026-06-01",
                date_precision=DatePrecision.EXACT,
                source_ref="user_message:r1",
                source_span=SourceSpan(start_offset=0, end_offset=10, text="2026-06-01"),
                assertion_mode=AssertionMode.EXPLICIT,
            ),
            CaseEvent(
                event_id="EVT-002",
                event_type=CaseEventType.CONTRACT_END,
                date_value="2025-05-01",
                date_precision=DatePrecision.EXACT,
                source_ref="user_message:r1",
                source_span=SourceSpan(start_offset=0, end_offset=10, text="2025-05-01"),
                assertion_mode=AssertionMode.EXPLICIT,
            ),
            CaseEvent(
                event_id="EVT-003",
                event_type=CaseEventType.WAGE_DUE,
                date_value="2025-03-10",
                date_precision=DatePrecision.EXACT,
                source_ref="user_message:r1",
                source_span=SourceSpan(start_offset=0, end_offset=10, text="2025-03-10"),
                assertion_mode=AssertionMode.EXPLICIT,
            ),
        ]
    )
    summary = case_summary_for(
        CaseAnalysisResult(
            request_id="req-tl",
            status=CaseAnalysisStatus.CLARIFICATION_REQUIRED,
            message="Cần xác nhận lại mốc thời gian.",
            timeline=tl,
        )
    )
    assert summary is not None
    assert len(summary.timeline_events) == 3
    assert len(summary.temporal_conflicts) == 1
    by_type = {ev.event_type: ev for ev in summary.timeline_events}
    assert by_type["CONTRACT_START"].calculator_eligible is False
    assert by_type["CONTRACT_END"].verification_status == "DISPUTED"
    assert by_type["WAGE_DUE"].calculator_eligible is True

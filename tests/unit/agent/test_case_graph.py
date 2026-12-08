"""Offline tests for the finite, acyclic Week-4 CaseGraph workflow."""

from __future__ import annotations

import asyncio
import inspect
from collections import defaultdict

import pytest

from vietnamese_labor_law_assistant.agent.case_graph import (
    CaseAnalysisResult,
    CaseAnalysisStatus,
    CaseGraph,
)
from vietnamese_labor_law_assistant.decision_support.clarification import (
    contains_premature_conclusion,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.intake import CaseIntakeError
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode, RefinedIssueStatus
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeInput,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)


def _grounded_fact(
    source_text: str,
    needle: str,
    *,
    fact_id: str,
    fact_key: str,
    fact_type: str,
    normalized_value: NormalizedValue,
    source_ref: str,
    occurrence: int = 0,
) -> CaseFact:
    start = -1
    cursor = 0
    for _ in range(occurrence + 1):
        start = source_text.index(needle, cursor)
        cursor = start + 1
    return CaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=needle,
        normalized_value=normalized_value,
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref=source_ref,
        source_span=SourceSpan(
            start_offset=start,
            end_offset=start + len(needle),
            text=needle,
        ),
    )


class _ScriptedExtractor:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[CaseIntakeInput] = []

    async def extract(self, case_input: CaseIntakeInput) -> CaseIntakeResult:
        self.calls.append(case_input)
        return await self._handler(case_input)


@pytest.mark.asyncio
async def test_default_case_graph_without_extractor_fails_closed() -> None:
    result = await CaseGraph().run("Tôi có tranh chấp với công ty.")
    assert isinstance(result, CaseAnalysisResult)
    assert result.status is CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY
    assert result.reason_code == "CASE_ANALYSIS_NOT_READY"
    assert "không đưa ra kết luận pháp lý" in result.message
    assert not hasattr(result, "answer")


def test_case_graph_topology_is_finite_and_acyclic_dag() -> None:
    def _assert_acyclic(runner: CaseGraph) -> None:
        compiled_graph = runner.graph.get_graph()
        adj: dict[str, list[str]] = defaultdict(list)
        nodes = set(compiled_graph.nodes)
        for edge in compiled_graph.edges:
            adj[edge.source].append(edge.target)
            assert edge.source != edge.target

        # DFS 3-color cycle detection guarantees strictly acyclic finite DAG.
        state: dict[str, int] = {}

        def _visit(node: str) -> None:
            state[node] = 1
            for nxt in adj[node]:
                assert state.get(nxt, 0) != 1, f"cycle detected via {node} -> {nxt}"
                if state.get(nxt, 0) == 0:
                    _visit(nxt)
            state[node] = 2

        for node in nodes:
            if state.get(node, 0) == 0:
                _visit(node)

    for runner in (CaseGraph(), CaseGraph(extractor=_ScriptedExtractor(lambda _: None))):
        _assert_acyclic(runner)


@pytest.mark.asyncio
async def test_case_graph_intake_errors_timeout_and_invalid_span_fail_closed() -> None:
    # 1. Blank question
    blank_res = await CaseGraph(extractor=_ScriptedExtractor(lambda _: None)).run("   ")
    assert blank_res.status is CaseAnalysisStatus.CASE_INTAKE_FAILED
    assert blank_res.reason_code == "CASE_INTAKE_INVALID_INPUT"

    # 2. CaseIntakeError
    async def _raise_intake(case_input: CaseIntakeInput) -> CaseIntakeResult:
        del case_input
        raise CaseIntakeError("CASE_INTAKE_PROVIDER_UNAVAILABLE")

    err_res = await CaseGraph(extractor=_ScriptedExtractor(_raise_intake)).run("Hỏi hợp đồng")
    assert err_res.status is CaseAnalysisStatus.CASE_INTAKE_FAILED
    assert err_res.reason_code == "CASE_INTAKE_PROVIDER_UNAVAILABLE"

    # 3. Workflow timeout
    async def _slow_extract(case_input: CaseIntakeInput) -> CaseIntakeResult:
        del case_input
        await asyncio.sleep(0.2)
        return CaseIntakeResult()

    timeout_res = await CaseGraph(
        extractor=_ScriptedExtractor(_slow_extract), workflow_timeout_seconds=0.02
    ).run("Hỏi hợp đồng")
    assert timeout_res.status is CaseAnalysisStatus.CASE_INTAKE_FAILED
    assert timeout_res.reason_code == "CASE_INTAKE_TIMEOUT"

    # 4. Defense-in-depth source span verification catches wrong offset from injected fake
    async def _bad_span(case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                CaseFact(
                    fact_id="CF-bad",
                    fact_key="CONTRACT_TYPE",
                    fact_type="TEXT",
                    raw_value="fake",
                    normalized_value="FIXED_TERM",
                    assertion_mode=AssertionMode.EXPLICIT,
                    verification_status=VerificationStatus.UNVERIFIED,
                    source_type=SourceType.USER_MESSAGE,
                    source_ref=case_input.source_ref,
                    source_span=SourceSpan(start_offset=0, end_offset=4, text="fake"),
                )
            ]
        )

    span_res = await CaseGraph(extractor=_ScriptedExtractor(_bad_span)).run("Nội dung khác")
    assert span_res.status is CaseAnalysisStatus.CASE_INTAKE_FAILED
    assert span_res.reason_code == "CASE_INTAKE_SOURCE_INVALID"

    # 5. Unexpected runtime error never leaks secret message
    async def _boom(case_input: CaseIntakeInput) -> CaseIntakeResult:
        del case_input
        raise RuntimeError("SECRET_TOKEN_SHOULD_NOT_LEAK")

    boom_res = await CaseGraph(extractor=_ScriptedExtractor(_boom)).run("Hỏi hợp đồng")
    assert boom_res.status is CaseAnalysisStatus.CASE_INTAKE_FAILED
    assert boom_res.reason_code == "CASE_INTAKE_UNEXPECTED_ERROR"
    assert "SECRET_TOKEN_SHOULD_NOT_LEAK" not in boom_res.message


@pytest.mark.asyncio
async def test_case_graph_no_supported_issues_branch() -> None:
    async def _no_issues(case_input: CaseIntakeInput) -> CaseIntakeResult:
        del case_input
        return CaseIntakeResult(facts=[], candidate_issues=[])

    res = await CaseGraph(extractor=_ScriptedExtractor(_no_issues)).run("Hỏi bản quyền phần mềm.")
    assert res.status is CaseAnalysisStatus.NO_SUPPORTED_ISSUES
    assert res.reason_code == "NO_SUPPORTED_ISSUES"
    assert res.candidate_issues == ()


@pytest.mark.asyncio
async def test_case_graph_clarification_branch_and_previously_asked_dedup() -> None:
    async def _unpaid(case_input: CaseIntakeInput) -> CaseIntakeResult:
        fact = _grounded_fact(
            case_input.source_text,
            "nợ lương",
            fact_id="CF-wage-1",
            fact_key="TERMINATION_SPECIAL_CASE",
            fact_type="ENUM",
            normalized_value="UNPAID_OR_LATE_WAGES",
            source_ref=case_input.source_ref,
        )
        return CaseIntakeResult(
            facts=[fact],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )

    graph = CaseGraph(extractor=_ScriptedExtractor(_unpaid))
    res1 = await graph.run("Công ty nợ lương nên tôi muốn nghỉ.")
    assert res1.status is CaseAnalysisStatus.CLARIFICATION_REQUIRED
    assert res1.clarification_plan is not None
    assert "FORCE_MAJEURE_WAGE_DELAY" in res1.clarification_plan.fields_needed
    assert contains_premature_conclusion(res1.message) is False
    assert res1.refined_issues[0].status is RefinedIssueStatus.POSSIBLE

    # Turn 2 skips already asked non-conflicting fields while keeping remaining fields.
    res2 = await graph.run(
        "Công ty nợ lương.",
        previously_asked_fact_keys=frozenset({"FORCE_MAJEURE_WAGE_DELAY"}),
    )
    assert res2.status is CaseAnalysisStatus.CLARIFICATION_REQUIRED
    assert res2.clarification_plan is not None
    asked = {q.fact_key for q in res2.clarification_plan.questions}
    assert "FORCE_MAJEURE_WAGE_DELAY" not in asked
    assert "EMPLOYEE_ROLE" in asked


@pytest.mark.asyncio
async def test_case_graph_evidence_skeleton_and_mixed_active_resolved_out() -> None:
    async def _mixed(case_input: CaseIntakeInput) -> CaseIntakeResult:
        facts = [
            _grounded_fact(
                case_input.source_text,
                "không xác định thời hạn",
                fact_id="CF-type",
                fact_key="CONTRACT_TYPE",
                fact_type="TEXT",
                normalized_value="INDEFINITE",
                source_ref=case_input.source_ref,
            ),
            _grounded_fact(
                case_input.source_text,
                "2024-03-01",
                fact_id="CF-start",
                fact_key="CONTRACT_START_DATE",
                fact_type="DATE",
                normalized_value="2024-03-01",
                source_ref=case_input.source_ref,
            ),
            _grounded_fact(
                case_input.source_text,
                "công ty sa thải",
                fact_id="CF-init",
                fact_key="TERMINATION_INITIATOR",
                fact_type="TEXT",
                normalized_value="EMPLOYER",
                source_ref=case_input.source_ref,
            ),
        ]
        return CaseIntakeResult(
            facts=facts,
            candidate_issues=[
                CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),
                CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
            ],
        )

    res = await CaseGraph(extractor=_ScriptedExtractor(_mixed)).run(
        "Tôi ký hợp đồng không xác định thời hạn từ 2024-03-01 và bị công ty sa thải."
    )
    assert res.status is CaseAnalysisStatus.EVIDENCE_SKELETON_READY
    assert res.evidence_skeleton is not None
    assert res.evidence_skeleton.active_issue_codes == (IssueCode.CONTRACT_TERM,)
    assert [ev.evidence_id for ev in res.evidence_skeleton.evidence_items] == ["EVR-ART20-1"]
    assert {r.issue_code: r.status for r in res.refined_issues} == {
        IssueCode.CONTRACT_TERM: RefinedIssueStatus.ACTIVE,
        IssueCode.EMPLOYEE_UNILATERAL_TERMINATION: RefinedIssueStatus.RESOLVED_OUT,
    }
    assert contains_premature_conclusion(res.message) is False


@pytest.mark.asyncio
async def test_case_graph_reasks_conflict_and_excludes_resolved_out_missing_facts() -> None:
    async def _conflicting_wage(case_input: CaseIntakeInput) -> CaseIntakeResult:
        facts = [
            _grounded_fact(
                case_input.source_text,
                "xác định thời hạn",
                fact_id="CF-type",
                fact_key="CONTRACT_TYPE",
                fact_type="TEXT",
                normalized_value="FIXED_TERM_12_TO_36_MONTHS",
                source_ref=case_input.source_ref,
            ),
            _grounded_fact(
                case_input.source_text,
                "2 tháng",
                fact_id="CF-w1",
                fact_key="UNPAID_WAGES_DURATION",
                fact_type="DURATION",
                normalized_value=2,
                source_ref=case_input.source_ref,
            ),
            _grounded_fact(
                case_input.source_text,
                "3 tháng",
                fact_id="CF-w2",
                fact_key="UNPAID_WAGES_DURATION",
                fact_type="DURATION",
                normalized_value=3,
                source_ref=case_input.source_ref,
            ),
            _grounded_fact(
                case_input.source_text,
                "nợ lương",
                fact_id="CF-sc",
                fact_key="TERMINATION_SPECIAL_CASE",
                fact_type="ENUM",
                normalized_value="UNPAID_OR_LATE_WAGES",
                source_ref=case_input.source_ref,
            ),
            _grounded_fact(
                case_input.source_text,
                "không bất khả kháng",
                fact_id="CF-fm",
                fact_key="FORCE_MAJEURE_WAGE_DELAY",
                fact_type="BOOLEAN",
                normalized_value=False,
                source_ref=case_input.source_ref,
            ),
            _grounded_fact(
                case_input.source_text,
                "nhân viên văn phòng",
                fact_id="CF-role",
                fact_key="EMPLOYEE_ROLE",
                fact_type="TEXT",
                normalized_value="STANDARD",
                source_ref=case_input.source_ref,
            ),
        ]
        return CaseIntakeResult(
            facts=facts,
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )

    res_conflict = await CaseGraph(extractor=_ScriptedExtractor(_conflicting_wage)).run(
        "Hợp đồng xác định thời hạn, nợ lương 2 tháng hay 3 tháng, không bất khả kháng, "
        "nhân viên văn phòng.",
        previously_asked_fact_keys=frozenset({"UNPAID_WAGES_DURATION"}),
    )
    assert res_conflict.status is CaseAnalysisStatus.CLARIFICATION_REQUIRED
    assert res_conflict.clarification_plan is not None
    assert [q.fact_key for q in res_conflict.clarification_plan.questions] == [
        "UNPAID_WAGES_DURATION"
    ]

    async def _mixed_possible_and_resolved(case_input: CaseIntakeInput) -> CaseIntakeResult:
        facts = [
            _grounded_fact(
                case_input.source_text,
                "sa thải",
                fact_id="CF-init",
                fact_key="TERMINATION_INITIATOR",
                fact_type="TEXT",
                normalized_value="EMPLOYER",
                source_ref=case_input.source_ref,
            ),
        ]
        return CaseIntakeResult(
            facts=facts,
            candidate_issues=[
                CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),
                CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
            ],
        )

    res_mixed = await CaseGraph(extractor=_ScriptedExtractor(_mixed_possible_and_resolved)).run(
        "Công ty sa thải tôi."
    )
    assert res_mixed.status is CaseAnalysisStatus.CLARIFICATION_REQUIRED
    assert {item.issue_code for item in res_mixed.missing_facts} == {IssueCode.CONTRACT_TERM}
    assert {r.issue_code: r.status for r in res_mixed.refined_issues} == {
        IssueCode.CONTRACT_TERM: RefinedIssueStatus.POSSIBLE,
        IssueCode.EMPLOYEE_UNILATERAL_TERMINATION: RefinedIssueStatus.RESOLVED_OUT,
    }


def test_case_graph_has_no_capability_or_mcp_dependencies() -> None:
    module = inspect.getmodule(CaseGraph)
    assert module is not None
    source = inspect.getsource(module)
    for prohibited in (
        "AgentService",
        "Mcp",
        "retrieval",
        "calculator",
        "DecisionRule",
    ):
        assert prohibited not in source


@pytest.mark.asyncio
async def test_case_graph_populates_week5_evidence_plan_and_optional_runner_safely() -> None:
    from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
        CaseEvidenceBundle,
        CaseExecutionTelemetry,
    )
    from vietnamese_labor_law_assistant.decision_support.evidence_plan import EvidencePlan
    from vietnamese_labor_law_assistant.decision_support.policies import EvidenceToolName

    async def _active_contract(case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _grounded_fact(
                    case_input.source_text,
                    "xác định thời hạn",
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="TEXT",
                    normalized_value="FIXED_TERM",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "2025-01-01",
                    fact_id="CF-2",
                    fact_key="CONTRACT_START_DATE",
                    fact_type="DATE",
                    normalized_value="2025-01-01",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "2026-01-01",
                    fact_id="CF-3",
                    fact_key="CONTRACT_END_DATE",
                    fact_type="DATE",
                    normalized_value="2026-01-01",
                    source_ref=case_input.source_ref,
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        )

    prompt = "Tôi ký hợp đồng xác định thời hạn từ 2025-01-01 đến 2026-01-01."
    plan_only = await CaseGraph(extractor=_ScriptedExtractor(_active_contract)).run(prompt)
    assert plan_only.evidence_plan is not None
    assert [i.tool_name for i in plan_only.evidence_plan.items] == [
        EvidenceToolName.CALCULATE_CONTRACT_DURATION,
        EvidenceToolName.GET_CLAUSE,
    ]
    assert plan_only.evidence_bundle is None
    assert plan_only.telemetry is not None
    assert plan_only.telemetry.llm_call_count == 1
    assert "evidence_request_skeleton" in plan_only.telemetry.node_timings_ms

    class _StubRunner:
        async def execute(self, plan: EvidencePlan, *, request_id: str) -> CaseEvidenceBundle:
            return CaseEvidenceBundle(
                request_id=request_id,
                plan=plan,
                telemetry=CaseExecutionTelemetry(tool_count=len(plan.items)),
                all_required_succeeded=True,
            )

    with_runner = await CaseGraph(
        extractor=_ScriptedExtractor(_active_contract),
        evidence_executor=_StubRunner(),
    ).run(prompt)
    assert with_runner.status is CaseAnalysisStatus.EVIDENCE_SKELETON_READY
    assert with_runner.reason_code == "EVIDENCE_COLLECTED_PENDING_RULES_V1_2"
    assert with_runner.evidence_bundle is not None
    assert with_runner.telemetry is not None
    assert "execute_evidence_plan" in with_runner.telemetry.node_timings_ms

    class _BoomRunner:
        async def execute(self, plan: EvidencePlan, *, request_id: str) -> CaseEvidenceBundle:
            del plan, request_id
            raise RuntimeError("SECRET_INTERNAL_STACK")

    failed_runner = await CaseGraph(
        extractor=_ScriptedExtractor(_active_contract),
        evidence_executor=_BoomRunner(),
    ).run(prompt)
    assert failed_runner.status is CaseAnalysisStatus.EVIDENCE_SKELETON_READY
    assert failed_runner.reason_code == "EVIDENCE_EXECUTION_ERROR"
    assert "SECRET_INTERNAL_STACK" not in failed_runner.message


@pytest.mark.asyncio
async def test_case_graph_enforces_cumulative_workflow_timeout_across_stages() -> None:
    from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
        CaseEvidenceBundle,
        CaseExecutionTelemetry,
    )
    from vietnamese_labor_law_assistant.decision_support.evidence_plan import EvidencePlan

    async def _moderately_slow_extract(case_input: CaseIntakeInput) -> CaseIntakeResult:
        await asyncio.sleep(0.05)
        return CaseIntakeResult(
            facts=[
                _grounded_fact(
                    case_input.source_text,
                    "xác định thời hạn",
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="TEXT",
                    normalized_value="FIXED_TERM",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "2025-01-01",
                    fact_id="CF-2",
                    fact_key="CONTRACT_START_DATE",
                    fact_type="DATE",
                    normalized_value="2025-01-01",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "2026-01-01",
                    fact_id="CF-3",
                    fact_key="CONTRACT_END_DATE",
                    fact_type="DATE",
                    normalized_value="2026-01-01",
                    source_ref=case_input.source_ref,
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        )

    class _SlowRunner:
        async def execute(self, plan: EvidencePlan, *, request_id: str) -> CaseEvidenceBundle:
            await asyncio.sleep(0.15)
            return CaseEvidenceBundle(
                request_id=request_id,
                plan=plan,
                telemetry=CaseExecutionTelemetry(),
            )

    res = await CaseGraph(
        extractor=_ScriptedExtractor(_moderately_slow_extract),
        evidence_executor=_SlowRunner(),
        workflow_timeout_seconds=0.09,
    ).run("Tôi ký hợp đồng xác định thời hạn từ 2025-01-01 đến 2026-01-01.")
    assert res.status is CaseAnalysisStatus.EVIDENCE_SKELETON_READY
    assert res.reason_code == "EVIDENCE_EXECUTION_TIMEOUT"


@pytest.mark.asyncio
async def test_case_graph_optional_week6_rule_runner_and_fail_closed_behavior() -> None:
    from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
        BundleCaseRuleRunner,
        CaseEvidenceBundle,
        CaseExecutionTelemetry,
    )
    from vietnamese_labor_law_assistant.decision_support.evidence_plan import EvidencePlan
    from vietnamese_labor_law_assistant.decision_support.issue_registry import (
        SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    )
    from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService

    async def _indefinite_extract(case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _grounded_fact(
                    case_input.source_text,
                    "không xác định thời hạn",
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="TEXT",
                    normalized_value="INDEFINITE",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "2024-03-01",
                    fact_id="CF-2",
                    fact_key="CONTRACT_START_DATE",
                    fact_type="DATE",
                    normalized_value="2024-03-01",
                    source_ref=case_input.source_ref,
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        )

    class _StubEvidenceRunner:
        async def execute(self, plan: EvidencePlan, *, request_id: str) -> CaseEvidenceBundle:
            return CaseEvidenceBundle(
                request_id=request_id,
                plan=plan,
                collected_chunk_ids=(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,),
                telemetry=CaseExecutionTelemetry(tool_count=len(plan.items)),
                all_required_succeeded=True,
            )

    prompt = "Tôi ký hợp đồng không xác định thời hạn từ ngày 2024-03-01."
    runner = BundleCaseRuleRunner(DecisionSupportRuleService())
    graph = CaseGraph(
        extractor=_ScriptedExtractor(_indefinite_extract),
        evidence_executor=_StubEvidenceRunner(),
        rule_runner=runner,
    )
    res = await graph.run(prompt)
    assert res.status is CaseAnalysisStatus.EVIDENCE_SKELETON_READY
    assert res.reason_code == "RULES_APPLIED_PENDING_GUARDRAIL_V2"
    assert len(res.legal_applications) == 1
    assert res.legal_applications[0].rule_id == "DS_ART20_1_A_INDEFINITE"
    assert res.rule_evaluation is not None and res.rule_evaluation.llm_call_count == 0
    assert res.telemetry is not None
    assert res.telemetry.llm_call_count == 1
    assert "apply_case_rules" in res.telemetry.node_timings_ms

    # Failing rule runner degrades safely without leaking internal traceback details.
    class _BoomRuleRunner:
        def evaluate(self, intake, refined_issues, missing_report, evidence_bundle):
            del intake, refined_issues, missing_report, evidence_bundle
            raise RuntimeError("SECRET_RULE_INTERNAL_DETAIL")

    failed_res = await CaseGraph(
        extractor=_ScriptedExtractor(_indefinite_extract),
        evidence_executor=_StubEvidenceRunner(),
        rule_runner=_BoomRuleRunner(),
    ).run(prompt)
    assert failed_res.reason_code == "RULE_APPLICATION_ERROR"
    assert failed_res.legal_applications == ()
    assert "SECRET_RULE_INTERNAL_DETAIL" not in failed_res.message

    # Empty evidence plan (PROBATION UNSUPPORTED_SCOPE) still routes directly to apply_case_rules.
    async def _probation_extract(case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _grounded_fact(
                    case_input.source_text,
                    "thử việc",
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="TEXT",
                    normalized_value="PROBATION",
                    source_ref=case_input.source_ref,
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        )

    probation_res = await CaseGraph(
        extractor=_ScriptedExtractor(_probation_extract),
        evidence_executor=_StubEvidenceRunner(),
        rule_runner=runner,
    ).run("Tôi đang làm thử việc.")
    assert probation_res.evidence_bundle is None
    assert probation_res.legal_applications[0].outcome_code == "CONTRACT_TYPE_OUTSIDE_ART20_SCOPE"


@pytest.mark.asyncio
async def test_case_graph_optional_week7_guardrail_runner_and_fail_closed_behavior() -> None:
    from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
        BundleCaseRuleRunner,
        CaseEvidenceBundle,
        CaseExecutionTelemetry,
    )
    from vietnamese_labor_law_assistant.agent.case_guardrail_runner import (
        BundleCaseGuardrailRunner,
        CaseGuardrailRunOutcome,
    )
    from vietnamese_labor_law_assistant.decision_support.evidence_plan import EvidencePlan
    from vietnamese_labor_law_assistant.decision_support.issue_registry import (
        SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    )
    from vietnamese_labor_law_assistant.decision_support.narrative import CaseNarrativeDraft
    from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
    from vietnamese_labor_law_assistant.guardrails.decision_support import GuardrailV2Result
    from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus

    async def _indef_extract(case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _grounded_fact(
                    case_input.source_text,
                    "không xác định thời hạn",
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="TEXT",
                    normalized_value="INDEFINITE",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "2024-03-01",
                    fact_id="CF-2",
                    fact_key="CONTRACT_START_DATE",
                    fact_type="DATE",
                    normalized_value="2024-03-01",
                    source_ref=case_input.source_ref,
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        )

    class _StubEvidenceRunner:
        async def execute(self, plan: EvidencePlan, *, request_id: str) -> CaseEvidenceBundle:
            return CaseEvidenceBundle(
                request_id=request_id,
                plan=plan,
                collected_chunk_ids=(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,),
                telemetry=CaseExecutionTelemetry(tool_count=len(plan.items)),
                all_required_succeeded=True,
            )

    prompt = "Tôi ký hợp đồng không xác định thời hạn từ ngày 2024-03-01."
    graph = CaseGraph(
        extractor=_ScriptedExtractor(_indef_extract),
        evidence_executor=_StubEvidenceRunner(),
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
        guardrail_runner=BundleCaseGuardrailRunner(),
    )
    verified_res = await graph.run(prompt)
    assert verified_res.reason_code == "GUARDRAIL_V2_VERIFIED"
    assert verified_res.guardrail_v2_result is not None
    assert verified_res.guardrail_v2_result.status is VerificationStatus.SUPPORTED
    assert verified_res.guardrail_v2_result.unsupported_application_claim_released == 0
    assert len(verified_res.typed_claims) >= 4
    assert verified_res.telemetry is not None
    assert "verify_case_claims" in verified_res.telemetry.node_timings_ms
    assert verified_res.telemetry.llm_call_count == 1

    class _PartialRunner:
        def verify(
            self,
            intake,
            refined_issues,
            evidence_bundle,
            rule_evaluation,
            *,
            source_text=None,
        ) -> CaseGuardrailRunOutcome:
            del intake, refined_issues, evidence_bundle, rule_evaluation, source_text
            return CaseGuardrailRunOutcome(
                draft=CaseNarrativeDraft(claims=(), llm_call_count=0),
                verification=GuardrailV2Result(
                    status=VerificationStatus.PARTIALLY_SUPPORTED,
                    safe_narrative_vi="Nội dung bán phần.",
                    failed_closed=False,
                ),
            )

    partial_res = await CaseGraph(
        extractor=_ScriptedExtractor(_indef_extract),
        evidence_executor=_StubEvidenceRunner(),
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
        guardrail_runner=_PartialRunner(),
    ).run(prompt)
    assert partial_res.reason_code == "GUARDRAIL_V2_PARTIAL"

    class _BoomGuardrailRunner:
        def verify(
            self,
            intake,
            refined_issues,
            evidence_bundle,
            rule_evaluation,
            *,
            source_text=None,
        ):
            del intake, refined_issues, evidence_bundle, rule_evaluation, source_text
            raise RuntimeError("SECRET_GUARDRAIL_TRACEBACK_XYZ")

    err_res = await CaseGraph(
        extractor=_ScriptedExtractor(_indef_extract),
        evidence_executor=_StubEvidenceRunner(),
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
        guardrail_runner=_BoomGuardrailRunner(),
    ).run(prompt)
    assert err_res.reason_code == "GUARDRAIL_V2_ERROR"
    assert err_res.typed_claims == ()
    assert err_res.guardrail_v2_result is None
    assert err_res.decision_options == ()
    assert "SECRET_GUARDRAIL_TRACEBACK_XYZ" not in err_res.message

    # Released verified options stay present, while partial/blocked filters strictly.
    assert len(verified_res.decision_options) >= 1
    verified_opt_ids = {opt.option_id for opt in verified_res.decision_options}
    assert verified_opt_ids == {
        c.option_id for c in verified_res.typed_claims if c.option_id is not None
    }

    from vietnamese_labor_law_assistant.decision_support.options import build_decision_options
    from vietnamese_labor_law_assistant.guardrails.claim_kinds import ClaimKind, TypedClaim

    class _PartialOptionFilterRunner:
        def verify(
            self,
            intake,
            refined_issues,
            evidence_bundle,
            rule_evaluation,
            *,
            source_text=None,
        ) -> CaseGuardrailRunOutcome:
            del refined_issues, evidence_bundle, source_text
            built = build_decision_options(rule_evaluation, facts=intake.facts)
            assert len(built) >= 1
            first_opt = built[0]
            extra_opt = first_opt.model_copy(update={"option_id": "OPT-999"})
            return CaseGuardrailRunOutcome(
                draft=CaseNarrativeDraft(claims=(), llm_call_count=0),
                verification=GuardrailV2Result(
                    status=VerificationStatus.PARTIALLY_SUPPORTED,
                    released_claims=(
                        TypedClaim(
                            claim_id="CLM-OPT-001",
                            kind=ClaimKind.OPTION,
                            option_id=first_opt.option_id,
                            text=first_opt.possible_action_vi,
                            provenance_refs=first_opt.evidence_refs,
                            has_condition=True,
                            has_risks=True,
                            has_assumptions=True,
                        ),
                    ),
                    blocked_claim_ids=("CLM-OPT-999",),
                    safe_narrative_vi=first_opt.possible_action_vi,
                    failed_closed=False,
                ),
                decision_options=(first_opt, extra_opt),
            )

    partial_opt_res = await CaseGraph(
        extractor=_ScriptedExtractor(_indef_extract),
        evidence_executor=_StubEvidenceRunner(),
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
        guardrail_runner=_PartialOptionFilterRunner(),
    ).run(prompt)
    assert [opt.option_id for opt in partial_opt_res.decision_options] == ["OPT-001"]

    class _BlockedOptionRunner:
        def verify(
            self,
            intake,
            refined_issues,
            evidence_bundle,
            rule_evaluation,
            *,
            source_text=None,
        ) -> CaseGuardrailRunOutcome:
            del refined_issues, evidence_bundle, source_text
            built = build_decision_options(rule_evaluation, facts=intake.facts)
            return CaseGuardrailRunOutcome(
                draft=CaseNarrativeDraft(claims=(), llm_call_count=0),
                verification=GuardrailV2Result(
                    status=VerificationStatus.UNSUPPORTED,
                    safe_narrative_vi="INSUFFICIENT_VERIFIED_EVIDENCE",
                    failed_closed=True,
                ),
                decision_options=built,
            )

    blocked_opt_res = await CaseGraph(
        extractor=_ScriptedExtractor(_indef_extract),
        evidence_executor=_StubEvidenceRunner(),
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
        guardrail_runner=_BlockedOptionRunner(),
    ).run(prompt)
    assert blocked_opt_res.reason_code == "GUARDRAIL_V2_BLOCKED"
    assert blocked_opt_res.decision_options == ()


@pytest.mark.asyncio
async def test_case_graph_multiturn_prior_facts_and_source_texts_by_ref() -> None:
    from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
        BundleCaseRuleRunner,
        CaseEvidenceBundle,
        CaseExecutionTelemetry,
    )
    from vietnamese_labor_law_assistant.agent.case_guardrail_runner import BundleCaseGuardrailRunner
    from vietnamese_labor_law_assistant.decision_support.evidence_plan import EvidencePlan
    from vietnamese_labor_law_assistant.decision_support.issue_registry import (
        SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,
    )
    from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService
    from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus

    turn1_text = "Tôi ký hợp đồng không xác định thời hạn với công ty."
    turn1_ref = "user_message:turn-1"
    prior_fact = _grounded_fact(
        turn1_text,
        "không xác định thời hạn",
        fact_id="CF-1",
        fact_key="CONTRACT_TYPE",
        fact_type="ENUM",
        normalized_value="INDEFINITE",
        source_ref=turn1_ref,
    )

    async def _turn2_extract(case_input: CaseIntakeInput) -> CaseIntakeResult:
        # Turn 2 also starts with CF-1 and emits only the new date fact.
        return CaseIntakeResult(
            facts=[
                _grounded_fact(
                    case_input.source_text,
                    "2024-03-01",
                    fact_id="CF-1",
                    fact_key="CONTRACT_START_DATE",
                    fact_type="DATE",
                    normalized_value="2024-03-01",
                    source_ref=case_input.source_ref,
                )
            ],
            candidate_issues=[],
        )

    class _StubEvidenceRunner:
        async def execute(self, plan: EvidencePlan, *, request_id: str) -> CaseEvidenceBundle:
            return CaseEvidenceBundle(
                request_id=request_id,
                plan=plan,
                collected_chunk_ids=(SOURCE_CHUNK_ARTICLE_20_CLAUSE_1,),
                telemetry=CaseExecutionTelemetry(tool_count=len(plan.items)),
                all_required_succeeded=True,
            )

    graph = CaseGraph(
        extractor=_ScriptedExtractor(_turn2_extract),
        evidence_executor=_StubEvidenceRunner(),
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
        guardrail_runner=BundleCaseGuardrailRunner(),
    )
    res = await graph.run(
        "Ngày bắt đầu hợp đồng là 2024-03-01.",
        prior_facts=(prior_fact,),
        prior_candidate_issues=(CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),),
        source_texts_by_ref={turn1_ref: turn1_text},
    )
    assert res.reason_code == "GUARDRAIL_V2_VERIFIED"
    assert res.guardrail_v2_result is not None
    assert res.guardrail_v2_result.status is VerificationStatus.SUPPORTED
    assert len(res.turn_facts) == 1 and res.turn_facts[0].fact_key == "CONTRACT_START_DATE"
    assert {f.fact_key for f in res.facts} == {"CONTRACT_TYPE", "CONTRACT_START_DATE"}
    assert res.timeline is not None
    assert len(res.timeline.events) == 1
    assert res.timeline.events[0].date_value == "2024-03-01"


@pytest.mark.asyncio
async def test_case_graph_timeline_detects_temporal_conflict_and_blocks_calculator() -> None:
    from vietnamese_labor_law_assistant.decision_support.timeline import (
        CaseEventType,
        TemporalConflictKind,
    )

    text = "Hợp đồng xác định thời hạn bắt đầu từ 2026-06-01 đến 2025-05-01."

    async def _extract(case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _grounded_fact(
                    case_input.source_text,
                    "xác định thời hạn",
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="ENUM",
                    normalized_value="FIXED_TERM",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "2026-06-01",
                    fact_id="CF-2",
                    fact_key="CONTRACT_START_DATE",
                    fact_type="DATE",
                    normalized_value="2026-06-01",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "2025-05-01",
                    fact_id="CF-3",
                    fact_key="CONTRACT_END_DATE",
                    fact_type="DATE",
                    normalized_value="2025-05-01",
                    source_ref=case_input.source_ref,
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
        )

    graph = CaseGraph(extractor=_ScriptedExtractor(_extract))
    res = await graph.run(text)
    assert res.status is CaseAnalysisStatus.CLARIFICATION_REQUIRED
    assert res.timeline is not None
    assert len(res.timeline.conflicts) == 1
    assert res.timeline.conflicts[0].conflict_kind is TemporalConflictKind.CONTRACT_END_BEFORE_START
    assert CaseEventType.CONTRACT_START not in res.timeline.calculator_ready_dates
    assert CaseEventType.CONTRACT_END not in res.timeline.calculator_ready_dates


@pytest.mark.asyncio
async def test_case_graph_ambiguous_document_routes_to_clarification_required() -> None:
    from vietnamese_labor_law_assistant.agent.case_evidence_executor import (
        BundleCaseRuleRunner,
        CaseEvidenceExecutor,
    )
    from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService

    prompt = (
        "Tôi làm hợp đồng không xác định thời hạn tại vị trí thông thường, "
        "không thuộc trường hợp đặc biệt và muốn nghỉ việc."
    )

    async def _extract(case_input: CaseIntakeInput) -> CaseIntakeResult:
        return CaseIntakeResult(
            facts=[
                _grounded_fact(
                    case_input.source_text,
                    "không xác định thời hạn",
                    fact_id="CF-1",
                    fact_key="CONTRACT_TYPE",
                    fact_type="TEXT",
                    normalized_value="INDEFINITE",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "không thuộc trường hợp đặc biệt",
                    fact_id="CF-2",
                    fact_key="TERMINATION_SPECIAL_CASE",
                    fact_type="TEXT",
                    normalized_value="NONE",
                    source_ref=case_input.source_ref,
                ),
                _grounded_fact(
                    case_input.source_text,
                    "vị trí thông thường",
                    fact_id="CF-3",
                    fact_key="EMPLOYEE_ROLE",
                    fact_type="TEXT",
                    normalized_value="STANDARD",
                    source_ref=case_input.source_ref,
                ),
            ],
            candidate_issues=[CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION)],
        )

    class _AmbiguousRetrievalGateway:
        async def execute(self, tool_name: str, arguments: dict[str, object]) -> dict[str, object]:
            del arguments
            return {
                "ok": False,
                "data": None,
                "error": {
                    "code": "AMBIGUOUS_DOCUMENT",
                    "message": "Multiple candidate documents matched.",
                    "retryable": False,
                    "details": {
                        "candidate_documents_summary": (
                            "vn_bll_2019 (45/2019/QH14); vn_bll_partial (99/2026/QH15)"
                        )
                    },
                },
                "meta": {"tool": tool_name, "schema_version": "1.0", "request_id": "cg-amb"},
            }

    class _OkCalcGateway:
        async def execute(self, tool_name: str, arguments: dict[str, object]) -> dict[str, object]:
            del arguments
            return {
                "ok": True,
                "data": {"required_notice_days": 45},
                "error": None,
                "meta": {"tool": tool_name, "schema_version": "1.0", "request_id": "cg-calc"},
            }

    executor = CaseEvidenceExecutor(
        retrieval_gateway=_AmbiguousRetrievalGateway(),  # type: ignore[arg-type]
        calculator_gateway=_OkCalcGateway(),  # type: ignore[arg-type]
    )
    graph = CaseGraph(
        extractor=_ScriptedExtractor(_extract),
        evidence_executor=executor,
        rule_runner=BundleCaseRuleRunner(DecisionSupportRuleService()),
    )
    res = await graph.run(prompt)
    assert res.status is CaseAnalysisStatus.CLARIFICATION_REQUIRED
    assert res.reason_code == "AMBIGUOUS_DOCUMENT"
    assert "vn_bll_2019 (45/2019/QH14)" in res.message
    assert "vn_bll_partial (99/2026/QH15)" in res.message
    assert res.legal_applications == ()
    assert res.guardrail_v2_result is None

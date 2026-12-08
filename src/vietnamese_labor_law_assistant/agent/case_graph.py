"""Finite, fail-closed Week 4–6 case-analysis LangGraph orchestration boundary."""

from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any, Literal, Protocol, TypedDict, cast

import structlog
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from vietnamese_labor_law_assistant.decision_support.application import (
    CaseRuleEvaluationResult,
    LegalApplication,
)
from vietnamese_labor_law_assistant.decision_support.case_merge import merge_turn_intake
from vietnamese_labor_law_assistant.decision_support.clarification import (
    ClarificationPlan,
    build_clarification_plan,
    contains_premature_conclusion,
)
from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
    EvidencePlan,
    build_evidence_plan,
)
from vietnamese_labor_law_assistant.decision_support.intake import (
    CaseIntakeError,
    validate_case_intake_result,
)
from vietnamese_labor_law_assistant.decision_support.issue_refinement import (
    build_evidence_request_skeleton,
    clarification_report_for_unresolved_issues,
    format_evidence_skeleton_message_vi,
    needs_case_clarification,
    refine_issues,
)
from vietnamese_labor_law_assistant.decision_support.issue_registry import (
    IssueRegistry,
    default_issue_registry,
)
from vietnamese_labor_law_assistant.decision_support.issues import (
    EvidenceRequestSkeleton,
    RefinedIssue,
    RefinedIssueStatus,
)
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    MissingFactItem,
    MissingFactReport,
    assert_no_critical_fact_leakage,
    detect_missing_facts,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeInput,
    CaseIntakeResult,
)
from vietnamese_labor_law_assistant.decision_support.options import DecisionOption
from vietnamese_labor_law_assistant.decision_support.policies import CaseAnalysisPolicy
from vietnamese_labor_law_assistant.decision_support.protocols import CaseIntakeExtractor
from vietnamese_labor_law_assistant.decision_support.timeline import (
    CaseTimeline,
    build_timeline_from_facts,
)
from vietnamese_labor_law_assistant.guardrails.claim_kinds import TypedClaim
from vietnamese_labor_law_assistant.guardrails.decision_support import GuardrailV2Result
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus

from .case_evidence_executor import CaseEvidenceBundle, CaseExecutionTelemetry
from .case_guardrail_runner import CaseGuardrailRunOutcome

_NOT_READY_MESSAGE = (
    "Chức năng phân tích vụ việc chưa sẵn sàng; hệ thống không đưa ra kết luận pháp lý."
)
_SAFE_FAIL_MESSAGE = (
    "Không thể xử lý an toàn nội dung tình huống ở thời điểm hiện tại; hệ thống không đưa ra "
    "kết luận pháp lý."
)
_NO_SUPPORTED_ISSUES_MESSAGE = (
    "Chưa nhận diện được vấn đề thuộc phạm vi Bộ luật Lao động đang hỗ trợ (loại/thời hạn hợp "
    "đồng theo Điều 20 hoặc đơn phương chấm dứt hợp đồng theo Điều 35); hệ thống không đưa ra "
    "kết luận pháp lý."
)


class CaseEvidenceRunner(Protocol):
    """Port executing a validated EvidencePlan without tying CaseGraph to transport details."""

    async def execute(
        self,
        plan: EvidencePlan,
        *,
        request_id: str,
    ) -> CaseEvidenceBundle: ...


class CaseRuleRunner(Protocol):
    """Port applying deterministic case rules over refined issues and collected evidence."""

    def evaluate(
        self,
        intake: CaseIntakeResult,
        refined_issues: Sequence[RefinedIssue],
        missing_report: MissingFactReport,
        evidence_bundle: CaseEvidenceBundle | None,
    ) -> CaseRuleEvaluationResult: ...


class CaseGuardrailRunner(Protocol):
    """Port projecting verified rules into typed claims and checking provenance fail-closed."""

    def verify(
        self,
        intake: CaseIntakeResult,
        refined_issues: Sequence[RefinedIssue],
        evidence_bundle: CaseEvidenceBundle | None,
        rule_evaluation: CaseRuleEvaluationResult,
        *,
        source_text: str | None = None,
    ) -> CaseGuardrailRunOutcome: ...


class CaseAnalysisStatus(StrEnum):
    """Finite terminal outcomes for Week 4–7 case-analysis orchestration."""

    CASE_ANALYSIS_NOT_READY = "CASE_ANALYSIS_NOT_READY"
    CASE_INTAKE_FAILED = "CASE_INTAKE_FAILED"
    NO_SUPPORTED_ISSUES = "NO_SUPPORTED_ISSUES"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    EVIDENCE_SKELETON_READY = "EVIDENCE_SKELETON_READY"


class CaseAnalysisResult(BaseModel):
    """Typed fail-closed result; deliberately excludes any direct legal conclusion field."""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1)
    status: CaseAnalysisStatus
    reason_code: str = Field(default="", max_length=80)
    message: str = Field(min_length=1, max_length=4000)
    facts: tuple[CaseFact, ...] = ()
    turn_facts: tuple[CaseFact, ...] = ()
    candidate_issues: tuple[CandidateIssue, ...] = ()
    missing_facts: tuple[MissingFactItem, ...] = ()
    refined_issues: tuple[RefinedIssue, ...] = ()
    clarification_plan: ClarificationPlan | None = None
    evidence_skeleton: EvidenceRequestSkeleton | None = None
    evidence_plan: EvidencePlan | None = None
    evidence_bundle: CaseEvidenceBundle | None = None
    legal_applications: tuple[LegalApplication, ...] = ()
    rule_evaluation: CaseRuleEvaluationResult | None = None
    decision_options: tuple[DecisionOption, ...] = ()
    typed_claims: tuple[TypedClaim, ...] = ()
    guardrail_v2_result: GuardrailV2Result | None = None
    timeline: CaseTimeline | None = None
    telemetry: CaseExecutionTelemetry | None = None

    @model_validator(mode="after")
    def populate_default_reason_code(self) -> CaseAnalysisResult:
        """Default blank reason_code to the typed CaseAnalysisStatus value."""
        if not self.reason_code.strip():
            self.reason_code = self.status.value
        return self


class CaseAnalysisState(TypedDict, total=False):
    """Finite acyclic state carried across the Week 4–6 case-analysis LangGraph pipeline."""

    request_id: str
    question: str
    normalized_question: str
    previously_asked_fact_keys: list[str]
    prior_facts: list[CaseFact]
    prior_candidate_issues: list[CandidateIssue]
    turn_facts: list[CaseFact]
    source_texts_by_ref: dict[str, str]
    documents: list[Any]
    outcome: str
    status: str
    reason_code: str
    message: str
    intake_result: CaseIntakeResult | None
    missing_report: MissingFactReport | None
    public_missing_report: MissingFactReport | None
    clarification_plan: ClarificationPlan | None
    refined_issues: list[RefinedIssue]
    evidence_skeleton: EvidenceRequestSkeleton | None
    evidence_plan: EvidencePlan | None
    evidence_bundle: CaseEvidenceBundle | None
    legal_applications: list[LegalApplication]
    rule_evaluation: CaseRuleEvaluationResult | None
    decision_options: list[DecisionOption]
    typed_claims: list[TypedClaim]
    guardrail_v2_result: GuardrailV2Result | None
    timeline: CaseTimeline | None
    workflow_started: float
    node_timings_ms: dict[str, float]
    llm_call_count: int
    telemetry: CaseExecutionTelemetry | None


def _updated_timings(state: CaseAnalysisState, node_name: str, started: float) -> dict[str, float]:
    timings = dict(state.get("node_timings_ms") or {})
    timings[node_name] = round((time.perf_counter() - started) * 1000.0, 3)
    return timings


def _remaining_timeout(state: CaseAnalysisState, total: float | None) -> float | None:
    if total is None:
        return None
    started = state.get("workflow_started")
    if started is None:
        return total
    return total - (time.perf_counter() - float(started))


def build_case_graph(
    extractor: CaseIntakeExtractor | None = None,
    registry: IssueRegistry | None = None,
    *,
    policy: CaseAnalysisPolicy | None = None,
    evidence_executor: CaseEvidenceRunner | None = None,
    rule_runner: CaseRuleRunner | None = None,
    guardrail_runner: CaseGuardrailRunner | None = None,
    workflow_timeout_seconds: float | None = None,
    max_input_length: int | None = None,
    max_questions_per_round: int | None = None,
) -> StateGraph[CaseAnalysisState]:
    """Build the finite acyclic Week 4–7 case-analysis LangGraph workflow."""
    active_registry = default_issue_registry() if registry is None else registry
    active_policy = CaseAnalysisPolicy() if policy is None else policy
    effective_max_input = (
        max_input_length if max_input_length is not None else active_policy.max_input_length
    )
    effective_max_questions = (
        max_questions_per_round
        if max_questions_per_round is not None
        else active_policy.max_clarification_questions
    )
    effective_timeout = (
        workflow_timeout_seconds
        if workflow_timeout_seconds is not None
        else (active_policy.workflow_timeout_seconds if policy is not None else None)
    )
    logger = structlog.get_logger(__name__)

    async def normalize_input(state: CaseAnalysisState) -> dict[str, object]:
        started = time.perf_counter()
        workflow_started = state.get("workflow_started")
        effective_start = started if workflow_started is None else float(workflow_started)
        normalized = " ".join(str(state.get("question", "")).split())[:effective_max_input]
        timings = _updated_timings(state, "normalize_input", started)
        if extractor is None:
            return {
                "normalized_question": normalized,
                "workflow_started": effective_start,
                "outcome": "not_ready",
                "node_timings_ms": timings,
            }
        if not normalized:
            return {
                "normalized_question": "",
                "workflow_started": effective_start,
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_INVALID_INPUT",
                "message": _SAFE_FAIL_MESSAGE,
                "node_timings_ms": timings,
            }
        return {
            "normalized_question": normalized,
            "workflow_started": effective_start,
            "outcome": "ok",
            "node_timings_ms": timings,
        }

    def route_after_normalize(
        state: CaseAnalysisState,
    ) -> Literal["not_ready", "fail_closed", "case_intake"]:
        outcome = state.get("outcome")
        if outcome == "not_ready":
            return "not_ready"
        if outcome == "fail_closed":
            return "fail_closed"
        return "case_intake"

    async def not_ready(state: CaseAnalysisState) -> dict[str, object]:
        started = time.perf_counter()
        return {
            "status": CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY.value,
            "reason_code": CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY.value,
            "message": _NOT_READY_MESSAGE,
            "node_timings_ms": _updated_timings(state, "not_ready", started),
        }

    async def case_intake(state: CaseAnalysisState) -> dict[str, object]:
        assert extractor is not None
        started = time.perf_counter()
        request_id = str(state.get("request_id", "")).strip()
        normalized_question = str(state.get("normalized_question", "")).strip()
        if not request_id or not normalized_question:
            return {
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_INVALID_INPUT",
                "message": _SAFE_FAIL_MESSAGE,
                "node_timings_ms": _updated_timings(state, "case_intake", started),
            }
        case_input = CaseIntakeInput(
            source_text=normalized_question,
            source_ref=f"user_message:{request_id}",
        )
        llm_calls = int(state.get("llm_call_count", 0)) + 1
        remaining = _remaining_timeout(state, effective_timeout)
        if remaining is not None and remaining <= 0.0:
            logger.warning("case_graph_intake_failed", reason_code="CASE_INTAKE_TIMEOUT")
            return {
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_TIMEOUT",
                "message": _SAFE_FAIL_MESSAGE,
                "llm_call_count": llm_calls,
                "node_timings_ms": _updated_timings(state, "case_intake", started),
            }
        try:
            coro = extractor.extract(case_input)
            raw_result = (
                await asyncio.wait_for(coro, timeout=remaining)
                if remaining is not None
                else await coro
            )
            validated = validate_case_intake_result(case_input, raw_result)
        except CaseIntakeError as exc:
            logger.warning("case_graph_intake_failed", reason_code=exc.reason)
            return {
                "outcome": "fail_closed",
                "reason_code": exc.reason,
                "message": _SAFE_FAIL_MESSAGE,
                "llm_call_count": llm_calls,
                "node_timings_ms": _updated_timings(state, "case_intake", started),
            }
        except TimeoutError:
            logger.warning("case_graph_intake_failed", reason_code="CASE_INTAKE_TIMEOUT")
            return {
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_TIMEOUT",
                "message": _SAFE_FAIL_MESSAGE,
                "llm_call_count": llm_calls,
                "node_timings_ms": _updated_timings(state, "case_intake", started),
            }
        except (ValueError, ValidationError) as exc:
            logger.warning(
                "case_graph_intake_failed",
                reason_code="CASE_INTAKE_SOURCE_INVALID",
                exception_type=type(exc).__name__,
            )
            return {
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_SOURCE_INVALID",
                "message": _SAFE_FAIL_MESSAGE,
                "llm_call_count": llm_calls,
                "node_timings_ms": _updated_timings(state, "case_intake", started),
            }
        except Exception as exc:
            logger.warning(
                "case_graph_intake_failed",
                reason_code="CASE_INTAKE_UNEXPECTED_ERROR",
                exception_type=type(exc).__name__,
            )
            return {
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_UNEXPECTED_ERROR",
                "message": _SAFE_FAIL_MESSAGE,
                "llm_call_count": llm_calls,
                "node_timings_ms": _updated_timings(state, "case_intake", started),
            }

        timings = _updated_timings(state, "case_intake", started)
        turn_facts = list(validated.facts)
        prior_facts = list(state.get("prior_facts") or ())
        prior_issues = list(state.get("prior_candidate_issues") or ())
        if prior_facts or prior_issues:
            try:
                merged_intake = merge_turn_intake(prior_facts, prior_issues, validated)
            except (ValueError, ValidationError) as exc:
                logger.warning(
                    "case_graph_intake_failed",
                    reason_code="CASE_INTAKE_SOURCE_INVALID",
                    exception_type=type(exc).__name__,
                )
                return {
                    "outcome": "fail_closed",
                    "reason_code": "CASE_INTAKE_SOURCE_INVALID",
                    "message": _SAFE_FAIL_MESSAGE,
                    "llm_call_count": llm_calls,
                    "node_timings_ms": timings,
                }
        else:
            merged_intake = validated

        timeline = build_timeline_from_facts(merged_intake.facts)
        if not merged_intake.candidate_issues:
            return {
                "outcome": "no_supported_issues",
                "intake_result": merged_intake,
                "turn_facts": turn_facts,
                "timeline": timeline,
                "llm_call_count": llm_calls,
                "node_timings_ms": timings,
            }
        return {
            "outcome": "has_issues",
            "intake_result": merged_intake,
            "turn_facts": turn_facts,
            "timeline": timeline,
            "llm_call_count": llm_calls,
            "node_timings_ms": timings,
        }

    def route_after_intake(
        state: CaseAnalysisState,
    ) -> Literal["fail_closed", "no_supported_issues", "detect_missing_facts"]:
        outcome = state.get("outcome")
        if outcome == "fail_closed":
            return "fail_closed"
        if outcome == "no_supported_issues":
            return "no_supported_issues"
        return "detect_missing_facts"

    async def fail_closed(state: CaseAnalysisState) -> dict[str, object]:
        started = time.perf_counter()
        return {
            "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
            "reason_code": str(state.get("reason_code") or "CASE_INTAKE_FAILED"),
            "message": str(state.get("message") or _SAFE_FAIL_MESSAGE),
            "node_timings_ms": _updated_timings(state, "fail_closed", started),
        }

    async def no_supported_issues(state: CaseAnalysisState) -> dict[str, object]:
        started = time.perf_counter()
        return {
            "status": CaseAnalysisStatus.NO_SUPPORTED_ISSUES.value,
            "reason_code": CaseAnalysisStatus.NO_SUPPORTED_ISSUES.value,
            "message": _NO_SUPPORTED_ISSUES_MESSAGE,
            "node_timings_ms": _updated_timings(state, "no_supported_issues", started),
        }

    async def detect_missing_facts_node(state: CaseAnalysisState) -> dict[str, object]:
        started = time.perf_counter()
        intake = state.get("intake_result")
        if intake is None:
            return {
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_UNEXPECTED_ERROR",
                "message": _SAFE_FAIL_MESSAGE,
                "node_timings_ms": _updated_timings(state, "detect_missing_facts", started),
            }
        report = detect_missing_facts(intake, active_registry)
        filtered_report = clarification_report_for_unresolved_issues(
            intake, report, active_registry
        )
        clarify_needed = needs_case_clarification(intake, report, active_registry)
        return {
            "missing_report": report,
            "public_missing_report": filtered_report,
            "outcome": "clarification" if clarify_needed else "refine",
            "node_timings_ms": _updated_timings(state, "detect_missing_facts", started),
        }

    def route_after_missing_facts(
        state: CaseAnalysisState,
    ) -> Literal["fail_closed", "build_clarification", "refine_issues"]:
        outcome = state.get("outcome")
        if outcome == "fail_closed":
            return "fail_closed"
        if outcome == "clarification":
            return "build_clarification"
        return "refine_issues"

    async def build_clarification_node(state: CaseAnalysisState) -> dict[str, object]:
        started = time.perf_counter()
        intake = state.get("intake_result")
        report = state.get("missing_report")
        if intake is None or report is None:
            return {
                "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
                "reason_code": "CASE_INTAKE_UNEXPECTED_ERROR",
                "message": _SAFE_FAIL_MESSAGE,
                "node_timings_ms": _updated_timings(state, "build_clarification", started),
            }
        filtered_report = clarification_report_for_unresolved_issues(
            intake, report, active_registry
        )
        prior_keys = frozenset(state.get("previously_asked_fact_keys", ()))
        plan = build_clarification_plan(
            filtered_report,
            registry=active_registry,
            previously_asked_fact_keys=prior_keys,
            max_questions_per_round=effective_max_questions,
        )
        refined = list(refine_issues(intake, report, active_registry))
        message = plan.formatted_message_vi or _SAFE_FAIL_MESSAGE
        timings = _updated_timings(state, "build_clarification", started)
        if contains_premature_conclusion(message):
            return {
                "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
                "reason_code": "PREMATURE_CONCLUSION_BLOCKED",
                "message": _SAFE_FAIL_MESSAGE,
                "node_timings_ms": timings,
            }
        return {
            "status": CaseAnalysisStatus.CLARIFICATION_REQUIRED.value,
            "reason_code": (
                plan.reason_code.value if plan.reason_code else "MISSING_CRITICAL_FACTS"
            ),
            "clarification_plan": plan,
            "refined_issues": refined,
            "message": message,
            "node_timings_ms": timings,
        }

    async def refine_issues_node(state: CaseAnalysisState) -> dict[str, object]:
        started = time.perf_counter()
        intake = state.get("intake_result")
        report = state.get("missing_report")
        timings = _updated_timings(state, "refine_issues", started)
        if intake is None or report is None:
            return {"refined_issues": [], "outcome": "fail_closed", "node_timings_ms": timings}
        refined = list(refine_issues(intake, report, active_registry))
        return {
            "refined_issues": refined,
            "outcome": "skeleton",
            "node_timings_ms": _updated_timings(state, "refine_issues", started),
        }

    async def evidence_request_skeleton_node(state: CaseAnalysisState) -> dict[str, object]:
        started = time.perf_counter()
        intake = state.get("intake_result")
        report = state.get("missing_report")
        refined = state.get("refined_issues", [])
        if intake is None or report is None:
            return {
                "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
                "reason_code": "CASE_INTAKE_UNEXPECTED_ERROR",
                "message": _SAFE_FAIL_MESSAGE,
                "outcome": "done",
                "node_timings_ms": _updated_timings(state, "evidence_request_skeleton", started),
            }
        filtered = clarification_report_for_unresolved_issues(intake, report, active_registry)
        for item in refined:
            if item.status is RefinedIssueStatus.ACTIVE:
                assert_no_critical_fact_leakage(filtered, item.issue_code)

        skeleton = build_evidence_request_skeleton(intake, report, refined, active_registry)
        evidence_plan = build_evidence_plan(
            intake,
            refined,
            registry=active_registry,
            policy=active_policy,
        )
        message = format_evidence_skeleton_message_vi(intake, refined, skeleton)
        timings = _updated_timings(state, "evidence_request_skeleton", started)
        if contains_premature_conclusion(message):
            return {
                "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
                "reason_code": "PREMATURE_CONCLUSION_BLOCKED",
                "message": _SAFE_FAIL_MESSAGE,
                "outcome": "done",
                "node_timings_ms": timings,
            }
        next_step = (
            "execute_evidence"
            if evidence_executor is not None and evidence_plan.items
            else ("apply_rules" if rule_runner is not None else "done")
        )
        return {
            "status": CaseAnalysisStatus.EVIDENCE_SKELETON_READY.value,
            "reason_code": skeleton.execution_deferred_reason,
            "evidence_skeleton": skeleton,
            "evidence_plan": evidence_plan,
            "outcome": next_step,
            "message": message,
            "node_timings_ms": timings,
        }

    def route_after_skeleton(
        state: CaseAnalysisState,
    ) -> Literal["execute_evidence_plan", "apply_case_rules", "__end__"]:
        outcome = state.get("outcome")
        if outcome == "execute_evidence":
            return "execute_evidence_plan"
        if outcome == "apply_rules":
            return "apply_case_rules"
        return "__end__"

    def route_after_evidence(
        state: CaseAnalysisState,
    ) -> Literal["apply_case_rules", "__end__"]:
        if state.get("status") == CaseAnalysisStatus.CLARIFICATION_REQUIRED.value:
            return "__end__"
        if rule_runner is not None and state.get("evidence_bundle") is not None:
            return "apply_case_rules"
        return "__end__"

    def _merge_telemetry(
        state: CaseAnalysisState,
        timings: dict[str, float],
        *,
        llm_call_delta: int = 0,
    ) -> tuple[CaseExecutionTelemetry, int]:
        total_llm_calls = int(state.get("llm_call_count", 0)) + max(0, llm_call_delta)
        existing_tel = state.get("telemetry")
        if existing_tel is not None:
            merged = existing_tel.model_copy(
                update={"node_timings_ms": timings, "llm_call_count": total_llm_calls}
            )
            return merged, total_llm_calls
        return (
            CaseExecutionTelemetry(node_timings_ms=timings, llm_call_count=total_llm_calls),
            total_llm_calls,
        )

    def route_after_rules(
        state: CaseAnalysisState,
    ) -> Literal["verify_case_claims", "__end__"]:
        if guardrail_runner is not None and state.get("rule_evaluation") is not None:
            return "verify_case_claims"
        return "__end__"

    async def apply_case_rules_node(state: CaseAnalysisState) -> dict[str, object]:
        assert rule_runner is not None
        started = time.perf_counter()
        intake = state.get("intake_result")
        report = state.get("missing_report")
        refined = state.get("refined_issues", [])
        bundle = state.get("evidence_bundle")

        if intake is None or report is None:
            timings = _updated_timings(state, "apply_case_rules", started)
            tel, _ = _merge_telemetry(state, timings)
            return {
                "reason_code": "RULE_APPLICATION_ERROR",
                "telemetry": tel,
                "node_timings_ms": timings,
            }
        try:
            eval_result = rule_runner.evaluate(intake, refined, report, bundle)
        except Exception as exc:
            logger.warning(
                "case_graph_rule_application_failed",
                reason_code="ERROR",
                exception_type=type(exc).__name__,
            )
            timings = _updated_timings(state, "apply_case_rules", started)
            tel, _ = _merge_telemetry(state, timings)
            return {
                "reason_code": "RULE_APPLICATION_ERROR",
                "telemetry": tel,
                "node_timings_ms": timings,
            }
        timings = _updated_timings(state, "apply_case_rules", started)
        tel, _ = _merge_telemetry(state, timings)
        return {
            "legal_applications": list(eval_result.applications),
            "rule_evaluation": eval_result,
            "telemetry": tel,
            "reason_code": "RULES_APPLIED_PENDING_GUARDRAIL_V2",
            "node_timings_ms": timings,
        }

    async def verify_case_claims_node(state: CaseAnalysisState) -> dict[str, object]:
        assert guardrail_runner is not None
        started = time.perf_counter()
        intake = state.get("intake_result")
        refined = state.get("refined_issues", [])
        bundle = state.get("evidence_bundle")
        rule_eval = state.get("rule_evaluation")

        if intake is None or rule_eval is None:
            timings = _updated_timings(state, "verify_case_claims", started)
            tel, total_llm = _merge_telemetry(state, timings)
            return {
                "decision_options": [],
                "typed_claims": [],
                "guardrail_v2_result": None,
                "reason_code": "GUARDRAIL_V2_ERROR",
                "message": _SAFE_FAIL_MESSAGE,
                "llm_call_count": total_llm,
                "telemetry": tel,
                "node_timings_ms": timings,
            }
        try:
            normalized_question = state.get("normalized_question")
            request_id = str(state.get("request_id", "")).strip()
            current_ref = f"user_message:{request_id}" if request_id else None
            refs_map = dict(state.get("source_texts_by_ref") or {})
            if current_ref is not None and isinstance(normalized_question, str):
                refs_map[current_ref] = normalized_question
            verify_sig = inspect.signature(guardrail_runner.verify)
            has_varkw = any(
                param.kind is inspect.Parameter.VAR_KEYWORD
                for param in verify_sig.parameters.values()
            )
            if has_varkw or "source_texts_by_ref" in verify_sig.parameters:
                extra_kwargs: dict[str, Any] = {}
                if "documents" in verify_sig.parameters or has_varkw:
                    extra_kwargs["documents"] = tuple(state.get("documents") or ())
                outcome = cast(Any, guardrail_runner).verify(
                    intake,
                    refined,
                    bundle,
                    rule_eval,
                    source_text=normalized_question,
                    source_texts_by_ref=refs_map,
                    current_source_ref=current_ref,
                    **extra_kwargs,
                )
            else:
                outcome = guardrail_runner.verify(
                    intake,
                    refined,
                    bundle,
                    rule_eval,
                    source_text=normalized_question,
                )
        except Exception as exc:
            logger.warning(
                "case_graph_guardrail_v2_failed",
                reason_code="ERROR",
                exception_type=type(exc).__name__,
            )
            timings = _updated_timings(state, "verify_case_claims", started)
            tel, total_llm = _merge_telemetry(state, timings)
            return {
                "decision_options": [],
                "typed_claims": [],
                "guardrail_v2_result": None,
                "reason_code": "GUARDRAIL_V2_ERROR",
                "message": _SAFE_FAIL_MESSAGE,
                "llm_call_count": total_llm,
                "telemetry": tel,
                "node_timings_ms": timings,
            }

        timings = _updated_timings(state, "verify_case_claims", started)
        tel, total_llm = _merge_telemetry(
            state, timings, llm_call_delta=outcome.draft.llm_call_count
        )
        verification = outcome.verification
        if verification.failed_closed or verification.unsupported_application_claim_released > 0:
            reason = "GUARDRAIL_V2_BLOCKED"
        elif verification.status is VerificationStatus.SUPPORTED:
            reason = "GUARDRAIL_V2_VERIFIED"
        elif verification.status is VerificationStatus.PARTIALLY_SUPPORTED:
            reason = "GUARDRAIL_V2_PARTIAL"
        else:
            reason = "GUARDRAIL_V2_BLOCKED"
        released_option_ids = {
            c.option_id for c in verification.released_claims if c.option_id is not None
        }
        released_options = (
            []
            if verification.failed_closed or verification.unsupported_application_claim_released > 0
            else [opt for opt in outcome.decision_options if opt.option_id in released_option_ids]
        )
        return {
            "decision_options": released_options,
            "typed_claims": list(verification.released_claims),
            "guardrail_v2_result": verification,
            "reason_code": reason,
            "message": verification.safe_narrative_vi,
            "llm_call_count": total_llm,
            "telemetry": tel,
            "node_timings_ms": timings,
        }

    async def execute_evidence_plan_node(state: CaseAnalysisState) -> dict[str, object]:
        assert evidence_executor is not None
        started = time.perf_counter()
        request_id = str(state.get("request_id", "")).strip()
        plan = state.get("evidence_plan")
        if not request_id or plan is None:
            return {
                "reason_code": "EVIDENCE_EXECUTION_INVALID_STATE",
                "node_timings_ms": _updated_timings(state, "execute_evidence_plan", started),
            }
        remaining = _remaining_timeout(state, effective_timeout)
        if remaining is not None and remaining <= 0.0:
            logger.warning("case_graph_evidence_execution_failed", reason_code="TIMEOUT")
            return {
                "reason_code": "EVIDENCE_EXECUTION_TIMEOUT",
                "node_timings_ms": _updated_timings(state, "execute_evidence_plan", started),
            }
        try:
            coro = evidence_executor.execute(plan, request_id=request_id)
            bundle = (
                await asyncio.wait_for(coro, timeout=remaining)
                if remaining is not None
                else await coro
            )
        except TimeoutError:
            logger.warning("case_graph_evidence_execution_failed", reason_code="TIMEOUT")
            return {
                "reason_code": "EVIDENCE_EXECUTION_TIMEOUT",
                "node_timings_ms": _updated_timings(state, "execute_evidence_plan", started),
            }
        except Exception as exc:
            logger.warning(
                "case_graph_evidence_execution_failed",
                reason_code="ERROR",
                exception_type=type(exc).__name__,
            )
            return {
                "reason_code": "EVIDENCE_EXECUTION_ERROR",
                "node_timings_ms": _updated_timings(state, "execute_evidence_plan", started),
            }

        timings = _updated_timings(state, "execute_evidence_plan", started)
        merged_telemetry = bundle.telemetry.model_copy(
            update={
                "node_timings_ms": timings,
                "llm_call_count": int(state.get("llm_call_count", 0)),
            }
        )
        merged_bundle = bundle.model_copy(update={"telemetry": merged_telemetry})
        ambiguous_items = [
            item for item in merged_bundle.items if item.error_code == "AMBIGUOUS_DOCUMENT"
        ]
        if ambiguous_items:
            raw_details = ambiguous_items[0].response.get("error", {}).get("details")
            candidate_summary = (
                str(raw_details.get("candidate_documents_summary")).strip()
                if isinstance(raw_details, dict) and raw_details.get("candidate_documents_summary")
                else ""
            )
            clarification_msg = (
                f"Có nhiều văn bản pháp luật cùng phù hợp với điều khoản được tra cứu "
                f"({candidate_summary}). Vui lòng nêu rõ tên/số hiệu văn bản hoặc mốc thời gian "
                f"áp dụng để tiếp tục."
                if candidate_summary
                else "Có nhiều văn bản pháp luật cùng phù hợp với điều khoản được tra cứu. "
                "Vui lòng nêu rõ tên/số hiệu văn bản áp dụng để tiếp tục."
            )
            return {
                "evidence_bundle": merged_bundle,
                "telemetry": merged_telemetry,
                "status": CaseAnalysisStatus.CLARIFICATION_REQUIRED.value,
                "reason_code": "AMBIGUOUS_DOCUMENT",
                "message": clarification_msg,
                "node_timings_ms": timings,
            }
        reason = (
            "EVIDENCE_COLLECTED_PENDING_RULES_V1_2"
            if merged_bundle.all_required_succeeded
            else "EVIDENCE_EXECUTION_INCOMPLETE"
        )
        return {
            "evidence_bundle": merged_bundle,
            "telemetry": merged_telemetry,
            "reason_code": reason,
            "node_timings_ms": timings,
        }

    graph = StateGraph(CaseAnalysisState)
    graph.add_node("normalize_input", normalize_input)
    graph.add_node("not_ready", not_ready)
    graph.add_node("case_intake", case_intake)
    graph.add_node("fail_closed", fail_closed)
    graph.add_node("no_supported_issues", no_supported_issues)
    graph.add_node("detect_missing_facts", detect_missing_facts_node)
    graph.add_node("build_clarification", build_clarification_node)
    graph.add_node("refine_issues", refine_issues_node)
    graph.add_node("evidence_request_skeleton", evidence_request_skeleton_node)
    graph.add_node("execute_evidence_plan", execute_evidence_plan_node)
    graph.add_node("apply_case_rules", apply_case_rules_node)
    graph.add_node("verify_case_claims", verify_case_claims_node)

    graph.add_edge(START, "normalize_input")
    graph.add_conditional_edges(
        "normalize_input",
        route_after_normalize,
        {
            "not_ready": "not_ready",
            "fail_closed": "fail_closed",
            "case_intake": "case_intake",
        },
    )
    graph.add_edge("not_ready", END)
    graph.add_conditional_edges(
        "case_intake",
        route_after_intake,
        {
            "fail_closed": "fail_closed",
            "no_supported_issues": "no_supported_issues",
            "detect_missing_facts": "detect_missing_facts",
        },
    )
    graph.add_edge("fail_closed", END)
    graph.add_edge("no_supported_issues", END)
    graph.add_conditional_edges(
        "detect_missing_facts",
        route_after_missing_facts,
        {
            "fail_closed": "fail_closed",
            "build_clarification": "build_clarification",
            "refine_issues": "refine_issues",
        },
    )
    graph.add_edge("build_clarification", END)
    graph.add_edge("refine_issues", "evidence_request_skeleton")
    graph.add_conditional_edges(
        "evidence_request_skeleton",
        route_after_skeleton,
        {
            "execute_evidence_plan": "execute_evidence_plan",
            "apply_case_rules": "apply_case_rules",
            "__end__": END,
        },
    )
    graph.add_conditional_edges(
        "execute_evidence_plan",
        route_after_evidence,
        {
            "apply_case_rules": "apply_case_rules",
            "__end__": END,
        },
    )
    graph.add_conditional_edges(
        "apply_case_rules",
        route_after_rules,
        {
            "verify_case_claims": "verify_case_claims",
            "__end__": END,
        },
    )
    graph.add_edge("verify_case_claims", END)
    return graph


class CaseGraph:
    """Finite orchestration over bounded Week 2–7 intake, plan, rule, and guardrail stages."""

    def __init__(
        self,
        extractor: CaseIntakeExtractor | None = None,
        registry: IssueRegistry | None = None,
        *,
        policy: CaseAnalysisPolicy | None = None,
        evidence_executor: CaseEvidenceRunner | None = None,
        rule_runner: CaseRuleRunner | None = None,
        guardrail_runner: CaseGuardrailRunner | None = None,
        workflow_timeout_seconds: float | None = None,
        max_input_length: int | None = None,
        max_questions_per_round: int | None = None,
    ) -> None:
        self.extractor = extractor
        self.registry = default_issue_registry() if registry is None else registry
        self.policy = CaseAnalysisPolicy() if policy is None else policy
        self.evidence_executor = evidence_executor
        self.rule_runner = rule_runner
        self.guardrail_runner = guardrail_runner
        self.graph = build_case_graph(
            extractor=extractor,
            registry=self.registry,
            policy=self.policy,
            evidence_executor=evidence_executor,
            rule_runner=rule_runner,
            guardrail_runner=guardrail_runner,
            workflow_timeout_seconds=workflow_timeout_seconds,
            max_input_length=max_input_length,
            max_questions_per_round=max_questions_per_round,
        ).compile()

    async def run(
        self,
        question: str,
        *,
        previously_asked_fact_keys: frozenset[str] = frozenset(),
        prior_facts: Sequence[CaseFact] = (),
        prior_candidate_issues: Sequence[CandidateIssue] = (),
        source_texts_by_ref: Mapping[str, str] | None = None,
        documents: Sequence[Any] = (),
    ) -> CaseAnalysisResult:
        """Execute the finite case-analysis DAG once for one user message."""
        request_id = str(uuid.uuid4())
        completed = await self.graph.ainvoke(
            {
                "request_id": request_id,
                "question": question,
                "previously_asked_fact_keys": sorted(previously_asked_fact_keys),
                "prior_facts": list(prior_facts),
                "prior_candidate_issues": list(prior_candidate_issues),
                "source_texts_by_ref": dict(source_texts_by_ref) if source_texts_by_ref else {},
                "documents": list(documents),
                "status": "",
                "reason_code": "",
                "message": "",
                "workflow_started": time.perf_counter(),
                "node_timings_ms": {},
                "llm_call_count": 0,
            }
        )
        intake: CaseIntakeResult | None = completed.get("intake_result")
        report: MissingFactReport | None = completed.get("public_missing_report") or completed.get(
            "missing_report"
        )
        telemetry: CaseExecutionTelemetry | None = completed.get("telemetry")
        if telemetry is None:
            telemetry = CaseExecutionTelemetry(
                node_timings_ms=dict(completed.get("node_timings_ms") or {}),
                llm_call_count=int(completed.get("llm_call_count", 0)),
            )
        return CaseAnalysisResult(
            request_id=request_id,
            status=CaseAnalysisStatus(completed["status"]),
            reason_code=str(completed.get("reason_code") or completed["status"]),
            message=str(completed["message"]),
            facts=tuple(intake.facts) if intake is not None else (),
            turn_facts=tuple(completed.get("turn_facts", ())),
            candidate_issues=tuple(intake.candidate_issues) if intake is not None else (),
            missing_facts=report.missing_facts if report is not None else (),
            refined_issues=tuple(completed.get("refined_issues", ())),
            clarification_plan=completed.get("clarification_plan"),
            evidence_skeleton=completed.get("evidence_skeleton"),
            evidence_plan=completed.get("evidence_plan"),
            evidence_bundle=completed.get("evidence_bundle"),
            legal_applications=tuple(completed.get("legal_applications", ())),
            rule_evaluation=completed.get("rule_evaluation"),
            decision_options=tuple(completed.get("decision_options", ())),
            typed_claims=tuple(completed.get("typed_claims", ())),
            guardrail_v2_result=completed.get("guardrail_v2_result"),
            timeline=completed.get("timeline"),
            telemetry=telemetry,
        )

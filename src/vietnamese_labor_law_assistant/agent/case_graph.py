"""Finite, fail-closed Week-4 case-analysis LangGraph orchestration boundary."""

from __future__ import annotations

import asyncio
import uuid
from enum import StrEnum
from typing import Literal, TypedDict

import structlog
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from vietnamese_labor_law_assistant.decision_support.clarification import (
    ClarificationPlan,
    build_clarification_plan,
    contains_premature_conclusion,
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
from vietnamese_labor_law_assistant.decision_support.protocols import CaseIntakeExtractor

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


class CaseAnalysisStatus(StrEnum):
    """Finite terminal outcomes for Week-4 case-analysis orchestration."""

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
    candidate_issues: tuple[CandidateIssue, ...] = ()
    missing_facts: tuple[MissingFactItem, ...] = ()
    refined_issues: tuple[RefinedIssue, ...] = ()
    clarification_plan: ClarificationPlan | None = None
    evidence_skeleton: EvidenceRequestSkeleton | None = None

    @model_validator(mode="after")
    def populate_default_reason_code(self) -> CaseAnalysisResult:
        """Default blank reason_code to the typed CaseAnalysisStatus value."""
        if not self.reason_code.strip():
            self.reason_code = self.status.value
        return self


class CaseAnalysisState(TypedDict, total=False):
    """Finite acyclic state carried across the Week-4 LangGraph pipeline."""

    request_id: str
    question: str
    normalized_question: str
    previously_asked_fact_keys: list[str]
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


def build_case_graph(
    extractor: CaseIntakeExtractor | None = None,
    registry: IssueRegistry | None = None,
    *,
    workflow_timeout_seconds: float | None = None,
    max_input_length: int = 4000,
    max_questions_per_round: int = 3,
) -> StateGraph[CaseAnalysisState]:
    """Build the finite acyclic Week-4 case-analysis LangGraph workflow."""
    active_registry = default_issue_registry() if registry is None else registry
    logger = structlog.get_logger(__name__)

    async def normalize_input(state: CaseAnalysisState) -> dict[str, object]:
        normalized = " ".join(str(state.get("question", "")).split())[:max_input_length]
        if extractor is None:
            return {"normalized_question": normalized, "outcome": "not_ready"}
        if not normalized:
            return {
                "normalized_question": "",
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_INVALID_INPUT",
                "message": _SAFE_FAIL_MESSAGE,
            }
        return {"normalized_question": normalized, "outcome": "ok"}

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
        del state
        return {
            "status": CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY.value,
            "reason_code": CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY.value,
            "message": _NOT_READY_MESSAGE,
        }

    async def case_intake(state: CaseAnalysisState) -> dict[str, object]:
        assert extractor is not None
        request_id = str(state.get("request_id", "")).strip()
        normalized_question = str(state.get("normalized_question", "")).strip()
        if not request_id or not normalized_question:
            return {
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_INVALID_INPUT",
                "message": _SAFE_FAIL_MESSAGE,
            }
        case_input = CaseIntakeInput(
            source_text=normalized_question,
            source_ref=f"user_message:{request_id}",
        )
        try:
            coro = extractor.extract(case_input)
            raw_result = (
                await asyncio.wait_for(coro, timeout=workflow_timeout_seconds)
                if workflow_timeout_seconds is not None
                else await coro
            )
            validated = validate_case_intake_result(case_input, raw_result)
        except CaseIntakeError as exc:
            logger.warning("case_graph_intake_failed", reason_code=exc.reason)
            return {
                "outcome": "fail_closed",
                "reason_code": exc.reason,
                "message": _SAFE_FAIL_MESSAGE,
            }
        except TimeoutError:
            logger.warning("case_graph_intake_failed", reason_code="CASE_INTAKE_TIMEOUT")
            return {
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_TIMEOUT",
                "message": _SAFE_FAIL_MESSAGE,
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
            }

        if not validated.candidate_issues:
            return {"outcome": "no_supported_issues", "intake_result": validated}
        return {"outcome": "has_issues", "intake_result": validated}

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
        return {
            "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
            "reason_code": str(state.get("reason_code") or "CASE_INTAKE_FAILED"),
            "message": str(state.get("message") or _SAFE_FAIL_MESSAGE),
        }

    async def no_supported_issues(state: CaseAnalysisState) -> dict[str, object]:
        del state
        return {
            "status": CaseAnalysisStatus.NO_SUPPORTED_ISSUES.value,
            "reason_code": CaseAnalysisStatus.NO_SUPPORTED_ISSUES.value,
            "message": _NO_SUPPORTED_ISSUES_MESSAGE,
        }

    async def detect_missing_facts_node(state: CaseAnalysisState) -> dict[str, object]:
        intake = state.get("intake_result")
        if intake is None:
            return {
                "outcome": "fail_closed",
                "reason_code": "CASE_INTAKE_UNEXPECTED_ERROR",
                "message": _SAFE_FAIL_MESSAGE,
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
        intake = state.get("intake_result")
        report = state.get("missing_report")
        if intake is None or report is None:
            return {
                "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
                "reason_code": "CASE_INTAKE_UNEXPECTED_ERROR",
                "message": _SAFE_FAIL_MESSAGE,
            }
        filtered_report = clarification_report_for_unresolved_issues(
            intake, report, active_registry
        )
        prior_keys = frozenset(state.get("previously_asked_fact_keys", ()))
        plan = build_clarification_plan(
            filtered_report,
            registry=active_registry,
            previously_asked_fact_keys=prior_keys,
            max_questions_per_round=max_questions_per_round,
        )
        refined = list(refine_issues(intake, report, active_registry))
        message = plan.formatted_message_vi or _SAFE_FAIL_MESSAGE
        if contains_premature_conclusion(message):
            return {
                "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
                "reason_code": "PREMATURE_CONCLUSION_BLOCKED",
                "message": _SAFE_FAIL_MESSAGE,
            }
        return {
            "status": CaseAnalysisStatus.CLARIFICATION_REQUIRED.value,
            "reason_code": (
                plan.reason_code.value if plan.reason_code else "MISSING_CRITICAL_FACTS"
            ),
            "clarification_plan": plan,
            "refined_issues": refined,
            "message": message,
        }

    async def refine_issues_node(state: CaseAnalysisState) -> dict[str, object]:
        intake = state.get("intake_result")
        report = state.get("missing_report")
        if intake is None or report is None:
            return {"refined_issues": [], "outcome": "fail_closed"}
        refined = list(refine_issues(intake, report, active_registry))
        return {"refined_issues": refined, "outcome": "skeleton"}

    async def evidence_request_skeleton_node(state: CaseAnalysisState) -> dict[str, object]:
        intake = state.get("intake_result")
        report = state.get("missing_report")
        refined = state.get("refined_issues", [])
        if intake is None or report is None:
            return {
                "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
                "reason_code": "CASE_INTAKE_UNEXPECTED_ERROR",
                "message": _SAFE_FAIL_MESSAGE,
            }
        filtered = clarification_report_for_unresolved_issues(intake, report, active_registry)
        for item in refined:
            if item.status is RefinedIssueStatus.ACTIVE:
                assert_no_critical_fact_leakage(filtered, item.issue_code)

        skeleton = build_evidence_request_skeleton(intake, report, refined, active_registry)
        message = format_evidence_skeleton_message_vi(intake, refined, skeleton)
        if contains_premature_conclusion(message):
            return {
                "status": CaseAnalysisStatus.CASE_INTAKE_FAILED.value,
                "reason_code": "PREMATURE_CONCLUSION_BLOCKED",
                "message": _SAFE_FAIL_MESSAGE,
            }
        return {
            "status": CaseAnalysisStatus.EVIDENCE_SKELETON_READY.value,
            "reason_code": skeleton.execution_deferred_reason,
            "evidence_skeleton": skeleton,
            "message": message,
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
    graph.add_edge("evidence_request_skeleton", END)
    return graph


class CaseGraph:
    """Finite orchestration over bounded Week 2–4 case-intake and refinement stages."""

    def __init__(
        self,
        extractor: CaseIntakeExtractor | None = None,
        registry: IssueRegistry | None = None,
        *,
        workflow_timeout_seconds: float | None = None,
        max_input_length: int = 4000,
        max_questions_per_round: int = 3,
    ) -> None:
        self.extractor = extractor
        self.registry = default_issue_registry() if registry is None else registry
        self.graph = build_case_graph(
            extractor=extractor,
            registry=self.registry,
            workflow_timeout_seconds=workflow_timeout_seconds,
            max_input_length=max_input_length,
            max_questions_per_round=max_questions_per_round,
        ).compile()

    async def run(
        self,
        question: str,
        *,
        previously_asked_fact_keys: frozenset[str] = frozenset(),
    ) -> CaseAnalysisResult:
        """Execute the finite case-analysis DAG once for one user message."""
        request_id = str(uuid.uuid4())
        completed = await self.graph.ainvoke(
            {
                "request_id": request_id,
                "question": question,
                "previously_asked_fact_keys": sorted(previously_asked_fact_keys),
                "status": "",
                "reason_code": "",
                "message": "",
            }
        )
        intake: CaseIntakeResult | None = completed.get("intake_result")
        report: MissingFactReport | None = completed.get("public_missing_report") or completed.get(
            "missing_report"
        )
        return CaseAnalysisResult(
            request_id=request_id,
            status=CaseAnalysisStatus(completed["status"]),
            reason_code=str(completed.get("reason_code") or completed["status"]),
            message=str(completed["message"]),
            facts=tuple(intake.facts) if intake is not None else (),
            candidate_issues=tuple(intake.candidate_issues) if intake is not None else (),
            missing_facts=report.missing_facts if report is not None else (),
            refined_issues=tuple(completed.get("refined_issues", ())),
            clarification_plan=completed.get("clarification_plan"),
            evidence_skeleton=completed.get("evidence_skeleton"),
        )

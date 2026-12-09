"""Outer facade that preserves the existing direct-QA service boundary."""

from __future__ import annotations

import inspect
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol, cast

from pydantic import BaseModel, ConfigDict

from vietnamese_labor_law_assistant.decision_support.models import CandidateIssue, CaseFact
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.models import VerificationResult

from .case_graph import CaseAnalysisResult, CaseAnalysisStatus
from .enums import AgentIntent, ToolName, WorkflowStatus
from .errors import RequestModeRoutingError
from .mode_routing import RequestMode
from .models import AgentResult
from .service import DISCLAIMER, out_of_scope_answer

_INSUFFICIENT_EVIDENCE = "INSUFFICIENT_VERIFIED_EVIDENCE"


class RequestModeRouter(Protocol):
    async def route(self, question: str) -> RequestMode: ...


class DirectQaService(Protocol):
    async def run(self, question: str, *, include_trace: bool = False) -> AgentResult: ...


class CaseAnalysisRunner(Protocol):
    async def run(self, question: str) -> CaseAnalysisResult: ...


class AssistantResult(BaseModel):
    """Typed outer result while retaining the established ``AgentResult`` contract."""

    model_config = ConfigDict(extra="forbid")

    request_mode: RequestMode | None
    agent_result: AgentResult
    case_analysis: CaseAnalysisResult | None = None


async def _invoke_case_runner(
    runner: CaseAnalysisRunner,
    question: str,
    previously_asked_fact_keys: frozenset[str],
    prior_facts: Sequence[CaseFact] = (),
    prior_candidate_issues: Sequence[CandidateIssue] = (),
    source_texts_by_ref: Mapping[str, str] | None = None,
    documents: Sequence[Any] = (),
) -> CaseAnalysisResult:
    signature = inspect.signature(runner.run)
    has_varkw = any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in signature.parameters.values()
    )
    kwargs: dict[str, Any] = {}
    if previously_asked_fact_keys and (
        has_varkw or "previously_asked_fact_keys" in signature.parameters
    ):
        kwargs["previously_asked_fact_keys"] = previously_asked_fact_keys
    if prior_facts and (has_varkw or "prior_facts" in signature.parameters):
        kwargs["prior_facts"] = prior_facts
    if prior_candidate_issues and (has_varkw or "prior_candidate_issues" in signature.parameters):
        kwargs["prior_candidate_issues"] = prior_candidate_issues
    if source_texts_by_ref and (has_varkw or "source_texts_by_ref" in signature.parameters):
        kwargs["source_texts_by_ref"] = source_texts_by_ref
    if documents and (has_varkw or "documents" in signature.parameters):
        kwargs["documents"] = documents
    if kwargs:
        return await cast(Any, runner).run(question, **kwargs)
    return await runner.run(question)


class AssistantService:
    """Route once, then delegate to exactly one bounded execution path."""

    def __init__(
        self,
        mode_router: RequestModeRouter,
        direct_qa_service: DirectQaService,
        case_graph: CaseAnalysisRunner,
        out_of_scope_verifier: Callable[[], VerificationResult],
    ) -> None:
        self.mode_router = mode_router
        self.direct_qa_service = direct_qa_service
        self.case_graph = case_graph
        self.out_of_scope_verifier = out_of_scope_verifier

    async def run(
        self,
        question: str,
        *,
        include_trace: bool = False,
        previously_asked_fact_keys: frozenset[str] = frozenset(),
        prior_facts: Sequence[CaseFact] = (),
        prior_candidate_issues: Sequence[CandidateIssue] = (),
        source_texts_by_ref: Mapping[str, str] | None = None,
        documents: Sequence[Any] = (),
    ) -> AssistantResult:
        """Return a typed fail-closed result without reimplementing direct-QA behavior."""

        started = time.perf_counter()
        try:
            mode = await self.mode_router.route(question)
        except RequestModeRoutingError:
            return AssistantResult(
                request_mode=None,
                agent_result=self._routing_failure(question, started),
            )

        if mode is RequestMode.DIRECT_QA:
            result = await self.direct_qa_service.run(question, include_trace=include_trace)
            return AssistantResult(request_mode=mode, agent_result=result)
        if mode is RequestMode.CASE_ANALYSIS:
            case_result = await _invoke_case_runner(
                self.case_graph,
                question,
                previously_asked_fact_keys,
                prior_facts=prior_facts,
                prior_candidate_issues=prior_candidate_issues,
                source_texts_by_ref=source_texts_by_ref,
                documents=documents,
            )
            return AssistantResult(
                request_mode=mode,
                agent_result=self._map_case_result(question, case_result, started),
                case_analysis=case_result,
            )
        return AssistantResult(
            request_mode=RequestMode.OUT_OF_SCOPE,
            agent_result=self._out_of_scope(
                question,
                self.out_of_scope_verifier(),
                started,
            ),
        )

    @staticmethod
    def _map_case_result(
        question: str, case_result: CaseAnalysisResult, started: float
    ) -> AgentResult:
        latency_ms = (time.perf_counter() - started) * 1000
        workflow_verification = {"status": "PASS", "reason": case_result.status.value}
        normalized_question = question.strip()

        if case_result.status is CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY:
            return AgentResult(
                request_id=case_result.request_id,
                question=normalized_question,
                router_decision=CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY.value,
                status=WorkflowStatus.INSUFFICIENT_CONTEXT,
                answer=_INSUFFICIENT_EVIDENCE,
                disclaimer=DISCLAIMER,
                citations=[],
                errors=[],
                tool_trace=[],
                workflow_verification=workflow_verification,
                verification={
                    "status": "INSUFFICIENT_CONTEXT",
                    "reason": CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY.value,
                    "claims": [],
                    "warnings": [],
                },
                latency_ms=latency_ms,
            )

        if case_result.status is CaseAnalysisStatus.CASE_INTAKE_FAILED:
            reason = (case_result.reason_code or CaseAnalysisStatus.CASE_INTAKE_FAILED.value)[:80]
            return AgentResult(
                request_id=case_result.request_id,
                question=normalized_question,
                router_decision=reason,
                status=WorkflowStatus.INSUFFICIENT_CONTEXT,
                answer=_INSUFFICIENT_EVIDENCE,
                disclaimer=DISCLAIMER,
                citations=[],
                errors=[],
                tool_trace=[],
                workflow_verification=workflow_verification,
                verification={
                    "status": "INSUFFICIENT_CONTEXT",
                    "reason": reason,
                    "claims": [],
                    "warnings": [],
                },
                latency_ms=latency_ms,
            )

        if case_result.status is CaseAnalysisStatus.NO_SUPPORTED_ISSUES:
            return AgentResult(
                request_id=case_result.request_id,
                question=normalized_question,
                router_decision=CaseAnalysisStatus.NO_SUPPORTED_ISSUES.value,
                status=WorkflowStatus.INSUFFICIENT_CONTEXT,
                answer=case_result.message,
                disclaimer=DISCLAIMER,
                citations=[],
                errors=[],
                tool_trace=[],
                workflow_verification=workflow_verification,
                verification={
                    "status": "INSUFFICIENT_CONTEXT",
                    "reason": CaseAnalysisStatus.NO_SUPPORTED_ISSUES.value,
                    "claims": [],
                    "warnings": [],
                },
                latency_ms=latency_ms,
            )

        if case_result.status is CaseAnalysisStatus.CLARIFICATION_REQUIRED:
            reason = (case_result.reason_code or WorkflowStatus.CLARIFICATION_REQUIRED.value)[:80]
            return AgentResult(
                request_id=case_result.request_id,
                question=normalized_question,
                router_decision=reason,
                status=WorkflowStatus.CLARIFICATION_REQUIRED,
                answer=case_result.message,
                disclaimer=DISCLAIMER,
                citations=[],
                clarification_question=case_result.message,
                errors=[],
                tool_trace=[],
                workflow_verification=workflow_verification,
                verification={
                    "status": "CLARIFICATION_REQUIRED",
                    "reason": reason,
                    "claims": [],
                    "warnings": [],
                },
                latency_ms=latency_ms,
            )

        if case_result.reason_code in {
            "EVIDENCE_EXECUTION_ERROR",
            "EVIDENCE_EXECUTION_TIMEOUT",
            "EVIDENCE_EXECUTION_INVALID_STATE",
            "RULE_APPLICATION_ERROR",
            "GUARDRAIL_V2_ERROR",
        }:
            return AgentResult(
                request_id=case_result.request_id,
                question=normalized_question,
                router_decision=case_result.reason_code[:80],
                status=WorkflowStatus.INSUFFICIENT_CONTEXT,
                answer=_INSUFFICIENT_EVIDENCE,
                disclaimer=DISCLAIMER,
                citations=[],
                errors=[],
                tool_trace=list(case_result.evidence_bundle.tool_trace)
                if case_result.evidence_bundle is not None
                else [],
                workflow_verification=workflow_verification,
                verification={
                    "status": "INSUFFICIENT_CONTEXT",
                    "reason": case_result.reason_code[:80],
                    "claims": [],
                    "warnings": [case_result.reason_code[:80]],
                },
                latency_ms=latency_ms,
            )

        if case_result.guardrail_v2_result is not None:
            gv2 = case_result.guardrail_v2_result
            bundle = case_result.evidence_bundle
            blocked_or_failed = (
                gv2.failed_closed
                or gv2.unsupported_application_claim_released > 0
                or gv2.status is VerificationStatus.UNSUPPORTED
            )
            citations: list[dict[str, str]] = []
            seen_chunks: set[str] = set()
            if not blocked_or_failed:
                for released in gv2.released_claims:
                    for ref in released.provenance_refs:
                        if ref.ref_type == "canonical_law" and ref.chunk_id not in seen_chunks:
                            seen_chunks.add(ref.chunk_id)
                            citations.append({"chunk_id": ref.chunk_id})
            planned_tools = (
                [ToolName(item.tool_name.value) for item in bundle.plan.items]
                if bundle is not None
                else []
            )
            tool_trace = list(bundle.tool_trace) if bundle is not None else []
            claim_entries = [
                {
                    "claim_id": c.claim_id,
                    "kind": c.kind.value,
                    "status": c.status.value,
                    "reason_codes": [rc.value for rc in c.reason_codes],
                    "valid_ref_count": c.valid_ref_count,
                    "total_ref_count": c.total_ref_count,
                    "score": c.score,
                }
                for c in gv2.claims
            ]
            reason = (case_result.reason_code or gv2.status.value)[:80]
            return AgentResult(
                request_id=case_result.request_id,
                question=normalized_question,
                router_decision=reason,
                planned_tools=planned_tools,
                status=(
                    WorkflowStatus.INSUFFICIENT_CONTEXT
                    if blocked_or_failed
                    else WorkflowStatus.WORKFLOW_VALID
                ),
                answer=_INSUFFICIENT_EVIDENCE if blocked_or_failed else case_result.message,
                disclaimer=DISCLAIMER,
                citations=citations,
                errors=[],
                tool_trace=tool_trace,
                workflow_verification=workflow_verification,
                verification={
                    "status": gv2.status.value,
                    "reason": reason,
                    "claims": claim_entries,
                    "warnings": list(gv2.warnings),
                    "provenance_integrity_rate": gv2.provenance_integrity_rate,
                    "unsupported_application_claim_released": (
                        gv2.unsupported_application_claim_released
                    ),
                    "failed_closed": gv2.failed_closed,
                },
                latency_ms=latency_ms,
            )

        return AgentResult(
            request_id=case_result.request_id,
            question=normalized_question,
            router_decision=CaseAnalysisStatus.EVIDENCE_SKELETON_READY.value,
            status=WorkflowStatus.WORKFLOW_VALID,
            answer=case_result.message,
            disclaimer=DISCLAIMER,
            citations=[],
            errors=[],
            tool_trace=[],
            workflow_verification=workflow_verification,
            verification={
                "status": "INSUFFICIENT_CONTEXT",
                "reason": case_result.reason_code or "EVIDENCE_RETRIEVAL_PENDING_V1_2",
                "claims": [],
                "warnings": ["CASE_ANALYSIS_NO_LEGAL_CONCLUSION_V1_1"],
            },
            latency_ms=latency_ms,
        )

    @staticmethod
    def _out_of_scope(
        question: str, verification: VerificationResult, started: float
    ) -> AgentResult:
        return AgentResult(
            request_id=str(uuid.uuid4()),
            question=question.strip(),
            intent=AgentIntent.OUT_OF_SCOPE,
            router_decision="OUT_OF_SCOPE",
            status=WorkflowStatus.OUT_OF_SCOPE,
            answer=out_of_scope_answer(),
            disclaimer=DISCLAIMER,
            citations=[],
            errors=[],
            tool_trace=[],
            workflow_verification={"status": "PASS", "reason": "OUT_OF_SCOPE"},
            verification=verification.model_dump(mode="json"),
            latency_ms=(time.perf_counter() - started) * 1000,
        )

    @staticmethod
    def _routing_failure(question: str, started: float) -> AgentResult:
        return AgentResult(
            request_id=str(uuid.uuid4()),
            question=question.strip(),
            router_decision=RequestModeRoutingError.code,
            status=WorkflowStatus.ROUTING_ERROR,
            answer="Không thể phân loại yêu cầu một cách an toàn.",
            disclaimer=DISCLAIMER,
            citations=[],
            errors=[
                {
                    "code": RequestModeRoutingError.code,
                    "message": "Request-mode routing failed.",
                    "retryable": False,
                }
            ],
            tool_trace=[],
            workflow_verification={
                "status": "FAIL",
                "reason": RequestModeRoutingError.code,
            },
            verification={
                "status": "INSUFFICIENT_CONTEXT",
                "reason": RequestModeRoutingError.code,
                "claims": [],
                "warnings": [],
            },
            latency_ms=(time.perf_counter() - started) * 1000,
        )

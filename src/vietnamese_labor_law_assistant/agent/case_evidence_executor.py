"""Bounded, batch-aware MCP evidence executor and telemetry collector for Week 5."""

from __future__ import annotations

import asyncio
import copy
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, Protocol, runtime_checkable

import structlog
from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.decision_support.application import (
    CalculatorOutputRecord,
    CaseRuleEvaluationResult,
    parse_calculator_outputs,
)
from vietnamese_labor_law_assistant.decision_support.evidence_plan import (
    EvidenceItemKind,
    EvidencePlan,
    EvidencePlanItem,
    validate_evidence_plan,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode, RefinedIssue
from vietnamese_labor_law_assistant.decision_support.missing_facts import MissingFactReport
from vietnamese_labor_law_assistant.decision_support.models import CaseIntakeResult
from vietnamese_labor_law_assistant.decision_support.policies import (
    RETRIEVAL_TOOL_NAMES,
    CaseAnalysisPolicy,
    EvidenceToolName,
)
from vietnamese_labor_law_assistant.decision_support.provenance import ProvisionVersionSnapshot
from vietnamese_labor_law_assistant.decision_support.service import DecisionSupportRuleService

from .enums import ToolName
from .mcp_gateways import PlannedGatewayCall
from .models import ToolTrace


class BatchableToolGateway(Protocol):
    """Port compatible with both legacy ToolGateway fakes and Week-5 execute_batch gateways."""

    async def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


@runtime_checkable
class _BatchCapableGateway(Protocol):
    async def execute_batch(
        self,
        calls: Sequence[PlannedGatewayCall],
        *,
        per_call_timeout_seconds: float | None = None,
    ) -> list[dict[str, Any]]: ...


class _StrictExecutorModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ExecutedEvidenceItem(_StrictExecutorModel):
    """Sanitized result record for one executed item in a deterministic EvidencePlan."""

    item_id: str
    issue_code: IssueCode
    benefiting_issue_codes: tuple[IssueCode, ...] = ()
    tool_name: EvidenceToolName
    kind: EvidenceItemKind
    ok: bool
    error_code: str | None = None
    latency_ms: float = Field(ge=0)
    retrieved_chunk_ids: tuple[str, ...] = ()
    context_chars: int = Field(default=0, ge=0)
    truncated: bool = False
    response: dict[str, Any] = Field(default_factory=dict)


class CaseExecutionTelemetry(_StrictExecutorModel):
    """Sanitized execution telemetry (strictly excludes prompts, content, paths, and secrets)."""

    node_timings_ms: dict[str, float] = Field(default_factory=dict)
    tool_timings_ms: dict[str, float] = Field(default_factory=dict)
    tool_count: int = Field(default=0, ge=0)
    retrieval_call_count: int = Field(default=0, ge=0)
    calculator_call_count: int = Field(default=0, ge=0)
    retrieval_session_count: int = Field(default=0, ge=0)
    calculator_session_count: int = Field(default=0, ge=0)
    llm_call_count: int = Field(default=0, ge=0)
    context_chars_used: int = Field(default=0, ge=0)
    truncated_items: int = Field(default=0, ge=0)
    unauthorized_tool_request_count: int = Field(default=0, ge=0)


class CaseEvidenceBundle(_StrictExecutorModel):
    """Ordered, sanitized bundle returned by CaseEvidenceExecutor for downstream rules/v1.2."""

    request_id: str = Field(min_length=1)
    plan: EvidencePlan
    items: tuple[ExecutedEvidenceItem, ...] = ()
    calculator_responses: tuple[dict[str, Any], ...] = ()
    retrieval_responses: tuple[dict[str, Any], ...] = ()
    collected_chunk_ids: tuple[str, ...] = ()
    tool_trace: tuple[ToolTrace, ...] = ()
    telemetry: CaseExecutionTelemetry
    all_required_succeeded: bool = True
    failed_required_item_ids: tuple[str, ...] = ()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _error_code_from_response(response: Mapping[str, Any]) -> str | None:
    if response.get("ok") is True:
        return None
    error_obj = response.get("error")
    if isinstance(error_obj, Mapping):
        code = error_obj.get("code")
        if isinstance(code, str) and code.strip():
            return code.strip()
    return "MCP_CALL_FAILED"


def _apply_context_budget(
    response: Mapping[str, Any],
    remaining_chars: int,
) -> tuple[dict[str, Any], tuple[str, ...], int, bool]:
    copied = copy.deepcopy(dict(response))
    data = copied.get("data")
    if not isinstance(data, dict):
        return copied, (), 0, False

    chunk_ids: list[str] = []
    chunk_rows: list[dict[str, Any]] = []
    for key in ("results", "clauses"):
        candidate_list = data.get(key)
        if isinstance(candidate_list, list):
            for entry in candidate_list:
                if isinstance(entry, dict):
                    chunk_rows.append(entry)
    if isinstance(data.get("chunk_id"), str):
        chunk_rows.append(data)

    used_chars = 0
    truncated = False
    budget_left = max(0, remaining_chars)

    for row in chunk_rows:
        cid = row.get("chunk_id")
        if isinstance(cid, str) and cid:
            chunk_ids.append(cid)
        content = row.get("content")
        if not isinstance(content, str):
            continue
        if budget_left <= 0:
            row["content"] = ""
            if content:
                truncated = True
        elif len(content) > budget_left:
            row["content"] = content[:budget_left]
            used_chars += budget_left
            budget_left = 0
            truncated = True
        else:
            used_chars += len(content)
            budget_left -= len(content)

    return copied, tuple(dict.fromkeys(chunk_ids)), used_chars, truncated


def _safe_error_response(tool_name: str, code: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "data": None,
        "error": {
            "code": code,
            "message": message,
            "retryable": False,
            "details": {},
        },
        "meta": {
            "tool": tool_name,
            "schema_version": "1.0",
            "request_id": "",
        },
    }


async def _execute_gateway_group(
    gateway: BatchableToolGateway,
    items: Sequence[EvidencePlanItem],
    timeout_seconds: float,
) -> tuple[list[dict[str, Any]], int, float]:
    """Run one homogeneous server group using execute_batch when available."""
    if not items:
        return [], 0, 0.0

    started = time.perf_counter()
    if isinstance(gateway, _BatchCapableGateway):
        calls = [
            PlannedGatewayCall(
                tool_name=item.tool_name.value,
                arguments=dict(item.arguments),
                call_id=item.item_id,
            )
            for item in items
        ]
        try:
            responses = await gateway.execute_batch(calls, per_call_timeout_seconds=timeout_seconds)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if len(responses) == len(items):
                return list(responses), 1, elapsed_ms
            normalized: list[dict[str, Any]] = []
            for idx, item in enumerate(items):
                if idx < len(responses) and isinstance(responses[idx], dict):
                    normalized.append(responses[idx])
                else:
                    normalized.append(
                        _safe_error_response(
                            item.tool_name.value,
                            "MCP_BATCH_SIZE_MISMATCH",
                            "Gateway batch returned incomplete response list.",
                        )
                    )
            return normalized, 1, elapsed_ms
        except Exception:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            return (
                [
                    _safe_error_response(
                        item.tool_name.value,
                        "MCP_GATEWAY_BATCH_ERROR",
                        "Gateway batch invocation failed safely.",
                    )
                    for item in items
                ],
                1,
                elapsed_ms,
            )

    # Sequential fallback preserves compatibility with ToolGateway test doubles.
    responses = []
    for item in items:
        try:
            coro = gateway.execute(item.tool_name.value, dict(item.arguments))
            resp = await asyncio.wait_for(coro, timeout=timeout_seconds)
            if isinstance(resp, dict):
                responses.append(resp)
            else:
                responses.append(
                    _safe_error_response(
                        item.tool_name.value,
                        "MCP_INVALID_RESPONSE",
                        "Gateway returned non-mapping response.",
                    )
                )
        except TimeoutError:
            responses.append(
                _safe_error_response(
                    item.tool_name.value,
                    "MCP_CALL_TIMEOUT",
                    "MCP tool call exceeded timeout.",
                )
            )
        except Exception:
            responses.append(
                _safe_error_response(
                    item.tool_name.value,
                    "MCP_GATEWAY_ERROR",
                    "MCP tool call failed safely.",
                )
            )
    return responses, len(items), (time.perf_counter() - started) * 1000.0


class CaseEvidenceExecutor:
    """Execute validated Week-5 EvidencePlans calculator-first with MCP session reuse."""

    def __init__(
        self,
        retrieval_gateway: BatchableToolGateway,
        calculator_gateway: BatchableToolGateway,
        *,
        policy: CaseAnalysisPolicy | None = None,
    ) -> None:
        self.retrieval_gateway = retrieval_gateway
        self.calculator_gateway = calculator_gateway
        self.policy = CaseAnalysisPolicy() if policy is None else policy
        self.logger = structlog.get_logger(__name__)

    async def execute(
        self,
        plan: EvidencePlan,
        *,
        request_id: str,
    ) -> CaseEvidenceBundle:
        """Validate ``plan``, execute calculator then retrieval batches, and collect telemetry."""
        validation = validate_evidence_plan(plan, self.policy)
        if not validation.valid:
            failed_required = tuple(item.item_id for item in plan.items if item.required)
            telemetry = CaseExecutionTelemetry(
                unauthorized_tool_request_count=max(1, validation.unauthorized_tool_request_count),
            )
            self.logger.warning(
                "case_evidence_plan_rejected",
                request_id=request_id,
                error_count=len(validation.errors),
                unauthorized_tool_request_count=telemetry.unauthorized_tool_request_count,
            )
            return CaseEvidenceBundle(
                request_id=request_id,
                plan=plan,
                telemetry=telemetry,
                all_required_succeeded=False,
                failed_required_item_ids=failed_required,
            )

        calc_items = [item for item in plan.items if item.tool_name not in RETRIEVAL_TOOL_NAMES]
        retrieval_items = [item for item in plan.items if item.tool_name in RETRIEVAL_TOOL_NAMES]

        calc_started = _now_iso()
        calc_responses, calc_sessions, calc_batch_ms = await _execute_gateway_group(
            self.calculator_gateway, calc_items, self.policy.tool_timeout_seconds
        )
        calc_completed = _now_iso()

        ret_started = _now_iso()
        ret_responses, ret_sessions, ret_batch_ms = await _execute_gateway_group(
            self.retrieval_gateway, retrieval_items, self.policy.tool_timeout_seconds
        )
        ret_completed = _now_iso()

        executed_items: list[ExecutedEvidenceItem] = []
        calc_payloads: list[dict[str, Any]] = []
        ret_payloads: list[dict[str, Any]] = []
        collected_chunks: list[str] = []
        traces: list[ToolTrace] = []
        failed_required_ids: list[str] = []
        tool_timings_ms: dict[str, float] = {}
        context_chars_used = 0
        truncated_count = 0

        if calc_items:
            per_calc_ms = round(calc_batch_ms / len(calc_items), 3)
        else:
            per_calc_ms = 0.0
        if retrieval_items:
            per_ret_ms = round(ret_batch_ms / len(retrieval_items), 3)
        else:
            per_ret_ms = 0.0

        sequence = 1
        for item, raw_resp in zip(calc_items, calc_responses, strict=True):
            copied = copy.deepcopy(raw_resp)
            ok = copied.get("ok") is True
            error_code = _error_code_from_response(copied)
            if not ok and item.required:
                failed_required_ids.append(item.item_id)
            tool_timings_ms[item.item_id] = per_calc_ms
            calc_payloads.append(copied)
            executed_items.append(
                ExecutedEvidenceItem(
                    item_id=item.item_id,
                    issue_code=item.issue_code,
                    benefiting_issue_codes=item.benefiting_issue_codes,
                    tool_name=item.tool_name,
                    kind=item.kind,
                    ok=ok,
                    error_code=error_code,
                    latency_ms=per_calc_ms,
                    response=copied,
                )
            )
            traces.append(
                ToolTrace(
                    request_id=request_id,
                    call_id=item.item_id,
                    sequence=sequence,
                    server="legal_calculator",
                    tool_name=ToolName(item.tool_name.value),
                    sanitized_arguments=self.policy.sanitize_tool_arguments(item.arguments),
                    started_at=calc_started,
                    completed_at=calc_completed,
                    latency_ms=per_calc_ms,
                    status="ok" if ok else "error",
                    error_code=error_code,
                    retry_count=0,
                )
            )
            sequence += 1

        remaining_context = self.policy.max_context_chars
        for item, raw_resp in zip(retrieval_items, ret_responses, strict=True):
            bounded_resp, chunk_ids, chars_used, was_truncated = _apply_context_budget(
                raw_resp, remaining_context
            )
            remaining_context = max(0, remaining_context - chars_used)
            context_chars_used += chars_used
            if was_truncated:
                truncated_count += 1
            ok = bounded_resp.get("ok") is True
            error_code = _error_code_from_response(bounded_resp)
            if not ok and item.required:
                failed_required_ids.append(item.item_id)
            collected_chunks.extend(chunk_ids)
            tool_timings_ms[item.item_id] = per_ret_ms
            ret_payloads.append(bounded_resp)
            executed_items.append(
                ExecutedEvidenceItem(
                    item_id=item.item_id,
                    issue_code=item.issue_code,
                    benefiting_issue_codes=item.benefiting_issue_codes,
                    tool_name=item.tool_name,
                    kind=item.kind,
                    ok=ok,
                    error_code=error_code,
                    latency_ms=per_ret_ms,
                    retrieved_chunk_ids=chunk_ids,
                    context_chars=chars_used,
                    truncated=was_truncated,
                    response=bounded_resp,
                )
            )
            traces.append(
                ToolTrace(
                    request_id=request_id,
                    call_id=item.item_id,
                    sequence=sequence,
                    server="legal_retrieval",
                    tool_name=ToolName(item.tool_name.value),
                    sanitized_arguments=self.policy.sanitize_tool_arguments(item.arguments),
                    started_at=ret_started,
                    completed_at=ret_completed,
                    latency_ms=per_ret_ms,
                    status="ok" if ok else "error",
                    error_code=error_code,
                    retry_count=0,
                )
            )
            sequence += 1

        telemetry = CaseExecutionTelemetry(
            tool_timings_ms=tool_timings_ms,
            tool_count=len(executed_items),
            retrieval_call_count=len(retrieval_items),
            calculator_call_count=len(calc_items),
            retrieval_session_count=ret_sessions,
            calculator_session_count=calc_sessions,
            llm_call_count=0,
            context_chars_used=context_chars_used,
            truncated_items=truncated_count,
            unauthorized_tool_request_count=0,
        )
        self.logger.info(
            "case_evidence_batch_executed",
            request_id=request_id,
            tool_count=telemetry.tool_count,
            retrieval_session_count=ret_sessions,
            calculator_session_count=calc_sessions,
            context_chars_used=context_chars_used,
            blocked_plan_suggestions=plan.unauthorized_requests_blocked,
            failed_required_count=len(failed_required_ids),
        )
        return CaseEvidenceBundle(
            request_id=request_id,
            plan=plan,
            items=tuple(executed_items),
            calculator_responses=tuple(calc_payloads),
            retrieval_responses=tuple(ret_payloads),
            collected_chunk_ids=tuple(dict.fromkeys(collected_chunks)),
            tool_trace=tuple(traces),
            telemetry=telemetry,
            all_required_succeeded=not failed_required_ids,
            failed_required_item_ids=tuple(failed_required_ids),
        )


class BundleCaseRuleRunner:
    """Thin adapter connecting CaseEvidenceBundle outputs to DecisionSupportRuleService."""

    def __init__(self, rule_service: DecisionSupportRuleService | None = None) -> None:
        self.rule_service = DecisionSupportRuleService() if rule_service is None else rule_service

    def evaluate(
        self,
        intake: CaseIntakeResult,
        refined_issues: Sequence[RefinedIssue],
        missing_report: MissingFactReport,
        evidence_bundle: CaseEvidenceBundle | None,
        *,
        as_of_date: date | None = None,
        provision_versions: Sequence[ProvisionVersionSnapshot] | None = None,
    ) -> CaseRuleEvaluationResult:
        """Translate executed evidence bundle into CalculatorOutputRecords and evaluate rules."""
        calc_outputs: tuple[CalculatorOutputRecord, ...] = ()
        retrieved: tuple[str, ...] = ()
        if evidence_bundle is not None:
            calc_items = [
                item for item in evidence_bundle.items if item.kind is EvidenceItemKind.CALCULATOR
            ]
            envelopes: list[dict[str, Any]] = []
            call_ids: list[str] = []
            for item in calc_items:
                env = copy.deepcopy(item.response)
                meta = env.get("meta")
                if not isinstance(meta, dict):
                    env["meta"] = {"tool": item.tool_name.value}
                elif not meta.get("tool"):
                    meta["tool"] = item.tool_name.value
                envelopes.append(env)
                call_ids.append(item.item_id)
            calc_outputs = parse_calculator_outputs(envelopes, call_ids=call_ids)
            retrieved = evidence_bundle.collected_chunk_ids
        return self.rule_service.evaluate_case(
            intake,
            refined_issues,
            missing_fact_report=missing_report,
            calculator_outputs=calc_outputs,
            retrieved_evidence=retrieved,
            as_of_date=as_of_date,
            provision_versions=provision_versions,
        )

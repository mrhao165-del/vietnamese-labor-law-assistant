"""Production adapters from finite orchestration graphs to project-owned MCP clients."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from vietnamese_labor_law_assistant.mcp_clients.legal_calculator import LegalCalculatorMcpClient
from vietnamese_labor_law_assistant.mcp_clients.legal_retrieval import LegalRetrievalMcpClient

from .enums import ToolName
from .errors import CalculatorToolError, RetrievalToolError

_RETRIEVAL_TOOLS = frozenset(
    {
        ToolName.SEARCH_LABOR_LAW,
        ToolName.GET_ARTICLE,
        ToolName.GET_CLAUSE,
        ToolName.GET_DOCUMENT_METADATA,
    }
)
_CALCULATOR_TOOLS = frozenset(
    {
        ToolName.CALCULATE_NOTICE_PERIOD,
        ToolName.CALCULATE_CONTRACT_DURATION,
    }
)


@dataclass(frozen=True)
class PlannedGatewayCall:
    """Single validated call descriptor submitted to a batch-capable MCP gateway."""

    tool_name: str
    arguments: dict[str, Any]
    call_id: str | None = None


def _article_number(arguments: dict[str, Any]) -> int:
    value = arguments.get("article_number", arguments.get("article_id"))
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RetrievalToolError("article number must be a positive integer")
    return value


def _clause_number(arguments: dict[str, Any]) -> int:
    value = arguments.get("clause_number")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RetrievalToolError("clause number must be a positive integer")
    return value


def _validate_retrieval_call(tool_name: str, arguments: dict[str, Any]) -> ToolName:
    try:
        tool = ToolName(tool_name)
    except ValueError as exc:
        raise RetrievalToolError("unknown retrieval tool") from exc
    if tool not in _RETRIEVAL_TOOLS:
        raise RetrievalToolError("tool is not a retrieval tool")
    if tool is ToolName.GET_ARTICLE:
        _article_number(arguments)
    elif tool is ToolName.GET_CLAUSE:
        _article_number(arguments)
        _clause_number(arguments)
    return tool


def _validate_calculator_call(tool_name: str, arguments: dict[str, Any]) -> ToolName:
    del arguments
    try:
        tool = ToolName(tool_name)
    except ValueError as exc:
        raise CalculatorToolError("unknown calculator tool") from exc
    if tool not in _CALCULATOR_TOOLS:
        raise CalculatorToolError("tool is not a calculator tool")
    return tool


def _batch_error_envelope(
    tool_name: str,
    code: str,
    message: str,
    *,
    retryable: bool,
) -> dict[str, Any]:
    return {
        "ok": False,
        "data": None,
        "error": {
            "code": code,
            "message": message,
            "retryable": retryable,
            "details": {},
        },
        "meta": {
            "tool": tool_name,
            "schema_version": "1.0",
            "request_id": "",
        },
    }


async def _run_batch_calls(
    session: Any,
    validated_calls: Sequence[tuple[ToolName, dict[str, Any]]],
    dispatcher: Callable[[Any, ToolName, dict[str, Any]], Awaitable[dict[str, Any]]],
    *,
    per_call_timeout_seconds: float | None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for index, (tool, arguments) in enumerate(validated_calls):
        try:
            coro = dispatcher(session, tool, arguments)
            envelope = (
                await asyncio.wait_for(coro, timeout=per_call_timeout_seconds)
                if per_call_timeout_seconds is not None
                else await coro
            )
            results.append(envelope)
        except TimeoutError:
            results.append(
                _batch_error_envelope(
                    tool.value,
                    "MCP_CALL_TIMEOUT",
                    "MCP tool call exceeded per-call timeout.",
                    retryable=True,
                )
            )
            for remaining_tool, _ in validated_calls[index + 1 :]:
                results.append(
                    _batch_error_envelope(
                        remaining_tool.value,
                        "MCP_BATCH_ABORTED_AFTER_TRANSPORT_ERROR",
                        "Remaining batch call aborted after timeout on shared MCP session.",
                        retryable=False,
                    )
                )
            break
        except Exception:
            results.append(
                _batch_error_envelope(
                    tool.value,
                    "MCP_TRANSPORT_ERROR",
                    "MCP tool invocation failed safely on shared stdio session.",
                    retryable=False,
                )
            )
            for remaining_tool, _ in validated_calls[index + 1 :]:
                results.append(
                    _batch_error_envelope(
                        remaining_tool.value,
                        "MCP_BATCH_ABORTED_AFTER_TRANSPORT_ERROR",
                        "Remaining batch call aborted after transport failure on shared session.",
                        retryable=False,
                    )
                )
            break
    return results


class RetrievalMcpGateway:
    """Call only the static retrieval MCP allowlist through its real stdio client."""

    def __init__(self, client: LegalRetrievalMcpClient) -> None:
        self.client = client

    async def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        tool = _validate_retrieval_call(tool_name, arguments)
        async with self.client.session() as session:
            return await self._dispatch(session, tool, arguments)

    async def execute_batch(
        self,
        calls: Sequence[PlannedGatewayCall],
        *,
        per_call_timeout_seconds: float | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a validated batch using a single shared MCP stdio session."""
        if not calls:
            return []
        validated = [
            (_validate_retrieval_call(call.tool_name, call.arguments), call.arguments)
            for call in calls
        ]
        batch_results: list[dict[str, Any]] | None = None
        try:
            async with self.client.session() as session:
                batch_results = await _run_batch_calls(
                    session,
                    validated,
                    self._dispatch,
                    per_call_timeout_seconds=per_call_timeout_seconds,
                )
            return batch_results
        except TimeoutError:
            if batch_results is not None:
                return batch_results
            return [
                _batch_error_envelope(
                    tool.value,
                    "MCP_SESSION_INIT_TIMEOUT",
                    "Retrieval MCP session initialization timed out.",
                    retryable=True,
                )
                for tool, _ in validated
            ]
        except Exception:
            if batch_results is not None:
                return batch_results
            return [
                _batch_error_envelope(
                    tool.value,
                    "MCP_SESSION_INIT_ERROR",
                    "Retrieval MCP session failed to initialize.",
                    retryable=False,
                )
                for tool, _ in validated
            ]

    async def _dispatch(
        self, session: Any, tool: ToolName, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if tool is ToolName.SEARCH_LABOR_LAW:
            response = await self.client.search_labor_law(session, **arguments)
        elif tool is ToolName.GET_ARTICLE:
            response = await self.client.get_article(session, _article_number(arguments))
        elif tool is ToolName.GET_CLAUSE:
            response = await self.client.get_clause(
                session,
                _article_number(arguments),
                _clause_number(arguments),
            )
        else:
            response = await self.client.get_document_metadata(session)
        return response.model_dump(mode="json")


class CalculatorMcpGateway:
    """Call only deterministic calculator MCP tools; never import calculator core rules."""

    def __init__(self, client: LegalCalculatorMcpClient) -> None:
        self.client = client

    async def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        tool = _validate_calculator_call(tool_name, arguments)
        async with self.client.session() as session:
            return await self._dispatch(session, tool, arguments)

    async def execute_batch(
        self,
        calls: Sequence[PlannedGatewayCall],
        *,
        per_call_timeout_seconds: float | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a validated calculator batch using a single shared MCP stdio session."""
        if not calls:
            return []
        validated = [
            (_validate_calculator_call(call.tool_name, call.arguments), call.arguments)
            for call in calls
        ]
        batch_results: list[dict[str, Any]] | None = None
        try:
            async with self.client.session() as session:
                batch_results = await _run_batch_calls(
                    session,
                    validated,
                    self._dispatch,
                    per_call_timeout_seconds=per_call_timeout_seconds,
                )
            return batch_results
        except TimeoutError:
            if batch_results is not None:
                return batch_results
            return [
                _batch_error_envelope(
                    tool.value,
                    "MCP_SESSION_INIT_TIMEOUT",
                    "Calculator MCP session initialization timed out.",
                    retryable=True,
                )
                for tool, _ in validated
            ]
        except Exception:
            if batch_results is not None:
                return batch_results
            return [
                _batch_error_envelope(
                    tool.value,
                    "MCP_SESSION_INIT_ERROR",
                    "Calculator MCP session failed to initialize.",
                    retryable=False,
                )
                for tool, _ in validated
            ]

    async def _dispatch(
        self, session: Any, tool: ToolName, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if tool is ToolName.CALCULATE_NOTICE_PERIOD:
            response = await self.client.calculate_notice_period(session, **arguments)
        elif tool is ToolName.CALCULATE_CONTRACT_DURATION:
            response = await self.client.calculate_contract_duration(session, **arguments)
        else:
            raise CalculatorToolError("tool is not a calculator tool")
        return response.model_dump(mode="json")

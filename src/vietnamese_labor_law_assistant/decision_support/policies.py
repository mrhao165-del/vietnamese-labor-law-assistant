"""Case-analysis allowlist, budget policy, and argument sanitization contracts."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

ToolScalar = str | int | float | bool | None

SENSITIVE_ARGUMENT_KEYS: frozenset[str] = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "secret",
        "token",
        "password",
        "credential",
    }
)


class EvidenceToolName(StrEnum):
    """Closed Week-5 allowlist mirroring the six existing project MCP tools."""

    SEARCH_LABOR_LAW = "search_labor_law"
    GET_ARTICLE = "get_article"
    GET_CLAUSE = "get_clause"
    GET_DOCUMENT_METADATA = "get_document_metadata"
    CALCULATE_NOTICE_PERIOD = "calculate_notice_period"
    CALCULATE_CONTRACT_DURATION = "calculate_contract_duration"


RETRIEVAL_TOOL_NAMES: frozenset[EvidenceToolName] = frozenset(
    {
        EvidenceToolName.SEARCH_LABOR_LAW,
        EvidenceToolName.GET_ARTICLE,
        EvidenceToolName.GET_CLAUSE,
        EvidenceToolName.GET_DOCUMENT_METADATA,
    }
)

CALCULATOR_TOOL_NAMES: frozenset[EvidenceToolName] = frozenset(
    {
        EvidenceToolName.CALCULATE_NOTICE_PERIOD,
        EvidenceToolName.CALCULATE_CONTRACT_DURATION,
    }
)


def _require_positive_int(value: int, field_name: str, *, maximum: int | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer")
    if maximum is not None and value > maximum:
        raise ValueError(f"{field_name} must not exceed {maximum}")


def _require_positive_float(value: float, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a positive finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{field_name} must be a positive finite number")


def _is_sensitive_key(key: str) -> bool:
    lowered = key.casefold()
    return any(token in lowered for token in SENSITIVE_ARGUMENT_KEYS)


@dataclass(frozen=True)
class CaseAnalysisPolicy:
    """Dedicated bounded execution policy for CASE_ANALYSIS without changing Direct-QA limits."""

    max_input_length: int = 4000
    max_issues_per_case: int = 4
    max_evidence_items: int = 8
    max_retrieval_calls: int = 4
    max_calculator_calls: int = 2
    max_total_tool_calls: int = 6
    max_context_chars: int = 24000
    max_clarification_questions: int = 3
    max_retrieval_top_k: int = 5
    tool_timeout_seconds: float = 30.0
    workflow_timeout_seconds: float = 120.0
    allow_query_expansion: bool = False

    def __post_init__(self) -> None:
        _require_positive_int(self.max_input_length, "max_input_length", maximum=16000)
        _require_positive_int(self.max_issues_per_case, "max_issues_per_case")
        _require_positive_int(self.max_evidence_items, "max_evidence_items")
        _require_positive_int(self.max_retrieval_calls, "max_retrieval_calls")
        _require_positive_int(self.max_calculator_calls, "max_calculator_calls")
        _require_positive_int(self.max_total_tool_calls, "max_total_tool_calls")
        _require_positive_int(self.max_context_chars, "max_context_chars")
        _require_positive_int(self.max_clarification_questions, "max_clarification_questions")
        _require_positive_int(self.max_retrieval_top_k, "max_retrieval_top_k", maximum=10)
        _require_positive_float(self.tool_timeout_seconds, "tool_timeout_seconds")
        _require_positive_float(self.workflow_timeout_seconds, "workflow_timeout_seconds")
        if not isinstance(self.allow_query_expansion, bool):
            raise ValueError("allow_query_expansion must be a boolean")

    @property
    def allowlisted_tools(self) -> frozenset[EvidenceToolName]:
        """Return the closed union of retrieval and calculator MCP tools."""
        return RETRIEVAL_TOOL_NAMES | CALCULATOR_TOOL_NAMES

    def is_allowed_tool(self, tool_name: str) -> bool:
        """Return whether ``tool_name`` is in the closed Case-Analysis MCP allowlist."""
        try:
            tool = EvidenceToolName(tool_name)
        except ValueError:
            return False
        return tool in self.allowlisted_tools

    def is_retrieval_tool(self, tool_name: str) -> bool:
        """Return whether ``tool_name`` dispatches to the Legal Retrieval MCP server."""
        try:
            return EvidenceToolName(tool_name) in RETRIEVAL_TOOL_NAMES
        except ValueError:
            return False

    def is_calculator_tool(self, tool_name: str) -> bool:
        """Return whether ``tool_name`` dispatches to the Legal Calculator MCP server."""
        try:
            return EvidenceToolName(tool_name) in CALCULATOR_TOOL_NAMES
        except ValueError:
            return False

    def sanitize_tool_arguments(self, arguments: Mapping[str, Any]) -> dict[str, ToolScalar]:
        """Redact sensitive keys and normalize scalar values for public ToolTrace entries."""
        safe: dict[str, ToolScalar] = {}
        for key, value in arguments.items():
            if _is_sensitive_key(key):
                safe[key] = "<redacted>"
            elif isinstance(value, bool) or value is None or isinstance(value, int):
                safe[key] = value
            elif isinstance(value, float):
                safe[key] = value if math.isfinite(value) else "<non-finite>"
            elif isinstance(value, str):
                safe[key] = value[:240]
            else:
                safe[key] = "<non-scalar>"
        return safe

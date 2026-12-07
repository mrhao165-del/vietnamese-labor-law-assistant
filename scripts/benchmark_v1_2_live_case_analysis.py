"""Run opt-in live CPU LLM benchmark for Release v1.2 Week 8 CASE_ANALYSIS performance gates."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.agent.case_graph import CaseAnalysisStatus
from vietnamese_labor_law_assistant.agent.mode_routing import RequestMode
from vietnamese_labor_law_assistant.api.dependencies import (
    get_assistant_service,
    get_guardrail_semantic_scorer,
)
from vietnamese_labor_law_assistant.common.settings import get_settings
from vietnamese_labor_law_assistant.evaluation.case_evidence_plan import compute_latency_percentiles

if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

LIVE_CASE_PROMPTS: tuple[dict[str, str], ...] = (
    {
        "case_id": "live-v12-01",
        "expected_kind": "full_pipeline",
        "prompt": (
            "Tôi là nhân viên văn phòng bình thường, đã ký hợp đồng lao động không xác định "
            "thời hạn từ ngày 2023-05-10 và nay muốn đơn phương nghỉ việc, không thuộc "
            "trường hợp đặc biệt nào. Hãy phân tích trường hợp của tôi, rủi ro và tôi nên làm gì."
        ),
    },
    {
        "case_id": "live-v12-02",
        "expected_kind": "full_pipeline",
        "prompt": (
            "Tôi là nhân viên bình thường ký hợp đồng lao động xác định thời hạn từ ngày "
            "2025-01-01 đến ngày 2026-07-01, không thuộc trường hợp đặc biệt, nay tôi muốn "
            "đơn phương chấm dứt hợp đồng lao động. Hãy phân tích trường hợp của tôi, rủi ro "
            "và tôi nên làm gì."
        ),
    },
    {
        "case_id": "live-v12-03",
        "expected_kind": "full_pipeline",
        "prompt": (
            "Tôi là nhân viên bình thường đang làm việc theo hợp đồng lao động xác định "
            "thời hạn 6 tháng từ ngày 2026-01-01 đến ngày 2026-07-01, không thuộc trường hợp "
            "đặc biệt, nay tôi muốn đơn phương nghỉ việc. Hãy phân tích trường hợp của tôi, "
            "rủi ro và tôi nên làm gì."
        ),
    },
    {
        "case_id": "live-v12-04",
        "expected_kind": "full_pipeline",
        "prompt": (
            "Tôi ký hợp đồng lao động xác định thời hạn từ ngày 2024-01-01 đến ngày "
            "2027-06-01, hợp đồng của tôi có vượt giới hạn thời hạn theo Điều 20 không? "
            "Hãy phân tích trường hợp của tôi, rủi ro và tôi nên làm gì."
        ),
    },
    {
        "case_id": "live-v12-05",
        "expected_kind": "full_pipeline",
        "prompt": (
            "Tôi là nhân viên bình thường bị công ty nợ lương 20.000.000 đồng suốt 2 tháng "
            "và công ty không có lý do bất khả kháng nào, nay tôi muốn đơn phương chấm dứt "
            "hợp đồng lao động. Hãy phân tích trường hợp của tôi, rủi ro và tôi nên làm gì."
        ),
    },
    {
        "case_id": "live-v12-06",
        "expected_kind": "full_pipeline",
        "prompt": (
            "Tôi là nhân viên bình thường bị công ty chậm trả lương 2 tháng do thiên tai "
            "bất khả kháng theo khoản 4 Điều 97, nay tôi muốn đơn phương chấm dứt hợp đồng. "
            "Hãy phân tích trường hợp của tôi, rủi ro và tôi nên làm gì."
        ),
    },
    {
        "case_id": "live-v12-07",
        "expected_kind": "full_pipeline",
        "prompt": (
            "Tôi ký hợp đồng lao động xác định thời hạn đúng 36 tháng từ ngày 2024-01-01 "
            "đến ngày 2027-01-01, thời hạn hợp đồng của tôi có phù hợp Điều 20 không? "
            "Hãy phân tích trường hợp của tôi, rủi ro và tôi nên làm gì."
        ),
    },
    {
        "case_id": "live-v12-08",
        "expected_kind": "clarification",
        "prompt": (
            "Công ty đang nợ lương của tôi 2 tháng nay nên tôi muốn xin nghỉ việc. "
            "Hãy phân tích trường hợp của tôi, rủi ro và tôi nên làm gì."
        ),
    },
)

_PROVIDER_BLOCK_REASONS: frozenset[str] = frozenset(
    {
        "REQUEST_MODE_PROVIDER_UNAVAILABLE",
        "REQUEST_MODE_PROVIDER_ERROR",
        "REQUEST_MODE_TIMEOUT",
        "REQUEST_MODE_ROUTING_ERROR",
        "CASE_INTAKE_PROVIDER_UNAVAILABLE",
        "CASE_INTAKE_PROVIDER_ERROR",
        "CASE_INTAKE_TIMEOUT",
    }
)


def _wrap_sdk_parse_counter(component: Any) -> Callable[[], int]:
    """Count physical SDK beta.chat.completions.parse calls on router/extractor components."""
    count = 0
    orig_client_or_raise = getattr(component, "_client_or_raise", None)
    if orig_client_or_raise is None:
        return lambda: count

    wrapped_clients: set[int] = set()

    def _wrapped_client_or_raise() -> Any:
        client = orig_client_or_raise()
        cid = id(client)
        if cid not in wrapped_clients:
            wrapped_clients.add(cid)
            completions = client.beta.chat.completions
            orig_parse = completions.parse

            def _counting_parse(*args: Any, **kwargs: Any) -> Any:
                nonlocal count
                count += 1
                return orig_parse(*args, **kwargs)

            completions.parse = _counting_parse
        return client

    component._client_or_raise = _wrapped_client_or_raise
    return lambda: count


class _CountingModeRouter:
    """Count outer route() invocations alongside underlying structured LLM parse calls."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        structured = getattr(inner, "structured_router", None)
        self._get_sdk_count = (
            _wrap_sdk_parse_counter(structured) if structured is not None else (lambda: 0)
        )
        self.last_route_llm_calls = 0

    async def route(self, question: str) -> RequestMode:
        before = self._get_sdk_count()
        try:
            return await self._inner.route(question)
        finally:
            self.last_route_llm_calls = self._get_sdk_count() - before


def _summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = [float(row["latency_ms"]) for row in rows if row.get("ok")]
    llm_counts = [int(row["total_llm_calls"]) for row in rows if row.get("ok")]
    sdk_llm_counts = [int(row["sdk_llm_calls_including_retries"]) for row in rows if row.get("ok")]
    tool_counts = [int(row["tool_count"]) for row in rows if row.get("ok")]
    p50_ms, p95_ms = compute_latency_percentiles(latencies)
    return {
        "turn_count": len(rows),
        "succeeded_count": len(latencies),
        "p50_ms": p50_ms,
        "p95_ms": p95_ms,
        "min_ms": round(min(latencies), 3) if latencies else None,
        "max_ms": round(max(latencies), 3) if latencies else None,
        "max_llm_calls_per_case_turn": max(llm_counts) if llm_counts else None,
        "max_sdk_llm_calls_including_retries": max(sdk_llm_counts) if sdk_llm_counts else None,
        "max_tool_calls_per_case_turn": max(tool_counts) if tool_counts else None,
    }


async def run_live_benchmark(inter_turn_delay_seconds: float = 5.0) -> tuple[dict[str, Any], int]:
    """Execute sequential real CPU LLM + MCP + Guardrail v2 turns and summarize telemetry."""
    settings = get_settings()
    if not settings.llm_configured:
        report = {
            "benchmark": "v1_2_live_cpu_case_analysis",
            "mode": "LIVE_OPT_IN",
            "status": "LIVE_EVAL_BLOCKED",
            "blocked_reason": "LLM_NOT_CONFIGURED",
            "model": settings.llm_model,
            "inter_turn_delay_seconds": inter_turn_delay_seconds,
            "recorded_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "sample_count": 0,
            "failed_turn_count": 0,
            "turns": [],
            "overall_case_analysis": _summarize_group([]),
            "full_pipeline_only": _summarize_group([]),
        }
        return report, 0

    scorer = get_guardrail_semantic_scorer()
    warmup_started = time.perf_counter()
    scorer.warmup()
    warmup_ms = round((time.perf_counter() - warmup_started) * 1000, 3)

    assistant = get_assistant_service()
    counting_router = _CountingModeRouter(assistant.mode_router)
    assistant.mode_router = counting_router  # type: ignore[assignment]
    extractor = getattr(assistant.case_graph, "extractor", None)
    get_intake_sdk_calls = (
        _wrap_sdk_parse_counter(extractor) if extractor is not None else (lambda: 0)
    )

    turns: list[dict[str, Any]] = []
    consecutive_provider_failures = 0
    blocked_reason: str | None = None

    for index, spec in enumerate(LIVE_CASE_PROMPTS):
        counting_router.last_route_llm_calls = 0
        intake_calls_before = get_intake_sdk_calls()
        started = time.perf_counter()
        error_type: str | None = None
        try:
            res = await assistant.run(spec["prompt"], include_trace=True)
            latency_ms = round((time.perf_counter() - started) * 1000, 3)
        except Exception as exc:
            latency_ms = round((time.perf_counter() - started) * 1000, 3)
            error_type = type(exc).__name__
            consecutive_provider_failures += 1
            router_sdk_calls = counting_router.last_route_llm_calls
            router_logical_calls = 1 if router_sdk_calls > 0 else 0
            intake_sdk_delta = get_intake_sdk_calls() - intake_calls_before
            case_graph_logical_calls = 1 if intake_sdk_delta > 0 else 0
            turns.append(
                {
                    "case_id": spec["case_id"],
                    "expected_kind": spec["expected_kind"],
                    "latency_ms": latency_ms,
                    "request_mode": None,
                    "workflow_status": None,
                    "case_status": None,
                    "reason_code": None,
                    "router_llm_calls": router_logical_calls,
                    "case_graph_llm_calls": case_graph_logical_calls,
                    "judge_llm_calls": 0,
                    "total_llm_calls": router_logical_calls + case_graph_logical_calls,
                    "router_sdk_llm_calls": router_sdk_calls,
                    "case_graph_sdk_llm_calls": intake_sdk_delta,
                    "sdk_llm_calls_including_retries": router_sdk_calls + intake_sdk_delta,
                    "tool_count": 0,
                    "retrieval_call_count": 0,
                    "calculator_call_count": 0,
                    "guardrail_status": None,
                    "guardrail_failed_closed": None,
                    "released_claim_count": 0,
                    "option_count": 0,
                    "unsupported_application_claim_released": None,
                    "ok": False,
                    "error_type": error_type,
                }
            )
            if consecutive_provider_failures >= 2:
                blocked_reason = error_type
                break
            if inter_turn_delay_seconds > 0 and index + 1 < len(LIVE_CASE_PROMPTS):
                await asyncio.sleep(inter_turn_delay_seconds)
            continue

        router_sdk_calls = counting_router.last_route_llm_calls
        router_logical_calls = 1 if router_sdk_calls > 0 else 0
        intake_sdk_delta = get_intake_sdk_calls() - intake_calls_before
        case_res = res.case_analysis
        tel = case_res.telemetry if case_res is not None else None
        case_graph_logical_calls = (
            tel.llm_call_count if tel is not None else (1 if intake_sdk_delta > 0 else 0)
        )
        judge_calls = 0
        gv2 = case_res.guardrail_v2_result if case_res is not None else None
        reason_code = (
            case_res.reason_code if case_res is not None else res.agent_result.router_decision
        )
        turn_ok = (
            res.request_mode is RequestMode.CASE_ANALYSIS
            and case_res is not None
            and case_res.status
            not in {
                CaseAnalysisStatus.CASE_INTAKE_FAILED,
                CaseAnalysisStatus.CASE_ANALYSIS_NOT_READY,
            }
            and reason_code not in _PROVIDER_BLOCK_REASONS
        )
        if reason_code in _PROVIDER_BLOCK_REASONS:
            consecutive_provider_failures += 1
        else:
            consecutive_provider_failures = 0

        turns.append(
            {
                "case_id": spec["case_id"],
                "expected_kind": spec["expected_kind"],
                "latency_ms": latency_ms,
                "request_mode": res.request_mode.value if res.request_mode is not None else None,
                "workflow_status": res.agent_result.status.value,
                "case_status": case_res.status.value if case_res is not None else None,
                "reason_code": reason_code,
                "router_llm_calls": router_logical_calls,
                "case_graph_llm_calls": case_graph_logical_calls,
                "judge_llm_calls": judge_calls,
                "total_llm_calls": router_logical_calls + case_graph_logical_calls + judge_calls,
                "router_sdk_llm_calls": router_sdk_calls,
                "case_graph_sdk_llm_calls": intake_sdk_delta,
                "sdk_llm_calls_including_retries": (
                    router_sdk_calls + intake_sdk_delta + judge_calls
                ),
                "tool_count": tel.tool_count
                if tel is not None
                else len(res.agent_result.tool_trace),
                "retrieval_call_count": tel.retrieval_call_count if tel is not None else 0,
                "calculator_call_count": tel.calculator_call_count if tel is not None else 0,
                "guardrail_status": gv2.status.value if gv2 is not None else None,
                "guardrail_failed_closed": gv2.failed_closed if gv2 is not None else None,
                "released_claim_count": len(gv2.released_claims) if gv2 is not None else 0,
                "option_count": len(case_res.decision_options) if case_res is not None else 0,
                "unsupported_application_claim_released": (
                    gv2.unsupported_application_claim_released if gv2 is not None else None
                ),
                "ok": turn_ok,
                "error_type": None,
            }
        )
        if consecutive_provider_failures >= 2:
            blocked_reason = reason_code
            break
        if inter_turn_delay_seconds > 0 and index + 1 < len(LIVE_CASE_PROMPTS):
            await asyncio.sleep(inter_turn_delay_seconds)

    case_rows = [row for row in turns if row["request_mode"] == RequestMode.CASE_ANALYSIS.value]
    full_rows = [row for row in case_rows if row["guardrail_status"] is not None]
    failed_turns = sum(1 for row in turns if not row["ok"])
    status = "LIVE_EVAL_BLOCKED" if blocked_reason is not None else "COMPLETED"

    report = {
        "benchmark": "v1_2_live_cpu_case_analysis",
        "mode": "LIVE_OPT_IN",
        "status": status,
        "blocked_reason": blocked_reason,
        "model": settings.llm_model,
        "retrieval_mode": settings.retrieval_mode,
        "guardrail_llm_judge_enabled": settings.guardrail_llm_judge_enabled,
        "inter_turn_delay_seconds": inter_turn_delay_seconds,
        "semantic_scorer_warmup_ms": warmup_ms,
        "recorded_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sample_count": len(turns),
        "failed_turn_count": failed_turns,
        "overall_case_analysis": _summarize_group(case_rows),
        "full_pipeline_only": _summarize_group(full_rows),
        "turns": turns,
    }
    return report, 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Opt in to real LLM + CPU MCP calls.")
    parser.add_argument(
        "--inter-turn-delay-seconds",
        type=float,
        default=5.0,
        help="Cooldown seconds between sequential live turns outside turn latency measurement.",
    )
    parser.add_argument(
        "--write-output",
        type=Path,
        default=None,
        help="Optional path to write JSON live benchmark report.",
    )
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required; pytest and default verification stay offline")

    report, code = asyncio.run(
        run_live_benchmark(inter_turn_delay_seconds=args.inter_turn_delay_seconds)
    )
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.write_output is not None:
        args.write_output.parent.mkdir(parents=True, exist_ok=True)
        args.write_output.write_text(rendered + "\n", encoding="utf-8", newline="\n")
    print(rendered)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

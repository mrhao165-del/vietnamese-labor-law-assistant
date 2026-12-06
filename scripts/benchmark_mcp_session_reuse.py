"""Benchmark per-call MCP subprocess spawning vs Week-5 execute_batch session reuse."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vietnamese_labor_law_assistant.agent.mcp_gateways import (
    CalculatorMcpGateway,
    PlannedGatewayCall,
    RetrievalMcpGateway,
)
from vietnamese_labor_law_assistant.evaluation.case_evidence_plan import (
    compute_latency_percentiles,
)
from vietnamese_labor_law_assistant.mcp_clients.legal_calculator import LegalCalculatorMcpClient
from vietnamese_labor_law_assistant.mcp_clients.legal_retrieval import LegalRetrievalMcpClient

CALCULATOR_SAMPLE_CALLS: tuple[PlannedGatewayCall, ...] = (
    PlannedGatewayCall(
        call_id="calc-1",
        tool_name="calculate_contract_duration",
        arguments={
            "contract_type": "FIXED_TERM",
            "start_date": "2025-01-01",
            "end_date": "2026-07-01",
        },
    ),
    PlannedGatewayCall(
        call_id="calc-2",
        tool_name="calculate_notice_period",
        arguments={
            "contract_type": "FIXED_TERM_12_TO_36_MONTHS",
            "special_case": "NONE",
            "employee_role": "STANDARD",
        },
    ),
)

RETRIEVAL_REAL_CALLS: tuple[PlannedGatewayCall, ...] = (
    PlannedGatewayCall(
        call_id="ret-1",
        tool_name="get_clause",
        arguments={"article_number": 20, "clause_number": 1},
    ),
    PlannedGatewayCall(call_id="ret-2", tool_name="get_article", arguments={"article_number": 35}),
    PlannedGatewayCall(
        call_id="ret-3",
        tool_name="get_clause",
        arguments={"article_number": 97, "clause_number": 4},
    ),
)

RETRIEVAL_STUB_CALLS: tuple[PlannedGatewayCall, ...] = (
    PlannedGatewayCall(
        call_id="ret-1",
        tool_name="get_clause",
        arguments={"article_number": 35, "clause_number": 1},
    ),
    PlannedGatewayCall(
        call_id="ret-2",
        tool_name="get_clause",
        arguments={"article_number": 35, "clause_number": 2},
    ),
    PlannedGatewayCall(call_id="ret-3", tool_name="get_article", arguments={"article_number": 35}),
)


async def _measure_gateway(
    gateway: Any,
    calls: tuple[PlannedGatewayCall, ...],
    *,
    iterations: int,
) -> dict[str, Any]:
    baseline_ms: list[float] = []
    batched_ms: list[float] = []
    all_ok = True

    for _ in range(iterations):
        start_base = time.perf_counter()
        base_responses = [await gateway.execute(call.tool_name, call.arguments) for call in calls]
        baseline_ms.append(round((time.perf_counter() - start_base) * 1000.0, 2))
        if not all(bool(resp.get("ok")) for resp in base_responses):
            all_ok = False

        start_batch = time.perf_counter()
        batch_responses = await gateway.execute_batch(calls)
        batched_ms.append(round((time.perf_counter() - start_batch) * 1000.0, 2))
        if not all(bool(resp.get("ok")) for resp in batch_responses):
            all_ok = False

    base_p50, base_p95 = compute_latency_percentiles(baseline_ms)
    batch_p50, batch_p95 = compute_latency_percentiles(batched_ms)
    speedup_p50 = (
        round(base_p50 / batch_p50, 3) if base_p50 and batch_p50 and batch_p50 > 0 else None
    )
    return {
        "calls_per_iteration": len(calls),
        "iterations": iterations,
        "sessions_spawned_baseline_per_iteration": len(calls),
        "sessions_spawned_batched_per_iteration": 1,
        "sessions_spawned_baseline_total": len(calls) * iterations,
        "sessions_spawned_batched_total": iterations,
        "baseline_samples_ms": baseline_ms,
        "batched_samples_ms": batched_ms,
        "baseline_p50_ms": base_p50,
        "baseline_p95_ms": base_p95,
        "batched_p50_ms": batch_p50,
        "batched_p95_ms": batch_p95,
        "speedup_ratio_p50": speedup_p50,
        "all_calls_ok": all_ok,
    }


async def run_benchmark(root: Path, *, mode: str, iterations: int) -> dict[str, Any]:
    """Run baseline per-call execute() vs batched execute_batch() MCP stdio benchmark."""
    calc_client = LegalCalculatorMcpClient(timeout_seconds=60.0, cwd=root)
    if mode == "real":
        # Force local CPU offline settings when real retrieval subprocess initializes.
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        ret_client = LegalRetrievalMcpClient(timeout_seconds=120.0, cwd=root)
        ret_calls = RETRIEVAL_REAL_CALLS
    else:
        ret_client = LegalRetrievalMcpClient(
            timeout_seconds=30.0,
            server_command=sys.executable,
            server_args=["-m", "tests.integration.week7_mcp_test_server"],
            cwd=root,
        )
        ret_calls = RETRIEVAL_STUB_CALLS

    calc_gateway = CalculatorMcpGateway(calc_client)
    ret_gateway = RetrievalMcpGateway(ret_client)

    calc_stats = await _measure_gateway(
        calc_gateway, CALCULATOR_SAMPLE_CALLS, iterations=iterations
    )
    ret_stats = await _measure_gateway(ret_gateway, ret_calls, iterations=iterations)

    combined_base = [
        round(c + r, 2)
        for c, r in zip(
            calc_stats["baseline_samples_ms"],
            ret_stats["baseline_samples_ms"],
            strict=True,
        )
    ]
    combined_batch = [
        round(c + r, 2)
        for c, r in zip(
            calc_stats["batched_samples_ms"],
            ret_stats["batched_samples_ms"],
            strict=True,
        )
    ]
    comb_base_p50, comb_base_p95 = compute_latency_percentiles(combined_base)
    comb_batch_p50, comb_batch_p95 = compute_latency_percentiles(combined_batch)
    combined_speedup = (
        round(comb_base_p50 / comb_batch_p50, 3)
        if comb_base_p50 and comb_batch_p50 and comb_batch_p50 > 0
        else None
    )

    return {
        "benchmark": "week5_mcp_session_reuse",
        "mode": mode,
        "iterations": iterations,
        "recorded_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "calculator": calc_stats,
        "retrieval": ret_stats,
        "combined": {
            "calls_per_turn": len(CALCULATOR_SAMPLE_CALLS) + len(ret_calls),
            "sessions_spawned_baseline_per_turn": len(CALCULATOR_SAMPLE_CALLS) + len(ret_calls),
            "sessions_spawned_batched_per_turn": 2,
            "baseline_samples_ms": combined_base,
            "batched_samples_ms": combined_batch,
            "baseline_p50_ms": comb_base_p50,
            "baseline_p95_ms": comb_base_p95,
            "batched_p50_ms": comb_batch_p50,
            "batched_p95_ms": comb_batch_p95,
            "speedup_ratio_p50": combined_speedup,
        },
        "all_calls_ok": bool(calc_stats["all_calls_ok"] and ret_stats["all_calls_ok"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("real", "stub"),
        default="real",
        help="Run against real production MCP servers or offline stub test server.",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=3,
        help="Number of paired baseline+batched iterations per server.",
    )
    parser.add_argument(
        "--write-output",
        type=Path,
        default=None,
        help="Optional JSON output path to record benchmark measurements.",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report = asyncio.run(run_benchmark(root, mode=args.mode, iterations=max(1, args.iterations)))
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.write_output is not None:
        target = args.write_output if args.write_output.is_absolute() else root / args.write_output
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")
    return 0 if report["all_calls_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

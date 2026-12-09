"""Run live Release v2.0 Docker HTTP E2E smoke verification across all 4 core user flows."""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import docx
import httpx
import pymupdf

if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

DEFAULT_OUTPUT = Path("evaluation/results/decision_support/v2_0/v2_0_live_docker_e2e_smoke.json")
FORBIDDEN_MARKERS = (
    "INSUFFICIENT_VERIFIED_EVIDENCE",
    "traceback",
    "authorization:",
    "api_key=",
)
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _build_sample_contract_docx() -> bytes:
    """Create a synthetic Vietnamese labor contract DOCX in memory for upload smoke."""
    document = docx.Document()
    document.add_paragraph("HỢP ĐỒNG LAO ĐỘNG")
    document.add_paragraph(
        "Điều 1. Loại hợp đồng: Hợp đồng lao động xác định thời hạn 24 tháng, "
        "ngày bắt đầu làm việc 01/03/2025."
    )
    document.add_paragraph(
        "Điều 2. Thử việc: Vị trí chuyên viên yêu cầu trình độ đại học. "
        "Thời gian thử việc là 90 ngày. Lương chính thức 20.000.000 đồng/tháng, "
        "lương thử việc bằng 80% mức lương chính thức."
    )
    document.add_paragraph(
        "Điều 3. Chấm dứt hợp đồng: Khi đơn phương chấm dứt hợp đồng lao động, "
        "người lao động phải báo trước 60 ngày."
    )
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _build_sample_contract_pdf() -> bytes:
    """Create a synthetic clean text PDF in memory without non-ASCII font issues."""
    doc = pymupdf.open()
    page = doc.new_page()
    lines = (
        "VIETNAMESE LABOR CONTRACT SUMMARY",
        "Contract type: fixed-term 24 months starting 2025-03-01.",
        "Job level: bachelor degree specialist.",
        "Probation duration: 60 days. Probation salary: 85 percent of official wage.",
        "Employee notice period: 30 days.",
    )
    page.insert_text((72, 72), "\n".join(lines), fontsize=11)
    return bytes(doc.tobytes())


def _safe_envelope(payload: dict[str, Any]) -> bool:
    rendered = json.dumps(payload, ensure_ascii=False).casefold()
    return not any(marker.casefold() in rendered for marker in FORBIDDEN_MARKERS)


def _pause(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)


def _record_flow(
    flows: list[dict[str, Any]],
    *,
    flow_id: str,
    started_at: float,
    checks: dict[str, bool],
    details: dict[str, Any],
    error: str | None = None,
) -> None:
    flows.append(
        {
            "flow_id": flow_id,
            "passed": bool(checks) and all(checks.values()) and error is None,
            "latency_ms": round((time.perf_counter() - started_at) * 1000, 3),
            "checks": checks,
            "details": details,
            "error": error,
        }
    )


def run_live_e2e_smoke(
    *,
    base_url: str,
    timeout: float,
    delay_seconds: float,
) -> dict[str, Any]:
    """Execute readiness + 4 live user-flow probes over HTTP and clean up temporary state."""
    flows: list[dict[str, Any]] = []
    created_case_ids: list[str] = []
    created_conversation_ids: list[str] = []

    with httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout) as client:
        try:
            # 0. Health, Readiness, and Frontend SPA
            t0 = time.perf_counter()
            health_resp = client.get("/health")
            ready_resp = client.get("/ready")
            spa_resp = client.get("/")
            ready_json = (
                ready_resp.json()
                if ready_resp.headers.get("content-type", "").startswith("application/json")
                else {}
            )
            checks_map = ready_json.get("checks") if isinstance(ready_json, dict) else None
            checks0 = {
                "health_200": health_resp.status_code == 200
                and health_resp.json().get("status") == "ok",
                "ready_200": ready_resp.status_code == 200 and bool(ready_json.get("ready")),
                "ready_all_checks_true": isinstance(checks_map, dict)
                and bool(checks_map)
                and all(bool(v) for v in checks_map.values()),
                "spa_200_html": spa_resp.status_code == 200
                and "<!doctype html>" in spa_resp.text.casefold(),
            }
            _record_flow(
                flows,
                flow_id="health_ready_spa",
                started_at=t0,
                checks=checks0,
                details={
                    "health_status": health_resp.status_code,
                    "ready_status": ready_resp.status_code,
                    "ready_checks": checks_map or {},
                    "spa_status": spa_resp.status_code,
                },
            )

            # 1. Flow 1: Direct-QA + Calculator
            t1 = time.perf_counter()
            qa_resp = client.post(
                "/api/v1/chat",
                json={"question": "Điều 35 Bộ luật Lao động quy định gì?"},
            )
            qa_body = qa_resp.json()
            if isinstance(qa_body.get("conversation_id"), str):
                created_conversation_ids.append(qa_body["conversation_id"])

            _pause(delay_seconds)
            calc_resp = client.post(
                "/api/v1/chat",
                json={
                    "question": (
                        "Người lao động có hợp đồng không xác định thời hạn "
                        "phải báo trước bao nhiêu ngày?"
                    )
                },
            )
            calc_body = calc_resp.json()
            if isinstance(calc_body.get("conversation_id"), str):
                created_conversation_ids.append(calc_body["conversation_id"])

            qa_citations = qa_body.get("citations") or []
            calc_tools = [t.get("tool_name") for t in (calc_body.get("tool_trace") or [])]
            checks1 = {
                "qa_http_200": qa_resp.status_code == 200,
                "qa_request_mode_direct": qa_body.get("request_mode") == "DIRECT_QA",
                "qa_no_case_summary_leak": qa_body.get("case_summary") is None,
                "qa_has_art35_citation": any(
                    c.get("article_number") == 35 for c in qa_citations if isinstance(c, dict)
                ),
                "qa_safe_envelope": _safe_envelope(qa_body),
                "calc_http_200": calc_resp.status_code == 200,
                "calc_request_mode_direct": calc_body.get("request_mode") == "DIRECT_QA",
                "calc_no_case_summary_leak": calc_body.get("case_summary") is None,
                "calc_tool_invoked": "calculate_notice_period" in calc_tools,
                "calc_supported": (calc_body.get("verification") or {}).get("status")
                == "SUPPORTED",
                "calc_safe_envelope": _safe_envelope(calc_body),
            }
            _record_flow(
                flows,
                flow_id="flow1_direct_qa_and_calculator",
                started_at=t1,
                checks=checks1,
                details={
                    "qa_final_status": qa_body.get("final_status"),
                    "qa_citation_count": len(qa_citations),
                    "calc_final_status": calc_body.get("final_status"),
                    "calc_tools": calc_tools,
                    "calc_verification": (calc_body.get("verification") or {}).get("status"),
                },
            )

            # 2. Flow 2: Multi-turn Case Analysis + Clarification + 6 v1.2 sections + disclaimer
            _pause(delay_seconds)
            t2 = time.perf_counter()
            case_create_resp = client.post(
                "/api/v1/cases",
                json={"title": "v2.0 Live Docker E2E Smoke Case"},
            )
            case_id = str(case_create_resp.json()["id"])
            created_case_ids.append(case_id)

            turn1_resp = client.post(
                "/api/v1/chat",
                json={
                    "question": (
                        "Tôi muốn đơn phương nghỉ việc ngay nhưng chưa rõ cần báo trước bao lâu, "
                        "hãy phân tích tình huống giúp tôi."
                    ),
                    "case_id": case_id,
                },
            )
            turn1_body = turn1_resp.json()
            conv_id = str(turn1_body["conversation_id"])
            created_conversation_ids.append(conv_id)
            turn1_cs = turn1_body.get("case_summary") or {}

            _pause(delay_seconds)
            turn2_resp = client.post(
                "/api/v1/chat",
                json={
                    "question": (
                        "Tôi là nhân viên văn phòng bình thường, đã ký hợp đồng lao động "
                        "không xác định thời hạn từ ngày 2023-05-10 và nay muốn đơn phương "
                        "nghỉ việc, không thuộc trường hợp đặc biệt nào. Hãy phân tích "
                        "trường hợp của tôi, rủi ro và tôi nên làm gì."
                    ),
                    "conversation_id": conv_id,
                    "case_id": case_id,
                },
            )
            turn2_body = turn2_resp.json()
            turn2_cs = turn2_body.get("case_summary") or {}
            known_facts = turn2_cs.get("known_facts") or []
            guardrail_v2 = turn2_cs.get("guardrail_summary") or {}

            checks2 = {
                "case_created_201": case_create_resp.status_code == 201,
                "turn1_http_200": turn1_resp.status_code == 200,
                "turn1_case_mode": turn1_body.get("request_mode") == "CASE_ANALYSIS",
                "turn1_clarification_status": (
                    turn1_body.get("final_status") == "CLARIFICATION_REQUIRED"
                    and len(turn1_cs.get("clarification_questions") or []) >= 1
                ),
                "turn2_http_200": turn2_resp.status_code == 200,
                "turn2_case_mode": turn2_body.get("request_mode") == "CASE_ANALYSIS",
                "turn2_known_facts_unverified": bool(known_facts)
                and all(
                    f.get("verification_status") in {"UNVERIFIED", "DISPUTED"}
                    for f in known_facts
                    if isinstance(f, dict)
                ),
                "turn2_has_legal_applications": len(turn2_cs.get("legal_applications") or []) >= 1,
                "turn2_has_decision_options": len(turn2_cs.get("decision_options") or []) >= 1,
                "turn2_guardrail_zero_leaks": bool(guardrail_v2)
                and guardrail_v2.get("unsupported_application_claim_released") == 0,
                "turn2_has_disclaimer_vi": bool(
                    isinstance(turn2_cs.get("disclaimer_vi"), str)
                    and turn2_cs["disclaimer_vi"].strip()
                ),
                "turn2_safe_envelope": _safe_envelope(turn2_body),
            }
            _record_flow(
                flows,
                flow_id="flow2_multiturn_case_analysis_and_6_sections",
                started_at=t2,
                checks=checks2,
                details={
                    "turn1_final_status": turn1_body.get("final_status"),
                    "turn1_questions_count": len(turn1_cs.get("clarification_questions") or []),
                    "turn2_final_status": turn2_body.get("final_status"),
                    "turn2_known_facts_count": len(known_facts),
                    "turn2_applications_count": len(turn2_cs.get("legal_applications") or []),
                    "turn2_options_count": len(turn2_cs.get("decision_options") or []),
                    "turn2_guardrail_status": guardrail_v2.get("status"),
                },
            )

            # 3. Flow 3: Legal Timeline & Temporal Conflict preservation
            _pause(delay_seconds)
            t3 = time.perf_counter()
            turn3_resp = client.post(
                "/api/v1/chat",
                json={
                    "question": (
                        "Tôi xin cập nhật thêm mốc thời gian: hợp đồng lao động không xác định "
                        "thời hạn thực tế ký ngày 2024-08-15 và ngày nghỉ việc dự kiến là "
                        "2024-01-10."
                    ),
                    "conversation_id": conv_id,
                    "case_id": case_id,
                },
            )
            turn3_body = turn3_resp.json()
            tl_resp = client.get(f"/api/v1/cases/{case_id}/timeline")
            tl_body = tl_resp.json()
            tl_events = tl_body.get("events") or []
            tl_conflicts = tl_body.get("conflicts") or []
            case_detail_resp = client.get(f"/api/v1/cases/{case_id}")
            case_detail_body = case_detail_resp.json()

            checks3 = {
                "turn3_http_200": turn3_resp.status_code == 200,
                "timeline_http_200": tl_resp.status_code == 200,
                "case_detail_200": case_detail_resp.status_code == 200,
                "timeline_has_events": len(tl_events) >= 1,
                "timeline_valid_precision": all(
                    e.get("date_precision") in {"EXACT", "MONTH", "YEAR", "RELATIVE", "UNKNOWN"}
                    for e in tl_events
                    if isinstance(e, dict)
                ),
                "temporal_conflict_surfaced": len(tl_conflicts) >= 1
                or len((turn3_body.get("case_summary") or {}).get("temporal_conflicts") or []) >= 1
                or len(case_detail_body.get("open_conflicts") or []) >= 1,
            }
            _record_flow(
                flows,
                flow_id="flow3_legal_timeline_and_temporal_conflict",
                started_at=t3,
                checks=checks3,
                details={
                    "timeline_event_count": len(tl_events),
                    "timeline_conflict_count": len(tl_conflicts),
                    "conflict_kinds": [c.get("conflict_kind") for c in tl_conflicts],
                    "open_fact_conflicts": len(case_detail_body.get("open_conflicts") or []),
                },
            )

            # 4. Flow 4: Secure DOCX & PDF upload, analysis/contract comparison & delete cleanup
            t4 = time.perf_counter()
            docx_bytes = _build_sample_contract_docx()
            pdf_bytes = _build_sample_contract_pdf()

            up_docx = client.post(
                f"/api/v1/cases/{case_id}/documents",
                files={"file": ("hop_dong_thu_viec.docx", docx_bytes, DOCX_MEDIA_TYPE)},
            )
            up_docx_body = up_docx.json()
            docx_id = str((up_docx_body.get("document") or {}).get("id") or "")

            analysis_resp = client.get(f"/api/v1/cases/{case_id}/documents/{docx_id}/analysis")
            analysis_body = analysis_resp.json()
            comparisons = analysis_body.get("contract_comparisons") or []

            up_pdf = client.post(
                f"/api/v1/cases/{case_id}/documents",
                files={"file": ("hop_dong_bo_sung.pdf", pdf_bytes, "application/pdf")},
            )
            up_pdf_body = up_pdf.json()
            pdf_id = str((up_pdf_body.get("document") or {}).get("id") or "")

            del_docx = client.delete(f"/api/v1/cases/{case_id}/documents/{docx_id}")
            del_pdf = client.delete(f"/api/v1/cases/{case_id}/documents/{pdf_id}")
            list_after_del = client.get(f"/api/v1/cases/{case_id}/documents")

            all_user_vs_law_separated = all(
                all(ref.get("ref_type") == "user_document" for ref in c.get("contract_refs", []))
                and all(ref.get("ref_type") == "canonical_law" for ref in c.get("law_refs", []))
                for c in comparisons
                if isinstance(c, dict)
            )
            checks4 = {
                "docx_upload_201_ok": up_docx.status_code == 201
                and (up_docx_body.get("document") or {}).get("extraction_quality") == "OK"
                and up_docx_body.get("ocr_attempted") is False,
                "analysis_200_allowed": analysis_resp.status_code == 200
                and analysis_body.get("comparison_allowed") is True
                and analysis_body.get("conflation_count") == 0,
                "analysis_has_comparisons_separated": len(comparisons) >= 1
                and all_user_vs_law_separated,
                "pdf_upload_201_ok": up_pdf.status_code == 201
                and (up_pdf_body.get("document") or {}).get("extraction_quality") == "OK"
                and up_pdf_body.get("ocr_attempted") is False,
                "delete_docs_204_and_empty": del_docx.status_code == 204
                and del_pdf.status_code == 204
                and list_after_del.status_code == 200
                and list_after_del.json() == [],
            }
            _record_flow(
                flows,
                flow_id="flow4_document_upload_analysis_comparison_and_delete",
                started_at=t4,
                checks=checks4,
                details={
                    "docx_quality": (up_docx_body.get("document") or {}).get("extraction_quality"),
                    "pdf_quality": (up_pdf_body.get("document") or {}).get("extraction_quality"),
                    "extracted_clauses": len(analysis_body.get("extracted_clauses") or []),
                    "comparison_count": len(comparisons),
                    "conflation_count": analysis_body.get("conflation_count"),
                    "remaining_docs_after_delete": len(list_after_del.json()),
                },
            )
        finally:
            cleanup_ok = True
            for cid in dict.fromkeys(created_case_ids):
                resp = client.delete(f"/api/v1/cases/{cid}")
                if resp.status_code not in (204, 404):
                    cleanup_ok = False
                verify_gone = client.get(f"/api/v1/cases/{cid}")
                if verify_gone.status_code != 404:
                    cleanup_ok = False
            for conv_id_item in dict.fromkeys(created_conversation_ids):
                resp = client.delete(f"/api/v1/conversations/{conv_id_item}")
                if resp.status_code not in (204, 404):
                    cleanup_ok = False
            if flows:
                flows[-1]["details"]["smoke_cleanup_verified"] = cleanup_ok
                flows[-1]["checks"]["smoke_cleanup_verified"] = cleanup_ok
                flows[-1]["passed"] = (
                    bool(flows[-1]["checks"])
                    and all(flows[-1]["checks"].values())
                    and flows[-1]["error"] is None
                )

    passed_count = sum(1 for f in flows if f["passed"])
    failed_count = len(flows) - passed_count
    return {
        "schema_version": "1.0",
        "release": "v2_0",
        "executed_at_utc": datetime.now(UTC).isoformat(),
        "base_url": base_url.rstrip("/"),
        "browser_manual_verification": {
            "status": "PENDING_USER_CONFIRMATION",
            "note": (
                "Automated live Docker HTTP E2E completed; awaiting user manual "
                f"browser walkthrough at {base_url.rstrip('/')}/"
            ),
        },
        "summary": {
            "total_flows": len(flows),
            "passed": passed_count,
            "failed": failed_count,
            "all_passed": failed_count == 0 and len(flows) == 5,
        },
        "flows": flows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--delay-seconds", type=float, default=4.0)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    report = run_live_e2e_smoke(
        base_url=args.base_url,
        timeout=args.timeout,
        delay_seconds=args.delay_seconds,
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8", newline="\n")
    print(rendered, end="")
    return 0 if report["summary"]["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

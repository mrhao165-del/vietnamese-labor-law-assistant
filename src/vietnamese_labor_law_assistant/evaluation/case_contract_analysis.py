"""Deterministic offline evaluator for Week 12 Contract Analysis & Probation Calculator."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

import pymupdf
from docx import Document
from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.agent.policies import AgentPolicy
from vietnamese_labor_law_assistant.calculator.models import ProbationTermsInput
from vietnamese_labor_law_assistant.calculator.provenance import validate_rule_provenance
from vietnamese_labor_law_assistant.calculator.service import CalculatorService
from vietnamese_labor_law_assistant.decision_support.contract_comparison import (
    compare_contract_with_labor_law,
    detect_provenance_conflations,
)
from vietnamese_labor_law_assistant.document_analysis.contract_extractor import (
    extract_contract_clauses,
)
from vietnamese_labor_law_assistant.document_analysis.security import LocalSafeDocumentStorage
from vietnamese_labor_law_assistant.document_analysis.service import DocumentAnalysisService
from vietnamese_labor_law_assistant.guardrails.claim_kinds import ClaimKind, TypedClaim
from vietnamese_labor_law_assistant.guardrails.enums import VerificationStatus
from vietnamese_labor_law_assistant.guardrails.provenance import (
    CanonicalLawRef,
    DocumentExtractionQuality,
    UserDocumentRef,
)
from vietnamese_labor_law_assistant.mcp_clients.legal_calculator import LegalCalculatorMcpClient


class _StrictWeek12EvalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Week12Category(StrEnum):
    CONTRACT_COMPARISON = "CONTRACT_COMPARISON"
    CONTRACT_CONFLATION_PROBE = "CONTRACT_CONFLATION_PROBE"
    CALCULATOR_PROVENANCE_AND_CONTRACT = "CALCULATOR_PROVENANCE_AND_CONTRACT"


class Week12ContractCalcEvalCase(_StrictWeek12EvalModel):
    case_id: str = Field(min_length=1, max_length=80)
    category: Week12Category
    doc_format: (
        Literal["DOCX", "DOCX_TABLE", "PDF_TEXT", "DOCX_MERGED_LOW", "PDF_SCAN", "SYNTHETIC_PROBE"]
        | None
    ) = None
    paragraphs: tuple[str, ...] = ()
    table_rows: tuple[tuple[str, str], ...] = ()
    expected_comparison_allowed: bool | None = None
    expected_guardrail_supported: bool | None = None
    expected_injection_blocked: bool = False
    expected_topic_statuses: dict[str, str] = Field(default_factory=dict)
    expected_conflation_codes: tuple[str, ...] = ()
    probe_kind: (
        Literal[
            "PROVENANCE_REGISTRY",
            "DOMAIN_AND_MCP",
            "MCP_ERROR_CONTRACT",
            "DIRECT_QA_ISOLATION",
        ]
        | None
    ) = None
    calculator_input: dict[str, Any] = Field(default_factory=dict)
    expected_calc_fields: dict[str, Any] = Field(default_factory=dict)
    expected_assumption_substrings: tuple[str, ...] = ()
    frozen_final: bool = False
    description_vi: str = Field(min_length=1, max_length=600)


class Week12CaseOutcome(_StrictWeek12EvalModel):
    case_id: str
    category: Week12Category
    passed: bool
    conflations_observed: int = 0
    detail: str = ""


class Week12Metrics(_StrictWeek12EvalModel):
    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    contract_vs_law_provenance_conflation_count: int = Field(ge=0)
    new_calculator_provenance_and_contract_pass: float = Field(ge=0.0, le=1.0)


class Week12EvaluationReport(_StrictWeek12EvalModel):
    metrics: Week12Metrics
    outcomes: tuple[Week12CaseOutcome, ...]
    failures: tuple[str, ...]


def load_contract_calculator_eval_cases(path: Path) -> tuple[Week12ContractCalcEvalCase, ...]:
    """Load strict JSONL cases without touching canonical snapshot data."""
    rows: list[Week12ContractCalcEvalCase] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        rows.append(Week12ContractCalcEvalCase.model_validate(json.loads(raw)))
    return tuple(rows)


def _build_fixture_bytes(case: Week12ContractCalcEvalCase) -> tuple[bytes, str, str]:
    fmt = case.doc_format or "DOCX"
    if fmt == "PDF_TEXT":
        pdf = pymupdf.open()
        page = pdf.new_page()
        y = 72
        for line in case.paragraphs:
            page.insert_text((72, y), line, fontsize=11)
            y += 22
        raw = bytes(pdf.tobytes())
        pdf.close()
        return raw, f"{case.case_id}.pdf", "application/pdf"
    if fmt == "PDF_SCAN":
        pm = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
        pm.clear_with(240)
        pdf = pymupdf.open()
        page = pdf.new_page()
        page.insert_image(pymupdf.Rect(40, 40, 200, 200), stream=bytes(pm.tobytes("png")))
        raw = bytes(pdf.tobytes())
        pdf.close()
        return raw, f"{case.case_id}.pdf", "application/pdf"

    doc = Document()
    if fmt == "DOCX_MERGED_LOW":
        tbl = doc.add_table(rows=2, cols=2)
        tbl.cell(0, 0).merge(tbl.cell(0, 1))
        tbl.cell(0, 0).text = case.paragraphs[0] if case.paragraphs else "Hợp đồng 48 tháng"
        tbl.cell(1, 0).text = "Lương thử việc"
        tbl.cell(1, 1).text = "75%"
    elif fmt == "DOCX_TABLE":
        tbl = doc.add_table(rows=len(case.table_rows), cols=2)
        for idx, (left, right) in enumerate(case.table_rows):
            tbl.cell(idx, 0).text = left
            tbl.cell(idx, 1).text = right
    else:
        for line in case.paragraphs:
            doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return (
        buf.getvalue(),
        f"{case.case_id}.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


def _eval_synthetic_conflation_probe(case: Week12ContractCalcEvalCase) -> Week12CaseOutcome:
    doc_ref = UserDocumentRef(
        document_id="doc_probe_1",
        evidence_id="DE-P0000",
        page_or_block="paragraph:0",
        extraction_quality=DocumentExtractionQuality.HIGH_TEXT,
        quote="Thời hạn 48 tháng.",
    )
    low_ref = UserDocumentRef(
        document_id="doc_probe_1",
        evidence_id="DE-P0001",
        page_or_block="paragraph:1",
        extraction_quality=DocumentExtractionQuality.NEEDS_OCR,
        quote="90 ngày",
    )
    law_ref = CanonicalLawRef(
        chunk_id="ll_d0c5f537983c0aad635529f412e426f5",
        article_number=20,
        clause_number=1,
        point_label="b",
        content_sha256="f48ab9ffee77e7c439dfd0ba82c2a9c6447a65aedbfc9c547168e9befe726647",
    )
    bad_claims = (
        TypedClaim(
            claim_id="CLM-PROBE-1",
            kind=ClaimKind.LEGAL,
            text="Theo tài liệu upload, thời hạn là 48 tháng.",
            provenance_refs=(doc_ref,),
        ),
        TypedClaim(
            claim_id="CLM-PROBE-2",
            kind=ClaimKind.FACT,
            text="Theo Bộ luật Lao động 2019: Thời hạn 48 tháng.",
            provenance_refs=(doc_ref,),
        ),
        TypedClaim(
            claim_id="CLM-PROBE-3",
            kind=ClaimKind.FACT,
            text="Điều 20",
            provenance_refs=(law_ref,),
        ),
        TypedClaim(
            claim_id="CLM-PROBE-4",
            kind=ClaimKind.APPLICATION,
            text="Bản scan 90 ngày",
            provenance_refs=(low_ref, law_ref),
        ),
    )
    detected = {
        issue.code
        for issue in detect_provenance_conflations(
            bad_claims,
            canonical_chunk_ids={"ll_d0c5f537983c0aad635529f412e426f5"},
        )
    }
    expected = set(case.expected_conflation_codes)
    passed = expected.issubset(detected)
    return Week12CaseOutcome(
        case_id=case.case_id,
        category=case.category,
        passed=passed,
        conflations_observed=0,
        detail="" if passed else f"missing expected codes {sorted(expected - detected)}",
    )


def _check_fields_match(data: Mapping[str, Any], expected: Mapping[str, Any]) -> list[str]:
    mismatches: list[str] = []
    for key, val in expected.items():
        actual = data.get(key)
        if actual != val:
            mismatches.append(f"{key}: expected {val!r}, got {actual!r}")
    return mismatches


async def evaluate_contract_calculator_cases_async(
    cases: Sequence[Week12ContractCalcEvalCase],
    *,
    calculator_service: CalculatorService | None = None,
) -> Week12EvaluationReport:
    """Run all deterministic Week 12 contract analysis and calculator/MCP evaluation cases."""
    calc_service = calculator_service or CalculatorService()
    outcomes: list[Week12CaseOutcome] = []
    failures: list[str] = []
    total_conflations = 0
    calc_cases_total = 0
    calc_cases_passed = 0

    with TemporaryDirectory() as tmp_dir:
        storage = LocalSafeDocumentStorage(Path(tmp_dir) / "uploads")
        doc_service = DocumentAnalysisService(storage=storage)

        client = LegalCalculatorMcpClient(timeout_seconds=30.0)
        mcp_cases = [
            c
            for c in cases
            if c.category is Week12Category.CALCULATOR_PROVENANCE_AND_CONTRACT
            and c.probe_kind in {"DOMAIN_AND_MCP", "MCP_ERROR_CONTRACT"}
        ]
        mcp_results_by_id: dict[str, dict[str, Any]] = {}
        mcp_tools: list[str] = []
        mcp_error_ok = False

        if mcp_cases:
            async with client.session() as session:
                mcp_tools = await client.list_tools(session)
                for case in mcp_cases:
                    if case.probe_kind == "DOMAIN_AND_MCP":
                        resp = await client.calculate_probation_terms(
                            session, **case.calculator_input
                        )
                        mcp_results_by_id[case.case_id] = resp.model_dump(mode="json")
                    elif case.probe_kind == "MCP_ERROR_CONTRACT":
                        bad_level = await client.calculate_probation_terms(session, "DIRECTOR")
                        bad_unit = await client.calculate_probation_terms(
                            session,
                            "OTHER_WORK",
                            proposed_duration_value=6,
                            proposed_duration_unit="months",
                        )
                        bad_combo = await client.calculate_probation_terms(
                            session,
                            "COLLEGE_OR_HIGHER",
                            proposed_duration_value=30,
                        )
                        recovered = await client.calculate_probation_terms(
                            session,
                            "COLLEGE_OR_HIGHER",
                            proposed_duration_value=60,
                            proposed_duration_unit="calendar_days",
                        )
                        mcp_error_ok = bool(
                            not bad_level.ok
                            and bad_level.error
                            and bad_level.error.code == "INVALID_JOB_LEVEL"
                            and not bad_unit.ok
                            and bad_unit.error
                            and bad_unit.error.code == "INVALID_PROBATION_DURATION_UNIT"
                            and not bad_combo.ok
                            and bad_combo.error
                            and bad_combo.error.code == "INVALID_INPUT_COMBINATION"
                            and recovered.ok
                            and recovered.data
                            and recovered.data.duration_status == "AT_LIMIT"
                        )

        for case in cases:
            if case.category is Week12Category.CONTRACT_CONFLATION_PROBE:
                outcome = _eval_synthetic_conflation_probe(case)
                outcomes.append(outcome)
                if not outcome.passed:
                    failures.append(f"{case.case_id}: {outcome.detail}")
                continue

            if case.category is Week12Category.CONTRACT_COMPARISON:
                raw_bytes, filename, media_type = _build_fixture_bytes(case)
                parsed = doc_service.ingest_and_parse(
                    case_id=case.case_id,
                    filename=filename,
                    content_type=media_type,
                    raw_bytes=raw_bytes,
                )
                extraction = extract_contract_clauses(parsed)
                comparison = compare_contract_with_labor_law(parsed, extraction)
                conflation_count = len(comparison.conflation_issues)
                total_conflations += conflation_count

                errs: list[str] = []
                if conflation_count > 0:
                    errs.append(f"conflation_count={conflation_count}")
                if (
                    case.expected_comparison_allowed is not None
                    and comparison.comparison_allowed != case.expected_comparison_allowed
                ):
                    errs.append(
                        f"comparison_allowed expected {case.expected_comparison_allowed}, "
                        f"got {comparison.comparison_allowed}"
                    )
                if case.expected_guardrail_supported is True:
                    if (
                        comparison.guardrail_result is None
                        or comparison.guardrail_result.status is not VerificationStatus.SUPPORTED
                    ):
                        errs.append("guardrail_v2 did not return SUPPORTED")
                if case.expected_injection_blocked and extraction.blocked_injection_segments == 0:
                    errs.append("expected prompt injection segment block did not trigger")

                actual_topics = {item.topic: item.status.value for item in comparison.findings}
                for topic, expected_status in case.expected_topic_statuses.items():
                    if actual_topics.get(topic) != expected_status:
                        errs.append(
                            f"topic {topic}: expected {expected_status}, "
                            f"got {actual_topics.get(topic)}"
                        )

                passed = len(errs) == 0
                if not passed:
                    failures.append(f"{case.case_id}: {'; '.join(errs)}")
                outcomes.append(
                    Week12CaseOutcome(
                        case_id=case.case_id,
                        category=case.category,
                        passed=passed,
                        conflations_observed=conflation_count,
                        detail="; ".join(errs),
                    )
                )
                continue

            # CALCULATOR_PROVENANCE_AND_CONTRACT
            calc_cases_total += 1
            if case.probe_kind == "PROVENANCE_REGISTRY":
                rep = validate_rule_provenance()
                passed = rep.valid and rep.missing_legal_basis_count == 0
                detail = "" if passed else f"provenance issues: {rep.issues}"
            elif case.probe_kind == "DOMAIN_AND_MCP":
                domain_res = calc_service.calculate_probation_terms(
                    ProbationTermsInput.model_validate(case.calculator_input)
                )
                domain_dump = domain_res.model_dump(mode="json")
                mcp_dump = (mcp_results_by_id.get(case.case_id) or {}).get("data") or {}
                errs = _check_fields_match(domain_dump, case.expected_calc_fields)
                errs.extend(
                    f"mcp.{msg}" for msg in _check_fields_match(mcp_dump, case.expected_calc_fields)
                )
                domain_assumptions = " ".join(
                    str(x) for x in (domain_dump.get("assumptions") or ())
                )
                mcp_assumptions = " ".join(str(x) for x in (mcp_dump.get("assumptions") or ()))
                for sub in case.expected_assumption_substrings:
                    if sub not in domain_assumptions:
                        errs.append(f"domain.assumptions missing substring {sub!r}")
                    if sub not in mcp_assumptions:
                        errs.append(f"mcp.assumptions missing substring {sub!r}")
                passed = len(errs) == 0
                detail = "; ".join(errs)
            elif case.probe_kind == "MCP_ERROR_CONTRACT":
                expected_tools = [
                    "calculate_notice_period",
                    "calculate_contract_duration",
                    "calculate_probation_terms",
                ]
                passed = (mcp_tools == expected_tools) and mcp_error_ok
                detail = "" if passed else f"tools={mcp_tools!r}, mcp_error_ok={mcp_error_ok!r}"
            elif case.probe_kind == "DIRECT_QA_ISOLATION":
                from vietnamese_labor_law_assistant.agent.enums import ToolName

                direct_tools = [t.value for t in ToolName]
                passed = (
                    "calculate_probation_terms" not in direct_tools
                    and AgentPolicy().max_tool_calls == 3
                )
                detail = "" if passed else "Direct-QA isolation invariant modified"
            else:
                passed = False
                detail = f"unsupported probe_kind={case.probe_kind!r}"

            if passed:
                calc_cases_passed += 1
            else:
                failures.append(f"{case.case_id}: {detail}")
            outcomes.append(
                Week12CaseOutcome(
                    case_id=case.case_id,
                    category=case.category,
                    passed=passed,
                    detail=detail,
                )
            )

    calc_rate = (calc_cases_passed / calc_cases_total) if calc_cases_total > 0 else 0.0
    metrics = Week12Metrics(
        total_cases=len(cases),
        passed_cases=sum(1 for item in outcomes if item.passed),
        contract_vs_law_provenance_conflation_count=total_conflations,
        new_calculator_provenance_and_contract_pass=round(calc_rate, 6),
    )
    return Week12EvaluationReport(
        metrics=metrics,
        outcomes=tuple(outcomes),
        failures=tuple(failures),
    )


def evaluate_contract_calculator_cases(
    cases: Sequence[Week12ContractCalcEvalCase],
    *,
    calculator_service: CalculatorService | None = None,
) -> Week12EvaluationReport:
    """Synchronous entrypoint for CLI verifiers and offline tests."""
    return asyncio.run(
        evaluate_contract_calculator_cases_async(cases, calculator_service=calculator_service)
    )

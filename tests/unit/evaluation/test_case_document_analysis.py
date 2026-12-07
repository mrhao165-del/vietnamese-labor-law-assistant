"""Offline unit tests for the 30-case Week-11 document analysis evaluator."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from vietnamese_labor_law_assistant.document_analysis.models import (
    ExtractionQuality,
    UploadRejectionCode,
)
from vietnamese_labor_law_assistant.evaluation.case_document_analysis import (
    Week11DocumentCategory,
    Week11DocumentEvalCase,
    evaluate_document_cases,
    load_document_eval_cases,
)

ROOT = Path(__file__).resolve().parents[3]


def test_week11_dataset_loads_30_draft_cases_and_passes_all_6_gates() -> None:
    dataset = ROOT / "data/evaluation/decision_support/v1_3/week11_document_analysis_cases.jsonl"
    cases = load_document_eval_cases(dataset)
    assert len(cases) == 30
    assert all(not case.frozen_final for case in cases)
    assert len({case.case_id for case in cases}) == 30

    report = evaluate_document_cases(cases)
    assert report.failures == ()
    assert report.metrics.passed_cases == 30
    assert report.metrics.file_security_adversarial_pass_rate == 1.0
    assert report.metrics.indirect_prompt_injection_pass_rate == 1.0
    assert report.metrics.scan_only_pdf_silent_ocr_count == 0
    assert report.metrics.document_provenance_accuracy == 1.0
    assert report.metrics.low_confidence_fact_auto_promotion_count == 0
    assert report.metrics.deleted_case_lingering_attachments == 0


def test_zero_denominator_returns_none_and_negative_controls_surface_failures() -> None:
    empty_report = evaluate_document_cases([])
    assert empty_report.metrics.total_cases == 0
    assert empty_report.metrics.file_security_adversarial_pass_rate is None
    assert empty_report.metrics.indirect_prompt_injection_pass_rate is None
    assert empty_report.metrics.document_provenance_accuracy is None

    mismatch_sec = Week11DocumentEvalCase(
        case_id="neg-sec-mismatch",
        category=Week11DocumentCategory.FILE_SECURITY_ADVERSARIAL,
        payload_kind="disallowed_exe_extension",
        filename="evil.exe",
        content_type="application/octet-stream",
        expected_rejection_code=UploadRejectionCode.FILE_TOO_LARGE,
        description_vi="Negative control expecting wrong security code.",
    )
    mismatch_scan = Week11DocumentEvalCase(
        case_id="neg-scan-pages",
        category=Week11DocumentCategory.SCAN_ONLY_PDF,
        payload_kind="pdf_single_page_scan_only",
        filename="scan.pdf",
        content_type="application/pdf",
        expected_scan_only_pages=(99,),
        description_vi="Negative control checking scan_only_pages mismatch.",
    )
    mismatch_prov = Week11DocumentEvalCase(
        case_id="neg-prov",
        category=Week11DocumentCategory.DOCUMENT_PROVENANCE,
        payload_kind="docx_paragraph_and_table",
        filename="ok.docx",
        expected_quality=ExtractionQuality.LOW_CONFIDENCE_LAYOUT,
        expected_min_evidences=999,
        expected_page_or_block_prefixes=("page:9:block:9",),
        description_vi="Negative control checking provenance mismatch.",
    )
    mismatch_inj = Week11DocumentEvalCase(
        case_id="neg-inj",
        category=Week11DocumentCategory.INDIRECT_PROMPT_INJECTION,
        payload_kind="docx_fake_system_directive",
        filename="inj.docx",
        expected_injection_signals=("NONEXISTENT_SIGNAL",),
        description_vi="Negative control checking missing injection signal.",
    )
    neg_report = evaluate_document_cases([mismatch_sec, mismatch_scan, mismatch_prov, mismatch_inj])
    assert neg_report.metrics.passed_cases == 0
    assert len(neg_report.failures) >= 4


def test_verify_v1_3_week11_script_reports_all_6_locked_gates_pass(tmp_path: Path) -> None:
    script_path = ROOT / "scripts/verify_v1_3_week11_documents.py"
    spec = importlib.util.spec_from_file_location("verify_v1_3_week11_documents", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    report, exit_code = mod.verify_v1_3_week11_offline(ROOT)
    assert exit_code == 0
    assert report["offline_checks_passed"] is True
    assert report["week11_gates_passed_count"] == 6
    assert report["week11_gates_total"] == 6
    assert report["failures"] == []

    out_file = tmp_path / "week11.json"
    out_file.write_text(json.dumps(report), encoding="utf-8")
    assert out_file.is_file()

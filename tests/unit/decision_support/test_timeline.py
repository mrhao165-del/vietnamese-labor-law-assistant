"""Offline unit tests for Week-10 Legal Timeline, DatePrecision, and calculator gate."""

from __future__ import annotations

import ast
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.decision_support.case_merge import (
    CaseFactRevision,
    FactRevisionSourceType,
    FactRevisionVerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.models import CaseFact, SourceSpan
from vietnamese_labor_law_assistant.decision_support.timeline import (
    CaseEvent,
    CaseEventType,
    DatePrecision,
    TemporalConflictKind,
    TimelineGateReason,
    build_timeline_from_events,
    build_timeline_from_facts,
    build_timeline_from_revisions,
    classify_date_expression,
    detect_temporal_conflicts,
    extract_calculator_date,
    extract_timeline_events_from_text,
    resolve_calculator_date_for_event,
)


def _event(
    *,
    event_id: str = "EVT-001",
    event_type: CaseEventType = CaseEventType.CONTRACT_START,
    date_value: str = "2025-01-01",
    date_precision: DatePrecision = DatePrecision.EXACT,
    source_type: FactRevisionSourceType = FactRevisionSourceType.USER_MESSAGE,
    source_ref: str = "user_message:r1",
    span_text: str | None = None,
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT,
    verification_status: FactRevisionVerificationStatus = FactRevisionVerificationStatus.UNVERIFIED,
    conflict_group_id: str | None = None,
    raw_expression: str | None = None,
) -> CaseEvent:
    resolved_span_text = span_text if span_text is not None else date_value
    return CaseEvent(
        event_id=event_id,
        event_type=event_type,
        date_value=date_value,
        date_precision=date_precision,
        source_type=source_type,
        source_ref=source_ref,
        source_span=SourceSpan(
            start_offset=0, end_offset=len(resolved_span_text), text=resolved_span_text
        ),
        assertion_mode=assertion_mode,
        verification_status=verification_status,
        conflict_group_id=conflict_group_id,
        raw_expression=raw_expression,
    )


def test_timeline_module_has_zero_db_http_mcp_or_llm_imports() -> None:
    timeline_path = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "vietnamese_labor_law_assistant"
        / "decision_support"
        / "timeline.py"
    )
    tree = ast.parse(timeline_path.read_text(encoding="utf-8"))
    forbidden_prefixes = (
        "sqlalchemy",
        "sqlite3",
        "alembic",
        "fastapi",
        "openai",
        "vietnamese_labor_law_assistant.api",
        "vietnamese_labor_law_assistant.agent",
        "vietnamese_labor_law_assistant.mcp_clients",
        "vietnamese_labor_law_assistant.mcp_servers",
        "vietnamese_labor_law_assistant.decision_support.missing_facts",
        "vietnamese_labor_law_assistant.decision_support.evidence_plan",
    )
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for mod in imported:
        assert not mod.startswith(forbidden_prefixes), f"forbidden import in timeline.py: {mod}"


@pytest.mark.parametrize(
    ("raw_text", "expected_precision", "expected_value", "expected_iso"),
    [
        ("2025-01-01", DatePrecision.EXACT, "2025-01-01", date(2025, 1, 1)),
        ("01/03/2025", DatePrecision.EXACT, "2025-03-01", date(2025, 3, 1)),
        ("15-04-2026", DatePrecision.EXACT, "2026-04-15", date(2026, 4, 15)),
        ("20.11.2024", DatePrecision.EXACT, "2024-11-20", date(2024, 11, 20)),
        ("ngày 5 tháng 2 năm 2025", DatePrecision.EXACT, "2025-02-05", date(2025, 2, 5)),
        ("tháng 03/2026", DatePrecision.MONTH, "tháng 03/2026", None),
        ("cuối tháng 03/2026", DatePrecision.MONTH, "cuối tháng 03/2026", None),
        ("03/2026", DatePrecision.MONTH, "03/2026", None),
        ("tháng 7", DatePrecision.MONTH, "tháng 7", None),
        ("năm 2025", DatePrecision.YEAR, "năm 2025", None),
        ("quý 2/2026", DatePrecision.YEAR, "quý 2/2026", None),
        ("2025", DatePrecision.YEAR, "2025", None),
        ("cuối tháng sau", DatePrecision.RELATIVE, "cuối tháng sau", None),
        ("2 tuần trước", DatePrecision.RELATIVE, "2 tuần trước", None),
        ("khoảng ngày 15/03/2026", DatePrecision.RELATIVE, "khoảng ngày 15/03/2026", None),
        ("dự kiến ngày 01/05/2026", DatePrecision.RELATIVE, "dự kiến ngày 01/05/2026", None),
        ("sắp hết hạn", DatePrecision.RELATIVE, "sắp hết hạn", None),
        ("không rõ ngày", DatePrecision.UNKNOWN, "không rõ ngày", None),
        ("2026-02-30", DatePrecision.UNKNOWN, "2026-02-30", None),
        ("31/02/2026", DatePrecision.UNKNOWN, "31/02/2026", None),
        ("tháng 13/2026", DatePrecision.UNKNOWN, "tháng 13/2026", None),
        ("   ", DatePrecision.UNKNOWN, "không rõ", None),
    ],
)
def test_classify_date_expression_precision_and_no_guessing(
    raw_text: str,
    expected_precision: DatePrecision,
    expected_value: str,
    expected_iso: date | None,
) -> None:
    res = classify_date_expression(raw_text)
    assert res.date_precision is expected_precision
    assert res.date_value == expected_value
    assert res.iso_date == expected_iso


def test_case_event_validators_block_fabricated_iso_and_enforce_grounding() -> None:
    valid_vn = _event(
        date_value="2025-03-01",
        date_precision=DatePrecision.EXACT,
        span_text="hợp đồng có hiệu lực từ 01/03/2025",
        raw_expression="01/03/2025",
    )
    assert valid_vn.date_value == "2025-03-01"

    # Cannot coerce ambiguous text into EXACT ISO date.
    with pytest.raises(ValidationError):
        _event(
            date_value="2026-03-01", date_precision=DatePrecision.EXACT, span_text="tháng 03/2026"
        )

    # Cannot smuggle valid ISO date inside non-EXACT precision.
    with pytest.raises(ValidationError):
        _event(
            date_value="2026-03-01",
            date_precision=DatePrecision.MONTH,
            span_text="2026-03-01",
        )

    # Invalid calendar string allowed only as UNKNOWN, not RELATIVE/MONTH.
    unk = _event(
        date_value="2026-02-30", date_precision=DatePrecision.UNKNOWN, span_text="2026-02-30"
    )
    assert unk.date_precision is DatePrecision.UNKNOWN
    with pytest.raises(ValidationError):
        _event(date_value="2026-02-30", date_precision=DatePrecision.MONTH, span_text="2026-02-30")

    # Conflict group id requires DISPUTED verification status.
    with pytest.raises(ValidationError):
        _event(conflict_group_id="TCG-CONTRACT_START-001")

    # Reject mismatched source_ref prefix.
    with pytest.raises(ValidationError):
        _event(
            source_type=FactRevisionSourceType.USER_DOCUMENT,
            source_ref="user_message:r1",
        )
    with pytest.raises(ValidationError):
        _event(source_type=FactRevisionSourceType.USER_MESSAGE, source_ref="user_document:doc-1")


def test_extract_calculator_date_gate_allows_only_exact_explicit_non_disputed() -> None:
    assert extract_calculator_date(_event()) == date(2025, 1, 1)
    assert extract_calculator_date(
        _event(verification_status=FactRevisionVerificationStatus.CORROBORATED)
    ) == date(2025, 1, 1)

    blocked_cases = [
        _event(date_value="tháng 03/2026", date_precision=DatePrecision.MONTH),
        _event(date_value="năm 2025", date_precision=DatePrecision.YEAR),
        _event(date_value="cuối tháng sau", date_precision=DatePrecision.RELATIVE),
        _event(date_value="2026-02-30", date_precision=DatePrecision.UNKNOWN),
        _event(assertion_mode=AssertionMode.INFERRED),
        _event(verification_status=FactRevisionVerificationStatus.DISPUTED),
        _event(
            verification_status=FactRevisionVerificationStatus.DISPUTED,
            conflict_group_id="CG-CONTRACT_START_DATE-001",
        ),
    ]
    for ev in blocked_cases:
        assert extract_calculator_date(ev) is None


def test_detect_temporal_conflicts_covers_same_event_sequence_and_corroboration() -> None:
    # 1. Cross-source corroboration when two sources give identical EXACT dates.
    msg_start = _event(
        event_id="EVT-001",
        event_type=CaseEventType.CONTRACT_START,
        date_value="2025-01-01",
        source_type=FactRevisionSourceType.USER_MESSAGE,
        source_ref="user_message:r1",
    )
    doc_start = _event(
        event_id="EVT-002",
        event_type=CaseEventType.CONTRACT_START,
        date_value="2025-01-01",
        source_type=FactRevisionSourceType.USER_DOCUMENT,
        source_ref="user_document:contract-1",
    )
    annotated, conflicts = detect_temporal_conflicts([msg_start, doc_start])
    assert conflicts == ()
    assert all(
        ev.verification_status is FactRevisionVerificationStatus.CORROBORATED for ev in annotated
    )

    # 2. Disjoint dates for the same milestone preserve BOTH events as DISPUTED (no overwrite).
    c_start_b = _event(
        event_id="EVT-003",
        event_type=CaseEventType.CONTRACT_START,
        date_value="2025-02-01",
        source_type=FactRevisionSourceType.USER_DOCUMENT,
        source_ref="user_document:contract-2",
    )
    same_ev_annotated, same_ev_conflicts = detect_temporal_conflicts([msg_start, c_start_b])
    assert len(same_ev_annotated) == 2
    assert len(same_ev_conflicts) == 1
    assert same_ev_conflicts[0].conflict_kind is TemporalConflictKind.SAME_EVENT_DATE_CONFLICT
    assert all(
        ev.verification_status is FactRevisionVerificationStatus.DISPUTED
        and ev.conflict_group_id == same_ev_conflicts[0].conflict_group_id
        for ev in same_ev_annotated
    )

    # 3. Sequence conflicts across all 5 precedence rules including YEAR bounds.
    signed = _event(
        event_id="EVT-S",
        event_type=CaseEventType.CONTRACT_SIGNED,
        date_value="2026-01-10",
    )
    start_before_signed = _event(
        event_id="EVT-A",
        event_type=CaseEventType.CONTRACT_START,
        date_value="2025-06-01",
    )
    end_before = _event(
        event_id="EVT-E",
        event_type=CaseEventType.CONTRACT_END,
        date_value="năm 2024",
        date_precision=DatePrecision.YEAR,
    )
    notice = _event(
        event_id="EVT-N",
        event_type=CaseEventType.NOTICE_GIVEN,
        date_value="2026-03-01",
    )
    term_early = _event(
        event_id="EVT-T",
        event_type=CaseEventType.TERMINATION_EFFECTIVE,
        date_value="2025-04-01",
    )
    seq_annotated, seq_conflicts = detect_temporal_conflicts(
        [signed, start_before_signed, end_before, notice, term_early]
    )
    assert len(seq_annotated) == 5
    kinds = {c.conflict_kind for c in seq_conflicts}
    assert kinds == {
        TemporalConflictKind.CONTRACT_END_BEFORE_START,
        TemporalConflictKind.CONTRACT_END_BEFORE_SIGNED,
        TemporalConflictKind.TERMINATION_BEFORE_SIGNED,
        TemporalConflictKind.TERMINATION_BEFORE_START,
        TemporalConflictKind.TERMINATION_BEFORE_NOTICE,
    }


def test_extract_timeline_events_from_text_vietnamese_clauses_and_offsets() -> None:
    text = (
        "Tôi đã ký hợp đồng ngày 10/01/2025, hợp đồng từ ngày 01/02/2025 đến 01/02/2026, "
        "công ty nợ lương 2 tháng kể từ kỳ trả lương tháng 03/2026; "
        "tôi đã báo trước 45 ngày vào ngày 05/05/2026 và dự kiến nghỉ việc cuối tháng sau."
    )
    events = extract_timeline_events_from_text(text, source_ref="user_message:turn-1")
    for ev in events:
        assert text[ev.source_span.start_offset : ev.source_span.end_offset] == ev.source_span.text
        if ev.raw_expression is not None:
            assert ev.raw_expression in ev.source_span.text

    by_type = {ev.event_type: ev for ev in events}
    assert by_type[CaseEventType.CONTRACT_SIGNED].date_value == "2025-01-10"
    assert by_type[CaseEventType.CONTRACT_SIGNED].date_precision is DatePrecision.EXACT
    assert by_type[CaseEventType.CONTRACT_START].date_value == "2025-02-01"
    assert by_type[CaseEventType.CONTRACT_END].date_value == "2026-02-01"
    assert by_type[CaseEventType.WAGE_DUE].date_precision is DatePrecision.MONTH
    assert by_type[CaseEventType.WAGE_DUE].date_value == "tháng 03/2026"
    assert by_type[CaseEventType.NOTICE_GIVEN].date_value == "2026-05-05"
    assert by_type[CaseEventType.TERMINATION_EFFECTIVE].date_precision is DatePrecision.RELATIVE
    assert by_type[CaseEventType.TERMINATION_EFFECTIVE].date_value == "cuối tháng sau"

    # Duration statements without calendar date do not create false timeline events.
    duration_only = "Tôi ký hợp đồng xác định thời hạn 24 tháng và công ty nợ lương 3 tháng."
    assert extract_timeline_events_from_text(duration_only, source_ref="user_message:turn-2") == ()


def test_build_timeline_from_facts_and_revisions_preserves_conflicts() -> None:
    f1 = CaseFact(
        fact_id="CF-1",
        fact_key="CONTRACT_START_DATE",
        fact_type="DATE",
        raw_value="2025-01-01",
        normalized_value="2025-01-01",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:r1",
        source_span=SourceSpan(start_offset=0, end_offset=10, text="2025-01-01"),
    )
    f2 = CaseFact(
        fact_id="CF-2",
        fact_key="CONTRACT_END_DATE",
        fact_type="TEMPORAL_EXPRESSION",
        raw_value="cuối tháng sau",
        normalized_value="cuối tháng sau",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:r1",
        source_span=SourceSpan(start_offset=12, end_offset=26, text="cuối tháng sau"),
    )
    tl = build_timeline_from_facts([f1, f2])
    assert tl.calculator_ready_dates == {CaseEventType.CONTRACT_START: date(2025, 1, 1)}
    end_gate = resolve_calculator_date_for_event(tl, CaseEventType.CONTRACT_END)
    assert end_gate.reason is TimelineGateReason.NON_EXACT_VALUE
    assert end_gate.allowed_date is None

    # Revisions with a DISPUTED conflict remain un-overwritten in build_timeline_from_revisions.
    ts = datetime.now(UTC).isoformat()
    rev1 = CaseFactRevision(
        revision_id="rev-1",
        case_id="case-1",
        fact_id="CF-1",
        revision_number=1,
        fact_key="CONTRACT_START_DATE",
        fact_type="DATE",
        raw_value="2025-01-01",
        normalized_value="2025-01-01",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactRevisionVerificationStatus.DISPUTED,
        source_type=FactRevisionSourceType.USER_MESSAGE,
        source_ref="user_message:r1",
        source_span=SourceSpan(start_offset=0, end_offset=10, text="2025-01-01"),
        conflict_group_id="CG-CONTRACT_START_DATE-001",
        created_at=ts,
    )
    rev2 = CaseFactRevision(
        revision_id="rev-2",
        case_id="case-1",
        fact_id="CF-2",
        revision_number=1,
        fact_key="CONTRACT_START_DATE",
        fact_type="DATE",
        raw_value="2025-02-01",
        normalized_value="2025-02-01",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=FactRevisionVerificationStatus.DISPUTED,
        source_type=FactRevisionSourceType.USER_DOCUMENT,
        source_ref="user_document:contract-1",
        source_span=SourceSpan(start_offset=0, end_offset=10, text="2025-02-01"),
        conflict_group_id="CG-CONTRACT_START_DATE-001",
        created_at=ts,
    )
    rev_tl = build_timeline_from_revisions([rev1, rev2])
    assert len(rev_tl.events) == 2
    assert len(rev_tl.conflicts) == 1
    assert CaseEventType.CONTRACT_START not in rev_tl.calculator_ready_dates
    assert isinstance(build_timeline_from_events(()).events, tuple)
    assert detect_temporal_conflicts(()) == ((), ())


def test_timeline_additional_edge_cases_and_gate_reasons() -> None:
    # 1. Invalid out-of-range year or invalid DMY falls back safely to UNKNOWN.
    assert classify_date_expression("năm 1850").date_precision is DatePrecision.UNKNOWN
    assert classify_date_expression("năm 2200").date_precision is DatePrecision.UNKNOWN
    assert extract_timeline_events_from_text("   ", source_ref="user_message:empty") == ()

    # 2. Standalone "sắp hết hạn" and "không rõ ngày" extraction with exact spans.
    expiry_events = extract_timeline_events_from_text(
        "Hợp đồng của tôi sắp hết hạn; tôi không rõ ngày ký hợp đồng.",
        source_ref="user_message:m-edge",
    )
    assert [e.event_type for e in expiry_events] == [
        CaseEventType.CONTRACT_END,
        CaseEventType.CONTRACT_SIGNED,
    ]
    assert expiry_events[0].date_precision is DatePrecision.RELATIVE
    assert expiry_events[1].date_precision is DatePrecision.UNKNOWN

    # 3. Validation failures for blank date_value, ungrounded raw_expression, or bad EXACT date.
    with pytest.raises(ValidationError):
        _event(date_value="   ", date_precision=DatePrecision.UNKNOWN, span_text="   ")
    with pytest.raises(ValidationError):
        _event(raw_expression="   ")
    with pytest.raises(ValidationError):
        _event(raw_expression="01/01/2025", span_text="2025-01-01")
    with pytest.raises(ValidationError):
        _event(date_value="01/01/2025", date_precision=DatePrecision.EXACT, span_text="01/01/2025")
    with pytest.raises(ValidationError):
        _event(date_value="2026-02-30", date_precision=DatePrecision.EXACT, span_text="2026-02-30")

    # 4. Gate resolution covers ABSENT, INFERRED_NOT_ALLOWED, and MONTH conflict propagation.
    inferred_ev = _event(
        event_id="EVT-INF",
        event_type=CaseEventType.CONTRACT_START,
        assertion_mode=AssertionMode.INFERRED,
    )
    tl_inf = build_timeline_from_events([inferred_ev, inferred_ev])  # deduplicated
    assert len(tl_inf.events) == 1
    assert (
        resolve_calculator_date_for_event(tl_inf, CaseEventType.CONTRACT_START).reason
        is TimelineGateReason.INFERRED_NOT_ALLOWED
    )
    assert (
        resolve_calculator_date_for_event(tl_inf, CaseEventType.CONTRACT_END).reason
        is TimelineGateReason.ABSENT
    )

    m_start = _event(
        event_id="EVT-M1",
        event_type=CaseEventType.CONTRACT_START,
        date_value="tháng 03/2026",
        date_precision=DatePrecision.MONTH,
    )
    e_end = _event(
        event_id="EVT-M2",
        event_type=CaseEventType.CONTRACT_START,
        date_value="2026-04-10",
        source_ref="user_message:r2",
    )
    tl_conflict = build_timeline_from_events([m_start, e_end])
    assert (
        resolve_calculator_date_for_event(tl_conflict, CaseEventType.CONTRACT_START).reason
        is TimelineGateReason.CONFLICTING_VALUES
    )

    # 5. Quarter bounds distinguish Q2 vs Q3/Aug accurately, and non-temporal facts are skipped.
    q2_end = _event(
        event_id="EVT-Q2",
        event_type=CaseEventType.CONTRACT_END,
        date_value="quý 2/2026",
        date_precision=DatePrecision.YEAR,
    )
    aug_start = _event(
        event_id="EVT-AUG",
        event_type=CaseEventType.CONTRACT_START,
        date_value="2026-08-01",
    )
    tl_quarter = build_timeline_from_events([aug_start, q2_end])
    assert len(tl_quarter.conflicts) == 1
    assert tl_quarter.conflicts[0].conflict_kind is TemporalConflictKind.CONTRACT_END_BEFORE_START
    assert classify_date_expression("sau ngày nộp hồ sơ").date_precision is DatePrecision.UNKNOWN

    non_temporal_fact = CaseFact(
        fact_id="CF-NT",
        fact_key="CONTRACT_TYPE",
        fact_type="ENUM",
        raw_value="không xác định thời hạn",
        normalized_value="INDEFINITE",
        assertion_mode=AssertionMode.EXPLICIT,
        verification_status=VerificationStatus.UNVERIFIED,
        source_type=SourceType.USER_MESSAGE,
        source_ref="user_message:r1",
        source_span=SourceSpan(start_offset=0, end_offset=23, text="không xác định thời hạn"),
    )
    assert build_timeline_from_facts([non_temporal_fact]).events == ()

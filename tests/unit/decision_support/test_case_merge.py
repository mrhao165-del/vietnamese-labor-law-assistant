"""Offline unit tests for pure domain Week-9 Case Memory merge and conflict rules."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from pydantic import ValidationError

from vietnamese_labor_law_assistant.decision_support import case_merge
from vietnamese_labor_law_assistant.decision_support.case_merge import (
    CaseFactRevision,
    CaseMergeAction,
    CaseStatus,
    ExplicitFactCorrection,
    FactRevisionSourceType,
    FactRevisionVerificationStatus,
    IncomingCaseFact,
    canonical_value_identity,
    compute_active_revisions,
    merge_case_facts,
    merge_turn_intake,
    project_active_intake_result,
    summarize_conflict_groups,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.missing_facts import (
    MissingFactReason,
    detect_missing_facts,
)
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)


def _seq_ids():
    counter = 0

    def _next() -> str:
        nonlocal counter
        counter += 1
        return f"rev-{counter:03d}"

    return _next


def _incoming(
    *,
    fact_id: str = "CF-1",
    fact_key: str = "CONTRACT_TYPE",
    fact_type: str = "ENUM",
    raw_value: str = "không xác định thời hạn",
    normalized_value: NormalizedValue = "INDEFINITE",
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT,
    source_type: FactRevisionSourceType = FactRevisionSourceType.USER_MESSAGE,
    source_ref: str = "user_message:req-1",
) -> IncomingCaseFact:
    return IncomingCaseFact(
        fact_id=fact_id,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=raw_value,
        normalized_value=normalized_value,
        assertion_mode=assertion_mode,
        source_type=source_type,
        source_ref=source_ref,
        source_span=SourceSpan(start_offset=0, end_offset=len(raw_value), text=raw_value),
    )


def test_case_merge_module_has_zero_persistence_or_adapter_imports() -> None:
    source = inspect.getsource(case_merge)
    tree = ast.parse(source)
    forbidden = ("sqlalchemy", "alembic", "sqlite3", "fastapi", "api", "agent", "mcp")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden)
                assert ".api" not in alias.name
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not any(part in node.module.split(".") for part in forbidden)


def test_canonical_value_identity_separates_bool_from_int() -> None:
    assert canonical_value_identity(True) == ("bool", True)
    assert canonical_value_identity(1) == ("num", 1.0)
    assert canonical_value_identity(True) != canonical_value_identity(1)
    assert canonical_value_identity("  INDEFINITE ") == canonical_value_identity("indefinite")
    with pytest.raises(ValueError, match="finite"):
        canonical_value_identity(float("nan"))


def test_incoming_fact_and_correction_validation() -> None:
    assert CaseStatus.OPEN.value == "OPEN"
    with pytest.raises(ValidationError):
        _incoming(source_type=FactRevisionSourceType.USER_MESSAGE, source_ref="user_document:doc1")
    with pytest.raises(ValidationError):
        _incoming(source_type=FactRevisionSourceType.USER_DOCUMENT, source_ref="user_message:req-1")
    with pytest.raises(ValidationError):
        _incoming(raw_value="   ")
    with pytest.raises(ValidationError):
        _incoming(normalized_value="   ")
    with pytest.raises(ValidationError):
        _incoming(normalized_value=float("inf"))
    with pytest.raises(ValidationError):
        _incoming(
            fact_type="TEMPORAL_EXPRESSION", raw_value="cuối tháng", normalized_value="2026-03-31"
        )
    with pytest.raises(ValidationError):
        _incoming(fact_type="DATE", raw_value="01/03/2024", normalized_value="2024-03-01")
    with pytest.raises(ValidationError):
        ExplicitFactCorrection(
            fact_key="CONTRACT_TYPE",
            replacement=_incoming(
                fact_key="CONTRACT_START_DATE",
                fact_type="DATE",
                raw_value="2024-03-01",
                normalized_value="2024-03-01",
            ),
        )


def test_append_only_insert_duplicate_supersede_and_corroboration() -> None:
    ids = _seq_ids()
    now = lambda: "2026-12-07T00:00:00+00:00"  # noqa: E731
    f1 = _incoming(source_ref="user_message:req-1")
    m1 = merge_case_facts("case-1", (), [f1], id_factory=ids, now_factory=now)
    assert m1.entries[0].action is CaseMergeAction.INSERTED
    assert len(m1.new_revisions) == 1
    assert m1.active_revisions[0].revision_number == 1

    # Exact duplicate is skipped cleanly without extra revision.
    m_dup = merge_case_facts("case-1", m1.new_revisions, [f1], id_factory=ids, now_factory=now)
    assert m_dup.entries[0].action is CaseMergeAction.DUPLICATE_SKIPPED
    assert m_dup.new_revisions == ()

    # Same USER_MESSAGE source with new turn supersedes same fact_id staying UNVERIFIED.
    f2 = _incoming(fact_id="CF-99", raw_value="không xác định", source_ref="user_message:req-2")
    m2 = merge_case_facts("case-1", m1.new_revisions, [f2], id_factory=ids, now_factory=now)
    history = [*m1.new_revisions, *m2.new_revisions]
    assert m2.entries[0].action is CaseMergeAction.SUPERSEDED_SAME_VALUE
    assert m2.new_revisions[0].fact_id == "CF-1"
    assert m2.new_revisions[0].revision_number == 2
    assert m2.new_revisions[0].supersedes_revision_id == "rev-001"
    assert m2.new_revisions[0].verification_status is FactRevisionVerificationStatus.UNVERIFIED

    # Cross-source matching value from USER_DOCUMENT upgrades to CORROBORATED.
    f_doc = _incoming(
        fact_id="CF-doc",
        raw_value="hợp đồng lao động không xác định thời hạn",
        source_type=FactRevisionSourceType.USER_DOCUMENT,
        source_ref="user_document:doc1:p1",
    )
    m3 = merge_case_facts("case-1", history, [f_doc], id_factory=ids, now_factory=now)
    history.extend(m3.new_revisions)
    assert m3.entries[0].action is CaseMergeAction.CORROBORATED_CROSS_SOURCE
    assert m3.active_revisions[0].verification_status is FactRevisionVerificationStatus.CORROBORATED
    assert len(history) == 3

    # Subsequent USER_MESSAGE repetition retains CORROBORATED status via append.
    f3 = _incoming(
        fact_id="CF-3", raw_value="không xác định thời hạn.", source_ref="user_message:req-3"
    )
    m4 = merge_case_facts("case-1", history, [f3], id_factory=ids, now_factory=now)
    assert m4.active_revisions[0].verification_status is FactRevisionVerificationStatus.CORROBORATED


def test_conflict_detection_resolution_reopen_and_projection() -> None:
    ids = _seq_ids()
    now = lambda: "2026-12-07T00:00:00+00:00"  # noqa: E731
    f1 = _incoming(fact_id="CF-1", normalized_value="INDEFINITE", source_ref="user_message:req-1")
    f2 = _incoming(
        fact_id="CF-1",
        raw_value="hợp đồng 12 tháng",
        normalized_value="FIXED_TERM_12_TO_36_MONTHS",
        source_ref="user_message:req-2",
    )
    f3 = _incoming(
        fact_id="CF-1",
        raw_value="thử việc",
        normalized_value="PROBATION",
        source_ref="user_message:req-3",
    )

    m1 = merge_case_facts("case-2", (), [f1], id_factory=ids, now_factory=now)
    history: list[CaseFactRevision] = list(m1.new_revisions)

    # 2-way conflict appends companion DISPUTED row + new DISPUTED branch; never mutates rev-001.
    m2 = merge_case_facts("case-2", history, [f2], id_factory=ids, now_factory=now)
    history.extend(m2.new_revisions)
    assert m2.entries[0].action is CaseMergeAction.CONFLICT_DISPUTED
    assert len(m2.entries[0].companion_revision_ids) == 1
    assert len(m2.active_revisions) == 2
    assert len(m2.open_conflicts) == 1
    cg1 = m2.open_conflicts[0].conflict_group_id
    assert cg1 == "CG-CONTRACT_TYPE-001"
    # Collision mints CF-MEM-0001 instead of reusing CF-1 for the competing branch.
    assert {rev.fact_id for rev in m2.active_revisions} == {"CF-1", "CF-MEM-0001"}

    # MissingFactDetector immediately sees CONFLICTING_VALUES and blocks substantive rules.
    projected_conflict = project_active_intake_result(
        history, [CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)]
    )
    missing = detect_missing_facts(projected_conflict)
    assert missing.has_any_eligible_issue is False
    assert missing.missing_facts[0].reason is MissingFactReason.CONFLICTING_VALUES

    # 3rd distinct conflicting value joins open group CG-CONTRACT_TYPE-001.
    m3 = merge_case_facts("case-2", history, [f3], id_factory=ids, now_factory=now)
    history.extend(m3.new_revisions)
    assert len(m3.active_revisions) == 3
    assert len(m3.open_conflicts[0].distinct_values) == 3

    # Duplicate value on existing conflict branch supersedes that branch without opening new group.
    f2_repeat = _incoming(
        fact_id="CF-x",
        raw_value="12 tháng",
        normalized_value="FIXED_TERM_12_TO_36_MONTHS",
        source_ref="user_message:req-4",
    )
    m4 = merge_case_facts("case-2", history, [f2_repeat], id_factory=ids, now_factory=now)
    history.extend(m4.new_revisions)
    assert len(compute_active_revisions(history)) == 3

    # Targeted explicit correction with wrong group or revision fails closed.
    with pytest.raises(ValueError, match="open conflict_group_id"):
        merge_case_facts(
            "case-2",
            history,
            [f1],
            explicit_correction=True,
            target_conflict_group_id="CG-MISSING-999",
            id_factory=ids,
            now_factory=now,
        )
    with pytest.raises(ValueError, match="active revision"):
        merge_case_facts(
            "case-2",
            history,
            [f1],
            explicit_correction=True,
            target_supersedes_revision_id="rev-missing",
            id_factory=ids,
            now_factory=now,
        )

    # Explicit correction resolves CG-CONTRACT_TYPE-001 even when selecting an earlier value.
    f_resolve = _incoming(
        fact_id="CF-fix",
        normalized_value="INDEFINITE",
        source_ref="user_message:req-5",
    )
    m5 = merge_case_facts(
        "case-2",
        history,
        [f_resolve],
        explicit_correction=True,
        target_conflict_group_id=cg1,
        id_factory=ids,
        now_factory=now,
    )
    history.extend(m5.new_revisions)
    assert m5.open_conflicts == ()
    assert len(m5.active_revisions) == 1
    assert m5.active_revisions[0].normalized_value == "INDEFINITE"

    # Subsequent conflict gets fresh CG-CONTRACT_TYPE-002.
    m6 = merge_case_facts(
        "case-2",
        history,
        [
            _incoming(
                raw_value="6 tháng", normalized_value="FIXED_TERM", source_ref="user_message:req-6"
            )
        ],
        id_factory=ids,
        now_factory=now,
    )
    history.extend(m6.new_revisions)
    assert m6.open_conflicts[0].conflict_group_id == "CG-CONTRACT_TYPE-002"
    groups = summarize_conflict_groups(history)
    assert [g.conflict_group_id for g in groups] == ["CG-CONTRACT_TYPE-001", "CG-CONTRACT_TYPE-002"]
    assert groups[0].resolved is True and groups[0].resolved_by_revision_id is not None
    assert groups[1].resolved is False


def test_merge_turn_intake_and_projection_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    f1 = _incoming(source_ref="user_message:t1")
    seed = merge_case_facts("case-3", (), [f1])
    base_intake = project_active_intake_result(
        seed.new_revisions, [CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)]
    )
    turn_fact = _incoming(
        fact_id="CF-1",
        fact_key="CONTRACT_START_DATE",
        fact_type="DATE",
        raw_value="2024-03-01",
        normalized_value="2024-03-01",
        source_ref="user_message:t2",
    )
    t2_seed = merge_case_facts("case-3", (), [turn_fact])
    turn_intake = project_active_intake_result(
        t2_seed.new_revisions,
        [CandidateIssue(issue_code=IssueCode.CONTRACT_TERM)],
    )
    merged = merge_turn_intake(base_intake.facts, base_intake.candidate_issues, turn_intake)
    assert isinstance(merged, CaseIntakeResult)
    assert len(merged.facts) == 2
    assert {f.fact_id for f in merged.facts} == {"CF-1", "CF-MEM-0001"}
    assert [i.issue_code for i in merged.candidate_issues] == [IssueCode.CONTRACT_TERM]

    with pytest.raises(ValueError, match="blank"):
        merge_case_facts("  ", (), [])
    with pytest.raises(ValueError, match="explicit_correction"):
        merge_case_facts("c", (), [], explicit_correction=True)
    monkeypatch.setattr(case_merge, "_MAX_CANDIDATE_ISSUES", 1)
    with pytest.raises(ValueError, match="exceed 1"):
        project_active_intake_result(
            (),
            [
                CandidateIssue(issue_code=IssueCode.CONTRACT_TERM),
                CandidateIssue(issue_code=IssueCode.EMPLOYEE_UNILATERAL_TERMINATION),
            ],
        )


def test_project_rejects_over_fifty_facts(tmp_path: Path) -> None:
    del tmp_path
    many = [
        _incoming(
            fact_id=f"CF-{idx}",
            fact_key=f"EXTRA_KEY_{idx}",
            raw_value=f"val-{idx}",
            normalized_value=f"val-{idx}",
            source_ref="user_message:many",
        )
        for idx in range(51)
    ]
    res = merge_case_facts("c51", (), many)
    with pytest.raises(ValueError, match="exceed 50"):
        project_active_intake_result(res.active_revisions, ())

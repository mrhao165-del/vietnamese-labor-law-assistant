"""Pure, append-only Week-9 Case Memory merge, conflict, and projection rules."""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vietnamese_labor_law_assistant.decision_support.enums import (
    AssertionMode,
    SourceType,
    VerificationStatus,
)
from vietnamese_labor_law_assistant.decision_support.issues import IssueCode
from vietnamese_labor_law_assistant.decision_support.models import (
    CandidateIssue,
    CaseFact,
    CaseIntakeResult,
    NormalizedValue,
    SourceSpan,
)

_EXACT_ISO_DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
_USER_MESSAGE_REF_PATTERN = re.compile(r"^user_message:[A-Za-z0-9_-]{1,80}$")
_USER_DOCUMENT_REF_PATTERN = re.compile(r"^user_document:[A-Za-z0-9_.:-]{1,120}$")
_CONFLICT_GROUP_PREFIX_PATTERN = re.compile(r"^CG-[A-Z][A-Z0-9_]{0,79}-(\d+)$")
_MAX_INTAKE_FACTS = 50
_MAX_CANDIDATE_ISSUES = 2


class CaseStatus(StrEnum):
    """Lifecycle states of one persistent Case Memory record."""

    OPEN = "OPEN"
    CLARIFYING = "CLARIFYING"
    ANALYZED = "ANALYZED"
    ARCHIVED = "ARCHIVED"


class FactRevisionVerificationStatus(StrEnum):
    """Append-only verification states stored per fact revision in Case Memory."""

    UNVERIFIED = "UNVERIFIED"
    CORROBORATED = "CORROBORATED"
    DISPUTED = "DISPUTED"


class FactRevisionSourceType(StrEnum):
    """Supported provenance sources carried in persistent fact revisions."""

    USER_MESSAGE = "USER_MESSAGE"
    USER_DOCUMENT = "USER_DOCUMENT"


class CaseMergeAction(StrEnum):
    """Outcome action recorded for each incoming fact during append-only merge."""

    INSERTED = "INSERTED"
    SUPERSEDED_SAME_VALUE = "SUPERSEDED_SAME_VALUE"
    CORROBORATED_CROSS_SOURCE = "CORROBORATED_CROSS_SOURCE"
    CONFLICT_DISPUTED = "CONFLICT_DISPUTED"
    EXPLICIT_CORRECTION = "EXPLICIT_CORRECTION"
    DUPLICATE_SKIPPED = "DUPLICATE_SKIPPED"


class _StrictCaseMergeModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _default_id() -> str:
    return str(uuid.uuid4())


def _default_now() -> str:
    return datetime.now(UTC).isoformat()


def _validate_finite_and_non_blank_value(value: NormalizedValue) -> NormalizedValue:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("normalized_value float must be finite")
    if isinstance(value, str) and not value.strip():
        raise ValueError("normalized_value string must not be blank")
    return value


def _validate_fact_grounding(
    *,
    fact_type: str,
    raw_value: str,
    normalized_value: NormalizedValue,
    source_type: FactRevisionSourceType,
    source_ref: str,
    source_span: SourceSpan,
) -> None:
    if source_type is FactRevisionSourceType.USER_MESSAGE:
        if not _USER_MESSAGE_REF_PATTERN.fullmatch(source_ref):
            raise ValueError("USER_MESSAGE revision requires user_message:<id> source_ref")
    elif not _USER_DOCUMENT_REF_PATTERN.fullmatch(source_ref):
        raise ValueError("USER_DOCUMENT revision requires user_document:<id> source_ref")

    if raw_value not in source_span.text:
        raise ValueError("raw_value must occur in the cited source span")
    if fact_type == "TEMPORAL_EXPRESSION" and normalized_value != raw_value:
        raise ValueError("temporal expressions must preserve their non-exact raw value")
    if (
        isinstance(normalized_value, str)
        and _EXACT_ISO_DATE_PATTERN.fullmatch(normalized_value)
        and normalized_value not in raw_value
    ):
        raise ValueError("exact normalized dates must occur literally in the raw value")


class IncomingCaseFact(_StrictCaseMergeModel):
    """One validated, source-grounded fact ready to be appended into Case Memory."""

    fact_id: str = Field(pattern=r"^CF-[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    fact_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    fact_type: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    raw_value: str = Field(min_length=1, max_length=2000)
    normalized_value: NormalizedValue
    assertion_mode: AssertionMode
    source_type: FactRevisionSourceType = FactRevisionSourceType.USER_MESSAGE
    source_ref: str = Field(min_length=1, max_length=140)
    source_span: SourceSpan

    @field_validator("raw_value")
    @classmethod
    def raw_value_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("raw_value must not be blank")
        return value

    @field_validator("normalized_value")
    @classmethod
    def normalized_value_must_be_valid(cls, value: NormalizedValue) -> NormalizedValue:
        return _validate_finite_and_non_blank_value(value)

    @model_validator(mode="after")
    def validate_grounding(self) -> IncomingCaseFact:
        _validate_fact_grounding(
            fact_type=self.fact_type,
            raw_value=self.raw_value,
            normalized_value=self.normalized_value,
            source_type=self.source_type,
            source_ref=self.source_ref,
            source_span=self.source_span,
        )
        return self

    @classmethod
    def from_case_fact(cls, fact: CaseFact) -> IncomingCaseFact:
        """Adapt an intake CaseFact without altering Week-2 verification vocabulary."""
        return cls(
            fact_id=fact.fact_id,
            fact_key=fact.fact_key,
            fact_type=fact.fact_type,
            raw_value=fact.raw_value,
            normalized_value=fact.normalized_value,
            assertion_mode=fact.assertion_mode,
            source_type=FactRevisionSourceType(fact.source_type.value),
            source_ref=fact.source_ref,
            source_span=fact.source_span,
        )


class CaseFactRevision(_StrictCaseMergeModel):
    """One immutable append-only row from ``case_fact_revisions``."""

    revision_id: str = Field(min_length=1, max_length=80)
    case_id: str = Field(min_length=1, max_length=80)
    fact_id: str = Field(pattern=r"^CF-[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    revision_number: int = Field(ge=1)
    fact_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    fact_type: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    raw_value: str = Field(min_length=1, max_length=2000)
    normalized_value: NormalizedValue
    assertion_mode: AssertionMode
    verification_status: FactRevisionVerificationStatus
    source_type: FactRevisionSourceType
    source_ref: str = Field(min_length=1, max_length=140)
    source_span: SourceSpan
    supersedes_revision_id: str | None = Field(default=None, min_length=1, max_length=80)
    conflict_group_id: str | None = Field(default=None, min_length=1, max_length=120)
    created_at: str = Field(min_length=1, max_length=64)

    @field_validator("normalized_value")
    @classmethod
    def normalized_value_must_be_valid(cls, value: NormalizedValue) -> NormalizedValue:
        return _validate_finite_and_non_blank_value(value)

    @model_validator(mode="after")
    def validate_grounding(self) -> CaseFactRevision:
        _validate_fact_grounding(
            fact_type=self.fact_type,
            raw_value=self.raw_value,
            normalized_value=self.normalized_value,
            source_type=self.source_type,
            source_ref=self.source_ref,
            source_span=self.source_span,
        )
        return self


class ExplicitFactCorrection(_StrictCaseMergeModel):
    """Explicit user/reviewer correction targeting an existing fact or open conflict group."""

    fact_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    replacement: IncomingCaseFact
    supersedes_revision_id: str | None = Field(default=None, min_length=1, max_length=80)
    conflict_group_id: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def validate_matching_fact_key(self) -> ExplicitFactCorrection:
        if self.replacement.fact_key != self.fact_key:
            raise ValueError("replacement fact_key must match ExplicitFactCorrection.fact_key")
        return self


class FactConflictGroup(_StrictCaseMergeModel):
    """Summary of one conflict group across append-only revisions."""

    conflict_group_id: str = Field(min_length=1, max_length=120)
    fact_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    revisions: tuple[CaseFactRevision, ...] = Field(min_length=1)
    distinct_values: tuple[NormalizedValue, ...] = Field(min_length=1)
    resolved: bool
    resolved_by_revision_id: str | None = None


class CaseMergeEntry(_StrictCaseMergeModel):
    """Per-input audit record emitted by ``merge_case_facts``."""

    action: CaseMergeAction
    fact_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    revision: CaseFactRevision | None = None
    companion_revision_ids: tuple[str, ...] = ()


class CaseMergeResult(_StrictCaseMergeModel):
    """Pure output of merging incoming facts into append-only revision history."""

    case_id: str = Field(min_length=1, max_length=80)
    new_revisions: tuple[CaseFactRevision, ...] = ()
    entries: tuple[CaseMergeEntry, ...] = ()
    active_revisions: tuple[CaseFactRevision, ...] = ()
    open_conflicts: tuple[FactConflictGroup, ...] = ()
    total_revisions_after: int = Field(ge=0)


def canonical_value_identity(value: NormalizedValue) -> tuple[str, object]:
    """Compare normalized values with ``bool`` strictly separated from ``int``/``float``."""
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("normalized_value float must be finite")
        return ("num", float(value))
    return ("str", value.strip().casefold())


def _resolved_group_cutoff_indices(revisions: Sequence[CaseFactRevision]) -> dict[str, int]:
    """Map conflict_group_id -> latest index of a non-DISPUTED revision that closes it."""
    cutoffs: dict[str, int] = {}
    for index, rev in enumerate(revisions):
        if (
            rev.conflict_group_id is not None
            and rev.verification_status is not FactRevisionVerificationStatus.DISPUTED
        ):
            cutoffs[rev.conflict_group_id] = index
    return cutoffs


def compute_active_revisions(
    revisions: Sequence[CaseFactRevision],
) -> tuple[CaseFactRevision, ...]:
    """Compute currently active leaf revisions without mutating history."""
    superseded_ids = {
        rev.supersedes_revision_id for rev in revisions if rev.supersedes_revision_id is not None
    }
    group_cutoffs = _resolved_group_cutoff_indices(revisions)
    active: list[CaseFactRevision] = []
    for index, rev in enumerate(revisions):
        if rev.revision_id in superseded_ids:
            continue
        if (
            rev.verification_status is FactRevisionVerificationStatus.DISPUTED
            and rev.conflict_group_id is not None
            and group_cutoffs.get(rev.conflict_group_id, -1) > index
        ):
            continue
        active.append(rev)
    return tuple(active)


def summarize_conflict_groups(
    revisions: Sequence[CaseFactRevision],
) -> tuple[FactConflictGroup, ...]:
    """Summarize all open and resolved conflict groups in chronological order."""
    disputed_superseded_ids = {
        rev.supersedes_revision_id
        for rev in revisions
        if rev.supersedes_revision_id is not None
        and rev.verification_status is FactRevisionVerificationStatus.DISPUTED
    }
    group_cutoffs = _resolved_group_cutoff_indices(revisions)
    grouped: dict[str, list[CaseFactRevision]] = {}
    for rev in revisions:
        if (
            rev.verification_status is FactRevisionVerificationStatus.DISPUTED
            and rev.conflict_group_id is not None
        ):
            if rev.revision_id in disputed_superseded_ids:
                continue
            grouped.setdefault(rev.conflict_group_id, []).append(rev)

    summaries: list[FactConflictGroup] = []
    for group_id, group_revs in grouped.items():
        distinct_values: list[NormalizedValue] = []
        seen_identities: set[tuple[str, object]] = set()
        for rev in group_revs:
            ident = canonical_value_identity(rev.normalized_value)
            if ident not in seen_identities:
                seen_identities.add(ident)
                distinct_values.append(rev.normalized_value)
        resolved_index = group_cutoffs.get(group_id, -1)
        resolved_by = revisions[resolved_index].revision_id if resolved_index >= 0 else None
        summaries.append(
            FactConflictGroup(
                conflict_group_id=group_id,
                fact_key=group_revs[0].fact_key,
                revisions=tuple(group_revs),
                distinct_values=tuple(distinct_values),
                resolved=resolved_by is not None,
                resolved_by_revision_id=resolved_by,
            )
        )
    return tuple(summaries)


def _coerce_incoming(fact: CaseFact | IncomingCaseFact) -> IncomingCaseFact:
    if isinstance(fact, CaseFact):
        return IncomingCaseFact.from_case_fact(fact)
    return IncomingCaseFact.model_validate(fact)


def _same_representation(existing: CaseFactRevision, incoming: IncomingCaseFact) -> bool:
    return (
        existing.fact_key == incoming.fact_key
        and existing.fact_type == incoming.fact_type
        and existing.raw_value == incoming.raw_value
        and existing.source_type is incoming.source_type
        and existing.source_ref == incoming.source_ref
        and existing.source_span == incoming.source_span
        and canonical_value_identity(existing.normalized_value)
        == canonical_value_identity(incoming.normalized_value)
    )


def _next_conflict_group_id(existing: Sequence[CaseFactRevision], fact_key: str) -> str:
    prefix = f"CG-{fact_key}-"
    highest = 0
    for rev in existing:
        if rev.conflict_group_id and rev.conflict_group_id.startswith(prefix):
            match = _CONFLICT_GROUP_PREFIX_PATTERN.fullmatch(rev.conflict_group_id)
            if match:
                highest = max(highest, int(match.group(1)))
    suffix = f"-{highest + 1:03d}"
    key_prefix = f"CG-{fact_key}"[: 120 - len(suffix)]
    return f"{key_prefix}{suffix}"


def _allocate_fact_id(
    preferred_fact_id: str,
    target_existing_fact_id: str | None,
    used_fact_ids: set[str],
    counter_state: list[int],
) -> str:
    if target_existing_fact_id is not None:
        return target_existing_fact_id
    if preferred_fact_id not in used_fact_ids:
        used_fact_ids.add(preferred_fact_id)
        return preferred_fact_id
    while True:
        counter_state[0] += 1
        candidate = f"CF-MEM-{counter_state[0]:04d}"
        if candidate not in used_fact_ids:
            used_fact_ids.add(candidate)
            return candidate


def _build_revision(
    *,
    case_id: str,
    fact_id: str,
    revision_number: int,
    fact_key: str,
    fact_type: str,
    raw_value: str,
    normalized_value: NormalizedValue,
    assertion_mode: AssertionMode,
    verification_status: FactRevisionVerificationStatus,
    source_type: FactRevisionSourceType,
    source_ref: str,
    source_span: SourceSpan,
    supersedes_revision_id: str | None,
    conflict_group_id: str | None,
    id_gen: Callable[[], str],
    now_gen: Callable[[], str],
) -> CaseFactRevision:
    return CaseFactRevision(
        revision_id=id_gen(),
        case_id=case_id,
        fact_id=fact_id,
        revision_number=revision_number,
        fact_key=fact_key,
        fact_type=fact_type,
        raw_value=raw_value,
        normalized_value=normalized_value,
        assertion_mode=assertion_mode,
        verification_status=verification_status,
        source_type=source_type,
        source_ref=source_ref,
        source_span=source_span,
        supersedes_revision_id=supersedes_revision_id,
        conflict_group_id=conflict_group_id,
        created_at=now_gen(),
    )


def _apply_explicit_correction(
    *,
    case_id: str,
    incoming: IncomingCaseFact,
    timeline: list[CaseFactRevision],
    active_for_key: Sequence[CaseFactRevision],
    target_supersedes_revision_id: str | None,
    target_conflict_group_id: str | None,
    used_fact_ids: set[str],
    max_rev_by_fact_id: dict[str, int],
    mem_counter: list[int],
    id_gen: Callable[[], str],
    now_gen: Callable[[], str],
) -> CaseFactRevision:
    open_disputed = [
        rev
        for rev in active_for_key
        if rev.verification_status is FactRevisionVerificationStatus.DISPUTED
        and rev.conflict_group_id is not None
    ]
    resolved_group_id: str | None = None
    if target_conflict_group_id is not None:
        matching_group = [
            rev for rev in open_disputed if rev.conflict_group_id == target_conflict_group_id
        ]
        if not matching_group:
            raise ValueError(
                f"open conflict_group_id {target_conflict_group_id!r} not found "
                f"for {incoming.fact_key}"
            )
        resolved_group_id = target_conflict_group_id
    elif open_disputed:
        resolved_group_id = open_disputed[-1].conflict_group_id

    anchor: CaseFactRevision | None = None
    if target_supersedes_revision_id is not None:
        anchor = next(
            (rev for rev in active_for_key if rev.revision_id == target_supersedes_revision_id),
            None,
        )
        if anchor is None:
            raise ValueError(
                f"active revision {target_supersedes_revision_id!r} not found "
                f"for {incoming.fact_key}"
            )
    elif resolved_group_id is not None:
        group_revs = [rev for rev in open_disputed if rev.conflict_group_id == resolved_group_id]
        anchor = group_revs[-1] if group_revs else active_for_key[-1]
    elif active_for_key:
        anchor = active_for_key[-1]

    fact_id = _allocate_fact_id(
        incoming.fact_id,
        anchor.fact_id if anchor is not None else None,
        used_fact_ids,
        mem_counter,
    )
    revision_number = max_rev_by_fact_id.get(fact_id, 0) + 1
    max_rev_by_fact_id[fact_id] = revision_number
    rev = _build_revision(
        case_id=case_id,
        fact_id=fact_id,
        revision_number=revision_number,
        fact_key=incoming.fact_key,
        fact_type=incoming.fact_type,
        raw_value=incoming.raw_value,
        normalized_value=incoming.normalized_value,
        assertion_mode=incoming.assertion_mode,
        verification_status=FactRevisionVerificationStatus.UNVERIFIED,
        source_type=incoming.source_type,
        source_ref=incoming.source_ref,
        source_span=incoming.source_span,
        supersedes_revision_id=anchor.revision_id if anchor is not None else None,
        conflict_group_id=resolved_group_id,
        id_gen=id_gen,
        now_gen=now_gen,
    )
    timeline.append(rev)
    return rev


def merge_case_facts(
    case_id: str,
    existing_revisions: Sequence[CaseFactRevision],
    incoming_facts: Sequence[CaseFact | IncomingCaseFact],
    *,
    explicit_correction: bool = False,
    target_supersedes_revision_id: str | None = None,
    target_conflict_group_id: str | None = None,
    id_factory: Callable[[], str] | None = None,
    now_factory: Callable[[], str] | None = None,
) -> CaseMergeResult:
    """Append incoming facts using immutable revision history and conflict preservation."""
    if not case_id.strip():
        raise ValueError("case_id must not be blank")
    if explicit_correction:
        if not incoming_facts:
            raise ValueError("explicit_correction requires at least one replacement fact")
        if (
            target_supersedes_revision_id is not None or target_conflict_group_id is not None
        ) and len(incoming_facts) != 1:
            raise ValueError("targeted explicit_correction requires exactly one replacement fact")

    id_gen = _default_id if id_factory is None else id_factory
    now_gen = _default_now if now_factory is None else now_factory

    timeline = list(existing_revisions)
    used_fact_ids = {rev.fact_id for rev in timeline}
    max_rev_by_fact_id: dict[str, int] = {}
    for rev in timeline:
        max_rev_by_fact_id[rev.fact_id] = max(
            max_rev_by_fact_id.get(rev.fact_id, 0), rev.revision_number
        )
    mem_counter = [0]
    new_revisions: list[CaseFactRevision] = []
    entries: list[CaseMergeEntry] = []

    for raw_fact in incoming_facts:
        incoming = _coerce_incoming(raw_fact)
        active = compute_active_revisions(timeline)
        active_for_key = [rev for rev in active if rev.fact_key == incoming.fact_key]

        if explicit_correction:
            rev = _apply_explicit_correction(
                case_id=case_id,
                incoming=incoming,
                timeline=timeline,
                active_for_key=active_for_key,
                target_supersedes_revision_id=target_supersedes_revision_id,
                target_conflict_group_id=target_conflict_group_id,
                used_fact_ids=used_fact_ids,
                max_rev_by_fact_id=max_rev_by_fact_id,
                mem_counter=mem_counter,
                id_gen=id_gen,
                now_gen=now_gen,
            )
            new_revisions.append(rev)
            entries.append(
                CaseMergeEntry(
                    action=CaseMergeAction.EXPLICIT_CORRECTION,
                    fact_key=incoming.fact_key,
                    revision=rev,
                )
            )
            continue

        if any(_same_representation(rev, incoming) for rev in active_for_key):
            entries.append(
                CaseMergeEntry(
                    action=CaseMergeAction.DUPLICATE_SKIPPED,
                    fact_key=incoming.fact_key,
                )
            )
            continue

        if not active_for_key:
            fact_id = _allocate_fact_id(incoming.fact_id, None, used_fact_ids, mem_counter)
            rev_num = max_rev_by_fact_id.get(fact_id, 0) + 1
            max_rev_by_fact_id[fact_id] = rev_num
            rev = _build_revision(
                case_id=case_id,
                fact_id=fact_id,
                revision_number=rev_num,
                fact_key=incoming.fact_key,
                fact_type=incoming.fact_type,
                raw_value=incoming.raw_value,
                normalized_value=incoming.normalized_value,
                assertion_mode=incoming.assertion_mode,
                verification_status=FactRevisionVerificationStatus.UNVERIFIED,
                source_type=incoming.source_type,
                source_ref=incoming.source_ref,
                source_span=incoming.source_span,
                supersedes_revision_id=None,
                conflict_group_id=None,
                id_gen=id_gen,
                now_gen=now_gen,
            )
            timeline.append(rev)
            new_revisions.append(rev)
            entries.append(
                CaseMergeEntry(
                    action=CaseMergeAction.INSERTED,
                    fact_key=incoming.fact_key,
                    revision=rev,
                )
            )
            continue

        incoming_ident = canonical_value_identity(incoming.normalized_value)
        open_disputed = [
            rev
            for rev in active_for_key
            if rev.verification_status is FactRevisionVerificationStatus.DISPUTED
        ]

        if not open_disputed:
            anchor = active_for_key[-1]
            anchor_ident = canonical_value_identity(anchor.normalized_value)
            if incoming_ident == anchor_ident:
                if (
                    incoming.source_type is not anchor.source_type
                    or anchor.verification_status is FactRevisionVerificationStatus.CORROBORATED
                ):
                    next_status = FactRevisionVerificationStatus.CORROBORATED
                    action = (
                        CaseMergeAction.CORROBORATED_CROSS_SOURCE
                        if anchor.verification_status
                        is not FactRevisionVerificationStatus.CORROBORATED
                        else CaseMergeAction.SUPERSEDED_SAME_VALUE
                    )
                else:
                    next_status = anchor.verification_status
                    action = CaseMergeAction.SUPERSEDED_SAME_VALUE

                rev_num = max_rev_by_fact_id.get(anchor.fact_id, 0) + 1
                max_rev_by_fact_id[anchor.fact_id] = rev_num
                rev = _build_revision(
                    case_id=case_id,
                    fact_id=anchor.fact_id,
                    revision_number=rev_num,
                    fact_key=incoming.fact_key,
                    fact_type=incoming.fact_type,
                    raw_value=incoming.raw_value,
                    normalized_value=incoming.normalized_value,
                    assertion_mode=incoming.assertion_mode,
                    verification_status=next_status,
                    source_type=incoming.source_type,
                    source_ref=incoming.source_ref,
                    source_span=incoming.source_span,
                    supersedes_revision_id=anchor.revision_id,
                    conflict_group_id=None,
                    id_gen=id_gen,
                    now_gen=now_gen,
                )
                timeline.append(rev)
                new_revisions.append(rev)
                entries.append(
                    CaseMergeEntry(action=action, fact_key=incoming.fact_key, revision=rev)
                )
                continue

            group_id = _next_conflict_group_id(timeline, incoming.fact_key)
            companion_ids: list[str] = []
            for old in active_for_key:
                comp_num = max_rev_by_fact_id.get(old.fact_id, 0) + 1
                max_rev_by_fact_id[old.fact_id] = comp_num
                companion = _build_revision(
                    case_id=case_id,
                    fact_id=old.fact_id,
                    revision_number=comp_num,
                    fact_key=old.fact_key,
                    fact_type=old.fact_type,
                    raw_value=old.raw_value,
                    normalized_value=old.normalized_value,
                    assertion_mode=old.assertion_mode,
                    verification_status=FactRevisionVerificationStatus.DISPUTED,
                    source_type=old.source_type,
                    source_ref=old.source_ref,
                    source_span=old.source_span,
                    supersedes_revision_id=old.revision_id,
                    conflict_group_id=group_id,
                    id_gen=id_gen,
                    now_gen=now_gen,
                )
                timeline.append(companion)
                new_revisions.append(companion)
                companion_ids.append(companion.revision_id)

            new_fact_id = _allocate_fact_id(incoming.fact_id, None, used_fact_ids, mem_counter)
            inc_num = max_rev_by_fact_id.get(new_fact_id, 0) + 1
            max_rev_by_fact_id[new_fact_id] = inc_num
            disputed_rev = _build_revision(
                case_id=case_id,
                fact_id=new_fact_id,
                revision_number=inc_num,
                fact_key=incoming.fact_key,
                fact_type=incoming.fact_type,
                raw_value=incoming.raw_value,
                normalized_value=incoming.normalized_value,
                assertion_mode=incoming.assertion_mode,
                verification_status=FactRevisionVerificationStatus.DISPUTED,
                source_type=incoming.source_type,
                source_ref=incoming.source_ref,
                source_span=incoming.source_span,
                supersedes_revision_id=None,
                conflict_group_id=group_id,
                id_gen=id_gen,
                now_gen=now_gen,
            )
            timeline.append(disputed_rev)
            new_revisions.append(disputed_rev)
            entries.append(
                CaseMergeEntry(
                    action=CaseMergeAction.CONFLICT_DISPUTED,
                    fact_key=incoming.fact_key,
                    revision=disputed_rev,
                    companion_revision_ids=tuple(companion_ids),
                )
            )
            continue

        group_id = open_disputed[-1].conflict_group_id or _next_conflict_group_id(
            timeline, incoming.fact_key
        )
        matching_branch = [
            rev
            for rev in active_for_key
            if canonical_value_identity(rev.normalized_value) == incoming_ident
        ]
        anchor_branch = matching_branch[-1] if matching_branch else None
        branch_fact_id = _allocate_fact_id(
            incoming.fact_id,
            anchor_branch.fact_id if anchor_branch is not None else None,
            used_fact_ids,
            mem_counter,
        )
        branch_rev_num = max_rev_by_fact_id.get(branch_fact_id, 0) + 1
        max_rev_by_fact_id[branch_fact_id] = branch_rev_num
        disputed_rev = _build_revision(
            case_id=case_id,
            fact_id=branch_fact_id,
            revision_number=branch_rev_num,
            fact_key=incoming.fact_key,
            fact_type=incoming.fact_type,
            raw_value=incoming.raw_value,
            normalized_value=incoming.normalized_value,
            assertion_mode=incoming.assertion_mode,
            verification_status=FactRevisionVerificationStatus.DISPUTED,
            source_type=incoming.source_type,
            source_ref=incoming.source_ref,
            source_span=incoming.source_span,
            supersedes_revision_id=anchor_branch.revision_id if anchor_branch else None,
            conflict_group_id=group_id,
            id_gen=id_gen,
            now_gen=now_gen,
        )
        timeline.append(disputed_rev)
        new_revisions.append(disputed_rev)
        entries.append(
            CaseMergeEntry(
                action=CaseMergeAction.CONFLICT_DISPUTED,
                fact_key=incoming.fact_key,
                revision=disputed_rev,
            )
        )

    final_active = compute_active_revisions(timeline)
    open_conflicts = tuple(
        group for group in summarize_conflict_groups(timeline) if not group.resolved
    )
    return CaseMergeResult(
        case_id=case_id,
        new_revisions=tuple(new_revisions),
        entries=tuple(entries),
        active_revisions=final_active,
        open_conflicts=open_conflicts,
        total_revisions_after=len(timeline),
    )


def project_active_intake_result(
    revisions: Sequence[CaseFactRevision],
    candidate_issues: Sequence[CandidateIssue],
) -> CaseIntakeResult:
    """Project active USER_MESSAGE revisions and deduplicated issues into ``CaseIntakeResult``."""
    active = compute_active_revisions(revisions)
    projected_facts: list[CaseFact] = []
    for rev in active:
        if rev.source_type is not FactRevisionSourceType.USER_MESSAGE:
            continue
        projected_facts.append(
            CaseFact(
                fact_id=rev.fact_id,
                fact_key=rev.fact_key,
                fact_type=rev.fact_type,
                raw_value=rev.raw_value,
                normalized_value=rev.normalized_value,
                assertion_mode=rev.assertion_mode,
                verification_status=VerificationStatus.UNVERIFIED,
                source_type=SourceType.USER_MESSAGE,
                source_ref=rev.source_ref,
                source_span=rev.source_span,
            )
        )
    if len(projected_facts) > _MAX_INTAKE_FACTS:
        raise ValueError(
            f"projected active facts ({len(projected_facts)}) exceed {_MAX_INTAKE_FACTS}"
        )

    dedup_issues: list[CandidateIssue] = []
    seen_codes: set[IssueCode] = set()
    for candidate in candidate_issues:
        if candidate.issue_code not in seen_codes:
            seen_codes.add(candidate.issue_code)
            dedup_issues.append(candidate)
    if len(dedup_issues) > _MAX_CANDIDATE_ISSUES:
        raise ValueError(f"candidate issues ({len(dedup_issues)}) exceed {_MAX_CANDIDATE_ISSUES}")

    return CaseIntakeResult(facts=projected_facts, candidate_issues=dedup_issues)


def merge_turn_intake(
    prior_facts: Sequence[CaseFact],
    prior_candidate_issues: Sequence[CandidateIssue],
    turn_intake: CaseIntakeResult,
    *,
    case_id: str = "ephemeral",
) -> CaseIntakeResult:
    """Deterministically merge prior CaseFacts + new turn CaseIntakeResult via append-only rules."""
    seed_merge = merge_case_facts(case_id, (), prior_facts)
    combined_merge = merge_case_facts(case_id, seed_merge.new_revisions, turn_intake.facts)
    return project_active_intake_result(
        combined_merge.active_revisions,
        [*prior_candidate_issues, *turn_intake.candidate_issues],
    )

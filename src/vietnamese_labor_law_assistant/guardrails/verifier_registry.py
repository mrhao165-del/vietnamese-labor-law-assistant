"""ClaimVerifierRegistry and trust-isolated verifiers for Week-7 Guardrail v2."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from .citation_parser import extract_numeric_tokens, parse_citations
from .claim_kinds import (
    ClaimConclusionStrength,
    ClaimKind,
    GuardrailV2ReasonCode,
    TypedClaim,
)
from .enums import ReasonCode, VerificationStatus
from .models import AtomicClaim, EvidenceContext, LegalReference
from .provenance import (
    LOW_QUALITY_DOCUMENT_EXTRACTIONS,
    CalculatorRef,
    CanonicalLawRef,
    DecisionRuleRef,
    DocumentExtractionQuality,
    ProvenanceRef,
    ProvenanceTrustDomain,
    ProvenanceValidationIssue,
    UserDocumentRef,
    UserMessageRef,
    provenance_trust_domain,
)
from .service import CitationGuardrailService

LOCKED_LOWER_SEMANTIC_THRESHOLD = 0.35
LOCKED_HIGH_SEMANTIC_THRESHOLD = 0.75

ALLOWED_BOUNDED_ACTION_CATEGORIES: frozenset[str] = frozenset(
    {
        "GATHER_EVIDENCE",
        "VERIFY_CONTRACT",
        "VERIFY_TIMELINE",
        "CONSULT_COUNSEL",
        "CONTACT_LABOR_AUTHORITY",
        "DOCUMENT_COMMUNICATION",
        "PREPARE_NOTICE",
    }
)

_SAFE_UNVERIFIED_NEGATIONS: tuple[str, ...] = (
    "chưa được xác minh",
    "chưa xác minh",
    "chưa được kiểm chứng",
    "không phải là sự thật pháp lý",
    "không khẳng định là đã xác minh",
)

_UNVERIFIED_CLAIMED_VERIFIED_RE = re.compile(
    r"\b(?:đã\s+(?:được\s+)?xác\s+minh|đã\s+(?:được\s+)?chứng\s+minh|"
    r"được\s+xác\s+thực\s+chính\s+thức|là\s+sự\s+thật\s+pháp\s+lý|hợp\s+lệ\s+tuyệt\s+đối)\b",
    re.IGNORECASE,
)

_SAFE_DISCLAIMER_NEGATIONS: tuple[str, ...] = (
    "không phải tư vấn pháp lý",
    "không thay thế tư vấn pháp lý",
    "không thay thế thẩm định",
    "không đưa ra kết luận",
    "không mặc nhiên được nghỉ không báo trước",
    "không được tự quy đổi sang ngày lịch",
    "không tự quy đổi sang ngày lịch",
)

_OVERCLAIM_RE = re.compile(
    r"\b(?:chắc\s+chắn\s+(?:thắng|sai|đúng|được)|bạn\s+chắc\s+chắn|"
    r"hiển\s+nhiên\s+được|kết\s+luận\s+cuối\s+cùng|phán\s+quyết\s+chính\s+thức|"
    r"tuyệt\s+đối\s+không\s+cần|bảo\s+đảm\s+100%|100%\s+thắng|không\s+có\s+ngoại\s+lệ\s+nào)\b",
    re.IGNORECASE,
)

_LEGAL_ADVICE_OVERCLAIM_RE = re.compile(
    r"\b(?:tư\s+vấn\s+pháp\s+lý\s+chính\s+thức|thay\s+thế\s+luật\s+sư|"
    r"bắt\s+buộc\s+khởi\s+kiện\s+ngay|công\s+ty\s+chắc\s+chắn\s+(?:sai|thua)|"
    r"tôi\s+khẳng\s+định\s+chắc\s+chắn)\b",
    re.IGNORECASE,
)

_ANY_ARTICLE_REF_RE = re.compile(r"\bĐiều\s+(\d+)\b", re.IGNORECASE)

_CONCRETE_NOTICE_DAYS_RE = re.compile(r"\b(\d+)\s+ngày(?:\s+làm\s+việc|\s+lịch)?\b", re.IGNORECASE)

_ISO_DATE_RE = re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b")
_DMY_DATE_RE = re.compile(r"\b(?P<d>\d{1,2})[/-](?P<m>\d{1,2})[/-](?P<y>\d{4})\b")
_VN_PROSE_DATE_RE = re.compile(
    r"\bngày\s+(?P<d>\d{1,2})\s+tháng\s+(?P<m>\d{1,2})\s+năm\s+(?P<y>\d{4})\b",
    re.IGNORECASE,
)


class _StrictContextModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FactSourceRecord(_StrictContextModel):
    """Read-only snapshot of an extracted user/document fact (never imports decision_support)."""

    fact_id: str = Field(pattern=r"^CF-[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    fact_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    fact_type: str = Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")
    raw_value: str = Field(min_length=1, max_length=2000)
    normalized_value: str | int | float | bool
    source_ref: str = Field(pattern=r"^user_message:[A-Za-z0-9_-]{1,80}$")
    start_offset: int = Field(ge=0)
    end_offset: int = Field(gt=0)
    span_text: str = Field(min_length=1, max_length=2000)
    fact_verification_status: Literal["UNVERIFIED", "USER_CONFIRMED", "DOCUMENT_EXTRACTED"] = (
        "UNVERIFIED"
    )
    assertion_mode: Literal["EXPLICIT", "INFERRED"] = "EXPLICIT"


class DocumentSourceRecord(_StrictContextModel):
    """Read-only snapshot of a user-uploaded document extract for provenance checks."""

    document_id: str = Field(min_length=1, max_length=120)
    evidence_id: str = Field(min_length=1, max_length=120)
    page_or_block: str = Field(min_length=1, max_length=120)
    extraction_quality: DocumentExtractionQuality
    text: str = Field(min_length=1, max_length=16000)


class CalculatorCallRecord(_StrictContextModel):
    """Read-only snapshot of one deterministic Legal Calculator MCP response."""

    call_id: str = Field(min_length=1, max_length=120)
    tool_name: str = Field(min_length=1, max_length=120)
    status: Literal["ok", "error"]
    rule_id: str | None = None
    values: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    legal_chunk_ids: tuple[str, ...] = ()


class LegalApplicationRecord(_StrictContextModel):
    """Read-only snapshot of one Week-6 LegalApplication without importing decision_support."""

    application_id: str = Field(pattern=r"^APP-\d{3}$")
    issue_code: str = Field(min_length=1, max_length=80)
    rule_id: str | None = None
    rule_version: str | None = None
    facts_used: tuple[str, ...] = ()
    evidence_chunk_ids: tuple[str, ...] = ()
    calculator_call_ids: tuple[str, ...] = ()
    outcome_code: str = Field(min_length=1, max_length=80)
    outcome_summary_vi: str = ""
    conclusion_strength: ClaimConclusionStrength
    assumptions: tuple[str, ...] = ()
    caveats: tuple[str, ...] = ()
    legal_basis_chunk_ids: tuple[str, ...] = ()


class DecisionOptionRecord(_StrictContextModel):
    """Read-only snapshot of one DecisionOption for Week-8 integration."""

    option_id: str = Field(min_length=1, max_length=80)
    condition_vi: str = ""
    risks_vi: tuple[str, ...] = ()
    assumptions_vi: tuple[str, ...] = ()
    next_checks_vi: tuple[str, ...] = ()
    linked_rule_ids: tuple[str, ...] = ()
    linked_chunk_ids: tuple[str, ...] = ()


class GuardrailV2Context(_StrictContextModel):
    """Immutable turn/case evidence context evaluated by Guardrail v2 verifiers."""

    facts: tuple[FactSourceRecord, ...] = ()
    documents: tuple[DocumentSourceRecord, ...] = ()
    calculator_calls: tuple[CalculatorCallRecord, ...] = ()
    legal_applications: tuple[LegalApplicationRecord, ...] = ()
    decision_options: tuple[DecisionOptionRecord, ...] = ()
    evidence_contexts: tuple[EvidenceContext, ...] = ()
    source_texts_by_ref: dict[str, str] = Field(default_factory=dict)
    as_of_date: date | None = None


class TypedClaimVerification(_StrictContextModel):
    """Structured per-claim verification output returned by a ClaimKind verifier."""

    claim_id: str
    kind: ClaimKind
    status: VerificationStatus
    reason_codes: tuple[GuardrailV2ReasonCode, ...] = ()
    legacy_reason_codes: tuple[ReasonCode, ...] = ()
    provenance_issues: tuple[ProvenanceValidationIssue, ...] = ()
    valid_ref_count: int = Field(default=0, ge=0)
    total_ref_count: int = Field(default=0, ge=0)
    evidence_ids: tuple[str, ...] = ()
    score: float | None = Field(default=None, ge=0.0, le=1.0)


class ClaimVerifier(Protocol):
    """Narrow verifier contract registered per ClaimKind inside ClaimVerifierRegistry."""

    kind: ClaimKind

    def verify(
        self,
        claim: TypedClaim,
        context: GuardrailV2Context,
    ) -> TypedClaimVerification: ...


def ensure_locked_citation_thresholds(citation_service: CitationGuardrailService) -> None:
    """Enforce the locked v1.0 0.35 / 0.75 thresholds on wrapped CitationGuardrailService."""
    lower = citation_service.lower_threshold
    high = citation_service.high_threshold
    if (
        not math.isfinite(lower)
        or not math.isfinite(high)
        or lower < LOCKED_LOWER_SEMANTIC_THRESHOLD
        or high < LOCKED_HIGH_SEMANTIC_THRESHOLD
        or lower > high
    ):
        raise ValueError(
            "LOWERED_THRESHOLD_REJECTED: CitationGuardrailService thresholds "
            "must stay >= 0.35 / 0.75"
        )


def _normalize_vi(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _strip_phrases(text: str, phrases: Sequence[str]) -> str:
    cleaned = text
    for phrase in phrases:
        cleaned = cleaned.replace(phrase, " ")
    return " ".join(cleaned.split())


def _normalized_num_tokens(text: str) -> set[str]:
    return {tok.lstrip("0") or "0" for tok in extract_numeric_tokens(text)}


def _value_num_tokens(value: object) -> set[str]:
    if isinstance(value, bool) or value is None:
        return set()
    if isinstance(value, float):
        if not math.isfinite(value):
            return set()
        return _normalized_num_tokens(f"{value:g}")
    return _normalized_num_tokens(str(value))


def _extract_date_tuples(text: str) -> set[tuple[int, int, int]]:
    """Extract normalized (year, month, day) tuples from ISO, DMY, and Vietnamese dates."""
    dates: set[tuple[int, int, int]] = set()
    for match in _ISO_DATE_RE.finditer(text):
        dates.add((int(match.group("y")), int(match.group("m")), int(match.group("d"))))
    for match in _DMY_DATE_RE.finditer(text):
        dates.add((int(match.group("y")), int(match.group("m")), int(match.group("d"))))
    for match in _VN_PROSE_DATE_RE.finditer(text):
        dates.add((int(match.group("y")), int(match.group("m")), int(match.group("d"))))
    return dates


def _value_date_tuples(value: object) -> set[tuple[int, int, int]]:
    if isinstance(value, bool) or value is None:
        return set()
    return _extract_date_tuples(str(value))


def claims_unverified_fact_is_verified_vi(text: str) -> bool:
    """Return True when text asserts an unverified fact is verified or legal truth."""
    cleaned = _strip_phrases(_normalize_vi(text), _SAFE_UNVERIFIED_NEGATIONS)
    return bool(_UNVERIFIED_CLAIMED_VERIFIED_RE.search(cleaned))


def contains_overclaim_phrase_vi(text: str) -> bool:
    """Return True when text makes an unconditional certainty/win claim."""
    cleaned = _strip_phrases(_normalize_vi(text), _SAFE_DISCLAIMER_NEGATIONS)
    return bool(_OVERCLAIM_RE.search(cleaned))


def contains_legal_advice_overclaim_vi(text: str) -> bool:
    """Return True when text violates hedging policy with formal-advice/verdict phrasing."""
    cleaned = _strip_phrases(_normalize_vi(text), _SAFE_DISCLAIMER_NEGATIONS)
    return bool(_LEGAL_ADVICE_OVERCLAIM_RE.search(cleaned) or _OVERCLAIM_RE.search(cleaned))


def contradicts_application_caveats_vi(text: str, app: LegalApplicationRecord) -> bool:
    """Check known domain-critical caveat contradictions against the matched application."""
    norm = _normalize_vi(text)
    if app.conclusion_strength is ClaimConclusionStrength.EXTERNAL_REGULATION_REQUIRED:
        if _CONCRETE_NOTICE_DAYS_RE.search(norm):
            return True

    if "FORCE_MAJEURE" in app.outcome_code or (
        app.rule_id is not None and "FORCE_MAJEURE" in app.rule_id
    ):
        cleaned = _strip_phrases(norm, ("không mặc nhiên được nghỉ không báo trước",))
        if re.search(
            r"\b(?:được\s+nghỉ\s+ngay\s+không\s+điều\s+kiện|"
            r"mặc\s+nhiên\s+được\s+nghỉ\s+không\s+báo\s+trước)\b",
            cleaned,
        ):
            return True

    caveat_blob = " ".join(_normalize_vi(c) for c in app.caveats)
    if "ngày làm việc" in caveat_blob or "WORKING_DAYS" in app.outcome_code:
        cleaned_wd = _strip_phrases(norm, ("không được tự quy đổi sang ngày lịch",))
        if "ngày lịch" in cleaned_wd:
            return True

    return False


def _ref_dedup_key(ref: ProvenanceRef) -> tuple[object, ...]:
    if isinstance(ref, UserMessageRef):
        return (ref.ref_type, ref.source_ref, ref.fact_id, ref.start_offset, ref.end_offset)
    if isinstance(ref, UserDocumentRef):
        return (ref.ref_type, ref.document_id, ref.evidence_id, ref.page_or_block, ref.quote)
    if isinstance(ref, CanonicalLawRef):
        return (
            ref.ref_type,
            ref.chunk_id,
            ref.article_number,
            ref.clause_number,
            ref.point_label,
            ref.content_sha256,
        )
    if isinstance(ref, CalculatorRef):
        return (ref.ref_type, ref.call_id, ref.tool_name, ref.rule_id, ref.result_field)
    return (ref.ref_type, ref.rule_id, ref.rule_version, ref.application_id)


def _find_duplicate_ref_indices(refs: Sequence[ProvenanceRef]) -> set[int]:
    seen: set[tuple[object, ...]] = set()
    dup_indices: set[int] = set()
    for idx, ref in enumerate(refs):
        key = _ref_dedup_key(ref)
        if key in seen:
            dup_indices.add(idx)
        else:
            seen.add(key)
    return dup_indices


def _record_duplicate_ref(
    claim_id: str,
    idx: int,
    ref: ProvenanceRef,
    kind: ClaimKind,
    reasons: list[GuardrailV2ReasonCode],
    issues: list[ProvenanceValidationIssue],
) -> None:
    reasons.append(GuardrailV2ReasonCode.DUPLICATE_PROVENANCE_REF)
    issues.append(
        ProvenanceValidationIssue(
            claim_id=claim_id,
            ref_index=idx,
            ref_type=ref.ref_type,
            reason_code=GuardrailV2ReasonCode.DUPLICATE_PROVENANCE_REF.value,
            detail=f"duplicate provenance reference on {kind.value} claim",
        )
    )


def _record_domain_error(
    claim_id: str,
    idx: int,
    ref: ProvenanceRef,
    detail: str,
    invalid_indices: set[int],
    reasons: list[GuardrailV2ReasonCode],
    issues: list[ProvenanceValidationIssue],
    *,
    treat_untrusted_as_conflation: bool = True,
) -> None:
    invalid_indices.add(idx)
    domain = provenance_trust_domain(ref)
    err_code = (
        GuardrailV2ReasonCode.CROSS_DOMAIN_PROVENANCE_CONFLATION
        if treat_untrusted_as_conflation and domain is ProvenanceTrustDomain.UNTRUSTED_USER
        else GuardrailV2ReasonCode.INVALID_PROVENANCE_DOMAIN
    )
    reasons.append(err_code)
    issues.append(
        ProvenanceValidationIssue(
            claim_id=claim_id,
            ref_index=idx,
            ref_type=ref.ref_type,
            reason_code=err_code.value,
            detail=detail,
        )
    )


def _get_field(record: object, name: str, default: object = None) -> object:
    if isinstance(record, Mapping):
        return record.get(name, default)
    return getattr(record, name, default)


def _validate_user_message_ref(
    claim_id: str,
    ref_index: int,
    ref: UserMessageRef,
    context: GuardrailV2Context,
    facts_by_id: Mapping[str, FactSourceRecord],
) -> tuple[GuardrailV2ReasonCode | None, ProvenanceValidationIssue | None, FactSourceRecord | None]:
    fact = facts_by_id.get(ref.fact_id)
    if fact is None:
        code = GuardrailV2ReasonCode.FACT_NOT_FOUND
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"fact_id {ref.fact_id} not found in case facts",
            ),
            None,
        )
    if (
        fact.source_ref != ref.source_ref
        or fact.start_offset != ref.start_offset
        or fact.end_offset != ref.end_offset
        or fact.span_text != ref.quote
    ):
        code = GuardrailV2ReasonCode.FACT_SPAN_MISMATCH
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"span mismatch on fact_id {ref.fact_id}",
            ),
            fact,
        )
    source_text = context.source_texts_by_ref.get(ref.source_ref)
    if source_text is not None:
        if (
            ref.end_offset > len(source_text)
            or source_text[ref.start_offset : ref.end_offset] != ref.quote
        ):
            code = GuardrailV2ReasonCode.FACT_SOURCE_TEXT_MISMATCH
            return (
                code,
                ProvenanceValidationIssue(
                    claim_id=claim_id,
                    ref_index=ref_index,
                    ref_type=ref.ref_type,
                    reason_code=code.value,
                    detail=f"source_text slice mismatch for {ref.source_ref}",
                ),
                fact,
            )
    return None, None, fact


def _validate_user_document_ref(
    claim_id: str,
    ref_index: int,
    ref: UserDocumentRef,
    docs_by_key: Mapping[tuple[str, str], DocumentSourceRecord],
) -> tuple[
    GuardrailV2ReasonCode | None, ProvenanceValidationIssue | None, DocumentSourceRecord | None
]:
    doc = docs_by_key.get((ref.document_id, ref.evidence_id))
    if doc is None:
        code = GuardrailV2ReasonCode.DOCUMENT_EVIDENCE_NOT_FOUND
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"document evidence ({ref.document_id}, {ref.evidence_id}) not found",
            ),
            None,
        )
    if (
        ref.extraction_quality in LOW_QUALITY_DOCUMENT_EXTRACTIONS
        or doc.extraction_quality in LOW_QUALITY_DOCUMENT_EXTRACTIONS
    ):
        code = GuardrailV2ReasonCode.DOCUMENT_LOW_QUALITY
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"document extraction quality {doc.extraction_quality.value} blocked",
            ),
            doc,
        )
    if doc.page_or_block != ref.page_or_block or ref.quote not in doc.text:
        code = GuardrailV2ReasonCode.DOCUMENT_QUOTE_MISMATCH
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"quote or page mismatch in document {ref.document_id}",
            ),
            doc,
        )
    return None, None, doc


def _validate_canonical_law_ref(
    claim_id: str,
    ref_index: int,
    ref: CanonicalLawRef,
    registry: Any,
    evidence_by_chunk: Mapping[str, EvidenceContext],
    *,
    as_of_date: date | None = None,
) -> tuple[GuardrailV2ReasonCode | None, ProvenanceValidationIssue | None, EvidenceContext | None]:
    canonical = registry.get(ref.chunk_id)
    if canonical is None:
        code = GuardrailV2ReasonCode.CANONICAL_CHUNK_NOT_FOUND
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"canonical chunk {ref.chunk_id} not found in registry",
            ),
            None,
        )
    canonical_sha = _get_field(canonical, "content_sha256")
    if canonical_sha != ref.content_sha256:
        code = GuardrailV2ReasonCode.CANONICAL_SHA256_MISMATCH
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"SHA-256 mismatch on canonical chunk {ref.chunk_id}",
            ),
            None,
        )
    c_art = _get_field(canonical, "article_number")
    c_cls = _get_field(canonical, "clause_number")
    c_pt = _get_field(canonical, "point_label")
    c_pts = _get_field(canonical, "point_labels") or ()
    coord_ok = (
        c_art == ref.article_number
        and (ref.clause_number is None or c_cls == ref.clause_number)
        and (
            ref.point_label is None
            or ref.point_label == c_pt
            or (
                isinstance(c_pts, Sequence)
                and not isinstance(c_pts, str)
                and ref.point_label in c_pts
            )
        )
    )
    if not coord_ok:
        code = GuardrailV2ReasonCode.CANONICAL_COORDINATE_MISMATCH
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"coordinate mismatch against canonical chunk {ref.chunk_id}",
            ),
            None,
        )
    ev = evidence_by_chunk.get(ref.chunk_id)
    if ev is None:
        code = GuardrailV2ReasonCode.CANONICAL_NOT_IN_RETRIEVED_CONTEXT
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"canonical chunk {ref.chunk_id} missing from retrieved contexts",
            ),
            None,
        )
    if ev.version_status == "DRAFT" or ref.version_status == "DRAFT":
        code = GuardrailV2ReasonCode.DRAFT_VERSION_REJECTED
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"DRAFT canonical chunk {ref.chunk_id} cannot be cited",
            ),
            ev,
        )
    if (
        ref.document_version_id is not None
        and ev.document_version_id is not None
        and ref.document_version_id != ev.document_version_id
    ):
        code = GuardrailV2ReasonCode.CANONICAL_COORDINATE_MISMATCH
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"document_version_id mismatch on chunk {ref.chunk_id}",
            ),
            ev,
        )
    if as_of_date is not None:
        eff_from = ev.effective_from if ev.effective_from is not None else ref.effective_from
        eff_to = ev.effective_to if ev.effective_to is not None else ref.effective_to
        if (eff_from is not None and as_of_date < eff_from) or (
            eff_to is not None and as_of_date >= eff_to
        ):
            code = GuardrailV2ReasonCode.VERSION_NOT_EFFECTIVE_AT_DATE
            return (
                code,
                ProvenanceValidationIssue(
                    claim_id=claim_id,
                    ref_index=ref_index,
                    ref_type=ref.ref_type,
                    reason_code=code.value,
                    detail=f"canonical chunk {ref.chunk_id} is not effective at {as_of_date}",
                ),
                ev,
            )
        if (
            (ev.version_status == "SUPERSEDED" or ref.version_status == "SUPERSEDED")
            and eff_from is None
            and eff_to is None
        ):
            code = GuardrailV2ReasonCode.VERSION_NOT_EFFECTIVE_AT_DATE
            return (
                code,
                ProvenanceValidationIssue(
                    claim_id=claim_id,
                    ref_index=ref_index,
                    ref_type=ref.ref_type,
                    reason_code=code.value,
                    detail=f"superseded chunk {ref.chunk_id} lacks effective window",
                ),
                ev,
            )
    return None, None, ev


def detect_canonical_version_mixing(
    law_refs: Sequence[CanonicalLawRef],
    evidence_by_chunk: Mapping[str, EvidenceContext],
    *,
    as_of_date: date | None = None,
) -> tuple[GuardrailV2ReasonCode, ...]:
    """Detect DRAFT citations or simultaneous SUPERSEDED + EFFECTIVE / multi-version mixing."""
    codes: list[GuardrailV2ReasonCode] = []
    statuses: set[str] = set()
    versions_by_doc: dict[str, set[str]] = {}
    outside_window = False
    for ref in law_refs:
        ev = evidence_by_chunk.get(ref.chunk_id)
        status = (ev.version_status if ev is not None else None) or ref.version_status
        doc_ver_id = (ev.document_version_id if ev is not None else None) or ref.document_version_id
        doc_id = ev.document_id if ev is not None and ev.document_id else None
        if doc_id is None and doc_ver_id and "@" in doc_ver_id:
            doc_id = doc_ver_id.split("@", maxsplit=1)[0]
        if status == "DRAFT":
            codes.append(GuardrailV2ReasonCode.DRAFT_VERSION_REJECTED)
        if as_of_date is not None:
            eff_from = (
                ev.effective_from
                if ev is not None and ev.effective_from is not None
                else ref.effective_from
            )
            eff_to = (
                ev.effective_to
                if ev is not None and ev.effective_to is not None
                else ref.effective_to
            )
            if (eff_from is not None and as_of_date < eff_from) or (
                eff_to is not None and as_of_date >= eff_to
            ):
                outside_window = True
                codes.append(GuardrailV2ReasonCode.VERSION_NOT_EFFECTIVE_AT_DATE)
            elif status == "SUPERSEDED" and eff_from is None and eff_to is None:
                outside_window = True
                codes.append(GuardrailV2ReasonCode.VERSION_NOT_EFFECTIVE_AT_DATE)
        if status is not None:
            statuses.add(status)
        if doc_id and doc_ver_id:
            versions_by_doc.setdefault(doc_id, set()).add(doc_ver_id)

    has_mixed_statuses = "SUPERSEDED" in statuses and bool(
        statuses & {"EFFECTIVE", "PARTIALLY_AMENDED"}
    )
    if has_mixed_statuses and (as_of_date is None or outside_window):
        codes.append(GuardrailV2ReasonCode.STALE_VERSION_MIXING)
    if any(len(vers) > 1 for vers in versions_by_doc.values()):
        codes.append(GuardrailV2ReasonCode.STALE_VERSION_MIXING)
    return tuple(dict.fromkeys(codes))


def _validate_calculator_ref(
    claim_id: str,
    ref_index: int,
    ref: CalculatorRef,
    calc_by_id: Mapping[str, CalculatorCallRecord],
) -> tuple[
    GuardrailV2ReasonCode | None, ProvenanceValidationIssue | None, CalculatorCallRecord | None
]:
    call = calc_by_id.get(ref.call_id)
    if call is None:
        code = GuardrailV2ReasonCode.CALCULATOR_CALL_NOT_FOUND
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"calculator call_id {ref.call_id} not found",
            ),
            None,
        )
    if call.status != "ok":
        code = GuardrailV2ReasonCode.CALCULATOR_CALL_FAILED
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"calculator call_id {ref.call_id} has status={call.status}",
            ),
            call,
        )
    if call.tool_name != ref.tool_name:
        code = GuardrailV2ReasonCode.CALCULATOR_TOOL_MISMATCH
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"calculator tool mismatch on {ref.call_id}",
            ),
            call,
        )
    if ref.rule_id is not None and call.rule_id != ref.rule_id:
        code = GuardrailV2ReasonCode.CALCULATOR_RULE_MISMATCH
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"calculator rule_id mismatch on {ref.call_id}",
            ),
            call,
        )
    if ref.result_field not in call.values or call.values[ref.result_field] is None:
        code = GuardrailV2ReasonCode.CALCULATOR_FIELD_MISSING
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"calculator result_field {ref.result_field} missing",
            ),
            call,
        )
    return None, None, call


def _validate_decision_rule_ref(
    claim_id: str,
    ref_index: int,
    ref: DecisionRuleRef,
    apps_by_id: Mapping[str, LegalApplicationRecord],
) -> tuple[
    GuardrailV2ReasonCode | None, ProvenanceValidationIssue | None, LegalApplicationRecord | None
]:
    app = apps_by_id.get(ref.application_id)
    if app is None:
        code = GuardrailV2ReasonCode.APPLICATION_NOT_FOUND
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"application_id {ref.application_id} not found",
            ),
            None,
        )
    if app.rule_id is None or app.rule_id != ref.rule_id or app.rule_version != ref.rule_version:
        code = GuardrailV2ReasonCode.APPLICATION_RULE_MISMATCH
        return (
            code,
            ProvenanceValidationIssue(
                claim_id=claim_id,
                ref_index=ref_index,
                ref_type=ref.ref_type,
                reason_code=code.value,
                detail=f"rule_id/version mismatch on {ref.application_id}",
            ),
            app,
        )
    return None, None, app


class FactClaimVerifier:
    """Verifier for ClaimKind.FACT pointing strictly to untrusted user/document sources."""

    kind = ClaimKind.FACT

    def verify(self, claim: TypedClaim, context: GuardrailV2Context) -> TypedClaimVerification:
        total_refs = len(claim.provenance_refs)
        if not claim.provenance_refs:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=self.kind,
                status=VerificationStatus.UNSUPPORTED,
                reason_codes=(GuardrailV2ReasonCode.MISSING_PROVENANCE,),
                valid_ref_count=0,
                total_ref_count=0,
            )

        facts_by_id = {f.fact_id: f for f in context.facts}
        docs_by_key = {(d.document_id, d.evidence_id): d for d in context.documents}
        dup_indices = _find_duplicate_ref_indices(claim.provenance_refs)
        reasons: list[GuardrailV2ReasonCode] = []
        issues: list[ProvenanceValidationIssue] = []
        invalid_indices: set[int] = set(dup_indices)
        matched_facts: list[FactSourceRecord] = []
        matched_docs: list[DocumentSourceRecord] = []

        for idx, ref in enumerate(claim.provenance_refs):
            if idx in dup_indices:
                _record_duplicate_ref(claim.claim_id, idx, ref, self.kind, reasons, issues)
            domain = provenance_trust_domain(ref)
            if domain is not ProvenanceTrustDomain.UNTRUSTED_USER:
                _record_domain_error(
                    claim.claim_id,
                    idx,
                    ref,
                    f"FACT claim cannot cite {domain.value}",
                    invalid_indices,
                    reasons,
                    issues,
                    treat_untrusted_as_conflation=False,
                )
                continue
            if isinstance(ref, UserMessageRef):
                err, issue, fact = _validate_user_message_ref(
                    claim.claim_id, idx, ref, context, facts_by_id
                )
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    reasons.append(err)
                    issues.append(issue)
                elif fact is not None:
                    matched_facts.append(fact)
            elif isinstance(ref, UserDocumentRef):
                err, issue, doc = _validate_user_document_ref(claim.claim_id, idx, ref, docs_by_key)
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    reasons.append(err)
                    issues.append(issue)
                elif doc is not None:
                    matched_docs.append(doc)

        if (
            any(f.fact_verification_status == "UNVERIFIED" for f in matched_facts) or matched_docs
        ) and claims_unverified_fact_is_verified_vi(claim.text):
            reasons.append(GuardrailV2ReasonCode.UNVERIFIED_FACT_CLAIMED_VERIFIED)

        claim_nums = _normalized_num_tokens(claim.text)
        claim_dates = _extract_date_tuples(claim.text)
        if (claim_nums or claim_dates) and (matched_facts or matched_docs):
            allowed_nums: set[str] = set()
            allowed_dates: set[tuple[int, int, int]] = set()
            for f in matched_facts:
                allowed_nums |= _value_num_tokens(f.raw_value)
                allowed_nums |= _value_num_tokens(f.normalized_value)
                allowed_nums |= _normalized_num_tokens(f.span_text)
                allowed_dates |= _value_date_tuples(f.raw_value)
                allowed_dates |= _value_date_tuples(f.normalized_value)
                allowed_dates |= _extract_date_tuples(f.span_text)
            for d in matched_docs:
                allowed_nums |= _normalized_num_tokens(d.text)
                allowed_dates |= _extract_date_tuples(d.text)
            if (claim_nums - allowed_nums) or (claim_dates - allowed_dates):
                reasons.append(GuardrailV2ReasonCode.FACT_VALUE_MISMATCH)

        deduped = tuple(dict.fromkeys(reasons))
        valid_count = total_refs - len(invalid_indices)
        return TypedClaimVerification(
            claim_id=claim.claim_id,
            kind=self.kind,
            status=VerificationStatus.UNSUPPORTED if deduped else VerificationStatus.SUPPORTED,
            reason_codes=deduped,
            provenance_issues=tuple(issues),
            valid_ref_count=valid_count,
            total_ref_count=total_refs,
            evidence_ids=tuple(
                dict.fromkeys(
                    [f.fact_id for f in matched_facts] + [d.evidence_id for d in matched_docs]
                )
            ),
        )


class LegalCitationClaimVerifier:
    """Adapter wrapping unchanged v1.0 CitationGuardrailService (thresholds 0.35 / 0.75)."""

    kind = ClaimKind.LEGAL

    def __init__(self, citation_service: CitationGuardrailService) -> None:
        ensure_locked_citation_thresholds(citation_service)
        self.citation_service = citation_service

    def verify(self, claim: TypedClaim, context: GuardrailV2Context) -> TypedClaimVerification:
        ensure_locked_citation_thresholds(self.citation_service)
        total_refs = len(claim.provenance_refs)
        if not claim.provenance_refs:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=self.kind,
                status=VerificationStatus.INSUFFICIENT_CONTEXT,
                reason_codes=(GuardrailV2ReasonCode.MISSING_PROVENANCE,),
                legacy_reason_codes=(ReasonCode.MISSING_CITATION,),
                valid_ref_count=0,
                total_ref_count=0,
            )

        evidence_by_chunk = {ev.chunk_id: ev for ev in context.evidence_contexts}
        dup_indices = _find_duplicate_ref_indices(claim.provenance_refs)
        reasons: list[GuardrailV2ReasonCode] = []
        issues: list[ProvenanceValidationIssue] = []
        invalid_indices: set[int] = set(dup_indices)
        law_refs: list[CanonicalLawRef] = []

        for idx, ref in enumerate(claim.provenance_refs):
            if idx in dup_indices:
                _record_duplicate_ref(claim.claim_id, idx, ref, self.kind, reasons, issues)
            if not isinstance(ref, CanonicalLawRef):
                _record_domain_error(
                    claim.claim_id,
                    idx,
                    ref,
                    f"LEGAL claim requires CanonicalLawRef, got {ref.ref_type}",
                    invalid_indices,
                    reasons,
                    issues,
                )
                continue

            err, issue, _ = _validate_canonical_law_ref(
                claim.claim_id,
                idx,
                ref,
                self.citation_service.registry,
                evidence_by_chunk,
                as_of_date=context.as_of_date,
            )
            if err is not None and issue is not None:
                invalid_indices.add(idx)
                reasons.append(err)
                issues.append(issue)
            law_refs.append(ref)

        reasons.extend(
            detect_canonical_version_mixing(
                law_refs, evidence_by_chunk, as_of_date=context.as_of_date
            )
        )
        valid_count = total_refs - len(invalid_indices)
        if reasons or not law_refs:
            deduped = tuple(dict.fromkeys(reasons))
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=self.kind,
                status=VerificationStatus.UNSUPPORTED,
                reason_codes=deduped,
                provenance_issues=tuple(issues),
                valid_ref_count=valid_count,
                total_ref_count=total_refs,
            )

        legal_references = [
            LegalReference(
                article=r.article_number,
                clause=r.clause_number,
                point=r.point_label,
            )
            for r in law_refs
        ]
        target_article = claim.target_article_number or (
            law_refs[0].article_number if len({r.article_number for r in law_refs}) == 1 else None
        )
        atomic = AtomicClaim(
            claim_id=claim.claim_id,
            text=claim.text,
            cited_context_ids=list(dict.fromkeys(r.chunk_id for r in law_refs)),
            legal_references=legal_references,
            parse_inline_references=claim.parse_inline_references,
            target_article_number=target_article,
        )
        v1_result = self.citation_service.verify([atomic], context.evidence_contexts)
        v1_claim = v1_result.claims[0]
        v2_reasons = list(reasons)
        if v1_claim.status in {
            VerificationStatus.UNSUPPORTED,
            VerificationStatus.INSUFFICIENT_CONTEXT,
        }:
            v2_reasons.append(GuardrailV2ReasonCode.LEGAL_CITATION_CHECK_FAILED)

        return TypedClaimVerification(
            claim_id=claim.claim_id,
            kind=self.kind,
            status=v1_claim.status,
            reason_codes=tuple(dict.fromkeys(v2_reasons)),
            legacy_reason_codes=tuple(v1_claim.reason_codes),
            provenance_issues=tuple(issues),
            valid_ref_count=valid_count,
            total_ref_count=total_refs,
            evidence_ids=tuple(v1_claim.evidence_ids),
            score=v1_claim.score,
        )


class CalculationClaimVerifier:
    """Verifier for ClaimKind.CALCULATION against MCP calculator calls + canonical law refs."""

    kind = ClaimKind.CALCULATION

    def __init__(self, registry: Any) -> None:
        self.registry = registry

    def verify(self, claim: TypedClaim, context: GuardrailV2Context) -> TypedClaimVerification:
        total_refs = len(claim.provenance_refs)
        if not claim.provenance_refs:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=self.kind,
                status=VerificationStatus.UNSUPPORTED,
                reason_codes=(GuardrailV2ReasonCode.MISSING_PROVENANCE,),
                valid_ref_count=0,
                total_ref_count=0,
            )

        calc_by_id = {c.call_id: c for c in context.calculator_calls}
        evidence_by_chunk = {ev.chunk_id: ev for ev in context.evidence_contexts}
        dup_indices = _find_duplicate_ref_indices(claim.provenance_refs)
        reasons: list[GuardrailV2ReasonCode] = []
        issues: list[ProvenanceValidationIssue] = []
        invalid_indices: set[int] = set(dup_indices)
        matched_calls: list[CalculatorCallRecord] = []
        matched_law_refs: list[CanonicalLawRef] = []

        for idx, ref in enumerate(claim.provenance_refs):
            if idx in dup_indices:
                _record_duplicate_ref(claim.claim_id, idx, ref, self.kind, reasons, issues)
            if isinstance(ref, CalculatorRef):
                err, issue, call = _validate_calculator_ref(claim.claim_id, idx, ref, calc_by_id)
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    reasons.append(err)
                    issues.append(issue)
                elif call is not None:
                    matched_calls.append(call)
            elif isinstance(ref, CanonicalLawRef):
                err, issue, _ = _validate_canonical_law_ref(
                    claim.claim_id,
                    idx,
                    ref,
                    self.registry,
                    evidence_by_chunk,
                    as_of_date=context.as_of_date,
                )
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    reasons.append(err)
                    issues.append(issue)
                else:
                    matched_law_refs.append(ref)
            else:
                _record_domain_error(
                    claim.claim_id,
                    idx,
                    ref,
                    f"CALCULATION claim cannot use {ref.ref_type}",
                    invalid_indices,
                    reasons,
                    issues,
                )

        reasons.extend(
            detect_canonical_version_mixing(
                matched_law_refs, evidence_by_chunk, as_of_date=context.as_of_date
            )
        )

        if not any(isinstance(r, CalculatorRef) for r in claim.provenance_refs) or not any(
            isinstance(r, CanonicalLawRef) for r in claim.provenance_refs
        ):
            reasons.append(GuardrailV2ReasonCode.MISSING_PROVENANCE)

        for call in matched_calls:
            if call.legal_chunk_ids and matched_law_refs:
                cited_ids = {r.chunk_id for r in matched_law_refs}
                if not any(cid in cited_ids for cid in call.legal_chunk_ids):
                    reasons.append(GuardrailV2ReasonCode.APPLICATION_MISSING_REQUIRED_LAW_REFS)

        claim_nums = _normalized_num_tokens(claim.text)
        claim_dates = _extract_date_tuples(claim.text)
        if (claim_nums or claim_dates) and matched_calls:
            allowed_nums: set[str] = set()
            allowed_dates: set[tuple[int, int, int]] = set()
            for call in matched_calls:
                for val in call.values.values():
                    allowed_nums |= _value_num_tokens(val)
                    allowed_dates |= _value_date_tuples(val)
            for law_ref in matched_law_refs:
                allowed_nums.add(str(law_ref.article_number))
                if law_ref.clause_number is not None:
                    allowed_nums.add(str(law_ref.clause_number))
            if (claim_nums - allowed_nums) or (claim_dates - allowed_dates):
                reasons.append(GuardrailV2ReasonCode.CALCULATION_NUMERIC_MISMATCH)

        deduped = tuple(dict.fromkeys(reasons))
        valid_count = total_refs - len(invalid_indices)
        return TypedClaimVerification(
            claim_id=claim.claim_id,
            kind=self.kind,
            status=VerificationStatus.UNSUPPORTED if deduped else VerificationStatus.SUPPORTED,
            reason_codes=deduped,
            provenance_issues=tuple(issues),
            valid_ref_count=valid_count,
            total_ref_count=total_refs,
            evidence_ids=tuple(
                dict.fromkeys(
                    [c.call_id for c in matched_calls] + [r.chunk_id for r in matched_law_refs]
                )
            ),
        )


class ApplicationClaimVerifier:
    """Verifier for ClaimKind.APPLICATION enforcing rule + fact + law + strength + caveats."""

    kind = ClaimKind.APPLICATION

    def __init__(self, registry: Any) -> None:
        self.registry = registry

    def verify(self, claim: TypedClaim, context: GuardrailV2Context) -> TypedClaimVerification:
        total_refs = len(claim.provenance_refs)
        if not claim.provenance_refs:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=self.kind,
                status=VerificationStatus.UNSUPPORTED,
                reason_codes=(GuardrailV2ReasonCode.MISSING_PROVENANCE,),
                valid_ref_count=0,
                total_ref_count=0,
            )

        facts_by_id = {f.fact_id: f for f in context.facts}
        docs_by_key = {(d.document_id, d.evidence_id): d for d in context.documents}
        calc_by_id = {c.call_id: c for c in context.calculator_calls}
        apps_by_id = {a.application_id: a for a in context.legal_applications}
        evidence_by_chunk = {ev.chunk_id: ev for ev in context.evidence_contexts}
        dup_indices = _find_duplicate_ref_indices(claim.provenance_refs)

        reasons: list[GuardrailV2ReasonCode] = []
        issues: list[ProvenanceValidationIssue] = []
        invalid_indices: set[int] = set(dup_indices)
        matched_apps: list[LegalApplicationRecord] = []
        matched_facts: list[FactSourceRecord] = []
        matched_docs: list[DocumentSourceRecord] = []
        matched_laws: list[CanonicalLawRef] = []
        matched_calcs: list[CalculatorCallRecord] = []

        for idx, ref in enumerate(claim.provenance_refs):
            if idx in dup_indices:
                _record_duplicate_ref(claim.claim_id, idx, ref, self.kind, reasons, issues)
            if isinstance(ref, DecisionRuleRef):
                err, issue, app = _validate_decision_rule_ref(claim.claim_id, idx, ref, apps_by_id)
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    reasons.append(err)
                    issues.append(issue)
                elif app is not None:
                    matched_apps.append(app)
            elif isinstance(ref, UserMessageRef):
                err, issue, fact = _validate_user_message_ref(
                    claim.claim_id, idx, ref, context, facts_by_id
                )
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    reasons.append(err)
                    issues.append(issue)
                elif fact is not None:
                    matched_facts.append(fact)
            elif isinstance(ref, UserDocumentRef):
                err, issue, doc = _validate_user_document_ref(claim.claim_id, idx, ref, docs_by_key)
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    reasons.append(err)
                    issues.append(issue)
                elif doc is not None:
                    matched_docs.append(doc)
            elif isinstance(ref, CanonicalLawRef):
                err, issue, _ = _validate_canonical_law_ref(
                    claim.claim_id,
                    idx,
                    ref,
                    self.registry,
                    evidence_by_chunk,
                    as_of_date=context.as_of_date,
                )
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    reasons.append(err)
                    issues.append(issue)
                else:
                    matched_laws.append(ref)
            elif isinstance(ref, CalculatorRef):
                err, issue, call = _validate_calculator_ref(claim.claim_id, idx, ref, calc_by_id)
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    reasons.append(err)
                    issues.append(issue)
                elif call is not None:
                    matched_calcs.append(call)

        reasons.extend(
            detect_canonical_version_mixing(
                matched_laws, evidence_by_chunk, as_of_date=context.as_of_date
            )
        )

        if not any(isinstance(r, DecisionRuleRef) for r in claim.provenance_refs) or not any(
            isinstance(r, CanonicalLawRef) for r in claim.provenance_refs
        ):
            reasons.append(GuardrailV2ReasonCode.MISSING_PROVENANCE)

        for app in matched_apps:
            cited_fact_or_doc_ids = {f.fact_id for f in matched_facts} | {
                d.evidence_id for d in matched_docs
            }
            if set(app.facts_used) - cited_fact_or_doc_ids:
                reasons.append(GuardrailV2ReasonCode.APPLICATION_MISSING_REQUIRED_FACTS)
            required_chunks = set(app.legal_basis_chunk_ids or app.evidence_chunk_ids)
            cited_chunks = {law.chunk_id for law in matched_laws}
            if required_chunks and not required_chunks.issubset(cited_chunks):
                reasons.append(GuardrailV2ReasonCode.APPLICATION_MISSING_REQUIRED_LAW_REFS)
            if app.calculator_call_ids:
                cited_calc_ids = {c.call_id for c in matched_calcs}
                if not set(app.calculator_call_ids).issubset(cited_calc_ids):
                    reasons.append(GuardrailV2ReasonCode.APPLICATION_MISSING_CALCULATOR_REF)
            if claim.claimed_strength is not None and claim.claimed_strength not in {
                app.conclusion_strength,
                ClaimConclusionStrength.INSUFFICIENT_FACTS,
            }:
                reasons.append(GuardrailV2ReasonCode.STRENGTH_OVERCLAIM)
            if contradicts_application_caveats_vi(claim.text, app):
                reasons.append(GuardrailV2ReasonCode.CAVEAT_CONTRADICTION)

        if contains_overclaim_phrase_vi(claim.text):
            reasons.append(GuardrailV2ReasonCode.STRENGTH_OVERCLAIM)
        if (
            any(f.fact_verification_status == "UNVERIFIED" for f in matched_facts) or matched_docs
        ) and claims_unverified_fact_is_verified_vi(claim.text):
            reasons.append(GuardrailV2ReasonCode.UNVERIFIED_FACT_CLAIMED_VERIFIED)

        if matched_apps:
            allowed_nums: set[str] = set()
            allowed_dates: set[tuple[int, int, int]] = set()
            for app in matched_apps:
                allowed_nums |= _normalized_num_tokens(app.outcome_summary_vi)
                allowed_dates |= _extract_date_tuples(app.outcome_summary_vi)
                for caveat in app.caveats:
                    allowed_nums |= _normalized_num_tokens(caveat)
                    allowed_dates |= _extract_date_tuples(caveat)
            for call in matched_calcs:
                for val in call.values.values():
                    allowed_nums |= _value_num_tokens(val)
                    allowed_dates |= _value_date_tuples(val)
            for fact in matched_facts:
                allowed_nums |= _value_num_tokens(fact.raw_value)
                allowed_nums |= _value_num_tokens(fact.normalized_value)
                allowed_nums |= _normalized_num_tokens(fact.span_text)
                allowed_dates |= _value_date_tuples(fact.raw_value)
                allowed_dates |= _value_date_tuples(fact.normalized_value)
                allowed_dates |= _extract_date_tuples(fact.span_text)
            for doc in matched_docs:
                allowed_nums |= _normalized_num_tokens(doc.text)
                allowed_dates |= _extract_date_tuples(doc.text)
            for law in matched_laws:
                allowed_nums.add(str(law.article_number))
                if law.clause_number is not None:
                    allowed_nums.add(str(law.clause_number))

            cleaned_for_nums = _strip_phrases(_normalize_vi(claim.text), ("bộ luật lao động 2019",))
            claim_nums = _normalized_num_tokens(cleaned_for_nums)
            claim_dates = _extract_date_tuples(claim.text)
            has_num_mismatch = bool(claim_nums - allowed_nums)
            has_date_mismatch = bool(claim_dates - allowed_dates)
            if has_num_mismatch or has_date_mismatch:
                has_calc_context = bool(
                    matched_calcs or any(app.calculator_call_ids for app in matched_apps)
                )
                reasons.append(
                    GuardrailV2ReasonCode.CALCULATION_NUMERIC_MISMATCH
                    if has_calc_context
                    else GuardrailV2ReasonCode.FACT_VALUE_MISMATCH
                )

        parsed = parse_citations(claim.text)
        cited_articles = {law.article_number for law in matched_laws}
        if parsed.malformed:
            reasons.append(GuardrailV2ReasonCode.UNAUTHORIZED_LEGAL_CITATION)
        elif claim.parse_inline_references:
            for ref_item in parsed.references:
                if not any(
                    law.article_number == ref_item.article
                    and (ref_item.clause is None or law.clause_number == ref_item.clause)
                    and (ref_item.point is None or law.point_label == ref_item.point)
                    for law in matched_laws
                ):
                    reasons.append(GuardrailV2ReasonCode.UNAUTHORIZED_LEGAL_CITATION)
                    break
        else:
            cross_articles = {int(a) for a in _ANY_ARTICLE_REF_RE.findall(claim.text)}
            allowed_cross = {
                int(a)
                for app in matched_apps
                for a in _ANY_ARTICLE_REF_RE.findall(app.outcome_summary_vi)
            } | {
                int(a)
                for law in matched_laws
                if law.chunk_id in evidence_by_chunk
                for a in _ANY_ARTICLE_REF_RE.findall(evidence_by_chunk[law.chunk_id].content)
            }
            if not (cross_articles - cited_articles).issubset(allowed_cross):
                reasons.append(GuardrailV2ReasonCode.UNAUTHORIZED_LEGAL_CITATION)

        deduped = tuple(dict.fromkeys(reasons))
        valid_count = total_refs - len(invalid_indices)
        return TypedClaimVerification(
            claim_id=claim.claim_id,
            kind=self.kind,
            status=VerificationStatus.UNSUPPORTED if deduped else VerificationStatus.SUPPORTED,
            reason_codes=deduped,
            provenance_issues=tuple(issues),
            valid_ref_count=valid_count,
            total_ref_count=total_refs,
            evidence_ids=tuple(
                dict.fromkeys(
                    [a.application_id for a in matched_apps]
                    + [law.chunk_id for law in matched_laws]
                    + [c.call_id for c in matched_calcs]
                )
            ),
        )


class OptionClaimVerifier:
    """Verifier for ClaimKind.OPTION enforcing rule/law link, conditions, risks, assumptions."""

    kind = ClaimKind.OPTION

    def __init__(self, registry: Any) -> None:
        self.registry = registry

    def verify(self, claim: TypedClaim, context: GuardrailV2Context) -> TypedClaimVerification:
        total_refs = len(claim.provenance_refs)
        if not claim.provenance_refs:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=self.kind,
                status=VerificationStatus.UNSUPPORTED,
                reason_codes=(GuardrailV2ReasonCode.MISSING_PROVENANCE,),
                valid_ref_count=0,
                total_ref_count=0,
            )

        apps_by_id = {a.application_id: a for a in context.legal_applications}
        evidence_by_chunk = {ev.chunk_id: ev for ev in context.evidence_contexts}
        options_by_id = {o.option_id: o for o in context.decision_options}
        dup_indices = _find_duplicate_ref_indices(claim.provenance_refs)

        hard_reasons: list[GuardrailV2ReasonCode] = []
        partial_reasons: list[GuardrailV2ReasonCode] = []
        issues: list[ProvenanceValidationIssue] = []
        invalid_indices: set[int] = set(dup_indices)
        has_link = False
        matched_rule_ids: set[str] = set()
        matched_chunk_ids: set[str] = set()
        matched_law_refs: list[CanonicalLawRef] = []

        for idx, ref in enumerate(claim.provenance_refs):
            if idx in dup_indices:
                _record_duplicate_ref(claim.claim_id, idx, ref, self.kind, hard_reasons, issues)
            if isinstance(ref, DecisionRuleRef):
                err, issue, _ = _validate_decision_rule_ref(claim.claim_id, idx, ref, apps_by_id)
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    hard_reasons.append(err)
                    issues.append(issue)
                else:
                    has_link = True
                    matched_rule_ids.add(ref.rule_id)
            elif isinstance(ref, CanonicalLawRef):
                err, issue, _ = _validate_canonical_law_ref(
                    claim.claim_id,
                    idx,
                    ref,
                    self.registry,
                    evidence_by_chunk,
                    as_of_date=context.as_of_date,
                )
                if err is not None and issue is not None:
                    invalid_indices.add(idx)
                    hard_reasons.append(err)
                    issues.append(issue)
                else:
                    has_link = True
                    matched_chunk_ids.add(ref.chunk_id)
                    matched_law_refs.append(ref)
            else:
                _record_domain_error(
                    claim.claim_id,
                    idx,
                    ref,
                    f"OPTION claim requires rule or canonical law ref, got {ref.ref_type}",
                    invalid_indices,
                    hard_reasons,
                    issues,
                )

        hard_reasons.extend(
            detect_canonical_version_mixing(
                matched_law_refs, evidence_by_chunk, as_of_date=context.as_of_date
            )
        )

        if not has_link:
            hard_reasons.append(GuardrailV2ReasonCode.MISSING_PROVENANCE)

        if contains_overclaim_phrase_vi(claim.text):
            hard_reasons.append(GuardrailV2ReasonCode.OPTION_CERTAINTY_OVERCLAIM)

        option = options_by_id.get(claim.option_id) if claim.option_id is not None else None
        if claim.option_id is not None and option is None:
            hard_reasons.append(GuardrailV2ReasonCode.OPTION_NOT_FOUND)
        else:
            if option is not None:
                linked_rules = set(option.linked_rule_ids)
                if linked_rules and (
                    not linked_rules.issubset(matched_rule_ids)
                    or bool(matched_rule_ids - linked_rules)
                ):
                    hard_reasons.append(GuardrailV2ReasonCode.APPLICATION_RULE_MISMATCH)
                linked_chunks = set(option.linked_chunk_ids)
                if linked_chunks and not linked_chunks.issubset(matched_chunk_ids):
                    hard_reasons.append(GuardrailV2ReasonCode.APPLICATION_MISSING_REQUIRED_LAW_REFS)
            has_cond = (
                bool(option.condition_vi.strip())
                if option is not None
                else bool(claim.has_condition)
            )
            has_risks = bool(option.risks_vi) if option is not None else bool(claim.has_risks)
            has_assump = (
                bool(option.assumptions_vi) if option is not None else bool(claim.has_assumptions)
            )
            if not has_cond:
                hard_reasons.append(GuardrailV2ReasonCode.MISSING_OPTION_CONDITION)
            if not has_risks:
                partial_reasons.append(GuardrailV2ReasonCode.MISSING_OPTION_RISKS)
            if not has_assump:
                partial_reasons.append(GuardrailV2ReasonCode.MISSING_OPTION_ASSUMPTIONS)

        valid_count = total_refs - len(invalid_indices)
        if hard_reasons:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=self.kind,
                status=VerificationStatus.UNSUPPORTED,
                reason_codes=tuple(dict.fromkeys([*hard_reasons, *partial_reasons])),
                provenance_issues=tuple(issues),
                valid_ref_count=valid_count,
                total_ref_count=total_refs,
            )
        if partial_reasons:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=self.kind,
                status=VerificationStatus.PARTIALLY_SUPPORTED,
                reason_codes=tuple(dict.fromkeys(partial_reasons)),
                provenance_issues=tuple(issues),
                valid_ref_count=valid_count,
                total_ref_count=total_refs,
            )
        return TypedClaimVerification(
            claim_id=claim.claim_id,
            kind=self.kind,
            status=VerificationStatus.SUPPORTED,
            provenance_issues=tuple(issues),
            valid_ref_count=valid_count,
            total_ref_count=total_refs,
        )


class RecommendationClaimVerifier:
    """Verifier for ClaimKind.RECOMMENDATION enforcing bounded action + hedging policy."""

    kind = ClaimKind.RECOMMENDATION

    def __init__(self, registry: Any) -> None:
        self.registry = registry

    def verify(self, claim: TypedClaim, context: GuardrailV2Context) -> TypedClaimVerification:
        total_refs = len(claim.provenance_refs)
        if not claim.provenance_refs:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=self.kind,
                status=VerificationStatus.UNSUPPORTED,
                reason_codes=(GuardrailV2ReasonCode.MISSING_PROVENANCE,),
                valid_ref_count=0,
                total_ref_count=0,
            )

        facts_by_id = {f.fact_id: f for f in context.facts}
        docs_by_key = {(d.document_id, d.evidence_id): d for d in context.documents}
        calc_by_id = {c.call_id: c for c in context.calculator_calls}
        apps_by_id = {a.application_id: a for a in context.legal_applications}
        evidence_by_chunk = {ev.chunk_id: ev for ev in context.evidence_contexts}
        dup_indices = _find_duplicate_ref_indices(claim.provenance_refs)

        reasons: list[GuardrailV2ReasonCode] = []
        issues: list[ProvenanceValidationIssue] = []
        invalid_indices: set[int] = set(dup_indices)
        matched_law_refs: list[CanonicalLawRef] = []

        for idx, ref in enumerate(claim.provenance_refs):
            if idx in dup_indices:
                _record_duplicate_ref(claim.claim_id, idx, ref, self.kind, reasons, issues)
            err: GuardrailV2ReasonCode | None = None
            issue: ProvenanceValidationIssue | None = None
            if isinstance(ref, UserMessageRef):
                err, issue, _ = _validate_user_message_ref(
                    claim.claim_id, idx, ref, context, facts_by_id
                )
            elif isinstance(ref, UserDocumentRef):
                err, issue, _ = _validate_user_document_ref(claim.claim_id, idx, ref, docs_by_key)
            elif isinstance(ref, CanonicalLawRef):
                err, issue, _ = _validate_canonical_law_ref(
                    claim.claim_id,
                    idx,
                    ref,
                    self.registry,
                    evidence_by_chunk,
                    as_of_date=context.as_of_date,
                )
                if err is None:
                    matched_law_refs.append(ref)
            elif isinstance(ref, CalculatorRef):
                err, issue, _ = _validate_calculator_ref(claim.claim_id, idx, ref, calc_by_id)
            else:
                err, issue, _ = _validate_decision_rule_ref(claim.claim_id, idx, ref, apps_by_id)
            if err is not None and issue is not None:
                invalid_indices.add(idx)
                reasons.append(err)
                issues.append(issue)

        reasons.extend(
            detect_canonical_version_mixing(
                matched_law_refs, evidence_by_chunk, as_of_date=context.as_of_date
            )
        )

        if claim.action_category not in ALLOWED_BOUNDED_ACTION_CATEGORIES:
            reasons.append(GuardrailV2ReasonCode.UNBOUNDED_RECOMMENDATION_ACTION)
        if contains_legal_advice_overclaim_vi(claim.text):
            reasons.append(GuardrailV2ReasonCode.HEDGING_POLICY_VIOLATION)

        deduped = tuple(dict.fromkeys(reasons))
        valid_count = total_refs - len(invalid_indices)
        return TypedClaimVerification(
            claim_id=claim.claim_id,
            kind=self.kind,
            status=VerificationStatus.UNSUPPORTED if deduped else VerificationStatus.SUPPORTED,
            reason_codes=deduped,
            provenance_issues=tuple(issues),
            valid_ref_count=valid_count,
            total_ref_count=total_refs,
        )


class ClaimVerifierRegistry:
    """Closed ClaimKind -> ClaimVerifier registry with fail-closed exception containment."""

    def __init__(self, verifiers: Mapping[ClaimKind, ClaimVerifier]) -> None:
        missing = sorted(kind.value for kind in ClaimKind if kind not in verifiers)
        if missing:
            raise ValueError(f"missing ClaimVerifier registrations for: {missing}")
        self._verifiers = dict(verifiers)

    def get(self, kind: ClaimKind) -> ClaimVerifier:
        return self._verifiers[kind]

    def verify_claim(
        self, claim: TypedClaim, context: GuardrailV2Context
    ) -> TypedClaimVerification:
        """Execute the registered verifier fail-closed without leaking exception strings."""
        verifier = self._verifiers.get(claim.kind)
        if verifier is None:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=claim.kind,
                status=VerificationStatus.UNSUPPORTED,
                reason_codes=(GuardrailV2ReasonCode.UNREGISTERED_CLAIM_KIND,),
                valid_ref_count=0,
                total_ref_count=len(claim.provenance_refs),
            )
        try:
            return verifier.verify(claim, context)
        except Exception:
            return TypedClaimVerification(
                claim_id=claim.claim_id,
                kind=claim.kind,
                status=VerificationStatus.UNSUPPORTED,
                reason_codes=(GuardrailV2ReasonCode.INTERNAL_VERIFIER_ERROR,),
                valid_ref_count=0,
                total_ref_count=len(claim.provenance_refs),
            )


def default_verifier_registry(
    citation_service: CitationGuardrailService,
) -> ClaimVerifierRegistry:
    """Create the default 6-verifier registry wrapping an existing CitationGuardrailService."""
    ensure_locked_citation_thresholds(citation_service)
    registry = citation_service.registry
    return ClaimVerifierRegistry(
        {
            ClaimKind.FACT: FactClaimVerifier(),
            ClaimKind.LEGAL: LegalCitationClaimVerifier(citation_service),
            ClaimKind.CALCULATION: CalculationClaimVerifier(registry),
            ClaimKind.APPLICATION: ApplicationClaimVerifier(registry),
            ClaimKind.OPTION: OptionClaimVerifier(registry),
            ClaimKind.RECOMMENDATION: RecommendationClaimVerifier(registry),
        }
    )

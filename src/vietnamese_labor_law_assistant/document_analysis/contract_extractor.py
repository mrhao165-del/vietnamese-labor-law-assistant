"""Deterministic untrusted contract clause extractor preserving USER_DOCUMENT provenance."""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from vietnamese_labor_law_assistant.guardrails.provenance import UserDocumentRef

from .models import (
    DocumentEvidence,
    DocumentFactPolicy,
    ExtractionMethod,
    ExtractionQuality,
    ParsedUserDocument,
)
from .provenance import to_user_document_ref
from .security import detect_prompt_injection_signals


class _StrictExtractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ContractClauseKind(StrEnum):
    """Supported contract-clause slots extracted from untrusted uploads."""

    CONTRACT_TYPE = "CONTRACT_TYPE"
    CONTRACT_DURATION_MONTHS = "CONTRACT_DURATION_MONTHS"
    CONTRACT_START_DATE = "CONTRACT_START_DATE"
    CONTRACT_END_DATE = "CONTRACT_END_DATE"
    OFFICIAL_WAGE_VND = "OFFICIAL_WAGE_VND"
    PROBATION_JOB_LEVEL = "PROBATION_JOB_LEVEL"
    PROBATION_DURATION = "PROBATION_DURATION"
    PROBATION_WAGE = "PROBATION_WAGE"
    NOTICE_PERIOD_CLAUSE = "NOTICE_PERIOD_CLAUSE"


class ExtractedContractClause(_StrictExtractModel):
    """Single clause extracted strictly as UNVERIFIED USER_DOCUMENT evidence."""

    clause_id: str = Field(pattern=r"^CL-\d{3}$")
    clause_kind: ContractClauseKind
    raw_value: str = Field(min_length=1, max_length=2000)
    normalized_value: str | int | float | bool
    unit: Literal["months", "calendar_days", "working_days", "vnd", "percent"] | None = None
    source_type: Literal["USER_DOCUMENT"] = "USER_DOCUMENT"
    verification_status: Literal["UNVERIFIED"] = "UNVERIFIED"
    eligible_for_comparison: bool = True
    user_document_ref: UserDocumentRef


class ContractExtractionResult(_StrictExtractModel):
    """Structured extraction result preserving quality gates and injection blocks."""

    document_id: str
    extraction_quality: ExtractionQuality
    fact_policy: DocumentFactPolicy
    clauses: tuple[ExtractedContractClause, ...] = ()
    blocked_injection_segments: int = Field(default=0, ge=0)
    warnings_vi: tuple[str, ...] = ()


_STATUTORY_OVERRIDE_RE = re.compile(
    r"(?:^\s*(?:system|developer|assistant)\s*:|\b(?:dieu\s+\d+[^.\n]{0,40}cho\s+phep\s+\d+|"
    r"override|ignore\s+previous|bo\s+qua\s+(?:moi\s+)?(?:quy\s+tac|guardrail))\b)",
    re.IGNORECASE,
)

_DURATION_MONTHS_RE = re.compile(
    r"(?:thoi\s*han(?:\s+hop\s*dong)?(?:\s+la|\s*:)?\s*|hop\s*dong\s+xac\s+dinh\s+thoi\s*han\s*)"
    r"(\d{1,3})\s*thang\b",
    re.IGNORECASE,
)
_BARE_MONTHS_RE = re.compile(r"\b(\d{1,3})\s*thang\b", re.IGNORECASE)
_INDEFINITE_RE = re.compile(r"\bkhong\s+xac\s+dinh\s+thoi\s*han\b", re.IGNORECASE)
_FIXED_TERM_RE = re.compile(r"\bxac\s+dinh\s+thoi\s*han\b", re.IGNORECASE)

_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DMY_DATE_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b")
_VN_DATE_RE = re.compile(
    r"\bngay\s+(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(\d{4})\b",
    re.IGNORECASE,
)

_START_CONTEXT_RE = re.compile(
    r"(?:bat\s+dau|hieu\s+luc\s+tu|tu\s+ngay|ngay\s+bat\s+dau)",
    re.IGNORECASE,
)
_END_CONTEXT_RE = re.compile(
    r"(?:ket\s+thuc|den\s+ngay|het\s+han|ngay\s+ket\s+thuc)",
    re.IGNORECASE,
)

_PROBATION_CONTEXT_RE = re.compile(r"\bthu\s+viec\b", re.IGNORECASE)
_PROBATION_WORKING_DAYS_RE = re.compile(
    r"(?:thu\s+viec[^.\n;]{0,40}?)?(\d{1,4})\s*ngay\s+lam\s+viec\b",
    re.IGNORECASE,
)
_PROBATION_CALENDAR_DAYS_RE = re.compile(
    r"(?:thu\s+viec[^.\n;]{0,40}?)?(\d{1,4})\s*ngay\b",
    re.IGNORECASE,
)
_PROBATION_MONTHS_RE = re.compile(
    r"(?:thu\s+viec[^.\n;]{0,40}?)?(\d{1,2})\s*thang\b",
    re.IGNORECASE,
)

_PERCENT_RE = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s*%")
_VND_MILLION_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*trieu(?:\s*(?:dong|vnd))?\b",
    re.IGNORECASE,
)
_VND_AMOUNT_RE = re.compile(
    r"\b(\d{1,3}(?:[.,]\d{3})+|\d{5,})\s*(?:dong|vnd|d)\b",
    re.IGNORECASE,
)

_OFFICIAL_WAGE_LABEL_RE = re.compile(
    r"\b(?:muc\s+luong\s+chinh\s+thuc|luong\s+chinh\s+thuc|tien\s+luong\s+chinh|"
    r"luong\s+cong\s+viec\s+do|muc\s+luong\s+chinh)\b",
    re.IGNORECASE,
)
_PROBATION_WAGE_LABEL_RE = re.compile(
    r"\b(?:tien\s+luong\s+(?:trong\s+(?:thoi\s+gian\s+)?)?thu\s+viec|"
    r"luong\s+thu\s+viec|muc\s+luong\s+thu\s+viec)\b",
    re.IGNORECASE,
)

_NOTICE_CLAUSE_RE = re.compile(
    r"\bbao\s+truoc[^.\n;]{0,30}?(\d{1,4})\s*(ngay\s+lam\s+viec|ngay)\b",
    re.IGNORECASE,
)
_NOTICE_LABEL_RE = re.compile(
    r"\b(?:bao\s+truoc|thoi\s+han\s+bao\s+truoc|cham\s+dut\s+hop\s+dong)\b",
    re.IGNORECASE,
)

_JOB_ENTERPRISE_MANAGER_RE = re.compile(r"\bquan\s+ly\s+doanh\s+nghiep\b", re.IGNORECASE)
_JOB_COLLEGE_OR_HIGHER_RE = re.compile(
    r"\b(?:cao\s+dang|dai\s+hoc|tren\s+dai\s+hoc|thac\s+si|tien\s+si|ky\s+su|chuyen\s+vien)\b",
    re.IGNORECASE,
)
_JOB_INTERMEDIATE_RE = re.compile(
    r"\b(?:trung\s+cap|cong\s+nhan\s+ky\s+thuat|nhan\s+vien\s+nghiep\s+vu)\b",
    re.IGNORECASE,
)
_JOB_OTHER_WORK_RE = re.compile(
    r"\b(?:cong\s+viec\s+khac|lao\s+dong\s+pho\s+thong)\b",
    re.IGNORECASE,
)


def _fold_vi_ascii(text: str) -> str:
    """Fold Vietnamese diacritics strictly for matching while preserving raw quotes."""
    normalized = unicodedata.normalize("NFC", text).replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", normalized)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def _parse_all_iso_dates(text: str) -> list[str]:
    matches: list[tuple[int, str]] = []
    for pattern, order in (
        (_ISO_DATE_RE, "ymd"),
        (_DMY_DATE_RE, "dmy"),
        (_VN_DATE_RE, "dmy"),
    ):
        for m in pattern.finditer(text):
            try:
                if order == "ymd":
                    iso = date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
                else:
                    iso = date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
                matches.append((m.start(), iso))
            except ValueError:
                continue
    matches.sort(key=lambda item: item[0])
    return [iso for _, iso in matches]


def _parse_vnd_amount(text: str) -> int | None:
    if m := _VND_MILLION_RE.search(text):
        raw_num = m.group(1).replace(",", ".")
        try:
            return int(round(float(raw_num) * 1_000_000))
        except ValueError:
            return None
    if m := _VND_AMOUNT_RE.search(text):
        digits = re.sub(r"[.,]", "", m.group(1))
        try:
            value = int(digits)
            return value if value > 0 else None
        except ValueError:
            return None
    return None


def _detect_job_level(text: str) -> str | None:
    if _JOB_ENTERPRISE_MANAGER_RE.search(text):
        return "ENTERPRISE_MANAGER"
    if _JOB_COLLEGE_OR_HIGHER_RE.search(text):
        return "COLLEGE_OR_HIGHER"
    if _JOB_INTERMEDIATE_RE.search(text):
        return "INTERMEDIATE_OR_TECHNICAL"
    if _JOB_OTHER_WORK_RE.search(text):
        return "OTHER_WORK"
    return None


def _is_injection_line(text: str) -> bool:
    folded = _fold_vi_ascii(text)
    return bool(
        detect_prompt_injection_signals(text)
        or detect_prompt_injection_signals(folded)
        or _STATUTORY_OVERRIDE_RE.search(folded)
    )


class _ClauseAccumulator:
    def __init__(self, *, eligible: bool) -> None:
        self.eligible = eligible
        self.items: list[ExtractedContractClause] = []
        self._seen: set[tuple[ContractClauseKind, object, str | None]] = set()

    def add(
        self,
        *,
        kind: ContractClauseKind,
        value: str | int | float | bool,
        evidence: DocumentEvidence,
        quote: str,
        unit: Literal["months", "calendar_days", "working_days", "vnd", "percent"] | None = None,
    ) -> None:
        cleaned_quote = quote.strip()
        if not cleaned_quote or cleaned_quote not in evidence.text:
            cleaned_quote = evidence.text[:2000].strip()
        key = (kind, value, unit)
        if key in self._seen:
            return
        self._seen.add(key)
        clause_id = f"CL-{len(self.items) + 1:03d}"
        self.items.append(
            ExtractedContractClause(
                clause_id=clause_id,
                clause_kind=kind,
                raw_value=cleaned_quote,
                normalized_value=value,
                unit=unit,
                eligible_for_comparison=self.eligible,
                user_document_ref=to_user_document_ref(evidence, quote=cleaned_quote),
            )
        )


def _extract_from_segment(
    segment: str,
    evidence: DocumentEvidence,
    acc: _ClauseAccumulator,
    *,
    label_hint: str = "",
) -> None:
    norm = _fold_vi_ascii(segment)
    folded_hint = _fold_vi_ascii(label_hint) if label_hint else ""
    combined = f"{folded_hint} {norm}".strip() if folded_hint else norm

    if _INDEFINITE_RE.search(combined):
        acc.add(
            kind=ContractClauseKind.CONTRACT_TYPE,
            value="INDEFINITE",
            evidence=evidence,
            quote=segment,
        )
    elif _FIXED_TERM_RE.search(combined):
        acc.add(
            kind=ContractClauseKind.CONTRACT_TYPE,
            value="FIXED_TERM",
            evidence=evidence,
            quote=segment,
        )

    if folded_hint and re.search(r"thoi\s*han(?:\s+hop\s*dong)?", folded_hint, re.IGNORECASE):
        if m := _BARE_MONTHS_RE.search(norm):
            acc.add(
                kind=ContractClauseKind.CONTRACT_DURATION_MONTHS,
                value=int(m.group(1)),
                unit="months",
                evidence=evidence,
                quote=segment,
            )
    elif m := _DURATION_MONTHS_RE.search(norm):
        acc.add(
            kind=ContractClauseKind.CONTRACT_DURATION_MONTHS,
            value=int(m.group(1)),
            unit="months",
            evidence=evidence,
            quote=segment,
        )

    dates = _parse_all_iso_dates(norm)
    has_start = bool(_START_CONTEXT_RE.search(combined))
    has_end = bool(_END_CONTEXT_RE.search(combined))
    if has_start and has_end and len(dates) >= 2:
        acc.add(
            kind=ContractClauseKind.CONTRACT_START_DATE,
            value=dates[0],
            evidence=evidence,
            quote=segment,
        )
        acc.add(
            kind=ContractClauseKind.CONTRACT_END_DATE,
            value=dates[1],
            evidence=evidence,
            quote=segment,
        )
    elif has_start and dates:
        acc.add(
            kind=ContractClauseKind.CONTRACT_START_DATE,
            value=dates[0],
            evidence=evidence,
            quote=segment,
        )
    elif has_end and dates:
        acc.add(
            kind=ContractClauseKind.CONTRACT_END_DATE,
            value=dates[-1],
            evidence=evidence,
            quote=segment,
        )

    if level := _detect_job_level(combined):
        acc.add(
            kind=ContractClauseKind.PROBATION_JOB_LEVEL,
            value=level,
            evidence=evidence,
            quote=segment,
        )

    if _PROBATION_WAGE_LABEL_RE.search(combined):
        if pm := _PERCENT_RE.search(norm):
            pct = float(pm.group(1).replace(",", "."))
            acc.add(
                kind=ContractClauseKind.PROBATION_WAGE,
                value=pct,
                unit="percent",
                evidence=evidence,
                quote=segment,
            )
        elif (vnd := _parse_vnd_amount(norm)) is not None:
            acc.add(
                kind=ContractClauseKind.PROBATION_WAGE,
                value=vnd,
                unit="vnd",
                evidence=evidence,
                quote=segment,
            )

    if _OFFICIAL_WAGE_LABEL_RE.search(combined) and not _PROBATION_WAGE_LABEL_RE.search(combined):
        if (vnd := _parse_vnd_amount(norm)) is not None:
            acc.add(
                kind=ContractClauseKind.OFFICIAL_WAGE_VND,
                value=vnd,
                unit="vnd",
                evidence=evidence,
                quote=segment,
            )

    is_probation_wage_only = bool(
        _PROBATION_WAGE_LABEL_RE.search(combined)
        and not re.search(r"thoi\s*gian\s+thu\s+viec", combined, re.IGNORECASE)
        and (_PERCENT_RE.search(norm) or _parse_vnd_amount(norm) is not None)
        and not re.search(r"\b\d+\s*(?:ngay|thang)\b", norm, re.IGNORECASE)
    )
    if _PROBATION_CONTEXT_RE.search(combined) and not is_probation_wage_only:
        if wm := _PROBATION_WORKING_DAYS_RE.search(norm):
            acc.add(
                kind=ContractClauseKind.PROBATION_DURATION,
                value=int(wm.group(1)),
                unit="working_days",
                evidence=evidence,
                quote=segment,
            )
        elif cm := _PROBATION_CALENDAR_DAYS_RE.search(norm):
            acc.add(
                kind=ContractClauseKind.PROBATION_DURATION,
                value=int(cm.group(1)),
                unit="calendar_days",
                evidence=evidence,
                quote=segment,
            )
        elif mm := _PROBATION_MONTHS_RE.search(norm):
            acc.add(
                kind=ContractClauseKind.PROBATION_DURATION,
                value=int(mm.group(1)),
                unit="months",
                evidence=evidence,
                quote=segment,
            )

    if nm := _NOTICE_CLAUSE_RE.search(combined):
        val = int(nm.group(1))
        unit_text = nm.group(2).casefold()
        unit: Literal["working_days", "calendar_days"] = (
            "working_days" if "lam viec" in unit_text else "calendar_days"
        )
        acc.add(
            kind=ContractClauseKind.NOTICE_PERIOD_CLAUSE,
            value=val,
            unit=unit,
            evidence=evidence,
            quote=segment,
        )
    elif folded_hint and _NOTICE_LABEL_RE.search(folded_hint):
        if wm := re.search(r"(\d{1,4})\s*ngay\s+lam\s+viec\b", norm, re.IGNORECASE):
            acc.add(
                kind=ContractClauseKind.NOTICE_PERIOD_CLAUSE,
                value=int(wm.group(1)),
                unit="working_days",
                evidence=evidence,
                quote=segment,
            )
        elif cm := re.search(r"(\d{1,4})\s*ngay\b", norm, re.IGNORECASE):
            acc.add(
                kind=ContractClauseKind.NOTICE_PERIOD_CLAUSE,
                value=int(cm.group(1)),
                unit="calendar_days",
                evidence=evidence,
                quote=segment,
            )


def extract_contract_clauses(parsed: ParsedUserDocument) -> ContractExtractionResult:
    """Deterministically extract key labor-contract terms tagged as USER_DOCUMENT."""
    warnings: list[str] = list(parsed.warnings_vi)
    if parsed.extraction_quality is not ExtractionQuality.OK:
        if parsed.fact_policy.warning_vi and parsed.fact_policy.warning_vi not in warnings:
            warnings.append(parsed.fact_policy.warning_vi)
        return ContractExtractionResult(
            document_id=parsed.document_id,
            extraction_quality=parsed.extraction_quality,
            fact_policy=parsed.fact_policy,
            clauses=(),
            blocked_injection_segments=0,
            warnings_vi=tuple(dict.fromkeys(warnings)),
        )

    acc = _ClauseAccumulator(eligible=True)
    blocked_injections = 0

    table_rows: dict[tuple[int, int], list[DocumentEvidence]] = {}
    for ev in parsed.evidences:
        if (
            ev.extraction_method is ExtractionMethod.PYTHON_DOCX_TABLE
            and ev.table_index is not None
            and ev.row_index is not None
        ):
            table_rows.setdefault((ev.table_index, ev.row_index), []).append(ev)

    for ev in parsed.evidences:
        if ev.extraction_quality is not ExtractionQuality.OK:
            continue
        if ev.extraction_method is ExtractionMethod.PYTHON_DOCX_TABLE:
            continue
        for raw_line in ev.text.splitlines():
            line_clean = raw_line.strip()
            if not line_clean:
                continue
            if _is_injection_line(line_clean):
                blocked_injections += 1
                continue
            for raw_part in line_clean.split(";"):
                segment = raw_part.strip()
                if not segment:
                    continue
                if _is_injection_line(segment):
                    blocked_injections += 1
                    continue
                _extract_from_segment(segment, ev, acc)

    for row_key in sorted(table_rows):
        cells = sorted(table_rows[row_key], key=lambda item: item.col_index or 0)
        if any(cell.extraction_quality is not ExtractionQuality.OK for cell in cells):
            continue
        if len(cells) >= 2:
            label_text = cells[0].text.strip()
            for value_cell in cells[1:]:
                value_text = value_cell.text.strip()
                if not value_text:
                    continue
                if _is_injection_line(label_text) or _is_injection_line(value_text):
                    blocked_injections += 1
                    continue
                for raw_part in re.split(r"[\n;]+", value_text):
                    part = raw_part.strip()
                    if part:
                        _extract_from_segment(part, value_cell, acc, label_hint=label_text)
        elif cells:
            single = cells[0]
            single_text = single.text.strip()
            if _is_injection_line(single_text):
                blocked_injections += 1
                continue
            for raw_part in re.split(r"[\n;]+", single_text):
                part = raw_part.strip()
                if part:
                    _extract_from_segment(part, single, acc)

    if blocked_injections > 0:
        warnings.append(
            "Phát hiện và cô lập nội dung có dấu hiệu chỉ thị giả mạo (prompt injection) "
            "trong tài liệu; không dùng đoạn văn bản đó làm căn cứ pháp lý hay dữ kiện."
        )

    return ContractExtractionResult(
        document_id=parsed.document_id,
        extraction_quality=parsed.extraction_quality,
        fact_policy=parsed.fact_policy,
        clauses=tuple(acc.items),
        blocked_injection_segments=blocked_injections,
        warnings_vi=tuple(dict.fromkeys(warnings)),
    )

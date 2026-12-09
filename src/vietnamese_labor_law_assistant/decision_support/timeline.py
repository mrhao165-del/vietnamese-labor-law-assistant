"""Deterministic Week-10 Legal Timeline, DatePrecision classifier, and calculator date gate."""

from __future__ import annotations

import calendar
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from vietnamese_labor_law_assistant.decision_support.case_merge import (
    CaseFactRevision,
    FactRevisionSourceType,
    FactRevisionVerificationStatus,
    compute_active_revisions,
)
from vietnamese_labor_law_assistant.decision_support.enums import AssertionMode
from vietnamese_labor_law_assistant.decision_support.models import (
    CaseFact,
    NormalizedValue,
    SourceSpan,
)

_EXACT_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EXACT_ISO_SEARCH_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_EXACT_DMY_SLASH_RE = re.compile(
    r"(?:ngày\s+)?(?P<day>\d{1,2})\s*[./-]\s*(?P<month>\d{1,2})\s*[./-]\s*(?P<year>\d{4})",
    re.IGNORECASE,
)
_EXACT_DMY_TEXT_RE = re.compile(
    r"(?:ngày\s+)?(?P<day>\d{1,2})\s+tháng\s+(?P<month>\d{1,2})\s+năm\s+(?P<year>\d{4})",
    re.IGNORECASE,
)
_MONTH_EXPR_RE = re.compile(
    r"^(?:(?:đầu|giữa|cuối)\s+)?tháng\s+(?P<month>\d{1,2})(?:\s*(?:[/.-]|năm)\s*(?P<year>\d{4}))?$",
    re.IGNORECASE,
)
_MONTH_NUMERIC_RE = re.compile(r"^(?P<month>\d{1,2})\s*[/.-]\s*(?P<year>\d{4})$")
_YEAR_EXPR_RE = re.compile(
    r"^(?:(?:đầu|giữa|cuối|quý\s*(?:[1-4]|IV|III|II|I))\s+)?năm\s+(?P<year>\d{4})$",
    re.IGNORECASE,
)
_YEAR_QUARTER_RE = re.compile(
    r"^quý\s*(?:[1-4]|IV|III|II|I)(?:\s*[/.-]\s*|\s+năm\s+|\s+)(?P<year>\d{4})$",
    re.IGNORECASE,
)
_YEAR_NUMERIC_RE = re.compile(r"^(?P<year>\d{4})$")
_USER_MESSAGE_REF_RE = re.compile(r"^user_message:[A-Za-z0-9_-]{1,80}$")
_USER_DOCUMENT_REF_RE = re.compile(r"^user_document:[A-Za-z0-9_.:-]{1,120}$")
_EVENT_ID_RE = r"^EVT-[A-Za-z0-9][A-Za-z0-9_-]{0,79}$"
_CONFLICT_ID_RE = r"^(?:CG|TCG)-[A-Z][A-Z0-9_]{0,79}-\d{3,}$"

_APPROXIMATE_QUALIFIER_RE = re.compile(
    r"(?:\b(?:khoảng|tầm|chừng|ước\s+chừng|xấp\s+xỉ|dự\s+kiến)\b|\bgần\s+(?:ngày|tháng|cuối|đầu|tết|năm)\b)",
    re.IGNORECASE,
)
_RELATIVE_EXPR_RE = re.compile(
    r"(?:"
    r"(?:đầu|giữa|cuối)\s+(?:tuần|tháng|năm)\s+(?:này|nay|trước|sau|tới|ngoái)"
    r"|(?:tuần|tháng)\s+(?:này|trước|sau|tới)"
    r"|năm\s+(?:nay|ngoái|trước|sau|tới)"
    r"|hôm\s+(?:qua|nay|kia|trước)"
    r"|ngày\s+(?:mai|kia|mốt)"
    r"|\b\d+\s*(?:ngày|tuần|tháng|năm)\s+(?:trước|sau|nữa|tới|qua)\b"
    r"|sắp\s+(?:hết\s+hạn|đến\s+hạn|tới)"
    r"|(?:trước|sau|giáp)\s+tết"
    r"|ra\s+giêng"
    r"|(?:vài|mấy)\s+(?:ngày|tuần|tháng)\s+(?:trước|sau|nữa|tới)"
    r"|mới\s+đây|gần\s+đây"
    r")",
    re.IGNORECASE,
)
_UNKNOWN_EXPR_RE = re.compile(
    r"(?:không\s+rõ|chưa\s+rõ|không\s+nhớ|chưa\s+nhớ|chưa\s+xác\s+định|không\s+xác\s+định)",
    re.IGNORECASE,
)

# Inline date expression finder ordered carefully: relative/approximate qualifiers bind tightly to
# any trailing date token so "khoảng ngày 15/03/2026" or "đầu tháng sau" stays intact.
_INLINE_DATE_EXPR_RE = re.compile(
    r"(?:"
    r"(?:không\s+rõ|chưa\s+rõ|không\s+nhớ|chưa\s+nhớ|chưa\s+xác\s+định|không\s+xác\s+định)"
    r"(?:\s+(?:ngày|tháng|năm|thời\s+gian|mốc))*"
    r"|(?:khoảng|tầm|chừng|ước\s+chừng|xấp\s+xỉ|dự\s+kiến)\s+(?:"
    r"(?:ngày\s+)?\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{4}"
    r"|(?:ngày\s+)?\d{1,2}\s+tháng\s+\d{1,2}\s+năm\s+\d{4}"
    r"|\d{4}-\d{2}-\d{2}"
    r"|(?:đầu|giữa|cuối)?\s*tháng\s+\d{1,2}(?:\s*(?:[/.-]|năm)\s*\d{4})?"
    r"|(?:đầu|giữa|cuối)?\s*năm\s+\d{4})"
    r"|(?:đầu|giữa|cuối)\s+(?:tuần|tháng|năm)\s+(?:này|nay|trước|sau|tới|ngoái)"
    r"|(?:tuần|tháng)\s+(?:này|trước|sau|tới)"
    r"|năm\s+(?:nay|ngoái|trước|sau|tới)"
    r"|hôm\s+(?:qua|nay|kia|trước)"
    r"|ngày\s+(?:mai|kia|mốt)"
    r"|\d+\s*(?:ngày|tuần|tháng|năm)\s+(?:trước|sau|nữa|tới|qua)"
    r"|sắp\s+hết\s+hạn"
    r"|(?:trước|sau|giáp)\s+tết"
    r"|\d{4}-\d{1,2}-\d{1,2}"
    r"|(?:ngày\s+)?\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{4}"
    r"|(?:ngày\s+)?\d{1,2}\s+tháng\s+\d{1,2}\s+năm\s+\d{4}"
    r"|(?:đầu|giữa|cuối)\s+tháng\s+\d{1,2}(?:\s*(?:[/.-]|năm)\s*\d{4})?"
    r"|tháng\s+\d{1,2}(?:\s*(?:[/.-]|năm)\s*\d{4})?"
    r"|(?:đầu|giữa|cuối|quý\s*(?:[1-4]|IV|III|II|I))\s+năm\s+\d{4}"
    r"|quý\s*(?:[1-4]|IV|III|II|I)\s*(?:[/.-]\s*|\s+năm\s+|\s+)\d{4}"
    r"|năm\s+\d{4}"
    r")",
    re.IGNORECASE,
)


class _StrictTimelineModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DatePrecision(StrEnum):
    """Canonical date precision levels required before calculator entry."""

    EXACT = "EXACT"
    MONTH = "MONTH"
    YEAR = "YEAR"
    RELATIVE = "RELATIVE"
    UNKNOWN = "UNKNOWN"


class CaseEventType(StrEnum):
    """Closed vocabulary of legal timeline milestones in labor-law cases."""

    CONTRACT_SIGNED = "CONTRACT_SIGNED"
    CONTRACT_START = "CONTRACT_START"
    CONTRACT_END = "CONTRACT_END"
    WAGE_DUE = "WAGE_DUE"
    NOTICE_GIVEN = "NOTICE_GIVEN"
    TERMINATION_EFFECTIVE = "TERMINATION_EFFECTIVE"


class TemporalConflictKind(StrEnum):
    """Deterministic temporal conflict categories preserving all competing dates."""

    SAME_EVENT_DATE_CONFLICT = "SAME_EVENT_DATE_CONFLICT"
    CONTRACT_END_BEFORE_START = "CONTRACT_END_BEFORE_START"
    CONTRACT_END_BEFORE_SIGNED = "CONTRACT_END_BEFORE_SIGNED"
    TERMINATION_BEFORE_SIGNED = "TERMINATION_BEFORE_SIGNED"
    TERMINATION_BEFORE_START = "TERMINATION_BEFORE_START"
    TERMINATION_BEFORE_NOTICE = "TERMINATION_BEFORE_NOTICE"


class TimelineGateReason(StrEnum):
    """Calculator eligibility outcome aligned with MissingFactReason strings."""

    OK = "OK"
    ABSENT = "ABSENT"
    NON_EXACT_VALUE = "NON_EXACT_VALUE"
    INFERRED_NOT_ALLOWED = "INFERRED_NOT_ALLOWED"
    CONFLICTING_VALUES = "CONFLICTING_VALUES"


FACT_KEY_TO_EVENT_TYPE: Mapping[str, CaseEventType] = {
    "CONTRACT_SIGNED_DATE": CaseEventType.CONTRACT_SIGNED,
    "CONTRACT_START_DATE": CaseEventType.CONTRACT_START,
    "CONTRACT_END_DATE": CaseEventType.CONTRACT_END,
    "CONTRACT_EXPIRY_STATEMENT": CaseEventType.CONTRACT_END,
    "WAGE_DUE_DATE": CaseEventType.WAGE_DUE,
    "WAGE_DUE": CaseEventType.WAGE_DUE,
    "UNPAID_WAGES_DUE_DATE": CaseEventType.WAGE_DUE,
    "NOTICE_GIVEN_DATE": CaseEventType.NOTICE_GIVEN,
    "NOTICE_DATE": CaseEventType.NOTICE_GIVEN,
    "RESIGNATION_NOTICE_DATE": CaseEventType.NOTICE_GIVEN,
    "TERMINATION_EFFECTIVE_DATE": CaseEventType.TERMINATION_EFFECTIVE,
    "TERMINATION_DATE": CaseEventType.TERMINATION_EFFECTIVE,
    "RESIGNATION_DATE": CaseEventType.TERMINATION_EFFECTIVE,
    "EXPECTED_LEAVE_DATE": CaseEventType.TERMINATION_EFFECTIVE,
}

EVENT_TYPE_TO_PRIMARY_FACT_KEY: Mapping[CaseEventType, str] = {
    CaseEventType.CONTRACT_SIGNED: "CONTRACT_SIGNED_DATE",
    CaseEventType.CONTRACT_START: "CONTRACT_START_DATE",
    CaseEventType.CONTRACT_END: "CONTRACT_END_DATE",
    CaseEventType.WAGE_DUE: "WAGE_DUE_DATE",
    CaseEventType.NOTICE_GIVEN: "NOTICE_GIVEN_DATE",
    CaseEventType.TERMINATION_EFFECTIVE: "TERMINATION_EFFECTIVE_DATE",
}

_EVENT_DISPLAY_ORDER: Mapping[CaseEventType, int] = {
    CaseEventType.CONTRACT_SIGNED: 1,
    CaseEventType.CONTRACT_START: 2,
    CaseEventType.CONTRACT_END: 3,
    CaseEventType.WAGE_DUE: 4,
    CaseEventType.NOTICE_GIVEN: 5,
    CaseEventType.TERMINATION_EFFECTIVE: 6,
}

_SEQUENCE_RULES: tuple[tuple[CaseEventType, CaseEventType, TemporalConflictKind, str], ...] = (
    (
        CaseEventType.CONTRACT_START,
        CaseEventType.CONTRACT_END,
        TemporalConflictKind.CONTRACT_END_BEFORE_START,
        "Ngày kết thúc hợp đồng sớm hơn ngày bắt đầu có hiệu lực hợp đồng.",
    ),
    (
        CaseEventType.CONTRACT_SIGNED,
        CaseEventType.CONTRACT_END,
        TemporalConflictKind.CONTRACT_END_BEFORE_SIGNED,
        "Ngày kết thúc hợp đồng sớm hơn ngày ký hợp đồng.",
    ),
    (
        CaseEventType.CONTRACT_SIGNED,
        CaseEventType.TERMINATION_EFFECTIVE,
        TemporalConflictKind.TERMINATION_BEFORE_SIGNED,
        "Ngày chấm dứt hợp đồng sớm hơn ngày ký hợp đồng.",
    ),
    (
        CaseEventType.CONTRACT_START,
        CaseEventType.TERMINATION_EFFECTIVE,
        TemporalConflictKind.TERMINATION_BEFORE_START,
        "Ngày chấm dứt hợp đồng sớm hơn ngày bắt đầu làm việc.",
    ),
    (
        CaseEventType.NOTICE_GIVEN,
        CaseEventType.TERMINATION_EFFECTIVE,
        TemporalConflictKind.TERMINATION_BEFORE_NOTICE,
        "Ngày chấm dứt hợp đồng sớm hơn ngày gửi thông báo báo trước.",
    ),
)

_DURATION_UNIT_PREFIX_RE = re.compile(r"\d+\s+tháng$", re.IGNORECASE)
_HAS_LABOR_CONTEXT_RE = re.compile(
    r"(?:hợp\s+đồng|làm\s+việc|hiệu\s+lực|thử\s+việc)", re.IGNORECASE
)
_RANGE_SPLIT_RE = re.compile(
    r"từ\s+(?P<start>.+?)\s+(?:đến|tới)(?:\s+hết)?\s+(?P<end>.+?)(?:$|[,;.\n])",
    re.IGNORECASE,
)

# Clause-level milestone trigger patterns sorted by specificity.
_TRIGGER_PATTERNS: tuple[tuple[CaseEventType, re.Pattern[str]], ...] = (
    (
        CaseEventType.CONTRACT_SIGNED,
        re.compile(
            r"(?:đã\s+ký\s+hợp\s+đồng(?:\s+lao\s+động)?|"
            r"ký\s+kết\s+hợp\s+đồng(?:\s+lao\s+động)?|"
            r"ký\s+hợp\s+đồng(?:\s+lao\s+động)?|"
            r"ngày\s+ký\s+hợp\s+đồng(?:\s+lao\s+động)?|"
            r"hợp\s+đồng(?:\s+lao\s+động)?\s+ký(?:\s+vào|\s+ngày)?)",
            re.IGNORECASE,
        ),
    ),
    (
        CaseEventType.CONTRACT_START,
        re.compile(
            r"(?:ngày\s+bắt\s+đầu(?:\s+hợp\s+đồng(?:\s+lao\s+động)?|\s+làm\s+việc)?|"
            r"bắt\s+đầu(?:\s+làm\s+việc|\s+hợp\s+đồng(?:\s+lao\s+động)?)?(?:\s+(?:từ|vào))?|"
            r"có\s+hiệu\s+lực\s+từ|hiệu\s+lực\s+từ|"
            r"vào\s+làm\s+(?:chính\s+thức\s+)?từ|làm\s+việc\s+từ)",
            re.IGNORECASE,
        ),
    ),
    (
        CaseEventType.CONTRACT_END,
        re.compile(
            r"(?:ngày\s+(?:kết\s+thúc|hết\s+hạn)(?:\s+hợp\s+đồng)?|"
            r"hợp\s+đồng\s+(?:kết\s+thúc|hết\s+hạn|hết\s+hiệu\s+lực)|"
            r"hết\s+hạn\s+hợp\s+đồng|hết\s+hiệu\s+lực|kết\s+thúc\s+(?:vào|ngày)|"
            r"đến\s+hạn\s+hợp\s+đồng|sắp\s+hết\s+hạn)",
            re.IGNORECASE,
        ),
    ),
    (
        CaseEventType.WAGE_DUE,
        re.compile(
            r"(?:đến\s+hạn\s+trả\s+lương|hạn\s+trả\s+lương|ngày\s+trả\s+lương|"
            r"kỳ\s+trả\s+lương|chưa\s+trả\s+lương|nợ\s+lương|chậm\s+trả\s+lương|"
            r"chậm\s+lương)",
            re.IGNORECASE,
        ),
    ),
    (
        CaseEventType.NOTICE_GIVEN,
        re.compile(
            r"(?:gửi\s+(?:đơn|thông\s+báo)\s+(?:nghỉ\s+việc|báo\s+trước|chấm\s+dứt)|"
            r"nộp\s+đơn\s+(?:xin\s+nghỉ|nghỉ\s+việc|báo\s+trước)|"
            r"đã\s+báo\s+trước(?:\s+vào)?|báo\s+trước(?:\s+vào|\s+từ)?|"
            r"thông\s+báo\s+(?:nghỉ|chấm\s+dứt)\s+(?:vào|ngày))",
            re.IGNORECASE,
        ),
    ),
    (
        CaseEventType.TERMINATION_EFFECTIVE,
        re.compile(
            r"(?:ngày\s+(?:nghỉ\s+việc|thôi\s+việc|chấm\s+dứt(?:\s+hợp\s+đồng)?)|"
            r"dự\s+kiến\s+nghỉ|nghỉ\s+chính\s+thức|nghỉ\s+việc(?:\s+vào|\s+từ)?|"
            r"chấm\s+dứt\s+hợp\s+đồng(?:\s+vào|\s+từ)?|đơn\s+phương\s+chấm\s+dứt|"
            r"thôi\s+việc)",
            re.IGNORECASE,
        ),
    ),
)


class ClassifiedDate(_StrictTimelineModel):
    """Result of classifying a temporal expression without guessing ambiguous values."""

    date_value: str = Field(min_length=1, max_length=200)
    date_precision: DatePrecision
    raw_expression: str = Field(min_length=1, max_length=200)
    iso_date: date | None = None
    year: int | None = Field(default=None, ge=1900, le=2100)
    month: int | None = Field(default=None, ge=1, le=12)


def _safe_date(year: int, month: int, day: int) -> date | None:
    if not (1900 <= year <= 2100):
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _extract_exact_dates_in_text(text: str) -> set[date]:
    found: set[date] = set()
    for match in _EXACT_ISO_SEARCH_RE.finditer(text):
        parsed = _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if parsed is not None:
            found.add(parsed)
    for pattern in (_EXACT_DMY_SLASH_RE, _EXACT_DMY_TEXT_RE):
        for match in pattern.finditer(text):
            prefix = text[max(0, match.start() - 16) : match.start()]
            if _APPROXIMATE_QUALIFIER_RE.search(prefix):
                continue
            parsed = _safe_date(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            )
            if parsed is not None:
                found.add(parsed)
    return found


def classify_date_expression(
    raw_text: str,
    normalized_value: NormalizedValue | None = None,
) -> ClassifiedDate:
    """Classify a temporal expression into EXACT/MONTH/YEAR/RELATIVE/UNKNOWN safely.

    Never converts ambiguous, approximate, relative, or invalid calendar dates into an ISO date.
    """
    cleaned = " ".join(raw_text.strip().split())
    if not cleaned:
        fallback = (
            " ".join(str(normalized_value).strip().split())
            if normalized_value is not None and str(normalized_value).strip()
            else "không rõ"
        )
        return ClassifiedDate(
            date_value=fallback,
            date_precision=DatePrecision.UNKNOWN,
            raw_expression=fallback,
        )

    if _UNKNOWN_EXPR_RE.search(cleaned):
        return ClassifiedDate(
            date_value=cleaned,
            date_precision=DatePrecision.UNKNOWN,
            raw_expression=cleaned,
        )

    if _APPROXIMATE_QUALIFIER_RE.search(cleaned) or _RELATIVE_EXPR_RE.search(cleaned):
        return ClassifiedDate(
            date_value=cleaned,
            date_precision=DatePrecision.RELATIVE,
            raw_expression=cleaned,
        )

    if _EXACT_ISO_RE.fullmatch(cleaned):
        parsed = _safe_date(int(cleaned[:4]), int(cleaned[5:7]), int(cleaned[8:10]))
        if parsed is not None:
            return ClassifiedDate(
                date_value=parsed.isoformat(),
                date_precision=DatePrecision.EXACT,
                raw_expression=cleaned,
                iso_date=parsed,
                year=parsed.year,
                month=parsed.month,
            )
        return ClassifiedDate(
            date_value=cleaned,
            date_precision=DatePrecision.UNKNOWN,
            raw_expression=cleaned,
        )

    # Check Vietnamese DD/MM/YYYY or "ngày D tháng M năm YYYY" (must cover entire cleaned expr).
    for pattern in (_EXACT_DMY_SLASH_RE, _EXACT_DMY_TEXT_RE):
        m = pattern.fullmatch(cleaned)
        if m is not None:
            parsed = _safe_date(
                int(m.group("year")),
                int(m.group("month")),
                int(m.group("day")),
            )
            if parsed is not None:
                return ClassifiedDate(
                    date_value=parsed.isoformat(),
                    date_precision=DatePrecision.EXACT,
                    raw_expression=cleaned,
                    iso_date=parsed,
                    year=parsed.year,
                    month=parsed.month,
                )
            return ClassifiedDate(
                date_value=cleaned,
                date_precision=DatePrecision.UNKNOWN,
                raw_expression=cleaned,
            )

    for m_pattern in (_MONTH_EXPR_RE, _MONTH_NUMERIC_RE):
        mm = m_pattern.fullmatch(cleaned)
        if mm is not None:
            month_num = int(mm.group("month"))
            year_raw = mm.group("year")
            year_num = int(year_raw) if year_raw is not None else None
            if 1 <= month_num <= 12 and (year_num is None or 1900 <= year_num <= 2100):
                return ClassifiedDate(
                    date_value=cleaned,
                    date_precision=DatePrecision.MONTH,
                    raw_expression=cleaned,
                    iso_date=None,
                    year=year_num,
                    month=month_num,
                )
            return ClassifiedDate(
                date_value=cleaned,
                date_precision=DatePrecision.UNKNOWN,
                raw_expression=cleaned,
            )

    for y_pattern in (_YEAR_EXPR_RE, _YEAR_QUARTER_RE, _YEAR_NUMERIC_RE):
        ym = y_pattern.fullmatch(cleaned)
        if ym is not None:
            year_num = int(ym.group("year"))
            if 1900 <= year_num <= 2100:
                return ClassifiedDate(
                    date_value=cleaned,
                    date_precision=DatePrecision.YEAR,
                    raw_expression=cleaned,
                    iso_date=None,
                    year=year_num,
                    month=None,
                )
            return ClassifiedDate(
                date_value=cleaned,
                date_precision=DatePrecision.UNKNOWN,
                raw_expression=cleaned,
            )

    # Check if normalized_value carried an exact ISO date grounded in raw_text (e.g. "01/01/2025").
    if isinstance(normalized_value, str) and _EXACT_ISO_RE.fullmatch(normalized_value.strip()):
        iso_cand = _safe_date(
            int(normalized_value[:4]), int(normalized_value[5:7]), int(normalized_value[8:10])
        )
        if iso_cand is not None and iso_cand in _extract_exact_dates_in_text(cleaned):
            return ClassifiedDate(
                date_value=iso_cand.isoformat(),
                date_precision=DatePrecision.EXACT,
                raw_expression=cleaned,
                iso_date=iso_cand,
                year=iso_cand.year,
                month=iso_cand.month,
            )

    return ClassifiedDate(
        date_value=cleaned,
        date_precision=DatePrecision.UNKNOWN,
        raw_expression=cleaned,
    )


class CaseEvent(_StrictTimelineModel):
    """Typed, source-grounded timeline event adhering to Phase C spec section 2.1."""

    event_id: str = Field(pattern=_EVENT_ID_RE)
    event_type: CaseEventType
    date_value: str = Field(min_length=1, max_length=200)
    date_precision: DatePrecision
    source_type: FactRevisionSourceType = FactRevisionSourceType.USER_MESSAGE
    source_ref: str = Field(min_length=1, max_length=140)
    source_span: SourceSpan
    assertion_mode: AssertionMode
    verification_status: FactRevisionVerificationStatus = FactRevisionVerificationStatus.UNVERIFIED
    conflict_group_id: str | None = Field(default=None, pattern=_CONFLICT_ID_RE)
    raw_expression: str | None = Field(default=None, min_length=1, max_length=200)
    source_fact_id: str | None = Field(default=None, min_length=1, max_length=80)

    @field_validator("date_value")
    @classmethod
    def date_value_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("date_value must not be blank")
        return value

    @model_validator(mode="after")
    def validate_timeline_grounding_and_precision(self) -> CaseEvent:
        """Enforce provenance grounding and block fabricated EXACT ISO dates."""
        if self.source_type is FactRevisionSourceType.USER_MESSAGE:
            if not _USER_MESSAGE_REF_RE.fullmatch(self.source_ref):
                raise ValueError("USER_MESSAGE CaseEvent requires user_message:<id> source_ref")
        elif not _USER_DOCUMENT_REF_RE.fullmatch(self.source_ref):
            raise ValueError("USER_DOCUMENT CaseEvent requires user_document:<id> source_ref")

        if self.raw_expression is not None:
            if not self.raw_expression.strip():
                raise ValueError("raw_expression must not be blank")
            if self.raw_expression not in self.source_span.text:
                raise ValueError("raw_expression must occur literally inside source_span.text")

        if self.date_precision is DatePrecision.EXACT:
            if not _EXACT_ISO_RE.fullmatch(self.date_value):
                raise ValueError("EXACT CaseEvent date_value must be ISO YYYY-MM-DD")
            parsed = _safe_date(
                int(self.date_value[:4]),
                int(self.date_value[5:7]),
                int(self.date_value[8:10]),
            )
            if parsed is None:
                raise ValueError("EXACT CaseEvent date_value must be a valid Gregorian date")
            grounded_dates = _extract_exact_dates_in_text(self.source_span.text)
            raw_cls = (
                classify_date_expression(self.raw_expression)
                if self.raw_expression is not None
                else None
            )
            if (
                self.date_value not in self.source_span.text
                and parsed not in grounded_dates
                and (raw_cls is None or raw_cls.iso_date != parsed)
            ):
                raise ValueError("EXACT date_value must correspond literally to source_span.text")
        else:
            if _EXACT_ISO_RE.fullmatch(self.date_value):
                parsed = _safe_date(
                    int(self.date_value[:4]),
                    int(self.date_value[5:7]),
                    int(self.date_value[8:10]),
                )
                if parsed is not None:
                    raise ValueError(
                        "non-EXACT CaseEvent must preserve raw expression rather than valid ISO"
                    )
                if self.date_precision is not DatePrecision.UNKNOWN:
                    raise ValueError(
                        "invalid calendar ISO date string must use DatePrecision.UNKNOWN"
                    )
            needle = self.raw_expression or self.date_value
            if needle not in self.source_span.text:
                raise ValueError("non-EXACT date expression must occur inside source_span.text")

        if (
            self.conflict_group_id is not None
            and self.verification_status is not FactRevisionVerificationStatus.DISPUTED
        ):
            raise ValueError("CaseEvent with conflict_group_id must have status DISPUTED")

        return self


class TemporalConflict(_StrictTimelineModel):
    """Explicit temporal conflict linking all competing events without silent overwrite."""

    conflict_group_id: str = Field(pattern=_CONFLICT_ID_RE)
    conflict_kind: TemporalConflictKind
    event_ids: tuple[str, ...] = Field(min_length=2)
    event_types: tuple[CaseEventType, ...] = Field(min_length=1)
    reason_vi: str = Field(min_length=1, max_length=400)
    affected_fact_keys: tuple[str, ...] = ()
    blocks_calculator: bool = True


class CalculatorDateGateResult(_StrictTimelineModel):
    """Result of checking whether one CaseEventType satisfies the calculator date gate."""

    event_type: CaseEventType
    allowed_date: date | None = None
    reason: TimelineGateReason
    blocked_reason_code: str | None = None
    event_ids: tuple[str, ...] = ()
    conflict_group_ids: tuple[str, ...] = ()


class CaseTimeline(_StrictTimelineModel):
    """Complete deterministic timeline, conflicts, and calculator gate state for one case."""

    events: tuple[CaseEvent, ...] = ()
    conflicts: tuple[TemporalConflict, ...] = ()
    calculator_ready_dates: dict[CaseEventType, date] = Field(default_factory=dict)
    blocked_event_gates: tuple[CalculatorDateGateResult, ...] = ()


def extract_calculator_date(event: CaseEvent) -> date | None:
    """Return a Python ``date`` iff the event is EXACT, EXPLICIT, and non-DISPUTED."""
    if event.date_precision is not DatePrecision.EXACT:
        return None
    if event.assertion_mode is not AssertionMode.EXPLICIT:
        return None
    if event.verification_status is FactRevisionVerificationStatus.DISPUTED:
        return None
    if event.conflict_group_id is not None:
        return None
    return date.fromisoformat(event.date_value)


def _calendar_bounds(event: CaseEvent) -> tuple[date, date] | None:
    if event.date_precision is DatePrecision.EXACT:
        parsed = date.fromisoformat(event.date_value)
        return (parsed, parsed)
    classified = classify_date_expression(event.date_value)
    if event.date_precision is DatePrecision.MONTH and classified.year and classified.month:
        last_day = calendar.monthrange(classified.year, classified.month)[1]
        return (
            date(classified.year, classified.month, 1),
            date(classified.year, classified.month, last_day),
        )
    if event.date_precision is DatePrecision.YEAR and classified.year:
        q_match = re.match(
            r"^quý\s*(?P<q>IV|III|II|I|[1-4])\b", event.date_value.strip(), re.IGNORECASE
        )
        if q_match:
            raw_q = q_match.group("q").upper()
            q_num = {"1": 1, "I": 1, "2": 2, "II": 2, "3": 3, "III": 3, "4": 4, "IV": 4}[raw_q]
            m_start = (q_num - 1) * 3 + 1
            m_end = q_num * 3
            return (
                date(classified.year, m_start, 1),
                date(classified.year, m_end, calendar.monthrange(classified.year, m_end)[1]),
            )
        return (date(classified.year, 1, 1), date(classified.year, 12, 31))
    return None


def _bounds_disjoint(a: tuple[date, date], b: tuple[date, date]) -> bool:
    return max(a[0], b[0]) > min(a[1], b[1])


def detect_temporal_conflicts(
    events: Sequence[CaseEvent],
) -> tuple[tuple[CaseEvent, ...], tuple[TemporalConflict, ...]]:
    """Detect same-event and chronological sequence conflicts without dropping any event."""
    if not events:
        return (), ()

    bounds_by_idx = [_calendar_bounds(ev) for ev in events]
    same_event_groups: dict[CaseEventType, set[int]] = defaultdict(set)

    # 1. Detect same-event conflicts (disjoint dates for the same milestone).
    by_type: dict[CaseEventType, list[int]] = defaultdict(list)
    for idx, ev in enumerate(events):
        by_type[ev.event_type].append(idx)

    for event_type, indices in by_type.items():
        if len(indices) < 2:
            continue
        for pos, i in enumerate(indices):
            bi = bounds_by_idx[i]
            if bi is None:
                continue
            for j in indices[pos + 1 :]:
                bj = bounds_by_idx[j]
                if bj is None:
                    continue
                if _bounds_disjoint(bi, bj):
                    same_event_groups[event_type].add(i)
                    same_event_groups[event_type].add(j)

    # 2. Detect chronological sequence inversions across distinct event types.
    sequence_conflicts_raw: list[
        tuple[TemporalConflictKind, str, list[int], list[CaseEventType]]
    ] = []
    for earlier_type, later_type, kind, reason_vi in _SEQUENCE_RULES:
        earlier_indices = by_type.get(earlier_type, [])
        later_indices = by_type.get(later_type, [])
        for i in earlier_indices:
            bi = bounds_by_idx[i]
            if bi is None:
                continue
            for j in later_indices:
                bj = bounds_by_idx[j]
                if bj is None:
                    continue
                if bj[1] < bi[0]:
                    sequence_conflicts_raw.append(
                        (kind, reason_vi, [i, j], [earlier_type, later_type])
                    )

    # 3. Assign deterministic conflict group IDs without losing existing CG-* tags.
    group_id_for_idx: dict[int, str] = {}
    conflicts: list[TemporalConflict] = []

    for event_type in sorted(same_event_groups, key=lambda et: _EVENT_DISPLAY_ORDER[et]):
        member_indices = sorted(same_event_groups[event_type])
        existing_cg = next(
            (events[i].conflict_group_id for i in member_indices if events[i].conflict_group_id),
            None,
        )
        cg_id = existing_cg or f"TCG-{event_type.value}-001"
        for i in member_indices:
            group_id_for_idx[i] = cg_id
        conflicts.append(
            TemporalConflict(
                conflict_group_id=cg_id,
                conflict_kind=TemporalConflictKind.SAME_EVENT_DATE_CONFLICT,
                event_ids=tuple(events[i].event_id for i in member_indices),
                event_types=(event_type,),
                reason_vi=(
                    f"Có {len(member_indices)} mốc thời gian khác nhau cho cùng sự kiện "
                    f"{event_type.value}; hệ thống giữ nguyên các mốc để bạn xác nhận lại."
                ),
                affected_fact_keys=(EVENT_TYPE_TO_PRIMARY_FACT_KEY[event_type],),
                blocks_calculator=True,
            )
        )

    seq_counter = 0
    for kind, reason_vi, pair_indices, pair_types in sequence_conflicts_raw:
        seq_counter += 1
        cg_id = f"TCG-SEQ-{seq_counter:03d}"
        for i in pair_indices:
            group_id_for_idx.setdefault(i, cg_id)
        conflicts.append(
            TemporalConflict(
                conflict_group_id=cg_id,
                conflict_kind=kind,
                event_ids=tuple(events[i].event_id for i in pair_indices),
                event_types=tuple(pair_types),
                reason_vi=reason_vi,
                affected_fact_keys=tuple(EVENT_TYPE_TO_PRIMARY_FACT_KEY[et] for et in pair_types),
                blocks_calculator=True,
            )
        )

    # 4. Cross-source corroboration for identical undisputed EXACT dates.
    corroborated_indices: set[int] = set()
    by_exact_key: dict[tuple[CaseEventType, str], list[int]] = defaultdict(list)
    for idx, ev in enumerate(events):
        if (
            idx not in group_id_for_idx
            and ev.event_type not in same_event_groups
            and ev.date_precision is DatePrecision.EXACT
            and ev.verification_status is not FactRevisionVerificationStatus.DISPUTED
        ):
            by_exact_key[(ev.event_type, ev.date_value)].append(idx)
    for idxs in by_exact_key.values():
        sources = {events[i].source_type for i in idxs}
        if len(sources) >= 2:
            corroborated_indices.update(idxs)

    # 5. Preserve pre-existing conflict_group_id pairs recorded directly on events.
    pre_existing_groups: dict[str, list[int]] = defaultdict(list)
    for idx, ev in enumerate(events):
        if ev.conflict_group_id and idx not in group_id_for_idx:
            pre_existing_groups[ev.conflict_group_id].append(idx)
    for cg_id, idxs in sorted(pre_existing_groups.items()):
        if len(idxs) >= 2:
            ev_types = tuple(dict.fromkeys(events[i].event_type for i in idxs))
            conflicts.append(
                TemporalConflict(
                    conflict_group_id=cg_id,
                    conflict_kind=TemporalConflictKind.SAME_EVENT_DATE_CONFLICT,
                    event_ids=tuple(events[i].event_id for i in idxs),
                    event_types=ev_types,
                    reason_vi="Có xung đột dữ kiện thời gian chưa được đính chính.",
                    affected_fact_keys=tuple(EVENT_TYPE_TO_PRIMARY_FACT_KEY[et] for et in ev_types),
                    blocks_calculator=True,
                )
            )

    annotated: list[CaseEvent] = []
    for idx, ev in enumerate(events):
        assigned_cg = group_id_for_idx.get(idx) or ev.conflict_group_id
        if assigned_cg is not None:
            annotated.append(
                ev.model_copy(
                    update={
                        "verification_status": FactRevisionVerificationStatus.DISPUTED,
                        "conflict_group_id": assigned_cg,
                    }
                )
            )
        elif idx in corroborated_indices:
            annotated.append(
                ev.model_copy(
                    update={"verification_status": FactRevisionVerificationStatus.CORROBORATED}
                )
            )
        else:
            annotated.append(ev)

    return tuple(annotated), tuple(conflicts)


def _timeline_sort_key(event: CaseEvent) -> tuple[int, str, int, str]:
    bounds = _calendar_bounds(event)
    if bounds is not None:
        return (0, bounds[0].isoformat(), _EVENT_DISPLAY_ORDER[event.event_type], event.event_id)
    return (1, "9999-99-99", _EVENT_DISPLAY_ORDER[event.event_type], event.event_id)


def _best_trigger_for_segment(
    segment: str,
    *,
    fallback_contract_end_only: bool = True,
) -> CaseEventType | None:
    if _UNKNOWN_EXPR_RE.search(segment):
        for et, pat in _TRIGGER_PATTERNS:
            if pat.search(segment):
                return et
    if fallback_contract_end_only and re.search(r"sắp\s+hết\s+hạn", segment, re.IGNORECASE):
        return CaseEventType.CONTRACT_END

    best_type: CaseEventType | None = None
    best_pos = -1
    # Prefer the closest trigger preceding a date expression, falling back to first match.
    for et, pat in _TRIGGER_PATTERNS:
        for match in pat.finditer(segment):
            if match.start() >= best_pos:
                best_pos = match.start()
                best_type = et
    return best_type


def extract_timeline_events_from_text(
    source_text: str,
    *,
    source_ref: str,
    source_type: FactRevisionSourceType = FactRevisionSourceType.USER_MESSAGE,
    assertion_mode: AssertionMode = AssertionMode.EXPLICIT,
) -> tuple[CaseEvent, ...]:
    """Deterministically extract source-grounded CaseEvents from Vietnamese text (0 LLM calls)."""
    if not source_text.strip():
        return ()

    events: list[CaseEvent] = []
    seen_signatures: set[tuple[CaseEventType, str, DatePrecision, int]] = set()
    next_id = 1

    def _add_event(
        event_type: CaseEventType,
        expr_text: str,
        span_start: int,
        span_end: int,
    ) -> None:
        nonlocal next_id
        cleaned_expr = " ".join(expr_text.strip().split())
        if not cleaned_expr or _DURATION_UNIT_PREFIX_RE.fullmatch(cleaned_expr):
            return
        # Guard against generic duration strings like "24 tháng" or "45 ngày".
        if re.fullmatch(r"\d+\s*(?:ngày|tuần|tháng|năm)", cleaned_expr, re.IGNORECASE):
            return
        classified = classify_date_expression(cleaned_expr)
        span_text = source_text[span_start:span_end]
        if classified.raw_expression not in span_text:
            literal_idx = source_text.find(cleaned_expr, max(0, span_start))
            if literal_idx == -1:
                literal_idx = source_text.find(cleaned_expr)
            if literal_idx == -1:
                return
            span = SourceSpan(
                start_offset=literal_idx,
                end_offset=literal_idx + len(cleaned_expr),
                text=cleaned_expr,
            )
            raw_for_event = cleaned_expr
        else:
            span = SourceSpan(start_offset=span_start, end_offset=span_end, text=span_text)
            raw_for_event = classified.raw_expression

        sig = (event_type, classified.date_value, classified.date_precision, span.start_offset)
        if sig in seen_signatures:
            return
        seen_signatures.add(sig)
        events.append(
            CaseEvent(
                event_id=f"EVT-{next_id:03d}",
                event_type=event_type,
                date_value=classified.date_value,
                date_precision=classified.date_precision,
                source_type=source_type,
                source_ref=source_ref,
                source_span=span,
                assertion_mode=assertion_mode,
                verification_status=FactRevisionVerificationStatus.UNVERIFIED,
                conflict_group_id=None,
                raw_expression=raw_for_event,
            )
        )
        next_id += 1

    # Split text into sentence/clause spans cleanly without breaking inside DD.MM.YYYY.
    boundaries: list[int] = [0]
    for match in re.finditer(
        r"(?:(?<!\d)\.(?!\d)|[;\n]"
        r"|,\s*(?=(?:nhưng|tuy nhiên|còn|sau đó|đồng thời|ngày|bắt đầu|"
        r"hết hạn|nghỉ|chấm dứt|ký|báo trước|nộp|hạn|lương))|\s+(?:nhưng|còn)\s+)",
        source_text,
        re.IGNORECASE,
    ):
        boundaries.append(match.end())
    boundaries.append(len(source_text))

    segments: list[tuple[int, int, str]] = []
    for idx in range(len(boundaries) - 1):
        seg_start = boundaries[idx]
        seg_end = boundaries[idx + 1]
        raw_seg = source_text[seg_start:seg_end]
        stripped_seg = raw_seg.strip()
        if not stripped_seg:
            continue
        lead = raw_seg.find(stripped_seg[0])
        actual_start = seg_start + lead
        actual_end = actual_start + len(stripped_seg)
        segments.append((actual_start, actual_end, stripped_seg))

    for seg_start, seg_end, seg_text in segments:
        # Step A: explicit contract range "từ <start> đến [hết] <end>"
        clause_start_offset = 0
        range_match = _RANGE_SPLIT_RE.search(seg_text)
        if range_match is not None and _HAS_LABOR_CONTEXT_RE.search(seg_text):
            s_expr = range_match.group("start").strip()
            e_expr = range_match.group("end").strip()
            if _INLINE_DATE_EXPR_RE.search(s_expr):
                m_s = _INLINE_DATE_EXPR_RE.search(s_expr)
                assert m_s is not None
                _add_event(CaseEventType.CONTRACT_START, m_s.group(0), seg_start, seg_end)
            if _INLINE_DATE_EXPR_RE.search(e_expr):
                m_e = _INLINE_DATE_EXPR_RE.search(e_expr)
                assert m_e is not None
                _add_event(CaseEventType.CONTRACT_END, m_e.group(0), seg_start, seg_end)
            # Extract any pre-range event and leave post-range text for Step B.
            before_range = seg_text[: range_match.start()].strip()
            if before_range:
                before_expr = _INLINE_DATE_EXPR_RE.search(before_range)
                before_type = _best_trigger_for_segment(
                    before_range, fallback_contract_end_only=False
                )
                if before_expr is not None and before_type is not None:
                    _add_event(before_type, before_expr.group(0), seg_start, seg_end)
            clause_start_offset = range_match.end()
            if clause_start_offset >= len(seg_text):
                continue

        # Step B: pair each inline date expression with the nearest preceding trigger in the clause.
        tail_text = seg_text[clause_start_offset:]
        date_matches = list(_INLINE_DATE_EXPR_RE.finditer(tail_text))
        if not date_matches:
            continue

        raw_triggers: list[tuple[int, int, int, CaseEventType]] = []
        for et, pat in _TRIGGER_PATTERNS:
            for t_match in pat.finditer(tail_text):
                raw_triggers.append(
                    (
                        t_match.start(),
                        t_match.end(),
                        t_match.end() - t_match.start(),
                        et,
                    )
                )
        raw_triggers.sort(key=lambda item: (-item[2], item[0]))
        accepted_spans: list[tuple[int, int, CaseEventType]] = []
        for start, end, _, et in raw_triggers:
            if any(not (end <= a_start or start >= a_end) for a_start, a_end, _ in accepted_spans):
                continue
            accepted_spans.append((start, end, et))
        trigger_hits: list[tuple[int, CaseEventType]] = sorted(
            ((start, et) for start, _, et in accepted_spans),
            key=lambda item: item[0],
        )

        for dm in date_matches:
            expr = dm.group(0)
            chosen_type: CaseEventType | None = None
            preceding = [item for item in trigger_hits if item[0] <= dm.start()]
            if preceding:
                chosen_type = preceding[-1][1]
            elif len(date_matches) == 1:
                chosen_type = _best_trigger_for_segment(tail_text)
            elif re.fullmatch(r"sắp\s+hết\s+hạn", expr.strip(), re.IGNORECASE):
                chosen_type = CaseEventType.CONTRACT_END

            if chosen_type is None:
                continue
            # Filter false WAGE_DUE matches on pure duration clauses without calendar marker.
            if chosen_type is CaseEventType.WAGE_DUE and re.fullmatch(
                r"\d+\s*(?:ngày|tuần|tháng|năm)", expr.strip(), re.IGNORECASE
            ):
                continue
            _add_event(chosen_type, expr, seg_start + clause_start_offset, seg_end)

    return tuple(events)


def resolve_calculator_date_for_event(
    timeline: CaseTimeline,
    event_type: CaseEventType,
) -> CalculatorDateGateResult:
    """Evaluate calculator eligibility for one milestone preserving strict fail-closed reasons."""
    matching = [ev for ev in timeline.events if ev.event_type is event_type]
    if not matching:
        return CalculatorDateGateResult(
            event_type=event_type,
            allowed_date=None,
            reason=TimelineGateReason.ABSENT,
            blocked_reason_code="ABSENT",
        )

    event_ids = tuple(ev.event_id for ev in matching)
    cg_ids = tuple(
        dict.fromkeys(ev.conflict_group_id for ev in matching if ev.conflict_group_id is not None)
    )
    conflict_hitting_type = [
        c for c in timeline.conflicts if event_type in c.event_types and c.blocks_calculator
    ]
    if (
        cg_ids
        or conflict_hitting_type
        or any(ev.verification_status is FactRevisionVerificationStatus.DISPUTED for ev in matching)
    ):
        all_cgs = tuple(
            dict.fromkeys([*cg_ids, *(c.conflict_group_id for c in conflict_hitting_type)])
        )
        return CalculatorDateGateResult(
            event_type=event_type,
            allowed_date=None,
            reason=TimelineGateReason.CONFLICTING_VALUES,
            blocked_reason_code="CONFLICTING_FACTS",
            event_ids=event_ids,
            conflict_group_ids=all_cgs,
        )

    valid_dates = [d for ev in matching if (d := extract_calculator_date(ev)) is not None]
    distinct_valid = set(valid_dates)
    if len(distinct_valid) >= 2:
        return CalculatorDateGateResult(
            event_type=event_type,
            allowed_date=None,
            reason=TimelineGateReason.CONFLICTING_VALUES,
            blocked_reason_code="CONFLICTING_FACTS",
            event_ids=event_ids,
        )
    if len(distinct_valid) == 1:
        allowed = valid_dates[0]
        return CalculatorDateGateResult(
            event_type=event_type,
            allowed_date=allowed,
            reason=TimelineGateReason.OK,
            blocked_reason_code=None,
            event_ids=event_ids,
        )

    # Determine deterministic block reason: INFERRED exact vs NON_EXACT.
    if all(
        ev.date_precision is DatePrecision.EXACT and ev.assertion_mode is AssertionMode.INFERRED
        for ev in matching
    ):
        return CalculatorDateGateResult(
            event_type=event_type,
            allowed_date=None,
            reason=TimelineGateReason.INFERRED_NOT_ALLOWED,
            blocked_reason_code="INFERRED_FACT_NOT_ALLOWED",
            event_ids=event_ids,
        )

    return CalculatorDateGateResult(
        event_type=event_type,
        allowed_date=None,
        reason=TimelineGateReason.NON_EXACT_VALUE,
        blocked_reason_code="NON_EXACT_DATE",
        event_ids=event_ids,
    )


def build_timeline_from_events(events: Sequence[CaseEvent]) -> CaseTimeline:
    """Run conflict detection, deterministic ordering, and calculator gate evaluation."""
    if not events:
        return CaseTimeline()

    # Exact duplicate suppression preserving distinct sources, dates, precisions, or assertions.
    deduped: list[CaseEvent] = []
    seen_keys: set[tuple[CaseEventType, str, DatePrecision, str, AssertionMode]] = set()
    for ev in events:
        sig = (
            ev.event_type,
            ev.date_value,
            ev.date_precision,
            ev.source_ref,
            ev.assertion_mode,
        )
        if sig in seen_keys:
            continue
        seen_keys.add(sig)
        deduped.append(ev)

    annotated, conflicts = detect_temporal_conflicts(deduped)
    ordered = tuple(sorted(annotated, key=_timeline_sort_key))

    draft = CaseTimeline(events=ordered, conflicts=conflicts)
    ready_dates: dict[CaseEventType, date] = {}
    blocked_gates: list[CalculatorDateGateResult] = []
    present_types = tuple(dict.fromkeys(ev.event_type for ev in ordered))
    for event_type in present_types:
        gate = resolve_calculator_date_for_event(draft, event_type)
        if gate.allowed_date is not None:
            ready_dates[event_type] = gate.allowed_date
        else:
            blocked_gates.append(gate)

    return CaseTimeline(
        events=ordered,
        conflicts=conflicts,
        calculator_ready_dates=ready_dates,
        blocked_event_gates=tuple(blocked_gates),
    )


def _fact_like_to_event(
    *,
    index: int,
    fact_id: str,
    fact_key: str,
    fact_type: str,
    raw_value: str,
    normalized_value: NormalizedValue,
    assertion_mode: AssertionMode,
    verification_status: FactRevisionVerificationStatus,
    source_type: FactRevisionSourceType,
    source_ref: str,
    source_span: SourceSpan,
    conflict_group_id: str | None = None,
) -> CaseEvent | None:
    event_type = FACT_KEY_TO_EVENT_TYPE.get(fact_key)
    if event_type is None:
        return None

    classified = classify_date_expression(raw_value, normalized_value=normalized_value)
    return CaseEvent(
        event_id=f"EVT-{index:03d}",
        event_type=event_type,
        date_value=classified.date_value,
        date_precision=classified.date_precision,
        source_type=source_type,
        source_ref=source_ref,
        source_span=source_span,
        assertion_mode=assertion_mode,
        verification_status=(
            FactRevisionVerificationStatus.DISPUTED
            if conflict_group_id is not None
            else verification_status
        ),
        conflict_group_id=conflict_group_id,
        raw_expression=classified.raw_expression
        if classified.raw_expression in source_span.text
        else (raw_value if raw_value in source_span.text else None),
        source_fact_id=fact_id,
    )


def build_timeline_from_facts(facts: Sequence[CaseFact]) -> CaseTimeline:
    """Project grounded Week-2 CaseFacts into a conflict-aware Week-10 CaseTimeline."""
    events: list[CaseEvent] = []
    idx = 1
    for fact in facts:
        ev = _fact_like_to_event(
            index=idx,
            fact_id=fact.fact_id,
            fact_key=fact.fact_key,
            fact_type=fact.fact_type,
            raw_value=fact.raw_value,
            normalized_value=fact.normalized_value,
            assertion_mode=fact.assertion_mode,
            verification_status=FactRevisionVerificationStatus.UNVERIFIED,
            source_type=FactRevisionSourceType.USER_MESSAGE,
            source_ref=fact.source_ref,
            source_span=fact.source_span,
            conflict_group_id=None,
        )
        if ev is not None:
            events.append(ev)
            idx += 1
    return build_timeline_from_events(events)


def build_timeline_from_revisions(revisions: Sequence[CaseFactRevision]) -> CaseTimeline:
    """Project active and disputed CaseFactRevisions into CaseTimeline without losing history."""
    relevant_revs = compute_active_revisions(revisions)
    events: list[CaseEvent] = []
    idx = 1
    for rev in relevant_revs:
        ev = _fact_like_to_event(
            index=idx,
            fact_id=rev.fact_id,
            fact_key=rev.fact_key,
            fact_type=rev.fact_type,
            raw_value=rev.raw_value,
            normalized_value=rev.normalized_value,
            assertion_mode=rev.assertion_mode,
            verification_status=rev.verification_status,
            source_type=rev.source_type,
            source_ref=rev.source_ref,
            source_span=rev.source_span,
            conflict_group_id=rev.conflict_group_id,
        )
        if ev is not None:
            events.append(ev)
            idx += 1
    return build_timeline_from_events(events)

"""One metadata-filter and temporal predicate shared by dense, sparse, and hybrid retrieval."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from .models import LegalSearchFilters
from .temporal import LegalQueryContext, coerce_date_value, matches_temporal_validity

_TEMPORAL_FILTER_KEYS: frozenset[str] = frozenset(
    {"document_id", "document_version_id", "provision_version_id", "as_of_date", "jurisdiction"}
)


def _merge_scalar_constraint(
    filter_val: str | None, context_val: str | None
) -> tuple[bool, str | None]:
    if filter_val is not None and context_val is not None and filter_val != context_val:
        return False, None
    return True, filter_val if filter_val is not None else context_val


def matches_filters(
    value: Mapping[str, Any] | Any,
    filters: LegalSearchFilters | None,
    *,
    query_context: LegalQueryContext | None = None,
) -> bool:
    """Return true only when every supplied metadata & temporal predicate matches cleanly."""
    if filters is None and query_context is None:
        return True

    filter_dict = filters.as_dict() if filters is not None else {}
    ok_doc, target_doc = _merge_scalar_constraint(
        filter_dict.get("document_id"),
        query_context.document_id if query_context is not None else None,
    )
    if not ok_doc:
        return False
    ok_ver, target_ver = _merge_scalar_constraint(
        filter_dict.get("document_version_id"),
        query_context.document_version_id if query_context is not None else None,
    )
    if not ok_ver:
        return False
    target_pv = filter_dict.get("provision_version_id")
    ok_jur, target_jur = _merge_scalar_constraint(
        filter_dict.get("jurisdiction"),
        query_context.jurisdiction if query_context is not None else None,
    )
    if not ok_jur:
        return False

    filter_date = coerce_date_value(filter_dict.get("as_of_date"))
    context_date: date | None = query_context.as_of_date if query_context is not None else None
    if filter_date is not None and context_date is not None and filter_date != context_date:
        return False
    target_date = filter_date if filter_date is not None else context_date

    data = value if isinstance(value, Mapping) else value.model_dump(mode="json")
    if not matches_temporal_validity(
        data,
        as_of_date=target_date,
        document_id=target_doc,
        document_version_id=target_ver,
        provision_version_id=target_pv,
        jurisdiction=target_jur,
    ):
        return False

    for field, expected in filter_dict.items():
        if field in _TEMPORAL_FILTER_KEYS:
            continue
        actual = data.get(field)
        if field == "point_label":
            points = {str(item).lower() for item in data.get("point_labels", [])}
            if actual is not None:
                points.add(str(actual).lower())
            if str(expected).lower() not in points:
                return False
        elif str(actual) != str(expected):
            return False
    return True

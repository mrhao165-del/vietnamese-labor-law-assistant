"""Deterministic v2.0 SourceResolver for multi-document disambiguation and temporal selection."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict

from vietnamese_labor_law_assistant.ingestion.document_registry import (
    CanonicalDocumentRegistry,
    LegalDocument,
    LegalDocumentVersion,
    LegalVersionStatus,
    current_law_ineligibility_reasons,
    is_current_law_resolution_eligible,
)
from vietnamese_labor_law_assistant.ingestion.provision_registry import (
    CanonicalProvisionRegistry,
    LegalProvisionVersion,
)

from .errors import (
    AmbiguousDocumentError,
    ArticleNotFoundError,
    ClauseNotFoundError,
    TemporalResolutionError,
)
from .temporal import (
    LegalQueryContext,
    TemporalIndexedChunk,
    build_temporal_indexed_chunks,
    detect_stale_version_mixing,
    matches_temporal_validity,
)

ResolutionMethod = Literal[
    "EXPLICIT_VERSION_ID",
    "EXPLICIT_DOCUMENT_ID",
    "QUERY_DOCUMENT_NUMBER",
    "QUERY_ALIAS_OR_TITLE",
    "SINGLE_CORPUS_CANDIDATE",
    "UNIQUE_COORDINATE_MATCH",
]


def _fold_vietnamese(text: str) -> str:
    replaced = text.replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", replaced)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.casefold().split())


def _find_term_spans(folded_query: str, raw_term: str) -> list[tuple[int, int]]:
    folded_term = _fold_vietnamese(raw_term)
    if len(folded_term) < 2:
        return []
    pattern = re.compile(rf"(?<![0-9a-zA-ZÀ-ỹ]){re.escape(folded_term)}(?![0-9a-zA-ZÀ-ỹ])")
    return [(m.start(), m.end()) for m in pattern.finditer(folded_query)]


def _non_subsumed_doc_matches(
    matches: Sequence[tuple[str, int, int]],
) -> set[str]:
    """Keep document IDs whose matched spans are not strictly contained inside a longer span."""
    kept: set[str] = set()
    for doc_id, start, end in matches:
        subsumed_by_other = any(
            o_doc != doc_id
            and o_start <= start
            and end <= o_end
            and (o_end - o_start) > (end - start)
            for o_doc, o_start, o_end in matches
        )
        if not subsumed_by_other:
            kept.add(doc_id)
    return kept


class _StrictResolverModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DocumentCandidate(_StrictResolverModel):
    """Sanitized candidate summary exposed when disambiguation is required."""

    document_id: str
    document_number: str | None = None
    title: str
    document_type: str
    document_version_id: str | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    status: str | None = None

    def to_detail_dict(self) -> dict[str, str | None]:
        return {
            "document_id": self.document_id,
            "document_number": self.document_number,
            "title": self.title,
            "document_type": self.document_type,
            "document_version_id": self.document_version_id,
            "effective_from": self.effective_from.isoformat() if self.effective_from else None,
            "effective_to": self.effective_to.isoformat() if self.effective_to else None,
            "status": self.status,
        }


class ResolvedSourceDocument(_StrictResolverModel):
    """Unambiguous document and immutable version selected for one query."""

    document: LegalDocument
    document_version: LegalDocumentVersion
    resolution_method: ResolutionMethod
    as_of_date: date | None = None


class ResolvedProvisionSet(_StrictResolverModel):
    """Temporal-valid, non-mixed chunks and provision versions for a resolved document."""

    document: LegalDocument
    document_version: LegalDocumentVersion
    provision_versions: tuple[LegalProvisionVersion, ...]
    chunks: tuple[TemporalIndexedChunk, ...]
    as_of_date: date | None = None
    resolution_method: ResolutionMethod


class SourceResolver:
    """Resolve source documents, temporal versions, and statutory coordinates fail-closed."""

    def __init__(
        self,
        document_registry: CanonicalDocumentRegistry,
        provision_registry: CanonicalProvisionRegistry,
    ) -> None:
        self.document_registry = document_registry
        self.provision_registry = provision_registry
        self._temporal_chunks = build_temporal_indexed_chunks(document_registry, provision_registry)
        self._chunks_by_version: dict[str, list[TemporalIndexedChunk]] = {}
        for chunk in self._temporal_chunks:
            self._chunks_by_version.setdefault(chunk.document_version_id, []).append(chunk)

    def _eligible_versions_for_doc(
        self,
        doc: LegalDocument,
        ctx: LegalQueryContext,
        *,
        require_current_law_eligible: bool,
    ) -> list[LegalDocumentVersion]:
        if doc.jurisdiction != ctx.jurisdiction:
            return []
        candidates: list[LegalDocumentVersion] = []
        for dv in self.document_registry.list_versions(doc.document_id):
            if dv.status is LegalVersionStatus.DRAFT:
                continue
            if ctx.as_of_date is None and dv.status is LegalVersionStatus.SUPERSEDED:
                continue
            if not matches_temporal_validity(
                dv.model_dump(mode="json") | {"jurisdiction": doc.jurisdiction},
                as_of_date=ctx.as_of_date,
                document_id=doc.document_id,
                jurisdiction=ctx.jurisdiction,
            ):
                continue
            if require_current_law_eligible and not is_current_law_resolution_eligible(doc, dv):
                continue
            candidates.append(dv)

        superseded_ids = {dv.supersedes_version_id for dv in candidates if dv.supersedes_version_id}
        non_superseded = [dv for dv in candidates if dv.document_version_id not in superseded_ids]
        return non_superseded or candidates

    def _select_preferred_version(
        self,
        doc: LegalDocument,
        ctx: LegalQueryContext,
        *,
        require_current_law_eligible: bool,
    ) -> LegalDocumentVersion:
        versions = self._eligible_versions_for_doc(
            doc, ctx, require_current_law_eligible=require_current_law_eligible
        )
        if not versions:
            if require_current_law_eligible:
                all_vers = self.document_registry.list_versions(doc.document_id)
                if all_vers:
                    reasons = current_law_ineligibility_reasons(doc, all_vers[-1])
                    raise TemporalResolutionError(
                        f"Current-law mode disabled for {doc.document_id!r}: {reasons}",
                        reason_code=reasons[0] if reasons else "METADATA_INCOMPLETE",
                    )
            raise TemporalResolutionError(
                f"No eligible version of {doc.document_id!r} for as_of_date={ctx.as_of_date}",
                reason_code="NO_EFFECTIVE_DOCUMENT_VERSION",
            )
        versions.sort(
            key=lambda dv: (
                dv.status is LegalVersionStatus.EFFECTIVE,
                dv.effective_from or date.min,
                dv.data_snapshot_date,
                dv.document_version_id,
            ),
            reverse=True,
        )
        return versions[0]

    def _make_candidate(
        self, doc: LegalDocument, dv: LegalDocumentVersion | None
    ) -> DocumentCandidate:
        return DocumentCandidate(
            document_id=doc.document_id,
            document_number=doc.document_number,
            title=doc.title,
            document_type=doc.document_type.value,
            document_version_id=dv.document_version_id if dv else None,
            effective_from=dv.effective_from if dv else None,
            effective_to=dv.effective_to if dv else None,
            status=dv.status.value if dv else None,
        )

    def _raise_ambiguous(
        self,
        docs: Sequence[tuple[LegalDocument, LegalDocumentVersion]],
        *,
        article_number: int | None = None,
        clause_number: int | None = None,
        as_of_date: date | None = None,
    ) -> None:
        candidates = tuple(self._make_candidate(doc, dv).to_detail_dict() for doc, dv in docs)
        labels = ", ".join(
            f"{doc.title} ({doc.document_number or doc.document_id})" for doc, _ in docs
        )
        raise AmbiguousDocumentError(
            f"Multiple candidate legal documents match the request: {labels}",
            candidate_documents=candidates,
            article_number=article_number,
            clause_number=clause_number,
            as_of_date=as_of_date,
        )

    def resolve_document(
        self,
        *,
        query_context: LegalQueryContext | None = None,
        query_text: str | None = None,
        article_number: int | None = None,
        clause_number: int | None = None,
        require_current_law_eligible: bool = False,
    ) -> ResolvedSourceDocument:
        """Resolve an explicit or inferred single document version; never mix ambiguous docs."""
        ctx = LegalQueryContext() if query_context is None else query_context

        # 1. Explicit document_version_id
        if ctx.document_version_id is not None:
            dv = self.document_registry.get_version(ctx.document_version_id)
            if dv is None:
                raise TemporalResolutionError(
                    f"Unknown document_version_id {ctx.document_version_id!r}",
                    reason_code="UNKNOWN_DOCUMENT_VERSION",
                )
            if ctx.document_id is not None and dv.document_id != ctx.document_id:
                raise TemporalResolutionError(
                    f"document_version_id {ctx.document_version_id!r} belongs to "
                    f"{dv.document_id!r}, not {ctx.document_id!r}",
                    reason_code="DOCUMENT_VERSION_MISMATCH",
                )
            doc = self.document_registry.get_document(dv.document_id)
            if doc is None or doc.jurisdiction != ctx.jurisdiction:
                raise TemporalResolutionError(
                    f"Document {dv.document_id!r} does not match jurisdiction {ctx.jurisdiction!r}",
                    reason_code="JURISDICTION_MISMATCH",
                )
            if dv.status is LegalVersionStatus.DRAFT:
                raise TemporalResolutionError(
                    f"DRAFT version {dv.document_version_id!r} cannot be served",
                    reason_code="DRAFT_VERSION_REJECTED",
                )
            if ctx.as_of_date is not None and not matches_temporal_validity(
                dv.model_dump(mode="json") | {"jurisdiction": doc.jurisdiction},
                as_of_date=ctx.as_of_date,
                jurisdiction=ctx.jurisdiction,
            ):
                raise TemporalResolutionError(
                    f"Version {dv.document_version_id!r} is not effective at {ctx.as_of_date}",
                    reason_code="VERSION_OUTSIDE_AS_OF_WINDOW",
                )
            if require_current_law_eligible and not is_current_law_resolution_eligible(doc, dv):
                reasons = current_law_ineligibility_reasons(doc, dv)
                raise TemporalResolutionError(
                    f"Current-law mode disabled for {dv.document_version_id!r}: {reasons}",
                    reason_code=reasons[0] if reasons else "METADATA_INCOMPLETE",
                )
            return ResolvedSourceDocument(
                document=doc,
                document_version=dv,
                resolution_method="EXPLICIT_VERSION_ID",
                as_of_date=ctx.as_of_date,
            )

        # 2. Explicit document_id
        if ctx.document_id is not None:
            doc = self.document_registry.get_document(ctx.document_id)
            if doc is None:
                raise TemporalResolutionError(
                    f"Unknown document_id {ctx.document_id!r}",
                    reason_code="UNKNOWN_DOCUMENT_ID",
                )
            dv = self._select_preferred_version(
                doc, ctx, require_current_law_eligible=require_current_law_eligible
            )
            return ResolvedSourceDocument(
                document=doc,
                document_version=dv,
                resolution_method="EXPLICIT_DOCUMENT_ID",
                as_of_date=ctx.as_of_date,
            )

        docs_in_jur = [
            doc
            for doc in self.document_registry.list_documents()
            if doc.jurisdiction == ctx.jurisdiction
        ]

        # 3 & 4. Explicit document_number, title, or alias in query_text
        if query_text and query_text.strip():
            folded_query = _fold_vietnamese(query_text)
            number_matches: list[tuple[str, int, int]] = []
            for doc in docs_in_jur:
                if doc.document_number:
                    for start, end in _find_term_spans(folded_query, doc.document_number):
                        number_matches.append((doc.document_id, start, end))
            matched_num_docs = _non_subsumed_doc_matches(number_matches)
            if len(matched_num_docs) == 1:
                doc = next(d for d in docs_in_jur if d.document_id in matched_num_docs)
                dv = self._select_preferred_version(
                    doc, ctx, require_current_law_eligible=require_current_law_eligible
                )
                return ResolvedSourceDocument(
                    document=doc,
                    document_version=dv,
                    resolution_method="QUERY_DOCUMENT_NUMBER",
                    as_of_date=ctx.as_of_date,
                )
            if len(matched_num_docs) >= 2:
                pair_list: list[tuple[LegalDocument, LegalDocumentVersion]] = []
                for doc in docs_in_jur:
                    if doc.document_id in matched_num_docs:
                        dv = self._select_preferred_version(
                            doc, ctx, require_current_law_eligible=require_current_law_eligible
                        )
                        pair_list.append((doc, dv))
                self._raise_ambiguous(
                    pair_list,
                    article_number=article_number,
                    clause_number=clause_number,
                    as_of_date=ctx.as_of_date,
                )

            alias_matches: list[tuple[str, int, int]] = []
            for doc in docs_in_jur:
                for term in (doc.title, *doc.aliases):
                    for start, end in _find_term_spans(folded_query, term):
                        alias_matches.append((doc.document_id, start, end))
            matched_alias_docs = _non_subsumed_doc_matches(alias_matches)
            if len(matched_alias_docs) == 1:
                doc = next(d for d in docs_in_jur if d.document_id in matched_alias_docs)
                dv = self._select_preferred_version(
                    doc, ctx, require_current_law_eligible=require_current_law_eligible
                )
                return ResolvedSourceDocument(
                    document=doc,
                    document_version=dv,
                    resolution_method="QUERY_ALIAS_OR_TITLE",
                    as_of_date=ctx.as_of_date,
                )
            if len(matched_alias_docs) >= 2:
                pair_list = []
                for doc in docs_in_jur:
                    if doc.document_id in matched_alias_docs:
                        dv = self._select_preferred_version(
                            doc, ctx, require_current_law_eligible=require_current_law_eligible
                        )
                        pair_list.append((doc, dv))
                self._raise_ambiguous(
                    pair_list,
                    article_number=article_number,
                    clause_number=clause_number,
                    as_of_date=ctx.as_of_date,
                )

        # 5. Narrowing by (article_number, clause_number) on temporal-valid chunks
        if article_number is not None:
            active_doc_pairs = self._documents_matching_coordinate(
                docs_in_jur,
                ctx,
                article_number=article_number,
                clause_number=clause_number,
                require_current_law_eligible=require_current_law_eligible,
            )
            if len(active_doc_pairs) == 1:
                doc, dv = active_doc_pairs[0]
                return ResolvedSourceDocument(
                    document=doc,
                    document_version=dv,
                    resolution_method="UNIQUE_COORDINATE_MATCH",
                    as_of_date=ctx.as_of_date,
                )
            if len(active_doc_pairs) >= 2:
                self._raise_ambiguous(
                    active_doc_pairs,
                    article_number=article_number,
                    clause_number=clause_number,
                    as_of_date=ctx.as_of_date,
                )
            self._raise_missing_coordinate(
                article_number=article_number,
                clause_number=clause_number,
                ctx=ctx,
            )

        # 6. Default corpus resolution
        eligible_docs: list[tuple[LegalDocument, LegalDocumentVersion]] = []
        for doc in docs_in_jur:
            versions = self._eligible_versions_for_doc(
                doc, ctx, require_current_law_eligible=require_current_law_eligible
            )
            if versions:
                eligible_docs.append((doc, versions[-1]))
        if len(eligible_docs) == 1:
            doc, dv = eligible_docs[0]
            return ResolvedSourceDocument(
                document=doc,
                document_version=dv,
                resolution_method="SINGLE_CORPUS_CANDIDATE",
                as_of_date=ctx.as_of_date,
            )
        if len(eligible_docs) >= 2:
            self._raise_ambiguous(eligible_docs, as_of_date=ctx.as_of_date)
        raise TemporalResolutionError(
            "No eligible legal documents available for the requested query context",
            reason_code="NO_ELIGIBLE_DOCUMENTS",
        )

    def _coordinate_chunks_for_version(
        self,
        document_version_id: str,
        ctx: LegalQueryContext,
        *,
        article_number: int,
        clause_number: int | None,
    ) -> list[TemporalIndexedChunk]:
        chunks = [
            c
            for c in self._chunks_by_version.get(document_version_id, ())
            if c.article_number == article_number
            and (clause_number is None or c.clause_number == clause_number)
            and matches_temporal_validity(
                c,
                as_of_date=ctx.as_of_date,
                document_id=c.document_id,
                document_version_id=document_version_id,
                jurisdiction=ctx.jurisdiction,
            )
        ]
        return chunks

    def _documents_matching_coordinate(
        self,
        docs: Sequence[LegalDocument],
        ctx: LegalQueryContext,
        *,
        article_number: int,
        clause_number: int | None,
        require_current_law_eligible: bool,
    ) -> list[tuple[LegalDocument, LegalDocumentVersion]]:
        matched: list[tuple[LegalDocument, LegalDocumentVersion]] = []
        for doc in docs:
            versions = self.document_registry.list_versions(doc.document_id)
            valid_versions: list[LegalDocumentVersion] = []
            for dv in versions:
                if dv.status is LegalVersionStatus.DRAFT:
                    continue
                if ctx.as_of_date is None and dv.status is LegalVersionStatus.SUPERSEDED:
                    continue
                if require_current_law_eligible and not is_current_law_resolution_eligible(doc, dv):
                    continue
                if self._coordinate_chunks_for_version(
                    dv.document_version_id,
                    ctx,
                    article_number=article_number,
                    clause_number=clause_number,
                ):
                    valid_versions.append(dv)
            if not valid_versions:
                continue
            valid_versions.sort(
                key=lambda dv: (
                    dv.status is LegalVersionStatus.EFFECTIVE,
                    dv.effective_from or date.min,
                    dv.data_snapshot_date,
                    dv.document_version_id,
                ),
                reverse=True,
            )
            matched.append((doc, valid_versions[0]))
        return matched

    def _raise_missing_coordinate(
        self,
        *,
        article_number: int,
        clause_number: int | None,
        ctx: LegalQueryContext,
        document_id: str | None = None,
    ) -> None:
        doc_chunks = [
            c
            for c in self._temporal_chunks
            if (document_id is None or c.document_id == document_id)
            and c.jurisdiction == ctx.jurisdiction
        ]
        article_exists_ever = any(c.article_number == article_number for c in doc_chunks)
        if ctx.as_of_date is not None and article_exists_ever:
            article_active_now = any(
                c.article_number == article_number
                and matches_temporal_validity(
                    c, as_of_date=ctx.as_of_date, jurisdiction=ctx.jurisdiction
                )
                for c in doc_chunks
            )
            if not article_active_now:
                raise TemporalResolutionError(
                    f"Article {article_number} is unavailable at as_of_date={ctx.as_of_date}",
                    reason_code="ARTICLE_NOT_EFFECTIVE_AT_DATE",
                )
        if clause_number is not None and article_exists_ever:
            raise ClauseNotFoundError(
                f"Clause {clause_number} of article {article_number} was not found"
            )
        raise ArticleNotFoundError(f"Article {article_number} was not found")

    def resolve_article(
        self,
        article_number: int,
        *,
        query_context: LegalQueryContext | None = None,
        query_text: str | None = None,
        require_current_law_eligible: bool = False,
    ) -> ResolvedProvisionSet:
        """Resolve an article cleanly to one document version with zero stale-version mixing."""
        ctx = LegalQueryContext() if query_context is None else query_context
        resolved = self.resolve_document(
            query_context=ctx,
            query_text=query_text,
            article_number=article_number,
            require_current_law_eligible=require_current_law_eligible,
        )
        chunks = self._collect_article_or_clause_chunks(
            resolved.document.document_id,
            resolved.document_version.document_version_id,
            ctx,
            article_number=article_number,
            clause_number=None,
        )
        return self._build_provision_set(resolved, chunks, ctx.as_of_date)

    def resolve_clause(
        self,
        article_number: int,
        clause_number: int,
        *,
        query_context: LegalQueryContext | None = None,
        query_text: str | None = None,
        require_current_law_eligible: bool = False,
    ) -> ResolvedProvisionSet:
        """Resolve one clause cleanly to one document version with zero stale-version mixing."""
        ctx = LegalQueryContext() if query_context is None else query_context
        resolved = self.resolve_document(
            query_context=ctx,
            query_text=query_text,
            article_number=article_number,
            clause_number=clause_number,
            require_current_law_eligible=require_current_law_eligible,
        )
        chunks = self._collect_article_or_clause_chunks(
            resolved.document.document_id,
            resolved.document_version.document_version_id,
            ctx,
            article_number=article_number,
            clause_number=clause_number,
        )
        return self._build_provision_set(resolved, chunks, ctx.as_of_date)

    def _collect_article_or_clause_chunks(
        self,
        document_id: str,
        preferred_version_id: str,
        ctx: LegalQueryContext,
        *,
        article_number: int,
        clause_number: int | None,
    ) -> list[TemporalIndexedChunk]:
        chunks = self._coordinate_chunks_for_version(
            preferred_version_id,
            ctx,
            article_number=article_number,
            clause_number=clause_number,
        )
        # Support PARTIALLY_AMENDED lineage: if an unamended article lives on an ancestor
        # version while preferred_version_id only contains amended articles, walk supersedes chain.
        if not chunks and ctx.document_version_id is None:
            seen: set[str] = {preferred_version_id}
            cursor_ver = self.document_registry.get_version(preferred_version_id)
            while cursor_ver is not None and cursor_ver.supersedes_version_id:
                parent_id = cursor_ver.supersedes_version_id
                if parent_id in seen:
                    break
                seen.add(parent_id)
                parent_ver = self.document_registry.get_version(parent_id)
                if parent_ver is not None and parent_ver.status is not LegalVersionStatus.DRAFT:
                    candidate_chunks = self._coordinate_chunks_for_version(
                        parent_id,
                        ctx,
                        article_number=article_number,
                        clause_number=clause_number,
                    )
                    if candidate_chunks:
                        chunks = candidate_chunks
                        break
                cursor_ver = parent_ver

        if not chunks:
            self._raise_missing_coordinate(
                article_number=article_number,
                clause_number=clause_number,
                ctx=ctx,
                document_id=document_id,
            )

        chunks.sort(
            key=lambda row: (row.clause_number is None, row.clause_number or 0, row.segment_index)
        )
        mixing = detect_stale_version_mixing(chunks, as_of_date=ctx.as_of_date)
        if mixing:
            raise TemporalResolutionError(
                f"Detected stale version mixing during resolution: {mixing}",
                reason_code=mixing[0],
            )
        return chunks

    def _build_provision_set(
        self,
        resolved: ResolvedSourceDocument,
        chunks: Sequence[TemporalIndexedChunk],
        as_of_date: date | None,
    ) -> ResolvedProvisionSet:
        pv_ids = tuple(dict.fromkeys(c.provision_version_id for c in chunks))
        pvs = tuple(
            pv
            for pv_id in pv_ids
            if (pv := self.provision_registry.get_provision_version(pv_id)) is not None
        )
        actual_dv = self.document_registry.get_version(chunks[0].document_version_id)
        return ResolvedProvisionSet(
            document=resolved.document,
            document_version=actual_dv or resolved.document_version,
            provision_versions=pvs,
            chunks=tuple(chunks),
            as_of_date=as_of_date,
            resolution_method=resolved.resolution_method,
        )

    def resolve_provisions_for_coordinates(
        self,
        coordinates: Sequence[tuple[int, int | None]],
        *,
        query_context: LegalQueryContext | None = None,
        query_text: str | None = None,
    ) -> tuple[TemporalIndexedChunk, ...]:
        """Collect temporal-valid chunks across requested (article, clause) coordinates."""
        collected: list[TemporalIndexedChunk] = []
        seen_ids: set[str] = set()
        for article_num, clause_num in coordinates:
            if clause_num is None:
                res = self.resolve_article(
                    article_num, query_context=query_context, query_text=query_text
                )
            else:
                res = self.resolve_clause(
                    article_num, clause_num, query_context=query_context, query_text=query_text
                )
            for chunk in res.chunks:
                if chunk.chunk_id not in seen_ids:
                    seen_ids.add(chunk.chunk_id)
                    collected.append(chunk)
        return tuple(collected)

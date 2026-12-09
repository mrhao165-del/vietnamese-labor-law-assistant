"""LLM-independent production orchestration for all supported retrieval modes."""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import Sequence

import structlog

from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.ingestion.models import LegalChunk

from .dense import DenseRetriever
from .errors import (
    AmbiguousDocumentError,
    ArticleNotFoundError,
    ClauseNotFoundError,
    DenseBackendUnavailableError,
    EmbeddingError,
    EmptyQueryError,
    InvalidSearchParameterError,
    QdrantSearchError,
    RerankerExecutionError,
    RerankerUnavailableError,
    SparseIndexUnavailableError,
    TemporalResolutionError,
    UnsupportedRetrievalModeError,
)
from .filters import matches_filters
from .models import (
    ArticleResponse,
    LegalSearchFilters,
    RetrievalMode,
    RetrievedChunk,
    SearchResponse,
)
from .query_cache import QueryEmbeddingCache
from .reranker import Reranker
from .rrf import fuse_rrf
from .source_resolver import SourceResolver
from .sparse import SparseRetriever
from .temporal import LegalQueryContext, TemporalIndexedChunk, detect_stale_version_mixing


class LegalRetriever:
    """Unified direct legal retrieval service with explicit mode dependencies.

    The class intentionally has no generation or LLM dependency. Heavy retrieval
    adapters are injected so API wiring and offline tests share one orchestration path.
    """

    def __init__(
        self,
        settings: Settings,
        dense: DenseRetriever | None = None,
        sparse: SparseRetriever | None = None,
        reranker: Reranker | None = None,
        chunks: Sequence[LegalChunk | TemporalIndexedChunk] | None = None,
        cache: QueryEmbeddingCache | None = None,
        source_resolver: SourceResolver | None = None,
    ) -> None:
        self.settings = settings
        self.dense = dense
        self.sparse = sparse
        self.reranker = reranker
        self.chunks = list(chunks or (sparse.store.chunks if sparse is not None else []))
        self.cache = cache or QueryEmbeddingCache(
            settings.query_embedding_cache_enabled, settings.query_embedding_cache_size
        )
        self.source_resolver = source_resolver
        self.logger = structlog.get_logger(__name__)

    def _mode(self, mode: RetrievalMode | str | None) -> RetrievalMode:
        try:
            return RetrievalMode(mode or self.settings.retrieval_mode)
        except ValueError as exc:
            raise UnsupportedRetrievalModeError(f"Unsupported retrieval mode: {mode}") from exc

    def _parameters(self, top_k: int | None, candidate_k: int | None) -> tuple[int, int]:
        output = top_k if top_k is not None else self.settings.reranker_output_k
        candidates = candidate_k if candidate_k is not None else self.settings.reranker_candidate_k
        if output < 1 or candidates < 1 or output > self.settings.dense_max_top_k:
            raise InvalidSearchParameterError(
                "top_k and candidate_k must be positive and within limits"
            )
        if candidates < output:
            raise InvalidSearchParameterError("candidate_k must be greater than or equal to top_k")
        if candidates > self.settings.dense_max_top_k:
            raise InvalidSearchParameterError("candidate_k exceeds DENSE_MAX_TOP_K")
        return output, candidates

    def _requires_dense(self, mode: RetrievalMode) -> bool:
        return mode in {
            RetrievalMode.DENSE,
            RetrievalMode.HYBRID_UNDERTHESEA,
            RetrievalMode.DENSE_RERANK,
            RetrievalMode.HYBRID_UNDERTHESEA_RERANK,
        }

    def _requires_sparse(self, mode: RetrievalMode) -> bool:
        return mode in {
            RetrievalMode.SPARSE_UNDERTHESEA,
            RetrievalMode.HYBRID_UNDERTHESEA,
            RetrievalMode.HYBRID_UNDERTHESEA_RERANK,
        }

    def _requires_reranker(self, mode: RetrievalMode) -> bool:
        return mode in {
            RetrievalMode.DENSE_RERANK,
            RetrievalMode.HYBRID_UNDERTHESEA_RERANK,
        }

    def _cache_key(self, query: str) -> str:
        normalized = " ".join(query.casefold().split())
        # The configured model and max length determine the query-vector contract. Avoid
        # querying a lazy provider's runtime dimension, because BGE only exposes it after
        # the first encode and that would make an otherwise identical key unstable.
        dimension = "configured-by-model"
        raw = "|".join(
            (
                normalized,
                self.settings.embedding_model,
                str(self.settings.embedding_max_length),
                str(dimension),
            )
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _dense_results(
        self,
        query: str,
        candidate_k: int,
        filters: LegalSearchFilters | None,
        query_context: LegalQueryContext | None = None,
    ) -> tuple[list[RetrievedChunk], float, bool]:
        if self.dense is None:
            raise DenseBackendUnavailableError("Dense retriever is not configured")
        started = time.perf_counter()
        key = self._cache_key(query)
        vector = self.cache.get(key)
        cache_hit = vector is not None
        try:
            if vector is None:
                vector = self.dense.embeddings.embed_query(query)
                self.cache.put(key, vector)
            if query_context is None:
                result = self.dense.search(query, candidate_k, filters=filters, vector=vector)
            else:
                result = self.dense.search(
                    query, candidate_k, filters=filters, vector=vector, query_context=query_context
                )
        except Exception as exc:
            text = str(exc)
            if "Qdrant" in text or "qdrant" in text:
                raise QdrantSearchError("Dense vector search failed") from exc
            if "embed" in text.lower():
                raise EmbeddingError("Query embedding failed") from exc
            raise DenseBackendUnavailableError("Dense retrieval is unavailable") from exc
        return result.results, (time.perf_counter() - started) * 1000, cache_hit

    def dense_search(
        self,
        query: str,
        top_k: int = 5,
        filters: LegalSearchFilters | None = None,
        query_context: LegalQueryContext | None = None,
    ) -> list[RetrievedChunk]:
        """Run dense retrieval with the same cache and filter semantics as ``search``."""
        return self._dense_results(query, top_k, filters, query_context)[0]

    def sparse_search(
        self,
        query: str,
        top_k: int = 5,
        filters: LegalSearchFilters | None = None,
        query_context: LegalQueryContext | None = None,
    ) -> list[RetrievedChunk]:
        if self.sparse is None:
            raise SparseIndexUnavailableError("Underthesea BM25S index is not configured")
        try:
            if query_context is None:
                return self.sparse.search(query, top_k, filters).results
            return self.sparse.search(query, top_k, filters, query_context=query_context).results
        except Exception as exc:
            raise SparseIndexUnavailableError("Underthesea BM25S index is unavailable") from exc

    def hybrid_search(
        self,
        query: str,
        candidate_k: int,
        filters: LegalSearchFilters | None = None,
        query_context: LegalQueryContext | None = None,
    ) -> tuple[list[RetrievedChunk], dict[str, float], bool]:
        dense_started = time.perf_counter()
        dense, _, cache_hit = self._dense_results(query, candidate_k, filters, query_context)
        dense_ms = (time.perf_counter() - dense_started) * 1000
        sparse_started = time.perf_counter()
        sparse = self.sparse_search(query, candidate_k, filters, query_context)
        sparse_ms = (time.perf_counter() - sparse_started) * 1000
        fusion_started = time.perf_counter()
        rows = []
        for rank, (row, score, dense_rank, sparse_rank) in enumerate(
            fuse_rrf(dense, sparse), start=1
        ):
            rows.append(
                row.model_copy(
                    update={
                        "rank": rank,
                        "score": score,
                        "retrieval_source": "hybrid",
                        "rrf_score": score,
                        "dense_rank": dense_rank,
                        "sparse_rank": sparse_rank,
                    }
                )
            )
        return (
            rows,
            {
                "dense_latency_ms": dense_ms,
                "sparse_latency_ms": sparse_ms,
                "fusion_latency_ms": (time.perf_counter() - fusion_started) * 1000,
            },
            cache_hit,
        )

    def rerank(
        self, query: str, candidates: Sequence[RetrievedChunk], top_k: int
    ) -> list[RetrievedChunk]:
        if self.reranker is None:
            raise RerankerUnavailableError("Reranker is not configured")
        try:
            result = self.reranker.rerank(query, candidates, top_k)
        except Exception as exc:
            raise RerankerExecutionError("Reranker execution failed") from exc
        if result.fallback_used:
            raise RerankerExecutionError("Reranker fallback is prohibited for rerank modes")
        return result.results

    def search(
        self,
        query: str,
        top_k: int | None = None,
        mode: RetrievalMode | str | None = None,
        candidate_k: int | None = None,
        filters: LegalSearchFilters | None = None,
        include_content: bool = True,
        include_scores: bool = True,
        request_id: str | None = None,
        query_context: LegalQueryContext | None = None,
    ) -> SearchResponse:
        """Run one explicit production mode; no branch silently falls back to another."""
        if not query or not query.strip():
            raise EmptyQueryError("query must not be blank")
        resolved_mode = self._mode(mode)
        output_k, candidate_count = self._parameters(top_k, candidate_k)
        started = time.perf_counter()
        latencies: dict[str, float] = {}
        cache_hit = False
        if resolved_mode == RetrievalMode.DENSE:
            dense, dense_ms, cache_hit = self._dense_results(
                query.strip(), output_k, filters, query_context
            )
            rows = dense[:output_k]
            latencies["dense_latency_ms"] = dense_ms
        elif resolved_mode == RetrievalMode.SPARSE_UNDERTHESEA:
            sparse_started = time.perf_counter()
            rows = self.sparse_search(query.strip(), output_k, filters, query_context)
            latencies["sparse_latency_ms"] = (time.perf_counter() - sparse_started) * 1000
        elif resolved_mode in {
            RetrievalMode.HYBRID_UNDERTHESEA,
            RetrievalMode.HYBRID_UNDERTHESEA_RERANK,
        }:
            rows, branch_latency, cache_hit = self.hybrid_search(
                query.strip(), candidate_count, filters, query_context
            )
            latencies.update(branch_latency)
            if self._requires_reranker(resolved_mode):
                rerank_started = time.perf_counter()
                rows = self.rerank(query.strip(), rows[:candidate_count], output_k)
                latencies["rerank_latency_ms"] = (time.perf_counter() - rerank_started) * 1000
            else:
                rows = rows[:output_k]
        elif resolved_mode == RetrievalMode.DENSE_RERANK:
            dense, dense_ms, cache_hit = self._dense_results(
                query.strip(), candidate_count, filters, query_context
            )
            latencies["dense_latency_ms"] = dense_ms
            rerank_started = time.perf_counter()
            rows = self.rerank(query.strip(), dense, output_k)
            latencies["rerank_latency_ms"] = (time.perf_counter() - rerank_started) * 1000
        else:  # defensive guard for future enum extensions
            raise UnsupportedRetrievalModeError(f"Unsupported retrieval mode: {resolved_mode}")
        rows = [row.model_copy(update={"rank": rank}) for rank, row in enumerate(rows, 1)]
        applied_filters = filters.as_dict() if filters else {}
        if query_context is not None:
            ctx_dict = query_context.model_dump(mode="json", exclude_none=True)
            for ctx_key in ("document_id", "document_version_id", "as_of_date", "jurisdiction"):
                if ctx_key in ctx_dict and ctx_key not in applied_filters:
                    applied_filters[ctx_key] = ctx_dict[ctx_key]
        latencies["total_latency_ms"] = (time.perf_counter() - started) * 1000
        response = SearchResponse(
            query=query.strip(),
            request_id=request_id or str(uuid.uuid4()),
            mode=resolved_mode,
            candidate_k=candidate_count,
            top_k=output_k,
            applied_filters=applied_filters,
            results=rows,
            result_count=len(rows),
            latency_ms=latencies,
            cache_hit=cache_hit,
            cache_size=self.cache.size,
            collection_name=self.dense.store.collection_name if self.dense is not None else None,
            embedding_model=self.settings.embedding_model if self.dense is not None else None,
        )
        self.logger.info(
            "legal_retrieval_completed",
            request_id=response.request_id,
            retrieval_mode=resolved_mode.value,
            query_sha256=hashlib.sha256(response.query.encode("utf-8")).hexdigest()[:16],
            candidate_k=candidate_count,
            top_k=output_k,
            filters=response.applied_filters,
            cache_hit=cache_hit,
            cache_size=self.cache.size,
            dense_candidate_count=len(rows) if self._requires_dense(resolved_mode) else 0,
            sparse_candidate_count=len(rows) if self._requires_sparse(resolved_mode) else 0,
            result_count=len(rows),
            status=response.status,
            **latencies,
        )
        return response

    def get_article(
        self,
        article_number: int,
        *,
        query_context: LegalQueryContext | None = None,
        query_text: str | None = None,
    ) -> ArticleResponse:
        if article_number < 1:
            raise InvalidSearchParameterError("article_number must be positive")
        if self.source_resolver is not None:
            resolved = self.source_resolver.resolve_article(
                article_number,
                query_context=query_context,
                query_text=query_text,
            )
            chunks = list(resolved.chunks)
            first = chunks[0]
            clauses = [
                chunk.to_retrieved_chunk(rank=index, score=1.0, retrieval_source="article_lookup")
                for index, chunk in enumerate(chunks, 1)
            ]
            return ArticleResponse(
                article_number=article_number,
                article_title=first.article_title,
                document_id=resolved.document.document_id,
                document_name=resolved.document.title,
                document_version_id=resolved.document_version.document_version_id,
                effective_from=first.effective_from,
                effective_to=first.effective_to,
                version_status=first.status,
                document_type=first.document_type,
                jurisdiction=first.jurisdiction,
                chapter_number=first.chapter_number,
                chapter_title=first.chapter_title,
                section_number=first.section_number,
                section_title=first.section_title,
                source_file=first.source_file,
                source_url=first.source_url,
                source_block_start=min(row.source_block_start for row in chunks),
                source_block_end=max(row.source_block_end for row in chunks),
                clauses=clauses,
            )

        records = [
            chunk
            for chunk in self.chunks
            if chunk.article_number == article_number
            and (query_context is None or matches_filters(chunk, None, query_context=query_context))
        ]
        if not records:
            raise ArticleNotFoundError(f"Article {article_number} was not found")
        distinct_docs = {row.document_id for row in records}
        if len(distinct_docs) >= 2:
            raise AmbiguousDocumentError(
                f"Article {article_number} matched multiple documents: {sorted(distinct_docs)}",
                candidate_documents=tuple(
                    {
                        "document_id": doc_id,
                        "document_number": None,
                        "title": next(r.document_name for r in records if r.document_id == doc_id),
                        "document_type": None,
                        "document_version_id": getattr(
                            next(r for r in records if r.document_id == doc_id),
                            "document_version_id",
                            None,
                        ),
                        "effective_from": None,
                        "effective_to": None,
                        "status": None,
                    }
                    for doc_id in sorted(distinct_docs)
                ),
                article_number=article_number,
                as_of_date=query_context.as_of_date if query_context else None,
            )
        mixing = detect_stale_version_mixing(
            records, as_of_date=query_context.as_of_date if query_context else None
        )
        if mixing:
            raise TemporalResolutionError(
                f"Detected stale version mixing in article {article_number}: {mixing}",
                reason_code=mixing[0],
            )
        records.sort(
            key=lambda row: (row.clause_number is None, row.clause_number or 0, row.segment_index)
        )
        first = records[0]
        clauses = []
        for index, chunk in enumerate(records, 1):
            payload = chunk.model_dump()
            if "status" in payload and "version_status" not in payload:
                payload["version_status"] = payload["status"]
            payload.update({"rank": index, "score": 1.0, "retrieval_source": "article_lookup"})
            clauses.append(RetrievedChunk.model_validate(payload))
        return ArticleResponse(
            article_number=article_number,
            article_title=first.article_title,
            document_id=first.document_id,
            document_name=first.document_name,
            document_version_id=getattr(first, "document_version_id", None),
            effective_from=getattr(first, "effective_from", None),
            effective_to=getattr(first, "effective_to", None),
            version_status=getattr(first, "status", getattr(first, "version_status", None)),
            document_type=getattr(first, "document_type", None),
            jurisdiction=getattr(first, "jurisdiction", None),
            chapter_number=first.chapter_number,
            chapter_title=first.chapter_title,
            section_number=first.section_number,
            section_title=first.section_title,
            source_file=first.source_file,
            source_url=first.source_url,
            source_block_start=min(row.source_block_start for row in records),
            source_block_end=max(row.source_block_end for row in records),
            clauses=clauses,
        )

    def get_clause(
        self,
        article_number: int,
        clause_number: int,
        *,
        query_context: LegalQueryContext | None = None,
        query_text: str | None = None,
    ) -> RetrievedChunk:
        if article_number < 1 or clause_number < 1:
            raise InvalidSearchParameterError("article_number and clause_number must be positive")
        if self.source_resolver is not None:
            resolved = self.source_resolver.resolve_clause(
                article_number,
                clause_number,
                query_context=query_context,
                query_text=query_text,
            )
            return resolved.chunks[0].to_retrieved_chunk(
                rank=1, score=1.0, retrieval_source="clause_lookup"
            )
        article = self.get_article(
            article_number, query_context=query_context, query_text=query_text
        )
        for chunk in article.clauses:
            if chunk.clause_number == clause_number:
                return chunk
        raise ClauseNotFoundError(
            f"Clause {clause_number} of article {article_number} was not found"
        )

    def readiness(self, mode: RetrievalMode | str | None = None) -> dict[str, bool]:
        """Dependency readiness by requested mode; no dependency is silently optional."""
        selected = self._mode(mode)
        result = {"settings_valid": True, "corpus_loaded": bool(self.chunks)}
        if self._requires_dense(selected):
            result["dense_configured"] = self.dense is not None
            result["qdrant_ready"] = bool(self.dense and self.dense.store.collection_ready())
        if self._requires_sparse(selected):
            result["sparse_index_ready"] = bool(self.sparse and self.sparse.store.index is not None)
        if self._requires_reranker(selected):
            result["reranker_configured"] = (
                self.reranker is not None and self.settings.reranker_enabled
            )
            result["reranker_config_matches_locked_config"] = (
                self.settings.reranker_candidate_k == 10
                and self.settings.reranker_output_k == 5
                and self.settings.reranker_max_length == 512
                and self.settings.reranker_batch_size == 1
            )
        return result

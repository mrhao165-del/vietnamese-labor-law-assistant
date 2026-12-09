"""Typed domain errors exposed by the Week 6 retrieval engine and v2.0 temporal resolvers."""

from __future__ import annotations

from datetime import date


class RetrievalError(RuntimeError):
    """Base error safe to map to a structured API response."""

    code = "RETRIEVAL_ERROR"
    status_code = 503


class EmptyQueryError(RetrievalError):
    code = "EMPTY_QUERY"
    status_code = 422


class InvalidSearchParameterError(RetrievalError):
    code = "INVALID_SEARCH_PARAMETER"
    status_code = 422


class UnsupportedRetrievalModeError(RetrievalError):
    code = "UNSUPPORTED_RETRIEVAL_MODE"
    status_code = 422


class InvalidFilterError(RetrievalError):
    code = "INVALID_FILTER"
    status_code = 422


class ArticleNotFoundError(RetrievalError):
    code = "ARTICLE_NOT_FOUND"
    status_code = 404


class ClauseNotFoundError(RetrievalError):
    code = "CLAUSE_NOT_FOUND"
    status_code = 404


class AmbiguousDocumentError(RetrievalError):
    """Raised when >= 2 effective documents match and mixing them is prohibited."""

    code = "AMBIGUOUS_DOCUMENT"
    status_code = 422

    def __init__(
        self,
        message: str,
        *,
        candidate_documents: tuple[dict[str, str | None], ...] = (),
        article_number: int | None = None,
        clause_number: int | None = None,
        as_of_date: date | None = None,
    ) -> None:
        self.candidate_documents = candidate_documents
        self.article_number = article_number
        self.clause_number = clause_number
        self.as_of_date = as_of_date
        super().__init__(message)


class TemporalResolutionError(RetrievalError):
    """Raised fail-closed when temporal/current-law metadata is missing or out of window."""

    code = "TEMPORAL_RESOLUTION_UNAVAILABLE"
    status_code = 422

    def __init__(
        self,
        message: str,
        *,
        reason_code: str = "TEMPORAL_RESOLUTION_UNAVAILABLE",
    ) -> None:
        self.reason_code = reason_code
        super().__init__(message)


class DenseBackendUnavailableError(RetrievalError):
    code = "DENSE_BACKEND_UNAVAILABLE"


class SparseIndexUnavailableError(RetrievalError):
    code = "SPARSE_INDEX_UNAVAILABLE"


class EmbeddingError(RetrievalError):
    code = "EMBEDDING_FAILED"


class QdrantSearchError(RetrievalError):
    code = "QDRANT_SEARCH_FAILED"


class RerankerUnavailableError(RetrievalError):
    code = "RERANKER_UNAVAILABLE"


class RerankerExecutionError(RetrievalError):
    code = "RERANKER_EXECUTION_FAILED"


class CorpusManifestMismatchError(RetrievalError):
    code = "CORPUS_MANIFEST_MISMATCH"


class RetrievalDataError(RetrievalError):
    code = "RETRIEVAL_DATA_ERROR"

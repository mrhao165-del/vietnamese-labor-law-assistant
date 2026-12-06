"""Offline stdio MCP retrieval server serving read-only canonical JSONL chunks."""

from __future__ import annotations

import sys
from pathlib import Path

from vietnamese_labor_law_assistant.common.logging import configure_logging
from vietnamese_labor_law_assistant.common.settings import get_settings
from vietnamese_labor_law_assistant.decision_support.provenance import CANONICAL_CLAUSES_PATH
from vietnamese_labor_law_assistant.guardrails.source_registry import CanonicalSourceRegistry
from vietnamese_labor_law_assistant.ingestion.models import LegalChunk
from vietnamese_labor_law_assistant.mcp_servers.legal_retrieval.server import create_server
from vietnamese_labor_law_assistant.mcp_servers.legal_retrieval.tools import (
    LegalRetrievalToolAdapter,
)
from vietnamese_labor_law_assistant.retrieval.errors import (
    ArticleNotFoundError,
    ClauseNotFoundError,
)
from vietnamese_labor_law_assistant.retrieval.metadata import DocumentMetadata
from vietnamese_labor_law_assistant.retrieval.models import (
    ArticleResponse,
    LegalSearchFilters,
    RetrievalMode,
    RetrievedChunk,
    SearchResponse,
)


class CanonicalJsonlRetriever:
    """Offline retriever backed strictly by the frozen processed JSONL snapshot."""

    def __init__(self, source_path: Path = CANONICAL_CLAUSES_PATH) -> None:
        self._chunks = list(CanonicalSourceRegistry(source_path).records().values())

    def _to_retrieved(self, idx: int, chunk: LegalChunk) -> RetrievedChunk:
        # Canonical LegalChunk validates identically into RetrievedChunk once score/rank are set.
        return RetrievedChunk.model_validate(chunk.model_dump() | {"rank": idx, "score": 1.0})

    def search(
        self,
        query: str,
        top_k: int | None = None,
        mode: str | None = None,
        candidate_k: int | None = None,
        filters: LegalSearchFilters | None = None,
        include_content: bool = True,
        include_scores: bool = True,
        request_id: str | None = None,
    ) -> SearchResponse:
        del mode, candidate_k, include_content, include_scores, request_id
        matched = [
            row
            for row in self._chunks
            if filters is None
            or filters.article_number is None
            or row.article_number == filters.article_number
        ]
        limit = top_k or 5
        rows = [self._to_retrieved(idx, row) for idx, row in enumerate(matched[:limit], start=1)]
        return SearchResponse(
            query=query,
            request_id="canonical-offline-test",
            mode=RetrievalMode.HYBRID_UNDERTHESEA_RERANK,
            candidate_k=10,
            top_k=limit,
            applied_filters=filters.model_dump(exclude_none=True) if filters is not None else {},
            results=rows,
            result_count=len(rows),
            cache_size=0,
        )

    def get_article(self, article_number: int) -> ArticleResponse:
        matched = [row for row in self._chunks if row.article_number == article_number]
        if not matched:
            raise ArticleNotFoundError(f"missing article {article_number}")
        matched.sort(key=lambda row: row.clause_number or 0)
        first = matched[0]
        return ArticleResponse(
            article_number=article_number,
            article_title=first.article_title,
            document_id=first.document_id,
            document_name=first.document_name,
            source_file=first.source_file,
            source_block_start=first.source_block_start,
            source_block_end=max(row.source_block_end for row in matched),
            clauses=[self._to_retrieved(idx, row) for idx, row in enumerate(matched, start=1)],
        )

    def get_clause(self, article_number: int, clause_number: int) -> RetrievedChunk:
        for row in self._chunks:
            if row.article_number == article_number and row.clause_number == clause_number:
                return self._to_retrieved(clause_number, row)
        raise ClauseNotFoundError(f"missing article {article_number} clause {clause_number}")


def _metadata() -> DocumentMetadata:
    return DocumentMetadata(
        document_id="labor_law",
        document_name="Bộ luật Lao động",
        data_snapshot_date="2026-07-10",
        article_count=220,
        clause_count=645,
        chunk_count=682,
    )


def main() -> None:
    configure_logging(get_settings(), stream=sys.stderr)
    adapter = LegalRetrievalToolAdapter(CanonicalJsonlRetriever, _metadata)
    create_server(adapter).run(transport="stdio")


if __name__ == "__main__":
    main()

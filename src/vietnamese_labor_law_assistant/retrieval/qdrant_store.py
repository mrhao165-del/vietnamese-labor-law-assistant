"""Qdrant named-dense-vector storage and source-payload access."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any, cast

from qdrant_client import QdrantClient, models

from vietnamese_labor_law_assistant.common.settings import Settings
from vietnamese_labor_law_assistant.ingestion.models import LegalChunk

from .models import LegalSearchFilters
from .temporal import LegalQueryContext, TemporalIndexedChunk, coerce_date_value, date_to_utc_ts

VECTOR_NAME = "dense"
POINT_NAMESPACE = uuid.UUID("9b8a970c-1e2f-5230-a7de-4057e980d023")


class QdrantStoreError(RuntimeError):
    """A descriptive Qdrant availability or collection-contract error."""


def build_qdrant_point_id(chunk_id: str) -> str:
    """Return a Qdrant-compatible deterministic UUIDv5 for an immutable chunk ID."""
    return str(uuid.uuid5(POINT_NAMESPACE, chunk_id))


def _merge_scalar(filter_val: Any, context_val: str | None) -> tuple[bool, str | None]:
    f_str = str(filter_val) if filter_val is not None else None
    if f_str is not None and context_val is not None and f_str != context_val:
        return False, None
    return True, f_str if f_str is not None else context_val


def build_qdrant_filter(
    filters: LegalSearchFilters | None,
    query_context: LegalQueryContext | None = None,
) -> models.Filter | None:
    """Build a Qdrant filter matching filters.matches_filters & temporal validity 1-to-1."""
    if filters is None and query_context is None:
        return None

    filter_dict = filters.as_dict() if filters is not None else {}
    ok_doc, target_doc = _merge_scalar(
        filter_dict.get("document_id"),
        query_context.document_id if query_context is not None else None,
    )
    ok_ver, target_ver = _merge_scalar(
        filter_dict.get("document_version_id"),
        query_context.document_version_id if query_context is not None else None,
    )
    ok_jur, target_jur = _merge_scalar(
        filter_dict.get("jurisdiction"),
        query_context.jurisdiction if query_context is not None else None,
    )
    filter_date = coerce_date_value(filter_dict.get("as_of_date"))
    context_date = query_context.as_of_date if query_context is not None else None
    ok_date = not (
        filter_date is not None and context_date is not None and filter_date != context_date
    )
    if not (ok_doc and ok_ver and ok_jur and ok_date):
        return models.Filter(
            must=[
                models.FieldCondition(
                    key="chunk_id", match=models.MatchValue(value="__CONFLICTING_FILTER__")
                )
            ]
        )

    target_date = filter_date if filter_date is not None else context_date
    must: list[models.Condition] = []
    must_not: list[models.Condition] = [
        models.FieldCondition(key="status", match=models.MatchValue(value="DRAFT"))
    ]

    if target_doc is not None:
        must.append(
            models.FieldCondition(key="document_id", match=models.MatchValue(value=target_doc))
        )
    if target_ver is not None:
        must.append(
            models.FieldCondition(
                key="document_version_id", match=models.MatchValue(value=target_ver)
            )
        )
    if filter_dict.get("provision_version_id") is not None:
        must.append(
            models.FieldCondition(
                key="provision_version_id",
                match=models.MatchValue(value=str(filter_dict["provision_version_id"])),
            )
        )
    if target_jur is not None:
        must.append(
            models.FieldCondition(key="jurisdiction", match=models.MatchValue(value=target_jur))
        )
    if target_date is not None:
        as_of_ts = date_to_utc_ts(target_date)
        must.append(
            models.FieldCondition(key="effective_from_ts", range=models.Range(lte=as_of_ts))
        )
        must.append(
            models.Filter(
                should=[
                    models.FieldCondition(key="is_open_ended", match=models.MatchValue(value=True)),
                    models.FieldCondition(key="effective_to_ts", range=models.Range(gt=as_of_ts)),
                ]
            )
        )

    temporal_keys = {
        "document_id",
        "document_version_id",
        "provision_version_id",
        "as_of_date",
        "jurisdiction",
    }
    for key, value in filter_dict.items():
        if key in temporal_keys or value is None:
            continue
        if key == "point_label":
            normalized_point = str(value).lower()
            must.append(
                models.Filter(
                    should=[
                        models.FieldCondition(
                            key="point_label", match=models.MatchValue(value=normalized_point)
                        ),
                        models.FieldCondition(
                            key="point_labels", match=models.MatchValue(value=normalized_point)
                        ),
                    ]
                )
            )
        else:
            must.append(models.FieldCondition(key=key, match=models.MatchValue(value=value)))

    return models.Filter(must=must or None, must_not=must_not)


class QdrantStore:
    """Thin adapter around Qdrant, with no in-memory default for production."""

    def __init__(self, settings: Settings, client: QdrantClient | Any | None = None) -> None:
        self.settings = settings
        self.collection_name = settings.qdrant_collection
        if client is not None:
            self.client = client
        elif settings.qdrant_mode == "local":
            self.client = QdrantClient(path=str(settings.qdrant_local_path.resolve()))
        else:
            self.client = QdrantClient(
                url=settings.qdrant_url,
                api_key=settings.qdrant_api_key.get_secret_value()
                if settings.qdrant_api_key
                else None,
                timeout=15,
            )

    def collection_exists(self) -> bool:
        return bool(self.client.collection_exists(self.collection_name))

    def ensure_collection(self, dimension: int, recreate: bool = False) -> None:
        """Create a compatible named-vector collection; delete only on explicit request."""
        if self.collection_exists():
            if recreate:
                self.client.delete_collection(self.collection_name)
            else:
                self.validate_collection_config(dimension)
                return
        self.client.create_collection(
            collection_name=self.collection_name,
            vectors_config={
                VECTOR_NAME: models.VectorParams(size=dimension, distance=models.Distance.COSINE)
            },
        )

    def validate_collection_config(self, dimension: int) -> None:
        """Reject existing collections that are incompatible with current BGE output."""
        info = self.client.get_collection(self.collection_name)
        config = info.config.params.vectors
        if not isinstance(config, dict) or VECTOR_NAME not in config:
            raise QdrantStoreError("Collection does not expose the required named vector 'dense'")
        vector = config[VECTOR_NAME]
        if vector.size != dimension or vector.distance != models.Distance.COSINE:
            raise QdrantStoreError("Collection dense vector dimension or distance is incompatible")

    def create_payload_indexes(self) -> None:
        """Create useful filter indexes; Qdrant safely treats duplicate creation as idempotent."""
        fields = {
            "chunk_id": models.PayloadSchemaType.KEYWORD,
            "document_id": models.PayloadSchemaType.KEYWORD,
            "document_version_id": models.PayloadSchemaType.KEYWORD,
            "provision_version_id": models.PayloadSchemaType.KEYWORD,
            "status": models.PayloadSchemaType.KEYWORD,
            "jurisdiction": models.PayloadSchemaType.KEYWORD,
            "document_type": models.PayloadSchemaType.KEYWORD,
            "article_number": models.PayloadSchemaType.INTEGER,
            "clause_number": models.PayloadSchemaType.INTEGER,
            "chapter_number": models.PayloadSchemaType.KEYWORD,
            "effective_from_ts": models.PayloadSchemaType.INTEGER,
            "effective_to_ts": models.PayloadSchemaType.INTEGER,
            "is_open_ended": models.PayloadSchemaType.BOOL,
        }
        for field_name, field_schema in fields.items():
            self.client.create_payload_index(
                collection_name=self.collection_name,
                field_name=field_name,
                field_schema=field_schema,
                wait=True,
            )

    def _payload(self, chunk: LegalChunk, input_sha256: str) -> dict[str, Any]:
        payload = chunk.model_dump(mode="json")
        payload.update({"embedding_text_version": "v1", "input_jsonl_sha256": input_sha256})
        return payload

    def upsert_points(
        self, chunks: Sequence[LegalChunk], vectors: Sequence[Sequence[float]], input_sha256: str
    ) -> None:
        """Idempotently upsert one named dense vector per legal chunk."""
        if len(chunks) != len(vectors):
            raise ValueError("chunk and vector counts must match")
        points = [
            models.PointStruct(
                id=build_qdrant_point_id(chunk.chunk_id),
                vector={VECTOR_NAME: list(vector)},
                payload=self._payload(chunk, input_sha256),
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        self.client.upsert(collection_name=self.collection_name, points=points, wait=True)

    def upsert_temporal_chunks(
        self,
        chunks: Sequence[TemporalIndexedChunk],
        vectors: Sequence[Sequence[float]],
        input_sha256: str,
    ) -> None:
        """Idempotently upsert versioned chunks carrying temporal range payload fields."""
        if len(chunks) != len(vectors):
            raise ValueError("chunk and vector counts must match")
        points = [
            models.PointStruct(
                id=build_qdrant_point_id(chunk.chunk_id),
                vector={VECTOR_NAME: list(vector)},
                payload=chunk.to_qdrant_payload(input_sha256),
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        self.client.upsert(collection_name=self.collection_name, points=points, wait=True)

    def _filter(
        self,
        filters: LegalSearchFilters | None,
        query_context: LegalQueryContext | None = None,
    ) -> models.Filter | None:
        return build_qdrant_filter(filters, query_context)

    def query_dense(
        self,
        vector: Sequence[float],
        limit: int,
        article_number: int | None = None,
        clause_number: int | None = None,
        document_id: str | None = None,
        filters: LegalSearchFilters | None = None,
        query_context: LegalQueryContext | None = None,
    ) -> list[Any]:
        """Search named dense vectors and return scored Qdrant point objects."""
        try:
            effective_filters = filters
            if effective_filters is None and any(
                val is not None for val in (article_number, clause_number, document_id)
            ):
                effective_filters = LegalSearchFilters(
                    article_number=article_number,
                    clause_number=clause_number,
                    document_id=document_id,
                )
            response = self.client.query_points(
                collection_name=self.collection_name,
                query=list(vector),
                using=VECTOR_NAME,
                query_filter=self._filter(effective_filters, query_context),
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
            return list(response.points)
        except Exception as exc:
            raise QdrantStoreError(f"Dense Qdrant query failed: {exc}") from exc

    def get_by_chunk_id(self, chunk_id: str) -> dict[str, Any] | None:
        """Return verified source payload by its public chunk ID."""
        records, _ = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=models.Filter(
                must=[
                    models.FieldCondition(key="chunk_id", match=models.MatchValue(value=chunk_id))
                ]
            ),
            limit=1,
            with_payload=True,
            with_vectors=False,
        )
        if not records:
            return None
        payload = cast(Mapping[str, Any], records[0].payload or {})
        return dict(payload)

    def get_point_id_by_chunk_id(self, chunk_id: str) -> str | None:
        """Return the persisted point UUID for an explicit idempotence check."""
        records, _ = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=models.Filter(
                must=[
                    models.FieldCondition(key="chunk_id", match=models.MatchValue(value=chunk_id))
                ]
            ),
            limit=1,
            with_payload=False,
            with_vectors=False,
        )
        return str(records[0].id) if records else None

    def count_points(self) -> int:
        return int(self.client.count(collection_name=self.collection_name, exact=True).count)

    def collection_ready(self) -> bool:
        try:
            return self.collection_exists() and self.count_points() > 0
        except Exception:
            return False

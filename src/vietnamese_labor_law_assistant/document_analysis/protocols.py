"""Injectable ports isolating Week-11 document parsers and storage for offline tests."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from .models import RawParseOutput, StoredDocumentArtifact


class DocxParserPort(Protocol):
    """Port parsing an untrusted on-disk DOCX file without calling ingestion/."""

    def parse(self, file_path: Path, *, deadline: float | None = None) -> RawParseOutput: ...


class PdfParserPort(Protocol):
    """Port parsing an untrusted on-disk PDF text layer without silent OCR."""

    def parse(
        self,
        file_path: Path,
        *,
        max_pages: int = 200,
        deadline: float | None = None,
    ) -> RawParseOutput: ...


class DocumentStoragePort(Protocol):
    """Port storing and cleaning UUID-named untrusted attachment artifacts safely."""

    def save_bytes(self, extension: str, raw_bytes: bytes) -> StoredDocumentArtifact: ...

    def resolve_safe_path(self, stored_filename: str) -> Path: ...

    def delete_stored_filename(self, stored_filename: str) -> bool: ...

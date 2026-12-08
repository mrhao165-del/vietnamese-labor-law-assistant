"""Stable metadata-aware lexical document text."""

from __future__ import annotations

from typing import Protocol

LEXICAL_TEXT_VERSION = "v1"


class _LexicalChunkLike(Protocol):
    document_name: str
    chapter_title: str | None
    section_title: str | None
    article_number: int
    article_title: str | None
    clause_number: int | None
    point_label: str | None
    content: str


def build_lexical_text(chunk: _LexicalChunkLike) -> str:
    values = [
        chunk.document_name,
        chunk.chapter_title,
        chunk.section_title,
        f"Điều {chunk.article_number}",
        chunk.article_title,
    ]
    if chunk.clause_number:
        values.append(f"Khoản {chunk.clause_number}")
    if chunk.point_label:
        values.append(f"Điểm {chunk.point_label}")
    values.append(chunk.content)
    return "\n".join(value for value in values if value)

"""SQLite repository for conversation history with optional public ownership isolation."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from .db_schema import DatabaseMigrationError, upgrade_database


class ConversationRepositoryError(RuntimeError):
    """Raised when the configured runtime database cannot be used safely."""


class ConversationOwnershipError(PermissionError):
    """Raised when public profile ownership checks block access to a conversation or feedback."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_owner_id(owner_id: str | None) -> str | None:
    if owner_id is None:
        return None
    stripped = owner_id.strip()
    return stripped or None


class ConversationRepository:
    def __init__(
        self,
        database_path: Path,
        *,
        deployment_profile: Literal["local", "public"] = "local",
    ) -> None:
        self.database_path = database_path
        self.deployment_profile: Literal["local", "public"] = deployment_profile

    def initialize(self) -> None:
        try:
            upgrade_database(self.database_path)
        except DatabaseMigrationError as exc:
            raise ConversationRepositoryError("runtime database is unavailable") from exc

    def _require_owner_for_write(self, owner_id: str | None) -> str | None:
        normalized = _normalize_owner_id(owner_id)
        if self.deployment_profile == "public" and normalized is None:
            raise ConversationOwnershipError("owner_id is required in public deployment profile")
        return normalized

    def _authorize_owner(self, row_owner_id: str | None, caller_owner_id: str | None) -> None:
        normalized_caller = _normalize_owner_id(caller_owner_id)
        if self.deployment_profile == "public":
            if normalized_caller is None or row_owner_id != normalized_caller:
                raise ConversationOwnershipError("conversation ownership verification failed")
            return
        if row_owner_id is not None and normalized_caller is not None:
            if row_owner_id != normalized_caller:
                raise ConversationOwnershipError("conversation ownership verification failed")

    def list_conversations(
        self,
        limit: int = 50,
        *,
        owner_id: str | None = None,
    ) -> list[dict[str, str]]:
        normalized_caller = _normalize_owner_id(owner_id)
        if self.deployment_profile == "public" and normalized_caller is None:
            raise ConversationOwnershipError("owner_id is required in public deployment profile")
        with contextlib.closing(self._connect()) as connection:
            if self.deployment_profile == "public" or normalized_caller is not None:
                rows = connection.execute(
                    "SELECT id, title, created_at, updated_at FROM conversations "
                    "WHERE owner_id = ? ORDER BY updated_at DESC LIMIT ?",
                    (normalized_caller, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT id, title, created_at, updated_at FROM conversations "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def create_conversation(
        self,
        title: str,
        *,
        owner_id: str | None = None,
    ) -> dict[str, str]:
        if not title.strip() or len(title) > 120:
            raise ValueError("conversation title is invalid")
        effective_owner = self._require_owner_for_write(owner_id)
        now, identifier = _now(), str(uuid.uuid4())
        with contextlib.closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    "INSERT INTO conversations(id, owner_id, title, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (identifier, effective_owner, title, now, now),
                )
        return {"id": identifier, "title": title, "created_at": now, "updated_at": now}

    def ensure_conversation(
        self,
        conversation_id: str | None,
        title: str,
        *,
        owner_id: str | None = None,
    ) -> dict[str, str]:
        if conversation_id is None:
            return self.create_conversation(title, owner_id=owner_id)
        with contextlib.closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT id, owner_id, title, created_at, updated_at "
                "FROM conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
        if row is None:
            raise KeyError("conversation not found")
        row_owner = str(row["owner_id"]) if row["owner_id"] is not None else None
        self._authorize_owner(row_owner, owner_id)
        return {
            "id": str(row["id"]),
            "title": str(row["title"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def messages(
        self,
        conversation_id: str,
        *,
        owner_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with contextlib.closing(self._connect()) as connection:
            conv_row = connection.execute(
                "SELECT owner_id FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            if conv_row is None:
                raise KeyError("conversation not found")
            row_owner = str(conv_row["owner_id"]) if conv_row["owner_id"] is not None else None
            self._authorize_owner(row_owner, owner_id)
            rows = connection.execute(
                "SELECT m.id, m.conversation_id, m.role, m.content, m.metadata_json, "
                "m.created_at, f.value "
                "AS feedback FROM messages m LEFT JOIN feedback f ON f.message_id = m.id "
                "WHERE m.conversation_id = ? ORDER BY m.created_at ASC",
                (conversation_id,),
            ).fetchall()
        return [
            {
                **dict(row),
                "metadata": json.loads(str(row["metadata_json"])),
                "feedback": row["feedback"],
            }
            for row in rows
        ]

    def add_message(
        self,
        conversation_id: str,
        role: Literal["user", "assistant"],
        content: str,
        metadata: dict[str, Any],
        *,
        owner_id: str | None = None,
    ) -> dict[str, Any]:
        now, identifier = _now(), str(uuid.uuid4())
        with contextlib.closing(self._connect()) as connection:
            if self.deployment_profile == "public" or _normalize_owner_id(owner_id) is not None:
                conv_row = connection.execute(
                    "SELECT owner_id FROM conversations WHERE id = ?", (conversation_id,)
                ).fetchone()
                if conv_row is not None:
                    row_owner = (
                        str(conv_row["owner_id"]) if conv_row["owner_id"] is not None else None
                    )
                    self._authorize_owner(row_owner, owner_id)
            with connection:
                connection.execute(
                    "INSERT INTO messages(id, conversation_id, role, content, metadata_json, "
                    "created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        identifier,
                        conversation_id,
                        role,
                        content,
                        json.dumps(metadata, ensure_ascii=False),
                        now,
                    ),
                )
                connection.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id)
                )
        return {
            "id": identifier,
            "conversation_id": conversation_id,
            "role": role,
            "content": content,
            "metadata": metadata,
            "created_at": now,
            "feedback": None,
        }

    def delete_conversation(
        self,
        conversation_id: str,
        *,
        owner_id: str | None = None,
    ) -> bool:
        with contextlib.closing(self._connect()) as connection:
            conv_row = connection.execute(
                "SELECT owner_id FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            if conv_row is None:
                return False
            row_owner = str(conv_row["owner_id"]) if conv_row["owner_id"] is not None else None
            self._authorize_owner(row_owner, owner_id)
            with connection:
                deleted = connection.execute(
                    "DELETE FROM conversations WHERE id = ?", (conversation_id,)
                ).rowcount
        return bool(deleted)

    def set_feedback(
        self,
        message_id: str,
        value: Literal["up", "down"],
        note: str | None,
        *,
        owner_id: str | None = None,
    ) -> bool:
        if value not in {"up", "down"}:
            raise ValueError("feedback value is invalid")
        if note is not None and len(note) > 1000:
            raise ValueError("feedback note is too long")
        now = _now()
        with contextlib.closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT c.owner_id AS owner_id "
                "FROM messages m "
                "JOIN conversations c ON c.id = m.conversation_id "
                "WHERE m.id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                return False
            row_owner = str(row["owner_id"]) if row["owner_id"] is not None else None
            self._authorize_owner(row_owner, owner_id)
            with connection:
                connection.execute(
                    "INSERT INTO feedback(message_id, value, note, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(message_id) DO UPDATE SET "
                    "value=excluded.value, note=excluded.note, "
                    "updated_at=excluded.updated_at",
                    (message_id, value, note, now, now),
                )
        return True

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection

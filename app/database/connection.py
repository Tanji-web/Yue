from __future__ import annotations

import math
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiosqlite

from app.database.memory_safety import validate_memory_content
from app.database.schema import SCHEMA_SQL, SCHEMA_VERSION
from app.security.vault import TextVault


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class TelegramMessageOrigin:
    """Authenticated Telegram identifiers attached to one stored user message."""

    owner_id: int
    chat_id: int
    chat_type: str
    telegram_user_id: int
    telegram_message_id: int


_TERM_ALIASES = {
    "images": "image",
    "pictures": "picture",
    "photos": "photo",
    "pfps": "pfp",
    "avatars": "avatar",
}
_VISUAL_QUERY_TERMS = {"image", "picture", "photo", "pfp", "avatar", "visual", "profile"}
_STOP_WORDS = {
    "about",
    "after",
    "again",
    "also",
    "am",
    "an",
    "and",
    "any",
    "are",
    "as",
    "at",
    "be",
    "because",
    "been",
    "before",
    "being",
    "but",
    "by",
    "can",
    "could",
    "did",
    "do",
    "does",
    "doing",
    "for",
    "from",
    "had",
    "has",
    "have",
    "he",
    "her",
    "here",
    "him",
    "his",
    "how",
    "i",
    "if",
    "in",
    "into",
    "is",
    "it",
    "its",
    "just",
    "me",
    "more",
    "most",
    "my",
    "of",
    "off",
    "on",
    "once",
    "one",
    "or",
    "our",
    "out",
    "over",
    "own",
    "please",
    "previous",
    "recall",
    "remember",
    "same",
    "she",
    "should",
    "so",
    "some",
    "such",
    "tell",
    "than",
    "that",
    "the",
    "their",
    "them",
    "then",
    "there",
    "these",
    "they",
    "this",
    "those",
    "through",
    "to",
    "too",
    "under",
    "until",
    "up",
    "very",
    "was",
    "we",
    "were",
    "what",
    "when",
    "where",
    "which",
    "while",
    "earlier",
    "last",
    "now",
    "previously",
    "who",
    "why",
    "will",
    "with",
    "would",
    "you",
    "your",
}


def _terms(text: str) -> set[str]:
    """Tokenise memory text, drop common conversational words, and normalise plurals."""
    raw_terms = (term.casefold() for term in re.findall(r"[\w']{3,}", text))
    normalised: set[str] = set()
    for term in raw_terms:
        if term in _STOP_WORDS:
            continue
        if term.endswith("ies") and len(term) > 4:
            term = term[:-3] + "y"
        elif term.endswith("s") and len(term) > 4 and not term.endswith("ss"):
            term = term[:-1]
        normalised.add(_TERM_ALIASES.get(term, term))
    return normalised


def _normalise_memory_text(text: str) -> str:
    return " ".join(text.casefold().split())


class Database:
    """Local encrypted-content SQLite store. Search decrypts only in process memory."""

    def __init__(self, path: Path, vault: TextVault) -> None:
        self.path = path
        self.vault = vault

    @asynccontextmanager
    async def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = await aiosqlite.connect(self.path, timeout=10)
        db.row_factory = aiosqlite.Row
        try:
            await db.execute("PRAGMA foreign_keys = ON")
            await db.execute("PRAGMA busy_timeout = 10000")
            await db.execute("PRAGMA secure_delete = ON")
            yield db
        finally:
            await db.close()

    async def initialize(self) -> None:
        async with self.connection() as db:
            await db.execute("PRAGMA journal_mode = WAL")
            await db.executescript(SCHEMA_SQL)
            now = utc_now()
            await db.execute(
                "INSERT OR IGNORE INTO app_state(id, active_session_id, created_at, updated_at) "
                "VALUES (1, 1, ?, ?)",
                (now, now),
            )
            await db.commit()
            # Version 5 performs a one-time cleanup of the older full-roster group
            # prototype. Keep this migration explicitly keyed to v5 so a future additive
            # migration never repeats that destructive cleanup on a healthy live database.
            cursor = await db.execute("SELECT 1 FROM schema_migrations WHERE version = 5 LIMIT 1")
            group_cleanup_applied = await cursor.fetchone() is not None
            if not group_cleanup_applied:
                await db.execute("BEGIN IMMEDIATE")
                await db.execute(
                    "DELETE FROM memories WHERE id IN ("
                    "SELECT DISTINCT memory_id FROM memory_sources "
                    "WHERE conversation_key LIKE 'group:telegram:%')"
                )
                await db.execute(
                    "DELETE FROM messages WHERE conversation_key LIKE 'group:telegram:%'"
                )
                await db.execute(
                    "DELETE FROM memory_sources WHERE conversation_key LIKE 'group:telegram:%'"
                )
                await db.execute(
                    "DELETE FROM telegram_consents WHERE chat_type IN ('group', 'supergroup')"
                )
                await db.execute("DELETE FROM telegram_chat_members")
                await db.commit()
                checkpoint = await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                checkpoint_row = await checkpoint.fetchone()
                if checkpoint_row is None or int(checkpoint_row[0]) != 0:
                    raise RuntimeError(
                        "Yue's one-time group-data cleanup is pending because SQLite could not "
                        "confirm the WAL checkpoint. Restart Yue after other database users close."
                    )
                await db.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (5, ?)",
                    (now,),
                )
                await db.commit()

            cursor = await db.execute(
                "SELECT 1 FROM schema_migrations WHERE version = ? LIMIT 1",
                (SCHEMA_VERSION,),
            )
            if await cursor.fetchone() is None:
                # Version 6 is additive: the access registry tables were created above.
                await db.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (SCHEMA_VERSION, now),
                )
            await db.commit()

    async def active_session_id(self) -> int:
        async with self.connection() as db:
            cursor = await db.execute("SELECT active_session_id FROM app_state WHERE id = 1")
            row = await cursor.fetchone()
            return int(row[0]) if row else 1

    async def reset_session(self) -> int:
        async with self.connection() as db:
            await db.execute(
                "UPDATE app_state SET active_session_id = active_session_id + 1, updated_at = ? "
                "WHERE id = 1",
                (utc_now(),),
            )
            await db.commit()
            cursor = await db.execute("SELECT active_session_id FROM app_state WHERE id = 1")
            row = await cursor.fetchone()
            return int(row[0])

    async def save_message(self, *, conversation_key: str, role: str, content: str) -> int:
        content = content.strip()
        if role not in {"user", "assistant"}:
            raise ValueError("role must be 'user' or 'assistant'")
        if not content or len(content) > 30_000:
            raise ValueError("Message content must be 1–30,000 characters")
        session_id = await self.active_session_id()
        encrypted = self.vault.encrypt(content)
        async with self.connection() as db:
            cursor = await db.execute(
                "INSERT INTO messages(conversation_key, session_id, role, content_enc, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (conversation_key, session_id, role, encrypted, utc_now()),
            )
            await db.commit()
            return int(cursor.lastrowid)

    async def save_telegram_message(
        self,
        *,
        conversation_key: str,
        content: str,
        origin: TelegramMessageOrigin,
    ) -> int | None:
        """Atomically store an encrypted Telegram message and its unique provenance.

        Returns ``None`` for a duplicate Telegram message tuple. The tuple includes the
        Yue owner, chat, and Telegram message ID; the authenticated sender ID is retained
        alongside it so participant-scoped audits and cleanup remain possible.
        """
        content = content.strip()
        if not content or len(content) > 30_000:
            raise ValueError("Message content must be 1–30,000 characters")
        identifiers = (
            origin.owner_id,
            origin.telegram_user_id,
            origin.telegram_message_id,
        )
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
            for value in identifiers
        ):
            raise ValueError("Telegram owner, user and message IDs must be positive integers")
        if (
            isinstance(origin.chat_id, bool)
            or not isinstance(origin.chat_id, int)
            or origin.chat_id == 0
        ):
            raise ValueError("Telegram chat ID must be a non-zero integer")
        if origin.chat_type not in {"private", "group", "supergroup"}:
            raise ValueError("Unsupported Telegram chat type")
        if origin.chat_type == "private" and origin.chat_id != origin.telegram_user_id:
            raise ValueError("Private Telegram origin must match the sender's chat ID")
        if origin.chat_type in {"group", "supergroup"} and origin.chat_id >= 0:
            raise ValueError("Group Telegram origin must use a negative chat ID")
        if origin.chat_type == "private":
            expected_scope = (
                "owner:telegram"
                if origin.telegram_user_id == origin.owner_id
                else f"guest:telegram:{origin.telegram_user_id}"
            )
        else:
            expected_scope = f"group:telegram:{origin.chat_id}"
        if conversation_key != expected_scope:
            raise ValueError(
                "Telegram conversation key does not match its owner, chat and sender provenance"
            )

        encrypted = self.vault.encrypt(content)
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT message_id FROM telegram_message_origins WHERE owner_id = ? "
                "AND chat_id = ? AND telegram_message_id = ? LIMIT 1",
                (origin.owner_id, origin.chat_id, origin.telegram_message_id),
            )
            if await cursor.fetchone() is not None:
                await db.rollback()
                return None
            cursor = await db.execute("SELECT active_session_id FROM app_state WHERE id = 1")
            state = await cursor.fetchone()
            session_id = int(state[0]) if state else 1
            cursor = await db.execute(
                "INSERT INTO messages(conversation_key, session_id, role, content_enc, created_at) "
                "VALUES (?, ?, 'user', ?, ?)",
                (conversation_key, session_id, encrypted, utc_now()),
            )
            message_id = int(cursor.lastrowid)
            await db.execute(
                "INSERT INTO telegram_message_origins(message_id, owner_id, chat_id, chat_type, "
                "telegram_user_id, telegram_message_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    origin.owner_id,
                    origin.chat_id,
                    origin.chat_type,
                    origin.telegram_user_id,
                    origin.telegram_message_id,
                    utc_now(),
                ),
            )
            await db.commit()
            return message_id

    async def recent_messages(
        self,
        *,
        conversation_key: str,
        limit: int = 16,
        include_telegram_user_ids: bool = False,
    ) -> list[dict[str, Any]]:
        session_id = await self.active_session_id()
        async with self.connection() as db:
            if include_telegram_user_ids:
                cursor = await db.execute(
                    "SELECT messages.role, messages.content_enc, "
                    "telegram_message_origins.telegram_user_id "
                    "FROM messages LEFT JOIN telegram_message_origins "
                    "ON telegram_message_origins.message_id = messages.id "
                    "WHERE messages.conversation_key = ? AND messages.session_id = ? "
                    "ORDER BY messages.id DESC LIMIT ?",
                    (conversation_key, session_id, limit),
                )
            else:
                cursor = await db.execute(
                    "SELECT role, content_enc FROM messages "
                    "WHERE conversation_key = ? AND session_id = ? ORDER BY id DESC LIMIT ?",
                    (conversation_key, session_id, limit),
                )
            rows = await cursor.fetchall()
        history: list[dict[str, Any]] = []
        for row in reversed(rows):
            item: dict[str, Any] = {
                "role": row["role"],
                "content": self.vault.decrypt(row["content_enc"]),
            }
            if include_telegram_user_ids and row["telegram_user_id"] is not None:
                item["telegram_user_id"] = int(row["telegram_user_id"])
            history.append(item)
        return history

    async def add_memory(
        self,
        *,
        category: str,
        content: str,
        confidence: float = 1.0,
        sensitivity: str = "normal",
    ) -> int:
        category = category.strip().lower()
        content = content.strip()
        if not category or len(category) > 40:
            raise ValueError("Memory category must be 1–40 characters")
        if not content or len(content) > 2000:
            raise ValueError("Memory content must be 1–2,000 characters")
        if not 0 <= confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
        if sensitivity not in {"normal", "sensitive"}:
            raise ValueError("sensitivity must be 'normal' or 'sensitive'")
        validate_memory_content(content, sensitivity=sensitivity)
        now = utc_now()
        async with self.connection() as db:
            cursor = await db.execute(
                "INSERT INTO memories(category, content_enc, confidence, sensitivity, "
                "status, created_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
                (category, self.vault.encrypt(content), confidence, sensitivity, now, now),
            )
            await db.commit()
            return int(cursor.lastrowid)

    async def find_duplicate_memory(
        self, *, category: str, content: str, sensitivity: str = "normal"
    ) -> int | None:
        """Find an exact active duplicate without returning its decrypted content."""
        category = category.strip().lower()
        normalised_content = _normalise_memory_text(content)
        if not category or len(category) > 40 or not normalised_content:
            return None
        if len(normalised_content) > 2000:
            return None
        async with self.connection() as db:
            cursor = await db.execute(
                "SELECT id, content_enc FROM memories WHERE category = ? AND sensitivity = ? "
                "AND status = 'active' ORDER BY id DESC",
                (category, sensitivity),
            )
            rows = await cursor.fetchall()
        for row in rows:
            existing = self.vault.decrypt(row["content_enc"])
            if _normalise_memory_text(existing) == normalised_content:
                return int(row["id"])
        return None

    async def update_memory(
        self,
        memory_id: int,
        *,
        category: str,
        content: str,
        confidence: float | None = None,
    ) -> bool:
        """Correct an active memory while preserving its sensitivity classification."""
        category = category.strip().lower()
        content = content.strip()
        if not category or len(category) > 40:
            raise ValueError("Memory category must be 1–40 characters")
        if not content or len(content) > 2000:
            raise ValueError("Memory content must be 1–2,000 characters")
        if confidence is not None and not 0 <= confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")

        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT sensitivity FROM memories WHERE id = ? AND status = 'active'",
                (memory_id,),
            )
            existing = await cursor.fetchone()
            if existing is None:
                await db.rollback()
                return False
            sensitivity = str(existing["sensitivity"])
            try:
                validate_memory_content(content, sensitivity=sensitivity)
            except ValueError:
                await db.rollback()
                raise

            duplicate_cursor = await db.execute(
                "SELECT id, content_enc FROM memories WHERE category = ? AND sensitivity = ? "
                "AND status = 'active' AND id <> ? ORDER BY id DESC",
                (category, sensitivity, memory_id),
            )
            for duplicate in await duplicate_cursor.fetchall():
                duplicate_content = self.vault.decrypt(duplicate["content_enc"])
                if _normalise_memory_text(duplicate_content) == _normalise_memory_text(content):
                    await db.rollback()
                    raise ValueError(
                        f"An identical active memory already exists as #{int(duplicate['id'])}; "
                        "edit that record or forget the duplicate first."
                    )

            if confidence is None:
                cursor = await db.execute(
                    "UPDATE memories SET category = ?, content_enc = ?, updated_at = ? "
                    "WHERE id = ? AND status = 'active'",
                    (category, self.vault.encrypt(content), utc_now(), memory_id),
                )
            else:
                cursor = await db.execute(
                    "UPDATE memories SET category = ?, content_enc = ?, confidence = ?, "
                    "updated_at = ? WHERE id = ? AND status = 'active'",
                    (
                        category,
                        self.vault.encrypt(content),
                        confidence,
                        utc_now(),
                        memory_id,
                    ),
                )
            await db.commit()
            updated = cursor.rowcount > 0
            if updated:
                await self._checkpoint_wal(db)
            return updated

    async def list_memories(
        self, *, limit: int = 100, include_sensitive: bool = True
    ) -> list[dict[str, Any]]:
        async with self.connection() as db:
            query = (
                "SELECT id, category, content_enc, confidence, sensitivity, created_at "
                "FROM memories WHERE status = 'active' "
            )
            if not include_sensitive:
                query += "AND sensitivity = 'normal' "
            query += "ORDER BY id DESC LIMIT ?"
            cursor = await db.execute(query, (limit,))
            rows = await cursor.fetchall()
        return [
            {
                "id": int(row["id"]),
                "category": row["category"],
                "content": self.vault.decrypt(row["content_enc"]),
                "confidence": float(row["confidence"]),
                "sensitivity": row["sensitivity"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    async def retrieve_memories(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        query_terms = _terms(query)
        if not query_terms or limit <= 0:
            return []
        # Sensitive entries are intentionally excluded from cloud-model context.
        memories = await self.list_memories(limit=5000, include_sensitive=False)
        if not memories:
            return []

        memory_terms = [_terms(memory["content"] + " " + memory["category"]) for memory in memories]
        document_frequency: dict[str, int] = {}
        for terms in memory_terms:
            for term in terms:
                document_frequency[term] = document_frequency.get(term, 0) + 1

        document_count = len(memories)
        query_weights = {
            term: 1.0 + math.log((document_count + 1) / (document_frequency.get(term, 0) + 1))
            for term in query_terms
        }
        total_query_weight = sum(query_weights.values()) or 1.0
        visual_query = bool(query_terms & _VISUAL_QUERY_TERMS)
        ranked: list[tuple[float, int, dict[str, Any]]] = []
        for memory, terms in zip(memories, memory_terms, strict=True):
            overlap = query_terms & terms
            score = 0.0
            if overlap:
                matched_weight = sum(query_weights[term] for term in overlap)
                coverage = matched_weight / total_query_weight
                precision = len(overlap) / max(1, len(terms))
                score = (0.8 * coverage) + (0.2 * precision)
            # Visual notes are intentionally discoverable from common image/profile queries.
            if memory["category"] == "visual" and visual_query:
                score = max(score, 0.45)
            score *= float(memory["confidence"])
            if score >= 0.12:
                ranked.append((score, int(memory["id"]), memory))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [memory for _, _, memory in ranked[:limit]]

    async def forget_memory(self, memory_id: int) -> bool:
        """Hard-delete a memory row and checkpoint the WAL on a best-effort basis.

        SQLite secure_delete is enabled for every connection. Backups and filesystem-level
        snapshots are outside this operation and must be managed separately.
        """
        async with self.connection() as db:
            cursor = await db.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            await db.commit()
            removed = cursor.rowcount > 0
            if removed:
                await self._checkpoint_wal(db)
            return removed

    @staticmethod
    async def _checkpoint_wal(db: Any) -> None:
        """Attempt to truncate the WAL without turning a committed edit into a failure."""
        try:
            cursor = await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            await cursor.fetchone()
        except aiosqlite.Error:
            # The row change is already committed; a later connection can checkpoint.
            return

    async def clear_character_history(self) -> tuple[int, int, int, int]:
        """Delete prior character history and invalidate old Telegram approvals.

        The caller is responsible for creating a recoverable backup and obtaining an
        explicit confirmation before invoking this destructive operation. Old consent
        records are removed because the bot's role, purpose, and disclosures have changed;
        each chat must consent again under the new notice before message processing.
        """
        async with self.connection() as db:
            message_cursor = await db.execute("SELECT COUNT(*) FROM messages")
            memory_cursor = await db.execute("SELECT COUNT(*) FROM memories")
            consent_cursor = await db.execute("SELECT COUNT(*) FROM telegram_consents")
            member_cursor = await db.execute("SELECT COUNT(*) FROM telegram_chat_members")
            group_participant_cursor = await db.execute(
                "SELECT COUNT(*) FROM telegram_group_participants"
            )
            message_row = await message_cursor.fetchone()
            memory_row = await memory_cursor.fetchone()
            consent_row = await consent_cursor.fetchone()
            member_row = await member_cursor.fetchone()
            group_participant_row = await group_participant_cursor.fetchone()
            message_count = int(message_row[0])
            memory_count = int(memory_row[0])
            consent_count = int(consent_row[0]) + int(group_participant_row[0])
            member_count = int(member_row[0])

            await db.execute("BEGIN IMMEDIATE")
            await db.execute("DELETE FROM messages")
            # memory_sources rows are removed through their ON DELETE CASCADE rule.
            await db.execute("DELETE FROM memories")
            # A new role/purpose requires fresh per-chat consent and membership snapshots.
            await db.execute("DELETE FROM telegram_provider_consents")
            await db.execute("DELETE FROM telegram_consents")
            await db.execute("DELETE FROM telegram_chat_members")
            await db.execute("DELETE FROM telegram_group_participants")
            await db.execute("DELETE FROM telegram_group_authorizations")
            await db.execute("DELETE FROM telegram_message_origins")
            await db.execute(
                "UPDATE app_state SET active_session_id = active_session_id + 1, "
                "updated_at = ? WHERE id = 1",
                (utc_now(),),
            )
            await db.commit()
            await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return message_count, memory_count, consent_count, member_count

    async def message_count(self) -> int:
        async with self.connection() as db:
            cursor = await db.execute("SELECT COUNT(*) FROM messages")
            row = await cursor.fetchone()
            return int(row[0])

    async def memory_count(self) -> int:
        async with self.connection() as db:
            cursor = await db.execute("SELECT COUNT(*) FROM memories WHERE status = 'active'")
            row = await cursor.fetchone()
            return int(row[0])

    async def backup(self, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        async with self.connection() as source:
            target = await aiosqlite.connect(destination)
            try:
                await source.backup(target)
            finally:
                await target.close()
        return destination

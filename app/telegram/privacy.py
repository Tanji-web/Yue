from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from app.database.connection import Database, utc_now
from app.database.memory_safety import validate_memory_content
from app.telegram.consent import TelegramConsentChatType, TelegramConsentRepository

TelegramScopeKind = Literal["owner", "guest", "group"]


@dataclass(frozen=True)
class TelegramScopeDeletion:
    """Counts from a local, scope-bounded deletion operation."""

    conversation_key: str
    messages_deleted: int
    memories_deleted: int
    provenance_links_deleted: int
    wal_checkpointed: bool


@dataclass(frozen=True)
class TelegramWithdrawalResult:
    consent_revoked: bool
    deletion: TelegramScopeDeletion


def validate_telegram_conversation_key(conversation_key: str) -> TelegramScopeKind:
    """Accept only canonical Telegram keys; local owner data is never in scope."""
    if not isinstance(conversation_key, str):
        raise ValueError("Telegram conversation key must be text")
    if conversation_key == "owner:telegram":
        return "owner"

    parts = conversation_key.split(":")
    if len(parts) != 3 or parts[1] != "telegram":
        raise ValueError("Only canonical Telegram conversation keys can be erased")

    kind, _, raw_id = parts
    try:
        scope_id = int(raw_id)
    except ValueError as exc:
        raise ValueError("Telegram conversation key contains an invalid ID") from exc

    # Reject alternate spellings such as +123, 00123, or whitespace.
    if str(scope_id) != raw_id:
        raise ValueError("Telegram conversation key must use a canonical integer ID")
    if kind == "guest" and scope_id > 0:
        return "guest"
    if kind == "group" and scope_id < 0:
        return "group"
    raise ValueError("Telegram conversation key has an invalid scope or ID")


class TelegramPrivacyService:
    """Local provenance and deletion operations for Telegram-derived data.

    This service does not receive Telegram updates, send messages, or enable the
    global AI-policy gate. A future adapter must call these methods only after
    authenticating the Telegram actor and resolving a trusted access decision.
    """

    def __init__(
        self,
        *,
        database: Database,
        consents: TelegramConsentRepository,
        owner_user_id: int,
    ) -> None:
        if (
            isinstance(owner_user_id, bool)
            or not isinstance(owner_user_id, int)
            or owner_user_id <= 0
        ):
            raise ValueError("owner_user_id must be a positive Telegram user ID")
        self.database = database
        self.consents = consents
        self.owner_user_id = owner_user_id

    async def record_derived_memory(
        self,
        *,
        category: str,
        content: str,
        source_conversation_keys: Iterable[str],
        confidence: float = 1.0,
        sensitivity: str = "normal",
    ) -> int:
        """Atomically save an encrypted memory and its Telegram source scopes.

        At least one existing Telegram conversation scope is required. If any
        linked scope is later erased, the entire derived memory is erased. This
        conservative rule avoids retaining mixed-scope summaries after withdrawal.
        """
        category = category.strip().lower()
        content = content.strip()
        if not category or len(category) > 40:
            raise ValueError("Memory category must be 1 to 40 characters")
        if not content or len(content) > 2000:
            raise ValueError("Memory content must be 1 to 2,000 characters")
        if not 0 <= confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
        if sensitivity not in {"normal", "sensitive"}:
            raise ValueError("sensitivity must be 'normal' or 'sensitive'")
        validate_memory_content(content, sensitivity=sensitivity)

        scopes = tuple(sorted(set(source_conversation_keys)))
        if not scopes:
            raise ValueError("At least one Telegram source conversation is required")
        for scope in scopes:
            validate_telegram_conversation_key(scope)

        now = utc_now()
        encrypted = self.database.vault.encrypt(content)
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            for scope in scopes:
                cursor = await db.execute(
                    "SELECT 1 FROM messages WHERE conversation_key = ? LIMIT 1", (scope,)
                )
                if await cursor.fetchone() is None:
                    raise ValueError(
                        f"No stored source messages exist for Telegram scope {scope!r}"
                    )

            cursor = await db.execute(
                "INSERT INTO memories(category, content_enc, confidence, sensitivity, "
                "status, created_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
                (category, encrypted, confidence, sensitivity, now, now),
            )
            memory_id = int(cursor.lastrowid)
            await db.executemany(
                "INSERT INTO memory_sources(memory_id, conversation_key, created_at) "
                "VALUES (?, ?, ?)",
                [(memory_id, scope, now) for scope in scopes],
            )
            await db.commit()
            return memory_id

    async def erase_telegram_scope(self, conversation_key: str) -> TelegramScopeDeletion:
        """Hard-delete messages and any memory derived from this whole scope.

        Local scopes such as ``owner:local`` are rejected. For groups this
        deliberately erases the whole group transcript because assistant replies
        may combine information from multiple participants.
        """
        validate_telegram_conversation_key(conversation_key)
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT COUNT(*) FROM messages WHERE conversation_key = ?", (conversation_key,)
            )
            messages_deleted = int((await cursor.fetchone())[0])

            cursor = await db.execute(
                "SELECT COUNT(DISTINCT memory_id) FROM memory_sources WHERE conversation_key = ?",
                (conversation_key,),
            )
            memories_deleted = int((await cursor.fetchone())[0])

            cursor = await db.execute(
                "SELECT COUNT(*) FROM memory_sources WHERE conversation_key = ?",
                (conversation_key,),
            )
            links_deleted = int((await cursor.fetchone())[0])

            await db.execute(
                "DELETE FROM memories WHERE id IN "
                "(SELECT memory_id FROM memory_sources WHERE conversation_key = ?)",
                (conversation_key,),
            )
            await db.execute("DELETE FROM messages WHERE conversation_key = ?", (conversation_key,))
            await db.execute(
                "DELETE FROM memory_sources WHERE conversation_key = ?", (conversation_key,)
            )
            await db.commit()

            checkpoint = await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            checkpoint_row = await checkpoint.fetchone()
            wal_checkpointed = bool(checkpoint_row is not None and int(checkpoint_row[0]) == 0)

        return TelegramScopeDeletion(
            conversation_key=conversation_key,
            messages_deleted=messages_deleted,
            memories_deleted=memories_deleted,
            provenance_links_deleted=links_deleted,
            wal_checkpointed=wal_checkpointed,
        )

    async def withdraw_consent(
        self,
        *,
        actor_user_id: int,
        telegram_user_id: int,
        chat_id: int,
        chat_type: TelegramConsentChatType,
    ) -> TelegramWithdrawalResult:
        """Revoke scoped consent first, then erase its local conversation data.

        Cleanup is idempotent: if the process stops after consent revocation,
        invoking this method again still retries deletion even when no active
        consent record remains. Revocation therefore fails closed before cleanup.
        """
        if isinstance(actor_user_id, bool) or actor_user_id != telegram_user_id:
            raise PermissionError("Only the affected Telegram user may withdraw consent")

        consent_revoked = await self.consents.revoke_consent(
            actor_user_id=actor_user_id,
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            chat_type=chat_type,
        )

        if chat_type == "private":
            scope = (
                "owner:telegram"
                if telegram_user_id == self.owner_user_id
                else f"guest:telegram:{telegram_user_id}"
            )
        else:
            scope = f"group:telegram:{chat_id}"

        deletion = await self.erase_telegram_scope(scope)
        return TelegramWithdrawalResult(consent_revoked=consent_revoked, deletion=deletion)

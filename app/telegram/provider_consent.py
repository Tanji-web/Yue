from __future__ import annotations

import re
from dataclasses import dataclass

from app.database.connection import Database, utc_now
from app.telegram.consent import (
    TELEGRAM_CONSENT_NOTICE_VERSION,
    TELEGRAM_CONSENT_POLICY_VERSION,
)

TELEGRAM_PROVIDER_CONSENT_POLICY_VERSION = "1"
TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION = "1"


def _positive_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _version(value: str, *, name: str) -> str:
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 100:
        raise ValueError(f"{name} must contain 1 to 100 characters")
    return cleaned


def _provider_id(value: str) -> str:
    cleaned = value.strip().casefold()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", cleaned):
        raise ValueError("provider_id must be a simple lowercase provider identifier")
    return cleaned


@dataclass(frozen=True)
class ProviderConsentStatus:
    active: bool
    provider_id: str
    policy_version: str | None = None
    notice_version: str | None = None


class TelegramProviderConsentRepository:
    """Persist separate participant approval for external AI in one private chat.

    This approval is intentionally distinct from ``telegram_consents``, which only
    authorizes local application processing/storage. Records contain consent metadata,
    never Telegram message content.
    """

    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def _validate_private_scope(
        *, actor_user_id: int, telegram_user_id: int, chat_id: int, chat_type: str
    ) -> None:
        if not _positive_id(telegram_user_id):
            raise ValueError("Telegram user ID must be a positive integer")
        if not _positive_id(chat_id) or chat_id != telegram_user_id:
            raise ValueError(
                "External AI consent is restricted to the participant's own private chat"
            )
        if chat_type != "private":
            raise ValueError("External AI consent is restricted to private chats")
        if not _positive_id(actor_user_id) or actor_user_id != telegram_user_id:
            raise PermissionError("Only the Telegram user whose messages are covered may consent")

    async def record_consent(
        self,
        *,
        actor_user_id: int,
        telegram_user_id: int,
        chat_id: int,
        chat_type: str,
        provider_id: str,
        affirmative: bool,
        policy_version: str = TELEGRAM_PROVIDER_CONSENT_POLICY_VERSION,
        notice_version: str = TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION,
        local_policy_version: str = TELEGRAM_CONSENT_POLICY_VERSION,
        local_notice_version: str = TELEGRAM_CONSENT_NOTICE_VERSION,
        source_message_id: int | None = None,
    ) -> int:
        self._validate_private_scope(
            actor_user_id=actor_user_id,
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            chat_type=chat_type,
        )
        if affirmative is not True:
            raise ValueError("External AI consent must be an explicit affirmative action")
        provider_id = _provider_id(provider_id)
        policy_version = _version(policy_version, name="policy_version")
        notice_version = _version(notice_version, name="notice_version")
        local_policy_version = _version(local_policy_version, name="local_policy_version")
        local_notice_version = _version(local_notice_version, name="local_notice_version")
        if source_message_id is not None and (
            not isinstance(source_message_id, int)
            or isinstance(source_message_id, bool)
            or source_message_id <= 0
        ):
            raise ValueError("source_message_id must be a positive integer")

        now = utc_now()
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT id FROM telegram_consents WHERE telegram_user_id = ? AND chat_id = ? "
                "AND chat_type = 'private' AND policy_version = ? AND notice_version = ? "
                "AND status = 'active' AND revoked_at IS NULL LIMIT 1",
                (
                    telegram_user_id,
                    chat_id,
                    local_policy_version,
                    local_notice_version,
                ),
            )
            local_consent = await cursor.fetchone()
            if local_consent is None:
                raise PermissionError(
                    "Active local-storage consent under the current notice is required first"
                )
            local_consent_id = int(local_consent["id"])
            cursor = await db.execute(
                "SELECT id, policy_version, notice_version, local_consent_id "
                "FROM telegram_provider_consents WHERE telegram_user_id = ? AND chat_id = ? "
                "AND chat_type = ? AND provider_id = ? AND status = 'active'",
                (telegram_user_id, chat_id, chat_type, provider_id),
            )
            active = await cursor.fetchone()
            if active is not None:
                consent_id = int(active["id"])
                same_version = (
                    active["policy_version"] == policy_version
                    and active["notice_version"] == notice_version
                    and int(active["local_consent_id"]) == local_consent_id
                )
                if same_version:
                    await db.execute(
                        "UPDATE telegram_provider_consents SET last_reconfirmed_at = ?, "
                        "source_message_id = COALESCE(?, source_message_id) WHERE id = ?",
                        (now, source_message_id, consent_id),
                    )
                    await db.commit()
                    return consent_id
                await db.execute(
                    "UPDATE telegram_provider_consents SET status = 'superseded' "
                    "WHERE id = ? AND status = 'active'",
                    (consent_id,),
                )

            cursor = await db.execute(
                "INSERT INTO telegram_provider_consents(telegram_user_id, chat_id, chat_type, "
                "provider_id, local_consent_id, policy_version, notice_version, granted_at, "
                "last_reconfirmed_at, source_message_id, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')",
                (
                    telegram_user_id,
                    chat_id,
                    chat_type,
                    provider_id,
                    local_consent_id,
                    policy_version,
                    notice_version,
                    now,
                    now,
                    source_message_id,
                ),
            )
            await db.commit()
            return int(cursor.lastrowid)

    async def revoke_consent(
        self,
        *,
        actor_user_id: int,
        telegram_user_id: int,
        chat_id: int,
        chat_type: str,
        provider_id: str | None = None,
    ) -> bool:
        self._validate_private_scope(
            actor_user_id=actor_user_id,
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            chat_type=chat_type,
        )
        provider_id = _provider_id(provider_id) if provider_id is not None else None
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            if provider_id is None:
                cursor = await db.execute(
                    "UPDATE telegram_provider_consents SET status = 'revoked', revoked_at = ? "
                    "WHERE telegram_user_id = ? AND chat_id = ? AND chat_type = ? "
                    "AND status = 'active'",
                    (utc_now(), telegram_user_id, chat_id, chat_type),
                )
            else:
                cursor = await db.execute(
                    "UPDATE telegram_provider_consents SET status = 'revoked', revoked_at = ? "
                    "WHERE telegram_user_id = ? AND chat_id = ? AND chat_type = ? "
                    "AND provider_id = ? AND status = 'active'",
                    (utc_now(), telegram_user_id, chat_id, chat_type, provider_id),
                )
            await db.commit()
            return cursor.rowcount > 0

    async def has_active_consent(
        self,
        *,
        telegram_user_id: int,
        chat_id: int,
        chat_type: str,
        provider_id: str,
        policy_version: str = TELEGRAM_PROVIDER_CONSENT_POLICY_VERSION,
        notice_version: str = TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION,
        local_policy_version: str = TELEGRAM_CONSENT_POLICY_VERSION,
        local_notice_version: str = TELEGRAM_CONSENT_NOTICE_VERSION,
    ) -> bool:
        if (
            chat_type == "private"
            and _positive_id(telegram_user_id)
            and _positive_id(chat_id)
            and chat_id != telegram_user_id
        ):
            return False
        if not _positive_id(telegram_user_id):
            return False
        if not _positive_id(chat_id) or chat_id != telegram_user_id or chat_type != "private":
            return False
        provider_id = _provider_id(provider_id)
        policy_version = _version(policy_version, name="policy_version")
        notice_version = _version(notice_version, name="notice_version")
        local_policy_version = _version(local_policy_version, name="local_policy_version")
        local_notice_version = _version(local_notice_version, name="local_notice_version")
        async with self.database.connection() as db:
            cursor = await db.execute(
                "SELECT 1 FROM telegram_provider_consents AS external "
                "JOIN telegram_consents AS local ON local.id = external.local_consent_id "
                "WHERE external.telegram_user_id = ? AND external.chat_id = ? "
                "AND external.chat_type = ? AND external.provider_id = ? "
                "AND external.policy_version = ? AND external.notice_version = ? "
                "AND external.status = 'active' AND external.revoked_at IS NULL "
                "AND local.status = 'active' AND local.revoked_at IS NULL "
                "AND local.policy_version = ? AND local.notice_version = ? LIMIT 1",
                (
                    telegram_user_id,
                    chat_id,
                    chat_type,
                    provider_id,
                    policy_version,
                    notice_version,
                    local_policy_version,
                    local_notice_version,
                ),
            )
            return await cursor.fetchone() is not None

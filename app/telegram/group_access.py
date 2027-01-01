from __future__ import annotations

import re
from dataclasses import dataclass

from app.database.connection import Database, utc_now

TELEGRAM_GROUP_POLICY_VERSION = "1"
# A mode change is a material change to what group content leaves the device.
# Separate versions force renewed admin approval and participant opt-in when switching.
TELEGRAM_GROUP_NOTICE_VERSION = "1"
TELEGRAM_GROUP_LOCAL_NOTICE_VERSION = "2-local-mock"
TELEGRAM_GROUP_GEMINI_NOTICE_VERSION = "2-google-gemini-paid"


def _positive_id(value: object, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive Telegram ID")
    return value


def _group_scope(group_id: int, chat_type: str) -> None:
    if isinstance(group_id, bool) or not isinstance(group_id, int) or group_id >= 0:
        raise ValueError("group_id must be a negative Telegram chat ID")
    if chat_type not in {"group", "supergroup"}:
        raise ValueError("chat_type must be group or supergroup")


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
class TelegramGroupAuthorization:
    owner_id: int
    group_id: int
    chat_type: str
    approved_by_user_id: int
    notice_version: str


class TelegramGroupRepository:
    """Persist owner-approved groups and one compact opt-in per group participant.

    A participant's single affirmative action covers storage and the configured external
    inference provider for only that owner/group/user scope. Non-opted-in participants are
    never added to the conversation transcript. No group roster is collected.
    """

    def __init__(self, database: Database) -> None:
        self.database = database

    async def authorize_group(
        self,
        *,
        owner_id: int,
        group_id: int,
        chat_type: str,
        approved_by_user_id: int,
        notice_version: str = TELEGRAM_GROUP_NOTICE_VERSION,
    ) -> None:
        _positive_id(owner_id, name="owner_id")
        _positive_id(approved_by_user_id, name="approved_by_user_id")
        _group_scope(group_id, chat_type)
        notice_version = _version(notice_version, name="notice_version")
        now = utc_now()
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            await db.execute(
                "INSERT INTO telegram_group_authorizations(owner_id, group_id, chat_type, "
                "approved_by_user_id, notice_version, approved_at, revoked_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, NULL, 'active') "
                "ON CONFLICT(owner_id, group_id) DO UPDATE SET "
                "chat_type = excluded.chat_type,"
                "approved_by_user_id = excluded.approved_by_user_id, "
                "notice_version = excluded.notice_version, "
                "approved_at = excluded.approved_at, revoked_at = NULL, status = 'active'",
                (owner_id, group_id, chat_type, approved_by_user_id, notice_version, now),
            )
            # Re-approval after a change in disclosure requires every participant to opt in again.
            await db.execute(
                "UPDATE telegram_group_participants SET status = 'revoked', revoked_at = ? "
                "WHERE owner_id = ? AND group_id = ? AND status = 'active' "
                "AND notice_version <> ?",
                (now, owner_id, group_id, notice_version),
            )
            await db.commit()

    async def is_group_authorized(
        self,
        *,
        owner_id: int,
        group_id: int,
        chat_type: str,
        notice_version: str = TELEGRAM_GROUP_NOTICE_VERSION,
    ) -> bool:
        _positive_id(owner_id, name="owner_id")
        _group_scope(group_id, chat_type)
        notice_version = _version(notice_version, name="notice_version")
        async with self.database.connection() as db:
            cursor = await db.execute(
                "SELECT 1 FROM telegram_group_authorizations WHERE owner_id = ? AND group_id = ? "
                "AND chat_type = ? AND notice_version = ? AND status = 'active' "
                "AND revoked_at IS NULL LIMIT 1",
                (owner_id, group_id, chat_type, notice_version),
            )
            return await cursor.fetchone() is not None

    async def revoke_group(self, *, owner_id: int, group_id: int) -> bool:
        _positive_id(owner_id, name="owner_id")
        if isinstance(group_id, bool) or not isinstance(group_id, int) or group_id >= 0:
            raise ValueError("group_id must be a negative Telegram chat ID")
        now = utc_now()
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "UPDATE telegram_group_authorizations SET status = 'revoked', revoked_at = ? "
                "WHERE owner_id = ? AND group_id = ? AND status = 'active'",
                (now, owner_id, group_id),
            )
            await db.execute(
                "UPDATE telegram_group_participants SET status = 'revoked', revoked_at = ? "
                "WHERE owner_id = ? AND group_id = ? AND status = 'active'",
                (now, owner_id, group_id),
            )
            await db.commit()
            return cursor.rowcount > 0

    async def enable_participant(
        self,
        *,
        actor_user_id: int,
        owner_id: int,
        group_id: int,
        telegram_user_id: int,
        chat_type: str,
        provider_id: str,
        affirmative: bool,
        source_message_id: int | None = None,
        policy_version: str = TELEGRAM_GROUP_POLICY_VERSION,
        notice_version: str = TELEGRAM_GROUP_NOTICE_VERSION,
    ) -> None:
        _positive_id(owner_id, name="owner_id")
        _positive_id(actor_user_id, name="actor_user_id")
        _positive_id(telegram_user_id, name="telegram_user_id")
        if actor_user_id != telegram_user_id:
            raise PermissionError("Only the participant whose messages are covered may opt in")
        _group_scope(group_id, chat_type)
        if affirmative is not True:
            raise ValueError("Group opt-in requires an explicit affirmative action")
        if source_message_id is not None:
            _positive_id(source_message_id, name="source_message_id")
        provider_id = _provider_id(provider_id)
        policy_version = _version(policy_version, name="policy_version")
        notice_version = _version(notice_version, name="notice_version")
        now = utc_now()
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT 1 FROM telegram_group_authorizations WHERE owner_id = ? AND group_id = ? "
                "AND chat_type = ? AND notice_version = ? AND status = 'active' "
                "AND revoked_at IS NULL LIMIT 1",
                (owner_id, group_id, chat_type, notice_version),
            )
            if await cursor.fetchone() is None:
                raise PermissionError("This group has not been approved by its administrators")
            cursor = await db.execute(
                "SELECT cleanup_pending FROM telegram_group_participants "
                "WHERE owner_id = ? AND group_id = ? AND telegram_user_id = ? LIMIT 1",
                (owner_id, group_id, telegram_user_id),
            )
            previous_grant = await cursor.fetchone()
            if previous_grant is not None and bool(previous_grant["cleanup_pending"]):
                raise PermissionError(
                    "A previous group withdrawal still needs transcript cleanup;"
                    " send /yue-stop again"
                )
            await db.execute(
                "INSERT INTO telegram_group_participants(owner_id, group_id, telegram_user_id, "
                "chat_type, policy_version, notice_version, provider_id, granted_at, "
                "last_reconfirmed_at, revoked_at, source_message_id, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, 'active') "
                "ON CONFLICT(owner_id, group_id, telegram_user_id) DO UPDATE SET "
                "chat_type = excluded.chat_type, policy_version = excluded.policy_version, "
                "notice_version = excluded.notice_version, provider_id = excluded.provider_id, "
                "granted_at = CASE WHEN telegram_group_participants.status = 'active' "
                "AND telegram_group_participants.policy_version = excluded.policy_version "
                "AND telegram_group_participants.notice_version = excluded.notice_version "
                "AND telegram_group_participants.provider_id = excluded.provider_id "
                "THEN telegram_group_participants.granted_at ELSE excluded.granted_at END, "
                "last_reconfirmed_at = excluded.last_reconfirmed_at, revoked_at = NULL, "
                "source_message_id = excluded.source_message_id, status = 'active'",
                (
                    owner_id,
                    group_id,
                    telegram_user_id,
                    chat_type,
                    policy_version,
                    notice_version,
                    provider_id,
                    now,
                    now,
                    source_message_id,
                ),
            )
            await db.commit()

    async def participant_enabled(
        self,
        *,
        owner_id: int,
        group_id: int,
        telegram_user_id: int,
        chat_type: str,
        provider_id: str,
        policy_version: str = TELEGRAM_GROUP_POLICY_VERSION,
        notice_version: str = TELEGRAM_GROUP_NOTICE_VERSION,
    ) -> bool:
        _positive_id(owner_id, name="owner_id")
        _positive_id(telegram_user_id, name="telegram_user_id")
        _group_scope(group_id, chat_type)
        provider_id = _provider_id(provider_id)
        policy_version = _version(policy_version, name="policy_version")
        notice_version = _version(notice_version, name="notice_version")
        async with self.database.connection() as db:
            cursor = await db.execute(
                "SELECT 1 FROM telegram_group_authorizations AS auth "
                "JOIN telegram_group_participants AS participant "
                "ON participant.owner_id = auth.owner_id AND participant.group_id = auth.group_id "
                "WHERE auth.owner_id = ? AND auth.group_id = ? AND auth.chat_type = ? "
                "AND auth.notice_version = ? AND auth.status = 'active' "
                "AND auth.revoked_at IS NULL "
                "AND participant.telegram_user_id = ? AND participant.chat_type = ? "
                "AND participant.policy_version = ? AND participant.notice_version = ? "
                "AND participant.provider_id = ? AND participant.status = 'active' "
                "AND participant.revoked_at IS NULL LIMIT 1",
                (
                    owner_id,
                    group_id,
                    chat_type,
                    notice_version,
                    telegram_user_id,
                    chat_type,
                    policy_version,
                    notice_version,
                    provider_id,
                ),
            )
            return await cursor.fetchone() is not None

    async def revoke_participant(
        self, *, actor_user_id: int, owner_id: int, group_id: int, telegram_user_id: int
    ) -> bool:
        _positive_id(owner_id, name="owner_id")
        _positive_id(telegram_user_id, name="telegram_user_id")
        if isinstance(actor_user_id, bool) or actor_user_id != telegram_user_id:
            raise PermissionError("Only the participant whose messages are covered may opt out")
        if isinstance(group_id, bool) or not isinstance(group_id, int) or group_id >= 0:
            raise ValueError("group_id must be a negative Telegram chat ID")
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT status, cleanup_pending FROM telegram_group_participants "
                "WHERE owner_id = ? AND group_id = ? AND telegram_user_id = ? LIMIT 1",
                (owner_id, group_id, telegram_user_id),
            )
            row = await cursor.fetchone()
            if row is None:
                await db.commit()
                return False
            if row["status"] == "active":
                await db.execute(
                    "UPDATE telegram_group_participants SET status = 'revoked', revoked_at = ?, "
                    "cleanup_pending = 1 WHERE owner_id = ? AND group_id = ? "
                    "AND telegram_user_id = ? AND status = 'active'",
                    (utc_now(), owner_id, group_id, telegram_user_id),
                )
                await db.commit()
                return True
            retry_cleanup = bool(row["cleanup_pending"])
            await db.commit()
            return retry_cleanup

    async def complete_participant_withdrawal(
        self, *, owner_id: int, group_id: int, telegram_user_id: int
    ) -> None:
        _positive_id(owner_id, name="owner_id")
        _positive_id(telegram_user_id, name="telegram_user_id")
        if isinstance(group_id, bool) or not isinstance(group_id, int) or group_id >= 0:
            raise ValueError("group_id must be a negative Telegram chat ID")
        async with self.database.connection() as db:
            await db.execute(
                "UPDATE telegram_group_participants SET cleanup_pending = 0 "
                "WHERE owner_id = ? AND group_id = ? AND telegram_user_id = ? "
                "AND status = 'revoked'",
                (owner_id, group_id, telegram_user_id),
            )
            await db.commit()

    async def has_pending_cleanup(self, *, owner_id: int, group_id: int) -> bool:
        """Fail closed for the whole shared transcript until every withdrawal is cleaned."""
        _positive_id(owner_id, name="owner_id")
        if isinstance(group_id, bool) or not isinstance(group_id, int) or group_id >= 0:
            raise ValueError("group_id must be a negative Telegram chat ID")
        async with self.database.connection() as db:
            cursor = await db.execute(
                "SELECT 1 FROM telegram_group_participants WHERE owner_id = ? "
                "AND group_id = ? AND cleanup_pending = 1 LIMIT 1",
                (owner_id, group_id),
            )
            return await cursor.fetchone() is not None

    async def participant_count(
        self,
        *,
        owner_id: int,
        group_id: int,
        provider_id: str | None = None,
        notice_version: str | None = None,
    ) -> int:
        _positive_id(owner_id, name="owner_id")
        if isinstance(group_id, bool) or not isinstance(group_id, int) or group_id >= 0:
            raise ValueError("group_id must be a negative Telegram chat ID")
        query = (
            "SELECT COUNT(*) FROM telegram_group_participants WHERE owner_id = ? "
            "AND group_id = ? AND status = 'active'"
        )
        parameters: list[object] = [owner_id, group_id]
        if provider_id is not None:
            query += " AND provider_id = ?"
            parameters.append(_provider_id(provider_id))
        if notice_version is not None:
            query += " AND notice_version = ?"
            parameters.append(_version(notice_version, name="notice_version"))
        async with self.database.connection() as db:
            cursor = await db.execute(query, tuple(parameters))
            return int((await cursor.fetchone())[0])

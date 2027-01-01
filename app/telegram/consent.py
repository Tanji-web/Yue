from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from app.database.connection import Database, utc_now

# Any material change to the consent rules or user-facing notice must increment
# the corresponding version. Old grants will then fail the exact-version check.
TELEGRAM_CONSENT_POLICY_VERSION = "3"
TELEGRAM_CONSENT_NOTICE_VERSION = "3"
GROUP_MEMBERSHIP_MAX_AGE_SECONDS = 60

TelegramConsentChatType = Literal["private", "group", "supergroup"]


@dataclass(frozen=True)
class GroupConsentStatus:
    membership_verified: bool
    all_members_consented: bool
    member_count: int
    missing_user_ids: tuple[int, ...]

    @property
    def ready(self) -> bool:
        return self.membership_verified and self.all_members_consented


def _is_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_scope(*, telegram_user_id: int, chat_id: int, chat_type: str) -> None:
    if not _is_integer(telegram_user_id) or telegram_user_id <= 0:
        raise ValueError("Telegram user ID must be a positive integer")
    if not _is_integer(chat_id) or chat_id == 0:
        raise ValueError("Telegram chat ID must be a non-zero integer")
    if chat_type not in {"private", "group", "supergroup"}:
        raise ValueError("chat_type must be private, group or supergroup")
    if chat_type == "private" and (chat_id <= 0 or chat_id != telegram_user_id):
        raise ValueError("Private-chat ID must match the consenting Telegram user ID")
    if chat_type in {"group", "supergroup"} and chat_id >= 0:
        raise ValueError("Group and supergroup IDs must be negative Telegram IDs")


def _validate_version(value: str, *, name: str) -> str:
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 100:
        raise ValueError(f"{name} must contain 1 to 100 characters")
    return cleaned


class TelegramConsentRepository:
    """Persist local-storage consent metadata without Telegram message content.

    This grant authorizes local application processing/storage only. External AI
    disclosure and approval are recorded independently by TelegramProviderConsentRepository.
    Consent is self-granted by the authenticated Telegram user whose messages are covered.
    """

    def __init__(self, database: Database) -> None:
        self.database = database

    async def record_consent(
        self,
        *,
        actor_user_id: int,
        telegram_user_id: int,
        chat_id: int,
        chat_type: TelegramConsentChatType,
        policy_version: str = TELEGRAM_CONSENT_POLICY_VERSION,
        notice_version: str = TELEGRAM_CONSENT_NOTICE_VERSION,
        affirmative: bool,
        source_message_id: int | None = None,
    ) -> int:
        """Record an explicit self-consent after the matching notice was shown."""
        _validate_scope(
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            chat_type=chat_type,
        )
        if not _is_integer(actor_user_id) or actor_user_id != telegram_user_id:
            raise PermissionError("Only the Telegram user whose messages are covered may consent")
        if affirmative is not True:
            raise ValueError("Consent must be an explicit affirmative action")
        policy_version = _validate_version(policy_version, name="policy_version")
        notice_version = _validate_version(notice_version, name="notice_version")
        if source_message_id is not None and (
            not _is_integer(source_message_id) or source_message_id <= 0
        ):
            raise ValueError("source_message_id must be a positive integer")

        now = utc_now()
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT id, policy_version, notice_version FROM telegram_consents "
                "WHERE telegram_user_id = ? AND chat_id = ? AND chat_type = ? "
                "AND status = 'active'",
                (telegram_user_id, chat_id, chat_type),
            )
            active = await cursor.fetchone()
            if chat_type in {"group", "supergroup"}:
                cursor = await db.execute(
                    "SELECT 1 FROM telegram_chat_members WHERE chat_id = ? AND chat_type = ? "
                    "AND telegram_user_id = ? AND is_current = 1 LIMIT 1",
                    (chat_id, chat_type, telegram_user_id),
                )
                if await cursor.fetchone() is None:
                    raise PermissionError(
                        "Group consent can be recorded only for a current member of that group"
                    )
            if active is not None:
                consent_id = int(active["id"])
                same_version = (
                    active["policy_version"] == policy_version
                    and active["notice_version"] == notice_version
                )
                if same_version:
                    await db.execute(
                        "UPDATE telegram_consents SET last_reconfirmed_at = ?, "
                        "source_message_id = COALESCE(?, source_message_id) "
                        "WHERE id = ? AND status = 'active'",
                        (now, source_message_id, consent_id),
                    )
                    await db.commit()
                    return consent_id
                # A changed notice or policy requires a new affirmative grant.
                await db.execute(
                    "UPDATE telegram_consents SET status = 'superseded' "
                    "WHERE id = ? AND status = 'active'",
                    (consent_id,),
                )

            cursor = await db.execute(
                "INSERT INTO telegram_consents(telegram_user_id, chat_id, chat_type, "
                "policy_version, notice_version, granted_at, last_reconfirmed_at, "
                "source_message_id, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')",
                (
                    telegram_user_id,
                    chat_id,
                    chat_type,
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
        chat_type: TelegramConsentChatType,
    ) -> bool:
        """Revoke every active consent version for this user/chat scope."""
        _validate_scope(
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            chat_type=chat_type,
        )
        if not _is_integer(actor_user_id) or actor_user_id != telegram_user_id:
            raise PermissionError(
                "Only the Telegram user whose messages are covered may revoke consent"
            )
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "UPDATE telegram_consents SET status = 'revoked', revoked_at = ? "
                "WHERE telegram_user_id = ? AND chat_id = ? AND chat_type = ? "
                "AND status = 'active'",
                (utc_now(), telegram_user_id, chat_id, chat_type),
            )
            await db.commit()
            return cursor.rowcount > 0

    async def has_active_consent(
        self,
        *,
        telegram_user_id: int,
        chat_id: int,
        chat_type: TelegramConsentChatType,
        policy_version: str = TELEGRAM_CONSENT_POLICY_VERSION,
        notice_version: str = TELEGRAM_CONSENT_NOTICE_VERSION,
    ) -> bool:
        # A read-only lookup for a different positive private-chat ID is a
        # normal non-match, not a malformed request. Keep strict validation for
        # writes/revocations so consent can only be recorded or revoked in the
        # user's own private chat.
        if (
            chat_type == "private"
            and _is_integer(telegram_user_id)
            and telegram_user_id > 0
            and _is_integer(chat_id)
            and chat_id > 0
            and chat_id != telegram_user_id
        ):
            return False

        _validate_scope(
            telegram_user_id=telegram_user_id,
            chat_id=chat_id,
            chat_type=chat_type,
        )
        policy_version = _validate_version(policy_version, name="policy_version")
        notice_version = _validate_version(notice_version, name="notice_version")
        async with self.database.connection() as db:
            if chat_type in {"group", "supergroup"}:
                cursor = await db.execute(
                    "SELECT 1 FROM telegram_chat_members WHERE chat_id = ? AND chat_type = ? "
                    "AND telegram_user_id = ? AND is_current = 1 LIMIT 1",
                    (chat_id, chat_type, telegram_user_id),
                )
                if await cursor.fetchone() is None:
                    return False
            cursor = await db.execute(
                "SELECT 1 FROM telegram_consents WHERE telegram_user_id = ? AND chat_id = ? "
                "AND chat_type = ? AND policy_version = ? AND notice_version = ? "
                "AND status = 'active' AND revoked_at IS NULL LIMIT 1",
                (
                    telegram_user_id,
                    chat_id,
                    chat_type,
                    policy_version,
                    notice_version,
                ),
            )
            return await cursor.fetchone() is not None

    async def sync_group_members(
        self,
        *,
        chat_id: int,
        chat_type: Literal["group", "supergroup"],
        member_user_ids: Iterable[int],
    ) -> bool:
        """Replace the latest known group roster; return whether it changed.

        The caller must supply a complete, freshly obtained roster and exclude
        Yue's own account ID. A partial list must never be passed as a snapshot.
        """
        if not _is_integer(chat_id) or chat_id >= 0:
            raise ValueError("Group and supergroup IDs must be negative Telegram IDs")
        if chat_type not in {"group", "supergroup"}:
            raise ValueError("chat_type must be group or supergroup")
        members = set(member_user_ids)
        if any(not _is_integer(user_id) or user_id <= 0 for user_id in members):
            raise ValueError("Every group member ID must be a positive integer")

        now = utc_now()
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT telegram_user_id FROM telegram_chat_members "
                "WHERE chat_id = ? AND chat_type = ? AND is_current = 1",
                (chat_id, chat_type),
            )
            previous = {int(row["telegram_user_id"]) for row in await cursor.fetchall()}
            changed = previous != members
            await db.execute(
                "UPDATE telegram_chat_members SET is_current = 0, last_seen_at = ? "
                "WHERE chat_id = ? AND chat_type = ? AND is_current = 1",
                (now, chat_id, chat_type),
            )
            for user_id in sorted(members):
                await db.execute(
                    "INSERT INTO telegram_chat_members(chat_id, chat_type, telegram_user_id, "
                    "is_current, first_seen_at, last_seen_at) VALUES (?, ?, ?, 1, ?, ?) "
                    "ON CONFLICT(chat_id, chat_type, telegram_user_id) DO UPDATE SET "
                    "is_current = 1, last_seen_at = excluded.last_seen_at",
                    (chat_id, chat_type, user_id, now, now),
                )
            await db.commit()
            return changed

    async def group_status(
        self,
        *,
        chat_id: int,
        chat_type: Literal["group", "supergroup"],
        policy_version: str = TELEGRAM_CONSENT_POLICY_VERSION,
        notice_version: str = TELEGRAM_CONSENT_NOTICE_VERSION,
    ) -> GroupConsentStatus:
        if not _is_integer(chat_id) or chat_id >= 0:
            raise ValueError("Group and supergroup IDs must be negative Telegram IDs")
        if chat_type not in {"group", "supergroup"}:
            raise ValueError("chat_type must be group or supergroup")
        policy_version = _validate_version(policy_version, name="policy_version")
        notice_version = _validate_version(notice_version, name="notice_version")

        async with self.database.connection() as db:
            cursor = await db.execute(
                "SELECT telegram_user_id, last_seen_at FROM telegram_chat_members "
                "WHERE chat_id = ? AND chat_type = ? AND is_current = 1 "
                "ORDER BY telegram_user_id",
                (chat_id, chat_type),
            )
            member_rows = await cursor.fetchall()
            current_members = [int(row["telegram_user_id"]) for row in member_rows]
            if not current_members:
                return GroupConsentStatus(
                    membership_verified=False,
                    all_members_consented=False,
                    member_count=0,
                    missing_user_ids=(),
                )
            try:
                parsed_sync_times = [
                    datetime.fromisoformat(row["last_seen_at"]) for row in member_rows
                ]
                if any(sync_time.tzinfo is None for sync_time in parsed_sync_times):
                    raise ValueError("Group membership timestamp must include a timezone")
                latest_full_sync = min(sync_time.astimezone(UTC) for sync_time in parsed_sync_times)
            except (TypeError, ValueError):
                latest_full_sync = datetime.min.replace(tzinfo=UTC)
            now = datetime.now(UTC)
            membership_fresh = now - latest_full_sync <= timedelta(
                seconds=GROUP_MEMBERSHIP_MAX_AGE_SECONDS
            ) and latest_full_sync <= now + timedelta(seconds=5)
            if not membership_fresh:
                return GroupConsentStatus(
                    membership_verified=False,
                    all_members_consented=False,
                    member_count=len(current_members),
                    missing_user_ids=(),
                )

            cursor = await db.execute(
                "SELECT telegram_user_id FROM telegram_consents WHERE chat_id = ? "
                "AND chat_type = ? AND policy_version = ? AND notice_version = ? "
                "AND status = 'active' AND revoked_at IS NULL",
                (chat_id, chat_type, policy_version, notice_version),
            )
            consented = {int(row["telegram_user_id"]) for row in await cursor.fetchall()}

        missing = tuple(user_id for user_id in current_members if user_id not in consented)
        return GroupConsentStatus(
            membership_verified=True,
            all_members_consented=not missing,
            member_count=len(current_members),
            missing_user_ids=missing,
        )

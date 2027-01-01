from __future__ import annotations

from dataclasses import dataclass

from app.config import parse_id_list
from app.database.connection import Database, utc_now

_MAX_SQLITE_INTEGER = (1 << 63) - 1


@dataclass(frozen=True)
class TelegramAccessSnapshot:
    """Active owner-scoped guest and group allowlists loaded from SQLite."""

    guest_user_ids: set[int]
    group_ids: set[int]


class TelegramAccessRepository:
    """Persistent owner-managed allowlists, independent from participant consent.

    The legacy environment allowlists are imported exactly once per paired owner. After
    that marker is committed, SQLite is the source of truth and changing .env cannot
    silently re-enable a user or group that the owner removed through Telegram.
    """

    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def _validate_owner(owner_id: int) -> None:
        if (
            isinstance(owner_id, bool)
            or not isinstance(owner_id, int)
            or owner_id <= 0
            or owner_id > _MAX_SQLITE_INTEGER
        ):
            raise ValueError("owner_id must be a positive 64-bit Telegram user ID")

    @staticmethod
    def _validate_target(access_type: str, target_id: int, owner_id: int) -> None:
        if (
            isinstance(target_id, bool)
            or not isinstance(target_id, int)
            or target_id == 0
            or abs(target_id) > _MAX_SQLITE_INTEGER
        ):
            raise ValueError("Telegram target ID must be a non-zero 64-bit integer")
        if access_type == "guest_dm":
            if target_id <= 0:
                raise ValueError("Guest DM user IDs must be positive")
            if target_id == owner_id:
                raise ValueError("The paired owner cannot be added as a guest DM")
        elif access_type == "group":
            if target_id >= 0:
                raise ValueError("Group and supergroup IDs must be negative")
        else:
            raise ValueError("access_type must be 'guest_dm' or 'group'")

    async def import_environment_once(
        self,
        *,
        owner_id: int,
        allowed_dm_user_ids: str,
        allowed_group_ids: str,
    ) -> TelegramAccessSnapshot:
        """Import existing .env lists once and return the current active access lists."""
        self._validate_owner(owner_id)
        now = utc_now()
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT 1 FROM telegram_access_registry_state WHERE owner_id = ? LIMIT 1",
                (owner_id,),
            )
            already_imported = await cursor.fetchone() is not None
            if not already_imported:
                guest_ids = parse_id_list(allowed_dm_user_ids)
                guest_ids.discard(owner_id)
                group_ids = parse_id_list(allowed_group_ids, allow_negative=True)
                for user_id in guest_ids:
                    self._validate_target("guest_dm", user_id, owner_id)
                for group_id in group_ids:
                    self._validate_target("group", group_id, owner_id)
                await db.executemany(
                    "INSERT OR IGNORE INTO telegram_access_registry "
                    "(owner_id, access_type, target_id, origin, status, created_at, updated_at, "
                    "revoked_at) VALUES (?, 'guest_dm', ?, 'environment', 'active', ?, ?, NULL)",
                    [(owner_id, user_id, now, now) for user_id in sorted(guest_ids)],
                )
                await db.executemany(
                    "INSERT OR IGNORE INTO telegram_access_registry "
                    "(owner_id, access_type, target_id, origin, status, created_at, updated_at, "
                    "revoked_at) VALUES (?, 'group', ?, 'environment', 'active', ?, ?, NULL)",
                    [(owner_id, group_id, now, now) for group_id in sorted(group_ids)],
                )
                await db.execute(
                    "INSERT INTO telegram_access_registry_state(owner_id, environment_imported_at) "
                    "VALUES (?, ?)",
                    (owner_id, now),
                )
            cursor = await db.execute(
                "SELECT access_type, target_id FROM telegram_access_registry "
                "WHERE owner_id = ? AND status = 'active' ORDER BY access_type, target_id",
                (owner_id,),
            )
            rows = await cursor.fetchall()
            await db.commit()

        return TelegramAccessSnapshot(
            guest_user_ids={
                int(row["target_id"]) for row in rows if row["access_type"] == "guest_dm"
            },
            group_ids={int(row["target_id"]) for row in rows if row["access_type"] == "group"},
        )

    async def list_ids(self, *, owner_id: int, access_type: str) -> tuple[int, ...]:
        self._validate_owner(owner_id)
        if access_type not in {"guest_dm", "group"}:
            raise ValueError("access_type must be 'guest_dm' or 'group'")
        async with self.database.connection() as db:
            cursor = await db.execute(
                "SELECT target_id FROM telegram_access_registry WHERE owner_id = ? "
                "AND access_type = ? AND status = 'active' ORDER BY target_id",
                (owner_id, access_type),
            )
            return tuple(int(row["target_id"]) for row in await cursor.fetchall())

    async def add(self, *, owner_id: int, access_type: str, target_id: int) -> bool:
        """Add/reactivate an ID without restoring any prior consent or group approval."""
        self._validate_owner(owner_id)
        self._validate_target(access_type, target_id, owner_id)
        now = utc_now()
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "SELECT 1 FROM telegram_access_registry WHERE owner_id = ? AND access_type = ? "
                "AND target_id = ? AND status = 'active' LIMIT 1",
                (owner_id, access_type, target_id),
            )
            was_active = await cursor.fetchone() is not None
            if not was_active:
                await db.execute(
                    "INSERT INTO telegram_access_registry "
                    "(owner_id, access_type, target_id, origin, status, created_at, updated_at, "
                    "revoked_at) VALUES (?, ?, ?, 'owner_command', 'active', ?, ?, NULL) "
                    "ON CONFLICT(owner_id, access_type, target_id) DO UPDATE SET "
                    "origin = 'owner_command', status = 'active', "
                    "updated_at = excluded.updated_at, "
                    "revoked_at = NULL",
                    (owner_id, access_type, target_id, now, now),
                )
                # Re-adding an ID must never revive a consent or administrator approval
                # left over from an earlier allowlist period. The runtime erases its old
                # conversation scope before adding the ID to the live handler set.
                if access_type == "guest_dm":
                    await db.execute(
                        "UPDATE telegram_consents SET status = 'revoked', revoked_at = ? "
                        "WHERE telegram_user_id = ? AND chat_id = ? "
                        "AND chat_type = 'private' AND status = 'active'",
                        (now, target_id, target_id),
                    )
                    await db.execute(
                        "UPDATE telegram_provider_consents SET status = 'revoked', "
                        "revoked_at = ? WHERE telegram_user_id = ? AND chat_id = ? "
                        "AND chat_type = 'private' AND status = 'active'",
                        (now, target_id, target_id),
                    )
                else:
                    await db.execute(
                        "UPDATE telegram_group_authorizations SET status = 'revoked', "
                        "revoked_at = ? WHERE owner_id = ? AND group_id = ? "
                        "AND status = 'active'",
                        (now, owner_id, target_id),
                    )
                    await db.execute(
                        "UPDATE telegram_group_participants SET status = 'revoked', "
                        "revoked_at = COALESCE(revoked_at, ?) "
                        "WHERE owner_id = ? AND group_id = ? AND status = 'active'",
                        (now, owner_id, target_id),
                    )
                    await db.execute(
                        "UPDATE telegram_consents SET status = 'revoked', revoked_at = ? "
                        "WHERE chat_id = ? AND chat_type IN ('group', 'supergroup') "
                        "AND status = 'active'",
                        (now, target_id),
                    )
            await db.commit()
        return not was_active

    async def remove(self, *, owner_id: int, access_type: str, target_id: int) -> bool:
        """Revoke an ID and its associated consent/authorization records atomically.

        The caller must authenticate the paired owner before invoking this method. The
        subsequent scope-erasure operation removes encrypted transcript and derived memory.
        """
        self._validate_owner(owner_id)
        self._validate_target(access_type, target_id, owner_id)
        now = utc_now()
        async with self.database.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(
                "UPDATE telegram_access_registry SET status = 'revoked', updated_at = ?, "
                "revoked_at = ? WHERE owner_id = ? AND access_type = ? AND target_id = ? "
                "AND status = 'active'",
                (now, now, owner_id, access_type, target_id),
            )
            was_active = cursor.rowcount > 0

            if access_type == "guest_dm":
                await db.execute(
                    "UPDATE telegram_consents SET status = 'revoked', revoked_at = ? "
                    "WHERE telegram_user_id = ? AND chat_id = ? AND chat_type = 'private' "
                    "AND status = 'active'",
                    (now, target_id, target_id),
                )
                await db.execute(
                    "UPDATE telegram_provider_consents SET status = 'revoked', revoked_at = ? "
                    "WHERE telegram_user_id = ? AND chat_id = ? AND chat_type = 'private' "
                    "AND status = 'active'",
                    (now, target_id, target_id),
                )
            else:
                await db.execute(
                    "UPDATE telegram_group_authorizations SET status = 'revoked', revoked_at = ? "
                    "WHERE owner_id = ? AND group_id = ? AND status = 'active'",
                    (now, owner_id, target_id),
                )
                await db.execute(
                    "UPDATE telegram_group_participants SET status = 'revoked', "
                    "revoked_at = COALESCE(revoked_at, ?), cleanup_pending = 0 "
                    "WHERE owner_id = ? AND group_id = ?",
                    (now, owner_id, target_id),
                )
                await db.execute(
                    "UPDATE telegram_consents SET status = 'revoked', revoked_at = ? "
                    "WHERE chat_id = ? AND chat_type IN ('group', 'supergroup') "
                    "AND status = 'active'",
                    (now, target_id),
                )
            await db.commit()
        return was_active

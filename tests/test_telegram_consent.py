import sqlite3
from pathlib import Path

import pytest

from app.database.connection import Database
from app.telegram.consent import TelegramConsentRepository
from tests.helpers import FakeVault


@pytest.fixture
async def consent_repository(tmp_path: Path) -> TelegramConsentRepository:
    database = Database(tmp_path / "consent.sqlite3", FakeVault())
    await database.initialize()
    return TelegramConsentRepository(database)


async def test_consent_is_self_granted_and_requires_affirmative_action(
    consent_repository: TelegramConsentRepository,
) -> None:
    with pytest.raises(PermissionError):
        await consent_repository.record_consent(
            actor_user_id=100,
            telegram_user_id=200,
            chat_id=200,
            chat_type="private",
            affirmative=True,
        )

    with pytest.raises(ValueError):
        await consent_repository.record_consent(
            actor_user_id=200,
            telegram_user_id=200,
            chat_id=200,
            chat_type="private",
            affirmative=False,
        )


async def test_consent_is_scoped_to_user_chat_and_notice_version(
    consent_repository: TelegramConsentRepository,
) -> None:
    await consent_repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
        source_message_id=55,
    )

    assert await consent_repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )
    assert not await consent_repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        notice_version="another-notice-version",
    )
    assert not await consent_repository.has_active_consent(
        telegram_user_id=200,
        chat_id=201,
        chat_type="private",
    )
    assert not await consent_repository.has_active_consent(
        telegram_user_id=201,
        chat_id=200,
        chat_type="private",
    )


async def test_group_consent_requires_current_membership(
    consent_repository: TelegramConsentRepository,
) -> None:
    with pytest.raises(PermissionError):
        await consent_repository.record_consent(
            actor_user_id=200,
            telegram_user_id=200,
            chat_id=-300,
            chat_type="supergroup",
            affirmative=True,
        )


async def test_reconfirming_same_notice_updates_existing_active_record(
    consent_repository: TelegramConsentRepository,
) -> None:
    first_id = await consent_repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
        source_message_id=10,
    )
    second_id = await consent_repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
        source_message_id=11,
    )
    assert first_id == second_id
    async with consent_repository.database.connection() as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM telegram_consents WHERE telegram_user_id = 200 "
            "AND chat_id = 200 AND chat_type = 'private' AND status = 'active'"
        )
        row = await cursor.fetchone()
    assert int(row[0]) == 1


async def test_new_notice_version_supersedes_old_consent(
    consent_repository: TelegramConsentRepository,
) -> None:
    old_id = await consent_repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        notice_version="1",
        affirmative=True,
    )
    new_id = await consent_repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        notice_version="2",
        affirmative=True,
    )

    assert new_id != old_id
    assert not await consent_repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        notice_version="1",
    )
    assert await consent_repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        notice_version="2",
    )


async def test_consent_revocation_blocks_scope_and_can_be_regranted(
    consent_repository: TelegramConsentRepository,
) -> None:
    first_id = await consent_repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
    )
    assert await consent_repository.revoke_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )
    assert not await consent_repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )
    assert not await consent_repository.revoke_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )

    second_id = await consent_repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
    )
    assert second_id != first_id
    assert await consent_repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )


async def test_another_user_cannot_revoke_someone_elses_consent(
    consent_repository: TelegramConsentRepository,
) -> None:
    await consent_repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
    )
    with pytest.raises(PermissionError):
        await consent_repository.revoke_consent(
            actor_user_id=100,
            telegram_user_id=200,
            chat_id=200,
            chat_type="private",
        )
    assert await consent_repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )


async def test_group_is_not_ready_without_member_snapshot_or_full_consent(
    consent_repository: TelegramConsentRepository,
) -> None:
    empty = await consent_repository.group_status(chat_id=-300, chat_type="supergroup")
    assert not empty.membership_verified
    assert not empty.ready

    await consent_repository.sync_group_members(
        chat_id=-300,
        chat_type="supergroup",
        member_user_ids=[200, 201],
    )
    pending = await consent_repository.group_status(chat_id=-300, chat_type="supergroup")
    assert pending.membership_verified
    assert not pending.all_members_consented
    assert pending.member_count == 2
    assert pending.missing_user_ids == (200, 201)


async def test_new_group_member_pauses_until_their_consent_is_recorded(
    consent_repository: TelegramConsentRepository,
) -> None:
    await consent_repository.sync_group_members(
        chat_id=-300,
        chat_type="supergroup",
        member_user_ids=[200, 201],
    )
    for user_id in (200, 201):
        await consent_repository.record_consent(
            actor_user_id=user_id,
            telegram_user_id=user_id,
            chat_id=-300,
            chat_type="supergroup",
            affirmative=True,
        )
    ready = await consent_repository.group_status(chat_id=-300, chat_type="supergroup")
    assert ready.ready

    changed = await consent_repository.sync_group_members(
        chat_id=-300,
        chat_type="supergroup",
        member_user_ids=[200, 201, 202],
    )
    assert changed
    paused = await consent_repository.group_status(chat_id=-300, chat_type="supergroup")
    assert not paused.ready
    assert paused.missing_user_ids == (202,)

    await consent_repository.record_consent(
        actor_user_id=202,
        telegram_user_id=202,
        chat_id=-300,
        chat_type="supergroup",
        affirmative=True,
    )
    restored = await consent_repository.group_status(chat_id=-300, chat_type="supergroup")
    assert restored.ready

    removed_member = await consent_repository.sync_group_members(
        chat_id=-300,
        chat_type="supergroup",
        member_user_ids=[200, 202],
    )
    assert removed_member
    assert not await consent_repository.has_active_consent(
        telegram_user_id=201,
        chat_id=-300,
        chat_type="supergroup",
    )
    assert (await consent_repository.group_status(chat_id=-300, chat_type="supergroup")).ready


async def test_group_member_snapshot_rejects_invalid_ids(
    consent_repository: TelegramConsentRepository,
) -> None:
    with pytest.raises(ValueError):
        await consent_repository.sync_group_members(
            chat_id=-300,
            chat_type="group",
            member_user_ids=[200, 0],
        )


async def test_v1_database_is_migrated_additively_without_losing_messages(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy-v1.sqlite3"
    vault = FakeVault()
    original_message = "Existing private Yue conversation must survive migration."
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            CREATE TABLE app_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                active_session_id INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_key TEXT NOT NULL,
                session_id INTEGER NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                content_enc TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                content_enc TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 1.0,
                sensitivity TEXT NOT NULL DEFAULT 'normal',
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO schema_migrations(version, applied_at)
            VALUES (1, '2026-11-21T00:00:00+00:00');
            INSERT INTO app_state(id, active_session_id, created_at, updated_at)
            VALUES (1, 1, '2026-11-21T00:00:00+00:00', '2026-11-21T00:00:00+00:00');
            """
        )
        connection.execute(
            "INSERT INTO messages(conversation_key, session_id, role, content_enc, created_at) "
            "VALUES (?, 1, 'user', ?, '2026-11-21T00:00:00+00:00')",
            ("owner:local", vault.encrypt(original_message)),
        )
        connection.commit()
    finally:
        connection.close()

    database = Database(path, vault)
    await database.initialize()

    assert await database.message_count() == 1
    assert await database.recent_messages(conversation_key="owner:local") == [
        {"role": "user", "content": original_message}
    ]
    async with database.connection() as db:
        cursor = await db.execute("SELECT version FROM schema_migrations ORDER BY version")
        versions = [int(row["version"]) for row in await cursor.fetchall()]
        cursor = await db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'telegram_consents'"
        )
        consent_table_exists = await cursor.fetchone() is not None
        cursor = await db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'memory_sources'"
        )
        memory_sources_table_exists = await cursor.fetchone() is not None
    assert versions == [1, 5, 6]
    assert consent_table_exists
    assert memory_sources_table_exists
    async with database.connection() as db:
        for table_name in (
            "telegram_provider_consents",
            "telegram_group_authorizations",
            "telegram_group_participants",
            "telegram_message_origins",
        ):
            cursor = await db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
                (table_name,),
            )
            assert await cursor.fetchone() is not None


async def test_stale_group_membership_snapshot_blocks_processing(
    consent_repository: TelegramConsentRepository,
) -> None:
    await consent_repository.sync_group_members(
        chat_id=-300,
        chat_type="supergroup",
        member_user_ids=[200],
    )
    status = await consent_repository.group_status(chat_id=-300, chat_type="supergroup")
    assert status.membership_verified

    async with consent_repository.database.connection() as db:
        await db.execute(
            "UPDATE telegram_chat_members SET last_seen_at = ? WHERE chat_id = ?",
            ("2000-01-01T00:00:00+00:00", -300),
        )
        await db.commit()

    stale = await consent_repository.group_status(chat_id=-300, chat_type="supergroup")
    assert not stale.membership_verified
    assert not stale.ready

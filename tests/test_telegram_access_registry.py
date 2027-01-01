from __future__ import annotations

import pytest

from app.database.connection import Database
from app.telegram.access_admin import owner_command_argument, owner_command_name
from app.telegram.access_registry import TelegramAccessRepository
from app.telegram.group_access import TelegramGroupRepository
from tests.helpers import FakeVault


@pytest.fixture
async def access_registry(tmp_path):
    database = Database(tmp_path / "access-registry.sqlite3", FakeVault())
    await database.initialize()
    return database, TelegramAccessRepository(database)


async def test_environment_allowlists_are_imported_once_and_sqlite_becomes_source_of_truth(
    access_registry,
) -> None:
    database, registry = access_registry

    first = await registry.import_environment_once(
        owner_id=200,
        allowed_dm_user_ids="301, 302, 200",
        allowed_group_ids="-1009001,-1009002",
    )
    assert first.guest_user_ids == {301, 302}
    assert first.group_ids == {-1009001, -1009002}

    assert await registry.remove(owner_id=200, access_type="guest_dm", target_id=301)
    assert await registry.add(owner_id=200, access_type="guest_dm", target_id=303)
    assert await registry.remove(owner_id=200, access_type="group", target_id=-1009002)

    restarted = await registry.import_environment_once(
        owner_id=200,
        allowed_dm_user_ids="not-an-id",
        allowed_group_ids="not-an-id",
    )
    assert restarted.guest_user_ids == {302, 303}
    assert restarted.group_ids == {-1009001}

    async with database.connection() as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM telegram_access_registry_state WHERE owner_id = 200"
        )
        assert int((await cursor.fetchone())[0]) == 1


async def test_add_reactivate_does_not_restore_revoked_status_until_explicit_owner_add(
    access_registry,
) -> None:
    _, registry = access_registry

    assert await registry.add(owner_id=200, access_type="guest_dm", target_id=301)
    assert not await registry.add(owner_id=200, access_type="guest_dm", target_id=301)
    assert await registry.remove(owner_id=200, access_type="guest_dm", target_id=301)
    assert await registry.list_ids(owner_id=200, access_type="guest_dm") == ()
    assert await registry.add(owner_id=200, access_type="guest_dm", target_id=301)
    assert await registry.list_ids(owner_id=200, access_type="guest_dm") == (301,)


async def test_remove_revokes_guest_consent_and_group_approval_records(access_registry) -> None:
    database, registry = access_registry
    groups = TelegramGroupRepository(database)

    await registry.add(owner_id=200, access_type="guest_dm", target_id=301)
    await registry.add(owner_id=200, access_type="group", target_id=-1009001)
    await groups.authorize_group(
        owner_id=200,
        group_id=-1009001,
        chat_type="supergroup",
        approved_by_user_id=400,
    )

    async with database.connection() as db:
        await db.execute(
            "INSERT INTO telegram_consents(telegram_user_id, chat_id, chat_type, policy_version, "
            "notice_version, granted_at, last_reconfirmed_at, revoked_at, "
            "source_message_id, status) "
            "VALUES (301, 301, 'private', 'policy', 'notice', 'now', 'now', NULL, 1, 'active')"
        )
        local_consent = await db.execute(
            "SELECT id FROM telegram_consents WHERE telegram_user_id = 301"
        )
        consent_id = int((await local_consent.fetchone())[0])
        await db.execute(
            "INSERT INTO telegram_provider_consents(telegram_user_id, chat_id, chat_type, "
            "provider_id, local_consent_id, policy_version, notice_version, granted_at, "
            "last_reconfirmed_at, revoked_at, source_message_id, status) "
            "VALUES (301, 301, 'private', 'google_gemini', ?, 'policy', 'notice', 'now', "
            "'now', NULL, 2, 'active')",
            (consent_id,),
        )
        await db.commit()

    await registry.remove(owner_id=200, access_type="guest_dm", target_id=301)
    await registry.remove(owner_id=200, access_type="group", target_id=-1009001)

    async with database.connection() as db:
        cursor = await db.execute(
            "SELECT status FROM telegram_consents WHERE telegram_user_id = 301"
        )
        assert (await cursor.fetchone())[0] == "revoked"
        cursor = await db.execute(
            "SELECT status FROM telegram_provider_consents WHERE telegram_user_id = 301"
        )
        assert (await cursor.fetchone())[0] == "revoked"
        cursor = await db.execute(
            "SELECT status FROM telegram_group_authorizations "
            "WHERE owner_id = 200 AND group_id = -1009001"
        )
        assert (await cursor.fetchone())[0] == "revoked"


@pytest.mark.parametrize(
    ("access_type", "target_id"),
    [("guest_dm", -300), ("guest_dm", 200), ("group", 300), ("other", 300)],
)
async def test_registry_rejects_invalid_scope_ids(access_registry, access_type, target_id) -> None:
    _, registry = access_registry
    with pytest.raises(ValueError):
        await registry.add(owner_id=200, access_type=access_type, target_id=target_id)


async def test_new_owner_add_revokes_preexisting_guest_and_group_grants(access_registry) -> None:
    database, registry = access_registry
    groups = TelegramGroupRepository(database)

    await groups.authorize_group(
        owner_id=200,
        group_id=-1009100,
        chat_type="supergroup",
        approved_by_user_id=400,
    )
    await groups.enable_participant(
        actor_user_id=401,
        owner_id=200,
        group_id=-1009100,
        telegram_user_id=401,
        chat_type="supergroup",
        provider_id="google_gemini",
        affirmative=True,
        source_message_id=10,
    )

    async with database.connection() as db:
        await db.execute(
            "INSERT INTO telegram_consents(telegram_user_id, chat_id, chat_type, policy_version, "
            "notice_version, granted_at, last_reconfirmed_at, revoked_at, "
            "source_message_id, status) "
            "VALUES (301, 301, 'private', 'old-policy', 'old-notice', 'now', 'now', "
            "NULL, 1, 'active')"
        )
        local = await db.execute("SELECT id FROM telegram_consents WHERE telegram_user_id = 301")
        local_id = int((await local.fetchone())[0])
        await db.execute(
            "INSERT INTO telegram_provider_consents(telegram_user_id, chat_id, chat_type, "
            "provider_id, local_consent_id, policy_version, notice_version, granted_at, "
            "last_reconfirmed_at, revoked_at, source_message_id, status) "
            "VALUES (301, 301, 'private', 'google_gemini', ?, 'old-policy', 'old-notice', "
            "'now', 'now', NULL, 2, 'active')",
            (local_id,),
        )
        await db.commit()

    assert await registry.add(owner_id=200, access_type="guest_dm", target_id=301)
    assert await registry.add(owner_id=200, access_type="group", target_id=-1009100)

    async with database.connection() as db:
        checks = [
            ("SELECT status FROM telegram_consents WHERE telegram_user_id = 301",),
            ("SELECT status FROM telegram_provider_consents WHERE telegram_user_id = 301",),
            (
                "SELECT status FROM telegram_group_authorizations "
                "WHERE owner_id = 200 AND group_id = -1009100",
            ),
            (
                "SELECT status FROM telegram_group_participants "
                "WHERE owner_id = 200 AND group_id = -1009100 AND telegram_user_id = 401",
            ),
        ]
        for (query,) in checks:
            cursor = await db.execute(query)
            assert (await cursor.fetchone())[0] == "revoked"


@pytest.mark.parametrize(
    ("text", "username", "expected"),
    [
        ("/yue-access", "Yue_Regnant", "/yue-access"),
        ("/yue-add-dm@Yue_Regnant 123", "Yue_Regnant", "/yue-add-dm"),
        ("/yue-add-dm@OtherBot 123", "Yue_Regnant", ""),
        ("ordinary text", "Yue_Regnant", ""),
    ],
)
def test_owner_command_name_matches_only_the_exact_command_target(
    text: str, username: str, expected: str
) -> None:
    assert owner_command_name(text, bot_username=username) == expected


def test_owner_command_argument_requires_one_integer() -> None:
    assert owner_command_argument("/yue-add-dm 123", command="/yue-add-dm") == 123
    assert owner_command_argument("/yue-add-group -100123", command="/yue-add-group") == -100123
    with pytest.raises(ValueError):
        owner_command_argument("/yue-add-dm 123 extra", command="/yue-add-dm")
    with pytest.raises(ValueError):
        owner_command_argument("/yue-add-dm username", command="/yue-add-dm")


async def test_registry_rejects_ids_outside_sqlite_integer_range(access_registry) -> None:
    _, registry = access_registry
    with pytest.raises(ValueError):
        await registry.add(owner_id=200, access_type="guest_dm", target_id=1 << 80)

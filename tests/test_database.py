from pathlib import Path

import pytest

from app.database.connection import Database
from tests.helpers import FakeVault


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "test.sqlite3", FakeVault())
    await db.initialize()
    return db


async def test_messages_are_encrypted_and_round_trip(database: Database) -> None:
    secret = "This conversation contains private test content 8421."
    await database.save_message(conversation_key="owner:local", role="user", content=secret)
    db_files = [database.path, Path(str(database.path) + "-wal"), Path(str(database.path) + "-shm")]
    stored_bytes = b"".join(path.read_bytes() for path in db_files if path.exists())
    assert secret.encode() not in stored_bytes
    history = await database.recent_messages(conversation_key="owner:local")
    assert history == [{"role": "user", "content": secret}]


async def test_reset_changes_context_but_keeps_archive(database: Database) -> None:
    await database.save_message(conversation_key="owner:local", role="user", content="old turn")
    new_session = await database.reset_session()
    assert new_session == 2
    assert await database.recent_messages(conversation_key="owner:local") == []
    assert await database.message_count() == 1


async def test_memory_add_retrieve_and_forget(database: Database) -> None:
    memory_id = await database.add_memory(
        category="preference",
        content="Prefers practical examples and concise technical explanations.",
    )
    found = await database.retrieve_memories("technical explanation examples", limit=3)
    assert found and found[0]["id"] == memory_id
    assert await database.forget_memory(memory_id)
    assert await database.list_memories() == []
    async with database.connection() as db:
        cursor = await db.execute("SELECT COUNT(*) FROM memories WHERE id = ?", (memory_id,))
        assert int((await cursor.fetchone())[0]) == 0


async def test_sensitive_memory_requires_valid_sensitivity(database: Database) -> None:
    with pytest.raises(ValueError):
        await database.add_memory(category="note", content="x", sensitivity="public")


async def test_sensitive_memories_are_not_retrieved_for_cloud_context(database: Database) -> None:
    await database.add_memory(
        category="fact",
        content="Sensitive private medical detail",
        sensitivity="sensitive",
    )
    assert await database.retrieve_memories("medical private detail") == []
    assert len(await database.list_memories()) == 1


async def test_memory_can_be_corrected_without_changing_sensitivity(database: Database) -> None:
    memory_id = await database.add_memory(
        category="preference",
        content="Prefers short explanations.",
        sensitivity="sensitive",
    )

    updated = await database.update_memory(
        memory_id,
        category="note",
        content="Correction: prefers detailed explanations with examples.",
    )

    assert updated
    memory = (await database.list_memories())[0]
    assert memory["category"] == "note"
    assert memory["content"] == "Correction: prefers detailed explanations with examples."
    assert memory["sensitivity"] == "sensitive"


async def test_update_missing_memory_returns_false(database: Database) -> None:
    assert not await database.update_memory(
        999,
        category="note",
        content="This record does not exist.",
    )


async def test_clear_character_history_erases_messages_memories_and_old_telegram_approvals(
    database: Database,
) -> None:
    await database.save_message(
        conversation_key="owner:local", role="user", content="pre-reset message"
    )
    await database.save_message(
        conversation_key="owner:local", role="assistant", content="pre-reset reply"
    )
    memory_id = await database.add_memory(category="fact", content="pre-reset memory")
    async with database.connection() as db:
        await db.execute(
            "INSERT INTO memory_sources(memory_id, conversation_key, created_at) VALUES (?, ?, ?)",
            (memory_id, "owner:local", "2026-11-25T00:00:00+00:00"),
        )
        await db.execute(
            "INSERT INTO telegram_consents(telegram_user_id, chat_id, chat_type, "
            "policy_version, notice_version, granted_at, last_reconfirmed_at, "
            "revoked_at, source_message_id, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, 'active')",
            (12345, 67890, "private", "policy-v1", "notice-v1", "now", "now", 1),
        )
        local_consent_cursor = await db.execute(
            "INSERT INTO telegram_consents(telegram_user_id, chat_id, chat_type, "
            "policy_version, notice_version, granted_at, last_reconfirmed_at, "
            "revoked_at, source_message_id, status) "
            "VALUES (12345, 12345, 'private', '3', '3', 'now', 'now', NULL, 2, 'active')"
        )
        await db.execute(
            "INSERT INTO telegram_provider_consents(telegram_user_id, chat_id, chat_type, "
            "provider_id, local_consent_id, policy_version, notice_version, granted_at, "
            "last_reconfirmed_at, revoked_at, source_message_id, status) "
            "VALUES (12345, 12345, 'private', 'google_gemini', ?, '1', '1', "
            "'now', 'now', NULL, 2, 'active')",
            (local_consent_cursor.lastrowid,),
        )
        await db.execute(
            "INSERT INTO telegram_chat_members(chat_id, chat_type, telegram_user_id, "
            "is_current, first_seen_at, last_seen_at) VALUES (?, ?, ?, 1, ?, ?)",
            (67890, "group", 12345, "now", "now"),
        )
        await db.commit()

    (
        removed_messages,
        removed_memories,
        removed_consents,
        removed_members,
    ) = await database.clear_character_history()

    assert removed_messages == 2
    assert removed_memories == 1
    assert removed_consents == 2
    assert removed_members == 1
    assert await database.message_count() == 0
    assert await database.memory_count() == 0
    assert await database.list_memories() == []
    assert await database.recent_messages(conversation_key="owner:local") == []
    assert await database.active_session_id() == 2
    async with database.connection() as db:
        source_cursor = await db.execute("SELECT COUNT(*) FROM memory_sources")
        consent_cursor = await db.execute("SELECT COUNT(*) FROM telegram_consents")
        member_cursor = await db.execute("SELECT COUNT(*) FROM telegram_chat_members")
        provider_consent_cursor = await db.execute(
            "SELECT COUNT(*) FROM telegram_provider_consents"
        )
        assert (await source_cursor.fetchone())[0] == 0
        assert (await consent_cursor.fetchone())[0] == 0
        assert (await provider_consent_cursor.fetchone())[0] == 0
        assert (await member_cursor.fetchone())[0] == 0

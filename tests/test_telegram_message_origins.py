from __future__ import annotations

from pathlib import Path

import pytest

from app.database.connection import Database, TelegramMessageOrigin
from tests.helpers import FakeVault


async def test_telegram_message_origin_saves_owner_group_user_and_message_tuple(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "origins.sqlite3", FakeVault())
    await database.initialize()
    origin = TelegramMessageOrigin(
        owner_id=100,
        chat_id=-300,
        chat_type="supergroup",
        telegram_user_id=201,
        telegram_message_id=4001,
    )
    message_id = await database.save_telegram_message(
        conversation_key="group:telegram:-300",
        content="Synthetic group prompt for Yue.",
        origin=origin,
    )
    assert message_id is not None
    async with database.connection() as db:
        cursor = await db.execute(
            "SELECT owner_id, chat_id, chat_type, telegram_user_id, telegram_message_id "
            "FROM telegram_message_origins WHERE message_id = ?",
            (message_id,),
        )
        row = await cursor.fetchone()
    assert tuple(row) == (100, -300, "supergroup", 201, 4001)
    assert await database.recent_messages(conversation_key="group:telegram:-300") == [
        {"role": "user", "content": "Synthetic group prompt for Yue."}
    ]


async def test_telegram_message_origin_is_idempotent_per_owner_chat_and_message(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "origin-dedup.sqlite3", FakeVault())
    await database.initialize()
    origin = TelegramMessageOrigin(
        owner_id=100,
        chat_id=-300,
        chat_type="group",
        telegram_user_id=201,
        telegram_message_id=4001,
    )
    first = await database.save_telegram_message(
        conversation_key="group:telegram:-300",
        content="First delivery.",
        origin=origin,
    )
    duplicate = await database.save_telegram_message(
        conversation_key="group:telegram:-300",
        content="Duplicate update delivery.",
        origin=origin,
    )
    assert first is not None
    assert duplicate is None
    assert await database.message_count() == 1


async def test_same_telegram_message_id_is_unique_per_owner_and_chat(tmp_path: Path) -> None:
    database = Database(tmp_path / "origin-scopes.sqlite3", FakeVault())
    await database.initialize()
    first = await database.save_telegram_message(
        conversation_key="group:telegram:-300",
        content="Owner 100 message.",
        origin=TelegramMessageOrigin(100, -300, "group", 201, 55),
    )
    second = await database.save_telegram_message(
        conversation_key="group:telegram:-301",
        content="Different group message.",
        origin=TelegramMessageOrigin(100, -301, "group", 201, 55),
    )
    third = await database.save_telegram_message(
        conversation_key="group:telegram:-300",
        content="Different owner's instance.",
        origin=TelegramMessageOrigin(101, -300, "group", 201, 55),
    )
    assert all(item is not None for item in (first, second, third))


async def test_recent_messages_only_exposes_sender_id_when_requested(tmp_path: Path) -> None:
    database = Database(tmp_path / "origin-history.sqlite3", FakeVault())
    await database.initialize()
    await database.save_telegram_message(
        conversation_key="group:telegram:-300",
        content="Synthetic group message.",
        origin=TelegramMessageOrigin(100, -300, "supergroup", 201, 6001),
    )

    default_history = await database.recent_messages(conversation_key="group:telegram:-300")
    group_history = await database.recent_messages(
        conversation_key="group:telegram:-300",
        include_telegram_user_ids=True,
    )

    assert default_history == [{"role": "user", "content": "Synthetic group message."}]
    assert group_history == [
        {"role": "user", "content": "Synthetic group message.", "telegram_user_id": 201}
    ]


async def test_telegram_message_origin_rejects_mismatched_conversation_scope(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "origin-scope-mismatch.sqlite3", FakeVault())
    await database.initialize()
    with pytest.raises(ValueError, match="does not match its owner, chat and sender"):
        await database.save_telegram_message(
            conversation_key="group:telegram:-301",
            content="Should not enter a different group transcript.",
            origin=TelegramMessageOrigin(100, -300, "supergroup", 201, 4001),
        )

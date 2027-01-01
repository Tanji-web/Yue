from pathlib import Path

import pytest

from app.database.connection import Database
from app.telegram.consent import TelegramConsentRepository
from app.telegram.privacy import TelegramPrivacyService, validate_telegram_conversation_key
from tests.helpers import FakeVault


@pytest.fixture
async def privacy(tmp_path: Path):
    database = Database(tmp_path / "privacy.sqlite3", FakeVault())
    await database.initialize()
    consents = TelegramConsentRepository(database)
    service = TelegramPrivacyService(database=database, consents=consents, owner_user_id=100)
    return service, database, consents


async def test_guest_withdrawal_erases_only_guest_scope_and_derived_memories(privacy) -> None:
    service, database, consents = privacy
    await consents.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
    )
    await database.save_message(
        conversation_key="guest:telegram:200", role="user", content="Guest private message"
    )
    await database.save_message(
        conversation_key="guest:telegram:200", role="assistant", content="Guest reply"
    )
    await database.save_message(
        conversation_key="owner:local", role="user", content="Owner local chat survives"
    )
    derived_id = await service.record_derived_memory(
        category="note",
        content="A memory derived from the guest DM.",
        source_conversation_keys=["guest:telegram:200"],
    )
    unrelated_id = await database.add_memory(
        category="visual", content="Existing owner visual memory remains unlinked."
    )

    result = await service.withdraw_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )

    assert result.consent_revoked
    assert result.deletion.messages_deleted == 2
    assert result.deletion.memories_deleted == 1
    assert await database.recent_messages(conversation_key="guest:telegram:200") == []
    assert await database.recent_messages(conversation_key="owner:local") == [
        {"role": "user", "content": "Owner local chat survives"}
    ]
    remaining = await database.list_memories()
    assert [item["id"] for item in remaining] == [unrelated_id]
    assert derived_id != unrelated_id
    assert not await consents.has_active_consent(
        telegram_user_id=200, chat_id=200, chat_type="private"
    )


async def test_group_withdrawal_erases_whole_group_scope_and_pauses_it(privacy) -> None:
    service, database, consents = privacy
    await consents.sync_group_members(
        chat_id=-300, chat_type="supergroup", member_user_ids=[200, 201]
    )
    for user_id in (200, 201):
        await consents.record_consent(
            actor_user_id=user_id,
            telegram_user_id=user_id,
            chat_id=-300,
            chat_type="supergroup",
            affirmative=True,
        )
    await database.save_message(
        conversation_key="group:telegram:-300", role="user", content="Combined group context"
    )
    await database.save_message(
        conversation_key="group:telegram:-300", role="assistant", content="Group response"
    )
    await service.record_derived_memory(
        category="note",
        content="A summary derived from the group.",
        source_conversation_keys=["group:telegram:-300"],
    )

    result = await service.withdraw_consent(
        actor_user_id=201,
        telegram_user_id=201,
        chat_id=-300,
        chat_type="supergroup",
    )

    assert result.consent_revoked
    assert result.deletion.messages_deleted == 2
    assert result.deletion.memories_deleted == 1
    assert await database.recent_messages(conversation_key="group:telegram:-300") == []
    status = await consents.group_status(chat_id=-300, chat_type="supergroup")
    assert not status.ready
    assert status.missing_user_ids == (201,)


async def test_owner_telegram_withdrawal_does_not_erase_local_owner_data(privacy) -> None:
    service, database, consents = privacy
    await consents.record_consent(
        actor_user_id=100,
        telegram_user_id=100,
        chat_id=100,
        chat_type="private",
        affirmative=True,
    )
    await database.save_message(
        conversation_key="owner:telegram", role="user", content="Telegram-only owner data"
    )
    await database.save_message(
        conversation_key="owner:local", role="user", content="Local conversation to retain"
    )
    await service.record_derived_memory(
        category="note",
        content="Memory from owner Telegram conversation.",
        source_conversation_keys=["owner:telegram"],
    )
    await database.add_memory(category="visual", content="Existing local visual memory.")

    result = await service.withdraw_consent(
        actor_user_id=100,
        telegram_user_id=100,
        chat_id=100,
        chat_type="private",
    )

    assert result.deletion.messages_deleted == 1
    assert result.deletion.memories_deleted == 1
    assert await database.recent_messages(conversation_key="owner:telegram") == []
    assert await database.recent_messages(conversation_key="owner:local") == [
        {"role": "user", "content": "Local conversation to retain"}
    ]
    memories = await database.list_memories()
    assert len(memories) == 1
    assert memories[0]["content"] == "Existing local visual memory."


async def test_scope_deletion_is_idempotent_and_retries_after_prior_revocation(privacy) -> None:
    service, database, _ = privacy
    await database.save_message(
        conversation_key="guest:telegram:200", role="user", content="To erase"
    )

    first = await service.erase_telegram_scope("guest:telegram:200")
    second = await service.erase_telegram_scope("guest:telegram:200")

    assert first.messages_deleted == 1
    assert second.messages_deleted == 0
    assert second.memories_deleted == 0


async def test_derived_memory_requires_existing_telegram_source(privacy) -> None:
    service, _, _ = privacy
    with pytest.raises(ValueError, match="No stored source messages"):
        await service.record_derived_memory(
            category="note",
            content="No source yet.",
            source_conversation_keys=["guest:telegram:200"],
        )


async def test_erasure_rejects_local_or_noncanonical_keys(privacy) -> None:
    service, _, _ = privacy
    for key in ("owner:local", "guest:200", "group:-300", "guest:telegram:+200"):
        with pytest.raises(ValueError):
            await service.erase_telegram_scope(key)


def test_telegram_scope_key_validation() -> None:
    assert validate_telegram_conversation_key("owner:telegram") == "owner"
    assert validate_telegram_conversation_key("guest:telegram:200") == "guest"
    assert validate_telegram_conversation_key("group:telegram:-300") == "group"


async def test_memory_linked_to_multiple_scopes_is_erased_when_one_scope_withdraws(privacy) -> None:
    service, database, _ = privacy
    for key in ("guest:telegram:200", "group:telegram:-300"):
        await database.save_message(conversation_key=key, role="user", content=f"Source {key}")
    memory_id = await service.record_derived_memory(
        category="note",
        content="A cross-scope summary must not survive either source withdrawal.",
        source_conversation_keys=["guest:telegram:200", "group:telegram:-300"],
    )

    result = await service.erase_telegram_scope("guest:telegram:200")

    assert result.memories_deleted == 1
    assert all(item["id"] != memory_id for item in await database.list_memories())
    async with database.connection() as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM memory_sources WHERE memory_id = ?", (memory_id,)
        )
        assert int((await cursor.fetchone())[0]) == 0


async def test_withdrawal_retries_cleanup_after_consent_was_already_revoked(privacy) -> None:
    service, database, consents = privacy
    await consents.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
    )
    await database.save_message(
        conversation_key="guest:telegram:200", role="user", content="Pending cleanup"
    )
    # Simulate a process interruption after revocation committed but before erasure.
    assert await consents.revoke_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )

    result = await service.withdraw_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )

    assert not result.consent_revoked
    assert result.deletion.messages_deleted == 1
    assert await database.recent_messages(conversation_key="guest:telegram:200") == []


async def test_another_user_cannot_trigger_scope_withdrawal_or_erasure(privacy) -> None:
    service, database, consents = privacy
    await consents.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
    )
    await database.save_message(
        conversation_key="guest:telegram:200", role="user", content="Keep until valid request"
    )

    with pytest.raises(PermissionError):
        await service.withdraw_consent(
            actor_user_id=100,
            telegram_user_id=200,
            chat_id=200,
            chat_type="private",
        )

    assert await database.recent_messages(conversation_key="guest:telegram:200") == [
        {"role": "user", "content": "Keep until valid request"}
    ]
    assert await consents.has_active_consent(telegram_user_id=200, chat_id=200, chat_type="private")


async def test_derived_memory_rejects_credential_like_values(privacy) -> None:
    service, database, consents = privacy
    await database.save_message(
        conversation_key="guest:telegram:200", role="user", content="A source message"
    )
    with pytest.raises(ValueError, match="cannot be saved as memories"):
        await service.record_derived_memory(
            category="note",
            content="GEMINI_API_KEY=AIzaSyExampleCredentialValueThatMustNeverPersist123456",
            source_conversation_keys=["guest:telegram:200"],
        )
    assert await database.memory_count() == 0


async def test_derived_memory_requires_sensitive_opt_in_for_sensitive_personal_content(
    privacy,
) -> None:
    service, database, _ = privacy
    await database.save_message(
        conversation_key="guest:telegram:200", role="user", content="A source message"
    )
    with pytest.raises(ValueError, match="remember-sensitive"):
        await service.record_derived_memory(
            category="fact",
            content="My diagnosis is migraine.",
            source_conversation_keys=["guest:telegram:200"],
        )
    assert await database.memory_count() == 0

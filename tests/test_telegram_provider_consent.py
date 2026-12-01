from __future__ import annotations

import pytest

from app.database.connection import Database
from app.telegram.consent import TelegramConsentRepository
from app.telegram.provider_consent import (
    TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION,
    TelegramProviderConsentRepository,
)
from tests.helpers import FakeVault


@pytest.fixture
async def repository(tmp_path):
    database = Database(tmp_path / "provider-consent.sqlite3", FakeVault())
    await database.initialize()
    local = TelegramConsentRepository(database)
    await local.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        affirmative=True,
    )
    return TelegramProviderConsentRepository(database)


async def test_external_ai_consent_requires_current_local_storage_consent(tmp_path) -> None:
    database = Database(tmp_path / "no-local-consent.sqlite3", FakeVault())
    await database.initialize()
    repository = TelegramProviderConsentRepository(database)
    with pytest.raises(PermissionError, match="local-storage consent"):
        await repository.record_consent(
            actor_user_id=200,
            telegram_user_id=200,
            chat_id=200,
            chat_type="private",
            provider_id="google_gemini",
            affirmative=True,
        )


async def test_external_ai_consent_is_self_granted_and_affirmative(repository) -> None:
    with pytest.raises(PermissionError):
        await repository.record_consent(
            actor_user_id=100,
            telegram_user_id=200,
            chat_id=200,
            chat_type="private",
            provider_id="google_gemini",
            affirmative=True,
        )
    with pytest.raises(ValueError):
        await repository.record_consent(
            actor_user_id=200,
            telegram_user_id=200,
            chat_id=200,
            chat_type="private",
            provider_id="google_gemini",
            affirmative=False,
        )


async def test_external_ai_consent_is_restricted_to_participant_private_chat(repository) -> None:
    with pytest.raises(ValueError):
        await repository.record_consent(
            actor_user_id=200,
            telegram_user_id=200,
            chat_id=-300,
            chat_type="supergroup",
            provider_id="google_gemini",
            affirmative=True,
        )
    with pytest.raises(ValueError):
        await repository.record_consent(
            actor_user_id=200,
            telegram_user_id=200,
            chat_id=201,
            chat_type="private",
            provider_id="google_gemini",
            affirmative=True,
        )


async def test_external_consent_is_bound_to_user_chat_provider_and_versions(repository) -> None:
    consent_id = await repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
        affirmative=True,
        source_message_id=10,
    )
    assert consent_id > 0
    assert await repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
    )
    assert not await repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="openrouter",
    )
    assert not await repository.has_active_consent(
        telegram_user_id=201,
        chat_id=201,
        chat_type="private",
        provider_id="google_gemini",
    )
    assert not await repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
        notice_version="obsolete",
    )


async def test_reconfirming_consent_updates_single_active_record(repository) -> None:
    first = await repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
        affirmative=True,
        source_message_id=11,
    )
    second = await repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
        affirmative=True,
        source_message_id=12,
    )
    assert first == second
    async with repository.database.connection() as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM telegram_provider_consents WHERE telegram_user_id = 200 "
            "AND provider_id = 'google_gemini' AND status = 'active'"
        )
        assert int((await cursor.fetchone())[0]) == 1


async def test_changed_notice_supersedes_old_external_consent(repository) -> None:
    old = await repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
        affirmative=True,
        notice_version="older-notice",
    )
    new = await repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
        affirmative=True,
        notice_version=TELEGRAM_PROVIDER_CONSENT_NOTICE_VERSION,
    )
    assert old != new
    assert await repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
    )
    async with repository.database.connection() as db:
        cursor = await db.execute(
            "SELECT status FROM telegram_provider_consents WHERE id = ?", (old,)
        )
        assert (await cursor.fetchone())[0] == "superseded"


async def test_revoking_local_storage_consent_invalidates_external_consent(repository) -> None:
    await repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
        affirmative=True,
    )
    local = TelegramConsentRepository(repository.database)
    assert await local.revoke_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
    )
    assert not await repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
    )


async def test_revocation_is_provider_scoped_and_immediate(repository) -> None:
    await repository.record_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
        affirmative=True,
    )
    assert await repository.revoke_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
    )
    assert not await repository.has_active_consent(
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
    )
    assert not await repository.revoke_consent(
        actor_user_id=200,
        telegram_user_id=200,
        chat_id=200,
        chat_type="private",
        provider_id="google_gemini",
    )


async def test_guest_provider_consent_uses_guest_notice_versions_and_all_provider_revoke(
    tmp_path,
) -> None:
    database = Database(tmp_path / "guest-provider-consent.sqlite3", FakeVault())
    await database.initialize()
    local = TelegramConsentRepository(database)
    guest_id = 300
    await local.record_consent(
        actor_user_id=guest_id,
        telegram_user_id=guest_id,
        chat_id=guest_id,
        chat_type="private",
        policy_version="guest-local-policy-1",
        notice_version="guest-local-gemini-paid-1",
        affirmative=True,
    )
    repository = TelegramProviderConsentRepository(database)
    await repository.record_consent(
        actor_user_id=guest_id,
        telegram_user_id=guest_id,
        chat_id=guest_id,
        chat_type="private",
        provider_id="google_gemini",
        policy_version="guest-provider-policy-1",
        notice_version="guest-gemini-paid-1",
        local_policy_version="guest-local-policy-1",
        local_notice_version="guest-local-gemini-paid-1",
        affirmative=True,
    )

    assert await repository.has_active_consent(
        telegram_user_id=guest_id,
        chat_id=guest_id,
        chat_type="private",
        provider_id="google_gemini",
        policy_version="guest-provider-policy-1",
        notice_version="guest-gemini-paid-1",
        local_policy_version="guest-local-policy-1",
        local_notice_version="guest-local-gemini-paid-1",
    )
    assert not await repository.has_active_consent(
        telegram_user_id=guest_id,
        chat_id=guest_id,
        chat_type="private",
        provider_id="google_gemini",
    )
    await repository.record_consent(
        actor_user_id=guest_id,
        telegram_user_id=guest_id,
        chat_id=guest_id,
        chat_type="private",
        provider_id="legacy-provider",
        policy_version="guest-provider-policy-1",
        notice_version="guest-gemini-paid-1",
        local_policy_version="guest-local-policy-1",
        local_notice_version="guest-local-gemini-paid-1",
        affirmative=True,
    )
    assert await repository.revoke_consent(
        actor_user_id=guest_id,
        telegram_user_id=guest_id,
        chat_id=guest_id,
        chat_type="private",
    )
    for provider_id in ("google_gemini", "legacy-provider"):
        assert not await repository.has_active_consent(
            telegram_user_id=guest_id,
            chat_id=guest_id,
            chat_type="private",
            provider_id=provider_id,
            policy_version="guest-provider-policy-1",
            notice_version="guest-gemini-paid-1",
            local_policy_version="guest-local-policy-1",
            local_notice_version="guest-local-gemini-paid-1",
        )

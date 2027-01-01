from __future__ import annotations

import pytest

from app.database.connection import Database
from app.telegram.group_access import TelegramGroupRepository
from tests.helpers import FakeVault


@pytest.fixture
async def repository(tmp_path):
    database = Database(tmp_path / "group-access.sqlite3", FakeVault())
    await database.initialize()
    return TelegramGroupRepository(database)


async def test_group_authorization_is_scoped_to_owner_and_group(repository) -> None:
    await repository.authorize_group(
        owner_id=100,
        group_id=-300,
        chat_type="supergroup",
        approved_by_user_id=400,
    )
    assert await repository.is_group_authorized(owner_id=100, group_id=-300, chat_type="supergroup")
    assert not await repository.is_group_authorized(
        owner_id=101, group_id=-300, chat_type="supergroup"
    )
    assert not await repository.is_group_authorized(
        owner_id=100, group_id=-301, chat_type="supergroup"
    )


async def test_only_the_participant_can_enable_their_own_group_scope(repository) -> None:
    await repository.authorize_group(
        owner_id=100,
        group_id=-300,
        chat_type="supergroup",
        approved_by_user_id=400,
    )
    with pytest.raises(PermissionError, match="Only the participant"):
        await repository.enable_participant(
            actor_user_id=201,
            owner_id=100,
            group_id=-300,
            telegram_user_id=202,
            chat_type="supergroup",
            provider_id="google_gemini",
            affirmative=True,
        )
    with pytest.raises(ValueError, match="affirmative"):
        await repository.enable_participant(
            actor_user_id=201,
            owner_id=100,
            group_id=-300,
            telegram_user_id=201,
            chat_type="supergroup",
            provider_id="google_gemini",
            affirmative=False,
        )


async def test_participant_opt_in_is_unique_and_group_scoped(repository) -> None:
    await repository.authorize_group(
        owner_id=100,
        group_id=-300,
        chat_type="supergroup",
        approved_by_user_id=400,
    )
    await repository.enable_participant(
        actor_user_id=201,
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="supergroup",
        provider_id="google_gemini",
        affirmative=True,
        source_message_id=10,
    )
    await repository.enable_participant(
        actor_user_id=202,
        owner_id=100,
        group_id=-300,
        telegram_user_id=202,
        chat_type="supergroup",
        provider_id="google_gemini",
        affirmative=True,
        source_message_id=11,
    )
    assert await repository.participant_enabled(
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="supergroup",
        provider_id="google_gemini",
    )
    assert not await repository.participant_enabled(
        owner_id=101,
        group_id=-300,
        telegram_user_id=201,
        chat_type="supergroup",
        provider_id="google_gemini",
    )
    assert not await repository.participant_enabled(
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="supergroup",
        provider_id="openrouter",
    )
    assert await repository.participant_count(owner_id=100, group_id=-300) == 2


async def test_revoking_one_participant_disables_only_their_opt_in(repository) -> None:
    await repository.authorize_group(
        owner_id=100,
        group_id=-300,
        chat_type="group",
        approved_by_user_id=400,
    )
    for user_id in (201, 202):
        await repository.enable_participant(
            actor_user_id=user_id,
            owner_id=100,
            group_id=-300,
            telegram_user_id=user_id,
            chat_type="group",
            provider_id="google_gemini",
            affirmative=True,
        )
    assert await repository.revoke_participant(
        actor_user_id=201, owner_id=100, group_id=-300, telegram_user_id=201
    )
    assert not await repository.participant_enabled(
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="group",
        provider_id="google_gemini",
    )
    assert await repository.participant_enabled(
        owner_id=100,
        group_id=-300,
        telegram_user_id=202,
        chat_type="group",
        provider_id="google_gemini",
    )


async def test_admin_group_revocation_disables_all_participants(repository) -> None:
    await repository.authorize_group(
        owner_id=100,
        group_id=-300,
        chat_type="supergroup",
        approved_by_user_id=400,
    )
    await repository.enable_participant(
        actor_user_id=201,
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="supergroup",
        provider_id="google_gemini",
        affirmative=True,
    )
    assert await repository.revoke_group(owner_id=100, group_id=-300)
    assert not await repository.is_group_authorized(
        owner_id=100, group_id=-300, chat_type="supergroup"
    )
    assert not await repository.participant_enabled(
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="supergroup",
        provider_id="google_gemini",
    )
    assert await repository.participant_count(owner_id=100, group_id=-300) == 0


async def test_group_participants_do_not_require_full_roster_or_other_member_consent(
    repository,
) -> None:
    await repository.authorize_group(
        owner_id=100,
        group_id=-300,
        chat_type="supergroup",
        approved_by_user_id=400,
    )
    await repository.enable_participant(
        actor_user_id=201,
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="supergroup",
        provider_id="google_gemini",
        affirmative=True,
    )
    assert await repository.participant_count(owner_id=100, group_id=-300) == 1
    assert await repository.participant_enabled(
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="supergroup",
        provider_id="google_gemini",
    )


async def test_revoke_participant_is_idempotent_but_does_not_create_an_opt_in(
    repository,
) -> None:
    await repository.authorize_group(
        owner_id=100,
        group_id=-300,
        chat_type="group",
        approved_by_user_id=400,
    )
    assert not await repository.revoke_participant(
        actor_user_id=999, owner_id=100, group_id=-300, telegram_user_id=999
    )
    await repository.enable_participant(
        actor_user_id=201,
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="group",
        provider_id="google_gemini",
        affirmative=True,
    )
    assert await repository.revoke_participant(
        actor_user_id=201, owner_id=100, group_id=-300, telegram_user_id=201
    )
    assert await repository.has_pending_cleanup(owner_id=100, group_id=-300)
    # A second call before cleanup is retryable after a crash.
    assert await repository.revoke_participant(
        actor_user_id=201, owner_id=100, group_id=-300, telegram_user_id=201
    )
    with pytest.raises(PermissionError, match="cleanup"):
        await repository.enable_participant(
            actor_user_id=201,
            owner_id=100,
            group_id=-300,
            telegram_user_id=201,
            chat_type="group",
            provider_id="google_gemini",
            affirmative=True,
        )
    await repository.complete_participant_withdrawal(
        owner_id=100, group_id=-300, telegram_user_id=201
    )
    assert not await repository.has_pending_cleanup(owner_id=100, group_id=-300)
    # Once cleanup is complete, an old revoked participant cannot repeatedly erase
    # a newer transcript created by other opted-in members.
    assert not await repository.revoke_participant(
        actor_user_id=201, owner_id=100, group_id=-300, telegram_user_id=201
    )
    await repository.enable_participant(
        actor_user_id=201,
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="group",
        provider_id="google_gemini",
        affirmative=True,
    )
    assert await repository.participant_enabled(
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="group",
        provider_id="google_gemini",
    )


async def test_participant_count_can_be_scoped_to_provider_and_notice(repository) -> None:
    from app.telegram.group_access import TELEGRAM_GROUP_LOCAL_NOTICE_VERSION

    await repository.authorize_group(
        owner_id=100,
        group_id=-300,
        chat_type="supergroup",
        approved_by_user_id=400,
        notice_version=TELEGRAM_GROUP_LOCAL_NOTICE_VERSION,
    )
    await repository.enable_participant(
        actor_user_id=201,
        owner_id=100,
        group_id=-300,
        telegram_user_id=201,
        chat_type="supergroup",
        provider_id="mock",
        affirmative=True,
        notice_version=TELEGRAM_GROUP_LOCAL_NOTICE_VERSION,
    )
    assert (
        await repository.participant_count(
            owner_id=100,
            group_id=-300,
            provider_id="mock",
            notice_version=TELEGRAM_GROUP_LOCAL_NOTICE_VERSION,
        )
        == 1
    )
    assert (
        await repository.participant_count(
            owner_id=100,
            group_id=-300,
            provider_id="google_gemini",
            notice_version="2-google-gemini-paid",
        )
        == 0
    )

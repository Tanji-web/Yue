from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.database.connection import Database
from app.inference.privacy import DataClassification
from app.telegram import runtime
from app.telegram.consent import TelegramConsentRepository
from app.telegram.credentials import (
    API_HASH_KEY,
    API_ID_KEY,
    OWNER_ID_KEY,
    PHONE_KEY,
)
from app.telegram.provider_consent import TelegramProviderConsentRepository
from tests.helpers import FakeVault


class MemoryStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value


class FakeEventBuilder:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


class FakeEvents:
    NewMessage = FakeEventBuilder


class FakeUser:
    id = 999_000
    username = "YueTestBot"


class FakeMessage:
    def __init__(
        self,
        message_id: int,
        text: str = "",
        *,
        media=None,
        date=None,
        reply_to_msg_id=None,
        entities=None,
    ) -> None:
        self.id = message_id
        self.message = text
        self.media = media
        self.date = date or (datetime.now(UTC) + timedelta(minutes=1))
        self.reply_to_msg_id = reply_to_msg_id
        self.entities = entities or []


class FakeEvent:
    def __init__(
        self,
        *,
        sender_id: int,
        chat_id: int,
        text: str,
        message_id: int,
        is_private: bool = True,
        out: bool = False,
        media=None,
        date=None,
        is_group: bool = False,
        is_channel: bool = False,
        reply_to_msg_id: int | None = None,
        reply_target=None,
        entities=None,
        chat_title: str = "Synthetic group",
    ) -> None:
        self.sender_id = sender_id
        self.chat_id = chat_id
        self.raw_text = text
        self.is_private = is_private
        self.is_group = is_group
        self.is_channel = is_channel
        self.out = out
        self.message = FakeMessage(
            message_id,
            text,
            media=media,
            date=date,
            reply_to_msg_id=reply_to_msg_id,
            entities=entities,
        )
        self.reply_target = reply_target
        self.chat = SimpleNamespace(title=chat_title)
        self.replies: list[str] = []

    async def get_reply_message(self):
        return self.reply_target

    async def reply(self, text: str) -> None:
        self.replies.append(text)


class FakeClient:
    def __init__(self, *args, events_to_emit=None, pairing_event=None, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.events_to_emit = events_to_emit or []
        self.pairing_event = pairing_event
        self.handler = None
        self.handlers = []
        self.event_builder = None
        self.event_builders = []
        self.disconnected = False

    async def start(self, **kwargs) -> None:
        return None

    async def get_me(self):
        return FakeUser()

    async def get_permissions(self, chat_id, user_id):
        return SimpleNamespace(is_admin=True, is_creator=False)

    def add_event_handler(self, handler, event) -> None:
        self.handler = handler
        self.handlers.append((handler, event))
        self.event_builder = event
        self.event_builders.append(event)
        if self.pairing_event is not None:
            asyncio.create_task(handler(self.pairing_event))

    def remove_event_handler(self, handler) -> None:
        self.handlers = [
            (registered, event) for registered, event in self.handlers if registered is not handler
        ]
        self.handler = self.handlers[-1][0] if self.handlers else None

    async def run_until_disconnected(self) -> None:
        assert self.handlers
        for incoming in self.events_to_emit:
            for handler, builder in tuple(self.handlers):
                chats = builder.kwargs.get("chats")
                if chats is not None:
                    allowed = {chats} if isinstance(chats, int) else set(chats)
                    if incoming.chat_id not in allowed:
                        continue
                if builder.kwargs.get("incoming") and getattr(incoming, "out", False):
                    continue
                await handler(incoming)

    async def disconnect(self) -> None:
        self.disconnected = True


class FakeGeminiProvider:
    provider_id = "google_gemini"
    display_name = "Fake Gemini"
    data_boundary = "external"

    def __init__(self, response: str = "Yue's synthetic Gemini reply 💜") -> None:
        self.response = response
        self.calls: list[dict[str, object]] = []
        self.closed = False
        self.privacy_profile = None

    def set_privacy_profile(self, profile) -> None:
        self.privacy_profile = profile

    async def generate(
        self,
        *,
        system_instruction: str,
        transcript: str,
        max_output_tokens: int,
        data_classification: DataClassification,
        third_party_context_consent: bool = False,
    ) -> str:
        self.calls.append(
            {
                "system_instruction": system_instruction,
                "transcript": transcript,
                "max_output_tokens": max_output_tokens,
                "data_classification": data_classification,
                "third_party_context_consent": third_party_context_consent,
            }
        )
        return self.response

    async def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def secure_session_helpers(monkeypatch, tmp_path):
    monkeypatch.setattr(
        runtime,
        "_secure_session_directory",
        lambda path: path.mkdir(parents=True, exist_ok=True),
    )
    monkeypatch.setattr(runtime, "_secure_session_file", lambda path: None)


def configured_store(*, owner_id: int = 200) -> MemoryStore:
    store = MemoryStore()
    store.set(API_ID_KEY, "123")
    store.set(API_HASH_KEY, "0123456789abcdef0123456789abcdef")
    store.set(PHONE_KEY, "+919876543210")
    store.set(OWNER_ID_KEY, str(FakeUser.id))
    store.set(runtime.PRIMARY_OWNER_USER_ID_KEY, str(owner_id))
    return store


def eligible_settings(tmp_path, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "inference_provider": "google_gemini",
        "telegram_ai_policy_cleared": True,
        "telegram_session_path": tmp_path / "yue.session",
        "personality_path": tmp_path / "personality.md",
        "database_path": tmp_path / "db.sqlite3",
        "outbound_provider_name": "google_gemini",
        "outbound_provider_tier": "paid",
        "outbound_provider_boundary": "external",
        "outbound_application_use_case": "professional",
        "outbound_application_use_case_confirmed": True,
        "outbound_data_policy_reviewed": True,
        "outbound_data_policy_url": "https://ai.google.dev/gemini-api/terms",
        "outbound_data_policy_revision": "test-paid-terms",
        "outbound_data_policy_valid_until": date(2027, 2, 24),
        "outbound_consumer_use_allowed": False,
        "outbound_developer_eligibility_confirmed": True,
        "outbound_audience_eligibility_confirmed": True,
        "outbound_training_status": "not_used",
        "outbound_human_review_status": "possible",
        "outbound_human_review_disclosed": True,
        "outbound_retention_days": None,
        "outbound_retention_verified": True,
        "outbound_max_retention_days": 0,
        "outbound_retention_mode": "limited_unspecified",
        "outbound_retention_uncertainty_accepted": True,
        "outbound_image_egress_enabled": False,
        "outbound_allowed_classifications": "public,personal",
    }
    values.update(overrides)
    settings = Settings(**values)
    settings.personality_path.write_text(
        (
            "Yue is a helpful synthetic Telegram assistant for automated runtime tests. "
            "She responds clearly, politely, and concisely. "
            "This fixture contains no personal or confidential information."
        ),
        encoding="utf-8",
    )
    return settings


def _listener(
    *, settings, events, store, database, provider=None, guest_provider=None, group_provider=None
):
    provider = provider or FakeGeminiProvider()
    clients: list[FakeClient] = []
    created_guest_providers = []
    created_guest_settings = []
    created_group_providers = []
    created_group_settings = []
    original_create_provider = runtime.create_provider
    scope_provider_calls = 0

    def create_synthetic_scope_provider(scope_settings, *, credential_store):
        nonlocal scope_provider_calls
        scope_provider_calls += 1
        if scope_provider_calls == 1:
            selected_override = guest_provider
            ai_enabled = settings.telegram_guest_dm_ai_enabled
            created_settings = created_guest_settings
            created_providers = created_guest_providers
        elif scope_provider_calls == 2:
            selected_override = group_provider
            ai_enabled = settings.telegram_group_ai_enabled
            created_settings = created_group_settings
            created_providers = created_group_providers
        else:
            return original_create_provider(scope_settings, credential_store=credential_store)

        created_settings.append(scope_settings)
        if ai_enabled:
            selected = selected_override or FakeGeminiProvider()
        else:
            selected = original_create_provider(scope_settings, credential_store=credential_store)
        created_providers.append(selected)
        return selected

    def client_factory(*args, **kwargs):
        client = FakeClient(*args, events_to_emit=events, **kwargs)
        clients.append(client)
        return client

    runtime.create_provider = create_synthetic_scope_provider

    try:
        asyncio.run(
            runtime.run_private_owner_listener(
                settings=settings,
                store=store,
                client_factory=client_factory,
                events_module=FakeEvents,
                database=database,
                inference=provider,
            )
        )
    finally:
        runtime.create_provider = original_create_provider

    clients[0].group_provider = created_group_providers[0] if created_group_providers else None
    clients[0].group_provider_settings = (
        created_group_settings[0] if created_group_settings else None
    )
    clients[0].guest_provider = created_guest_providers[0] if created_guest_providers else None
    clients[0].guest_provider_settings = (
        created_guest_settings[0] if created_guest_settings else None
    )
    return clients[0], provider


def test_listener_fails_closed_without_telegram_permission(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        telegram_ai_policy_cleared=False,
        telegram_session_path=tmp_path / "yue.session",
    )
    store = configured_store()

    with pytest.raises(RuntimeError, match="permission has not been enabled"):
        asyncio.run(
            runtime.run_private_owner_listener(
                settings=settings,
                store=store,
                client_factory=FakeClient,
                events_module=FakeEvents,
                database=Database(tmp_path / "db.sqlite3", FakeVault()),
                inference=FakeGeminiProvider(),
            )
        )


def test_listener_refuses_mock_provider_instead_of_falling_back(tmp_path) -> None:
    settings = eligible_settings(tmp_path, inference_provider="mock")
    with pytest.raises(RuntimeError, match="requires INFERENCE_PROVIDER=google_gemini"):
        asyncio.run(
            runtime.run_private_owner_listener(
                settings=settings,
                store=configured_store(),
                client_factory=FakeClient,
                events_module=FakeEvents,
                database=Database(settings.resolved_database_path(), FakeVault()),
                inference=FakeGeminiProvider(),
            )
        )


def test_private_listener_requires_separate_local_and_external_ai_consents(tmp_path) -> None:
    owner_id = 200
    events = [
        FakeEvent(sender_id=201, chat_id=201, text="outsider", message_id=1),
        FakeEvent(sender_id=owner_id, chat_id=-300, text="group", message_id=2, is_private=False),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="outgoing", message_id=3, out=True),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/ai-consent", message_id=4),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/start", message_id=5),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/consent", message_id=6),
        FakeEvent(
            sender_id=owner_id, chat_id=owner_id, text="Hello before AI consent", message_id=7
        ),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/ai-consent", message_id=8),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/ai-consent", message_id=9),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="Hello Yue", message_id=10),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/help", message_id=11),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/about", message_id=12),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/status", message_id=13),
    ]
    settings = eligible_settings(tmp_path)
    store = configured_store(owner_id=owner_id)
    database = Database(settings.resolved_database_path(), FakeVault())
    client, provider = _listener(
        settings=settings,
        events=events,
        store=store,
        database=database,
    )

    assert client.disconnected
    assert client.kwargs["catch_up"] is False
    assert client.kwargs["sequential_updates"] is True
    assert any(
        builder.kwargs == {"chats": owner_id, "incoming": True} for builder in client.event_builders
    )
    assert provider.closed
    assert provider.privacy_profile is not None
    assert events[0].replies == []
    assert events[1].replies == []
    assert events[2].replies == []
    assert "cannot be recorded before local-chat consent" in events[3].replies[0]
    assert "encrypted local SQLite" in events[4].replies[0]
    assert "local-storage consent recorded" in events[5].replies[0].casefold()
    assert "not stored or sent" in events[6].replies[0]
    assert "Paid Services" in events[7].replies[0]
    assert "cannot recall it" in events[7].replies[0]
    assert "Separate external AI consent recorded" in events[8].replies[0]
    assert events[9].replies == [provider.response]
    assert "/ai-consent" in events[10].replies[0]
    assert "AI-powered Telegram helper" in events[11].replies[0]
    assert "Local-storage consent: active" in events[12].replies[0]
    assert "External AI consent: active" in events[12].replies[0]
    assert "Paid-tier personal-data policy: available" in events[12].replies[0]
    assert len(provider.calls) == 1
    assert provider.calls[0]["data_classification"] is DataClassification.PERSONAL

    async def counts() -> int:
        return await database.message_count()

    assert asyncio.run(counts()) == 2


def test_provider_policy_failure_prevents_ai_consent_and_requests(tmp_path) -> None:
    owner_id = 200
    events = [
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/start", message_id=20),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/consent", message_id=21),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/ai-consent", message_id=22),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="Hello", message_id=23),
    ]
    settings = eligible_settings(tmp_path, outbound_audience_eligibility_confirmed=False)
    database = Database(settings.resolved_database_path(), FakeVault())
    client, provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=owner_id),
        database=database,
    )

    assert client.disconnected
    assert "privacy checks are not currently available" in events[2].replies[0]
    assert (
        "developer" in events[2].replies[0].casefold()
        or "audience" in events[2].replies[0].casefold()
    )
    assert "not stored or sent" in events[3].replies[0]
    assert provider.calls == []

    async def consent_active() -> bool:
        repository = TelegramProviderConsentRepository(database)
        return await repository.has_active_consent(
            telegram_user_id=owner_id,
            chat_id=owner_id,
            chat_type="private",
            provider_id="google_gemini",
        )

    assert asyncio.run(consent_active()) is False


def test_ai_stop_revokes_external_consent_but_preserves_local_chat_history(tmp_path) -> None:
    owner_id = 200
    events = [
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/start", message_id=30),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/consent", message_id=31),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/ai-privacy", message_id=32),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/ai-consent", message_id=33),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="First live message", message_id=34),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/ai-stop", message_id=35),
        FakeEvent(
            sender_id=owner_id, chat_id=owner_id, text="Must not reach Gemini", message_id=36
        ),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/status", message_id=37),
    ]
    settings = eligible_settings(tmp_path)
    database = Database(settings.resolved_database_path(), FakeVault())
    client, provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=owner_id),
        database=database,
    )

    assert client.disconnected
    assert events[4].replies == [provider.response]
    assert "External AI consent revoked" in events[5].replies[0]
    assert "cannot be recalled" in events[5].replies[0]
    assert "not stored or sent" in events[6].replies[0]
    assert "Local-storage consent: active" in events[7].replies[0]
    assert "External AI consent: not active" in events[7].replies[0]
    assert len(provider.calls) == 1
    assert asyncio.run(database.message_count()) == 2

    async def statuses() -> tuple[bool, bool]:
        local = TelegramConsentRepository(database)
        external = TelegramProviderConsentRepository(database)
        return (
            await local.has_active_consent(
                telegram_user_id=owner_id, chat_id=owner_id, chat_type="private"
            ),
            await external.has_active_consent(
                telegram_user_id=owner_id,
                chat_id=owner_id,
                chat_type="private",
                provider_id="google_gemini",
            ),
        )

    assert asyncio.run(statuses()) == (True, False)


def test_private_listener_ignores_old_updates_and_media(tmp_path) -> None:
    old = FakeEvent(
        sender_id=200,
        chat_id=200,
        text="old message",
        message_id=40,
        date=datetime.now(UTC) - timedelta(days=1),
    )
    media = FakeEvent(
        sender_id=200,
        chat_id=200,
        text="caption must not be read",
        message_id=41,
        media=object(),
    )
    events = [old, media]
    settings = eligible_settings(tmp_path)
    database = Database(settings.resolved_database_path(), FakeVault())
    _client, provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(),
        database=database,
    )

    assert old.replies == []
    assert media.replies == []
    assert provider.calls == []
    assert asyncio.run(database.message_count()) == 0


def test_owner_pairing_uses_one_time_code_and_stores_primary_owner_separately(tmp_path) -> None:
    owner_id = 200
    pairing_code = "A" * 32
    event = FakeEvent(
        sender_id=owner_id,
        chat_id=owner_id,
        text=f"/pair {pairing_code}",
        message_id=50,
    )
    settings = Settings(
        _env_file=None,
        telegram_session_path=tmp_path / "yue.session",
    )
    store = configured_store()
    store.values.pop(runtime.PRIMARY_OWNER_USER_ID_KEY)
    client_holder: list[FakeClient] = []

    def client_factory(*args, **kwargs):
        client = FakeClient(*args, pairing_event=event, **kwargs)
        client_holder.append(client)
        return client

    paired_id = asyncio.run(
        runtime.pair_owner_account(
            settings=settings,
            store=store,
            pairing_code=pairing_code,
            client_factory=client_factory,
            events_module=FakeEvents,
        )
    )

    assert paired_id == owner_id
    assert store.get(runtime.PRIMARY_OWNER_USER_ID_KEY) == str(owner_id)
    assert store.get(OWNER_ID_KEY) == str(FakeUser.id)
    assert "paired as Yue's owner" in event.replies[0]
    assert client_holder[0].disconnected


def test_stop_revokes_both_consents_and_deletes_telegram_conversation(tmp_path) -> None:
    owner_id = 200
    events = [
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/start", message_id=60),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/consent", message_id=61),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/ai-consent", message_id=62),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/ai-consent", message_id=63),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="A test message", message_id=64),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/stop", message_id=65),
        FakeEvent(
            sender_id=owner_id,
            chat_id=owner_id,
            text="Post-revocation message must be ignored",
            message_id=66,
        ),
        FakeEvent(sender_id=owner_id, chat_id=owner_id, text="/start", message_id=67),
        FakeEvent(
            sender_id=owner_id,
            chat_id=owner_id,
            text="Still not consented; remain silent",
            message_id=68,
        ),
    ]
    settings = eligible_settings(tmp_path)
    database = Database(settings.resolved_database_path(), FakeVault())
    _client, provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=owner_id),
        database=database,
    )

    assert events[4].replies == [provider.response]
    assert "Both local-storage and external-AI consent were revoked" in events[5].replies[0]
    assert "cannot be recalled" in events[5].replies[0]
    assert events[6].replies == []
    assert "local storage only" in events[7].replies[0].casefold()
    assert events[8].replies == []
    assert len(provider.calls) == 1
    assert asyncio.run(database.message_count()) == 0

    async def statuses() -> tuple[bool, bool]:
        local = TelegramConsentRepository(database)
        external = TelegramProviderConsentRepository(database)
        return (
            await local.has_active_consent(
                telegram_user_id=owner_id, chat_id=owner_id, chat_type="private"
            ),
            await external.has_active_consent(
                telegram_user_id=owner_id,
                chat_id=owner_id,
                chat_type="private",
                provider_id="google_gemini",
            ),
        )

    assert asyncio.run(statuses()) == (False, False)


def test_private_message_without_local_consent_is_not_stored(tmp_path) -> None:
    event = FakeEvent(sender_id=200, chat_id=200, text="Do not store this", message_id=70)
    settings = eligible_settings(tmp_path)
    database = Database(settings.resolved_database_path(), FakeVault())
    _client, provider = _listener(
        settings=settings,
        events=[event],
        store=configured_store(),
        database=database,
    )

    assert event.replies == []
    assert provider.calls == []
    assert asyncio.run(database.message_count()) == 0


def test_allowlisted_guest_dm_uses_separate_provider_and_guest_egress_gate(tmp_path) -> None:
    guest_id = 300
    events = [
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/start", message_id=201),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/consent", message_id=202),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/ai-privacy", message_id=203),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/ai-consent", message_id=204),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="Hello Yue", message_id=205),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_dm_user_ids=str(guest_id),
        telegram_guest_dm_ai_enabled=True,
        telegram_guest_dm_third_party_egress_enabled=True,
        outbound_allowed_classifications="public,personal",
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )
    guest_provider = client.guest_provider

    assert client.disconnected
    assert guest_provider is not None
    assert guest_provider is not owner_provider
    assert "allowlisted" in events[0].replies[0]
    assert "Local-storage consent recorded" in events[1].replies[0]
    assert "Google Gemini" in events[2].replies[0]
    assert "Separate external-AI consent" in events[3].replies[0]
    assert events[4].replies == [guest_provider.response]
    assert len(guest_provider.calls) == 1
    assert guest_provider.calls[0]["data_classification"] is DataClassification.GUEST_DM_THIRD_PARTY
    assert guest_provider.calls[0]["third_party_context_consent"] is True
    assert owner_provider.calls == []
    assert guest_provider.closed is True
    assert asyncio.run(database.message_count()) == 2

    async def origins():
        async with database.connection() as db:
            cursor = await db.execute(
                "SELECT owner_id, chat_id, telegram_user_id, telegram_message_id "
                "FROM telegram_message_origins"
            )
            return [tuple(row) for row in await cursor.fetchall()]

    assert asyncio.run(origins()) == [(200, guest_id, guest_id, 205)]


def test_guest_gemini_route_stays_blocked_when_guest_egress_switch_is_off(tmp_path) -> None:
    guest_id = 302
    events = [
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/start", message_id=221),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/consent", message_id=222),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/ai-privacy", message_id=223),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/ai-consent", message_id=224),
        FakeEvent(
            sender_id=guest_id,
            chat_id=guest_id,
            text="Do not send this externally",
            message_id=225,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_dm_user_ids=str(guest_id),
        telegram_guest_dm_ai_enabled=True,
        telegram_guest_dm_third_party_egress_enabled=False,
        outbound_allowed_classifications="public,personal",
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )
    guest_provider = client.guest_provider

    assert client.disconnected
    assert guest_provider is not None
    assert guest_provider.provider_id == "google_gemini"
    assert "Paid API" in events[0].replies[0]
    assert "professional or business purposes" in events[2].replies[0]
    assert "guest-DM provider privacy configuration" in events[3].replies[0]
    assert "separate /ai-consent step first" in events[4].replies[0]
    assert guest_provider.calls == []
    assert owner_provider.calls == []
    assert guest_provider.closed is True
    assert asyncio.run(database.message_count()) == 0


def test_allowlisted_guest_dm_defaults_to_local_mock_without_external_consent(tmp_path) -> None:
    guest_id = 301
    events = [
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/start", message_id=211),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/consent", message_id=212),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/ai-privacy", message_id=213),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/ai-consent", message_id=214),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="Hello Yue", message_id=215),
        FakeEvent(sender_id=guest_id, chat_id=guest_id, text="/status", message_id=216),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_dm_user_ids=str(guest_id),
        telegram_guest_dm_ai_enabled=False,
        telegram_guest_dm_third_party_egress_enabled=False,
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert client.guest_provider is not None
    assert client.guest_provider.provider_id == "mock"
    assert client.guest_provider.data_boundary == "local"
    assert "local-only" in events[0].replies[0]
    assert "Local-storage consent recorded" in events[1].replies[0]
    assert "External AI processing is currently disabled" in events[2].replies[0]
    assert "External AI processing is disabled" in events[3].replies[0]
    assert "Local Mock test successful" in events[4].replies[0]
    assert "Provider mode: local deterministic Mock" in events[5].replies[0]
    assert owner_provider.calls == []
    assert asyncio.run(database.message_count()) == 2


def test_group_requires_owner_allowlist_admin_approval_and_individual_opt_in(tmp_path) -> None:
    group_id = -300
    participant_id = 201
    events = [
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-privacy",
            message_id=301,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-approve",
            message_id=302,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=303,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=304,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="Hello @YueTestBot, can you help?",
            message_id=305,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="What about this?",
            message_id=306,
            is_private=False,
            is_group=True,
            is_channel=True,
            reply_to_msg_id=305,
            reply_target=SimpleNamespace(sender_id=FakeUser.id, chat_id=group_id),
        ),
        FakeEvent(
            sender_id=202,
            chat_id=group_id,
            text="Hello @YueTestBot",
            message_id=307,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="ordinary chatter is ignored",
            message_id=308,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_ai_enabled=True,
        telegram_group_third_party_egress_enabled=True,
        outbound_allowed_classifications="public,personal,third_party",
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )
    group_provider = client.group_provider

    assert client.disconnected
    assert owner_provider.calls == []
    assert group_provider is not None
    assert "AI-powered Telegram assistant" in events[0].replies[0]
    assert "approved for Yue's Google Gemini Paid API pilot" in events[1].replies[0]
    assert "Please read this notice" in events[2].replies[0]
    assert "Your opt-in is active" in events[3].replies[0]
    assert events[4].replies == [group_provider.response]
    assert events[5].replies == [group_provider.response]
    assert "I haven't stored or sent your message" in events[6].replies[0]
    assert events[7].replies == []
    assert len(group_provider.calls) == 2
    assert all(
        call["data_classification"] is DataClassification.GROUP_THIRD_PARTY
        and call["third_party_context_consent"] is True
        for call in group_provider.calls
    )
    assert asyncio.run(database.message_count()) == 4

    async def verify_history_and_origins():
        history = await database.recent_messages(conversation_key=f"group:telegram:{group_id}")
        async with database.connection() as db:
            cursor = await db.execute(
                "SELECT owner_id, chat_id, telegram_user_id, telegram_message_id "
                "FROM telegram_message_origins ORDER BY telegram_message_id"
            )
            origins = [tuple(row) for row in await cursor.fetchall()]
            cursor = await db.execute("SELECT COUNT(*) FROM telegram_chat_members")
            legacy_roster_rows = int((await cursor.fetchone())[0])
        return history, origins, legacy_roster_rows

    history, origins, legacy_roster_rows = asyncio.run(verify_history_and_origins())
    assert legacy_roster_rows == 0
    assert [item["content"] for item in history if item["role"] == "user"] == [
        "Hello @YueTestBot, can you help?",
        "What about this?",
    ]
    assert origins == [
        (200, group_id, participant_id, 305),
        (200, group_id, participant_id, 306),
    ]


def test_group_participant_withdrawal_deletes_entire_group_context(tmp_path) -> None:
    group_id = -300
    participant_id = 201
    events = [
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-approve",
            message_id=401,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=402,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=403,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="@YueTestBot remember this synthetic topic",
            message_id=404,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-stop",
            message_id=405,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_ai_enabled=True,
        telegram_group_third_party_egress_enabled=True,
        outbound_allowed_classifications="public,personal,third_party",
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    client, _provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert "Your opt-in is active for this group." in events[2].replies[0]
    assert "deleted the entire locally stored group transcript" in events[4].replies[0]
    assert asyncio.run(database.message_count()) == 0

    async def is_still_enabled():
        from app.telegram.group_access import TelegramGroupRepository

        return await TelegramGroupRepository(database).participant_enabled(
            owner_id=200,
            group_id=group_id,
            telegram_user_id=participant_id,
            chat_type="supergroup",
            provider_id="google_gemini",
        )

    assert asyncio.run(is_still_enabled()) is False


def test_non_opted_in_group_member_cannot_clear_shared_transcript(tmp_path) -> None:
    group_id = -300
    participant_id = 201
    events = [
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-approve",
            message_id=501,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=502,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=503,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="@YueTestBot keep this synthetic context",
            message_id=504,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=202,
            chat_id=group_id,
            text="/yue-stop",
            message_id=505,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_ai_enabled=True,
        telegram_group_third_party_egress_enabled=True,
        outbound_allowed_classifications="public,personal,third_party",
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    client, _provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert "No opt-in record exists" in events[4].replies[0]
    assert asyncio.run(database.message_count()) == 2
    assert (
        asyncio.run(database.recent_messages(conversation_key=f"group:telegram:{group_id}"))[0][
            "content"
        ]
        == "@YueTestBot keep this synthetic context"
    )


def test_group_admin_revocation_clears_context_and_replies(tmp_path) -> None:
    group_id = -300
    participant_id = 201
    events = [
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-approve",
            message_id=601,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=602,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=603,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="@YueTestBot a synthetic test message",
            message_id=604,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-revoke",
            message_id=605,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_ai_enabled=True,
        telegram_group_third_party_egress_enabled=True,
        outbound_allowed_classifications="public,personal,third_party",
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    client, _provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert "authorization was revoked" in events[4].replies[0]
    assert asyncio.run(database.message_count()) == 0

    async def group_is_disabled():
        from app.telegram.group_access import TelegramGroupRepository

        return not await TelegramGroupRepository(database).is_group_authorized(
            owner_id=200, group_id=group_id, chat_type="supergroup"
        )

    assert asyncio.run(group_is_disabled())


def test_failed_group_withdrawal_cleanup_pauses_other_participants(tmp_path, monkeypatch) -> None:
    from app.telegram.privacy import TelegramPrivacyService

    group_id = -300
    first_participant = 201
    second_participant = 202
    events = [
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-approve",
            message_id=701,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=first_participant,
            chat_id=group_id,
            text="/yue-enable",
            message_id=702,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=first_participant,
            chat_id=group_id,
            text="/yue-enable",
            message_id=703,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=second_participant,
            chat_id=group_id,
            text="/yue-enable",
            message_id=704,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=second_participant,
            chat_id=group_id,
            text="/yue-enable",
            message_id=705,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=first_participant,
            chat_id=group_id,
            text="@YueTestBot first message",
            message_id=706,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=first_participant,
            chat_id=group_id,
            text="/yue-stop",
            message_id=707,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=second_participant,
            chat_id=group_id,
            text="@YueTestBot must pause",
            message_id=708,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_ai_enabled=True,
        telegram_group_third_party_egress_enabled=True,
        outbound_allowed_classifications="public,personal,third_party",
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    original_erase = TelegramPrivacyService.erase_telegram_scope
    erase_calls = 0

    async def fail_withdrawal_erase_once(self, conversation_key):
        nonlocal erase_calls
        erase_calls += 1
        if erase_calls == 2:
            raise RuntimeError("synthetic SQLite cleanup interruption")
        return await original_erase(self, conversation_key)

    monkeypatch.setattr(TelegramPrivacyService, "erase_telegram_scope", fail_withdrawal_erase_once)
    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert owner_provider.calls == []
    assert len(client.group_provider.calls) == 1
    assert "paused" in events[7].replies[0].casefold()
    assert asyncio.run(database.message_count()) == 2

    async def pending_cleanup():
        from app.telegram.group_access import TelegramGroupRepository

        return await TelegramGroupRepository(database).has_pending_cleanup(
            owner_id=200, group_id=group_id
        )

    assert asyncio.run(pending_cleanup()) is True


def test_group_local_validation_uses_mock_without_changing_owner_provider(tmp_path) -> None:
    group_id = -1001001
    participant_id = 201
    events = [
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-approve",
            message_id=1101,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=1102,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=1103,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="@YueTestBot local routing smoke test",
            message_id=1104,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="That fixed reply confirms reply routing too.",
            message_id=1105,
            is_private=False,
            is_group=True,
            is_channel=True,
            reply_to_msg_id=1104,
            reply_target=SimpleNamespace(sender_id=FakeUser.id, chat_id=group_id),
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-stop",
            message_id=1106,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_local_validation=True,
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert owner_provider.closed
    assert owner_provider.provider_id == "google_gemini"
    assert owner_provider.data_boundary == "external"
    assert owner_provider.calls == []
    assert "local-only validation pilot" in events[0].replies[0]
    assert "No group content will be sent to an external AI provider" in events[0].replies[0]
    assert (
        "No group content is sent to Google, Gemini, or another external AI service"
        in (events[1].replies[0])
    )
    assert "local-only validation group" in events[2].replies[0]
    assert "No external AI service receives them" in events[2].replies[0]
    assert client.group_provider.provider_id == "mock"
    assert "Local Mock test successful" in events[3].replies[0]
    assert "no language model was called" in events[3].replies[0]
    assert "Local Mock test successful" in events[4].replies[0]
    assert (
        "Local-only validation does not send group content to external AI services"
        in (events[5].replies[0])
    )

    async def verify_group_data():
        history = await database.recent_messages(
            conversation_key=f"group:telegram:{group_id}",
            include_telegram_user_ids=True,
        )
        return history

    history = asyncio.run(verify_group_data())
    assert history == []


def test_group_ai_is_off_by_default_even_when_legacy_local_flag_is_false(tmp_path) -> None:
    group_id = -1002002
    participant_id = 202
    events = [
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-approve",
            message_id=1201,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-privacy",
            message_id=1202,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=1203,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="@YueTestBot local default isolation check",
            message_id=1204,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_local_validation=False,
        telegram_group_ai_enabled=False,
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert owner_provider.calls == []
    assert "local-only validation pilot" in events[0].replies[0]
    assert "No external AI service receives them" in events[2].replies[0]
    assert client.group_provider.provider_id == "mock"
    assert "Local Mock test successful" in events[3].replies[0]


def test_group_gemini_uses_separate_provider_after_fresh_approval_and_opt_in(tmp_path) -> None:
    from app.telegram.group_access import (
        TELEGRAM_GROUP_LOCAL_NOTICE_VERSION,
        TelegramGroupRepository,
    )

    group_id = -1003003
    participant_id = 203
    events = [
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-status",
            message_id=1301,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-approve",
            message_id=1302,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-status",
            message_id=1303,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="@YueTestBot before fresh consent",
            message_id=1304,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-privacy",
            message_id=1305,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=1306,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="@YueTestBot synthetic external-provider test",
            message_id=1307,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_local_validation=False,
        telegram_group_ai_enabled=True,
        telegram_group_third_party_egress_enabled=True,
        telegram_group_provider="google_gemini",
        outbound_allowed_classifications="public,personal,third_party",
    )
    database = Database(settings.resolved_database_path(), FakeVault())

    async def seed_previous_local_approval() -> None:
        await database.initialize()
        groups = TelegramGroupRepository(database)
        await groups.authorize_group(
            owner_id=200,
            group_id=group_id,
            chat_type="supergroup",
            approved_by_user_id=400,
            notice_version=TELEGRAM_GROUP_LOCAL_NOTICE_VERSION,
        )
        await groups.enable_participant(
            actor_user_id=participant_id,
            owner_id=200,
            group_id=group_id,
            telegram_user_id=participant_id,
            chat_type="supergroup",
            provider_id="mock",
            affirmative=True,
            notice_version=TELEGRAM_GROUP_LOCAL_NOTICE_VERSION,
        )

    asyncio.run(seed_previous_local_approval())
    group_provider = FakeGeminiProvider("Synthetic Gemini group response")
    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
        group_provider=group_provider,
    )

    assert client.disconnected
    assert owner_provider.calls == []
    assert group_provider.closed
    assert client.group_provider_settings.inference_provider == "google_gemini"
    assert "Administrator approval: not active" in events[0].replies[0]
    assert "Individually opted-in participants: 0" in events[0].replies[0]
    assert "Google Gemini Paid API pilot" in events[1].replies[0]
    assert "Administrator approval: active" in events[2].replies[0]
    assert "Individually opted-in participants: 0" in events[2].replies[0]
    assert "I haven't stored or sent your message" in events[3].replies[0]
    assert "Google Gemini Paid API" in events[4].replies[0]
    assert "opt-in is active for this group" in events[5].replies[0]
    assert "Synthetic Gemini group response" in events[6].replies[0]
    assert len(group_provider.calls) == 1
    assert group_provider.calls[0]["data_classification"] is DataClassification.GROUP_THIRD_PARTY
    assert group_provider.calls[0]["third_party_context_consent"] is True


def test_group_gemini_is_blocked_when_third_party_egress_is_not_approved(tmp_path) -> None:
    group_id = -1004004
    participant_id = 204
    events = [
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-approve",
            message_id=1401,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-privacy",
            message_id=1402,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="/yue-enable",
            message_id=1403,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=participant_id,
            chat_id=group_id,
            text="@YueTestBot must remain blocked",
            message_id=1404,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_ai_enabled=True,
        outbound_allowed_classifications="public,personal",
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    group_provider = FakeGeminiProvider("This must never be called")

    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
        group_provider=group_provider,
    )

    assert client.disconnected
    assert owner_provider.calls == []
    assert group_provider.calls == []
    assert "does not permit third-party data" in events[2].replies[0]
    assert "I haven't stored or sent your message" in events[3].replies[0]


def test_group_ai_provider_mismatch_fails_without_fallback(tmp_path) -> None:
    group_id = -1005005
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_group_ids=str(group_id),
        telegram_group_local_validation=False,
        telegram_group_ai_enabled=True,
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    owner_provider = FakeGeminiProvider()
    mismatched_provider = SimpleNamespace(provider_id="mock", data_boundary="local")

    with pytest.raises(RuntimeError, match="will not fall back"):
        _listener(
            settings=settings,
            events=[],
            store=configured_store(owner_id=200),
            database=database,
            provider=owner_provider,
            group_provider=mismatched_provider,
        )

    assert owner_provider.calls == []
    assert owner_provider.closed


def test_owner_can_add_first_guest_dm_live_without_restarting_listener(tmp_path) -> None:
    from app.telegram.access_registry import TelegramAccessRepository

    guest_id = 301
    events = [
        FakeEvent(
            sender_id=200,
            chat_id=200,
            text=f"/yue-add-dm {guest_id}",
            message_id=1801,
        ),
        FakeEvent(
            sender_id=guest_id,
            chat_id=guest_id,
            text="/start",
            message_id=1802,
        ),
    ]
    settings = eligible_settings(
        tmp_path,
        telegram_guest_dm_ai_enabled=True,
        telegram_guest_dm_third_party_egress_enabled=True,
    )
    database = Database(settings.resolved_database_path(), FakeVault())
    asyncio.run(database.initialize())
    asyncio.run(
        database.save_message(
            conversation_key=f"guest:telegram:{guest_id}",
            role="user",
            content="synthetic pre-registry history must not be reused",
        )
    )

    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert "added" in events[0].replies[0]
    assert (
        asyncio.run(database.recent_messages(conversation_key=f"guest:telegram:{guest_id}")) == []
    )
    assert "allowlisted" in events[1].replies[0]
    assert owner_provider.calls == []
    assert asyncio.run(
        TelegramAccessRepository(database).list_ids(owner_id=200, access_type="guest_dm")
    ) == (guest_id,)


def test_owner_can_identify_unallowlisted_group_and_add_it_from_private_chat(tmp_path) -> None:
    from app.telegram.access_registry import TelegramAccessRepository

    group_id = -10077001
    events = [
        FakeEvent(
            sender_id=200,
            chat_id=group_id,
            text="/yue-id",
            message_id=1811,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
        FakeEvent(
            sender_id=200,
            chat_id=200,
            text=f"/yue-add-group {group_id}",
            message_id=1812,
        ),
        FakeEvent(
            sender_id=400,
            chat_id=group_id,
            text="/yue-privacy",
            message_id=1813,
            is_private=False,
            is_group=True,
            is_channel=True,
        ),
    ]
    settings = eligible_settings(tmp_path, telegram_group_ai_enabled=True)
    database = Database(settings.resolved_database_path(), FakeVault())

    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert f"Current Telegram supergroup ID: {group_id}" in events[0].replies[0]
    assert "does not approve the group" in events[1].replies[0]
    assert "AI-powered Telegram assistant" in events[2].replies[0]
    assert owner_provider.calls == []
    assert asyncio.run(
        TelegramAccessRepository(database).list_ids(owner_id=200, access_type="group")
    ) == (group_id,)


def test_owner_removal_revokes_guest_and_blocks_later_updates_live(tmp_path) -> None:
    from app.telegram.access_registry import TelegramAccessRepository
    from app.telegram.consent import TelegramConsentRepository

    guest_id = 303
    settings = eligible_settings(
        tmp_path,
        telegram_allowed_dm_user_ids=str(guest_id),
        telegram_guest_dm_ai_enabled=True,
        telegram_guest_dm_third_party_egress_enabled=True,
    )
    database = Database(settings.resolved_database_path(), FakeVault())

    async def seed_guest_data() -> None:
        await database.initialize()
        consents = TelegramConsentRepository(database)
        await consents.record_consent(
            actor_user_id=guest_id,
            telegram_user_id=guest_id,
            chat_id=guest_id,
            chat_type="private",
            affirmative=True,
            policy_version="guest-local-policy-1",
            notice_version="guest-local-gemini-paid-1",
            source_message_id=1,
        )
        await database.save_message(
            conversation_key=f"guest:telegram:{guest_id}",
            role="user",
            content="synthetic existing guest message",
        )

    asyncio.run(seed_guest_data())
    events = [
        FakeEvent(
            sender_id=200,
            chat_id=200,
            text=f"/yue-remove-dm {guest_id}",
            message_id=1821,
        ),
        FakeEvent(
            sender_id=guest_id,
            chat_id=guest_id,
            text="/start",
            message_id=1822,
        ),
    ]

    client, owner_provider = _listener(
        settings=settings,
        events=events,
        store=configured_store(owner_id=200),
        database=database,
    )

    assert client.disconnected
    assert "now blocked" in events[0].replies[0]
    assert events[1].replies == []
    assert owner_provider.calls == []
    remaining = asyncio.run(database.recent_messages(conversation_key=f"guest:telegram:{guest_id}"))
    assert remaining == []
    assert (
        asyncio.run(
            TelegramAccessRepository(database).list_ids(owner_id=200, access_type="guest_dm")
        )
        == ()
    )

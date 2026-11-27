from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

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


class FakeMessage:
    def __init__(self, message_id: int, text: str = "", *, media=None, date=None) -> None:
        self.id = message_id
        self.message = text
        self.media = media
        self.date = date or (datetime.now(UTC) + timedelta(minutes=1))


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
    ) -> None:
        self.sender_id = sender_id
        self.chat_id = chat_id
        self.raw_text = text
        self.is_private = is_private
        self.out = out
        self.message = FakeMessage(message_id, text, media=media, date=date)
        self.replies: list[str] = []

    async def reply(self, text: str) -> None:
        self.replies.append(text)


class FakeClient:
    def __init__(self, *args, events_to_emit=None, pairing_event=None, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.events_to_emit = events_to_emit or []
        self.pairing_event = pairing_event
        self.handler = None
        self.event_builder = None
        self.disconnected = False

    async def start(self, **kwargs) -> None:
        return None

    async def get_me(self):
        return FakeUser()

    def add_event_handler(self, handler, event) -> None:
        self.handler = handler
        self.event_builder = event
        if self.pairing_event is not None:
            asyncio.create_task(handler(self.pairing_event))

    def remove_event_handler(self, handler) -> None:
        assert handler is self.handler
        self.handler = None

    async def run_until_disconnected(self) -> None:
        assert self.handler is not None
        for event in self.events_to_emit:
            await self.handler(event)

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


def _listener(*, settings, events, store, database, provider=None):
    provider = provider or FakeGeminiProvider()
    clients: list[FakeClient] = []

    def client_factory(*args, **kwargs):
        client = FakeClient(*args, events_to_emit=events, **kwargs)
        clients.append(client)
        return client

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
    assert client.event_builder.kwargs == {"chats": owner_id, "incoming": True}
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

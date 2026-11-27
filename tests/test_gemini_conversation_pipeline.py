from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from google import genai

from app.config import Settings
from app.core.persona import ConversationAudience
from app.core.service import ConversationService
from app.database.connection import Database
from app.inference.gemini import GeminiAdapter
from app.inference.privacy import DataClassification
from tests.helpers import FakeVault

_SYNTHETIC_PROMPT = "In one sentence, explain why sunlight makes the sky look blue."
_SYNTHETIC_RESPONSE = (
    "Air molecules scatter shorter blue wavelengths of sunlight more strongly, "
    "so the sky appears blue."
)
_SYNTHETIC_API_KEY = "synthetic-test-key-never-valid-for-google"


def _test_only_provider_settings() -> dict[str, object]:
    """Return an intentionally synthetic profile used only with a fake SDK client.

    These values are test fixtures, not claims about Google's terms or a real
    authorization to send any conversation data to an external provider.
    """
    return {
        "outbound_provider_name": "google_gemini",
        "outbound_provider_tier": "paid",
        "outbound_provider_boundary": "external",
        "outbound_application_use_case": "professional",
        "outbound_application_use_case_confirmed": True,
        "outbound_data_policy_reviewed": True,
        "outbound_data_policy_url": "https://example.test/synthetic-provider-policy",
        "outbound_data_policy_revision": "synthetic-test-only-v1",
        "outbound_data_policy_valid_until": date.today() + timedelta(days=1),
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
        "outbound_allowed_classifications": "personal,third_party",
    }


class _FakeGeminiModels:
    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []

    async def generate_content(self, **kwargs: object) -> SimpleNamespace:
        self.requests.append(kwargs)
        return SimpleNamespace(text=_SYNTHETIC_RESPONSE)


class _FakeGeminiAio:
    def __init__(self, models: _FakeGeminiModels) -> None:
        self.models = models
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _FakeGeminiClient:
    def __init__(self, models: _FakeGeminiModels) -> None:
        self.aio = _FakeGeminiAio(models)


@pytest.fixture
async def conversation_pipeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Build the real service and adapter, with the Google transport fully replaced."""
    models = _FakeGeminiModels()
    fake_client = _FakeGeminiClient(models)
    client_construction: list[dict[str, object]] = []

    def fake_client_factory(**kwargs: object) -> _FakeGeminiClient:
        # Ensure the adapter receives only the synthetic sentinel, never a real key.
        assert kwargs.get("api_key") == _SYNTHETIC_API_KEY
        client_construction.append(kwargs)
        return fake_client

    # Replace the SDK constructor before GeminiAdapter is created. No Google
    # client or network-capable transport is instantiated by these tests.
    monkeypatch.setattr(genai, "Client", fake_client_factory)

    settings = Settings(
        _env_file=None,
        personality_path=Path(__file__).parents[1] / "personality.md",
        gemini_model="gemini-3.1-flash-lite",
        **_test_only_provider_settings(),
    )
    adapter = GeminiAdapter(
        api_key=_SYNTHETIC_API_KEY,
        model=settings.gemini_model,
        temperature=settings.gemini_temperature,
        settings=settings,
    )
    database = Database(tmp_path / "gemini-conversation-test.sqlite3", FakeVault())
    await database.initialize()
    service = ConversationService(
        settings=settings,
        database=database,
        inference=adapter,
    )

    try:
        yield service, database, models, fake_client, settings, client_construction
    finally:
        await adapter.close()


async def test_synthetic_guest_turn_flows_through_service_and_gemini_adapter(
    conversation_pipeline,
) -> None:
    service, database, models, fake_client, settings, client_construction = conversation_pipeline

    # This is a synthetic consent input for this test only. It is not a Telegram
    # consent record, and the mocked SDK client makes external transmission impossible.
    reply = await service.respond(
        _SYNTHETIC_PROMPT,
        conversation_key="guest:synthetic-pipeline-test",
        audience=ConversationAudience.GUEST_DM,
        third_party_context_consent=True,
    )

    assert reply == _SYNTHETIC_RESPONSE
    assert len(client_construction) == 1
    assert len(models.requests) == 1

    request = models.requests[0]
    assert request["model"] == "gemini-3.1-flash-lite"
    assert request["contents"] == f"Shaurya: {_SYNTHETIC_PROMPT}"

    config = request["config"]
    assert config.system_instruction
    assert "Guest and group communication style" in config.system_instruction
    assert "Owner-private theatrical style" not in config.system_instruction
    assert config.temperature == settings.gemini_temperature
    assert config.max_output_tokens == settings.gemini_max_output_tokens

    assert DataClassification.THIRD_PARTY in (
        service._provider_privacy_profile.allowed_classifications
    )
    assert DataClassification.PERSONAL in (
        service._provider_privacy_profile.allowed_classifications
    )
    history = await database.recent_messages(conversation_key="guest:synthetic-pipeline-test")
    assert [(item["role"], item["content"]) for item in history] == [
        ("user", _SYNTHETIC_PROMPT),
        ("assistant", _SYNTHETIC_RESPONSE),
    ]
    assert not fake_client.aio.closed


async def test_synthetic_owner_private_turn_flows_through_service_and_gemini_adapter(
    conversation_pipeline,
) -> None:
    service, database, models, _, settings, _ = conversation_pipeline
    prompt = "A synthetic owner-private message about a fictional project milestone."

    reply = await service.respond(
        prompt,
        conversation_key="owner:synthetic-private-test",
        audience=ConversationAudience.OWNER_PRIVATE,
    )

    assert reply == _SYNTHETIC_RESPONSE
    assert len(models.requests) == 1
    request = models.requests[0]
    assert request["model"] == "gemini-3.1-flash-lite"
    assert f"Shaurya: {prompt}" in request["contents"]
    assert "BEGIN STORED OWNER-PRIVATE CONVERSATION HISTORY" in request["contents"]
    config = request["config"]
    assert "Owner-private daughter-role style" in config.system_instruction
    assert "Guest and group communication style" not in config.system_instruction
    assert config.max_output_tokens == settings.gemini_max_output_tokens
    history = await database.recent_messages(conversation_key="owner:synthetic-private-test")
    assert [(item["role"], item["content"]) for item in history] == [
        ("user", prompt),
        ("assistant", _SYNTHETIC_RESPONSE),
    ]


async def test_guest_conversation_without_scoped_consent_is_blocked_before_transport(
    conversation_pipeline,
) -> None:
    service, _, models, _, _, _ = conversation_pipeline

    reply = await service.respond(
        _SYNTHETIC_PROMPT,
        conversation_key="guest:synthetic-no-consent-test",
        audience=ConversationAudience.GUEST_DM,
        third_party_context_consent=False,
    )

    assert "haven't sent its content" in reply
    assert models.requests == []


async def test_sensitive_guest_content_is_blocked_even_with_test_consent(
    conversation_pipeline,
) -> None:
    service, _, models, _, _, _ = conversation_pipeline
    synthetic_secret = "This fake test credential is sk-abcdefghijklmnop123456."

    reply = await service.respond(
        synthetic_secret,
        conversation_key="guest:synthetic-sensitive-test",
        audience=ConversationAudience.GUEST_DM,
        third_party_context_consent=True,
    )

    assert "kept it on this device" in reply
    assert "nothing was sent" in reply
    assert models.requests == []


async def test_sensitive_marker_in_prior_context_blocks_adapter_transport(
    conversation_pipeline,
) -> None:
    service, database, models, _, _, _ = conversation_pipeline
    conversation_key = "guest:synthetic-history-sensitive-test"
    await database.save_message(
        conversation_key=conversation_key,
        role="user",
        content="A fake credential for regression testing: sk-abcdefghijklmnop123456",
    )

    reply = await service.respond(
        "Please explain Rayleigh scattering.",
        conversation_key=conversation_key,
        audience=ConversationAudience.GUEST_DM,
        third_party_context_consent=True,
    )

    assert "kept it on this device" in reply
    assert models.requests == []


async def test_owner_private_history_survives_service_recreation_and_is_explained_to_model(
    conversation_pipeline,
) -> None:
    service, database, models, _, settings, _ = conversation_pipeline
    conversation_key = "owner:synthetic-restart-continuity-test"

    first_turn = "We completed the first live Gemini adapter test together."
    await service.respond(
        first_turn,
        conversation_key=conversation_key,
        audience=ConversationAudience.OWNER_PRIVATE,
    )

    # Recreate the service to model a process restart. The same encrypted database
    # remains mounted, just as it does when the CLI is launched again.
    restarted_database = Database(database.path, database.vault)
    await restarted_database.initialize()
    restarted_service = ConversationService(
        settings=settings,
        database=restarted_database,
        inference=service.inference,
    )
    question = "What did we accomplish in the previous application run?"
    await restarted_service.respond(
        question,
        conversation_key=conversation_key,
        audience=ConversationAudience.OWNER_PRIVATE,
    )

    assert len(models.requests) == 2
    request = models.requests[-1]
    assert first_turn in request["contents"]
    assert f"Shaurya: {question}" in request["contents"]
    assert "BEGIN STORED OWNER-PRIVATE CONVERSATION HISTORY" in request["contents"]
    system_instruction = request["config"].system_instruction
    assert "earlier application runs" in system_instruction
    assert "Do not say this is the first connection" in system_instruction
    assert "pre-reset shared history" in system_instruction

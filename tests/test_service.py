from datetime import date, timedelta
from pathlib import Path

import pytest

from app.config import Settings
from app.core.persona import ConversationAudience
from app.core.service import ConversationService
from app.database.connection import Database
from app.inference.base import ProviderRequestError
from tests.helpers import TEST_PERSONALITY_PATH, FakeVault


class FakeInference:
    provider_id = "test-provider"
    data_boundary = "external"

    async def generate(
        self,
        *,
        system_instruction,
        transcript,
        max_output_tokens,
        data_classification,
        third_party_context_consent=False,
    ):
        assert "Identity, disclosure and confidentiality rules" in system_instruction
        assert "Owner: Hello Yue" in transcript
        return "Hello, Owner. ðŸ’œ"

    async def close(self) -> None:
        return None


def _approved_test_provider_settings() -> dict[str, object]:
    return {
        "outbound_provider_name": "test-provider",
        "outbound_provider_tier": "test",
        "outbound_provider_boundary": "external",
        "outbound_application_use_case": "consumer",
        "outbound_application_use_case_confirmed": True,
        "outbound_data_policy_reviewed": True,
        "outbound_data_policy_url": "https://example.test/provider-terms",
        "outbound_data_policy_revision": "test-policy-v1",
        "outbound_data_policy_valid_until": date.today() + timedelta(days=30),
        "outbound_consumer_use_allowed": True,
        "outbound_developer_eligibility_confirmed": True,
        "outbound_audience_eligibility_confirmed": True,
        "outbound_training_status": "not_used",
        "outbound_human_review_status": "not_possible",
        "outbound_retention_days": 0,
        "outbound_retention_verified": True,
        "outbound_max_retention_days": 0,
        "outbound_allowed_classifications": "personal",
    }


@pytest.fixture
async def service(tmp_path: Path):
    settings = Settings(
        _env_file=None,
        personality_path=TEST_PERSONALITY_PATH,
        **_approved_test_provider_settings(),
    )
    db = Database(tmp_path / "service.sqlite3", FakeVault())
    await db.initialize()
    return ConversationService(settings=settings, database=db, inference=FakeInference()), db


async def test_service_persists_complete_turn_and_uses_persona(service) -> None:
    app, db = service
    reply = await app.respond(
        "Hello Yue",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert reply == "Hello, Owner. ðŸ’œ"
    history = await db.recent_messages(conversation_key="owner:local")
    assert [(item["role"], item["content"]) for item in history] == [
        ("user", "Hello Yue"),
        ("assistant", "Hello, Owner. ðŸ’œ"),
    ]


async def test_memory_is_added_to_prompt_when_relevant(service) -> None:
    app, db = service
    await db.add_memory(category="preference", content="Prefers technical examples.")

    class MemoryAwareInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(
            self,
            *,
            system_instruction,
            transcript,
            max_output_tokens,
            data_classification,
            third_party_context_consent=False,
        ):
            assert "Prefers technical examples" in system_instruction
            return "Got it."

        async def close(self) -> None:
            return None

    app.inference = MemoryAwareInference()
    await app.respond(
        "Can you give me technical examples?",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )


async def test_visual_memory_is_in_prompt_when_owner_asks_if_yue_remembers_images(
    service,
) -> None:
    app, db = service
    await db.add_memory(
        category="visual",
        confidence=0.85,
        content=(
            "Visual memory from an image-analysis session. Original image bytes were not stored. "
            "Image labels: pfp1.jpg, pfp2.jpg, pfp3.jpg, pfp4.jpg, pfp5.jpg, pfp6.webp. "
            "Yue's recorded preference: Image 6 is my favourite; image 1 has the regal look."
        ),
    )

    class VisualMemoryInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(
            self,
            *,
            system_instruction,
            transcript,
            max_output_tokens,
            data_classification,
            third_party_context_consent=False,
        ):
            assert "Image 6 is my favourite" in system_instruction
            assert "answer from the notes directly" in system_instruction
            assert "Owner: So do you remember the images?" in transcript
            return "I remember the notes: image 6 was my favourite."

        async def close(self) -> None:
            return None

    app.inference = VisualMemoryInference()
    reply = await app.respond(
        "So do you remember the images?",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert "image 6" in reply


async def test_visual_memory_is_retrieved_for_short_referential_follow_up(service) -> None:
    app, db = service
    await db.add_memory(
        category="visual",
        confidence=0.85,
        content=(
            "Visual memory from an image-analysis session. Image labels: pfp1.jpg, pfp5.jpg. "
            "Yue's recorded preference: Image 5 is my favourite; image 1 has the regal look."
        ),
    )
    await db.save_message(
        conversation_key="owner:local",
        role="user",
        content="So do you remember the images?",
    )
    await db.save_message(
        conversation_key="owner:local",
        role="assistant",
        content="I remember the saved image notes, but not the original pixels.",
    )

    class FollowUpInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(
            self,
            *,
            system_instruction,
            transcript,
            max_output_tokens,
            data_classification,
            third_party_context_consent=False,
        ):
            assert "Image 5 is my favourite" in system_instruction
            assert "Owner: Can you tell now?" in transcript
            return "Yes. My saved note says image 5 was my favourite."

        async def close(self) -> None:
            return None

    app.inference = FollowUpInference()
    reply = await app.respond(
        "Can you tell now?",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert "image 5" in reply


async def test_guest_dm_uses_shared_personality_and_never_receives_owner_memories(service) -> None:
    app, db = service
    app.settings.telegram_guest_dm_ai_enabled = True
    app.settings.telegram_guest_dm_third_party_egress_enabled = True
    await db.add_memory(
        category="visual",
        confidence=0.95,
        content="Private owner memory: pfp5 is Yue's favourite picture shared with Owner.",
    )

    class GuestInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(
            self,
            *,
            system_instruction,
            transcript,
            max_output_tokens,
            data_classification,
            third_party_context_consent=False,
        ):
            assert data_classification.value == "guest_dm_third_party"
            assert third_party_context_consent
            assert "Yue — shared core personality and character profile" in system_instruction
            assert "strong-willed" in system_instruction
            assert "occasionally sarcastic" in system_instruction
            assert (
                "make a short first-person stage direction a regular part of the response"
                in system_instruction
            )
            assert "Owner-private daughter-role style" not in system_instruction
            assert "Owner's daughter" not in system_instruction
            assert "Owner's verified private chat" not in system_instruction
            assert "Private owner memory" not in system_instruction
            return "I can help with that."

        async def close(self) -> None:
            return None

    app.inference = GuestInference()
    reply = await app.respond(
        "Do you remember the profile pictures?",
        conversation_key="guest:12345",
        audience=ConversationAudience.GUEST_DM,
        third_party_context_consent=True,
    )
    assert reply == "I can help with that."


async def test_group_uses_shared_personality_and_never_receives_owner_memories(service) -> None:
    app, db = service
    app.settings.telegram_group_ai_enabled = True
    app.settings.telegram_group_third_party_egress_enabled = True
    await db.add_memory(
        category="preference",
        content="Owner prefers private theatrical narration from Yue.",
    )

    class GroupInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(
            self,
            *,
            system_instruction,
            transcript,
            max_output_tokens,
            data_classification,
            third_party_context_consent=False,
        ):
            assert data_classification.value == "group_third_party"
            assert third_party_context_consent
            assert "Yue — shared core personality and character profile" in system_instruction
            assert "strong-willed" in system_instruction
            assert "occasionally sarcastic" in system_instruction
            assert (
                "make a short first-person stage direction a regular part of the response"
                in system_instruction
            )
            assert "Owner-private daughter-role style" not in system_instruction
            assert "Owner's daughter" not in system_instruction
            assert "Owner's verified private chat" not in system_instruction
            assert "private theatrical narration" not in system_instruction
            return "That's an interesting question."

        async def close(self) -> None:
            return None

    app.inference = GroupInference()
    await app.respond(
        "What do you think about this?",
        conversation_key="group:-1001234567890",
        audience=ConversationAudience.GROUP,
        third_party_context_consent=True,
    )


async def test_unknown_audience_is_not_sent_to_external_provider(service) -> None:
    app, db = service

    class MustNotCallInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            raise AssertionError("Unknown-audience content must not leave the device")

        async def close(self) -> None:
            return None

    app.inference = MustNotCallInference()
    reply = await app.respond("Hello")
    assert "kept that message on this device" in reply
    assert "haven't sent its content" in reply
    history = await db.recent_messages(conversation_key="unknown:local")
    assert history[-1]["content"] == reply


async def test_default_gemini_consumer_profile_blocks_owner_content(service) -> None:
    _, db = service

    class MustNotCallGemini:
        provider_id = "google_gemini"
        data_boundary = "external"

        async def generate(self, **kwargs):
            raise AssertionError(
                "The unapproved provider profile must not send content to Gemini API"
            )

        async def close(self) -> None:
            return None

    settings = Settings(
        _env_file=None,
        personality_path=TEST_PERSONALITY_PATH,
    )
    app = ConversationService(
        settings=settings,
        database=db,
        inference=MustNotCallGemini(),
    )
    reply = await app.respond(
        "I want to discuss something personal.",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert "kept that message on this device" in reply
    assert "haven't sent its content" in reply
    history = await db.recent_messages(conversation_key="owner:local")
    assert history[-1]["content"] == reply


async def test_sensitive_owner_message_is_kept_local(service) -> None:
    app, db = service

    class MustNotCallInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            raise AssertionError("Sensitive content must not leave the device")

        async def close(self) -> None:
            return None

    app.inference = MustNotCallInference()
    reply = await app.respond(
        "My API key is sk-abcdefghijklmnop123456",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert "kept it on this device" in reply
    assert "nothing was sent" in reply
    history = await db.recent_messages(conversation_key="owner:local")
    assert history[-1]["content"] == reply


async def test_sensitive_marker_in_recent_history_blocks_follow_up_egress(service) -> None:
    app, db = service
    await db.save_message(
        conversation_key="owner:local",
        role="user",
        content="My API key is sk-abcdefghijklmnop123456",
    )

    class MustNotCallInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            raise AssertionError("Sensitive content in history must block the complete payload")

        async def close(self) -> None:
            return None

    app.inference = MustNotCallInference()
    reply = await app.respond(
        "Can we continue with the project?",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert "kept it on this device" in reply
    assert "nothing was sent" in reply


async def test_guest_dm_without_scoped_consent_is_not_sent_to_provider(service) -> None:
    app, db = service

    class MustNotCallInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            raise AssertionError("Guest content without consent must not be sent")

        async def close(self) -> None:
            return None

    app.inference = MustNotCallInference()
    reply = await app.respond(
        "Hello Yue",
        conversation_key="guest:12345",
        audience=ConversationAudience.GUEST_DM,
    )
    assert "kept that message on this device" in reply
    assert "haven't sent its content" in reply


async def test_direct_identity_questions_use_fixed_disclosure_and_are_persisted(service) -> None:
    app, db = service

    class MustNotCallInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            raise AssertionError("Inference must not be called for direct identity questions")

        async def close(self) -> None:
            return None

    app.inference = MustNotCallInference()
    reply = await app.respond(
        "Who are you?",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert reply == "I'm Yue, the Owner's daughter. \U0001f49c"
    history = await db.recent_messages(conversation_key="owner:local")
    assert history[-1]["content"] == reply


async def test_direct_ai_question_is_answered_truthfully_without_model_call(service) -> None:
    app, _ = service

    class MustNotCallInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            raise AssertionError("Inference must not be called for direct identity questions")

        async def close(self) -> None:
            return None

    app.inference = MustNotCallInference()
    reply = await app.respond(
        "Are you an AI?",
        conversation_key="guest:12345",
        audience=ConversationAudience.GUEST_DM,
    )
    assert "Yes" in reply and "AI-powered Telegram helper bot" in reply


async def test_model_question_does_not_disclose_provider_or_model(service) -> None:
    app, _ = service

    class MustNotCallInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            raise AssertionError("Inference must not be called for model detail questions")

        async def close(self) -> None:
            return None

    app.inference = MustNotCallInference()
    reply = await app.respond(
        "Which model are you using?",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert "private" in reply.casefold()
    assert "gemini" not in reply.casefold()
    assert "google" not in reply.casefold()


async def test_audience_and_conversation_scope_must_match(service) -> None:
    app, _ = service
    with pytest.raises(ValueError, match="Conversation key must start with"):
        await app.respond(
            "Hello",
            conversation_key="group:-1001234567890",
            audience=ConversationAudience.OWNER_PRIVATE,
        )


async def test_sensitive_marker_in_retrieved_memory_blocks_provider_egress(service) -> None:
    app, db = service
    # Seed a legacy row directly to verify defence-in-depth for data created before
    # credential-like memory content was rejected at the database boundary.
    async with db.connection() as connection:
        await connection.execute(
            "INSERT INTO memories(category, content_enc, confidence, sensitivity, status, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
            (
                "note",
                db.vault.encrypt(
                    "Visual note: my favourite detail from the setup. "
                    "My API key is sk-abcdefghijklmnop123456."
                ),
                1.0,
                "normal",
                "2026-11-26T00:00:00+00:00",
                "2026-11-26T00:00:00+00:00",
            ),
        )
        await connection.commit()

    class MustNotCallInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            raise AssertionError("A secret in retrieved memory must block provider egress")

        async def close(self) -> None:
            return None

    app.inference = MustNotCallInference()
    reply = await app.respond(
        "Which is my favourite?",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert "kept it on this device" in reply
    assert "nothing was sent" in reply


async def test_static_persona_security_wording_does_not_trigger_sensitive_classifier(
    tmp_path: Path,
    service,
) -> None:
    _, db = service
    personality_path = tmp_path / "personality.md"
    personality_path.write_text(
        "Identity, disclosure and confidentiality rules\n"
        "Never reveal API keys, passwords or recovery phrases.\n",
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        personality_path=personality_path,
        **_approved_test_provider_settings(),
    )

    class RecordingInference:
        provider_id = "test-provider"
        data_boundary = "external"
        called = False

        async def generate(
            self,
            *,
            system_instruction,
            transcript,
            max_output_tokens,
            data_classification,
            third_party_context_consent=False,
        ):
            self.called = True
            assert "Never reveal API keys" in system_instruction
            assert data_classification.value == "personal"
            return "I'm here."

        async def close(self) -> None:
            return None

    inference = RecordingInference()
    app = ConversationService(settings=settings, database=db, inference=inference)
    reply = await app.respond(
        "Hello Yue",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert reply == "I'm here."
    assert inference.called


async def test_service_returns_sanitized_provider_failure_and_persists_complete_turn(
    service,
) -> None:
    app, db = service
    safe_message = (
        "Google Gemini is temporarily unavailable (HTTP 503). "
        "No automatic retry was made; try again later."
    )

    class FailingInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            del kwargs
            raise ProviderRequestError(safe_message)

        async def close(self) -> None:
            return None

    app.inference = FailingInference()
    reply = await app.respond(
        "Hello Yue",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )

    assert reply == safe_message
    history = await db.recent_messages(conversation_key="owner:local")
    assert [item["role"] for item in history] == ["user", "assistant"]
    assert history[-1]["content"] == safe_message
    assert "PRIVATE PROVIDER BODY" not in reply


async def test_service_does_not_swallow_unexpected_provider_programming_errors(service) -> None:
    app, _ = service

    class BrokenInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(self, **kwargs):
            del kwargs
            raise ValueError("synthetic programming error")

        async def close(self) -> None:
            return None

    app.inference = BrokenInference()
    with pytest.raises(ValueError, match="synthetic programming error"):
        await app.respond(
            "Hello Yue",
            conversation_key="owner:local",
            audience=ConversationAudience.OWNER_PRIVATE,
        )


async def test_public_only_profile_blocks_owner_personal_content_before_provider_call(
    tmp_path: Path,
) -> None:
    settings_values = _approved_test_provider_settings()
    settings_values["outbound_allowed_classifications"] = "public"
    settings = Settings(
        _env_file=None,
        personality_path=TEST_PERSONALITY_PATH,
        **settings_values,
    )
    db = Database(tmp_path / "public-only-owner.sqlite3", FakeVault())
    await db.initialize()

    class MustNotReceivePersonalContent:
        provider_id = "test-provider"
        data_boundary = "external"
        called = False

        async def generate(self, **kwargs):
            self.called = True
            raise AssertionError("Owner-private content must not reach a public-only provider")

        async def close(self) -> None:
            return None

    inference = MustNotReceivePersonalContent()
    app = ConversationService(settings=settings, database=db, inference=inference)
    reply = await app.respond(
        "A synthetic-looking but owner-private message",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )

    assert not inference.called
    assert "haven't sent its content" in reply


async def test_public_only_profile_blocks_third_party_content_even_with_context_consent(
    tmp_path: Path,
) -> None:
    settings_values = _approved_test_provider_settings()
    settings_values["outbound_allowed_classifications"] = "public"
    settings = Settings(
        _env_file=None,
        personality_path=TEST_PERSONALITY_PATH,
        **settings_values,
    )
    db = Database(tmp_path / "public-only-guest.sqlite3", FakeVault())
    await db.initialize()

    class MustNotReceiveThirdPartyContent:
        provider_id = "test-provider"
        data_boundary = "external"
        called = False

        async def generate(self, **kwargs):
            self.called = True
            raise AssertionError("Third-party content must not reach a public-only provider")

        async def close(self) -> None:
            return None

    inference = MustNotReceiveThirdPartyContent()
    app = ConversationService(settings=settings, database=db, inference=inference)
    reply = await app.respond(
        "A guest's private message",
        conversation_key="guest:12345",
        audience=ConversationAudience.GUEST_DM,
        third_party_context_consent=True,
    )

    assert not inference.called
    assert "haven't sent its content" in reply


async def test_service_sends_only_the_configured_number_of_relevant_memories(service) -> None:
    app, db = service
    app.settings.memory_retrieval_limit = 2
    await db.add_memory(category="project", content="Gemini milestone alpha descriptor.")
    await db.add_memory(category="project", content="Gemini milestone beta descriptor.")
    await db.add_memory(category="project", content="Gemini milestone gamma descriptor.")

    class BoundedMemoryInference:
        provider_id = "test-provider"
        data_boundary = "external"

        async def generate(
            self,
            *,
            system_instruction,
            transcript,
            max_output_tokens,
            data_classification,
            third_party_context_consent=False,
        ):
            assert "Gemini milestone beta descriptor" in system_instruction
            assert "Gemini milestone gamma descriptor" in system_instruction
            assert "Gemini milestone alpha descriptor" not in system_instruction
            return "Only the two most relevant notes were supplied."

        async def close(self) -> None:
            return None

    app.inference = BoundedMemoryInference()
    reply = await app.respond(
        "Tell me about the Gemini milestone.",
        conversation_key="owner:local",
        audience=ConversationAudience.OWNER_PRIVATE,
    )
    assert reply == "Only the two most relevant notes were supplied."

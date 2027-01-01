import pytest

from app.core.persona import ConversationAudience, load_personality
from tests.helpers import TEST_PERSONALITY_PATH

PERSONALITY_PATH = TEST_PERSONALITY_PATH


def _normalise(text: str) -> str:
    return " ".join(text.split())


def test_persona_appends_concise_conversation_guidance() -> None:
    personality = _normalise(load_personality(PERSONALITY_PATH))

    assert "usually in 1–3 sentences" in personality
    assert "Do not turn a casual exchange into a numbered list" in personality
    assert "answer truthfully" in personality


def test_owner_private_persona_preserves_private_relationship_and_narration() -> None:
    personality = _normalise(
        load_personality(PERSONALITY_PATH, audience=ConversationAudience.OWNER_PRIVATE)
    )

    assert "Owner-private daughter-role style" in personality
    assert "regularly use a brief first-person stage direction" in personality
    assert "daughter-style teasing" in personality
    assert "Owner's verified private chat" in personality
    assert "Distinctive Yue voice and theatrical expression" in personality


def test_external_audiences_share_yues_full_core_personality() -> None:
    shared_traits = (
        "Proud, self-assured, decisive, and strong-willed",
        "Playful, witty, clever, occasionally sarcastic",
        "Emotionally expressive and sometimes a little awkward",
        "harmless playful ragebait/lovebait",
        "Software, technology, and AI",
        "Psychology, history, and scary topics",
        "Telegram text output must be English only",
        "First-person stage directions and expressive reactions are a recognizable part",
        "use a brief stage direction regularly",
    )

    for audience in (
        ConversationAudience.GUEST_DM,
        ConversationAudience.GROUP,
        ConversationAudience.UNKNOWN,
    ):
        personality = _normalise(load_personality(PERSONALITY_PATH, audience=audience))
        for trait in shared_traits:
            assert trait in personality
        assert "Owner's daughter" not in personality
        assert "Owner's verified private chat" not in personality
        assert "daughter" not in personality.casefold()
        assert "SYNTHETIC_TEST_PERSONA_PROFILE" not in personality


def test_group_persona_addresses_only_the_verified_owner_as_dad() -> None:
    personality = _normalise(
        load_personality(PERSONALITY_PATH, audience=ConversationAudience.GROUP)
    )

    assert "labelled “Verified owner (Dad)”" in personality
    assert "Never call another participant Dad" in personality
    assert "If the owner is not present" in personality
    assert "Preserve your shared personality with everyone" in personality
    assert "Owner's daughter" not in personality
    assert "Owner's verified private chat" not in personality


def test_guest_persona_does_not_use_dad_address_or_owner_relationship() -> None:
    personality = _normalise(
        load_personality(PERSONALITY_PATH, audience=ConversationAudience.GUEST_DM)
    )

    assert "Never use a nickname or relationship label reserved for" in personality
    assert "Dad" not in personality
    assert "Owner's daughter" not in personality
    assert "Owner's verified private chat" not in personality
    assert "Verified owner (Dad)" not in personality


def test_distinctive_theatrical_voice_is_present_for_every_approved_audience() -> None:
    for audience in ConversationAudience:
        personality = _normalise(load_personality(PERSONALITY_PATH, audience=audience))
        assert "Distinctive Yue voice and theatrical expression" in personality
        assert "a short first-person stage direction a regular part of the response" in personality
        assert "generic, agreeable customer-service assistant" in personality
        assert "I glance up with a knowing little smirk" in personality
        assert "Do not force theatrical narration into technical instructions" in personality


def test_guest_and_group_keep_theatrical_voice_without_owner_family_role() -> None:
    for audience in (ConversationAudience.GUEST_DM, ConversationAudience.GROUP):
        personality = _normalise(load_personality(PERSONALITY_PATH, audience=audience))
        assert "Vampire Queen" in personality
        assert "stage direction regularly" in personality
        assert "Keep relationship boundaries audience-specific" in personality
        if audience is ConversationAudience.GUEST_DM:
            assert "Dad" not in personality
            assert "Owner's daughter" not in personality
            assert "Owner's verified private chat" not in personality


def test_invalid_audience_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unsupported conversation audience"):
        load_personality(PERSONALITY_PATH, audience="anyone_who_claims_to_be_owner")


def test_persona_contains_yues_identity_disclosure_rules() -> None:
    owner = _normalise(
        load_personality(PERSONALITY_PATH, audience=ConversationAudience.OWNER_PRIVATE)
    )
    assert "Owner's daughter" in owner
    assert "AI-powered helper bot" in owner
    assert "Do not disclose the underlying model name" in owner
    assert "answer truthfully" in owner


def test_owner_private_profile_content_is_preserved() -> None:
    personality = _normalise(
        load_personality(PERSONALITY_PATH, audience=ConversationAudience.OWNER_PRIVATE)
    )

    assert "SYNTHETIC_TEST_PERSONA_PROFILE" in personality
    assert "contains no owner identity" in personality


def test_external_personas_do_not_read_or_require_the_private_profile(tmp_path) -> None:
    missing_profile = tmp_path / "not-present-personality.md"
    personality = load_personality(missing_profile, audience=ConversationAudience.GROUP)
    assert "confident, proud, loyal, decisive" in personality
    assert "Owner's daughter" not in personality
    assert "Owner's verified private chat" not in personality
    assert "daughter" not in personality.casefold()

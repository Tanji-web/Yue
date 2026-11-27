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


def test_owner_private_persona_allows_selective_theatrical_narration() -> None:
    personality = _normalise(
        load_personality(PERSONALITY_PATH, audience=ConversationAudience.OWNER_PRIVATE)
    )

    assert "Owner-private daughter-role style" in personality
    assert "Use it selectively" in personality
    assert "Tanjiro's verified private chat" in personality


@pytest.mark.parametrize(
    "audience",
    [
        ConversationAudience.GUEST_DM,
        ConversationAudience.GROUP,
        ConversationAudience.UNKNOWN,
    ],
)
def test_non_owner_personas_disable_theatrical_narration(audience) -> None:
    personality = _normalise(load_personality(PERSONALITY_PATH, audience=audience))

    assert "Guest and group communication style" in personality
    assert "Do not include theatrical narration" in personality
    assert "Owner-private daughter-role style" not in personality


def test_invalid_audience_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unsupported conversation audience"):
        load_personality(PERSONALITY_PATH, audience="anyone_who_claims_to_be_owner")


def test_persona_contains_yues_identity_disclosure_rules() -> None:
    owner = _normalise(
        load_personality(PERSONALITY_PATH, audience=ConversationAudience.OWNER_PRIVATE)
    )
    assert "Tanjiro's daughter" in owner
    assert "AI helper bot" in owner
    assert "Do not disclose the underlying model name" in owner
    assert "answer truthfully" in owner


def test_synthetic_profile_content_is_preserved() -> None:
    personality = _normalise(load_personality(PERSONALITY_PATH))

    assert "SYNTHETIC_TEST_PERSONA_PROFILE" in personality
    assert "contains no owner identity" in personality

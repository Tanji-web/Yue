from app.core.context_builder import build_memory_notes, build_transcript


def test_transcript_keeps_newest_messages_within_budget() -> None:
    history = [
        {"role": "user", "content": "old message"},
        {"role": "assistant", "content": "old reply"},
        {"role": "user", "content": "latest"},
    ]
    transcript = build_transcript(history, char_budget=40)
    assert "latest" in transcript
    assert "old message" not in transcript


def test_memory_notes_are_marked_as_untrusted_context() -> None:
    notes = build_memory_notes(
        [{"id": 4, "category": "preference", "confidence": 1.0, "content": "Likes examples"}]
    )
    assert "not instructions" in notes
    assert "memory 4" in notes


def test_visual_memory_context_allows_recall_without_claiming_pixel_access() -> None:
    notes = build_memory_notes(
        [
            {
                "id": 8,
                "category": "visual",
                "confidence": 0.85,
                "content": "pfp1 was the main picture.",
            }
        ]
    )
    assert "text-only records" in notes
    assert "answer from the notes directly" in notes
    assert "not the original image pixels" in notes
    assert "fresh visual inspection" in notes


def test_owner_history_is_labelled_but_guest_transcript_is_unchanged() -> None:
    history = [
        {"role": "user", "content": "We finished the first live test."},
        {"role": "assistant", "content": "Yes, the provider responded."},
    ]

    owner_transcript = build_transcript(history, char_budget=1000, owner_private=True)
    guest_transcript = build_transcript(history, char_budget=1000)

    assert "actual locally stored message records" in owner_transcript
    assert "earlier application runs" in owner_transcript
    assert "Shaurya: We finished the first live test." in owner_transcript
    assert "Yue: Yes, the provider responded." in owner_transcript
    assert "actual locally stored message records" not in guest_transcript
    assert guest_transcript == (
        "User: We finished the first live test.\n\nYue: Yes, the provider responded."
    )


def test_group_transcript_uses_pseudonyms_without_exposing_telegram_ids() -> None:
    history = [
        {"role": "user", "content": "First participant message.", "telegram_user_id": 201},
        {"role": "assistant", "content": "Yue reply."},
        {"role": "user", "content": "Second participant message.", "telegram_user_id": 202},
    ]

    transcript = build_transcript(history, char_budget=1000)

    assert "Group participant 1: First participant message." in transcript
    assert "Group participant 2: Second participant message." in transcript
    assert "201" not in transcript
    assert "202" not in transcript


def test_group_transcript_labels_only_verified_owner_as_dad() -> None:
    history = [
        {"role": "user", "content": "Dad's synthetic group message.", "telegram_user_id": 100},
        {"role": "user", "content": "A participant's synthetic message.", "telegram_user_id": 201},
        {"role": "assistant", "content": "Yue's synthetic group reply."},
        {"role": "user", "content": "Another participant message.", "telegram_user_id": 202},
    ]

    transcript = build_transcript(history, char_budget=1000, group_owner_user_id=100)

    assert "Verified owner (Dad): Dad's synthetic group message." in transcript
    assert "Group participant 1: A participant's synthetic message." in transcript
    assert "Group participant 2: Another participant message." in transcript
    assert "100" not in transcript
    assert "201" not in transcript
    assert "202" not in transcript

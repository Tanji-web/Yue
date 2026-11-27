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
        "Shaurya: We finished the first live test.\n\nYue: Yes, the provider responded."
    )

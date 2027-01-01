from pathlib import Path

import pytest

from app.core.context_builder import build_memory_notes
from app.database.connection import Database
from tests.helpers import FakeVault


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "memory-lifecycle.sqlite3", FakeVault())
    await db.initialize()
    return db


async def test_memory_update_changes_the_existing_record_without_creating_another(
    database: Database,
) -> None:
    memory_id = await database.add_memory(
        category="project", content="Yue is testing a temporary project milestone."
    )

    assert await database.update_memory(
        memory_id,
        category="project",
        content="Yue completed the verified text conversation milestone.",
    )

    memories = await database.list_memories()
    assert len(memories) == 1
    assert memories[0]["id"] == memory_id
    assert memories[0]["content"] == "Yue completed the verified text conversation milestone."
    assert await database.memory_count() == 1


async def test_duplicate_detection_ignores_case_and_repeated_whitespace(
    database: Database,
) -> None:
    memory_id = await database.add_memory(
        category="project", content="Yue completed the text model milestone."
    )

    duplicate_id = await database.find_duplicate_memory(
        category="PROJECT", content="  YUE   COMPLETED THE TEXT MODEL MILESTONE.  "
    )

    assert duplicate_id == memory_id
    assert await database.memory_count() == 1


async def test_update_rejects_creating_a_duplicate_of_another_active_memory(
    database: Database,
) -> None:
    first_id = await database.add_memory(category="note", content="Prefers concise answers.")
    second_id = await database.add_memory(category="note", content="Prefers detailed answers.")

    with pytest.raises(ValueError, match="already exists"):
        await database.update_memory(
            second_id,
            category="note",
            content="Prefers concise answers.",
        )

    memories = await database.list_memories()
    assert len(memories) == 2
    assert {item["id"] for item in memories} == {first_id, second_id}


async def test_forget_hard_deletes_the_active_record_and_provenance_links(
    database: Database,
) -> None:
    memory_id = await database.add_memory(category="project", content="A local project note.")
    async with database.connection() as db:
        await db.execute(
            "INSERT INTO memory_sources(memory_id, conversation_key, created_at) VALUES (?, ?, ?)",
            (memory_id, "owner:telegram", "2026-11-26T00:00:00+00:00"),
        )
        await db.commit()

    assert await database.forget_memory(memory_id)
    assert not await database.forget_memory(memory_id)
    assert await database.list_memories() == []
    assert await database.memory_count() == 0

    async with database.connection() as db:
        cursor = await db.execute("SELECT COUNT(*) FROM memories WHERE id = ?", (memory_id,))
        assert int((await cursor.fetchone())[0]) == 0
        cursor = await db.execute(
            "SELECT COUNT(*) FROM memory_sources WHERE memory_id = ?", (memory_id,)
        )
        assert int((await cursor.fetchone())[0]) == 0


@pytest.mark.parametrize(
    "content",
    [
        "GEMINI_API_KEY=AIzaSyExampleCredentialValueThatMustNeverPersist123456",
        "GEMINI_API_KEY=NotARealButLongSecretValue123456",
        "password=correct-horse-battery-staple",
        "Telegram bot token 123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        "-----BEGIN PRIVATE KEY-----",
    ],
)
async def test_credential_like_values_are_never_saved_even_as_sensitive_memory(
    database: Database, content: str
) -> None:
    with pytest.raises(ValueError, match="cannot be saved as memories"):
        await database.add_memory(category="note", content=content, sensitivity="sensitive")
    assert await database.memory_count() == 0


async def test_sensitive_personal_content_requires_explicit_local_only_storage(
    database: Database,
) -> None:
    content = "My diagnosis is migraine and this is private health information."
    with pytest.raises(ValueError, match="remember-sensitive"):
        await database.add_memory(category="fact", content=content)

    memory_id = await database.add_memory(category="fact", content=content, sensitivity="sensitive")
    listed = await database.list_memories()
    assert listed[0]["id"] == memory_id
    assert listed[0]["sensitivity"] == "sensitive"
    assert await database.retrieve_memories("diagnosis migraine health") == []


async def test_sensitive_memory_remains_local_only_when_corrected(database: Database) -> None:
    memory_id = await database.add_memory(
        category="fact",
        content="My diagnosis is migraine.",
        sensitivity="sensitive",
    )

    assert await database.update_memory(
        memory_id,
        category="fact",
        content="My diagnosis is migraine; the detail was confirmed by my doctor.",
    )
    memory = (await database.list_memories())[0]
    assert memory["sensitivity"] == "sensitive"
    assert await database.retrieve_memories("doctor diagnosis migraine") == []


async def test_normal_memory_cannot_be_updated_with_sensitive_content(database: Database) -> None:
    memory_id = await database.add_memory(category="note", content="Likes practical examples.")

    with pytest.raises(ValueError, match="remember-sensitive"):
        await database.update_memory(
            memory_id,
            category="note",
            content="My diagnosis is migraine.",
        )

    assert (await database.list_memories())[0]["content"] == "Likes practical examples."


async def test_retrieval_ranks_specific_project_memory_over_unrelated_notes(
    database: Database,
) -> None:
    relevant_id = await database.add_memory(
        category="project",
        content=(
            "Yue completed the first live Gemini text inference milestone and verified "
            "multi-turn owner-private conversation continuity."
        ),
    )
    await database.add_memory(
        category="preference", content="Prefers detailed explanations with practical examples."
    )
    await database.add_memory(
        category="event", content="Attended a Garba celebration with friends."
    )

    results = await database.retrieve_memories(
        "What technical milestone did Yue complete with Gemini text inference?", limit=2
    )

    assert results
    assert results[0]["id"] == relevant_id
    assert all("Garba celebration" not in item["content"] for item in results)


async def test_retrieval_returns_no_memories_for_stopword_only_or_unrelated_queries(
    database: Database,
) -> None:
    await database.add_memory(category="project", content="Yue completed Gemini integration.")

    assert await database.retrieve_memories("What did we do earlier?") == []
    assert await database.retrieve_memories("Which mango should I buy?") == []


async def test_retrieval_respects_requested_limit(database: Database) -> None:
    for index in range(4):
        await database.add_memory(
            category="project",
            content=f"Yue Gemini project milestone verification number {index}.",
        )

    results = await database.retrieve_memories("Yue Gemini project milestone", limit=2)
    assert len(results) == 2


async def test_sensitive_memory_is_not_added_to_memory_notes(database: Database) -> None:
    await database.add_memory(
        category="fact",
        content="My diagnosis is migraine.",
        sensitivity="sensitive",
    )
    await database.add_memory(
        category="project", content="Yue completed the Gemini integration milestone."
    )
    selected = await database.retrieve_memories("Yue Gemini integration milestone")

    notes = build_memory_notes(selected, char_budget=3000)
    assert "Gemini integration milestone" in notes
    assert "diagnosis" not in notes


def test_memory_notes_obey_their_character_budget() -> None:
    memories = [
        {"id": index, "category": "note", "confidence": 1.0, "content": "x" * 1800}
        for index in range(1, 6)
    ]

    notes = build_memory_notes(memories, char_budget=3000)

    assert notes
    assert len(notes) <= 3000
    assert "<memory_notes>" in notes
    assert "</memory_notes>" in notes


def test_memory_notes_do_not_emit_an_empty_wrapper_when_nothing_fits() -> None:
    notes = build_memory_notes(
        [{"id": 1, "category": "visual", "confidence": 1.0, "content": "short"}],
        char_budget=64,
    )
    assert notes == ""


def test_transcript_never_exceeds_zero_character_budget() -> None:
    from app.core.context_builder import build_transcript

    assert (
        build_transcript(
            [{"role": "user", "content": "A message that should not be emitted."}],
            char_budget=0,
        )
        == ""
    )

from pathlib import Path

import pytest

from app.database.connection import Database
from app.inference.image_input import build_visual_memory_note
from tests.helpers import FakeVault


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "visual-memory.sqlite3", FakeVault())
    await db.initialize()
    return db


def test_visual_memory_keeps_filenames_but_not_absolute_paths() -> None:
    note = build_visual_memory_note(
        paths=[
            Path("C:/Users/TestUser/Pictures/pfp1.jpg"),
            Path("D:/Yue Data/pfp6.webp"),
        ],
        prompt="Which one feels most like Yue?",
        analysis="Image 1 looks regal; image 6 has a teasing expression.",
    )

    assert "pfp1.jpg" in note
    assert "pfp6.webp" in note
    assert "C:/Users" not in note
    assert "D:/Yue Data" not in note
    assert "Original image bytes were not stored" in note
    assert "Image 1 looks regal" in note


def test_visual_memory_is_bounded() -> None:
    note = build_visual_memory_note(
        paths=[Path(f"image-{index}.jpg") for index in range(6)],
        prompt="compare " * 200,
        analysis="visual detail " * 500,
    )

    assert len(note) <= 1900
    assert "image-5.jpg" in note


def test_visual_memory_rejects_missing_inputs() -> None:
    with pytest.raises(ValueError, match="At least one image"):
        build_visual_memory_note(paths=[], prompt="Question", analysis="Answer")
    with pytest.raises(ValueError, match="requires the owner's question"):
        build_visual_memory_note(paths=[Path("pfp.jpg")], prompt=" ", analysis="Answer")


async def test_visual_memory_is_encrypted_persisted_and_retrievable(
    database: Database,
) -> None:
    note = build_visual_memory_note(
        paths=[Path("pfp1.jpg"), Path("pfp5.jpg")],
        prompt="Which Telegram profile picture is your favourite?",
        analysis="Image 5 is my favourite; image 1 has the regal queenly look.",
    )
    memory_id = await database.add_memory(
        category="visual",
        content=note,
        confidence=0.85,
    )

    retrieved = await database.retrieve_memories("Telegram profile picture favourite pfp5")
    assert retrieved and retrieved[0]["id"] == memory_id
    assert retrieved[0]["category"] == "visual"
    assert "Image 5 is my favourite" in retrieved[0]["content"]


async def test_visual_memory_matches_plural_image_terms(database: Database) -> None:
    memory_id = await database.add_memory(
        category="visual",
        content=(
            "Visual memory from an image-analysis session. Image labels: pfp1.jpg and pfp6.webp. "
            "Yue's recorded preference: image 6 is my favourite."
        ),
        confidence=0.85,
    )

    results = await database.retrieve_memories("So do you remember the images?")

    assert results
    assert results[0]["id"] == memory_id
    assert results[0]["category"] == "visual"

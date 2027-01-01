from pathlib import Path

import pytest

from app.inference.image_input import load_local_images, parse_image_command


def test_parse_single_quoted_windows_path() -> None:
    parsed = parse_image_command(
        r':image "C:\Users\TestUser\Pictures\Yue 1.jpg" -- Describe this picture.'
    )
    assert parsed.command == ":image"
    assert str(parsed.paths[0]) == r"C:\Users\TestUser\Pictures\Yue 1.jpg"
    assert parsed.prompt == "Describe this picture."


def test_parse_multiple_quoted_windows_paths() -> None:
    parsed = parse_image_command(
        r':images "C:\Pictures\Yue 1.jpg" "C:\Pictures\Yue 2.png" -- Compare them.'
    )
    assert parsed.command == ":images"
    assert len(parsed.paths) == 2
    assert parsed.prompt == "Compare them."


@pytest.mark.parametrize(
    "command",
    [
        r':image "C:\Pictures\Yue.jpg"',
        r':image "C:\Pictures\Yue.jpg" -- ',
        r':image "C:\Pictures\Yue.jpg" "C:\Pictures\Other.jpg" -- Compare.',
        r':images "C:\Pictures\Only.jpg" -- Compare.',
    ],
)
def test_invalid_image_commands_are_rejected(command: str) -> None:
    with pytest.raises(ValueError):
        parse_image_command(command)


def test_png_image_is_loaded_without_changing_or_persisting_it(tmp_path: Path) -> None:
    image_path = tmp_path / "yue.png"
    content = b"\x89PNG\r\n\x1a\n" + b"test-image-bytes"
    image_path.write_bytes(content)

    images = load_local_images([image_path])

    assert len(images) == 1
    assert images[0].mime_type == "image/png"
    assert images[0].data == content
    assert image_path.read_bytes() == content


def test_extension_and_signature_must_match(tmp_path: Path) -> None:
    image_path = tmp_path / "not-really.png"
    image_path.write_bytes(b"not a png")
    with pytest.raises(ValueError, match="do not match"):
        load_local_images([image_path])


def test_unsupported_format_is_rejected(tmp_path: Path) -> None:
    image_path = tmp_path / "image.gif"
    image_path.write_bytes(b"GIF89a")
    with pytest.raises(ValueError, match="Unsupported image format"):
        load_local_images([image_path])

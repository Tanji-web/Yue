from __future__ import annotations

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

MAX_IMAGE_COUNT = 6
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 25 * 1024 * 1024
_SUPPORTED = {
    ".jpg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".jpeg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".png": ("image/png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    ".webp": (
        "image/webp",
        lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP",
    ),
}


@dataclass(frozen=True)
class ParsedImageCommand:
    command: str
    paths: tuple[Path, ...]
    prompt: str


@dataclass(frozen=True)
class LocalImage:
    mime_type: str
    data: bytes


def parse_image_command(text: str) -> ParsedImageCommand:
    """Parse :image/:images commands; quoted Windows paths are supported."""
    command, separator, remainder = text.strip().partition(" ")
    command = command.casefold()
    if command not in {":image", ":images"} or not separator:
        raise ValueError('Use :image "path" -- question or :images "path1" "path2" -- question')

    path_text, marker, prompt = remainder.partition(" -- ")
    prompt = prompt.strip()
    if not marker or not prompt:
        raise ValueError(
            "Add a question after --, for example: "
            ':image "C:\\Pictures\\Yue.jpg" -- What do you think of this picture?'
        )

    if command == ":image" and not path_text.lstrip().startswith(('"', "'")):
        # A single unquoted path may contain spaces; everything before -- is its path.
        path_values = [path_text.strip()]
    else:
        try:
            path_values = shlex.split(path_text, posix=False)
        except ValueError as exc:
            raise ValueError(f"Could not parse image paths: {exc}") from exc
        path_values = [
            value[1:-1]
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}
            else value
            for value in path_values
        ]

    if command == ":image" and len(path_values) != 1:
        raise ValueError(":image accepts exactly one path; use :images to compare pictures")
    if command == ":images" and not 2 <= len(path_values) <= MAX_IMAGE_COUNT:
        raise ValueError(f":images accepts between 2 and {MAX_IMAGE_COUNT} quoted paths")
    if any(not value.strip() for value in path_values):
        raise ValueError("Image paths cannot be empty")

    return ParsedImageCommand(
        command=command,
        paths=tuple(Path(value).expanduser() for value in path_values),
        prompt=prompt,
    )


def load_local_images(paths: Sequence[Path]) -> list[LocalImage]:
    """Read explicitly selected local images with strict type and size checks."""
    if not 1 <= len(paths) <= MAX_IMAGE_COUNT:
        raise ValueError(f"Select between 1 and {MAX_IMAGE_COUNT} images")

    total_size = 0
    loaded: list[LocalImage] = []
    for requested_path in paths:
        path = requested_path.expanduser().resolve(strict=True)
        if not path.is_file():
            raise ValueError(f"Not a regular image file: {path.name}")
        extension = path.suffix.casefold()
        spec = _SUPPORTED.get(extension)
        if spec is None:
            raise ValueError(f"Unsupported image format for {path.name}. Use JPG, PNG or WEBP.")
        size = path.stat().st_size
        if size <= 0:
            raise ValueError(f"Image is empty: {path.name}")
        if size > MAX_IMAGE_BYTES:
            raise ValueError(f"{path.name} exceeds the 10 MB per-image limit")
        total_size += size
        if total_size > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError("Selected images exceed the 25 MB combined limit")

        data = path.read_bytes()
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError(f"{path.name} grew beyond the 10 MB per-image limit while reading")
        mime_type, signature_check = spec
        if not signature_check(data):
            raise ValueError(f"File contents do not match the {extension} extension: {path.name}")
        loaded.append(LocalImage(mime_type=mime_type, data=data))
    return loaded


def _clip_text(value: str, limit: int) -> str:
    compact = " ".join(value.split())
    if len(compact) <= limit:
        return compact
    if limit <= 3:
        return compact[:limit]
    return compact[: limit - 3].rstrip() + "..."


def build_visual_memory_note(
    *,
    paths: Sequence[Path],
    prompt: str,
    analysis: str,
    max_chars: int = 1900,
) -> str:
    """Build a text-only, bounded visual memory; never include image bytes or full paths."""
    if not paths:
        raise ValueError("At least one image path is required for a visual memory")
    if not prompt.strip() or not analysis.strip():
        raise ValueError("A visual memory requires the owner's question and Yue's analysis")
    if max_chars < 300 or max_chars > 2000:
        raise ValueError("Visual memory length must be between 300 and 2,000 characters")

    # Keep only basenames; absolute local paths can disclose usernames and folder structure.
    labels = ", ".join(_clip_text(path.name, 80) for path in paths)
    prefix = (
        "Visual memory from an image-analysis session. Original image bytes were not stored.\n"
        f"Image labels: {labels}.\n"
        f"Owner's question: {_clip_text(prompt, 400)}\n"
        "Yue's visual interpretation (AI-generated and potentially imperfect): "
    )
    suffix = " [analysis truncated]"
    remaining = max_chars - len(prefix)
    if remaining <= 0:
        raise ValueError("Image labels and question are too long to store safely")
    analysis_text = _clip_text(analysis, remaining)
    if len(" ".join(analysis.split())) > remaining:
        if remaining > len(suffix):
            analysis_text = _clip_text(analysis, remaining - len(suffix)) + suffix
        else:
            analysis_text = analysis_text[:remaining]
    note = prefix + analysis_text
    return note[:max_chars]

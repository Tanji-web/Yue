from __future__ import annotations

import re


def _split_long_block(block: str, *, max_chars: int) -> list[str]:
    """Split an oversized paragraph at sentence or word boundaries."""
    remaining = block.strip()
    parts: list[str] = []
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        sentence_breaks = [
            match.end() for match in re.finditer(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘])", window)
        ]
        split_at = sentence_breaks[-1] if sentence_breaks else window.rfind(" ")
        if split_at < max_chars // 2:
            split_at = max_chars
        piece = remaining[:split_at].strip()
        if not piece:
            piece = remaining[:max_chars].strip()
            split_at = max_chars
        parts.append(piece)
        remaining = remaining[split_at:].strip()
    if remaining:
        parts.append(remaining)
    return parts


def split_telegram_reply(
    text: str,
    *,
    max_chars: int = 3900,
    max_messages: int = 3,
) -> list[str]:
    """Turn clearly separate paragraphs into a small number of Telegram bubbles.

    This is a presentation helper, not a human-impersonation feature. It avoids
    arbitrary sentence splitting, caps the number of bubbles, and respects the
    Telegram message-size ceiling with a little safety margin.
    """
    if max_chars < 100:
        raise ValueError("max_chars must be at least 100")
    if max_messages < 1:
        raise ValueError("max_messages must be at least 1")

    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        return []

    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", cleaned) if part.strip()]
    blocks: list[str] = []
    for paragraph in paragraphs:
        blocks.extend(_split_long_block(paragraph, max_chars=max_chars))

    if len(blocks) > max_messages:
        head = blocks[: max_messages - 1]
        tail = "\n\n".join(blocks[max_messages - 1 :])
        blocks = head + [tail]

    safe: list[str] = []
    for block in blocks:
        if len(block) <= max_chars:
            safe.append(block)
        else:
            safe.extend(_split_long_block(block, max_chars=max_chars))
    return safe


def inter_message_delay_seconds(previous_message: str) -> float:
    """Small readability gap between intentional bubbles; never delays first reply."""
    word_count = len(previous_message.split())
    return round(min(2.0, max(0.8, 0.65 + (word_count * 0.025))), 2)

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any


def command_name(text: str, *, bot_username: str | None = None) -> str:
    """Return a command only when an optional @suffix targets this bot."""
    first = text.strip().split(maxsplit=1)[0] if text.strip() else ""
    if not first.startswith("/"):
        return ""
    command, separator, target = first.partition("@")
    if separator and bot_username:
        expected = bot_username.strip().lstrip("@").casefold()
        if target.casefold() != expected:
            return ""
    elif separator and not bot_username:
        return ""
    return command.casefold()


def is_yue_mentioned(
    *, text: str, username: str | None, entities: Iterable[Any] = (), yue_user_id: int
) -> bool:
    """Match a literal @username or an authenticated Telegram mention-name entity."""
    cleaned_username = (username or "").strip().lstrip("@")
    if cleaned_username:
        pattern = rf"(?<![\w])@{re.escape(cleaned_username)}(?![\w])"
        if re.search(pattern, text, flags=re.IGNORECASE):
            return True
    for entity in entities:
        entity_user_id = getattr(entity, "user_id", None)
        if (
            isinstance(entity_user_id, int)
            and not isinstance(entity_user_id, bool)
            and entity_user_id == yue_user_id
        ):
            return True
    return False


async def is_reply_to_yue(event: Any, *, yue_user_id: int) -> bool:
    """Fetch only the exact replied-to message; never request group history."""
    message = getattr(event, "message", None)
    reply_id = getattr(message, "reply_to_msg_id", None)
    if reply_id is None:
        reply_header = getattr(message, "reply_to", None)
        reply_id = getattr(reply_header, "reply_to_msg_id", None)
    if not isinstance(reply_id, int) or isinstance(reply_id, bool) or reply_id <= 0:
        return False
    get_reply = getattr(event, "get_reply_message", None)
    if not callable(get_reply):
        return False
    try:
        replied_message = await get_reply()
    except Exception:
        return False
    event_chat_id = getattr(event, "chat_id", None)
    reply_chat_id = getattr(replied_message, "chat_id", None)
    if (
        not isinstance(event_chat_id, int)
        or isinstance(event_chat_id, bool)
        or not isinstance(reply_chat_id, int)
        or isinstance(reply_chat_id, bool)
        or event_chat_id != reply_chat_id
    ):
        return False
    sender_id = getattr(replied_message, "sender_id", None)
    return (
        isinstance(sender_id, int) and not isinstance(sender_id, bool) and sender_id == yue_user_id
    )

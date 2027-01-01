from __future__ import annotations

from collections.abc import Set
from dataclasses import dataclass
from typing import Literal

TelegramChatType = Literal["private", "group", "supergroup"]


@dataclass(frozen=True)
class TelegramAccessDecision:
    allowed: bool
    reason: str
    scope_key: str | None = None
    audience: str = "unknown"
    is_owner: bool = False


def _positive_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def evaluate_telegram_access(
    *,
    sender_user_id: int,
    chat_id: int,
    chat_type: str,
    owner_user_id: int | None,
    allowed_dm_user_ids: Set[int] = frozenset(),
    allowed_group_ids: Set[int] = frozenset(),
) -> TelegramAccessDecision:
    """Apply ID-only Telegram access rules before any message text is inspected.

    The caller must pass IDs from an authenticated Telegram update, never IDs
    copied from message text. Private chats must have matching sender/chat IDs.
    Group access is separate from guest-DM access and never grants owner scope.
    """
    if not _positive_id(sender_user_id):
        return TelegramAccessDecision(False, "Sender ID is invalid.")

    if chat_type == "private":
        if not _positive_id(chat_id) or chat_id != sender_user_id:
            return TelegramAccessDecision(
                False,
                "Private-chat sender and chat IDs do not match.",
            )
        if _positive_id(owner_user_id) and sender_user_id == owner_user_id:
            return TelegramAccessDecision(
                True,
                "Verified owner private chat.",
                scope_key="owner:telegram",
                audience="owner_private",
                is_owner=True,
            )
        if sender_user_id in allowed_dm_user_ids:
            return TelegramAccessDecision(
                True,
                "Sender is explicitly allowlisted for guest DMs.",
                scope_key=f"guest:telegram:{sender_user_id}",
                audience="guest_dm",
            )
        return TelegramAccessDecision(False, "Sender is not allowlisted for private DMs.")

    if chat_type in {"group", "supergroup"}:
        if chat_id >= 0:
            return TelegramAccessDecision(False, "Group chat ID must be a negative Telegram ID.")
        if chat_id not in allowed_group_ids:
            return TelegramAccessDecision(False, "Group is not explicitly allowlisted.")
        return TelegramAccessDecision(
            True,
            "Group is explicitly allowlisted; group consent is checked separately.",
            scope_key=f"group:telegram:{chat_id}",
            audience="group",
            is_owner=False,
        )

    return TelegramAccessDecision(False, "Unsupported Telegram chat type.")

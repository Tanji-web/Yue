from __future__ import annotations

from app.telegram.access_registry import TelegramAccessRepository

OWNER_ACCESS_COMMANDS = frozenset(
    {
        "/yue-access",
        "/yue-id",
        "/yue-add-dm",
        "/yue-remove-dm",
        "/yue-add-group",
        "/yue-remove-group",
        "/yue-list-dm",
        "/yue-list-groups",
    }
)


ACCESS_HELP_TEXT = (
    "Yue owner access management\n"
    "/yue-access — show this help and current counts\n"
    "/yue-id — show this private chat ID; use it inside a group to identify that group\n"
    "/yue-add-dm USER_ID — allow a guest to start a private chat\n"
    "/yue-remove-dm USER_ID — revoke guest access and delete its local conversation data\n"
    "/yue-add-group GROUP_ID — allow a group (does not approve the group or its participants)\n"
    "/yue-remove-group GROUP_ID — revoke group access and delete its local transcript\n"
    "/yue-list-dm — list active guest IDs\n"
    "/yue-list-groups — list active group IDs\n\n"
    "Only this paired owner's private chat can change access. Adding an ID does not grant "
    "local-storage or Gemini consent. Guest and group consent, group administrator approval, "
    "and the provider privacy gates remain separate. Removed users/groups must consent again "
    "if re-added."
)


def owner_command_name(text: str, *, bot_username: str | None = None) -> str:
    """Extract a first-token command, accepting an optional exact @username suffix."""
    first = text.strip().split(maxsplit=1)[0] if text.strip() else ""
    if not first.startswith("/"):
        return ""
    command, separator, target = first.partition("@")
    if separator:
        expected = (bot_username or "").strip().lstrip("@").casefold()
        if not expected or target.casefold() != expected:
            return ""
    return command.casefold()


def owner_command_argument(text: str, *, command: str) -> int:
    """Require exactly one decimal integer argument; reject signs/extra tokens."""
    parts = text.strip().split()
    if len(parts) != 2:
        raise ValueError(f"Usage: {command} TELEGRAM_ID")
    raw = parts[1]
    if not raw.isdecimal():
        # Telegram supergroup IDs are negative; permit a leading minus only for groups.
        if not (raw.startswith("-") and raw[1:].isdecimal()):
            raise ValueError("Telegram ID must contain decimal digits only")
    value = int(raw)
    if abs(value) > (1 << 63) - 1:
        raise ValueError("Telegram ID is outside the supported 64-bit range")
    return value


async def access_list_text(
    repository: TelegramAccessRepository,
    *,
    owner_id: int,
    access_type: str,
) -> str:
    ids = await repository.list_ids(owner_id=owner_id, access_type=access_type)
    label = "guest DM user" if access_type == "guest_dm" else "group"
    if not ids:
        return f"No active {label} IDs."
    limit = 180
    visible = ids[:limit]
    body = "\n".join(str(item) for item in visible)
    suffix = f"\n… and {len(ids) - limit} more" if len(ids) > limit else ""
    return f"Active {label} IDs ({len(ids)}):\n{body}{suffix}"

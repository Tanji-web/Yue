from __future__ import annotations

import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import Settings
from app.telegram.credentials import OWNER_ID_KEY, CredentialStore, load_telegram_credentials
from app.telegram.mtproto import (
    _prompt_2fa_password,
    _prompt_login_code,
    _secure_session_directory,
    _secure_session_file,
    resolve_session_file,
)

PROFILE_FIRST_NAME = "Yue | AI Helper"
PROFILE_LAST_NAME = ""
PROFILE_ABOUT = "AI helper for questions and everyday tasks. Private text-only pilot."


@dataclass(frozen=True)
class TelegramProfileUpdate:
    display_name: str
    about: str
    username: str | None


def _load_telegram_profile_components() -> tuple[Any, Any]:
    try:
        from telethon import TelegramClient
        from telethon.tl.functions.account import UpdateProfileRequest
    except ImportError as exc:
        raise RuntimeError(
            "Telethon is not installed. Install the existing optional extra with "
            "'uv sync --extra mtproto' in the current environment."
        ) from exc
    return TelegramClient, UpdateProfileRequest


async def update_telegram_profile(
    *,
    settings: Settings,
    store: CredentialStore,
    client_factory: Any | None = None,
    profile_request_factory: Any | None = None,
) -> TelegramProfileUpdate:
    """Update only Yue's MTProto first name and bio after verifying the saved session.

    The username, phone number, profile photo, dialogs, messages, contacts and groups
    are not read or modified. The caller is responsible for obtaining operator
    confirmation before invoking this mutating operation.
    """
    if client_factory is None or profile_request_factory is None:
        loaded_client_factory, loaded_request_factory = _load_telegram_profile_components()
        client_factory = client_factory or loaded_client_factory
        profile_request_factory = profile_request_factory or loaded_request_factory

    credentials = load_telegram_credentials(settings, store=store)
    saved_account_id = store.get(OWNER_ID_KEY)
    try:
        expected_account_id = int(saved_account_id) if saved_account_id else 0
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            "The saved MTProto account identity is invalid; run 'telegram connect' again."
        ) from exc
    if expected_account_id <= 0:
        raise RuntimeError(
            "Yue's MTProto account is not verified. Run 'uv run companion telegram connect' first."
        )

    session_file: Path = resolve_session_file(settings)
    _secure_session_directory(session_file.parent)
    if session_file.is_symlink():
        raise RuntimeError("Refusing to use a symbolic-link Telegram session file")

    client = client_factory(
        str(session_file),
        credentials.api_id,
        credentials.api_hash,
        device_model="Yue AI Helper",
        system_version=platform.platform(),
        app_version="1.6.4",
        catch_up=False,
        sequential_updates=True,
    )
    try:
        await client.start(
            phone=credentials.phone,
            code_callback=_prompt_login_code,
            password=_prompt_2fa_password,
        )
        current_user = await client.get_me()
        if current_user is None or int(current_user.id) != expected_account_id:
            raise RuntimeError(
                "The active MTProto session does not match Yue's saved account identity; "
                "the Telegram profile was not changed."
            )

        request = profile_request_factory(
            first_name=PROFILE_FIRST_NAME,
            last_name=PROFILE_LAST_NAME,
            about=PROFILE_ABOUT,
        )
        result = await client(request)
        result_user_id = getattr(result, "id", expected_account_id)
        if int(result_user_id) != expected_account_id:
            raise RuntimeError(
                "Telegram returned a profile update for an unexpected account. "
                "Review the account profile manually."
            )

        return TelegramProfileUpdate(
            display_name=PROFILE_FIRST_NAME,
            about=PROFILE_ABOUT,
            username=getattr(current_user, "username", None),
        )
    finally:
        try:
            await client.disconnect()
        finally:
            _secure_session_file(session_file)

from __future__ import annotations

import os
import platform
import subprocess
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path

from app.config import Settings, default_data_dir
from app.telegram.credentials import OWNER_ID_KEY, CredentialStore, TelegramCredentials


@dataclass(frozen=True)
class TelegramIdentity:
    user_id: int
    display_name: str
    username: str | None


def resolve_session_file(settings: Settings) -> Path:
    """Return the Telethon session location outside the source checkout."""
    if settings.telegram_session_path is not None:
        candidate = settings.telegram_session_path.expanduser()
    else:
        candidate = default_data_dir() / "telegram" / "yue_mtproto.session"
    if candidate.suffix.casefold() != ".session":
        candidate = candidate.with_suffix(".session")
    return candidate.resolve()


def _secure_session_directory(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        identity_result = subprocess.run(["whoami"], check=True, capture_output=True, text=True)
        identity = identity_result.stdout.strip()
        if not identity:
            raise RuntimeError("Could not determine the current Windows account for session ACLs")
        subprocess.run(
            [
                "icacls",
                str(directory),
                "/inheritance:r",
                "/grant:r",
                f"{identity}:(OI)(CI)F",
                "*S-1-5-18:(OI)(CI)F",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        directory.chmod(0o700)


def _secure_session_file(session_file: Path) -> None:
    if not session_file.exists():
        return
    if os.name == "nt":
        identity_result = subprocess.run(["whoami"], check=True, capture_output=True, text=True)
        identity = identity_result.stdout.strip()
        subprocess.run(
            [
                "icacls",
                str(session_file),
                "/inheritance:r",
                "/grant:r",
                f"{identity}:F",
                "*S-1-5-18:F",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        session_file.chmod(0o600)


def _prompt_login_code() -> str:
    return getpass("Telegram login code (hidden): ").strip()


def _prompt_2fa_password() -> str:
    return getpass("Telegram 2-Step Verification password (hidden): ")


async def connect_account_only(
    *,
    settings: Settings,
    credentials: TelegramCredentials,
    store: CredentialStore,
) -> TelegramIdentity:
    """Authenticate and verify the Telegram account without reading chats.

    No update/event handlers are registered. This does not fetch dialogs,
    message history, contacts or group membership and does not send messages.
    """
    try:
        from telethon import TelegramClient
    except ImportError as exc:
        raise RuntimeError(
            "Telethon is not installed. Run 'uv sync --extra mtproto' in the existing project."
        ) from exc

    session_file = resolve_session_file(settings)
    _secure_session_directory(session_file.parent)
    if session_file.is_symlink():
        raise RuntimeError("Refusing to use a symbolic-link Telegram session file")

    client = TelegramClient(
        str(session_file),
        credentials.api_id,
        credentials.api_hash,
        device_model="Yue AI Helper",
        system_version=platform.platform(),
        app_version="1.6.4",
    )
    try:
        await client.start(
            phone=credentials.phone,
            code_callback=_prompt_login_code,
            password=_prompt_2fa_password,
        )
        user = await client.get_me()
        if user is None:
            raise RuntimeError("Telegram authenticated but did not return the account identity")

        saved_owner_id = store.get(OWNER_ID_KEY)
        if saved_owner_id and saved_owner_id != str(user.id):
            raise RuntimeError(
                "This Telegram session belongs to a different account than the one previously "
                "registered for Yue. The existing owner identity was not changed."
            )
        if not saved_owner_id:
            store.set(OWNER_ID_KEY, str(user.id))

        display_name = (
            " ".join(
                part
                for part in (getattr(user, "first_name", None), getattr(user, "last_name", None))
                if part
            ).strip()
            or "Telegram account"
        )
        return TelegramIdentity(
            user_id=int(user.id),
            display_name=display_name,
            username=getattr(user, "username", None),
        )
    finally:
        try:
            await client.disconnect()
        finally:
            _secure_session_file(session_file)

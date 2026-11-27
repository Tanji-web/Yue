from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from app.config import Settings

API_ID_KEY = "telegram-api-id"
API_HASH_KEY = "telegram-api-hash"
PHONE_KEY = "telegram-phone"
OWNER_ID_KEY = "telegram-owner-user-id"


class CredentialStore(Protocol):
    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...


def _default_store() -> CredentialStore:
    from app.security.vault import default_credential_store

    return default_credential_store()


@dataclass(frozen=True)
class TelegramCredentials:
    api_id: int
    api_hash: str
    phone: str


def validate_telegram_credentials(api_id: str, api_hash: str, phone: str) -> TelegramCredentials:
    try:
        parsed_api_id = int(api_id.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("Telegram API ID must be a positive integer") from exc
    if parsed_api_id <= 0:
        raise ValueError("Telegram API ID must be a positive integer")

    cleaned_hash = api_hash.strip()
    if not re.fullmatch(r"[0-9a-fA-F]{32}", cleaned_hash):
        raise ValueError("Telegram API hash must be 32 hexadecimal characters")

    cleaned_phone = phone.strip()
    if not re.fullmatch(r"\+[1-9]\d{6,14}", cleaned_phone):
        raise ValueError("Phone number must use international format, e.g. +919876543210")

    return TelegramCredentials(parsed_api_id, cleaned_hash, cleaned_phone)


def save_telegram_credentials(
    credentials: TelegramCredentials,
    *,
    store: CredentialStore | None = None,
) -> None:
    credential_store = store or _default_store()
    credential_store.set(API_ID_KEY, str(credentials.api_id))
    credential_store.set(API_HASH_KEY, credentials.api_hash)
    credential_store.set(PHONE_KEY, credentials.phone)


def load_telegram_credentials(
    settings: Settings,
    *,
    store: CredentialStore | None = None,
) -> TelegramCredentials:
    credential_store = store or _default_store()
    api_id_value = (
        str(settings.telegram_api_id)
        if settings.telegram_api_id is not None
        else credential_store.get(API_ID_KEY)
    )
    api_hash_value = (
        settings.telegram_api_hash.get_secret_value()
        if settings.telegram_api_hash is not None
        else credential_store.get(API_HASH_KEY)
    )
    phone_value = settings.telegram_phone or credential_store.get(PHONE_KEY)

    if not api_id_value or not api_hash_value or not phone_value:
        raise ValueError(
            "Telegram credentials are not configured. Run 'uv run companion telegram configure'."
        )
    return validate_telegram_credentials(api_id_value, api_hash_value, phone_value)

import pytest

from app.config import Settings
from app.telegram.credentials import (
    API_HASH_KEY,
    API_ID_KEY,
    OWNER_ID_KEY,
    PHONE_KEY,
    load_telegram_credentials,
    save_telegram_credentials,
    validate_telegram_credentials,
)


class FakeStore:
    def __init__(self):
        self.values = {}

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.values[name] = value


def test_validate_telegram_credentials() -> None:
    credentials = validate_telegram_credentials(
        "123456", "0123456789abcdef0123456789abcdef", "+919876543210"
    )
    assert credentials.api_id == 123456
    assert credentials.phone == "+919876543210"


@pytest.mark.parametrize(
    ("api_id", "api_hash", "phone"),
    [
        ("", "0123456789abcdef0123456789abcdef", "+919876543210"),
        ("0", "0123456789abcdef0123456789abcdef", "+919876543210"),
        ("123", "not-a-hash", "+919876543210"),
        ("123", "0123456789abcdef0123456789abcdef", "9876543210"),
    ],
)
def test_invalid_telegram_credentials_are_rejected(api_id, api_hash, phone) -> None:
    with pytest.raises(ValueError):
        validate_telegram_credentials(api_id, api_hash, phone)


def test_credentials_round_trip_through_secret_store() -> None:
    store = FakeStore()
    credentials = validate_telegram_credentials(
        "123456", "0123456789abcdef0123456789abcdef", "+919876543210"
    )
    save_telegram_credentials(credentials, store=store)

    loaded = load_telegram_credentials(Settings(_env_file=None), store=store)
    assert loaded == credentials
    assert store.values[API_ID_KEY] == "123456"
    assert store.values[API_HASH_KEY] == credentials.api_hash
    assert store.values[PHONE_KEY] == credentials.phone
    assert OWNER_ID_KEY not in store.values


def test_missing_credentials_produce_helpful_message() -> None:
    with pytest.raises(ValueError, match="telegram configure"):
        load_telegram_credentials(Settings(_env_file=None), store=FakeStore())

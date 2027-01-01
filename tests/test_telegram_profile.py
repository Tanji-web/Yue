from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

from app.config import Settings
from app.telegram import profile
from app.telegram.credentials import API_HASH_KEY, API_ID_KEY, OWNER_ID_KEY, PHONE_KEY


class MemoryStore:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value


@dataclass
class FakeRequest:
    first_name: str
    last_name: str
    about: str


class FakeUser:
    id = 777001
    first_name = "Yue"
    last_name = "The Vampire Queen"
    username = "Yue_Regnant"


class FakeClient:
    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.user = FakeUser()
        self.started = False
        self.disconnected = False
        self.requests: list[FakeRequest] = []

    async def start(self, **kwargs) -> None:
        self.started = True

    async def get_me(self):
        return self.user

    async def __call__(self, request):
        self.requests.append(request)
        self.user.first_name = request.first_name
        self.user.last_name = request.last_name
        return self.user

    async def disconnect(self) -> None:
        self.disconnected = True


@pytest.fixture(autouse=True)
def safe_session_helpers(monkeypatch, tmp_path):
    monkeypatch.setattr(
        profile,
        "_secure_session_directory",
        lambda path: path.mkdir(parents=True, exist_ok=True),
    )
    monkeypatch.setattr(profile, "_secure_session_file", lambda path: None)


def _store(*, account_id: str = "777001") -> MemoryStore:
    return MemoryStore(
        {
            API_ID_KEY: "123",
            API_HASH_KEY: "0123456789abcdef0123456789abcdef",
            PHONE_KEY: "+919876543210",
            OWNER_ID_KEY: account_id,
        }
    )


def test_profile_update_changes_display_name_and_bio_only(tmp_path) -> None:
    clients: list[FakeClient] = []

    def client_factory(*args, **kwargs):
        client = FakeClient(*args, **kwargs)
        clients.append(client)
        return client

    result = asyncio.run(
        profile.update_telegram_profile(
            settings=Settings(_env_file=None, telegram_session_path=tmp_path / "yue.session"),
            store=_store(),
            client_factory=client_factory,
            profile_request_factory=FakeRequest,
        )
    )

    client = clients[0]
    assert client.started
    assert client.disconnected
    assert client.kwargs["catch_up"] is False
    assert client.kwargs["sequential_updates"] is True
    assert len(client.requests) == 1
    request = client.requests[0]
    assert request.first_name == "Yue | AI Helper"
    assert request.last_name == ""
    assert request.about == profile.PROFILE_ABOUT
    assert result.display_name == "Yue | AI Helper"
    assert result.about == profile.PROFILE_ABOUT
    assert result.username == "Yue_Regnant"
    assert client.user.username == "Yue_Regnant"


def test_profile_update_refuses_a_different_mtproto_session(tmp_path) -> None:
    client = FakeClient()
    client.user.id = 777002

    with pytest.raises(RuntimeError, match="does not match"):
        asyncio.run(
            profile.update_telegram_profile(
                settings=Settings(_env_file=None, telegram_session_path=tmp_path / "yue.session"),
                store=_store(),
                client_factory=lambda *args, **kwargs: client,
                profile_request_factory=FakeRequest,
            )
        )

    assert client.requests == []
    assert client.disconnected


def test_profile_update_requires_saved_yue_account_identity(tmp_path) -> None:
    with pytest.raises(RuntimeError, match="not verified"):
        asyncio.run(
            profile.update_telegram_profile(
                settings=Settings(_env_file=None, telegram_session_path=tmp_path / "yue.session"),
                store=_store(account_id=""),
                client_factory=FakeClient,
                profile_request_factory=FakeRequest,
            )
        )


def test_profile_text_is_short_and_explicit() -> None:
    assert profile.PROFILE_FIRST_NAME == "Yue | AI Helper"
    assert len(profile.PROFILE_ABOUT) <= 70
    assert "private text-only pilot" in profile.PROFILE_ABOUT.casefold()

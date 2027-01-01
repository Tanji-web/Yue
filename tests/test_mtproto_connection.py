import sys
from types import ModuleType

import pytest

from app.config import Settings
from app.telegram import mtproto
from app.telegram.credentials import TelegramCredentials


class FakeStore:
    def __init__(self, owner_id=None):
        self.values = {}
        if owner_id is not None:
            self.values[mtproto.OWNER_ID_KEY] = str(owner_id)

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.values[name] = value


class FakeUser:
    id = 123456789
    first_name = "Yue"
    last_name = "Regnant"
    username = "Yue_Regnant"


class FakeTelegramClient:
    instances = []

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.calls = []
        self.__class__.instances.append(self)

    async def start(self, **kwargs):
        self.calls.append(("start", kwargs))

    async def get_me(self):
        self.calls.append(("get_me", {}))
        return FakeUser()

    async def disconnect(self):
        self.calls.append(("disconnect", {}))


@pytest.fixture(autouse=True)
def fake_telethon(monkeypatch):
    FakeTelegramClient.instances = []
    module = ModuleType("telethon")
    module.TelegramClient = FakeTelegramClient
    monkeypatch.setitem(sys.modules, "telethon", module)
    monkeypatch.setattr(
        mtproto,
        "_secure_session_directory",
        lambda path: path.mkdir(parents=True, exist_ok=True),
    )
    monkeypatch.setattr(mtproto, "_secure_session_file", lambda path: None)


async def test_connection_authenticates_and_checks_identity_only(tmp_path) -> None:
    settings = Settings(_env_file=None, telegram_session_path=tmp_path / "yue.session")
    credentials = TelegramCredentials(
        api_id=123,
        api_hash="0123456789abcdef0123456789abcdef",
        phone="+919876543210",
    )
    store = FakeStore()

    identity = await mtproto.connect_account_only(
        settings=settings,
        credentials=credentials,
        store=store,
    )

    client = FakeTelegramClient.instances[0]
    assert identity.user_id == 123456789
    assert identity.display_name == "Yue Regnant"
    assert identity.username == "Yue_Regnant"
    assert [call[0] for call in client.calls] == ["start", "get_me", "disconnect"]
    assert store.values[mtproto.OWNER_ID_KEY] == "123456789"


async def test_connection_refuses_to_replace_saved_owner_identity(tmp_path) -> None:
    settings = Settings(_env_file=None, telegram_session_path=tmp_path / "yue.session")
    credentials = TelegramCredentials(
        api_id=123,
        api_hash="0123456789abcdef0123456789abcdef",
        phone="+919876543210",
    )
    store = FakeStore(owner_id=987654321)

    with pytest.raises(RuntimeError, match="different account"):
        await mtproto.connect_account_only(
            settings=settings,
            credentials=credentials,
            store=store,
        )

    assert store.values[mtproto.OWNER_ID_KEY] == "987654321"
    assert [call[0] for call in FakeTelegramClient.instances[0].calls] == [
        "start",
        "get_me",
        "disconnect",
    ]

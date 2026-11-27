from __future__ import annotations

from pathlib import Path

from cryptography.fernet import Fernet

TEST_PERSONALITY_PATH = Path(__file__).parent / "fixtures" / "personality.md"


class MemorySecretStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value


class FakeVault:
    def __init__(self) -> None:
        self.fernet = Fernet(Fernet.generate_key())

    def encrypt(self, plaintext: str) -> str:
        return "fernet:v1:" + self.fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        return self.fernet.decrypt(ciphertext.removeprefix("fernet:v1:").encode()).decode()

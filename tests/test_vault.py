from app.security.vault import FernetVault
from tests.helpers import MemorySecretStore


def test_vault_encrypts_and_decrypts() -> None:
    store = MemorySecretStore()
    vault = FernetVault(store)
    encrypted = vault.encrypt("a private memory")
    assert "a private memory" not in encrypted
    assert vault.decrypt(encrypted) == "a private memory"


def test_vault_key_survives_reconstruction() -> None:
    store = MemorySecretStore()
    first = FernetVault(store)
    encrypted = first.encrypt("persistent")
    second = FernetVault(store)
    assert second.decrypt(encrypted) == "persistent"

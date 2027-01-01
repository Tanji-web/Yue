from __future__ import annotations

import os
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.security.vault import EncryptedFileCredentialStore, VaultError, default_credential_store


def _key_file(tmp_path: Path) -> Path:
    path = tmp_path / "master.key"
    path.write_bytes(Fernet.generate_key() + b"\n")
    if os.name != "nt":
        path.chmod(0o600)
    return path


def test_encrypted_file_store_round_trips_and_keeps_values_encrypted(tmp_path: Path) -> None:
    key_file = _key_file(tmp_path)
    store_path = tmp_path / "private" / "credentials.json.enc"
    store = EncryptedFileCredentialStore(path=store_path, key_file=key_file)

    store.set("gemini-key", "synthetic-secret-value")
    store.set_many({"telegram-api-hash": "abcdef", "owner-id": "12345"})

    assert store.get("gemini-key") == "synthetic-secret-value"
    assert store.get("telegram-api-hash") == "abcdef"
    assert store.get("owner-id") == "12345"
    assert b"synthetic-secret-value" not in store_path.read_bytes()
    if os.name != "nt":
        assert store_path.stat().st_mode & 0o777 == 0o600
        assert store_path.parent.stat().st_mode & 0o777 == 0o700


def test_encrypted_file_store_rejects_missing_key(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.delenv("YUE_CREDENTIAL_STORE_KEY_FILE", raising=False)
    with pytest.raises(VaultError, match="No encrypted credential-store key"):
        EncryptedFileCredentialStore(path=tmp_path / "secrets.enc")


def test_encrypted_file_store_rejects_insecure_key_permissions(tmp_path: Path) -> None:
    key_file = _key_file(tmp_path)
    if os.name == "nt":
        pytest.skip("POSIX permission bits are not enforced on Windows")
    key_file.chmod(0o644)
    with pytest.raises(VaultError, match="must not be accessible"):
        EncryptedFileCredentialStore(path=tmp_path / "secrets.enc", key_file=key_file)


def test_encrypted_file_store_rejects_corrupt_ciphertext(tmp_path: Path) -> None:
    key_file = _key_file(tmp_path)
    store_path = tmp_path / "credentials.enc"
    store_path.write_bytes(EncryptedFileCredentialStore.PREFIX + b"not-valid-fernet")
    if os.name != "nt":
        store_path.chmod(0o600)
    store = EncryptedFileCredentialStore(path=store_path, key_file=key_file)
    with pytest.raises(VaultError, match="Could not decrypt"):
        store.get("missing")


@pytest.mark.skipif(os.name == "nt", reason="Windows intentionally uses Credential Manager")
def test_default_store_uses_encrypted_file_when_systemd_credentials_are_present(
    tmp_path: Path, monkeypatch
) -> None:
    key_file = _key_file(tmp_path)
    monkeypatch.setenv("YUE_CREDENTIAL_STORE_KEY_FILE", str(key_file))
    monkeypatch.setenv("YUE_CREDENTIAL_STORE_PATH", str(tmp_path / "credentials.enc"))
    store = default_credential_store()
    assert isinstance(store, EncryptedFileCredentialStore)


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX directory mode checks are not enforced on Windows"
)
def test_encrypted_file_store_rejects_insecure_directory_without_chmod(tmp_path: Path) -> None:
    key_file = _key_file(tmp_path)
    store_dir = tmp_path / "shared-directory"
    store_dir.mkdir(mode=0o755)
    store_dir.chmod(0o755)
    store = EncryptedFileCredentialStore(
        path=store_dir / "credentials.enc",
        key_file=key_file,
    )

    with pytest.raises(VaultError, match="directory must have mode 0700"):
        store.set("test", "value")

    assert store_dir.stat().st_mode & 0o777 == 0o755

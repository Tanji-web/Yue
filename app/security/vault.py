from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol

from cryptography.fernet import Fernet, InvalidToken


class TextVault(Protocol):
    def encrypt(self, plaintext: str) -> str: ...

    def decrypt(self, ciphertext: str) -> str: ...


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...


class VaultError(RuntimeError):
    pass


class OSCredentialStore:
    """Store secrets in the current OS user's credential store via keyring."""

    SERVICE = "YueLocalCompanion"

    def _check_backend(self):
        try:
            import keyring
        except ImportError as exc:
            raise VaultError("The Python keyring package is not installed") from exc
        backend = keyring.get_keyring()
        priority = getattr(backend, "priority", 0)
        module = type(backend).__module__.casefold()
        class_name = type(backend).__name__.casefold()
        if priority <= 0 or "fail" in module or "plaintext" in module or "plaintext" in class_name:
            raise VaultError("No secure OS credential-store backend is available")
        return keyring

    def get(self, name: str) -> str | None:
        keyring = self._check_backend()
        return keyring.get_password(self.SERVICE, name)

    def set(self, name: str, value: str) -> None:
        keyring = self._check_backend()
        keyring.set_password(self.SERVICE, name, value)


class EncryptedFileCredentialStore:
    """Headless Linux credential store encrypted by a systemd-provided Fernet key.

    The persistent JSON file contains only Fernet ciphertext. Its master key is
    supplied to the service through systemd's private CREDENTIALS_DIRECTORY,
    normally via LoadCredentialEncrypted=. No plaintext fallback is provided.
    """

    PREFIX = b"yue-credentials:v1:"
    _thread_lock = threading.RLock()

    def __init__(self, path: Path | None = None, key_file: Path | None = None) -> None:
        from app.config import default_data_dir

        configured_path = os.getenv("YUE_CREDENTIAL_STORE_PATH")
        selected_path = path or (Path(configured_path) if configured_path else None)
        self.path = (selected_path or default_data_dir() / "credentials.json.enc").expanduser()

        configured_key = os.getenv("YUE_CREDENTIAL_STORE_KEY_FILE")
        credentials_dir = os.getenv("CREDENTIALS_DIRECTORY")
        if key_file is not None:
            self.key_file = key_file.expanduser()
        elif configured_key:
            self.key_file = Path(configured_key).expanduser()
        elif credentials_dir:
            self.key_file = Path(credentials_dir) / "yue-store-key"
        else:
            raise VaultError(
                "No encrypted credential-store key is available. Start Yue through its systemd "
                "unit with LoadCredentialEncrypted=yue-store-key, or set "
                "YUE_CREDENTIAL_STORE_KEY_FILE to a protected key file."
            )

        self._fernet = Fernet(self._load_master_key(self.key_file))

    @staticmethod
    def _load_master_key(path: Path) -> bytes:
        if path.is_symlink() or not path.is_file():
            raise VaultError("The systemd credential-store key file is missing or unsafe")
        metadata = path.stat()
        if not stat.S_ISREG(metadata.st_mode):
            raise VaultError("The credential-store key must be a regular file")
        if os.name != "nt" and stat.S_IMODE(metadata.st_mode) & 0o077:
            raise VaultError(
                "The credential-store key file must not be accessible by group or others"
            )
        if metadata.st_size > 4096:
            raise VaultError("The credential-store key file is unexpectedly large")
        try:
            key = path.read_bytes().strip()
            # Constructing Fernet validates the key's encoding and length.
            Fernet(key)
        except (OSError, ValueError, TypeError) as exc:
            raise VaultError("The credential-store master key is invalid or unreadable") from exc
        return key

    @contextmanager
    def _exclusive(self):
        # Create a missing store directory privately, but never change permissions
        # on an existing parent selected by the operator.
        if self.path.parent.is_symlink():
            raise VaultError("The credential-store directory must not be a symbolic link")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            if self.path.parent.is_symlink() or not self.path.parent.is_dir():
                raise VaultError("The credential-store path must be a real directory")
            directory_mode = stat.S_IMODE(self.path.parent.stat().st_mode)
            if directory_mode & 0o077:
                raise VaultError("The credential-store directory must have mode 0700 or stricter")
        lock_path = self.path.with_name(self.path.name + ".lock")
        if lock_path.is_symlink():
            raise VaultError("Refusing to use a symbolic-link credential-store lock")
        lock_flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            lock_flags |= os.O_NOFOLLOW
        descriptor = os.open(lock_path, lock_flags, 0o600)
        try:
            if os.name != "nt":
                os.fchmod(descriptor, 0o600)
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise VaultError("Credential-store lock must be a regular file")
            if os.name == "nt":
                import msvcrt

                if os.fstat(descriptor).st_size == 0:
                    os.write(descriptor, b"0")
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_EX)
            with self._thread_lock:
                yield
        finally:
            if os.name == "nt":
                import msvcrt

                os.lseek(descriptor, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)

    def _read_values(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        if self.path.is_symlink() or not self.path.is_file():
            raise VaultError("The credential store is not a regular file")
        metadata = self.path.stat()
        if os.name != "nt" and stat.S_IMODE(metadata.st_mode) & 0o077:
            raise VaultError("The encrypted credential store must have mode 0600 or stricter")
        if metadata.st_size > 4 * 1024 * 1024:
            raise VaultError("The encrypted credential store is unexpectedly large")
        try:
            raw = self.path.read_bytes()
            if not raw.startswith(self.PREFIX):
                raise VaultError("Unknown or unencrypted credential-store format")
            decoded = self._fernet.decrypt(raw[len(self.PREFIX) :])
            values = json.loads(decoded)
        except InvalidToken as exc:
            raise VaultError(
                "Could not decrypt the credential store; its key may be incorrect"
            ) from exc
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VaultError("The encrypted credential store is unreadable or corrupt") from exc
        if not isinstance(values, dict) or any(
            not isinstance(key, str) or not isinstance(value, str) for key, value in values.items()
        ):
            raise VaultError("The encrypted credential store has an invalid structure")
        return values

    def _write_values(self, values: dict[str, str]) -> None:
        encrypted = self.PREFIX + self._fernet.encrypt(
            json.dumps(values, ensure_ascii=False, sort_keys=True).encode("utf-8")
        )
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
        )
        temporary = Path(temporary_name)
        try:
            if os.name != "nt":
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            if os.name != "nt":
                self.path.chmod(0o600)
                directory_descriptor = os.open(
                    self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                )
                try:
                    os.fsync(directory_descriptor)
                finally:
                    os.close(directory_descriptor)
        except Exception:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def get(self, name: str) -> str | None:
        with self._exclusive():
            return self._read_values().get(name)

    def set(self, name: str, value: str) -> None:
        if not isinstance(name, str) or not name or not isinstance(value, str):
            raise ValueError("Credential names and values must be non-empty strings")
        with self._exclusive():
            values = self._read_values()
            values[name] = value
            self._write_values(values)

    def set_many(self, values_to_set: dict[str, str]) -> None:
        if any(
            not isinstance(name, str) or not name or not isinstance(value, str)
            for name, value in values_to_set.items()
        ):
            raise ValueError("Credential names and values must be non-empty strings")
        with self._exclusive():
            values = self._read_values()
            values.update(values_to_set)
            self._write_values(values)


def default_credential_store() -> SecretStore:
    """Select systemd-encrypted file storage when explicitly provisioned on Linux."""
    if os.name != "nt" and (
        os.getenv("CREDENTIALS_DIRECTORY") or os.getenv("YUE_CREDENTIAL_STORE_KEY_FILE")
    ):
        return EncryptedFileCredentialStore()
    return OSCredentialStore()


class FernetVault:
    """Encrypt message and memory text before it is written to SQLite."""

    KEY_NAME = "sqlite-fernet-key-v1"
    PREFIX = "fernet:v1:"

    def __init__(self, store: SecretStore) -> None:
        self.store = store
        encoded_key = store.get(self.KEY_NAME)
        if encoded_key is None:
            encoded_key = Fernet.generate_key().decode("ascii")
            store.set(self.KEY_NAME, encoded_key)
        try:
            self._fernet = Fernet(encoded_key.encode("ascii"))
        except (ValueError, TypeError) as exc:
            raise VaultError("The stored database encryption key is invalid") from exc

    def encrypt(self, plaintext: str) -> str:
        token = self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")
        return self.PREFIX + token

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext.startswith(self.PREFIX):
            raise VaultError("Unencrypted or unknown database content format encountered")
        token = ciphertext[len(self.PREFIX) :].encode("ascii")
        try:
            return self._fernet.decrypt(token).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError) as exc:
            raise VaultError(
                "Could not decrypt stored content; key may be missing or incorrect"
            ) from exc


def load_vault(store: SecretStore | None = None) -> FernetVault:
    """Fail closed if the configured OS/systemd-backed credential store is unavailable."""
    try:
        return FernetVault(store or default_credential_store())
    except Exception as exc:
        raise VaultError(
            "Could not access Yue's secure credential store. On Windows, check Windows "
            "Credential Manager. On headless Linux, configure systemd LoadCredentialEncrypted "
            "for yue-store-key. Yue will not fall back to plaintext storage."
        ) from exc

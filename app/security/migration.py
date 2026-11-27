from __future__ import annotations

import base64
import io
import json
import os
import sqlite3
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from app.security.vault import SecretStore, VaultError

BUNDLE_FORMAT = "yue-migration-bundle"
BUNDLE_VERSION = 1
MAX_BUNDLE_BYTES = 520 * 1024 * 1024
MAX_ARCHIVE_BYTES = 384 * 1024 * 1024
MAX_MEMBER_BYTES = 192 * 1024 * 1024
SECRET_NAMES = (
    "sqlite-fernet-key-v1",
    "inference-api-key:google_gemini",
    "gemini-api-key",
    "telegram-api-id",
    "telegram-api-hash",
    "telegram-phone",
    "telegram-owner-user-id",
    "telegram-primary-owner-user-id",
)
REQUIRED_SECRET_NAMES = {
    "sqlite-fernet-key-v1",
    "inference-api-key:google_gemini",
    "telegram-api-id",
    "telegram-api-hash",
    "telegram-phone",
    "telegram-owner-user-id",
    "telegram-primary-owner-user-id",
}
EXPECTED_MEMBERS = {"database.sqlite3", "telegram/yue_mtproto.session", "secrets.json"}


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    if len(passphrase) < 16:
        raise ValueError("Migration passphrase must contain at least 16 characters")
    derived = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase.encode("utf-8"))
    return base64.urlsafe_b64encode(derived)


def _secure_write(path: Path, data: bytes) -> None:
    # The selected destination may be a normal user folder (for example Desktop).
    # Protect the bundle file itself; never chmod an existing parent such as /home/user.
    if path.parent.is_symlink():
        raise ValueError("Migration bundle destination directory must not be a symbolic link")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.parent.is_symlink() or not path.parent.is_dir():
        raise ValueError("Migration bundle destination parent is not a safe directory")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        if os.name != "nt":
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            directory_descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
    except Exception:
        path.unlink(missing_ok=True)
        raise


def _read_secrets(store: SecretStore) -> dict[str, str]:
    values = {name: value for name in SECRET_NAMES if (value := store.get(name)) is not None}
    missing = sorted(REQUIRED_SECRET_NAMES - values.keys())
    if missing:
        raise VaultError(
            "Migration cannot continue because required credentials are missing from the current "
            "credential store: " + ", ".join(missing)
        )
    return values


def _prepare_database_snapshot(source: Path, destination: Path) -> None:
    if not source.is_file() or source.is_symlink():
        raise FileNotFoundError("The encrypted SQLite database backup is missing or unsafe")
    db = sqlite3.connect(destination)
    source_uri = source.resolve().as_uri() + "?mode=ro"
    source_db = sqlite3.connect(source_uri, uri=True)
    try:
        source_db.backup(db)
        db.execute("PRAGMA secure_delete = ON")
        # The cloud host is a new storage location. Require the owner to re-read and
        # re-accept local and external processing notices after migration.
        for table in ("telegram_provider_consents", "telegram_consents", "telegram_chat_members"):
            try:
                db.execute(f"DELETE FROM {table}")
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc).casefold():
                    raise
        db.commit()
        db.execute("VACUUM")
    finally:
        source_db.close()
        db.close()


def export_migration_bundle(
    *,
    database_backup: Path,
    session_file: Path,
    store: SecretStore,
    destination: Path,
    passphrase: str,
) -> Path:
    """Create one passphrase-encrypted bundle of DB, MTProto session and required secrets.

    Telegram consent rows are deliberately cleared in the exported database. The owner
    must re-read and re-grant local and external-AI consent after the hosting move.
    """
    if not session_file.is_file() or session_file.is_symlink():
        raise FileNotFoundError("The Telegram MTProto .session file is missing or unsafe")
    if session_file.stat().st_size > MAX_MEMBER_BYTES:
        raise ValueError("The Telegram session file is unexpectedly large")
    raw_session = session_file.read_bytes()
    if not raw_session.startswith(b"SQLite format 3\x00"):
        raise ValueError("The Telegram session file is not a valid SQLite session")

    secrets_json = json.dumps(_read_secrets(store), sort_keys=True).encode("utf-8")
    with tempfile.TemporaryDirectory(prefix="yue-migration-") as temporary_dir:
        safe_database = Path(temporary_dir) / "database.sqlite3"
        _prepare_database_snapshot(database_backup, safe_database)
        if safe_database.stat().st_size > MAX_MEMBER_BYTES:
            raise ValueError("The SQLite database is too large for the migration bundle")
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
            for member_name, content in (
                ("database.sqlite3", safe_database.read_bytes()),
                ("telegram/yue_mtproto.session", raw_session),
                ("secrets.json", secrets_json),
            ):
                info = tarfile.TarInfo(member_name)
                info.size = len(content)
                info.mode = 0o600
                info.mtime = 0
                archive.addfile(info, io.BytesIO(content))
        archive_bytes = archive_buffer.getvalue()
        if len(archive_bytes) > MAX_ARCHIVE_BYTES:
            raise ValueError("Migration archive exceeds the supported size")

    salt = os.urandom(16)
    token = Fernet(_derive_key(passphrase, salt)).encrypt(archive_bytes)
    envelope = {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "kdf": "scrypt-n32768-r8-p1",
        "salt": base64.b64encode(salt).decode("ascii"),
        "token": token.decode("ascii"),
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _secure_write(destination.expanduser(), json.dumps(envelope).encode("utf-8"))
    return destination.expanduser()


def _decrypt_bundle(path: Path, passphrase: str) -> dict[str, bytes]:
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError("Migration bundle is missing or unsafe")
    if path.stat().st_size > MAX_BUNDLE_BYTES:
        raise ValueError("Migration bundle exceeds the supported size")
    try:
        envelope = json.loads(path.read_text("utf-8"))
        if not isinstance(envelope, dict):
            raise ValueError("Migration bundle envelope must be a JSON object")
        if envelope.get("format") != BUNDLE_FORMAT or envelope.get("version") != BUNDLE_VERSION:
            raise ValueError("Unsupported migration bundle format or version")
        if envelope.get("kdf") != "scrypt-n32768-r8-p1":
            raise ValueError("Unsupported migration bundle key-derivation settings")
        salt = base64.b64decode(envelope["salt"], validate=True)
        if len(salt) != 16:
            raise ValueError("Migration bundle salt has an invalid length")
        token = envelope["token"].encode("ascii")
        archive_bytes = Fernet(_derive_key(passphrase, salt)).decrypt(token)
    except InvalidToken as exc:
        raise ValueError("Migration bundle could not be decrypted; check the passphrase") from exc
    except (OSError, UnicodeDecodeError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Migration bundle is invalid or corrupted") from exc

    if len(archive_bytes) > MAX_ARCHIVE_BYTES:
        raise ValueError("Decrypted migration archive exceeds the supported size")
    result: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
            for member in archive.getmembers():
                if member.name not in EXPECTED_MEMBERS or not member.isfile():
                    raise ValueError("Migration bundle contains an unexpected or unsafe file")
                if member.name in result or member.size > MAX_MEMBER_BYTES:
                    raise ValueError("Migration bundle contains duplicate or oversized files")
                stream = archive.extractfile(member)
                if stream is None:
                    raise ValueError("Migration bundle member could not be read")
                result[member.name] = stream.read(MAX_MEMBER_BYTES + 1)
                if len(result[member.name]) != member.size:
                    raise ValueError("Migration bundle member size did not match its manifest")
    except (tarfile.TarError, OSError) as exc:
        raise ValueError("Migration bundle archive is invalid") from exc
    if set(result) != EXPECTED_MEMBERS:
        raise ValueError("Migration bundle is incomplete")
    if not result["database.sqlite3"].startswith(b"SQLite format 3\x00"):
        raise ValueError("Migration database is not a valid SQLite database")
    if not result["telegram/yue_mtproto.session"].startswith(b"SQLite format 3\x00"):
        raise ValueError("Migration Telegram session is not a valid SQLite session")
    try:
        secrets = json.loads(result["secrets.json"])
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Migration credentials are invalid") from exc
    if not isinstance(secrets, dict) or any(
        name not in SECRET_NAMES or not isinstance(value, str) for name, value in secrets.items()
    ):
        raise ValueError("Migration credentials contain an unsupported structure")
    if REQUIRED_SECRET_NAMES - secrets.keys():
        raise ValueError("Migration bundle is missing required credentials")
    result["secrets.json"] = json.dumps(secrets).encode("utf-8")
    return result


def import_migration_bundle(
    *,
    source: Path,
    database_path: Path,
    session_file: Path,
    store: SecretStore,
    passphrase: str,
) -> tuple[Path, Path]:
    """Restore a migration bundle without overwriting an existing DB or session."""
    contents = _decrypt_bundle(source.expanduser(), passphrase)
    database_path = database_path.expanduser()
    session_file = session_file.expanduser()
    if database_path.is_symlink() or session_file.is_symlink():
        raise ValueError("Refusing to restore over a symbolic-link database or session path")
    database_path = database_path.resolve(strict=False)
    session_file = session_file.resolve(strict=False)
    if database_path.exists() or database_path.is_symlink():
        raise FileExistsError("Refusing to overwrite an existing Yue database")
    if session_file.exists() or session_file.is_symlink():
        raise FileExistsError("Refusing to overwrite an existing Telegram session")
    if database_path == session_file:
        raise ValueError("Database and Telegram session paths must be different")

    secrets = json.loads(contents["secrets.json"])
    setter = getattr(store, "set_many", None)
    if not callable(setter):
        raise VaultError(
            "Migration import requires an atomic credential-store set_many operation. "
            "Run the import through Yue's systemd-encrypted Linux credential store."
        )
    for directory in {database_path.parent, session_file.parent}:
        if directory.is_symlink():
            raise ValueError("Migration restore directory must not be a symbolic link")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("Migration restore parent is not a safe directory")
        if os.name != "nt" and directory.stat().st_mode & 0o077:
            raise PermissionError(
                f"Migration restore directory must be private (mode 0700): {directory}"
            )

    staged: list[tuple[Path, Path]] = []
    installed: list[Path] = []
    try:
        for destination, content in (
            (database_path, contents["database.sqlite3"]),
            (session_file, contents["telegram/yue_mtproto.session"]),
        ):
            descriptor, temp_name = tempfile.mkstemp(
                prefix=f".{destination.name}.", dir=destination.parent
            )
            temporary = Path(temp_name)
            if os.name != "nt":
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            staged.append((temporary, destination))

        for temporary, destination in staged:
            # A hard-link install is atomic and refuses to overwrite a path that
            # appeared after the initial existence check.
            os.link(temporary, destination)
            installed.append(destination)
            temporary.unlink()
            if os.name != "nt":
                destination.chmod(0o600)
        if os.name != "nt":
            for directory in {database_path.parent, session_file.parent}:
                directory_descriptor = os.open(
                    directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                )
                try:
                    os.fsync(directory_descriptor)
                finally:
                    os.close(directory_descriptor)
        setter(secrets)
        return database_path, session_file
    except Exception:
        # If either file install fails, remove files installed by this attempt so
        # the operator can safely retry without an incomplete DB/session pair.
        for destination in installed:
            destination.unlink(missing_ok=True)
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)
        raise

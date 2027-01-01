from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from app.security.migration import export_migration_bundle, import_migration_bundle
from app.security.vault import VaultError


class MemoryStore:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = dict(values or {})

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value

    def set_many(self, values: dict[str, str]) -> None:
        self.values.update(values)


def _database(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.executescript(
            """
            CREATE TABLE messages (id INTEGER PRIMARY KEY, content_enc TEXT);
            CREATE TABLE memories (id INTEGER PRIMARY KEY, content_enc TEXT);
            CREATE TABLE telegram_consents (id INTEGER PRIMARY KEY, actor_id INTEGER);
            CREATE TABLE telegram_provider_consents (id INTEGER PRIMARY KEY, actor_id INTEGER);
            CREATE TABLE telegram_chat_members (id INTEGER PRIMARY KEY, actor_id INTEGER);
            INSERT INTO messages(content_enc) VALUES ('fernet:v1:encrypted-message');
            INSERT INTO memories(content_enc) VALUES ('fernet:v1:encrypted-memory');
            INSERT INTO telegram_consents(actor_id) VALUES (1);
            INSERT INTO telegram_provider_consents(actor_id) VALUES (1);
            INSERT INTO telegram_chat_members(actor_id) VALUES (1);
            """
        )


def _session(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sessions (dc_id INTEGER, server_address TEXT)")
        db.execute("INSERT INTO sessions VALUES (2, '149.154.167.50')")


def _secrets() -> dict[str, str]:
    return {
        "sqlite-fernet-key-v1": "test-fernet-key-value",
        "inference-api-key:google_gemini": "GEMINI_SYNTHETIC_TEST_KEY_1234567890",
        "telegram-api-id": "123456",
        "telegram-api-hash": "a" * 32,
        "telegram-phone": "+919876543210",
        "telegram-owner-user-id": "111222333",
        "telegram-primary-owner-user-id": "444555666",
    }


def test_encrypted_migration_bundle_restores_data_and_resets_telegram_consent(
    tmp_path: Path,
) -> None:
    source_db = tmp_path / "source.sqlite3"
    source_session = tmp_path / "source.session"
    _database(source_db)
    _session(source_session)
    source_store = MemoryStore(_secrets())
    bundle = tmp_path / "yue-migration.yuebundle"

    export_migration_bundle(
        database_backup=source_db,
        session_file=source_session,
        store=source_store,
        destination=bundle,
        passphrase="a-long-demo-passphrase-for-tests",
    )

    bundle_bytes = bundle.read_bytes()
    assert _secrets()["inference-api-key:google_gemini"].encode() not in bundle_bytes
    target_store = MemoryStore()
    target_db = tmp_path / "target" / "yue.sqlite3"
    target_session = tmp_path / "target" / "yue_mtproto.session"

    import_migration_bundle(
        source=bundle,
        database_path=target_db,
        session_file=target_session,
        store=target_store,
        passphrase="a-long-demo-passphrase-for-tests",
    )

    assert target_store.values == source_store.values
    assert target_session.read_bytes().startswith(b"SQLite format 3\x00")
    with sqlite3.connect(target_db) as db:
        assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM telegram_consents").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM telegram_provider_consents").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM telegram_chat_members").fetchone()[0] == 0


def test_migration_bundle_rejects_wrong_passphrase(tmp_path: Path) -> None:
    source_db = tmp_path / "source.sqlite3"
    source_session = tmp_path / "source.session"
    _database(source_db)
    _session(source_session)
    bundle = tmp_path / "migration.yuebundle"
    export_migration_bundle(
        database_backup=source_db,
        session_file=source_session,
        store=MemoryStore(_secrets()),
        destination=bundle,
        passphrase="a-long-demo-passphrase-for-tests",
    )
    with pytest.raises(ValueError, match="could not be decrypted"):
        import_migration_bundle(
            source=bundle,
            database_path=tmp_path / "target.sqlite3",
            session_file=tmp_path / "target.session",
            store=MemoryStore(),
            passphrase="a-different-passphrase-for-tests",
        )


def test_migration_import_refuses_to_overwrite_existing_files(tmp_path: Path) -> None:
    source_db = tmp_path / "source.sqlite3"
    source_session = tmp_path / "source.session"
    _database(source_db)
    _session(source_session)
    bundle = tmp_path / "migration.yuebundle"
    export_migration_bundle(
        database_backup=source_db,
        session_file=source_session,
        store=MemoryStore(_secrets()),
        destination=bundle,
        passphrase="a-long-demo-passphrase-for-tests",
    )
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    existing_db = target_dir / "yue.sqlite3"
    existing_db.write_bytes(b"do-not-overwrite")
    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        import_migration_bundle(
            source=bundle,
            database_path=existing_db,
            session_file=target_dir / "yue_mtproto.session",
            store=MemoryStore(),
            passphrase="a-long-demo-passphrase-for-tests",
        )
    assert existing_db.read_bytes() == b"do-not-overwrite"


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory modes are not enforced on Windows")
def test_export_keeps_existing_destination_directory_permissions(tmp_path: Path) -> None:
    source_db = tmp_path / "source.sqlite3"
    source_session = tmp_path / "source.session"
    _database(source_db)
    _session(source_session)
    destination_dir = tmp_path / "ordinary-user-folder"
    destination_dir.mkdir(mode=0o755)
    destination_dir.chmod(0o755)
    bundle = destination_dir / "migration.yuebundle"

    export_migration_bundle(
        database_backup=source_db,
        session_file=source_session,
        store=MemoryStore(_secrets()),
        destination=bundle,
        passphrase="a-long-demo-passphrase-for-tests",
    )

    assert bundle.is_file()
    assert bundle.stat().st_mode & 0o777 == 0o600
    assert destination_dir.stat().st_mode & 0o777 == 0o755


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory modes are not enforced on Windows")
def test_import_rejects_insecure_restore_directory_without_chmod(tmp_path: Path) -> None:
    source_db = tmp_path / "source.sqlite3"
    source_session = tmp_path / "source.session"
    _database(source_db)
    _session(source_session)
    bundle = tmp_path / "migration.yuebundle"
    export_migration_bundle(
        database_backup=source_db,
        session_file=source_session,
        store=MemoryStore(_secrets()),
        destination=bundle,
        passphrase="a-long-demo-passphrase-for-tests",
    )
    target_dir = tmp_path / "shared-target"
    target_dir.mkdir(mode=0o755)
    target_dir.chmod(0o755)

    with pytest.raises(PermissionError, match="must be private"):
        import_migration_bundle(
            source=bundle,
            database_path=target_dir / "yue.sqlite3",
            session_file=target_dir / "yue_mtproto.session",
            store=MemoryStore(),
            passphrase="a-long-demo-passphrase-for-tests",
        )

    assert target_dir.stat().st_mode & 0o777 == 0o755
    assert not (target_dir / "yue.sqlite3").exists()
    assert not (target_dir / "yue_mtproto.session").exists()


def test_import_requires_atomic_credential_store_before_creating_target_files(
    tmp_path: Path,
) -> None:
    source_db = tmp_path / "source.sqlite3"
    source_session = tmp_path / "source.session"
    _database(source_db)
    _session(source_session)
    bundle = tmp_path / "migration.yuebundle"
    export_migration_bundle(
        database_backup=source_db,
        session_file=source_session,
        store=MemoryStore(_secrets()),
        destination=bundle,
        passphrase="a-long-demo-passphrase-for-tests",
    )

    class NonAtomicStore:
        def get(self, name: str) -> str | None:
            return None

        def set(self, name: str, value: str) -> None:
            raise AssertionError("Migration import must not use non-atomic credential writes")

    target_dir = tmp_path / "atomic-target"
    with pytest.raises(VaultError, match="atomic credential-store set_many"):
        import_migration_bundle(
            source=bundle,
            database_path=target_dir / "yue.sqlite3",
            session_file=target_dir / "yue_mtproto.session",
            store=NonAtomicStore(),
            passphrase="a-long-demo-passphrase-for-tests",
        )

    assert not target_dir.exists()

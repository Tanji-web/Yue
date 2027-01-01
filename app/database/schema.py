SCHEMA_VERSION = 6

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active_session_id INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_key TEXT NOT NULL,
    session_id INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content_enc TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_scope_session
    ON messages(conversation_key, session_id, id);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    content_enc TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0 AND confidence <= 1),
    sensitivity TEXT NOT NULL DEFAULT 'normal' CHECK (sensitivity IN ('normal', 'sensitive')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'forgotten')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_active ON memories(status, category, id);

-- Version 2: scoped Telegram consent and group-membership state.
-- These tables contain Telegram identifiers and consent metadata only; no message text.
CREATE TABLE IF NOT EXISTS telegram_consents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_user_id INTEGER NOT NULL CHECK (telegram_user_id > 0),
    chat_id INTEGER NOT NULL CHECK (chat_id <> 0),
    chat_type TEXT NOT NULL CHECK (chat_type IN ('private', 'group', 'supergroup')),
    policy_version TEXT NOT NULL,
    notice_version TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    last_reconfirmed_at TEXT NOT NULL,
    revoked_at TEXT,
    source_message_id INTEGER CHECK (source_message_id IS NULL OR source_message_id > 0),
    status TEXT NOT NULL CHECK (status IN ('active', 'revoked', 'superseded')),
    CHECK (
        (status = 'active' AND revoked_at IS NULL)
        OR (status = 'revoked' AND revoked_at IS NOT NULL)
        OR (status = 'superseded' AND revoked_at IS NULL)
    )
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_telegram_consents_one_active_scope
    ON telegram_consents(telegram_user_id, chat_id, chat_type)
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_telegram_consents_scope_status
    ON telegram_consents(chat_id, chat_type, status, telegram_user_id);

CREATE TABLE IF NOT EXISTS telegram_chat_members (
    chat_id INTEGER NOT NULL CHECK (chat_id <> 0),
    chat_type TEXT NOT NULL CHECK (chat_type IN ('group', 'supergroup')),
    telegram_user_id INTEGER NOT NULL CHECK (telegram_user_id > 0),
    is_current INTEGER NOT NULL CHECK (is_current IN (0, 1)),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (chat_id, chat_type, telegram_user_id)
);
CREATE INDEX IF NOT EXISTS idx_telegram_chat_members_current
    ON telegram_chat_members(chat_id, chat_type, is_current, telegram_user_id);

-- Version 3: explicit provenance for memories derived from Telegram scopes.
-- Existing memories remain unlinked and are not swept into Telegram deletion.
CREATE TABLE IF NOT EXISTS memory_sources (
    memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
    conversation_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (memory_id, conversation_key),
    CHECK (length(conversation_key) > 0)
);
CREATE INDEX IF NOT EXISTS idx_memory_sources_conversation
    ON memory_sources(conversation_key, memory_id);

-- Version 4: separate explicit approval for sending owner Telegram content to an external AI.
-- Local-storage consent above never implies provider egress consent.
CREATE TABLE IF NOT EXISTS telegram_provider_consents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_user_id INTEGER NOT NULL CHECK (telegram_user_id > 0),
    chat_id INTEGER NOT NULL CHECK (chat_id = telegram_user_id),
    chat_type TEXT NOT NULL CHECK (chat_type = 'private'),
    provider_id TEXT NOT NULL,
    local_consent_id INTEGER NOT NULL REFERENCES telegram_consents(id),
    policy_version TEXT NOT NULL,
    notice_version TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    last_reconfirmed_at TEXT NOT NULL,
    revoked_at TEXT,
    source_message_id INTEGER CHECK (source_message_id IS NULL OR source_message_id > 0),
    status TEXT NOT NULL CHECK (status IN ('active', 'revoked', 'superseded')),
    CHECK (
        (status = 'active' AND revoked_at IS NULL)
        OR (status = 'revoked' AND revoked_at IS NOT NULL)
        OR (status = 'superseded' AND revoked_at IS NULL)
    )
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_telegram_provider_consents_one_active_scope
    ON telegram_provider_consents(telegram_user_id, chat_id, chat_type, provider_id)
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_telegram_provider_consents_scope_status
    ON telegram_provider_consents(chat_id, chat_type, provider_id, status);

-- Version 5: owner-scoped group authorization and compact, individual group opt-in.
-- Unlike the earlier roster-snapshot prototype, only opted-in users' directed messages
-- are retained. No full membership roster is collected or required.
CREATE TABLE IF NOT EXISTS telegram_group_authorizations (
    owner_id INTEGER NOT NULL CHECK (owner_id > 0),
    group_id INTEGER NOT NULL CHECK (group_id < 0),
    chat_type TEXT NOT NULL CHECK (chat_type IN ('group', 'supergroup')),
    approved_by_user_id INTEGER NOT NULL CHECK (approved_by_user_id > 0),
    notice_version TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    revoked_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
    PRIMARY KEY (owner_id, group_id),
    CHECK ((status = 'active' AND revoked_at IS NULL) OR
           (status = 'revoked' AND revoked_at IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS telegram_group_participants (
    owner_id INTEGER NOT NULL CHECK (owner_id > 0),
    group_id INTEGER NOT NULL CHECK (group_id < 0),
    telegram_user_id INTEGER NOT NULL CHECK (telegram_user_id > 0),
    chat_type TEXT NOT NULL CHECK (chat_type IN ('group', 'supergroup')),
    policy_version TEXT NOT NULL,
    notice_version TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    last_reconfirmed_at TEXT NOT NULL,
    revoked_at TEXT,
    cleanup_pending INTEGER NOT NULL DEFAULT 0 CHECK (cleanup_pending IN (0, 1)),
    source_message_id INTEGER CHECK (source_message_id IS NULL OR source_message_id > 0),
    status TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
    PRIMARY KEY (owner_id, group_id, telegram_user_id),
    FOREIGN KEY (owner_id, group_id)
        REFERENCES telegram_group_authorizations(owner_id, group_id) ON DELETE CASCADE,
    CHECK ((status = 'active' AND revoked_at IS NULL) OR
           (status = 'revoked' AND revoked_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_telegram_group_participants_active
    ON telegram_group_participants(owner_id, group_id, status, telegram_user_id);

-- Provenance links each stored Telegram user message to its owner/chat/user/message tuple.
-- The Telegram message ID makes ingestion idempotent across duplicate update delivery.
CREATE TABLE IF NOT EXISTS telegram_message_origins (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    owner_id INTEGER NOT NULL CHECK (owner_id > 0),
    chat_id INTEGER NOT NULL CHECK (chat_id <> 0),
    chat_type TEXT NOT NULL CHECK (chat_type IN ('private', 'group', 'supergroup')),
    telegram_user_id INTEGER NOT NULL CHECK (telegram_user_id > 0),
    telegram_message_id INTEGER NOT NULL CHECK (telegram_message_id > 0),
    created_at TEXT NOT NULL,
    UNIQUE (owner_id, chat_id, telegram_message_id)
);
CREATE INDEX IF NOT EXISTS idx_telegram_message_origins_user_scope
    ON telegram_message_origins(owner_id, chat_id, telegram_user_id, message_id);

-- Version 6: owner-managed access registry. Environment allowlists are imported once;
-- subsequent changes are managed through authenticated owner commands and persist here.
CREATE TABLE IF NOT EXISTS telegram_access_registry (
    owner_id INTEGER NOT NULL CHECK (owner_id > 0),
    access_type TEXT NOT NULL CHECK (access_type IN ('guest_dm', 'group')),
    target_id INTEGER NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('environment', 'owner_command')),
    status TEXT NOT NULL CHECK (status IN ('active', 'revoked')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revoked_at TEXT,
    PRIMARY KEY (owner_id, access_type, target_id),
    CHECK (
        (access_type = 'guest_dm' AND target_id > 0)
        OR (access_type = 'group' AND target_id < 0)
    ),
    CHECK (
        (status = 'active' AND revoked_at IS NULL)
        OR (status = 'revoked' AND revoked_at IS NOT NULL)
    )
);
CREATE INDEX IF NOT EXISTS idx_telegram_access_registry_active
    ON telegram_access_registry(owner_id, access_type, status, target_id);

CREATE TABLE IF NOT EXISTS telegram_access_registry_state (
    owner_id INTEGER PRIMARY KEY CHECK (owner_id > 0),
    environment_imported_at TEXT NOT NULL
);
"""

-- Идемпотентная схема отдельной базы данных второго уровня админ-авторизации (data/admin.db).
-- При каждом подключении используется PRAGMA journal_mode = WAL.
-- Ключ uid_hmac вычисляется через HMAC-SHA256(ADMIN_UID_PEPPER, Users.UID),
-- чтобы дамп admin.db нельзя было связать с users.db без секрета из .env.

CREATE TABLE IF NOT EXISTS Admin_Credentials (
    uid_hmac                TEXT PRIMARY KEY,
    admin_password_hash     TEXT NOT NULL,
    is_active               TEXT NOT NULL DEFAULT 'activated'
                            CHECK (is_active IN ('activated', 'deactivated')),
    failed_attempts         INTEGER NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
    password_reset_required INTEGER NOT NULL DEFAULT 0 CHECK (password_reset_required IN (0, 1)),
    admin_session_version   INTEGER NOT NULL DEFAULT 0 CHECK (admin_session_version >= 0),
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS Admin_Access_Blacklist (
    jti        TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_admin_blacklist_expires_at
    ON Admin_Access_Blacklist (expires_at);

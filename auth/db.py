"""Слой работы с SQLite для пользователей, refresh-токенов и чёрного списка access JWT."""

from __future__ import annotations

import atexit
import contextlib
import os
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from .config import AuthSettings, BASE_DIR, get_settings

SCHEMA_SQL_PATH = BASE_DIR / "db" / "schema.sql"

_MAX_BLACKLIST_CACHE_SIZE = 10_000

_conn_local = threading.local()
_conn_registry_lock = threading.Lock()
_all_connections: List[sqlite3.Connection] = []

_blacklist_lock = threading.Lock()
_blacklist_cache: OrderedDict[str, float] = OrderedDict()
_blacklist_by_db: Dict[str, Dict[str, float]] = {}
_session_version_by_db: Dict[str, Dict[str, int]] = {}

_cleanup_lock = threading.Lock()
_last_cleanup_by_db: Dict[str, float] = {}


def utc_now() -> datetime:
    """Возвращает текущее время в UTC."""
    return datetime.now(timezone.utc)


def to_utc_iso(dt: datetime) -> str:
    """Форматирует datetime в UTC ISO 8601 фиксированной длины (YYYY-MM-DDTHH:MM:SS.ffffffZ)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def from_utc_iso(value: str) -> datetime:
    """Парсит UTC ISO 8601 строку в aware datetime."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _file_identity(db_path: Path) -> Optional[Tuple[int, int]]:
    try:
        st = os.stat(db_path)
        return (st.st_dev, st.st_ino)
    except OSError:
        return None


def _open_configured_connection(db_path: Path, busy_timeout_ms: int) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=max(0.5, busy_timeout_ms / 1000.0))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    return conn


def reset_db_connections() -> None:
    """Закрывает все кэшированные потоковые SQLite-соединения."""
    with _conn_registry_lock:
        for conn in _all_connections:
            try:
                conn.close()
            except Exception:
                pass
        _all_connections.clear()
    if hasattr(_conn_local, "conns"):
        _conn_local.conns.clear()
    with _cleanup_lock:
        _last_cleanup_by_db.clear()


atexit.register(reset_db_connections)


def _db_cache_key(db_path: Path) -> str:
    return str(Path(db_path).resolve())


def clear_blacklist_cache() -> None:
    """Очищает in-memory кэш отозванных JTI и версий сессий."""
    with _blacklist_lock:
        _blacklist_cache.clear()
        _blacklist_by_db.clear()
        _session_version_by_db.clear()


def _parse_exp_ts(expires_at_iso: str) -> float:
    try:
        return from_utc_iso(expires_at_iso).timestamp()
    except Exception:
        return time.time() + 600.0


def _prune_expired_entries_locked(entries: Dict[str, float], now_ts: float) -> None:
    expired = [k for k, ts in entries.items() if ts <= now_ts]
    for k in expired:
        entries.pop(k, None)
    if len(entries) > _MAX_BLACKLIST_CACHE_SIZE:
        # Оставляем токены с самым поздним истечением в пределах лимита памяти
        oldest = sorted(entries.items(), key=lambda kv: kv[1])[: len(entries) - _MAX_BLACKLIST_CACHE_SIZE]
        for k, _ in oldest:
            entries.pop(k, None)


def _cache_blacklisted_jti(jti: str, expires_at_iso: str, db_key: Optional[str] = None) -> None:
    now_ts = time.time()
    exp_ts = _parse_exp_ts(expires_at_iso)
    if exp_ts <= now_ts:
        return
    with _blacklist_lock:
        _blacklist_cache[jti] = exp_ts
        _blacklist_cache.move_to_end(jti)
        while len(_blacklist_cache) > _MAX_BLACKLIST_CACHE_SIZE:
            _blacklist_cache.popitem(last=False)
        if db_key is not None and db_key in _blacklist_by_db:
            entries = _blacklist_by_db[db_key]
            entries[jti] = exp_ts
            if len(entries) > _MAX_BLACKLIST_CACHE_SIZE:
                _prune_expired_entries_locked(entries, now_ts)


def _load_blacklist_for_db(settings: AuthSettings) -> Dict[str, float]:
    now_ts = time.time()
    now_iso = to_utc_iso(utc_now())
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        rows = conn.execute(
            "SELECT jti, expires_at FROM Access_Blacklist WHERE expires_at > ?",
            (now_iso,),
        ).fetchall()
    loaded: Dict[str, float] = {}
    for row in rows:
        exp_ts = _parse_exp_ts(row["expires_at"])
        if exp_ts > now_ts:
            loaded[row["jti"]] = exp_ts
    key = _db_cache_key(settings.USERS_DB_PATH)
    with _blacklist_lock:
        _blacklist_by_db[key] = loaded
    return loaded


@contextlib.contextmanager
def get_db_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Возвращает переиспользуемое в потоке SQLite-соединение с WAL-настройками и защитой транзакций."""
    resolved = str(Path(db_path).resolve())
    try:
        busy_ms = get_settings().SQLITE_BUSY_TIMEOUT_MS
    except Exception:
        busy_ms = 3000

    conns: Dict[str, Tuple[sqlite3.Connection, Optional[Tuple[int, int]]]] = getattr(_conn_local, "conns", None)
    if conns is None:
        conns = {}
        _conn_local.conns = conns

    cur_ident = _file_identity(Path(resolved))
    entry = conns.get(resolved)
    conn: Optional[sqlite3.Connection] = None

    if entry is not None:
        cached_conn, cached_ident = entry
        if cur_ident is None or cached_ident == cur_ident:
            try:
                if cached_conn.in_transaction:
                    cached_conn.rollback()
                conn = cached_conn
            except sqlite3.Error:
                try:
                    cached_conn.close()
                except Exception:
                    pass
                conns.pop(resolved, None)
        else:
            try:
                cached_conn.close()
            except Exception:
                pass
            conns.pop(resolved, None)

    if conn is None:
        conn = _open_configured_connection(Path(resolved), busy_ms)
        conns[resolved] = (conn, _file_identity(Path(resolved)))
        with _conn_registry_lock:
            _all_connections.append(conn)

    try:
        yield conn
    except BaseException:
        try:
            if conn.in_transaction:
                conn.rollback()
        except sqlite3.Error:
            pass
        raise
    else:
        try:
            if conn.in_transaction:
                conn.rollback()
        except sqlite3.Error:
            pass


def _load_session_versions_for_db(settings: AuthSettings) -> Dict[str, int]:
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='User_Session_Version'"
        ).fetchone()
        if tbl is None:
            loaded: Dict[str, int] = {}
        else:
            rows = conn.execute("SELECT uid, version FROM User_Session_Version").fetchall()
            loaded = {str(r["uid"]): int(r["version"] or 0) for r in rows}
    key = _db_cache_key(settings.USERS_DB_PATH)
    with _blacklist_lock:
        _session_version_by_db[key] = loaded
    return loaded


def _ensure_session_version_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS User_Session_Version (
            uid     TEXT PRIMARY KEY,
            version INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (uid) REFERENCES Users(UID) ON DELETE CASCADE
        );
        """
    )


def get_cached_user_session_version(settings: AuthSettings, uid: str) -> int:
    """Возвращает текущую минимальную валидную версию access-токена строго из памяти (0 SQLite I/O)."""
    key = _db_cache_key(settings.USERS_DB_PATH)
    with _blacklist_lock:
        versions = _session_version_by_db.get(key)
        if versions is not None:
            return int(versions.get(uid, 0))
    loaded = _load_session_versions_for_db(settings)
    with _blacklist_lock:
        versions = _session_version_by_db.get(key, loaded)
        return int(versions.get(uid, 0))


def get_user_session_version(settings: AuthSettings, uid: str) -> int:
    """Читает версию сессий пользователя (из кэша/БД) для выпуска нового access-токена."""
    key = _db_cache_key(settings.USERS_DB_PATH)
    with _blacklist_lock:
        versions = _session_version_by_db.get(key)
        if versions is not None and uid in versions:
            return int(versions[uid])
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='User_Session_Version'"
        ).fetchone()
        ver = 0
        if tbl is not None:
            row = conn.execute("SELECT version FROM User_Session_Version WHERE uid = ?", (uid,)).fetchone()
            if row is not None:
                ver = int(row["version"] or 0)
    with _blacklist_lock:
        if key not in _session_version_by_db:
            _session_version_by_db[key] = {}
        _session_version_by_db[key][uid] = ver
    return ver


def bump_user_session_version(settings: AuthSettings, uid: str) -> int:
    """Увеличивает версию сессий пользователя при logout-all — мгновенно отзывает все его access JWT."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        _ensure_session_version_table(conn)
        conn.execute(
            """
            INSERT INTO User_Session_Version (uid, version)
            VALUES (?, 1)
            ON CONFLICT(uid) DO UPDATE SET version = version + 1
            """,
            (uid,),
        )
        row = conn.execute("SELECT version FROM User_Session_Version WHERE uid = ?", (uid,)).fetchone()
        new_ver = int(row["version"]) if row is not None else 1
        conn.commit()
    key = _db_cache_key(settings.USERS_DB_PATH)
    with _blacklist_lock:
        if key not in _session_version_by_db:
            _session_version_by_db[key] = {}
        _session_version_by_db[key][uid] = new_ver
    return new_ver


def init_auth_db(settings: AuthSettings) -> None:
    """Идемпотентно создаёт БД, включает WAL-режим, применяет db/schema.sql, чистит и загружает чёрный список JTI в память."""
    settings.USERS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript(schema_sql)
        conn.execute("PRAGMA foreign_keys = ON;")
        _ensure_session_version_table(conn)
        conn.commit()
    cleanup_expired_tokens(settings)
    _load_blacklist_for_db(settings)
    _load_session_versions_for_db(settings)


def cleanup_expired_tokens(settings: AuthSettings) -> None:
    """Удаляет просроченные записи Refresh_Tokens и Access_Blacklist (в БД и в памяти)."""
    now_iso = to_utc_iso(utc_now())
    now_ts = time.time()
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        conn.execute("DELETE FROM Refresh_Tokens WHERE expires_at <= ?", (now_iso,))
        conn.execute("DELETE FROM Access_Blacklist WHERE expires_at <= ?", (now_iso,))
        conn.commit()
    with _cleanup_lock:
        _last_cleanup_by_db[str(settings.USERS_DB_PATH)] = time.monotonic()
    key = _db_cache_key(settings.USERS_DB_PATH)
    with _blacklist_lock:
        entries = _blacklist_by_db.get(key)
        if entries is not None:
            _prune_expired_entries_locked(entries, now_ts)


def maybe_cleanup_expired_tokens(settings: AuthSettings) -> bool:
    """Выполняет очистку просроченных токенов не чаще раза в CLEANUP_INTERVAL_SEC."""
    key = str(settings.USERS_DB_PATH)
    now_m = time.monotonic()
    with _cleanup_lock:
        last = _last_cleanup_by_db.get(key, 0.0)
        if now_m - last < settings.CLEANUP_INTERVAL_SEC:
            return False
        _last_cleanup_by_db[key] = now_m
    cleanup_expired_tokens(settings)
    return True


def create_user(settings: AuthSettings, login: str, password_hash: str) -> Optional[str]:
    """Создаёт пользователя с Role='User' и UUID v4. Возвращает UID или None при дубликате логина."""
    uid = str(uuid.uuid4())
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        try:
            conn.execute(
                """
                INSERT INTO Users (UID, Login, Password, Role, Link_Status)
                VALUES (?, ?, ?, 'User', NULL)
                """,
                (uid, login, password_hash),
            )
            conn.commit()
            return uid
        except sqlite3.IntegrityError:
            conn.rollback()
            return None


def get_user_by_login(settings: AuthSettings, login: str) -> Optional[sqlite3.Row]:
    """Ищет пользователя по логину с учётом COLLATE NOCASE."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        return conn.execute(
            "SELECT UID, Login, Password, Role FROM Users WHERE Login = ? COLLATE NOCASE",
            (login,),
        ).fetchone()


def get_user_by_uid(settings: AuthSettings, uid: str) -> Optional[sqlite3.Row]:
    """Возвращает пользователя по UID."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        return conn.execute(
            "SELECT UID, Login, Role FROM Users WHERE UID = ?",
            (uid,),
        ).fetchone()


def get_user_auth_by_uid(settings: AuthSettings, uid: str) -> Optional[sqlite3.Row]:
    """Возвращает пользователя по UID вместе с хэшем пароля для смены пароля."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        return conn.execute(
            "SELECT UID, Login, Role, Password FROM Users WHERE UID = ?",
            (uid,),
        ).fetchone()


def update_user_password_hash(settings: AuthSettings, uid: str, new_hash: str) -> None:
    """Обновляет Argon2id хэш пароля при необходимости rehash."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        conn.execute(
            "UPDATE Users SET Password = ? WHERE UID = ?",
            (new_hash, uid),
        )
        conn.commit()


def store_refresh_token(
    settings: AuthSettings,
    token_hash: str,
    uid: str,
    family_id: str,
    expires_at: str,
    created_at: str,
) -> None:
    """Сохраняет новый SHA-256 хэш refresh-токена."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        conn.execute(
            """
            INSERT INTO Refresh_Tokens (
                token_hash, uid, family_id, expires_at, revoked_at, created_at, replaced_by
            ) VALUES (?, ?, ?, ?, NULL, ?, NULL)
            """,
            (token_hash, uid, family_id, expires_at, created_at),
        )
        conn.commit()


def prune_excess_user_refresh_families(
    settings: AuthSettings,
    uid: str,
    now_iso: str,
    max_families: int,
) -> int:
    """Ограничивает число активных сессий (семейств refresh) на одного пользователя."""
    if max_families <= 0:
        return 0
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        rows = conn.execute(
            """
            SELECT family_id, MAX(created_at) AS latest
            FROM Refresh_Tokens
            WHERE uid = ? AND revoked_at IS NULL AND expires_at > ?
            GROUP BY family_id
            ORDER BY latest DESC
            """,
            (uid, now_iso),
        ).fetchall()
        if len(rows) <= max_families:
            return 0
        stale_families = [r["family_id"] for r in rows[max_families:]]
        placeholders = ",".join("?" for _ in stale_families)
        conn.execute(
            f"""
            UPDATE Refresh_Tokens
            SET revoked_at = ?
            WHERE uid = ? AND family_id IN ({placeholders}) AND revoked_at IS NULL
            """,
            (now_iso, uid, *stale_families),
        )
        conn.commit()
        return len(stale_families)


def get_refresh_token(settings: AuthSettings, token_hash: str) -> Optional[sqlite3.Row]:
    """Читает запись refresh-токена по SHA-256 хэшу."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        return conn.execute(
            """
            SELECT token_hash, uid, family_id, expires_at, revoked_at, created_at, replaced_by
            FROM Refresh_Tokens
            WHERE token_hash = ?
            """,
            (token_hash,),
        ).fetchone()


def is_refresh_family_terminated(settings: AuthSettings, family_id: str) -> bool:
    """Проверяет, было ли семейство явно отозвано (без замещения новым токеном)."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        row = conn.execute(
            """
            SELECT 1 FROM Refresh_Tokens
            WHERE family_id = ? AND revoked_at IS NOT NULL AND replaced_by IS NULL
            LIMIT 1
            """,
            (family_id,),
        ).fetchone()
        return row is not None


def rotate_refresh_token(
    settings: AuthSettings,
    old_hash: str,
    new_hash: str,
    uid: str,
    family_id: str,
    expires_at: str,
    now_iso: str,
) -> bool:
    """Атомарно отзывает старый refresh-токен с replaced_by и создаёт преемника в той же семье."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        cursor = conn.execute(
            """
            UPDATE Refresh_Tokens
            SET revoked_at = ?, replaced_by = ?
            WHERE token_hash = ? AND revoked_at IS NULL
            """,
            (now_iso, new_hash, old_hash),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return False

        conn.execute(
            """
            INSERT INTO Refresh_Tokens (
                token_hash, uid, family_id, expires_at, revoked_at, created_at, replaced_by
            ) VALUES (?, ?, ?, ?, NULL, ?, NULL)
            """,
            (new_hash, uid, family_id, expires_at, now_iso),
        )
        conn.commit()
        return True


def revoke_refresh_token_by_hash(
    settings: AuthSettings,
    token_hash: str,
    now_iso: str,
) -> None:
    """Отзывает конкретный refresh-токен при logout (replaced_by остаётся NULL)."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        conn.execute(
            """
            UPDATE Refresh_Tokens
            SET revoked_at = ?
            WHERE token_hash = ? AND revoked_at IS NULL
            """,
            (now_iso, token_hash),
        )
        conn.commit()


def revoke_refresh_family(
    settings: AuthSettings,
    family_id: str,
    now_iso: str,
) -> None:
    """Отзывает все активные токены семейства при обнаружении повторного использования."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        conn.execute(
            """
            UPDATE Refresh_Tokens
            SET revoked_at = ?
            WHERE family_id = ? AND revoked_at IS NULL
            """,
            (now_iso, family_id),
        )
        conn.commit()


def revoke_all_user_refresh_tokens(
    settings: AuthSettings,
    uid: str,
    now_iso: str,
) -> None:
    """Отзывает все активные refresh-токены пользователя (logout-all)."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        conn.execute(
            """
            UPDATE Refresh_Tokens
            SET revoked_at = ?
            WHERE uid = ? AND revoked_at IS NULL
            """,
            (now_iso, uid),
        )
        conn.commit()


def blacklist_access_jti(settings: AuthSettings, jti: str, expires_at: str) -> None:
    """Добавляет jti access-токена в Access_Blacklist (БД) и в in-memory чёрный список."""
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO Access_Blacklist (jti, expires_at)
            VALUES (?, ?)
            """,
            (jti, expires_at),
        )
        conn.commit()
    key = _db_cache_key(settings.USERS_DB_PATH)
    now_ts = time.time()
    exp_ts = _parse_exp_ts(expires_at)
    with _blacklist_lock:
        if key not in _blacklist_by_db:
            _blacklist_by_db[key] = {}
        entries = _blacklist_by_db[key]
        if exp_ts > now_ts:
            entries[jti] = exp_ts
        _prune_expired_entries_locked(entries, now_ts)


def is_jti_blacklisted(settings: AuthSettings, jti: str) -> bool:
    """Проверяет jti только по in-memory чёрному списку (без запроса к SQLite на каждый /auth/check и /auth/me)."""
    key = _db_cache_key(settings.USERS_DB_PATH)
    now_ts = time.time()
    with _blacklist_lock:
        entries = _blacklist_by_db.get(key)
        if entries is not None:
            exp_ts = entries.get(jti)
            if exp_ts is None:
                return False
            if exp_ts <= now_ts:
                entries.pop(jti, None)
                return False
            return True

    # Fallback однократной ленивой загрузки, если init_auth_db ещё не вызывался (например в unit-тестах)
    loaded = _load_blacklist_for_db(settings)
    with _blacklist_lock:
        entries = _blacklist_by_db.get(key, loaded)
        exp_ts = entries.get(jti)
        if exp_ts is None:
            return False
        if exp_ts <= now_ts:
            entries.pop(jti, None)
            return False
        return True

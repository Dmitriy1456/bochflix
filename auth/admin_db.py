"""Слой работы с отдельной SQLite-БД админ-паролей (data/admin.db) и чёрного списка admin_access JWT."""

from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .config import AuthSettings, BASE_DIR
from .db import (
    _db_cache_key,
    _parse_exp_ts,
    _prune_expired_entries_locked,
    get_db_connection,
    to_utc_iso,
    utc_now,
)

ADMIN_SCHEMA_SQL_PATH = BASE_DIR / "db" / "admin_schema.sql"

_admin_blacklist_lock = threading.Lock()
_admin_blacklist_by_db: Dict[str, Dict[str, float]] = {}


def clear_admin_blacklist_cache() -> None:
    """Очищает in-memory кэш отозванных JTI админских токенов."""
    with _admin_blacklist_lock:
        _admin_blacklist_by_db.clear()


def compute_admin_uid_hmac(uid: str, settings: AuthSettings) -> str:
    """Вычисляет детерминированный HMAC-SHA256 для связки с Users.UID без раскрытия UID."""
    pepper = settings.require_admin_uid_pepper()
    return hmac.new(pepper.encode("utf-8"), uid.encode("utf-8"), hashlib.sha256).hexdigest()


def _apply_file_permissions(db_path: Path) -> None:
    try:
        if db_path.exists():
            os.chmod(db_path, 0o600)
    except OSError:
        pass


def init_admin_db(settings: AuthSettings) -> None:
    """Идемпотентно создаёт data/admin.db, применяет db/admin_schema.sql и загружает blacklist JTI."""
    settings.ADMIN_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = ADMIN_SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript(schema_sql)
        conn.commit()
    _apply_file_permissions(settings.ADMIN_DB_PATH)
    purge_expired_admin_blacklist(settings)
    _load_admin_blacklist_for_db(settings)


def ensure_admin_db_schema(settings: AuthSettings) -> None:
    """Гарантирует наличие схемы admin.db (используется лениво при обращении из CLI или тестов)."""
    if not settings.ADMIN_DB_PATH.exists():
        init_admin_db(settings)
        return
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='Admin_Credentials'"
        ).fetchone()
    if tbl is None:
        init_admin_db(settings)


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {
        "uid_hmac": str(row["uid_hmac"]),
        "admin_password_hash": str(row["admin_password_hash"]),
        "is_active": str(row["is_active"]),
        "failed_attempts": int(row["failed_attempts"]),
        "password_reset_required": int(row["password_reset_required"]),
        "admin_session_version": int(row["admin_session_version"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def get_admin_credentials(settings: AuthSettings, uid_hmac: str) -> Optional[Dict[str, Any]]:
    """Возвращает запись админских учётных данных по uid_hmac или None."""
    ensure_admin_db_schema(settings)
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        row = conn.execute(
            """
            SELECT uid_hmac, admin_password_hash, is_active, failed_attempts,
                   password_reset_required, admin_session_version, created_at, updated_at
            FROM Admin_Credentials
            WHERE uid_hmac = ?
            """,
            (uid_hmac,),
        ).fetchone()
    return _row_to_dict(row)


def upsert_admin_credentials(
    settings: AuthSettings,
    uid_hmac: str,
    password_hash: str,
    *,
    is_active: str = "activated",
    password_reset_required: int = 0,
    bump_version: bool = True,
) -> Dict[str, Any]:
    """Создаёт или обновляет запись админ-пароля (для CLI init / reactivate / change-password)."""
    if is_active not in ("activated", "deactivated"):
        raise ValueError("is_active must be 'activated' or 'deactivated'")
    ensure_admin_db_schema(settings)
    now_iso = to_utc_iso(utc_now())
    ver_delta = 1 if bump_version else 0
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute(
            """
            INSERT INTO Admin_Credentials (
                uid_hmac, admin_password_hash, is_active, failed_attempts,
                password_reset_required, admin_session_version, created_at, updated_at
            )
            VALUES (?, ?, ?, 0, ?, ?, ?, ?)
            ON CONFLICT(uid_hmac) DO UPDATE SET
                admin_password_hash = excluded.admin_password_hash,
                is_active = excluded.is_active,
                failed_attempts = 0,
                password_reset_required = excluded.password_reset_required,
                admin_session_version = Admin_Credentials.admin_session_version + ?,
                updated_at = excluded.updated_at
            """,
            (
                uid_hmac,
                password_hash,
                is_active,
                int(password_reset_required),
                ver_delta,
                now_iso,
                now_iso,
                ver_delta,
            ),
        )
        row = conn.execute(
            """
            SELECT uid_hmac, admin_password_hash, is_active, failed_attempts,
                   password_reset_required, admin_session_version, created_at, updated_at
            FROM Admin_Credentials
            WHERE uid_hmac = ?
            """,
            (uid_hmac,),
        ).fetchone()
        conn.commit()
    result = _row_to_dict(row)
    assert result is not None
    return result


def deactivate_admin_credentials(settings: AuthSettings, uid_hmac: str) -> bool:
    """Переводит запись в is_active='deactivated', требует смену пароля и отзывает активные админ-сессии."""
    ensure_admin_db_schema(settings)
    now_iso = to_utc_iso(utc_now())
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        cur = conn.execute(
            """
            UPDATE Admin_Credentials
            SET is_active = 'deactivated',
                password_reset_required = 1,
                admin_session_version = admin_session_version + 1,
                updated_at = ?
            WHERE uid_hmac = ?
            """,
            (now_iso, uid_hmac),
        )
        conn.commit()
        return cur.rowcount > 0


def record_admin_failed_attempt(
    settings: AuthSettings,
    uid_hmac: str,
    max_attempts: int,
) -> Tuple[int, bool]:
    """Атомарно увеличивает счётчик ошибок; при достижении max_attempts выставляет is_active='deactivated'."""
    ensure_admin_db_schema(settings)
    now_iso = to_utc_iso(utc_now())
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        row = conn.execute(
            "SELECT failed_attempts, is_active FROM Admin_Credentials WHERE uid_hmac = ?",
            (uid_hmac,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return 0, False

        current_attempts = int(row["failed_attempts"] or 0)
        new_attempts = current_attempts + 1
        should_deactivate = new_attempts >= max_attempts or str(row["is_active"]) != "activated"

        if should_deactivate:
            conn.execute(
                """
                UPDATE Admin_Credentials
                SET failed_attempts = ?,
                    is_active = 'deactivated',
                    password_reset_required = 1,
                    admin_session_version = admin_session_version + 1,
                    updated_at = ?
                WHERE uid_hmac = ?
                """,
                (new_attempts, now_iso, uid_hmac),
            )
        else:
            conn.execute(
                """
                UPDATE Admin_Credentials
                SET failed_attempts = ?,
                    updated_at = ?
                WHERE uid_hmac = ?
                """,
                (new_attempts, now_iso, uid_hmac),
            )
        conn.commit()
        return new_attempts, should_deactivate


def reset_admin_failed_attempts(
    settings: AuthSettings,
    uid_hmac: str,
    new_hash: Optional[str] = None,
) -> None:
    """Сбрасывает счётчик неудачных попыток после успешного входа (и обновляет хэш при необходимости)."""
    ensure_admin_db_schema(settings)
    now_iso = to_utc_iso(utc_now())
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        if new_hash is not None:
            conn.execute(
                """
                UPDATE Admin_Credentials
                SET failed_attempts = 0,
                    admin_password_hash = ?,
                    updated_at = ?
                WHERE uid_hmac = ?
                """,
                (new_hash, now_iso, uid_hmac),
            )
        else:
            conn.execute(
                """
                UPDATE Admin_Credentials
                SET failed_attempts = 0,
                    updated_at = ?
                WHERE uid_hmac = ?
                """,
                (now_iso, uid_hmac),
            )
        conn.commit()


def _load_admin_blacklist_for_db(settings: AuthSettings) -> Dict[str, float]:
    ensure_admin_db_schema(settings)
    now_ts = time.time()
    now_iso = to_utc_iso(utc_now())
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        rows = conn.execute(
            "SELECT jti, expires_at FROM Admin_Access_Blacklist WHERE expires_at > ?",
            (now_iso,),
        ).fetchall()
    loaded: Dict[str, float] = {}
    for row in rows:
        exp_ts = _parse_exp_ts(row["expires_at"])
        if exp_ts > now_ts:
            loaded[str(row["jti"])] = exp_ts
    key = _db_cache_key(settings.ADMIN_DB_PATH)
    with _admin_blacklist_lock:
        _admin_blacklist_by_db[key] = loaded
    return loaded


def purge_expired_admin_blacklist(settings: AuthSettings) -> None:
    """Удаляет просроченные записи из Admin_Access_Blacklist в БД и памяти."""
    now_iso = to_utc_iso(utc_now())
    now_ts = time.time()
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        conn.execute("DELETE FROM Admin_Access_Blacklist WHERE expires_at <= ?", (now_iso,))
        conn.commit()
    key = _db_cache_key(settings.ADMIN_DB_PATH)
    with _admin_blacklist_lock:
        entries = _admin_blacklist_by_db.get(key)
        if entries is not None:
            _prune_expired_entries_locked(entries, now_ts)


def blacklist_admin_jti(settings: AuthSettings, jti: str, expires_at: str) -> None:
    """Добавляет jti админского токена в Admin_Access_Blacklist (БД + память)."""
    ensure_admin_db_schema(settings)
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO Admin_Access_Blacklist (jti, expires_at)
            VALUES (?, ?)
            """,
            (jti, expires_at),
        )
        conn.commit()
    key = _db_cache_key(settings.ADMIN_DB_PATH)
    now_ts = time.time()
    exp_ts = _parse_exp_ts(expires_at)
    with _admin_blacklist_lock:
        if key not in _admin_blacklist_by_db:
            _admin_blacklist_by_db[key] = {}
        entries = _admin_blacklist_by_db[key]
        if exp_ts > now_ts:
            entries[jti] = exp_ts
        _prune_expired_entries_locked(entries, now_ts)


def is_admin_jti_blacklisted(settings: AuthSettings, jti: str) -> bool:
    """Проверяет отзыв admin_access jti по in-memory чёрному списку (с ленивой загрузкой)."""
    key = _db_cache_key(settings.ADMIN_DB_PATH)
    now_ts = time.time()
    with _admin_blacklist_lock:
        entries = _admin_blacklist_by_db.get(key)
        if entries is not None:
            exp_ts = entries.get(jti)
            if exp_ts is None:
                return False
            if exp_ts <= now_ts:
                entries.pop(jti, None)
                return False
            return True

    loaded = _load_admin_blacklist_for_db(settings)
    with _admin_blacklist_lock:
        entries = _admin_blacklist_by_db.get(key, loaded)
        exp_ts = entries.get(jti)
        if exp_ts is None:
            return False
        if exp_ts <= now_ts:
            entries.pop(jti, None)
            return False
        return True

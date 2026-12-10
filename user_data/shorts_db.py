"""Слой SQLite и кэшей в памяти для системы шортов и баллов фильма."""

from __future__ import annotations

import logging
import os
import random
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from auth.config import AuthSettings, get_settings

from .db import (
    ListLimitReachedError,
    MovieNotFoundError,
    UserNotFoundError,
    _detect_movies_pk_type,
    _user_exists,
    open_connection,
    to_utc_iso,
    utc_now,
)
from .shorts_config import (
    MAX_COUNTS_CACHE_ENTRIES,
    MAX_SAVED_SHORTS,
    MAX_SHORTS_HISTORY,
    SHORTS_COUNTS_CACHE_TTL_SEC,
    SHORTS_FEED_CACHE_TTL_SEC,
    build_short_share_url,
    get_media_dir,
)

logger = logging.getLogger("cinema.user_data.shorts_db")

_SHORT_PATH_PREFIX = "/media/shorts/"
_ALLOWED_SHORT_EXTENSIONS = {".mp4", ".webm"}
_FORBIDDEN_PATH_CHARS = set("\\\x00\r\n?#%:")

_cache_lock = threading.Lock()
# db_key -> (expires_monotonic, tuple[(shorts_id, movie_id, created_at), ...])
_feed_cache: Dict[str, Tuple[float, Tuple[Tuple[int, int, str], ...]]] = {}
# db_key -> OrderedDict[shorts_id, (expires_monotonic, likes, dislikes)]
_counts_cache: Dict[str, OrderedDict[int, Tuple[float, int, int]]] = {}


class ShortNotFoundError(Exception):
    """Шорт не найден в таблице Shorts."""


class InvalidShortPathError(Exception):
    """Некорректный формат shorts_path или выход за пределы каталога шортов."""


class ShortFileNotFoundError(Exception):
    """Видеофайл шорта отсутствует на диске."""


class ShortPathExistsError(Exception):
    """Шорт с таким shorts_path уже зарегистрирован."""


def _db_cache_key(db_path: Path) -> str:
    resolved = Path(db_path).resolve()
    try:
        st = os.stat(resolved)
        return f"{resolved}:{st.st_dev}:{st.st_ino}"
    except OSError:
        return str(resolved)


def reset_shorts_caches() -> None:
    """Полностью очищает in-memory кэши ленты и счётчиков (для тестов)."""
    with _cache_lock:
        _feed_cache.clear()
        _counts_cache.clear()


def invalidate_shorts_feed_cache(settings: Optional[AuthSettings] = None) -> None:
    """Инвалидирует кэш списка шортов для текущей БД фильмов."""
    cfg = settings or get_settings()
    key = _db_cache_key(cfg.MOVIES_DB_PATH)
    with _cache_lock:
        _feed_cache.pop(key, None)


def invalidate_short_counts_cache(
    settings: Optional[AuthSettings] = None,
    shorts_ids: Optional[Iterable[int]] = None,
) -> None:
    """Инвалидирует кэш счётчиков лайков/дизлайков для указанных шортов (или всей БД)."""
    cfg = settings or get_settings()
    key = _db_cache_key(cfg.USERS_DB_PATH)
    with _cache_lock:
        bucket = _counts_cache.get(key)
        if bucket is None:
            return
        if shorts_ids is None:
            _counts_cache.pop(key, None)
            return
        for sid in shorts_ids:
            bucket.pop(int(sid), None)


def validate_short_path_format(raw_path: str) -> str:
    """Проверяет формат shorts_path: /media/shorts/... без '..' и с расширением .mp4/.webm."""
    if not isinstance(raw_path, str):
        raise InvalidShortPathError("shorts_path must be a string")

    path = raw_path.strip()
    if not path or len(path) > 500:
        raise InvalidShortPathError("shorts_path must be between 1 and 500 characters")

    if any(ord(ch) < 32 or ch in _FORBIDDEN_PATH_CHARS for ch in path):
        raise InvalidShortPathError("shorts_path contains forbidden characters")

    if ".." in path:
        raise InvalidShortPathError("shorts_path must not contain '..'")

    if not path.startswith(_SHORT_PATH_PREFIX):
        raise InvalidShortPathError("shorts_path must start with '/media/shorts/'")

    rel = path[len(_SHORT_PATH_PREFIX):]
    if not rel or rel.startswith("/") or "//" in rel:
        raise InvalidShortPathError("shorts_path has an invalid relative file path")

    segments = rel.split("/")
    if any(not seg or seg in (".", "..") for seg in segments):
        raise InvalidShortPathError("shorts_path contains invalid path segments")

    rel_path = Path(rel)
    if rel_path.suffix.lower() not in _ALLOWED_SHORT_EXTENSIONS or not rel_path.stem:
        raise InvalidShortPathError("shorts_path must end with .mp4 or .webm")

    return path


def validate_short_file_on_disk(shorts_path: str, media_dir: Optional[Path] = None) -> Path:
    """Проверяет формат shorts_path, отсутствие symlink-выхода за пределы media/shorts/ и наличие файла."""
    clean_path = validate_short_path_format(shorts_path)
    base_media = (media_dir or get_media_dir()).resolve()
    shorts_root = (base_media / "shorts").resolve()
    rel = clean_path[len(_SHORT_PATH_PREFIX):]

    try:
        candidate = (shorts_root / rel).resolve()
    except OSError as exc:
        raise InvalidShortPathError("Invalid shorts_path filesystem target") from exc

    if not candidate.is_relative_to(shorts_root):
        raise InvalidShortPathError("Path escapes media/shorts directory")

    if not candidate.is_file():
        raise ShortFileNotFoundError("Short video file does not exist on disk")

    return candidate


def ensure_shorts_user_schema(conn: sqlite3.Connection) -> None:
    """Идемпотентно создаёт таблицы шортов/баллов и триггер очистки в БД пользователей."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS Shorts_Reactions (
            uid        TEXT NOT NULL,
            shorts_id  INTEGER NOT NULL,
            reaction   INTEGER NOT NULL CHECK (reaction IN (1, -1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (uid, shorts_id),
            FOREIGN KEY (uid) REFERENCES Users(UID) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_shorts_reactions_short_reaction
            ON Shorts_Reactions (shorts_id, reaction);

        CREATE TABLE IF NOT EXISTS Shorts_Saved (
            uid       TEXT NOT NULL,
            shorts_id INTEGER NOT NULL,
            added_at  TEXT NOT NULL,
            PRIMARY KEY (uid, shorts_id),
            FOREIGN KEY (uid) REFERENCES Users(UID) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_shorts_saved_uid_added
            ON Shorts_Saved (uid, added_at DESC);

        CREATE TABLE IF NOT EXISTS Shorts_History (
            uid        TEXT NOT NULL,
            shorts_id  INTEGER NOT NULL,
            watched_at TEXT NOT NULL,
            PRIMARY KEY (uid, shorts_id),
            FOREIGN KEY (uid) REFERENCES Users(UID) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_shorts_history_uid_watched
            ON Shorts_History (uid, watched_at DESC);

        CREATE TABLE IF NOT EXISTS Shorts_Points (
            uid          TEXT NOT NULL,
            shorts_id    INTEGER NOT NULL,
            movie_id     INTEGER NOT NULL,
            contribution INTEGER NOT NULL CHECK (contribution BETWEEN -2 AND 2),
            updated_at   TEXT NOT NULL,
            PRIMARY KEY (uid, shorts_id),
            FOREIGN KEY (uid) REFERENCES Users(UID) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_shorts_points_uid_movie
            ON Shorts_Points (uid, movie_id);

        CREATE INDEX IF NOT EXISTS idx_shorts_points_movie
            ON Shorts_Points (movie_id);

        CREATE INDEX IF NOT EXISTS idx_shorts_points_shorts
            ON Shorts_Points (shorts_id);

        CREATE TABLE IF NOT EXISTS Movie_Points (
            movie_id   INTEGER PRIMARY KEY,
            points     INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );

        CREATE TRIGGER IF NOT EXISTS trg_users_before_delete_movie_points
        BEFORE DELETE ON Users
        BEGIN
            UPDATE Movie_Points
            SET points = points - COALESCE(
                    (SELECT SUM(sp.contribution)
                     FROM Shorts_Points sp
                     WHERE sp.uid = OLD.UID AND sp.movie_id = Movie_Points.movie_id),
                    0
                ),
                updated_at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')
            WHERE movie_id IN (
                SELECT DISTINCT sp.movie_id
                FROM Shorts_Points sp
                WHERE sp.uid = OLD.UID
            );
        END;
        """
    )
    conn.execute("PRAGMA foreign_keys = ON;")


def init_shorts_movies_db(settings: Optional[AuthSettings] = None) -> None:
    """Идемпотентно создаёт таблицу Shorts и её индексы в базе фильмов (если есть таблица movies)."""
    cfg = settings or get_settings()
    movies_db = Path(cfg.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return

    with open_connection(movies_db, cfg.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as rconn:
        has_movies = rconn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='movies' LIMIT 1"
        ).fetchone()
        if has_movies is None:
            return
        existing_objects = {
            (r["type"], r["name"])
            for r in rconn.execute(
                "SELECT type, name FROM sqlite_master WHERE name IN ('Shorts', 'idx_shorts_movie_shorts', 'idx_shorts_created_at')"
            ).fetchall()
        }
        has_desc = False
        if ("table", "Shorts") in existing_objects:
            cols = {str(c["name"]) for c in rconn.execute("PRAGMA table_info(Shorts)").fetchall()}
            has_desc = "description" in cols
        if {
            ("table", "Shorts"),
            ("index", "idx_shorts_movie_shorts"),
            ("index", "idx_shorts_created_at"),
        }.issubset(existing_objects) and has_desc:
            return

    movies_pk_type = _detect_movies_pk_type(cfg)
    if "INT" not in movies_pk_type:
        logger.warning("Unexpected movies.id type=%s; expected INTEGER", movies_pk_type)

    with open_connection(movies_db, cfg.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS Shorts (
                shorts_id   INTEGER PRIMARY KEY AUTOINCREMENT,
                movie_id    INTEGER NOT NULL,
                shorts_path TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                created_at  TEXT NOT NULL,
                FOREIGN KEY (movie_id) REFERENCES movies(id) ON DELETE CASCADE
            )
            """
        )
        short_cols = {str(c["name"]) for c in conn.execute("PRAGMA table_info(Shorts)").fetchall()}
        if "description" not in short_cols:
            conn.execute("ALTER TABLE Shorts ADD COLUMN description TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_shorts_movie_shorts ON Shorts (movie_id, shorts_id);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_shorts_created_at ON Shorts (created_at);"
        )
        conn.commit()


def init_shorts_db(settings: Optional[AuthSettings] = None) -> None:
    """Идемпотентная инициализация таблиц шортов и баллов в обеих БД."""
    cfg = settings or get_settings()
    cfg.USERS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open_connection(cfg.USERS_DB_PATH, cfg.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        ensure_shorts_user_schema(conn)
        conn.commit()
    init_shorts_movies_db(cfg)


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _has_orphaned_short_rows(settings: AuthSettings, shorts_ids: Sequence[int]) -> List[int]:
    """Проверяет (readonly), есть ли осиротевшие записи в user DB для указанных shorts_id."""
    unique_ids = list(dict.fromkeys(int(sid) for sid in shorts_ids if int(sid) > 0))
    if not unique_ids or not Path(settings.USERS_DB_PATH).is_file():
        return []

    found: Set[int] = set()
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        chunk_size = 450
        for idx in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[idx:idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            for tbl in ("Shorts_Reactions", "Shorts_Saved", "Shorts_History", "Shorts_Points"):
                if not _has_table(conn, tbl):
                    continue
                rows = conn.execute(
                    f"SELECT DISTINCT shorts_id FROM {tbl} WHERE shorts_id IN ({placeholders})",
                    chunk,
                ).fetchall()
                for r in rows:
                    found.add(int(r["shorts_id"]))
    return sorted(found)


def cleanup_deleted_shorts_user_data(
    settings: AuthSettings,
    shorts_ids: Sequence[int],
) -> Dict[str, int]:
    """Удаляет реакции, сохранения и вклады удалённых шортов и вычитает их из Movie_Points."""
    unique_ids = list(dict.fromkeys(int(sid) for sid in shorts_ids if int(sid) > 0))
    result = {
        "removed_reactions": 0,
        "removed_saved": 0,
        "removed_contributions": 0,
        "points_subtracted": 0,
    }
    if not unique_ids or not Path(settings.USERS_DB_PATH).is_file():
        return result

    now_iso = to_utc_iso(utc_now())
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            chunk_size = 450
            for idx in range(0, len(unique_ids), chunk_size):
                chunk = unique_ids[idx:idx + chunk_size]
                placeholders = ",".join("?" for _ in chunk)

                if _has_table(conn, "Shorts_Points") and _has_table(conn, "Movie_Points"):
                    contrib_rows = conn.execute(
                        f"""
                        SELECT movie_id, SUM(contribution) AS total_contrib
                        FROM Shorts_Points
                        WHERE shorts_id IN ({placeholders})
                        GROUP BY movie_id
                        """,
                        chunk,
                    ).fetchall()
                    for crow in contrib_rows:
                        total_contrib = int(crow["total_contrib"] or 0)
                        if total_contrib != 0:
                            conn.execute(
                                """
                                UPDATE Movie_Points
                                SET points = points - ?, updated_at = ?
                                WHERE movie_id = ?
                                """,
                                (total_contrib, now_iso, int(crow["movie_id"])),
                            )
                            result["points_subtracted"] += total_contrib

                if _has_table(conn, "Shorts_Reactions"):
                    cur_r = conn.execute(
                        f"DELETE FROM Shorts_Reactions WHERE shorts_id IN ({placeholders})",
                        chunk,
                    )
                    result["removed_reactions"] += max(0, int(cur_r.rowcount))

                if _has_table(conn, "Shorts_Saved"):
                    cur_s = conn.execute(
                        f"DELETE FROM Shorts_Saved WHERE shorts_id IN ({placeholders})",
                        chunk,
                    )
                    result["removed_saved"] += max(0, int(cur_s.rowcount))

                if _has_table(conn, "Shorts_History"):
                    conn.execute(
                        f"DELETE FROM Shorts_History WHERE shorts_id IN ({placeholders})",
                        chunk,
                    )

                if _has_table(conn, "Shorts_Points"):
                    cur_p = conn.execute(
                        f"DELETE FROM Shorts_Points WHERE shorts_id IN ({placeholders})",
                        chunk,
                    )
                    result["removed_contributions"] += max(0, int(cur_p.rowcount))

            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    invalidate_short_counts_cache(settings, unique_ids)
    return result


def _load_feed_catalog(settings: AuthSettings) -> Tuple[Tuple[int, int, str], ...]:
    """Возвращает отсортированный по shorts_id список (shorts_id, movie_id, created_at) из кэша (TTL 45 с) или БД."""
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return ()

    cache_key = _db_cache_key(movies_db)
    now_mono = time.monotonic()
    with _cache_lock:
        cached = _feed_cache.get(cache_key)
        if cached is not None and cached[0] > now_mono:
            return cached[1]

    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        if not _has_table(mconn, "Shorts"):
            return ()
        rows = mconn.execute(
            """
            SELECT shorts_id, movie_id, created_at
            FROM Shorts
            ORDER BY shorts_id ASC
            """
        ).fetchall()
        data = tuple(
            (int(r["shorts_id"]), int(r["movie_id"]), str(r["created_at"]))
            for r in rows
        )

    with _cache_lock:
        _feed_cache[cache_key] = (time.monotonic() + SHORTS_FEED_CACHE_TTL_SEC, data)
    return data


def _fetch_reaction_counts_batch(
    settings: AuthSettings,
    conn: sqlite3.Connection,
    shorts_ids: Sequence[int],
) -> Dict[int, Tuple[int, int]]:
    """Возвращает {shorts_id: (likes, dislikes)}, используя кэш (TTL 12 с) и один COUNT-запрос на промахи."""
    unique_ids = list(dict.fromkeys(int(sid) for sid in shorts_ids if int(sid) > 0))
    if not unique_ids:
        return {}

    cache_key = _db_cache_key(settings.USERS_DB_PATH)
    now_mono = time.monotonic()
    counts: Dict[int, Tuple[int, int]] = {}
    misses: List[int] = []

    with _cache_lock:
        bucket = _counts_cache.get(cache_key)
        if bucket is not None:
            for sid in unique_ids:
                entry = bucket.get(sid)
                if entry is not None and entry[0] > now_mono:
                    bucket.move_to_end(sid)
                    counts[sid] = (entry[1], entry[2])
                else:
                    if entry is not None:
                        bucket.pop(sid, None)
                    misses.append(sid)
        else:
            misses = list(unique_ids)

    if misses:
        fetched: Dict[int, Tuple[int, int]] = {sid: (0, 0) for sid in misses}
        if _has_table(conn, "Shorts_Reactions"):
            chunk_size = 450
            for idx in range(0, len(misses), chunk_size):
                chunk = misses[idx:idx + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT shorts_id,
                           SUM(CASE WHEN reaction = 1 THEN 1 ELSE 0 END) AS likes,
                           SUM(CASE WHEN reaction = -1 THEN 1 ELSE 0 END) AS dislikes
                    FROM Shorts_Reactions
                    WHERE shorts_id IN ({placeholders})
                    GROUP BY shorts_id
                    """,
                    chunk,
                ).fetchall()
                for r in rows:
                    fetched[int(r["shorts_id"])] = (
                        int(r["likes"] or 0),
                        int(r["dislikes"] or 0),
                    )

        exp_mono = time.monotonic() + SHORTS_COUNTS_CACHE_TTL_SEC
        with _cache_lock:
            bucket = _counts_cache.setdefault(cache_key, OrderedDict())
            for sid, (lk, dlk) in fetched.items():
                bucket[sid] = (exp_mono, lk, dlk)
                bucket.move_to_end(sid)
                counts[sid] = (lk, dlk)
            while len(bucket) > MAX_COUNTS_CACHE_ENTRIES:
                bucket.popitem(last=False)

    return counts


def _fetch_movie_points_batch(
    conn: sqlite3.Connection,
    movie_ids: Sequence[int],
) -> Dict[int, int]:
    """Загружает баллы фильмов одним IN-запросом."""
    unique_mids = list(dict.fromkeys(int(mid) for mid in movie_ids if int(mid) > 0))
    if not unique_mids or not _has_table(conn, "Movie_Points"):
        return {int(mid): 0 for mid in unique_mids}

    points_map: Dict[int, int] = {mid: 0 for mid in unique_mids}
    chunk_size = 450
    for idx in range(0, len(unique_mids), chunk_size):
        chunk = unique_mids[idx:idx + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT movie_id, points FROM Movie_Points WHERE movie_id IN ({placeholders})",
            chunk,
        ).fetchall()
        for r in rows:
            points_map[int(r["movie_id"])] = int(r["points"])
    return points_map


def _build_short_cards(
    settings: AuthSettings,
    ordered_short_ids: Sequence[int],
    uid: Optional[str],
) -> Tuple[List[Dict[str, Any]], List[int]]:
    """Собирает карточки шортов в заданном порядке, возвращая (cards, missing_short_ids)."""
    target_ids = list(dict.fromkeys(int(sid) for sid in ordered_short_ids if int(sid) > 0))
    if not target_ids:
        return [], []

    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return [], list(target_ids)

    shorts_rows_by_id: Dict[int, sqlite3.Row] = {}
    movies_by_id: Dict[int, Tuple[str, Optional[str], Optional[str], Optional[str]]] = {}

    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        if not _has_table(mconn, "Shorts") or not _has_table(mconn, "movies"):
            return [], list(target_ids)

        movie_cols = {str(c["name"]) for c in mconn.execute("PRAGMA table_info(movies)").fetchall()}
        short_cols = {str(c["name"]) for c in mconn.execute("PRAGMA table_info(Shorts)").fetchall()}
        poster_expr = "poster_url" if "poster_url" in movie_cols else "NULL AS poster_url"
        desc_expr = "description" if "description" in movie_cols else "NULL AS description"
        short_desc_expr = "COALESCE(description, '') AS description" if "description" in short_cols else "'' AS description"

        chunk_size = 450
        for idx in range(0, len(target_ids), chunk_size):
            chunk = target_ids[idx:idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            srows = mconn.execute(
                f"""
                SELECT shorts_id, movie_id, shorts_path, {short_desc_expr}, created_at
                FROM Shorts
                WHERE shorts_id IN ({placeholders})
                """,
                chunk,
            ).fetchall()
            for r in srows:
                shorts_rows_by_id[int(r["shorts_id"])] = r

        movie_ids = list(
            dict.fromkeys(int(r["movie_id"]) for r in shorts_rows_by_id.values())
        )
        for idx in range(0, len(movie_ids), chunk_size):
            chunk = movie_ids[idx:idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            mrows = mconn.execute(
                f"SELECT id, title, pnr, {poster_expr}, {desc_expr} FROM movies WHERE id IN ({placeholders})",
                chunk,
            ).fetchall()
            for mr in mrows:
                movies_by_id[int(mr["id"])] = (
                    str(mr["title"] or ""),
                    str(mr["pnr"]) if mr["pnr"] is not None else None,
                    str(mr["poster_url"]) if mr["poster_url"] else None,
                    str(mr["description"]) if mr["description"] else None,
                )

    valid_ids: List[int] = []
    missing_ids: List[int] = []
    valid_movie_ids: List[int] = []

    for sid in target_ids:
        srow = shorts_rows_by_id.get(sid)
        if srow is None or int(srow["movie_id"]) not in movies_by_id:
            missing_ids.append(sid)
            continue
        valid_ids.append(sid)
        valid_movie_ids.append(int(srow["movie_id"]))

    if not valid_ids:
        return [], missing_ids

    counts_map: Dict[int, Tuple[int, int]] = {}
    movie_points_map: Dict[int, int] = {}
    my_reactions_map: Dict[int, int] = {}
    saved_set: Set[int] = set()

    if Path(settings.USERS_DB_PATH).is_file():
        with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as uconn:
            counts_map = _fetch_reaction_counts_batch(settings, uconn, valid_ids)
            movie_points_map = _fetch_movie_points_batch(uconn, valid_movie_ids)

            if uid is not None:
                chunk_size = 450
                for idx in range(0, len(valid_ids), chunk_size):
                    chunk = valid_ids[idx:idx + chunk_size]
                    placeholders = ",".join("?" for _ in chunk)
                    if _has_table(uconn, "Shorts_Reactions"):
                        rrows = uconn.execute(
                            f"""
                            SELECT shorts_id, reaction
                            FROM Shorts_Reactions
                            WHERE uid = ? AND shorts_id IN ({placeholders})
                            """,
                            (uid, *chunk),
                        ).fetchall()
                        for rr in rrows:
                            my_reactions_map[int(rr["shorts_id"])] = int(rr["reaction"])
                    if _has_table(uconn, "Shorts_Saved"):
                        sav_rows = uconn.execute(
                            f"""
                            SELECT shorts_id
                            FROM Shorts_Saved
                            WHERE uid = ? AND shorts_id IN ({placeholders})
                            """,
                            (uid, *chunk),
                        ).fetchall()
                        for sr in sav_rows:
                            saved_set.add(int(sr["shorts_id"]))

    cards: List[Dict[str, Any]] = []
    for sid in valid_ids:
        srow = shorts_rows_by_id[sid]
        mid = int(srow["movie_id"])
        mtitle, mpnr, mposter, mdesc = movies_by_id[mid]
        likes, dislikes = counts_map.get(sid, (0, 0))
        cards.append(
            {
                "shorts_id": sid,
                "movie_id": mid,
                "movie_pnr": mpnr,
                "movie_title": mtitle,
                "movie_poster_url": mposter,
                "movie_description": mdesc,
                "description": str(srow["description"] or "").strip(),
                "video_url": str(srow["shorts_path"]),
                "created_at": str(srow["created_at"]),
                "likes": likes,
                "dislikes": dislikes,
                "movie_points": movie_points_map.get(mid, 0),
                "my_reaction": my_reactions_map.get(sid, 0) if uid is not None else 0,
                "is_saved": (sid in saved_set) if uid is not None else False,
            }
        )
    return cards, missing_ids


def _order_feed_ids(
    catalog: Tuple[Tuple[int, int, str], ...],
    movie_id: Optional[int],
    seed: int,
) -> List[int]:
    if not catalog:
        return []
    if movie_id is None:
        ordered = [item[0] for item in catalog]
        random.Random(seed).shuffle(ordered)
        return ordered

    primary = sorted(
        (item for item in catalog if item[1] == movie_id),
        key=lambda item: (item[2], item[0]),
    )
    others = [item[0] for item in catalog if item[1] != movie_id]
    random.Random(seed).shuffle(others)
    return [item[0] for item in primary] + others


def get_shorts_feed(
    settings: AuthSettings,
    uid: Optional[str],
    movie_id: Optional[int] = None,
    seed: Optional[int] = None,
    cursor: int = 0,
    limit: int = 10,
) -> Dict[str, Any]:
    """Возвращает детерминированную (по seed) страницу ленты шортов."""
    resolved_seed = secrets.randbelow(2_147_483_648) if seed is None else int(seed)

    for _attempt in range(2):
        catalog = _load_feed_catalog(settings)
        ordered_ids = _order_feed_ids(catalog, movie_id, resolved_seed)
        if cursor >= len(ordered_ids):
            return {
                "items": [],
                "next_cursor": None,
                "has_more": False,
                "seed": resolved_seed,
            }

        page_ids = ordered_ids[cursor: cursor + limit]
        cards, missing_ids = _build_short_cards(settings, page_ids, uid)
        if not missing_ids:
            next_pos = cursor + len(page_ids)
            has_more = next_pos < len(ordered_ids)
            return {
                "items": cards,
                "next_cursor": next_pos if has_more else None,
                "has_more": has_more,
                "seed": resolved_seed,
            }

        invalidate_shorts_feed_cache(settings)
        orphans = _has_orphaned_short_rows(settings, missing_ids)
        if orphans:
            cleanup_deleted_shorts_user_data(settings, orphans)

    # Fallback если после повторного чтения часть шортов исчезла
    catalog = _load_feed_catalog(settings)
    ordered_ids = _order_feed_ids(catalog, movie_id, resolved_seed)
    if cursor >= len(ordered_ids):
        return {"items": [], "next_cursor": None, "has_more": False, "seed": resolved_seed}
    page_ids = ordered_ids[cursor: cursor + limit]
    cards, _ = _build_short_cards(settings, page_ids, uid)
    next_pos = cursor + len(page_ids)
    has_more = next_pos < len(ordered_ids)
    return {
        "items": cards,
        "next_cursor": next_pos if has_more else None,
        "has_more": has_more,
        "seed": resolved_seed,
    }


def get_short_by_id(
    settings: AuthSettings,
    shorts_id: int,
    uid: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Возвращает карточку одного шорта или None (с ленивой очисткой сирот при 404)."""
    cards, missing_ids = _build_short_cards(settings, [shorts_id], uid)
    if cards:
        return cards[0]
    if missing_ids:
        orphans = _has_orphaned_short_rows(settings, missing_ids)
        if orphans:
            cleanup_deleted_shorts_user_data(settings, orphans)
    return None


# ==============================================================================
# ЭТАП 3 И ЭТАП 3A: РЕАКЦИИ, БАЛЛЫ ФИЛЬМА, СОХРАНЕНИЕ И ШЕРИНГ
# ==============================================================================

_REACTION_DELTA: Dict[Tuple[int, int], int] = {
    (0, 1): 2,
    (0, -1): -2,
    (1, 0): -1,
    (-1, 0): 1,
    (1, -1): -3,
    (-1, 1): 3,
    (0, 0): 0,
    (1, 1): 0,
    (-1, -1): 0,
}


def _get_short_movie_id(settings: AuthSettings, shorts_id: int) -> Optional[int]:
    """Возвращает movie_id существующего шорта (чей фильм тоже существует) или None."""
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return None
    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        if not _has_table(mconn, "Shorts") or not _has_table(mconn, "movies"):
            return None
        row = mconn.execute(
            """
            SELECT s.movie_id
            FROM Shorts s
            INNER JOIN movies m ON m.id = s.movie_id
            WHERE s.shorts_id = ?
            LIMIT 1
            """,
            (int(shorts_id),),
        ).fetchone()
        return int(row["movie_id"]) if row is not None else None


def _ensure_short_exists_or_cleanup(settings: AuthSettings, shorts_id: int) -> int:
    """Проверяет существование шорта, иначе лениво чистит сироты и бросает ShortNotFoundError."""
    movie_id = _get_short_movie_id(settings, shorts_id)
    if movie_id is None:
        orphans = _has_orphaned_short_rows(settings, [shorts_id])
        if orphans:
            cleanup_deleted_shorts_user_data(settings, orphans)
        raise ShortNotFoundError(f"Short {shorts_id} not found")
    return movie_id


def _read_live_reaction_counts_in_tx(conn: sqlite3.Connection, shorts_id: int) -> Tuple[int, int]:
    row = conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN reaction = 1 THEN 1 ELSE 0 END), 0) AS likes,
            COALESCE(SUM(CASE WHEN reaction = -1 THEN 1 ELSE 0 END), 0) AS dislikes
        FROM Shorts_Reactions
        WHERE shorts_id = ?
        """,
        (int(shorts_id),),
    ).fetchone()
    if row is None:
        return 0, 0
    return int(row["likes"] or 0), int(row["dislikes"] or 0)


def _read_movie_points_in_tx(conn: sqlite3.Connection, movie_id: int) -> int:
    row = conn.execute(
        "SELECT points FROM Movie_Points WHERE movie_id = ? LIMIT 1",
        (int(movie_id),),
    ).fetchone()
    return int(row["points"]) if row is not None else 0


def apply_short_reaction(
    settings: AuthSettings,
    uid: str,
    shorts_id: int,
    target_reaction: int,
    *,
    include_meta: bool = False,
) -> Dict[str, Any]:
    """Атомарно (BEGIN IMMEDIATE) обновляет Shorts_Reactions, Shorts_Points и Movie_Points."""
    if target_reaction not in (-1, 0, 1):
        raise ValueError("target_reaction must be -1, 0 or 1")

    movie_id = _ensure_short_exists_or_cleanup(settings, shorts_id)
    changed = False

    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            if not _user_exists(conn, uid):
                conn.rollback()
                raise UserNotFoundError("User no longer exists")

            rrow = conn.execute(
                "SELECT reaction FROM Shorts_Reactions WHERE uid = ? AND shorts_id = ? LIMIT 1",
                (uid, int(shorts_id)),
            ).fetchone()
            old_reaction = int(rrow["reaction"]) if rrow is not None else 0

            prow = conn.execute(
                "SELECT contribution FROM Shorts_Points WHERE uid = ? AND shorts_id = ? LIMIT 1",
                (uid, int(shorts_id)),
            ).fetchone()
            old_contribution = int(prow["contribution"]) if prow is not None else 0

            if old_reaction == target_reaction:
                likes, dislikes = _read_live_reaction_counts_in_tx(conn, shorts_id)
                movie_points = _read_movie_points_in_tx(conn, movie_id)
                conn.rollback()
                out = {
                    "my_reaction": old_reaction,
                    "likes": likes,
                    "dislikes": dislikes,
                    "movie_id": movie_id,
                    "movie_points": movie_points,
                    "my_contribution": old_contribution,
                    "points_delta": 0,
                }
                if include_meta:
                    out["_old_reaction"] = old_reaction
                return out

            raw_delta = _REACTION_DELTA[(old_reaction, target_reaction)]
            new_contribution = max(-2, min(2, old_contribution + raw_delta))
            points_delta = new_contribution - old_contribution
            now_iso = to_utc_iso(utc_now())

            if target_reaction == 0:
                conn.execute(
                    "DELETE FROM Shorts_Reactions WHERE uid = ? AND shorts_id = ?",
                    (uid, int(shorts_id)),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO Shorts_Reactions (uid, shorts_id, reaction, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(uid, shorts_id) DO UPDATE SET
                        reaction = excluded.reaction,
                        updated_at = excluded.updated_at
                    """,
                    (uid, int(shorts_id), int(target_reaction), now_iso, now_iso),
                )

            conn.execute(
                """
                INSERT INTO Shorts_Points (uid, shorts_id, movie_id, contribution, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(uid, shorts_id) DO UPDATE SET
                    movie_id = excluded.movie_id,
                    contribution = excluded.contribution,
                    updated_at = excluded.updated_at
                """,
                (uid, int(shorts_id), movie_id, int(new_contribution), now_iso),
            )

            conn.execute(
                """
                INSERT INTO Movie_Points (movie_id, points, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(movie_id) DO UPDATE SET
                    points = Movie_Points.points + excluded.points,
                    updated_at = excluded.updated_at
                """,
                (movie_id, int(points_delta), now_iso),
            )

            likes, dislikes = _read_live_reaction_counts_in_tx(conn, shorts_id)
            movie_points = _read_movie_points_in_tx(conn, movie_id)
            conn.commit()
            changed = True
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            if not _user_exists(conn, uid):
                raise UserNotFoundError("User no longer exists") from exc
            raise
        except BaseException:
            conn.rollback()
            raise

    if changed:
        invalidate_short_counts_cache(settings, [shorts_id])

    out = {
        "my_reaction": int(target_reaction),
        "likes": likes,
        "dislikes": dislikes,
        "movie_id": movie_id,
        "movie_points": movie_points,
        "my_contribution": int(new_contribution),
        "points_delta": int(points_delta),
    }
    if include_meta:
        out["_old_reaction"] = old_reaction
    return out


def save_short_with_movie_id(settings: AuthSettings, uid: str, shorts_id: int) -> Tuple[bool, int]:
    """Идемпотентно сохраняет шорт в Shorts_Saved (лимит 500) и возвращает (added, movie_id)."""
    movie_id = _ensure_short_exists_or_cleanup(settings, shorts_id)

    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            if not _user_exists(conn, uid):
                conn.rollback()
                raise UserNotFoundError("User no longer exists")

            exists = conn.execute(
                "SELECT 1 FROM Shorts_Saved WHERE uid = ? AND shorts_id = ? LIMIT 1",
                (uid, int(shorts_id)),
            ).fetchone()
            if exists is not None:
                conn.rollback()
                return False, movie_id

            cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM Shorts_Saved WHERE uid = ?",
                (uid,),
            ).fetchone()
            if cnt_row is not None and int(cnt_row["cnt"]) >= MAX_SAVED_SHORTS:
                conn.rollback()
                raise ListLimitReachedError("shorts_saved", MAX_SAVED_SHORTS)

            now_iso = to_utc_iso(utc_now())
            conn.execute(
                "INSERT OR IGNORE INTO Shorts_Saved (uid, shorts_id, added_at) VALUES (?, ?, ?)",
                (uid, int(shorts_id), now_iso),
            )
            conn.commit()
            return True, movie_id
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            if not _user_exists(conn, uid):
                raise UserNotFoundError("User no longer exists") from exc
            raise
        except BaseException:
            conn.rollback()
            raise


def save_short(settings: AuthSettings, uid: str, shorts_id: int) -> bool:
    """Идемпотентно сохраняет шорт в Shorts_Saved (лимит 500)."""
    added, _ = save_short_with_movie_id(settings, uid, shorts_id)
    return added


def unsave_short_with_movie_id(settings: AuthSettings, uid: str, shorts_id: int) -> Tuple[bool, Optional[int]]:
    """Идемпотентно убирает шорт из Shorts_Saved и возвращает (removed, movie_id)."""
    movie_id = _get_short_movie_id(settings, shorts_id)
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        exists = conn.execute(
            "SELECT 1 FROM Shorts_Saved WHERE uid = ? AND shorts_id = ? LIMIT 1",
            (uid, int(shorts_id)),
        ).fetchone()
        if exists is None:
            return False, movie_id
        cur = conn.execute(
            "DELETE FROM Shorts_Saved WHERE uid = ? AND shorts_id = ?",
            (uid, int(shorts_id)),
        )
        conn.commit()
        return cur.rowcount > 0, movie_id


def unsave_short(settings: AuthSettings, uid: str, shorts_id: int) -> bool:
    """Идемпотентно убирает шорт из Shorts_Saved (без записи, если строки нет)."""
    removed, _ = unsave_short_with_movie_id(settings, uid, shorts_id)
    return removed


def get_saved_shorts_paginated(
    settings: AuthSettings,
    uid: str,
    limit: int,
    offset: int,
) -> Dict[str, Any]:
    """Возвращает сохранённые шорты пользователя (added_at DESC) с ленивой очисткой удалённых."""
    items: List[Dict[str, Any]] = []
    has_more = False
    cur_offset = offset

    while True:
        batch_limit = (limit - len(items)) + 1
        with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT shorts_id, added_at
                FROM Shorts_Saved
                WHERE uid = ?
                ORDER BY added_at DESC, shorts_id DESC
                LIMIT ? OFFSET ?
                """,
                (uid, batch_limit, cur_offset),
            ).fetchall()

        if not rows:
            break

        page_ids = [int(r["shorts_id"]) for r in rows]
        cards, missing_ids = _build_short_cards(settings, page_ids, uid)
        if missing_ids:
            cleanup_deleted_shorts_user_data(settings, missing_ids)
            invalidate_shorts_feed_cache(settings)

        cards_by_id = {int(c["shorts_id"]): c for c in cards}
        for r in rows:
            sid = int(r["shorts_id"])
            card = cards_by_id.get(sid)
            if card is None:
                continue
            if len(items) < limit:
                entry = dict(card)
                entry["added_at"] = str(r["added_at"])
                items.append(entry)
            else:
                has_more = True
                break

        if has_more or len(rows) < batch_limit:
            break
        cur_offset += len(rows) - len(missing_ids)

    return {"items": items, "limit": limit, "offset": offset, "has_more": has_more}


def get_saved_short_ids(settings: AuthSettings, uid: str) -> List[int]:
    """Возвращает до 500 ID сохранённых шортов пользователя с ленивой очисткой удалённых."""
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        rows = conn.execute(
            """
            SELECT shorts_id
            FROM Shorts_Saved
            WHERE uid = ?
            ORDER BY added_at DESC, shorts_id DESC
            LIMIT ?
            """,
            (uid, MAX_SAVED_SHORTS),
        ).fetchall()

    raw_ids = [int(r["shorts_id"]) for r in rows]
    if not raw_ids:
        return []

    movies_db = Path(settings.MOVIES_DB_PATH)
    existing_ids: Set[int] = set()
    if movies_db.is_file():
        with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
            if _has_table(mconn, "Shorts") and _has_table(mconn, "movies"):
                chunk_size = 450
                for idx in range(0, len(raw_ids), chunk_size):
                    chunk = raw_ids[idx:idx + chunk_size]
                    placeholders = ",".join("?" for _ in chunk)
                    srows = mconn.execute(
                        f"""
                        SELECT s.shorts_id
                        FROM Shorts s
                        INNER JOIN movies m ON m.id = s.movie_id
                        WHERE s.shorts_id IN ({placeholders})
                        """,
                        chunk,
                    ).fetchall()
                    for sr in srows:
                        existing_ids.add(int(sr["shorts_id"]))

    missing_ids = [sid for sid in raw_ids if sid not in existing_ids]
    if missing_ids:
        cleanup_deleted_shorts_user_data(settings, missing_ids)
        invalidate_shorts_feed_cache(settings)

    return [sid for sid in raw_ids if sid in existing_ids]


def record_short_history(settings: AuthSettings, uid: str, shorts_id: int) -> str:
    """Фиксирует просмотр шорта в Shorts_History (upsert watched_at + ограничение размера истории)."""
    _ensure_short_exists_or_cleanup(settings, shorts_id)
    now_iso = to_utc_iso(utc_now())

    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            if not _user_exists(conn, uid):
                conn.rollback()
                raise UserNotFoundError("User no longer exists")

            if not _has_table(conn, "Shorts_History"):
                ensure_shorts_user_schema(conn)

            conn.execute(
                """
                INSERT INTO Shorts_History (uid, shorts_id, watched_at)
                VALUES (?, ?, ?)
                ON CONFLICT(uid, shorts_id) DO UPDATE SET
                    watched_at = excluded.watched_at
                """,
                (uid, int(shorts_id), now_iso),
            )

            # Ограничиваем историю последними MAX_SHORTS_HISTORY записями на пользователя
            conn.execute(
                """
                DELETE FROM Shorts_History
                WHERE uid = ?
                  AND shorts_id NOT IN (
                      SELECT shorts_id FROM Shorts_History
                      WHERE uid = ?
                      ORDER BY watched_at DESC, shorts_id DESC
                      LIMIT ?
                  )
                """,
                (uid, uid, MAX_SHORTS_HISTORY),
            )
            conn.commit()
            return now_iso
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            if not _user_exists(conn, uid):
                raise UserNotFoundError("User no longer exists") from exc
            raise
        except BaseException:
            conn.rollback()
            raise


def get_shorts_history_paginated(
    settings: AuthSettings,
    uid: str,
    limit: int,
    offset: int,
) -> Dict[str, Any]:
    """Возвращает историю просмотренных шортов (watched_at DESC) с ленивой очисткой удалённых."""
    items: List[Dict[str, Any]] = []
    has_more = False
    cur_offset = offset

    while True:
        batch_limit = (limit - len(items)) + 1
        with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
            if not _has_table(conn, "Shorts_History"):
                break
            rows = conn.execute(
                """
                SELECT shorts_id, watched_at
                FROM Shorts_History
                WHERE uid = ?
                ORDER BY watched_at DESC, shorts_id DESC
                LIMIT ? OFFSET ?
                """,
                (uid, batch_limit, cur_offset),
            ).fetchall()

        if not rows:
            break

        page_ids = [int(r["shorts_id"]) for r in rows]
        cards, missing_ids = _build_short_cards(settings, page_ids, uid)
        if missing_ids:
            cleanup_deleted_shorts_user_data(settings, missing_ids)
            invalidate_shorts_feed_cache(settings)

        cards_by_id = {int(c["shorts_id"]): c for c in cards}
        for r in rows:
            sid = int(r["shorts_id"])
            card = cards_by_id.get(sid)
            if card is None:
                continue
            if len(items) < limit:
                entry = dict(card)
                entry["watched_at"] = str(r["watched_at"])
                items.append(entry)
            else:
                has_more = True
                break

        if has_more or len(rows) < batch_limit:
            break
        cur_offset += len(rows) - len(missing_ids)

    return {"items": items, "limit": limit, "offset": offset, "has_more": has_more}


def remove_short_history_item(settings: AuthSettings, uid: str, shorts_id: int) -> bool:
    """Удаляет один шорт из Shorts_History пользователя (идемпотентно)."""
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        if not _has_table(conn, "Shorts_History"):
            return False
        cur = conn.execute(
            "DELETE FROM Shorts_History WHERE uid = ? AND shorts_id = ?",
            (uid, int(shorts_id)),
        )
        conn.commit()
        return cur.rowcount > 0


def clear_shorts_history(settings: AuthSettings, uid: str) -> int:
    """Полностью очищает только историю шортов пользователя (не затрагивая историю фильмов)."""
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        if not _has_table(conn, "Shorts_History"):
            return 0
        cur = conn.execute(
            "DELETE FROM Shorts_History WHERE uid = ?",
            (uid,),
        )
        conn.commit()
        return max(0, int(cur.rowcount))


def share_short_with_movie_id(settings: AuthSettings, shorts_id: int, uid: Optional[str] = None) -> Tuple[str, int]:
    """Проверяет существование шорта и возвращает (share_url, movie_id) из серверных настроек."""
    movie_id = _ensure_short_exists_or_cleanup(settings, shorts_id)
    return build_short_share_url(shorts_id), movie_id


def share_short(settings: AuthSettings, shorts_id: int, uid: Optional[str] = None) -> str:
    """Проверяет существование шорта и возвращает URL шеринга из серверных настроек (доступно без авторизации)."""
    url, _ = share_short_with_movie_id(settings, shorts_id, uid)
    return url


def get_movie_points(settings: AuthSettings, movie_id: int) -> int:
    """Возвращает текущий счёт фильма (0 если начислений ещё не было) или MovieNotFoundError."""
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        raise MovieNotFoundError(f"Movie {movie_id} not found")
    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        if not _has_table(mconn, "movies"):
            raise MovieNotFoundError(f"Movie {movie_id} not found")
        mrow = mconn.execute(
            "SELECT 1 FROM movies WHERE id = ? LIMIT 1",
            (int(movie_id),),
        ).fetchone()
        if mrow is None:
            raise MovieNotFoundError(f"Movie {movie_id} not found")

    if not Path(settings.USERS_DB_PATH).is_file():
        return 0
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as uconn:
        if not _has_table(uconn, "Movie_Points"):
            return 0
        return _read_movie_points_in_tx(uconn, movie_id)


# ==============================================================================
# ЭТАП 4: АДМИНИСТРИРОВАНИЕ ШОРТОВ
# ==============================================================================

def admin_create_short(
    settings: AuthSettings,
    movie_id: int,
    shorts_path: str,
    media_dir: Optional[Path] = None,
    description: str = "",
) -> Dict[str, Any]:
    """Регистрирует существующий файл шорта за фильмом и инвалидирует кэш ленты."""
    clean_path = validate_short_path_format(shorts_path)
    validate_short_file_on_disk(clean_path, media_dir=media_dir)
    clean_desc = str(description or "").strip()[:500]
    init_shorts_movies_db(settings)

    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        raise MovieNotFoundError(f"Movie {movie_id} not found")

    now_iso = to_utc_iso(utc_now())
    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as mconn:
        mconn.execute("BEGIN IMMEDIATE;")
        try:
            if not _has_table(mconn, "movies"):
                mconn.rollback()
                raise MovieNotFoundError(f"Movie {movie_id} not found")
            movie_cols = {str(c["name"]) for c in mconn.execute("PRAGMA table_info(movies)").fetchall()}
            poster_expr = "poster_url" if "poster_url" in movie_cols else "NULL AS poster_url"
            desc_expr = "description" if "description" in movie_cols else "NULL AS description"
            mrow = mconn.execute(
                f"SELECT id, title, pnr, {poster_expr}, {desc_expr} FROM movies WHERE id = ? LIMIT 1",
                (int(movie_id),),
            ).fetchone()
            if mrow is None:
                mconn.rollback()
                raise MovieNotFoundError(f"Movie {movie_id} not found")

            dup = mconn.execute(
                "SELECT 1 FROM Shorts WHERE shorts_path = ? LIMIT 1",
                (clean_path,),
            ).fetchone()
            if dup is not None:
                mconn.rollback()
                raise ShortPathExistsError(f"Short with path {clean_path} already exists")

            cur = mconn.execute(
                "INSERT INTO Shorts (movie_id, shorts_path, description, created_at) VALUES (?, ?, ?, ?)",
                (int(movie_id), clean_path, clean_desc, now_iso),
            )
            shorts_id = int(cur.lastrowid)
            mconn.commit()
        except sqlite3.IntegrityError as exc:
            mconn.rollback()
            dup = mconn.execute(
                "SELECT 1 FROM Shorts WHERE shorts_path = ? LIMIT 1",
                (clean_path,),
            ).fetchone()
            if dup is not None:
                raise ShortPathExistsError(f"Short with path {clean_path} already exists") from exc
            raise
        except BaseException:
            mconn.rollback()
            raise

    invalidate_shorts_feed_cache(settings)

    movie_points = 0
    if Path(settings.USERS_DB_PATH).is_file():
        with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as uconn:
            if _has_table(uconn, "Movie_Points"):
                movie_points = _read_movie_points_in_tx(uconn, movie_id)

    return {
        "shorts_id": shorts_id,
        "movie_id": int(mrow["id"]),
        "movie_pnr": str(mrow["pnr"]) if mrow["pnr"] is not None else None,
        "movie_title": str(mrow["title"] or ""),
        "movie_poster_url": str(mrow["poster_url"]) if mrow["poster_url"] else None,
        "movie_description": str(mrow["description"]) if mrow["description"] else None,
        "video_url": clean_path,
        "description": clean_desc,
        "created_at": now_iso,
        "likes": 0,
        "dislikes": 0,
        "movie_points": movie_points,
        "my_reaction": 0,
        "is_saved": False,
    }


def admin_delete_short(settings: AuthSettings, shorts_id: int) -> Dict[str, Any]:
    """Удаляет шорт из Shorts, очищает реакции/сохранения/вклады, пересчитывает Movie_Points и сбрасывает кэши."""
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        orphans = _has_orphaned_short_rows(settings, [shorts_id])
        if orphans:
            cleanup_deleted_shorts_user_data(settings, orphans)
        raise ShortNotFoundError(f"Short {shorts_id} not found")

    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as mconn:
        mconn.execute("BEGIN IMMEDIATE;")
        try:
            if not _has_table(mconn, "Shorts"):
                mconn.rollback()
                raise ShortNotFoundError(f"Short {shorts_id} not found")
            srow = mconn.execute(
                "SELECT shorts_id, movie_id FROM Shorts WHERE shorts_id = ? LIMIT 1",
                (int(shorts_id),),
            ).fetchone()
            if srow is None:
                mconn.rollback()
                orphans = _has_orphaned_short_rows(settings, [shorts_id])
                if orphans:
                    cleanup_deleted_shorts_user_data(settings, orphans)
                raise ShortNotFoundError(f"Short {shorts_id} not found")

            movie_id = int(srow["movie_id"])
            mconn.execute("DELETE FROM Shorts WHERE shorts_id = ?", (int(shorts_id),))
            mconn.commit()
        except BaseException:
            mconn.rollback()
            raise

    stats = cleanup_deleted_shorts_user_data(settings, [shorts_id])
    invalidate_shorts_feed_cache(settings)
    invalidate_short_counts_cache(settings, [shorts_id])

    return {
        "deleted": True,
        "shorts_id": int(shorts_id),
        "movie_id": movie_id,
        "removed_reactions": stats["removed_reactions"],
        "removed_saved": stats["removed_saved"],
        "removed_contributions": stats["removed_contributions"],
        "points_subtracted": stats["points_subtracted"],
    }


def admin_update_short_description(
    settings: AuthSettings,
    shorts_id: int,
    description: str,
) -> Dict[str, Any]:
    """Обновляет описание существующего шорта и сбрасывает кэш ленты."""
    init_shorts_movies_db(settings)
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        raise ShortNotFoundError(f"Short {shorts_id} not found")

    clean_desc = str(description or "").strip()[:500]
    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as mconn:
        mconn.execute("BEGIN IMMEDIATE;")
        try:
            if not _has_table(mconn, "Shorts"):
                mconn.rollback()
                raise ShortNotFoundError(f"Short {shorts_id} not found")
            cur = mconn.execute(
                "UPDATE Shorts SET description = ? WHERE shorts_id = ?",
                (clean_desc, int(shorts_id)),
            )
            if cur.rowcount == 0:
                mconn.rollback()
                raise ShortNotFoundError(f"Short {shorts_id} not found")
            row = mconn.execute(
                "SELECT shorts_id, movie_id, shorts_path, description, created_at FROM Shorts WHERE shorts_id = ?",
                (int(shorts_id),),
            ).fetchone()
            mconn.commit()
        except BaseException:
            mconn.rollback()
            raise

    invalidate_shorts_feed_cache(settings)
    return {
        "shorts_id": int(row["shorts_id"]),
        "movie_id": int(row["movie_id"]),
        "video_url": str(row["shorts_path"]),
        "description": str(row["description"] or ""),
        "created_at": str(row["created_at"]),
    }

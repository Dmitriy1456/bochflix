"""Слой SQLite для user_data: новое соединение на вызов, PRAGMA foreign_keys=ON, параметризованные запросы."""

from __future__ import annotations

import contextlib
import hmac
import logging
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from auth.config import AuthSettings, BASE_DIR, get_settings

logger = logging.getLogger("cinema.user_data.db")

SCHEMA_SQL_PATH = BASE_DIR / "db" / "schema.sql"

MAX_LIST_ITEMS = 500
MAX_HISTORY_ITEMS = 1000
MAX_POSITION_NO_DURATION_SEC = 86400
MAX_IMPORT_FAVORITES = 500
MAX_IMPORT_WATCH_LATER = 500
MAX_IMPORT_HISTORY = 200

_LIST_TABLES: Dict[str, Dict[str, str]] = {
    "favorites": {
        "table": "Favorites_Link",
        "ts_col": "Added_At",
        "index_name": "idx_favorites_link_uid_added",
    },
    "watch_later": {
        "table": "Watch_Later",
        "ts_col": "Added_At",
        "index_name": "idx_watch_later_uid_added",
    },
}


class UserNotFoundError(Exception):
    """Пользователь отсутствует в таблице Users (нарушение FK по UID)."""


class MovieNotFoundError(Exception):
    """Фильм отсутствует в каталоге фильмов."""


class EpisodeNotFoundError(Exception):
    """Серия отсутствует в каталоге серий сериала."""


class InvalidPositionError(Exception):
    """Позиция воспроизведения выходит за допустимый диапазон."""

    def __init__(self, max_position: int) -> None:
        self.max_position = max_position
        super().__init__(f"Position must be between 0 and {max_position}")


class ListLimitReachedError(Exception):
    """Достигнут лимит записей в списке (500)."""

    def __init__(self, list_kind: str, limit: int = MAX_LIST_ITEMS) -> None:
        self.list_kind = list_kind
        self.limit = limit
        super().__init__(f"Limit of {limit} items reached for {list_kind}")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@contextlib.contextmanager
def open_connection(
    db_path: Path,
    busy_timeout_ms: int = 3000,
    readonly: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Открывает НОВОЕ соединение SQLite на один вызов с обязательными PRAGMA."""
    resolved = Path(db_path).resolve()
    conn = sqlite3.connect(str(resolved), timeout=max(0.5, busy_timeout_ms / 1000.0))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
        if readonly:
            conn.execute("PRAGMA query_only = ON;")
        else:
            conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        yield conn
    except BaseException:
        if not readonly:
            with contextlib.suppress(sqlite3.Error):
                if conn.in_transaction:
                    conn.rollback()
        raise
    finally:
        if not readonly:
            with contextlib.suppress(sqlite3.Error):
                if conn.in_transaction:
                    conn.rollback()
        conn.close()


def _detect_movies_pk_type(settings: AuthSettings) -> str:
    """Определяет фактический тип movies.id в БД фильмов (по умолчанию INTEGER)."""
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return "INTEGER"
    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        table = mconn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='movies'"
        ).fetchone()
        if table is None:
            return "INTEGER"
        for col in mconn.execute("PRAGMA table_info(movies)").fetchall():
            if col["name"] == "id":
                col_type = str(col["type"] or "INTEGER").strip().upper()
                return col_type or "INTEGER"
    return "INTEGER"


def _ensure_movie_id_integer_schema(conn: sqlite3.Connection) -> None:
    """Идемпотентно приводит колонки movie_id к INTEGER, если тип в старой БД расходился."""
    hist_cols = {c["name"] for c in conn.execute("PRAGMA table_info(History)").fetchall()}
    has_hist_ep = "Season" in hist_cols and "Episode" in hist_cols
    hist_select_tail = "Season, Episode" if has_hist_ep else "NULL, NULL"

    migrations = {
        "History": (
            """
            CREATE TABLE History__migrated (
                UID        TEXT NOT NULL,
                movie_id   INTEGER NOT NULL,
                Time_code  INTEGER NOT NULL DEFAULT 0 CHECK (Time_code >= 0),
                Updated_At TEXT NOT NULL,
                Finished   INTEGER NOT NULL DEFAULT 0 CHECK (Finished IN (0, 1)),
                Season     INTEGER DEFAULT NULL CHECK (Season IS NULL OR Season >= 1),
                Episode    INTEGER DEFAULT NULL CHECK (Episode IS NULL OR Episode >= 1),
                PRIMARY KEY (UID, movie_id),
                FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE
            )
            """,
            f"""
            INSERT OR IGNORE INTO History__migrated (UID, movie_id, Time_code, Updated_At, Finished, Season, Episode)
            SELECT UID, CAST(movie_id AS INTEGER), Time_code, Updated_At, Finished, {hist_select_tail}
            FROM History
            WHERE typeof(movie_id) = 'integer'
               OR (typeof(movie_id) = 'text' AND movie_id GLOB '[0-9]*' AND CAST(movie_id AS INTEGER) > 0)
            """,
        ),
        "Favorites_Link": (
            """
            CREATE TABLE Favorites_Link__migrated (
                UID      TEXT NOT NULL,
                movie_id INTEGER NOT NULL,
                Added_At TEXT NOT NULL,
                PRIMARY KEY (UID, movie_id),
                FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE
            )
            """,
            """
            INSERT OR IGNORE INTO Favorites_Link__migrated (UID, movie_id, Added_At)
            SELECT UID, CAST(movie_id AS INTEGER), Added_At
            FROM Favorites_Link
            WHERE typeof(movie_id) = 'integer'
               OR (typeof(movie_id) = 'text' AND movie_id GLOB '[0-9]*' AND CAST(movie_id AS INTEGER) > 0)
            """,
        ),
        "Watch_Later": (
            """
            CREATE TABLE Watch_Later__migrated (
                UID      TEXT NOT NULL,
                movie_id INTEGER NOT NULL,
                Added_At TEXT NOT NULL,
                PRIMARY KEY (UID, movie_id),
                FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE
            )
            """,
            """
            INSERT OR IGNORE INTO Watch_Later__migrated (UID, movie_id, Added_At)
            SELECT UID, CAST(movie_id AS INTEGER), Added_At
            FROM Watch_Later
            WHERE typeof(movie_id) = 'integer'
               OR (typeof(movie_id) = 'text' AND movie_id GLOB '[0-9]*' AND CAST(movie_id AS INTEGER) > 0)
            """,
        ),
    }

    for table_name, (create_sql, copy_sql) in migrations.items():
        cols = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
        movie_col = next((c for c in cols if c["name"] == "movie_id"), None)
        if movie_col is None:
            continue
        cur_type = str(movie_col["type"] or "").strip().upper()
        if cur_type == "INTEGER":
            continue
        logger.warning("Migrating %s.movie_id from %s to INTEGER", table_name, cur_type or "UNKNOWN")
        conn.execute(f"DROP TABLE IF EXISTS {table_name}__migrated")
        conn.execute(create_sql)
        conn.execute(copy_sql)
        conn.execute(f"DROP TABLE {table_name}")
        conn.execute(f"ALTER TABLE {table_name}__migrated RENAME TO {table_name}")


def _ensure_history_episode_schema(conn: sqlite3.Connection) -> None:
    """Идемпотентно добавляет Season/Episode в History и создаёт таблицу Episode_History."""
    hist_cols = {c["name"] for c in conn.execute("PRAGMA table_info(History)").fetchall()}
    if hist_cols:
        if "Season" not in hist_cols:
            conn.execute("ALTER TABLE History ADD COLUMN Season INTEGER DEFAULT NULL")
        if "Episode" not in hist_cols:
            conn.execute("ALTER TABLE History ADD COLUMN Episode INTEGER DEFAULT NULL")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS Episode_History (
            UID        TEXT NOT NULL,
            movie_id   INTEGER NOT NULL,
            Season     INTEGER NOT NULL CHECK (Season >= 1),
            Episode    INTEGER NOT NULL CHECK (Episode >= 1),
            Time_code  INTEGER NOT NULL DEFAULT 0 CHECK (Time_code >= 0),
            Updated_At TEXT NOT NULL,
            Finished   INTEGER NOT NULL DEFAULT 0 CHECK (Finished IN (0, 1)),
            PRIMARY KEY (UID, movie_id, Season, Episode),
            FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_episode_history_uid_movie_updated "
        "ON Episode_History (UID, movie_id, Updated_At DESC, Season DESC, Episode DESC);"
    )


def init_user_data_db(settings: Optional[AuthSettings] = None) -> None:
    """Идемпотентная инициализация/миграция таблиц History, Episode_History, Favorites_Link, Watch_Later и индексов."""
    cfg = settings or get_settings()
    cfg.USERS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    movies_pk_type = _detect_movies_pk_type(cfg)
    if "INT" not in movies_pk_type:
        logger.warning("Unexpected movies.id type=%s; expected INTEGER", movies_pk_type)

    schema_sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    with open_connection(cfg.USERS_DB_PATH, cfg.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript(schema_sql)
        conn.execute("PRAGMA foreign_keys = ON;")
        _ensure_movie_id_integer_schema(conn)
        _ensure_history_episode_schema(conn)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_history_uid_updated ON History (UID, Updated_At DESC);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_favorites_link_uid_added ON Favorites_Link (UID, Added_At DESC);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_watch_later_uid_added ON Watch_Later (UID, Added_At DESC);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_link_status ON Users (Link_Status);"
        )
        from .shorts_db import ensure_shorts_user_schema, init_shorts_movies_db

        ensure_shorts_user_schema(conn)
        conn.commit()
    init_shorts_movies_db(cfg)


def _user_exists(conn: sqlite3.Connection, uid: str) -> bool:
    row = conn.execute("SELECT 1 FROM Users WHERE UID = ? LIMIT 1", (uid,)).fetchone()
    return row is not None


def _get_movie_duration_info(settings: AuthSettings, movie_id: int) -> Optional[Tuple[int, Optional[int]]]:
    """Возвращает (movie_id, duration_sec) из БД фильмов или None, если фильм не найден."""
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return None
    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        table = mconn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='movies'"
        ).fetchone()
        if table is None:
            return None
        cols = {c["name"] for c in mconn.execute("PRAGMA table_info(movies)").fetchall()}
        if "duration_sec" in cols:
            row = mconn.execute(
                "SELECT id, duration_sec FROM movies WHERE id = ? LIMIT 1",
                (movie_id,),
            ).fetchone()
        else:
            row = mconn.execute(
                "SELECT id, NULL AS duration_sec FROM movies WHERE id = ? LIMIT 1",
                (movie_id,),
            ).fetchone()
        if row is None:
            return None
        dur_raw = row["duration_sec"]
        dur = int(dur_raw) if isinstance(dur_raw, int) and not isinstance(dur_raw, bool) and dur_raw > 0 else None
        return (int(row["id"]), dur)


def _load_movies_meta_for_ids_and_pnrs(
    settings: AuthSettings,
    movie_ids: Iterable[int],
    pnrs: Iterable[str],
) -> Tuple[Dict[int, Optional[int]], Dict[str, int]]:
    """Пакетно загружает id->duration_sec и upper(pnr)->id для валидации импорта."""
    id_list = sorted({int(mid) for mid in movie_ids if mid > 0})
    pnr_list = sorted({str(p).strip().upper() for p in pnrs if p})
    id_to_dur: Dict[int, Optional[int]] = {}
    pnr_to_id: Dict[str, int] = {}

    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file() or (not id_list and not pnr_list):
        return id_to_dur, pnr_to_id

    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        table = mconn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='movies'"
        ).fetchone()
        if table is None:
            return id_to_dur, pnr_to_id
        cols = {c["name"] for c in mconn.execute("PRAGMA table_info(movies)").fetchall()}
        dur_expr = "duration_sec" if "duration_sec" in cols else "NULL AS duration_sec"
        has_pnr = "pnr" in cols

        chunk_size = 450
        for idx in range(0, len(id_list), chunk_size):
            chunk = id_list[idx:idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            select_pnr = ", pnr" if has_pnr else ", NULL AS pnr"
            rows = mconn.execute(
                f"SELECT id, {dur_expr}{select_pnr} FROM movies WHERE id IN ({placeholders})",
                chunk,
            ).fetchall()
            for r in rows:
                mid = int(r["id"])
                dur_raw = r["duration_sec"]
                dur = int(dur_raw) if isinstance(dur_raw, int) and not isinstance(dur_raw, bool) and dur_raw > 0 else None
                id_to_dur[mid] = dur
                if r["pnr"]:
                    pnr_to_id[str(r["pnr"]).strip().upper()] = mid

        if has_pnr and pnr_list:
            for idx in range(0, len(pnr_list), chunk_size):
                chunk = pnr_list[idx:idx + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                rows = mconn.execute(
                    f"SELECT id, {dur_expr}, pnr FROM movies WHERE UPPER(pnr) IN ({placeholders})",
                    chunk,
                ).fetchall()
                for r in rows:
                    mid = int(r["id"])
                    dur_raw = r["duration_sec"]
                    dur = int(dur_raw) if isinstance(dur_raw, int) and not isinstance(dur_raw, bool) and dur_raw > 0 else None
                    id_to_dur[mid] = dur
                    if r["pnr"]:
                        pnr_to_id[str(r["pnr"]).strip().upper()] = mid

    return id_to_dur, pnr_to_id


def _load_categories_lookup(mconn: sqlite3.Connection) -> Dict[int, Dict[str, Any]]:
    from backend.models import resolve_icon_url

    has_cats = mconn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='categories'"
    ).fetchone()
    if has_cats is None:
        return {}
    cols = {c["name"] for c in mconn.execute("PRAGMA table_info(categories)").fetchall()}
    icon_col = "icon_path" if "icon_path" in cols else ("icon_url AS icon_path" if "icon_url" in cols else "NULL AS icon_path")
    slug_col = "slug" if "slug" in cols else "NULL AS slug"
    rows = mconn.execute(
        f"SELECT id, name, {slug_col}, {icon_col} FROM categories ORDER BY id ASC"
    ).fetchall()
    lookup: Dict[int, Dict[str, Any]] = {}
    for r in rows:
        cid = int(r["id"])
        slug = r["slug"] or ""
        icon_path = r["icon_path"]
        lookup[cid] = {
            "id": cid,
            "title": r["name"],
            "name": r["name"],
            "slug": slug,
            "icon_path": icon_path,
            "icon_url": resolve_icon_url(icon_path, slug=slug or "category", allow_local_copy=False),
            "movies_count": 0,
        }
    return lookup


def _serialize_movie_row(row: sqlite3.Row, cats_lookup: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
    from backend.utils.category_parser import parse_category_ids

    r = dict(row)
    mid = int(r["id"])
    pnr = r.get("pnr") or ""
    raw_cids = r.get("category_ids")
    cids = parse_category_ids(raw_cids, movie_info=f"id={mid} pnr='{pnr}'")
    primary_id = cids[0] if cids else None

    cat_names: List[str] = []
    cat_objs: List[Dict[str, Any]] = []
    first_cat_name = None
    first_cat_slug = None
    for cid in cids:
        if cid in cats_lookup:
            c = cats_lookup[cid]
            cat_names.append(c["name"])
            cat_objs.append(c)
    if primary_id and primary_id in cats_lookup:
        first_cat_name = cats_lookup[primary_id]["name"]
        first_cat_slug = cats_lookup[primary_id]["slug"]

    cat_tag = str(r.get("category_tag") or "none").strip().lower()
    is_popular = cat_tag in ("new_popular", "popular")
    is_new = cat_tag in ("new_popular", "new")

    effective_banner = r.get("banner") or r.get("banner_desktop_url") or ""
    effective_mobile = r.get("mobile_poster") or r.get("banner_mobile_url") or ""
    effective_trailer = r.get("trailer") or r.get("trailer_url")
    dur_raw = r.get("duration_sec")
    duration_sec = int(dur_raw) if isinstance(dur_raw, int) and not isinstance(dur_raw, bool) and dur_raw > 0 else None

    return {
        "id": mid,
        "pnr": pnr,
        "title": r.get("title") or "",
        "description": r.get("description"),
        "plot": r.get("plot"),
        "duration": r.get("duration") or "",
        "duration_sec": duration_sec,
        "quality": r.get("quality") or "",
        "poster_url": r.get("poster_url") or "",
        "banner": effective_banner,
        "mobile_poster": effective_mobile,
        "movie_page_url": r.get("movie_page_url") or "",
        "logo_url": r.get("logo_url"),
        "trailer": effective_trailer,
        "is_hero_banner": bool(r.get("is_hero_banner")),
        "is_series": bool(r.get("is_series")),
        "category_tag": cat_tag,
        "is_new_and_popular": is_popular,
        "category_ids": cids,
        "banner_desktop_url": effective_banner,
        "banner_mobile_url": effective_mobile,
        "trailer_url": effective_trailer,
        "is_new_popular": is_popular,
        "is_popular": is_popular,
        "is_new": is_new,
        "rating": r.get("rating"),
        "year": r.get("year"),
        "imdb_id": r.get("imdb_id"),
        "rating_updated_at": r.get("rating_updated_at"),
        "rating_manual": bool(r.get("rating_manual")),
        "category_id": primary_id,
        "category_name": first_cat_name,
        "category_slug": first_cat_slug,
        "category_names": cat_names,
        "categories": cat_objs,
        "categories_str": ",".join(str(cid) for cid in cids),
    }


def _fetch_movies_by_ids(settings: AuthSettings, movie_ids: Sequence[int]) -> Dict[int, Dict[str, Any]]:
    """Загружает карточки фильмов одним запросом WHERE id IN (...) для текущей страницы."""
    unique_ids = list(dict.fromkeys(int(mid) for mid in movie_ids if mid > 0))
    if not unique_ids:
        return {}
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return {}

    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        table = mconn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='movies'"
        ).fetchone()
        if table is None:
            return {}
        cats_lookup = _load_categories_lookup(mconn)
        result: Dict[int, Dict[str, Any]] = {}
        chunk_size = 500
        for idx in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[idx:idx + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = mconn.execute(
                f"SELECT * FROM movies WHERE id IN ({placeholders})",
                chunk,
            ).fetchall()
            for r in rows:
                card = _serialize_movie_row(r, cats_lookup)
                result[card["id"]] = card
        return result


def _compute_progress_bounds(duration_sec: Optional[int], position: int) -> Tuple[int, int]:
    """Возвращает (max_position, finished_flag). Если duration_sec отсутствует -> предел 86400, Finished=0."""
    if duration_sec is not None and duration_sec > 0:
        max_pos = int(duration_sec)
        if position < 0 or position > max_pos:
            raise InvalidPositionError(max_pos)
        finished = 1 if (position * 10 >= max_pos * 9) else 0
        return max_pos, finished

    if position < 0 or position > MAX_POSITION_NO_DURATION_SEC:
        raise InvalidPositionError(MAX_POSITION_NO_DURATION_SEC)
    return MAX_POSITION_NO_DURATION_SEC, 0


_RU_DURATION_RE = re.compile(
    r"^(?:(?P<hours>\d+)\s*ч(?:\s*(?P<mins>\d+)\s*мин)?)?$|^(?P<only_mins>\d+)\s*мин$",
    re.IGNORECASE,
)


def _parse_duration_str_to_sec(raw: Any) -> Optional[int]:
    """Разбирает строку длительности ('1 ч 9 мин', '53 мин', 'MM:SS', 'H:MM:SS') в секунды."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    match = _RU_DURATION_RE.match(text)
    if match:
        hours = int(match.group("hours") or 0)
        mins = int(match.group("mins") or match.group("only_mins") or 0)
        total = hours * 3600 + mins * 60
        return total if total > 0 else None
    if ":" in text:
        parts = text.split(":")
        if len(parts) in (2, 3) and all(p.strip().isdigit() for p in parts):
            nums = [int(p.strip()) for p in parts]
            if len(nums) == 2:
                total = nums[0] * 60 + nums[1]
            else:
                total = nums[0] * 3600 + nums[1] * 60 + nums[2]
            return total if total > 0 else None
    return None


def _get_episode_duration_info(
    settings: AuthSettings,
    movie_id: int,
    season: int,
    episode: int,
) -> Optional[Tuple[Optional[int], int]]:
    """Возвращает (duration_sec_for_finished, max_pos_sec) для серии или None, если серия не найдена."""
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return None
    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        table = mconn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='episodes'"
        ).fetchone()
        if table is None:
            return None
        cols = {c["name"] for c in mconn.execute("PRAGMA table_info(episodes)").fetchall()}
        has_dur_sec = "duration_sec" in cols
        has_duration_text = "duration" in cols
        dur_sec_sql = "duration_sec" if has_dur_sec else "NULL AS duration_sec"
        dur_text_sql = "duration" if has_duration_text else "NULL AS duration"
        row = mconn.execute(
            f"""
            SELECT id, {dur_sec_sql}, {dur_text_sql}
            FROM episodes
            WHERE movie_id = ? AND season = ? AND episode = ?
            LIMIT 1
            """,
            (movie_id, season, episode),
        ).fetchone()
        if row is None:
            return None

        dur_raw = row["duration_sec"]
        if isinstance(dur_raw, int) and not isinstance(dur_raw, bool) and dur_raw > 0:
            return int(dur_raw), int(dur_raw)

        parsed_sec = _parse_duration_str_to_sec(row["duration"])
        if parsed_sec is not None and parsed_sec > 0:
            # Округление длительности до ближайшей минуты в video_meta -> запас +60с для max_pos
            return parsed_sec, parsed_sec + 60

        return None, MAX_POSITION_NO_DURATION_SEC


def _delete_stale_movie_ids(
    conn: sqlite3.Connection,
    table_name: str,
    uid: str,
    missing_ids: Sequence[int],
) -> None:
    if not missing_ids:
        return
    unique_missing = list(dict.fromkeys(int(mid) for mid in missing_ids))
    placeholders = ",".join("?" for _ in unique_missing)
    conn.execute(
        f"DELETE FROM {table_name} WHERE UID = ? AND movie_id IN ({placeholders})",
        (uid, *unique_missing),
    )
    if table_name == "History":
        conn.execute(
            f"DELETE FROM Episode_History WHERE UID = ? AND movie_id IN ({placeholders})",
            (uid, *unique_missing),
        )
    conn.commit()


# ==============================================================================
# ПРОГРЕСС И ИСТОРИЯ ПРОСМОТРА
# ==============================================================================

def _pick_series_summary_row(
    conn: sqlite3.Connection,
    uid: str,
    movie_id: int,
) -> Optional[sqlite3.Row]:
    """Выбирает актуальную серию для сводки сериала: сперва последнюю незавершённую (приоритет Time_code > 0)."""
    unfinished = conn.execute(
        """
        SELECT Season, Episode, Time_code, Updated_At, Finished
        FROM Episode_History
        WHERE UID = ? AND movie_id = ? AND Finished = 0
        ORDER BY (Time_code > 0) DESC, Updated_At DESC, Season DESC, Episode DESC
        LIMIT 1
        """,
        (uid, movie_id),
    ).fetchone()
    if unfinished is not None:
        return unfinished
    return conn.execute(
        """
        SELECT Season, Episode, Time_code, Updated_At, Finished
        FROM Episode_History
        WHERE UID = ? AND movie_id = ?
        ORDER BY Updated_At DESC, Season DESC, Episode DESC
        LIMIT 1
        """,
        (uid, movie_id),
    ).fetchone()


def get_progress(
    settings: AuthSettings,
    uid: str,
    movie_id: int,
    season: Optional[int] = None,
    episode: Optional[int] = None,
) -> Dict[str, Any]:
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        if season is not None and episode is not None:
            ep_row = conn.execute(
                """
                SELECT Time_code, Finished, Updated_At
                FROM Episode_History
                WHERE UID = ? AND movie_id = ? AND Season = ? AND Episode = ?
                LIMIT 1
                """,
                (uid, movie_id, season, episode),
            ).fetchone()
            if ep_row is None:
                return {
                    "position": 0,
                    "finished": False,
                    "updated_at": None,
                    "season": int(season),
                    "episode": int(episode),
                }
            return {
                "position": int(ep_row["Time_code"]),
                "finished": bool(ep_row["Finished"]),
                "updated_at": ep_row["Updated_At"],
                "season": int(season),
                "episode": int(episode),
            }

        ep_rows = conn.execute(
            """
            SELECT Season, Episode, Time_code, Updated_At, Finished
            FROM Episode_History
            WHERE UID = ? AND movie_id = ?
            ORDER BY Updated_At DESC, Season DESC, Episode DESC
            """,
            (uid, movie_id),
        ).fetchall()

        if ep_rows:
            summary = _pick_series_summary_row(conn, uid, movie_id) or ep_rows[0]
            return {
                "position": int(summary["Time_code"]),
                "finished": bool(summary["Finished"]),
                "updated_at": summary["Updated_At"],
                "season": int(summary["Season"]),
                "episode": int(summary["Episode"]),
                "episodes": [
                    {
                        "season": int(r["Season"]),
                        "episode": int(r["Episode"]),
                        "position": int(r["Time_code"]),
                        "finished": bool(r["Finished"]),
                        "updated_at": r["Updated_At"],
                    }
                    for r in ep_rows
                ],
            }

        row = conn.execute(
            "SELECT Time_code, Finished, Updated_At, Season, Episode FROM History WHERE UID = ? AND movie_id = ? LIMIT 1",
            (uid, movie_id),
        ).fetchone()
    if row is None:
        return {"position": 0, "finished": False, "updated_at": None}
    return {
        "position": int(row["Time_code"]),
        "finished": bool(row["Finished"]),
        "updated_at": row["Updated_At"],
        "season": int(row["Season"]) if row["Season"] is not None else None,
        "episode": int(row["Episode"]) if row["Episode"] is not None else None,
    }


def save_progress(
    settings: AuthSettings,
    uid: str,
    movie_id: int,
    position: int,
    season: Optional[int] = None,
    episode: Optional[int] = None,
) -> Dict[str, Any]:
    movie_info = _get_movie_duration_info(settings, movie_id)
    if movie_info is None:
        raise MovieNotFoundError(f"Movie {movie_id} not found")

    if season is not None and episode is not None:
        ep_info = _get_episode_duration_info(settings, movie_id, season, episode)
        if ep_info is None:
            raise EpisodeNotFoundError(f"Episode S{season}E{episode} for movie {movie_id} not found")
        dur_for_finished, max_pos_sec = ep_info
        if position < 0 or position > max_pos_sec:
            raise InvalidPositionError(max_pos_sec)
        finished = 1 if (dur_for_finished is not None and dur_for_finished > 0 and position * 10 >= dur_for_finished * 9) else 0

        with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
            if not _user_exists(conn, uid):
                raise UserNotFoundError("User no longer exists")

            existing_ep = conn.execute(
                """
                SELECT Time_code, Finished, Updated_At
                FROM Episode_History
                WHERE UID = ? AND movie_id = ? AND Season = ? AND Episode = ?
                LIMIT 1
                """,
                (uid, movie_id, season, episode),
            ).fetchone()
            existing_hist = conn.execute(
                "SELECT Time_code, Finished, Season, Episode FROM History WHERE UID = ? AND movie_id = ? LIMIT 1",
                (uid, movie_id),
            ).fetchone()

            ep_unchanged = (
                existing_ep is not None
                and int(existing_ep["Time_code"]) == position
                and int(existing_ep["Finished"]) == finished
            )
            if ep_unchanged and existing_hist is not None:
                return {
                    "position": int(existing_ep["Time_code"]),
                    "finished": bool(existing_ep["Finished"]),
                    "updated_at": existing_ep["Updated_At"],
                    "season": int(season),
                    "episode": int(episode),
                }

            now_iso = to_utc_iso(utc_now())
            ep_updated_at = existing_ep["Updated_At"] if ep_unchanged else now_iso

            conn.execute("BEGIN IMMEDIATE;")
            try:
                if not ep_unchanged:
                    conn.execute(
                        """
                        INSERT INTO Episode_History (UID, movie_id, Season, Episode, Time_code, Updated_At, Finished)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(UID, movie_id, Season, Episode) DO UPDATE SET
                            Time_code = excluded.Time_code,
                            Updated_At = excluded.Updated_At,
                            Finished = excluded.Finished
                        """,
                        (uid, movie_id, season, episode, position, ep_updated_at, finished),
                    )
                summary = _pick_series_summary_row(conn, uid, movie_id)
                if summary is not None:
                    conn.execute(
                        """
                        INSERT INTO History (UID, movie_id, Time_code, Updated_At, Finished, Season, Episode)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(UID, movie_id) DO UPDATE SET
                            Time_code = excluded.Time_code,
                            Updated_At = excluded.Updated_At,
                            Finished = excluded.Finished,
                            Season = excluded.Season,
                            Episode = excluded.Episode
                        """,
                        (
                            uid,
                            movie_id,
                            int(summary["Time_code"]),
                            summary["Updated_At"],
                            int(summary["Finished"]),
                            int(summary["Season"]),
                            int(summary["Episode"]),
                        ),
                    )
                _trim_history_excess(conn, uid)
                conn.commit()
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                if not _user_exists(conn, uid):
                    raise UserNotFoundError("User no longer exists") from exc
                raise
        return {
            "position": position,
            "finished": bool(finished),
            "updated_at": ep_updated_at,
            "season": int(season),
            "episode": int(episode),
        }

    _, duration_sec = movie_info
    _, finished = _compute_progress_bounds(duration_sec, position)

    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        if not _user_exists(conn, uid):
            raise UserNotFoundError("User no longer exists")

        existing = conn.execute(
            "SELECT Time_code, Finished, Updated_At FROM History WHERE UID = ? AND movie_id = ? LIMIT 1",
            (uid, movie_id),
        ).fetchone()
        if existing is not None and int(existing["Time_code"]) == position and int(existing["Finished"]) == finished:
            return {
                "position": int(existing["Time_code"]),
                "finished": bool(existing["Finished"]),
                "updated_at": existing["Updated_At"],
                "season": None,
                "episode": None,
            }

        now_iso = to_utc_iso(utc_now())
        conn.execute("BEGIN IMMEDIATE;")
        try:
            conn.execute(
                """
                INSERT INTO History (UID, movie_id, Time_code, Updated_At, Finished, Season, Episode)
                VALUES (?, ?, ?, ?, ?, NULL, NULL)
                ON CONFLICT(UID, movie_id) DO UPDATE SET
                    Time_code = excluded.Time_code,
                    Updated_At = excluded.Updated_At,
                    Finished = excluded.Finished,
                    Season = NULL,
                    Episode = NULL
                """,
                (uid, movie_id, position, now_iso, finished),
            )
            _trim_history_excess(conn, uid)
            conn.commit()
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            if not _user_exists(conn, uid):
                raise UserNotFoundError("User no longer exists") from exc
            raise
    return {"position": position, "finished": bool(finished), "updated_at": now_iso, "season": None, "episode": None}


def _trim_history_excess(conn: sqlite3.Connection, uid: str) -> None:
    count_row = conn.execute("SELECT COUNT(*) AS cnt FROM History WHERE UID = ?", (uid,)).fetchone()
    if count_row is not None and int(count_row["cnt"]) > MAX_HISTORY_ITEMS:
        conn.execute(
            """
            DELETE FROM History
            WHERE UID = ? AND movie_id NOT IN (
                SELECT movie_id FROM History
                WHERE UID = ?
                ORDER BY Updated_At DESC, movie_id DESC
                LIMIT ?
            )
            """,
            (uid, uid, MAX_HISTORY_ITEMS),
        )
        conn.execute(
            """
            DELETE FROM Episode_History
            WHERE UID = ? AND movie_id NOT IN (
                SELECT movie_id FROM History WHERE UID = ?
            )
            """,
            (uid, uid),
        )


def _paginate_user_movie_table(
    settings: AuthSettings,
    uid: str,
    table_name: str,
    select_cols_sql: str,
    where_sql: str,
    order_by_sql: str,
    limit: int,
    offset: int,
    row_enrich_fn,
) -> Dict[str, Any]:
    """Общая пагинация списков (History, Favorites_Link, Watch_Later) с одним IN-запросом на страницу и очисткой удалённых фильмов."""
    items: List[Dict[str, Any]] = []
    has_more = False
    cur_offset = offset

    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        while True:
            batch_limit = (limit - len(items)) + 1
            rows = conn.execute(
                f"""
                SELECT {select_cols_sql}
                FROM {table_name}
                WHERE {where_sql}
                ORDER BY {order_by_sql}
                LIMIT ? OFFSET ?
                """,
                (uid, batch_limit, cur_offset),
            ).fetchall()
            if not rows:
                break

            page_ids = [int(r["movie_id"]) for r in rows]
            movies_map = _fetch_movies_by_ids(settings, page_ids)
            missing_ids = [mid for mid in page_ids if mid not in movies_map]
            if missing_ids:
                _delete_stale_movie_ids(conn, table_name, uid, missing_ids)

            for r in rows:
                mid = int(r["movie_id"])
                card = movies_map.get(mid)
                if card is None:
                    continue
                if len(items) < limit:
                    entry = dict(card)
                    row_enrich_fn(entry, r)
                    items.append(entry)
                else:
                    has_more = True
                    break

            if has_more or len(rows) < batch_limit:
                break
            cur_offset += len(rows) - len(missing_ids)

    return {"items": items, "limit": limit, "offset": offset, "has_more": has_more}


def get_history_paginated(
    settings: AuthSettings,
    uid: str,
    limit: int,
    offset: int,
    unfinished_only: bool = False,
) -> Dict[str, Any]:
    where_clause = "UID = ? AND Finished = 0" if unfinished_only else "UID = ?"

    def _enrich(entry: Dict[str, Any], row: sqlite3.Row) -> None:
        entry["position"] = int(row["Time_code"])
        entry["finished"] = bool(row["Finished"])
        entry["updated_at"] = row["Updated_At"]
        entry["season"] = int(row["Season"]) if row["Season"] is not None else None
        entry["episode"] = int(row["Episode"]) if row["Episode"] is not None else None

    return _paginate_user_movie_table(
        settings=settings,
        uid=uid,
        table_name="History",
        select_cols_sql="movie_id, Time_code, Updated_At, Finished, Season, Episode",
        where_sql=where_clause,
        order_by_sql="Updated_At DESC, movie_id DESC",
        limit=limit,
        offset=offset,
        row_enrich_fn=_enrich,
    )


def delete_history_item(settings: AuthSettings, uid: str, movie_id: int) -> bool:
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        cur = conn.execute(
            "DELETE FROM History WHERE UID = ? AND movie_id = ?",
            (uid, movie_id),
        )
        ep_cur = conn.execute(
            "DELETE FROM Episode_History WHERE UID = ? AND movie_id = ?",
            (uid, movie_id),
        )
        conn.commit()
        return cur.rowcount > 0 or ep_cur.rowcount > 0


def clear_history(settings: AuthSettings, uid: str) -> int:
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        cur = conn.execute("DELETE FROM History WHERE UID = ?", (uid,))
        conn.execute("DELETE FROM Episode_History WHERE UID = ?", (uid,))
        conn.commit()
        return int(cur.rowcount)


# ==============================================================================
# ИЗБРАННОЕ И «СМОТРЕТЬ ПОЗЖЕ» (ОБЩАЯ ПАРАМЕТРИЗОВАННАЯ ЛОГИКА)
# ==============================================================================

def _get_list_meta(list_kind: str) -> Dict[str, str]:
    if list_kind not in _LIST_TABLES:
        raise ValueError(f"Unsupported list kind: {list_kind}")
    return _LIST_TABLES[list_kind]


def get_user_list_ids(settings: AuthSettings, uid: str, list_kind: str) -> List[int]:
    meta = _get_list_meta(list_kind)
    table = meta["table"]
    ts_col = meta["ts_col"]

    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        rows = conn.execute(
            f"""
            SELECT movie_id FROM {table}
            WHERE UID = ?
            ORDER BY {ts_col} DESC, movie_id DESC
            LIMIT ?
            """,
            (uid, MAX_LIST_ITEMS),
        ).fetchall()
        raw_ids = [int(r["movie_id"]) for r in rows]
        if not raw_ids:
            return []
        existing_map, _ = _load_movies_meta_for_ids_and_pnrs(settings, raw_ids, ())
        missing_ids = [mid for mid in raw_ids if mid not in existing_map]
        if missing_ids:
            _delete_stale_movie_ids(conn, table, uid, missing_ids)
        return [mid for mid in raw_ids if mid in existing_map]


def get_user_list_paginated(
    settings: AuthSettings,
    uid: str,
    list_kind: str,
    limit: int,
    offset: int,
) -> Dict[str, Any]:
    meta = _get_list_meta(list_kind)
    table = meta["table"]
    ts_col = meta["ts_col"]

    def _enrich(entry: Dict[str, Any], row: sqlite3.Row) -> None:
        entry["added_at"] = row["added_at"]

    return _paginate_user_movie_table(
        settings=settings,
        uid=uid,
        table_name=table,
        select_cols_sql=f"movie_id, {ts_col} AS added_at",
        where_sql="UID = ?",
        order_by_sql=f"{ts_col} DESC, movie_id DESC",
        limit=limit,
        offset=offset,
        row_enrich_fn=_enrich,
    )


def add_to_user_list(settings: AuthSettings, uid: str, list_kind: str, movie_id: int) -> bool:
    meta = _get_list_meta(list_kind)
    table = meta["table"]
    ts_col = meta["ts_col"]

    if _get_movie_duration_info(settings, movie_id) is None:
        raise MovieNotFoundError(f"Movie {movie_id} not found")

    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        if not _user_exists(conn, uid):
            raise UserNotFoundError("User no longer exists")

        conn.execute("BEGIN IMMEDIATE;")
        try:
            exists = conn.execute(
                f"SELECT 1 FROM {table} WHERE UID = ? AND movie_id = ? LIMIT 1",
                (uid, movie_id),
            ).fetchone()
            if exists is not None:
                conn.rollback()
                return True

            count_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM {table} WHERE UID = ?",
                (uid,),
            ).fetchone()
            if count_row is not None and int(count_row["cnt"]) >= MAX_LIST_ITEMS:
                conn.rollback()
                raise ListLimitReachedError(list_kind, MAX_LIST_ITEMS)

            now_iso = to_utc_iso(utc_now())
            conn.execute(
                f"INSERT OR IGNORE INTO {table} (UID, movie_id, {ts_col}) VALUES (?, ?, ?)",
                (uid, movie_id, now_iso),
            )
            conn.commit()
            return True
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            if not _user_exists(conn, uid):
                raise UserNotFoundError("User no longer exists") from exc
            raise


def remove_from_user_list(settings: AuthSettings, uid: str, list_kind: str, movie_id: int) -> bool:
    meta = _get_list_meta(list_kind)
    table = meta["table"]
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        cur = conn.execute(
            f"DELETE FROM {table} WHERE UID = ? AND movie_id = ?",
            (uid, movie_id),
        )
        conn.commit()
        return cur.rowcount > 0


# ==============================================================================
# ОДНОРАЗОВЫЙ ИМПОРТ ЛОКАЛЬНЫХ ДАННЫХ
# ==============================================================================

def _is_strict_positive_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 1


def _is_strict_non_negative_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _extract_list_ref(raw_item: Any) -> Optional[Tuple[str, Any]]:
    from backend.utils.pnr import is_valid_pnr

    if _is_strict_positive_int(raw_item):
        return ("id", int(raw_item))
    if isinstance(raw_item, dict):
        keys = set(raw_item.keys())
        if keys == {"movie_id"} and _is_strict_positive_int(raw_item.get("movie_id")):
            return ("id", int(raw_item["movie_id"]))
        if keys == {"pnr"} and isinstance(raw_item.get("pnr"), str):
            pnr = raw_item["pnr"].strip().upper()
            if is_valid_pnr(pnr):
                return ("pnr", pnr)
    return None


def _extract_history_ref(raw_item: Any) -> Optional[Tuple[str, Any, int]]:
    from backend.utils.pnr import is_valid_pnr

    if not isinstance(raw_item, dict):
        return None
    keys = set(raw_item.keys())
    pos = raw_item.get("position")
    if not _is_strict_non_negative_int(pos):
        return None
    if keys == {"movie_id", "position"} and _is_strict_positive_int(raw_item.get("movie_id")):
        return ("id", int(raw_item["movie_id"]), int(pos))
    if keys == {"pnr", "position"} and isinstance(raw_item.get("pnr"), str):
        pnr = raw_item["pnr"].strip().upper()
        if is_valid_pnr(pnr):
            return ("pnr", pnr, int(pos))
    return None


def import_user_data(
    settings: AuthSettings,
    uid: str,
    favorites: Sequence[Any],
    watch_later: Sequence[Any],
    history: Sequence[Any],
) -> Dict[str, Any]:
    candidate_ids: Set[int] = set()
    candidate_pnrs: Set[str] = set()

    for raw in list(favorites) + list(watch_later):
        ref = _extract_list_ref(raw)
        if ref is not None:
            if ref[0] == "id":
                candidate_ids.add(ref[1])
            else:
                candidate_pnrs.add(ref[1])

    for raw in history:
        ref = _extract_history_ref(raw)
        if ref is not None:
            if ref[0] == "id":
                candidate_ids.add(ref[1])
            else:
                candidate_pnrs.add(ref[1])

    id_to_dur, pnr_to_id = _load_movies_meta_for_ids_and_pnrs(settings, candidate_ids, candidate_pnrs)

    def _resolve_movie_id(kind: str, val: Any) -> Optional[int]:
        if kind == "id":
            return val if val in id_to_dur else None
        return pnr_to_id.get(val)

    fav_accepted = 0
    fav_skipped = 0
    wl_accepted = 0
    wl_skipped = 0
    hist_accepted = 0
    hist_skipped = 0

    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        if not _user_exists(conn, uid):
            raise UserNotFoundError("User no longer exists")

        now_iso = to_utc_iso(utc_now())
        conn.execute("BEGIN IMMEDIATE;")
        try:
            def _import_list(raw_items: Sequence[Any], table: str, ts_col: str) -> Tuple[int, int]:
                accepted = 0
                skipped = 0
                existing_ids = {
                    int(r["movie_id"])
                    for r in conn.execute(f"SELECT movie_id FROM {table} WHERE UID = ?", (uid,)).fetchall()
                }
                cur_count = len(existing_ids)
                for raw in raw_items:
                    ref = _extract_list_ref(raw)
                    if ref is None:
                        skipped += 1
                        continue
                    mid = _resolve_movie_id(ref[0], ref[1])
                    if mid is None or mid in existing_ids or cur_count >= MAX_LIST_ITEMS:
                        skipped += 1
                        continue
                    conn.execute(
                        f"INSERT OR IGNORE INTO {table} (UID, movie_id, {ts_col}) VALUES (?, ?, ?)",
                        (uid, mid, now_iso),
                    )
                    existing_ids.add(mid)
                    cur_count += 1
                    accepted += 1
                return accepted, skipped

            fav_accepted, fav_skipped = _import_list(favorites, "Favorites_Link", "Added_At")
            wl_accepted, wl_skipped = _import_list(watch_later, "Watch_Later", "Added_At")

            existing_history_ids = {
                int(r["movie_id"])
                for r in conn.execute("SELECT movie_id FROM History WHERE UID = ?", (uid,)).fetchall()
            }
            for raw in history:
                ref = _extract_history_ref(raw)
                if ref is None:
                    hist_skipped += 1
                    continue
                mid = _resolve_movie_id(ref[0], ref[1])
                if mid is None:
                    hist_skipped += 1
                    continue
                pos = ref[2]
                dur_sec = id_to_dur.get(mid)
                try:
                    _, finished = _compute_progress_bounds(dur_sec, pos)
                except InvalidPositionError:
                    hist_skipped += 1
                    continue
                if mid in existing_history_ids:
                    hist_skipped += 1
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO History (UID, movie_id, Time_code, Updated_At, Finished)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (uid, mid, pos, now_iso, finished),
                )
                existing_history_ids.add(mid)
                hist_accepted += 1

            _trim_history_excess(conn, uid)
            conn.commit()
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            if not _user_exists(conn, uid):
                raise UserNotFoundError("User no longer exists") from exc
            raise

    total_accepted = fav_accepted + wl_accepted + hist_accepted
    total_skipped = fav_skipped + wl_skipped + hist_skipped
    return {
        "accepted": total_accepted,
        "skipped": total_skipped,
        "details": {
            "favorites": {"accepted": fav_accepted, "skipped": fav_skipped},
            "watch_later": {"accepted": wl_accepted, "skipped": wl_skipped},
            "history": {"accepted": hist_accepted, "skipped": hist_skipped},
        },
    }


_SHARE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_DUMMY_SHARE_TOKEN = "0" * 43


def _build_share_status(token: Optional[str]) -> Dict[str, Any]:
    clean = str(token).strip() if token else ""
    if not clean:
        return {"enabled": False, "token": None, "share_url": None}
    return {
        "enabled": True,
        "token": clean,
        "share_url": f"/HTML/library.html?share={clean}",
    }


def get_share_status(settings: AuthSettings, uid: str) -> Dict[str, Any]:
    """Возвращает текущий статус публичной ссылки «Избранное» для владельца."""
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        row = conn.execute("SELECT Link_Status FROM Users WHERE UID = ? LIMIT 1", (uid,)).fetchone()
        if row is None:
            raise UserNotFoundError("User no longer exists")
        return _build_share_status(row["Link_Status"])


def enable_share(settings: AuthSettings, uid: str) -> Dict[str, Any]:
    """Идемпотентно включает публичный доступ к «Избранному» (создаёт токен при отсутствии)."""
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        row = conn.execute("SELECT Link_Status FROM Users WHERE UID = ? LIMIT 1", (uid,)).fetchone()
        if row is None:
            raise UserNotFoundError("User no longer exists")
        existing = row["Link_Status"]
        if existing and str(existing).strip():
            return _build_share_status(existing)

        for _ in range(5):
            token = secrets.token_urlsafe(32)
            conflict = conn.execute(
                "SELECT 1 FROM Users WHERE Link_Status = ? LIMIT 1",
                (token,),
            ).fetchone()
            if conflict is not None:
                continue
            cur = conn.execute("UPDATE Users SET Link_Status = ? WHERE UID = ?", (token, uid))
            if cur.rowcount == 0:
                conn.rollback()
                raise UserNotFoundError("User no longer exists")
            conn.commit()
            return _build_share_status(token)
        raise RuntimeError("Failed to generate unique share token")


def disable_share(settings: AuthSettings, uid: str) -> Dict[str, Any]:
    """Отключает публичный доступ к «Избранному» (сбрасывает Link_Status в NULL)."""
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        cur = conn.execute("UPDATE Users SET Link_Status = NULL WHERE UID = ?", (uid,))
        if cur.rowcount == 0 and not _user_exists(conn, uid):
            conn.rollback()
            raise UserNotFoundError("User no longer exists")
        conn.commit()
        return _build_share_status(None)


def regenerate_share(settings: AuthSettings, uid: str) -> Dict[str, Any]:
    """Генерирует новый публичный токен и сразу аннулирует старую ссылку."""
    with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=False) as conn:
        if not _user_exists(conn, uid):
            raise UserNotFoundError("User no longer exists")
        for _ in range(5):
            token = secrets.token_urlsafe(32)
            conflict = conn.execute(
                "SELECT 1 FROM Users WHERE Link_Status = ? LIMIT 1",
                (token,),
            ).fetchone()
            if conflict is not None:
                continue
            conn.execute("UPDATE Users SET Link_Status = ? WHERE UID = ?", (token, uid))
            conn.commit()
            return _build_share_status(token)
        raise RuntimeError("Failed to regenerate unique share token")


def get_public_favorites_by_token(
    settings: AuthSettings,
    token: str,
    limit: int,
    offset: int,
) -> Optional[Dict[str, Any]]:
    """Возвращает публичную страницу «Избранное» по токену (без UID/Login/токена) или None."""
    candidate = str(token or "")
    syntax_ok = bool(_SHARE_TOKEN_RE.fullmatch(candidate))

    owner_uid: Optional[str] = None
    stored_token = _DUMMY_SHARE_TOKEN

    if syntax_ok:
        with open_connection(settings.USERS_DB_PATH, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
            row = conn.execute(
                "SELECT UID, Link_Status FROM Users WHERE Link_Status = ? LIMIT 1",
                (candidate,),
            ).fetchone()
            if row is not None and row["Link_Status"]:
                owner_uid = str(row["UID"])
                stored_token = str(row["Link_Status"])

    matched = hmac.compare_digest(stored_token, candidate if syntax_ok else _DUMMY_SHARE_TOKEN)
    if not syntax_ok or owner_uid is None or not matched:
        return None

    return get_user_list_paginated(settings, owner_uid, "favorites", limit, offset)

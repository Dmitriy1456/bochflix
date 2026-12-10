"""
Слой доступа к данным модуля рекомендаций. Весь SQL здесь, через `session.execute(text(...))`.

Функции строго разделены на:
  * чтение каталога (`catalog_session` -> `data/cinema.db`, read-only: `movies`, `categories`, `episodes`);
  * чтение/запись таблиц рекомендаций (`session` -> `data/recommendations.db`: `rec_*`, `user_genre_interests`).
SQL JOIN между каталогом и таблицами рекомендаций не используются.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple, TYPE_CHECKING

from sqlalchemy import text

from .config import RecommendationConfig
from .schema import DDL, SOURCE_KEY_INDEX_SQL
from .util import chunks, in_clause, to_iso

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

Row = Dict[str, Any]

_BASE_CATALOG_COLUMNS = (
    "id",
    "pnr",
    "title",
    "poster_url",
    "mobile_poster",
    "banner",
    "movie_page_url",
    "duration",
    "quality",
    "rating",
    "category_tag",
    "category_ids",
)

_OPTIONAL_CATALOG_DEFAULTS = {
    "duration_sec": "NULL",
    "year": "NULL",
    "is_hero_banner": "0",
    "is_series": "0",
}


def _escape_like_prefix(prefix: str) -> str:
    """Экранирует спецсимволы SQL LIKE (`\\`, `%`, `_`), чтобы `synth_` не совпадал с `synthX`."""
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}%"


def _table_exists(session: "Session", table_name: str) -> bool:
    row = session.execute(
        text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :name LIMIT 1"),
        {"name": table_name},
    ).scalar()
    return row is not None


def _table_columns(session: "Session", table_name: str) -> Set[str]:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        return set()
    rows = session.execute(text(f"PRAGMA table_info({table_name})")).mappings().all()
    return {str(r["name"]) for r in rows}


def _catalog_select_sql(session: "Session") -> str:
    """Строит список колонок SELECT из `movies` с безопасным fallback для минимальных тестовых схем."""
    cols = _table_columns(session, "movies")
    parts: List[str] = []
    for name in _BASE_CATALOG_COLUMNS:
        parts.append(name if name in cols else f"NULL AS {name}")
    for name, default_sql in _OPTIONAL_CATALOG_DEFAULTS.items():
        parts.append(name if name in cols else f"{default_sql} AS {name}")
    return ", ".join(parts)


# ----------------------------------------------------------------------------- схема (recommendations.db)

def create_schema(session: "Session") -> None:
    for stmt in DDL:
        session.execute(text(stmt))
    # Идемпотентная миграция, если таблица rec_events уже существовала без source_key
    ev_cols = _table_columns(session, "rec_events")
    if "source_key" not in ev_cols:
        session.execute(text("ALTER TABLE rec_events ADD COLUMN source_key TEXT DEFAULT NULL"))
    session.execute(text(SOURCE_KEY_INDEX_SQL))
    session.commit()


# ----------------------------------------------------------------------------- каталог (read-only: cinema.db)

def parse_ids(raw: Any) -> Tuple[int, ...]:
    """
    Тихая версия правила проекта (backend/utils/category_parser.py): любой некорректный токен
    делает строку невалидной -> (). Без логирования, чтобы не спамить каждый пересчёт.
    """
    if raw is None:
        return ()
    if isinstance(raw, int) and not isinstance(raw, bool):
        return (raw,) if raw > 0 else ()
    tokens = [t.strip() for t in str(raw).replace(";", ",").split(",") if t.strip()]
    ids: List[int] = []
    for t in tokens:
        if not t.isdigit() or int(t) <= 0:
            return ()
        ids.append(int(t))
    return tuple(sorted(set(ids)))


def load_genres(
    catalog_session: "Session",
    ignored_slugs: Sequence[str] = (),
) -> Dict[int, str]:
    """
    Жанры = категории каталога (кроме служебной id=0 и исключённых форматных slug,
    например `movies`, `series`, `error_category`).
    """
    if not _table_exists(catalog_session, "categories"):
        return {}
    ignored = {s.strip().lower() for s in ignored_slugs if s and s.strip()}
    rows = catalog_session.execute(
        text("SELECT id, name, slug FROM categories WHERE id > 0 ORDER BY id")
    ).mappings().all()
    out: Dict[int, str] = {}
    for r in rows:
        slug = str(r["slug"] or "").strip().lower()
        if slug and slug in ignored:
            continue
        out[int(r["id"])] = str(r["name"])
    return out


def load_genre_slugs(
    catalog_session: "Session",
    ignored_slugs: Sequence[str] = (),
) -> Dict[int, str]:
    if not _table_exists(catalog_session, "categories"):
        return {}
    ignored = {s.strip().lower() for s in ignored_slugs if s and s.strip()}
    rows = catalog_session.execute(
        text("SELECT id, slug FROM categories WHERE id > 0 ORDER BY id")
    ).mappings().all()
    out: Dict[int, str] = {}
    for r in rows:
        slug = str(r["slug"] or "").strip().lower()
        if slug and slug in ignored:
            continue
        out[int(r["id"])] = str(r["slug"] or "")
    return out


def load_catalog_rows(catalog_session: "Session") -> List[Row]:
    if not _table_exists(catalog_session, "movies"):
        return []
    select_expr = _catalog_select_sql(catalog_session)
    rows = catalog_session.execute(text(f"SELECT {select_expr} FROM movies ORDER BY id")).mappings().all()
    return [dict(r) for r in rows]


def load_episode_counts(catalog_session: "Session") -> Dict[int, int]:
    """Возвращает {movie_id: total_episodes} из таблицы `episodes` (если она есть)."""
    if not _table_exists(catalog_session, "episodes"):
        return {}
    rows = catalog_session.execute(
        text("SELECT movie_id, COUNT(*) AS cnt FROM episodes GROUP BY movie_id")
    ).mappings().all()
    return {int(r["movie_id"]): int(r["cnt"]) for r in rows}


def movie_exists(catalog_session: "Session", content_id: int) -> bool:
    if not _table_exists(catalog_session, "movies"):
        return False
    return (
        catalog_session.execute(
            text("SELECT 1 FROM movies WHERE id = :id LIMIT 1"),
            {"id": int(content_id)},
        ).scalar()
        is not None
    )


def resolve_movie_id(
    catalog_session: "Session",
    *,
    content_id: Optional[int] = None,
    pnr: Optional[str] = None,
) -> Optional[int]:
    """Находит `movies.id` по числовому ID или 6-символьному PNR."""
    if not _table_exists(catalog_session, "movies"):
        return None
    if content_id is not None:
        row = catalog_session.execute(
            text("SELECT id FROM movies WHERE id = :id LIMIT 1"),
            {"id": int(content_id)},
        ).scalar()
        return int(row) if row is not None else None
    if pnr:
        row = catalog_session.execute(
            text("SELECT id FROM movies WHERE UPPER(pnr) = :pnr LIMIT 1"),
            {"pnr": str(pnr).strip().upper()},
        ).scalar()
        return int(row) if row is not None else None
    return None


def load_top_movies_plain(
    catalog_session: "Session",
    limit: int,
    *,
    hero_only: bool = False,
    popular_only: bool = False,
) -> List[Row]:
    """Последний рубеж деградации: прямое чтение `movies` по рейтингу/id без снимка и кэша."""
    if not _table_exists(catalog_session, "movies"):
        return []
    cols = _table_columns(catalog_session, "movies")
    select_expr = _catalog_select_sql(catalog_session)
    where_parts: List[str] = []
    if hero_only and "is_hero_banner" in cols:
        where_parts.append("is_hero_banner = 1")
    if popular_only and "category_tag" in cols:
        where_parts.append("category_tag IN ('new', 'popular', 'new_popular')")
    where_sql = f" WHERE {' AND '.join(where_parts)}" if where_parts else ""
    rows = catalog_session.execute(
        text(f"SELECT {select_expr} FROM movies{where_sql} ORDER BY COALESCE(rating, 0) DESC, id DESC LIMIT :n"),
        {"n": int(limit)},
    ).mappings().all()
    return [dict(r) for r in rows]


# ----------------------------------------------------------------------------- метаданные контента

def sync_content_meta(
    rec_session: "Session",
    catalog: Sequence[Row],
    cfg: RecommendationConfig,
    now: datetime,
) -> int:
    """
    Дозаполняет rec_content_meta для фильмов, которых там ещё нет.
      * при ПЕРВОЙ синхронизации возраст добавления оценивается по порядку id
        (для category_tag new/new_popular ограничивается backfill_new_age_days);
      * фильмы, появившиеся позже, получают added_at = now.
    Реальный год выпуска читается напрямую из `movies.year` (обновляется через OMDb).
    """
    if not catalog:
        return 0
    existing = {
        int(r["content_id"])
        for r in rec_session.execute(text("SELECT content_id FROM rec_content_meta")).mappings().all()
    }
    first_run = not existing
    max_id = max(int(r["id"]) for r in catalog)
    params = []
    for r in catalog:
        cid = int(r["id"])
        if cid in existing:
            continue
        age_days = 0.0
        if first_run:
            age_days = min((max_id - cid) * cfg.backfill_days_per_id, cfg.backfill_max_age_days)
            if r.get("category_tag") in ("new", "new_popular"):
                age_days = min(age_days, cfg.backfill_new_age_days)
        params.append({"cid": cid, "added": to_iso(now - timedelta(days=age_days))})
    if params:
        rec_session.execute(
            text("INSERT OR IGNORE INTO rec_content_meta (content_id, added_at) VALUES (:cid, :added)"),
            params,
        )
        rec_session.commit()
    return len(params)


def load_content_meta(rec_session: "Session") -> Dict[int, Row]:
    rows = rec_session.execute(
        text("SELECT content_id, added_at, age_rating, series_id, season, episode FROM rec_content_meta")
    ).mappings().all()
    return {int(r["content_id"]): dict(r) for r in rows}


# ----------------------------------------------------------------------------- события и гостевые хиты

def find_recent_duplicate(
    rec_session: "Session",
    user_id: str,
    content_id: int,
    event_type: str,
    since: datetime,
) -> bool:
    row = rec_session.execute(
        text(
            "SELECT 1 FROM rec_events WHERE user_id = :u AND content_id = :c AND event_type = :t "
            "AND created_at >= :since LIMIT 1"
        ),
        {"u": str(user_id), "c": int(content_id), "t": event_type, "since": to_iso(since)},
    ).scalar()
    return row is not None


def insert_event(
    rec_session: "Session",
    user_id: str,
    content_id: int,
    event_type: str,
    created_at: datetime,
    progress_seconds: Optional[float] = None,
    duration_seconds: Optional[float] = None,
    synthetic: bool = False,
    source_key: Optional[str] = None,
) -> bool:
    """Вставляет событие. При заданном `source_key` дубликат тихо игнорируется (`False`)."""
    stmt = (
        "INSERT OR IGNORE INTO rec_events "
        "(user_id, content_id, event_type, progress_seconds, duration_seconds, created_at, processed, synthetic, source_key) "
        "VALUES (:u, :c, :t, :p, :d, :ts, 0, :s, :sk)"
        if source_key is not None
        else "INSERT INTO rec_events "
        "(user_id, content_id, event_type, progress_seconds, duration_seconds, created_at, processed, synthetic, source_key) "
        "VALUES (:u, :c, :t, :p, :d, :ts, 0, :s, NULL)"
    )
    res = rec_session.execute(
        text(stmt),
        {
            "u": str(user_id),
            "c": int(content_id),
            "t": event_type,
            "p": progress_seconds,
            "d": duration_seconds,
            "ts": to_iso(created_at),
            "s": 1 if synthetic else 0,
            "sk": source_key,
        },
    )
    return int(res.rowcount or 0) > 0


def insert_events_bulk(rec_session: "Session", events: Sequence[Row]) -> int:
    if not events:
        return 0
    payload = [
        {
            "u": str(e["user_id"]),
            "c": int(e["content_id"]),
            "t": str(e["event_type"]),
            "p": e.get("progress_seconds"),
            "d": e.get("duration_seconds"),
            "ts": to_iso(e["created_at"]) if isinstance(e["created_at"], datetime) else str(e["created_at"]),
            "s": 1 if e.get("synthetic") else 0,
            "sk": e.get("source_key"),
        }
        for e in events
    ]
    res = rec_session.execute(
        text(
            "INSERT OR IGNORE INTO rec_events "
            "(user_id, content_id, event_type, progress_seconds, duration_seconds, created_at, processed, synthetic, source_key) "
            "VALUES (:u, :c, :t, :p, :d, :ts, 0, :s, :sk)"
        ),
        payload,
    )
    return int(res.rowcount or 0)


def existing_source_keys(rec_session: "Session", keys: Sequence[str]) -> Set[str]:
    """Возвращает подмножество `source_key`, уже присутствующих в `rec_events`."""
    found: Set[str] = set()
    unique = [k for k in dict.fromkeys(keys) if k]
    for part in chunks(unique, 450):
        ph, params = in_clause("sk", part)
        rows = rec_session.execute(
            text(f"SELECT source_key FROM rec_events WHERE source_key IN ({ph})"),
            params,
        ).scalars().all()
        found.update(str(r) for r in rows if r is not None)
    return found


def fetch_pending_events(rec_session: "Session", limit: int) -> List[Row]:
    rows = rec_session.execute(
        text(
            "SELECT id, user_id, content_id, event_type, created_at FROM rec_events "
            "WHERE processed = 0 ORDER BY id LIMIT :n"
        ),
        {"n": int(limit)},
    ).mappings().all()
    return [dict(r) for r in rows]


def mark_events_processed(rec_session: "Session", ids: Sequence[int]) -> None:
    if ids:
        rec_session.execute(
            text("UPDATE rec_events SET processed = 1 WHERE id = :id"),
            [{"id": int(i)} for i in ids],
        )


def purge_old_events(rec_session: "Session", older_than: datetime) -> int:
    """
    Удаляет старые обработанные события.
    Записи с `source_key IS NOT NULL` (синхронизация из `users.db`) сохраняются,
    чтобы повторная синхронизация не начислила те же баллы второй раз.
    """
    res = rec_session.execute(
        text(
            "DELETE FROM rec_events WHERE processed = 1 AND source_key IS NULL AND created_at < :cutoff"
        ),
        {"cutoff": to_iso(older_than)},
    )
    return int(res.rowcount or 0)


def increment_guest_hit(
    rec_session: "Session",
    content_id: int,
    event_type: str,
    now: datetime,
    count: int = 1,
) -> None:
    """Этап C: инкремент строго анонимного дневного счётчика интереса гостей."""
    hit_date = now.strftime("%Y-%m-%d")
    rec_session.execute(
        text(
            "INSERT INTO rec_guest_hits (content_id, hit_date, event_type, hits, updated_at) "
            "VALUES (:c, :d, :t, :n, :ts) "
            "ON CONFLICT(content_id, hit_date, event_type) DO UPDATE SET "
            "hits = hits + excluded.hits, updated_at = excluded.updated_at"
        ),
        {
            "c": int(content_id),
            "d": hit_date,
            "t": str(event_type),
            "n": max(1, int(count)),
            "ts": to_iso(now),
        },
    )


def load_guest_hits_popularity(
    rec_session: "Session",
    since_date: str,
    cfg: RecommendationConfig,
) -> Dict[int, float]:
    """Суммирует взвешенные анонимные хиты гостей за окно `hit_date >= since_date`."""
    if cfg.guest_hit_weight <= 0:
        return {}
    rows = rec_session.execute(
        text(
            "SELECT content_id, event_type, SUM(hits) AS total_hits "
            "FROM rec_guest_hits WHERE hit_date >= :since GROUP BY content_id, event_type"
        ),
        {"since": since_date},
    ).mappings().all()
    out: Dict[int, float] = {}
    for r in rows:
        w = float(cfg.event_weights.get(str(r["event_type"]), 0.0))
        if w <= 0:
            continue
        cid = int(r["content_id"])
        out[cid] = out.get(cid, 0.0) + float(r["total_hits"] or 0) * w * cfg.guest_hit_weight
    return out


def purge_old_guest_hits(rec_session: "Session", older_than_date: str) -> int:
    res = rec_session.execute(
        text("DELETE FROM rec_guest_hits WHERE hit_date < :cutoff"),
        {"cutoff": older_than_date},
    )
    return int(res.rowcount or 0)


def compute_popularity(
    rec_session: "Session",
    since: datetime,
    cfg: RecommendationConfig,
) -> Dict[int, float]:
    """
    Σ весов событий (`rec_events`) + взвешенных анонимных хитов гостей (`rec_guest_hits`)
    за скользящее окно (последние N дней). Отрицательные суммы обрезаются до 0.
    """
    cases = " ".join(
        f"WHEN '{k}' THEN {float(v)}" for k, v in cfg.event_weights.items() if re.fullmatch(r"[A-Z_]+", k)
    )
    synth = "" if cfg.synthetic_in_popularity else " AND synthetic = 0"
    totals: Dict[int, float] = {}
    if cases:
        rows = rec_session.execute(
            text(
                f"SELECT content_id, SUM(CASE event_type {cases} ELSE 0 END) AS pop FROM rec_events "
                f"WHERE created_at >= :since{synth} GROUP BY content_id"
            ),
            {"since": to_iso(since)},
        ).mappings().all()
        for r in rows:
            totals[int(r["content_id"])] = float(r["pop"] or 0.0)

    guest_pop = load_guest_hits_popularity(rec_session, since.strftime("%Y-%m-%d"), cfg)
    for cid, gval in guest_pop.items():
        totals[cid] = totals.get(cid, 0.0) + gval

    return {cid: max(0.0, val) for cid, val in totals.items()}


def replace_item_stats(rec_session: "Session", stats: Dict[int, float], now: datetime) -> None:
    rec_session.execute(text("DELETE FROM rec_item_stats"))
    if stats:
        rec_session.execute(
            text("INSERT INTO rec_item_stats (content_id, popularity_30d, updated_at) VALUES (:c, :p, :ts)"),
            [{"c": int(c), "p": float(p), "ts": to_iso(now)} for c, p in stats.items()],
        )
    rec_session.commit()


def load_item_stats(rec_session: "Session") -> Dict[int, float]:
    rows = rec_session.execute(text("SELECT content_id, popularity_30d FROM rec_item_stats")).mappings().all()
    return {int(r["content_id"]): float(r["popularity_30d"]) for r in rows}


# ----------------------------------------------------------------------------- профили (матрица заинтересованности)

def load_user_vectors(rec_session: "Session", user_ids: Sequence[str]) -> Dict[str, Dict[int, float]]:
    result: Dict[str, Dict[int, float]] = {}
    str_ids = [str(u) for u in user_ids]
    for part in chunks(str_ids, 500):
        ph, params = in_clause("u", part)
        rows = rec_session.execute(
            text(f"SELECT user_id, genre_id, score FROM user_genre_interests WHERE user_id IN ({ph})"),
            params,
        ).mappings().all()
        for r in rows:
            result.setdefault(str(r["user_id"]), {})[int(r["genre_id"])] = float(r["score"])
    return result


def load_all_user_vectors(rec_session: "Session") -> Dict[str, Dict[int, float]]:
    rows = rec_session.execute(
        text("SELECT user_id, genre_id, score FROM user_genre_interests WHERE score > 0")
    ).mappings().all()
    result: Dict[str, Dict[int, float]] = {}
    for r in rows:
        result.setdefault(str(r["user_id"]), {})[int(r["genre_id"])] = float(r["score"])
    return result


def upsert_vector_rows(rec_session: "Session", rows: Sequence[Row], now: datetime) -> None:
    if rows:
        rec_session.execute(
            text(
                "INSERT INTO user_genre_interests (user_id, genre_id, score, updated_at) VALUES (:u, :g, :s, :ts) "
                "ON CONFLICT(user_id, genre_id) DO UPDATE SET score = excluded.score, updated_at = excluded.updated_at"
            ),
            [
                {"u": str(r["user_id"]), "g": int(r["genre_id"]), "s": float(r["score"]), "ts": to_iso(now)}
                for r in rows
            ],
        )


def load_user_item_scores_for(rec_session: "Session", user_ids: Sequence[str]) -> Dict[Tuple[str, int], Row]:
    result: Dict[Tuple[str, int], Row] = {}
    str_ids = [str(u) for u in user_ids]
    for part in chunks(str_ids, 500):
        ph, params = in_clause("u", part)
        rows = rec_session.execute(
            text(
                f"SELECT user_id, content_id, score, completed, last_event_at "
                f"FROM rec_user_item_scores WHERE user_id IN ({ph})"
            ),
            params,
        ).mappings().all()
        for r in rows:
            uid = str(r["user_id"])
            cid = int(r["content_id"])
            item = dict(r)
            item["user_id"] = uid
            item["content_id"] = cid
            result[(uid, cid)] = item
    return result


def upsert_item_scores(rec_session: "Session", rows: Sequence[Row]) -> None:
    if rows:
        rec_session.execute(
            text(
                "INSERT INTO rec_user_item_scores (user_id, content_id, score, completed, last_event_at) "
                "VALUES (:u, :c, :s, :done, :ts) ON CONFLICT(user_id, content_id) DO UPDATE SET "
                "score = excluded.score, completed = excluded.completed, last_event_at = excluded.last_event_at"
            ),
            [
                {
                    "u": str(r["user_id"]),
                    "c": int(r["content_id"]),
                    "s": float(r["score"]),
                    "done": int(r["completed"]),
                    "ts": r["last_event_at"],
                }
                for r in rows
            ],
        )


def load_user_states(rec_session: "Session", user_ids: Sequence[str]) -> Dict[str, int]:
    result: Dict[str, int] = {}
    str_ids = [str(u) for u in user_ids]
    for part in chunks(str_ids, 500):
        ph, params = in_clause("u", part)
        rows = rec_session.execute(
            text(f"SELECT user_id, positive_actions FROM rec_user_state WHERE user_id IN ({ph})"),
            params,
        ).mappings().all()
        for r in rows:
            result[str(r["user_id"])] = int(r["positive_actions"])
    return result


def upsert_user_states(rec_session: "Session", states: Dict[str, int], now: datetime) -> None:
    if states:
        rec_session.execute(
            text(
                "INSERT INTO rec_user_state (user_id, positive_actions, updated_at) VALUES (:u, :n, :ts) "
                "ON CONFLICT(user_id) DO UPDATE SET positive_actions = excluded.positive_actions, updated_at = excluded.updated_at"
            ),
            [{"u": str(u), "n": int(n), "ts": to_iso(now)} for u, n in states.items()],
        )


# ----------------------------------------------------------------------------- чтение для конвейера

def load_user_vector(rec_session: "Session", user_id: str) -> Dict[int, float]:
    uid = str(user_id)
    return load_user_vectors(rec_session, [uid]).get(uid, {})


def load_positive_actions(rec_session: "Session", user_id: str) -> int:
    uid = str(user_id)
    return load_user_states(rec_session, [uid]).get(uid, 0)


def load_watched_ids(rec_session: "Session", user_id: str) -> Set[int]:
    rows = rec_session.execute(
        text("SELECT content_id FROM rec_user_item_scores WHERE user_id = :u AND completed = 1"),
        {"u": str(user_id)},
    ).mappings().all()
    return {int(r["content_id"]) for r in rows}


def load_recent_items(rec_session: "Session", user_id: str, limit: int, min_score: float = 1.0) -> List[int]:
    """Недавние фильмы с положительным сигналом (для «Потому что вы смотрели…» и item-to-item)."""
    rows = rec_session.execute(
        text(
            "SELECT content_id FROM rec_user_item_scores WHERE user_id = :u AND score >= :m "
            "ORDER BY last_event_at DESC, content_id DESC LIMIT :n"
        ),
        {"u": str(user_id), "m": float(min_score), "n": int(limit)},
    ).mappings().all()
    return [int(r["content_id"]) for r in rows]


def load_neighbor_item_scores(
    rec_session: "Session",
    user_ids: Sequence[str],
    min_score: float,
) -> List[Tuple[str, int, float]]:
    out: List[Tuple[str, int, float]] = []
    str_ids = [str(u) for u in user_ids]
    for part in chunks(str_ids, 500):
        ph, params = in_clause("u", part)
        params["m"] = float(min_score)
        rows = rec_session.execute(
            text(f"SELECT user_id, content_id, score FROM rec_user_item_scores WHERE user_id IN ({ph}) AND score >= :m"),
            params,
        ).mappings().all()
        out.extend((str(r["user_id"]), int(r["content_id"]), float(r["score"])) for r in rows)
    return out


def load_co_occurrence(rec_session: "Session", seed_id: int, limit: int = 100) -> Dict[int, int]:
    """Сколько пользователей с положительным сигналом по seed тоже положительно взаимодействовали с фильмом X."""
    rows = rec_session.execute(
        text(
            "SELECT b.content_id AS cid, COUNT(*) AS n FROM rec_user_item_scores a "
            "JOIN rec_user_item_scores b ON a.user_id = b.user_id AND b.content_id <> a.content_id "
            "WHERE a.content_id = :s AND a.score > 0 AND b.score > 0 "
            "GROUP BY b.content_id ORDER BY n DESC LIMIT :n"
        ),
        {"s": int(seed_id), "n": int(limit)},
    ).mappings().all()
    return {int(r["cid"]): int(r["n"]) for r in rows}


# ----------------------------------------------------------------------------- матрица и синтетика

def export_matrix(
    rec_session: "Session",
    user_ids: Optional[Sequence[str]] = None,
    *,
    catalog_session: Optional["Session"] = None,
    ignored_slugs: Sequence[str] = (),
) -> Dict[str, Any]:
    """
    Матрица заинтересованности в широком виде: [user_id, genre_1, genre_2, ...].
    Отсутствующая пара (user, genre) — 0.0.
    """
    cat_sess = catalog_session or rec_session
    genres = load_genres(cat_sess, ignored_slugs=ignored_slugs)
    genre_ids = list(genres)
    vectors = (
        load_user_vectors(rec_session, user_ids)
        if user_ids is not None
        else _all_vectors_incl_zero(rec_session)
    )
    rows = []
    for uid in sorted(vectors):
        vec = vectors[uid]
        rows.append([uid] + [round(vec.get(g, 0.0), 4) for g in genre_ids])
    return {"columns": ["user_id"] + [genres[g] for g in genre_ids], "genre_ids": genre_ids, "rows": rows}


def _all_vectors_incl_zero(rec_session: "Session") -> Dict[str, Dict[int, float]]:
    rows = rec_session.execute(text("SELECT user_id, genre_id, score FROM user_genre_interests")).mappings().all()
    result: Dict[str, Dict[int, float]] = {}
    for r in rows:
        result.setdefault(str(r["user_id"]), {})[int(r["genre_id"])] = float(r["score"])
    return result


def delete_synthetic(rec_session: "Session", synthetic_id_prefix: str) -> None:
    like_pattern = _escape_like_prefix(synthetic_id_prefix)
    p = {"pref": like_pattern}
    rec_session.execute(
        text("DELETE FROM rec_events WHERE synthetic = 1 OR user_id LIKE :pref ESCAPE '\\'"),
        p,
    )
    rec_session.execute(
        text("DELETE FROM user_genre_interests WHERE user_id LIKE :pref ESCAPE '\\'"),
        p,
    )
    rec_session.execute(
        text("DELETE FROM rec_user_item_scores WHERE user_id LIKE :pref ESCAPE '\\'"),
        p,
    )
    rec_session.execute(
        text("DELETE FROM rec_user_state WHERE user_id LIKE :pref ESCAPE '\\'"),
        p,
    )
    rec_session.commit()

"""
DDL таблиц модуля рекомендаций (хранятся в отдельной БД data/recommendations.db).

Таблицы создаются через `CREATE TABLE IF NOT EXISTS` и полностью изолированы
от каталога (`data/cinema.db`) и авторизации (`data/users.db`).
`user_id` имеет тип TEXT (совместим со строковыми UUID из `Users.UID`).

Таблицы:
  * rec_events           — сырые события авторизованных пользователей (и синхронизация из users.db)
  * user_genre_interests — нормализованная матрица заинтересованности (user_id, genre_id, score)
  * rec_user_item_scores — агрегированные сигналы «пользователь — фильм» (CF / item-to-item / watched)
  * rec_user_state       — счётчик сильных положительных действий (вход для StrategySelector)
  * rec_content_meta     — вспомогательные метаданные контента (added_at, age_rating, series_id...)
  * rec_item_stats       — популярность за скользящее окно (events + анонимные гостевые хиты)
  * rec_guest_hits       — этап C: строго анонимные дневные счётчики интереса гостей (без PII/IP/cookie)
"""

from __future__ import annotations

from typing import List

DDL: List[str] = [
    # Сырые события взаимодействий (источник правды для фонового пересчёта)
    """
    CREATE TABLE IF NOT EXISTS rec_events (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id          TEXT NOT NULL,
        content_id       INTEGER NOT NULL,
        event_type       VARCHAR(32) NOT NULL,
        progress_seconds REAL,
        duration_seconds REAL,
        created_at       VARCHAR(32) NOT NULL,
        processed        INTEGER NOT NULL DEFAULT 0,
        synthetic        INTEGER NOT NULL DEFAULT 0,
        source_key       TEXT DEFAULT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_rec_events_pending ON rec_events (processed, id)",
    "CREATE INDEX IF NOT EXISTS ix_rec_events_user_content ON rec_events (user_id, content_id)",
    "CREATE INDEX IF NOT EXISTS ix_rec_events_created ON rec_events (created_at)",
    # Таблица заинтересованности пользователей в жанрах
    """
    CREATE TABLE IF NOT EXISTS user_genre_interests (
        user_id    TEXT NOT NULL,
        genre_id   INTEGER NOT NULL,
        score      REAL NOT NULL DEFAULT 0.0,
        updated_at VARCHAR(32),
        PRIMARY KEY (user_id, genre_id)
    )
    """,
    # Агрегированные сигналы «пользователь — фильм» (для collaborative и item-to-item)
    """
    CREATE TABLE IF NOT EXISTS rec_user_item_scores (
        user_id       TEXT NOT NULL,
        content_id    INTEGER NOT NULL,
        score         REAL NOT NULL DEFAULT 0.0,
        completed     INTEGER NOT NULL DEFAULT 0,
        last_event_at VARCHAR(32),
        PRIMARY KEY (user_id, content_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_rec_uis_content ON rec_user_item_scores (content_id)",
    # Счётчик сильных положительных действий — вход для StrategySelector
    """
    CREATE TABLE IF NOT EXISTS rec_user_state (
        user_id          TEXT PRIMARY KEY,
        positive_actions INTEGER NOT NULL DEFAULT 0,
        updated_at       VARCHAR(32)
    )
    """,
    # Метаданные контента (дата добавления fallback, возрастной рейтинг, опц. мета сериала)
    """
    CREATE TABLE IF NOT EXISTS rec_content_meta (
        content_id  INTEGER PRIMARY KEY,
        added_at    VARCHAR(32) NOT NULL,
        age_rating  INTEGER,
        series_id   INTEGER,
        season      INTEGER,
        episode     INTEGER
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_rec_meta_series ON rec_content_meta (series_id, season, episode)",
    # Популярность за скользящее окно (пересчитывается планировщиком)
    """
    CREATE TABLE IF NOT EXISTS rec_item_stats (
        content_id     INTEGER PRIMARY KEY,
        popularity_30d REAL NOT NULL DEFAULT 0.0,
        updated_at     VARCHAR(32)
    )
    """,
    # Этап C: строго анонимные агрегированные хиты гостей (без user_id, IP, cookie, fingerprint)
    """
    CREATE TABLE IF NOT EXISTS rec_guest_hits (
        content_id INTEGER NOT NULL,
        hit_date   VARCHAR(10) NOT NULL,
        event_type VARCHAR(32) NOT NULL,
        hits       INTEGER NOT NULL DEFAULT 0 CHECK (hits >= 0),
        updated_at VARCHAR(32),
        PRIMARY KEY (content_id, hit_date, event_type)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_rec_guest_hits_date ON rec_guest_hits (hit_date)",
]

SOURCE_KEY_INDEX_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_rec_events_source_key "
    "ON rec_events (source_key) WHERE source_key IS NOT NULL"
)

TABLES = [
    "rec_events",
    "user_genre_interests",
    "rec_user_item_scores",
    "rec_user_state",
    "rec_content_meta",
    "rec_item_stats",
    "rec_guest_hits",
]

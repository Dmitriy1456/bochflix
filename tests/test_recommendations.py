"""
Тесты модуля рекомендаций (`recommendations/`).

Покрывают:
  * раздельные БД (`recommendations.db` read/write + `cinema.db` строго read-only);
  * строковые UUID `user_id` и синтетический префикс `synth_*` (с экранированием SQL LIKE);
  * расширенные веса событий (сильные, мягкие, негативные, `REC_WEIGHT_*`);
  * исключение форматных категорий (`movies`, `series`, `error_category`);
  * учёт реального `movies.year` (OMDb) и fallback на `added_at`;
  * единый гостевой профиль (`guest`), `POST /hero-banners`, `POST /for-you` (`ids`/`pnrs`, без утечки `UID`);
  * мягкий штраф `watched_penalty` и `rank_candidates`;
  * этап A (`users_sync.py`: read-only идемпотентный импорт из `users.db`, сериалы);
  * этап B (`hooks.py`: sync/async-хуки, fail-safe, `REC_HOOKS_ENABLED=0`, `EARLY_EXIT` фильтры);
  * этап C (`rec_guest_hits`, `POST /guest-hits`, клиентский `front-end/JS/rec-tracker.js` через Node.js);
  * стандарты безопасности Bochflix (реальный JWT из `auth/`, игнор `X-User-Id`, CSRF `Origin`, роль `Admin`, `REC_ADMIN_TOKEN`).

Запуск: pytest tests/test_recommendations.py -v
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
import sqlite3
import subprocess
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from recommendations import RecommendationService, setup_recommendations
from recommendations import hooks, repository as repo
from recommendations.config import RecommendationConfig, load_config
from recommendations.db import create_sqlite_session_factory
from recommendations.events import EventType, normalize_event_type, normalize_guest_event_type
from recommendations.pipeline import LinearRanker, PipelineEnv, UserContext, recency_score, year_proximity
from recommendations.scheduler import RecommendationScheduler
from recommendations.strategy import ColdStartStrategy, HybridStrategy, PersonalStrategy, StrategySelector
from recommendations.synthetic import assign_clusters
from recommendations.util import utcnow
from recommendations.vectors import SparseVector, cosine, minmax_normalize

GENRES = {
    1: ("Фантастика", "sci-fi"),
    2: ("Боевики", "action"),
    3: ("Драмы", "drama"),
    4: ("Триллеры", "thriller"),
    5: ("Комедии", "comedy"),
    6: ("Семейное", "family"),
}
FORMAT_CATEGORIES = {
    0: ("Bochflix", "error_category"),
    100: ("Фильмы", "movies"),
    101: ("Сериалы", "series"),
}

# id фильма -> жанры; 1..12 sci-fi/action, 13..24 drama/thriller, 25..36 comedy/family
MOVIES = {}
for _i in range(1, 37):
    _block = (_i - 1) // 12
    MOVIES[_i] = [(1, 2), (3, 4), (5, 6)][_block] if _i % 2 else [(1,), (3,), (5,)][_block]

MOVIES_DDL = """
CREATE TABLE movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pnr VARCHAR(6) UNIQUE NOT NULL,
    title VARCHAR(255) NOT NULL,
    description TEXT NOT NULL,
    plot TEXT,
    duration VARCHAR(50) NOT NULL,
    duration_sec INTEGER,
    quality VARCHAR(50) NOT NULL,
    poster_url VARCHAR(500) NOT NULL,
    banner VARCHAR(500) NOT NULL,
    mobile_poster VARCHAR(500) NOT NULL,
    movie_page_url VARCHAR(500) NOT NULL,
    logo_url VARCHAR(500),
    trailer VARCHAR(500),
    is_hero_banner BOOLEAN NOT NULL DEFAULT 0,
    is_series BOOLEAN NOT NULL DEFAULT 0,
    category_tag VARCHAR(50) NOT NULL DEFAULT 'none',
    category_ids VARCHAR(255) DEFAULT '',
    banner_desktop_url VARCHAR(500),
    banner_mobile_url VARCHAR(500),
    trailer_url VARCHAR(500),
    rating FLOAT,
    year INTEGER
)
"""

CATEGORIES_DDL = """
CREATE TABLE categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name VARCHAR(100) NOT NULL,
    slug VARCHAR(100) UNIQUE,
    icon_path VARCHAR(500)
)
"""

EPISODES_DDL = """
CREATE TABLE episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    movie_id INTEGER NOT NULL,
    season INTEGER NOT NULL,
    episode INTEGER NOT NULL,
    title VARCHAR(255),
    duration VARCHAR(50) NOT NULL DEFAULT '45 мин',
    quality VARCHAR(50) NOT NULL DEFAULT 'FHD',
    video_url VARCHAR(500) NOT NULL
)
"""

USERS_TEST_SCHEMA = """
CREATE TABLE Users (
    UID TEXT PRIMARY KEY,
    Login TEXT NOT NULL,
    Password TEXT NOT NULL,
    Role TEXT NOT NULL DEFAULT 'User',
    Link_Status TEXT DEFAULT NULL
);
CREATE TABLE History (
    UID TEXT NOT NULL,
    movie_id INTEGER NOT NULL,
    Time_code INTEGER NOT NULL DEFAULT 0,
    Updated_At TEXT NOT NULL,
    Finished INTEGER NOT NULL DEFAULT 0,
    Season INTEGER DEFAULT NULL,
    Episode INTEGER DEFAULT NULL,
    PRIMARY KEY (UID, movie_id)
);
CREATE TABLE Episode_History (
    UID TEXT NOT NULL,
    movie_id INTEGER NOT NULL,
    Season INTEGER NOT NULL,
    Episode INTEGER NOT NULL,
    Time_code INTEGER NOT NULL DEFAULT 0,
    Updated_At TEXT NOT NULL,
    Finished INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (UID, movie_id, Season, Episode)
);
CREATE TABLE Favorites_Link (
    UID TEXT NOT NULL,
    movie_id INTEGER NOT NULL,
    Added_At TEXT NOT NULL,
    PRIMARY KEY (UID, movie_id)
);
CREATE TABLE Watch_Later (
    UID TEXT NOT NULL,
    movie_id INTEGER NOT NULL,
    Added_At TEXT NOT NULL,
    PRIMARY KEY (UID, movie_id)
);
"""

UID_1 = "11111111-1111-4111-8111-111111111111"
UID_2 = "22222222-2222-4222-8222-222222222222"
UID_3 = "33333333-3333-4333-8333-333333333333"
TEST_JWT_SECRET = "super-secret-recommendations-test-key-32-chars!"


def _populate_catalog_db(db_file: Path) -> None:
    conn = sqlite3.connect(str(db_file))
    try:
        conn.executescript(MOVIES_DDL + ";" + CATEGORIES_DDL + ";" + EPISODES_DDL + ";")
        for cid, (name, slug) in FORMAT_CATEGORIES.items():
            conn.execute("INSERT INTO categories (id, name, slug) VALUES (?, ?, ?)", (cid, name, slug))
        for gid, (name, slug) in GENRES.items():
            conn.execute("INSERT INTO categories (id, name, slug) VALUES (?, ?, ?)", (gid, name, slug))
        for mid, gids in MOVIES.items():
            # Примешиваем форматную категорию 100 («Фильмы») или 101 («Сериалы» для mid==36),
            # чтобы проверить её фильтрацию из жанровых векторов.
            is_series = 1 if mid == 36 else 0
            fmt_cat = 101 if is_series else 100
            all_cids = ",".join(map(str, (*gids, fmt_cat)))
            is_hero = 1 if mid in (1, 2, 13, 14, 25, 26, 36) else 0
            if mid in (1, 13, 25):
                tag = "new_popular"
            elif mid in (2, 14):
                tag = "popular"
            elif mid in (12, 24, 36):
                tag = "new"
            else:
                tag = "none"
            year_val = None if mid == 1 else (2014 + (mid % 13))
            conn.execute(
                """
                INSERT INTO movies (
                    id, pnr, title, description, duration, duration_sec, quality,
                    poster_url, banner, mobile_poster, movie_page_url,
                    is_hero_banner, is_series, category_tag, category_ids, rating, year
                ) VALUES (?, ?, ?, 'd', '1 ч 40 мин', 6000, 'FHD', '/p', '/b', '/m', '/mv', ?, ?, ?, ?, ?, ?)
                """,
                (mid, f"P{mid:05d}", f"Фильм {mid}", is_hero, is_series, tag, all_cids, 5.0 + (mid % 5), year_val),
            )
        # Сериал id=36 имеет 3 серии
        for ep in (1, 2, 3):
            conn.execute(
                "INSERT INTO episodes (movie_id, season, episode, title, video_url) VALUES (36, 1, ?, ?, ?)",
                (ep, f"Серия {ep}", f"/movie/video/P00036_s01e0{ep}.mp4"),
            )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def dual_dbs(tmp_path: Path):
    """Раздельные БД: `cinema.db` (строго read-only) и `recommendations.db` (read/write)."""
    cat_file = tmp_path / "cinema.db"
    rec_file = tmp_path / "recommendations.db"
    users_file = tmp_path / "users.db"
    _populate_catalog_db(cat_file)
    rec_eng, rec_factory = create_sqlite_session_factory(rec_file, readonly=False)
    cat_eng, cat_factory = create_sqlite_session_factory(cat_file, readonly=True)
    try:
        yield {
            "cat_file": cat_file,
            "rec_file": rec_file,
            "users_file": users_file,
            "rec_factory": rec_factory,
            "cat_factory": cat_factory,
        }
    finally:
        rec_eng.dispose()
        cat_eng.dispose()


@pytest.fixture()
def svc(dual_dbs) -> RecommendationService:
    s = RecommendationService(
        dual_dbs["rec_factory"],
        RecommendationConfig(),
        catalog_session_factory=dual_dbs["cat_factory"],
        users_db_path=dual_dbs["users_file"],
    )
    s.ensure_schema()
    return s


def push(service: RecommendationService, user_id: str, content_id: int, event, **kw) -> None:
    with service._rec_session() as s:
        ev_name = event.value if isinstance(event, EventType) else str(event)
        repo.insert_event(s, str(user_id), content_id, ev_name, utcnow(), **kw)
        s.commit()


def vector_of(service: RecommendationService, user_id: str):
    with service._rec_session() as s:
        return repo.load_user_vector(s, str(user_id))


# ----------------------------------------------------------------------------- 1. Изоляция БД и форматные категории

def test_separate_db_keeps_catalog_strictly_readonly_and_untouched(svc, dual_dbs):
    svc.seed_synthetic(n_users=10)
    svc.ingest_event(UID_1, 1, "FAVORITE_ADDED")
    svc.ingest_guest_hit(1, "BANNER_CLICK")
    svc.refresh(force=True)

    # В cinema.db строго исходные 3 таблицы — никаких rec_*
    conn = sqlite3.connect(str(dual_dbs["cat_file"]))
    try:
        cat_tables = sorted(
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        )
    finally:
        conn.close()
    assert cat_tables == ["categories", "episodes", "movies"]

    # В recommendations.db созданы все 7 таблиц рекомендаций
    rconn = sqlite3.connect(str(dual_dbs["rec_file"]))
    try:
        rec_tables = {
            r[0] for r in rconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    finally:
        rconn.close()
    assert {
        "rec_events",
        "user_genre_interests",
        "rec_user_item_scores",
        "rec_user_state",
        "rec_content_meta",
        "rec_item_stats",
        "rec_guest_hits",
    } <= rec_tables

    # Read-only сессия каталога физически блокирует запись (PRAGMA query_only = ON)
    with svc._catalog_session() as cat_s:
        with pytest.raises(Exception):
            cat_s.execute(text("DELETE FROM movies WHERE id = 1"))


def test_ignored_format_categories_excluded_from_vectors_and_matrix(svc):
    push(svc, UID_1, 1, EventType.FAVORITE_ADDED)  # category_ids="1,2,100" (100=movies)
    push(svc, UID_1, 36, EventType.ACTIVE_VIEW)    # category_ids="5,101" (101=series)
    svc.refresh()
    vec = vector_of(svc, UID_1)
    assert set(vec.keys()) == {1, 2, 5}
    assert 100 not in vec and 101 not in vec and 0 not in vec

    matrix = svc.export_matrix([UID_1])
    assert matrix["columns"] == ["user_id", *(name for name, _ in GENRES.values())]
    assert matrix["rows"] == [[UID_1, 3.0, 3.0, 0.0, 0.0, 1.0, 0.0]]


# ----------------------------------------------------------------------------- 2. Расширенные веса событий и пол 0.0

def test_all_event_weights_and_soft_signal_threshold(svc):
    # Сильные позитивные сигналы -> +10.0 жанрам 1,2 и 5 positive_actions
    push(svc, UID_1, 1, EventType.FAVORITE_ADDED)     # +3.0
    push(svc, UID_1, 1, EventType.COMPLETED)          # +2.0
    push(svc, UID_1, 1, EventType.WATCH_LATER_ADDED)  # +2.0
    push(svc, UID_1, 1, EventType.SHORT_SAVED)        # +2.0
    push(svc, UID_1, 1, EventType.ACTIVE_VIEW)        # +1.0
    # Мягкие сигналы этапа C -> +1.0 к баллам, но НЕ увеличивают positive_actions
    push(svc, UID_1, 1, EventType.TRAILER_VIEW)       # +0.5
    push(svc, UID_1, 1, EventType.DETAIL_VIEW)        # +0.3
    push(svc, UID_1, 1, EventType.BANNER_CLICK)       # +0.2
    svc.refresh()

    vec = vector_of(svc, UID_1)
    assert vec[1] == pytest.approx(11.0)
    assert vec[2] == pytest.approx(11.0)
    with svc._rec_session() as s:
        assert repo.load_positive_actions(s, UID_1) == 5  # только сильные (>= 1.0)

    # Негативные / корректирующие сигналы
    push(svc, UID_1, 1, EventType.FAVORITE_REMOVED)     # -1.5
    push(svc, UID_1, 1, EventType.WATCH_LATER_REMOVED)  # -1.0
    push(svc, UID_1, 1, EventType.EARLY_EXIT)           # -1.0
    svc.refresh()
    assert vector_of(svc, UID_1)[1] == pytest.approx(7.5)


def test_negative_events_never_drop_genre_below_zero(svc):
    push(svc, UID_2, 13, EventType.EARLY_EXIT)
    push(svc, UID_2, 13, EventType.FAVORITE_REMOVED)
    push(svc, UID_2, 13, EventType.ACTIVE_VIEW)
    push(svc, UID_2, 13, EventType.FAVORITE_REMOVED)
    svc.refresh()
    assert vector_of(svc, UID_2) == {3: 0.0, 4: 0.0}


def test_ingest_validation_dedup_and_normalization(svc):
    with pytest.raises(ValueError):
        svc.ingest_event(UID_1, 1, "UNKNOWN_EVENT")
    with pytest.raises(ValueError):
        svc.ingest_event("", 1, "ACTIVE_VIEW")
    with pytest.raises(LookupError):
        svc.ingest_event(UID_1, 99999, "ACTIVE_VIEW")

    assert svc.ingest_event(UID_1, 1, "ACTIVE_VIEW") == "accepted"
    assert svc.ingest_event(UID_1, 1, "ACTIVE_VIEW") == "duplicate"
    assert normalize_event_type("ACTIVE_VIEW", 91, 100, None) is EventType.COMPLETED
    assert normalize_event_type("active_view", None, None, True) is EventType.COMPLETED
    assert normalize_event_type("ACTIVE_VIEW", 50, 100, None) is EventType.ACTIVE_VIEW
    assert normalize_guest_event_type("trailer_view") is EventType.TRAILER_VIEW
    with pytest.raises(ValueError):
        normalize_guest_event_type("FAVORITE_ADDED")


# ----------------------------------------------------------------------------- 3. Синтетические профили и LIKE-экранирование

def test_synthetic_string_prefix_and_like_escape_safety(svc):
    out = svc.seed_synthetic(n_users=18)
    assert out["user_id_range"] == ["synth_000001", "synth_000018"]
    assert len(out["clusters"]) == 3

    # Пользователь "synthX000001" НЕ должен удалиться при clear_synthetic() (проверка ESCAPE '\' для '_')
    tricky_uid = "synthX000001"
    push(svc, UID_1, 1, EventType.ACTIVE_VIEW)
    push(svc, tricky_uid, 1, EventType.ACTIVE_VIEW)
    svc.refresh()

    svc.clear_synthetic()
    remaining_uids = [r[0] for r in svc.export_matrix()["rows"]]
    assert sorted(remaining_uids) == sorted([UID_1, tricky_uid])


def test_assign_clusters_fallback_for_unknown_genre_names():
    clusters = assign_clusters({10: "Альфа", 11: "Бета", 12: "Гамма", 13: "Дельта"}, {})
    assert all(clusters.values())


# ----------------------------------------------------------------------------- 4. Реальный movies.year (OMDb) и ранжирование

def test_recency_and_year_proximity_use_omdb_year_with_fallback(svc):
    snap = svc.get_snapshot(force=True)
    now = datetime(2026, 12, 5, 12, 0, 0)
    cfg = svc.cfg

    # Фильм 1 имеет year=None -> чистый exp(-age_days / 60)
    no_year = snap.items[1]
    assert no_year.year is None
    assert recency_score(no_year, cfg, now) == pytest.approx(math.exp(-no_year.age_days(now) / cfg.recency_tau_days))

    # Два фильма с одинаковым added_at, но разным OMDb year: более свежий год выигрывает
    old_item = snap.items[2]
    new_item = snap.items[12]
    old_item.added_at = now - timedelta(days=10)
    new_item.added_at = now - timedelta(days=10)
    old_item.year = 2010
    new_item.year = 2026
    assert recency_score(new_item, cfg, now) > recency_score(old_item, cfg, now)

    # year_proximity ближе для 2025/2026, чем для 2010/2026
    mid_item = snap.items[3]
    mid_item.year = 2025
    assert year_proximity(new_item, mid_item, cfg) > year_proximity(new_item, old_item, cfg)


def test_linear_ranker_formula_and_vector_helpers(svc):
    snap = svc.get_snapshot(force=True)
    item = snap.items[1]  # year=None
    item.pop_norm = 0.5
    ctx = UserContext(UID_1, SparseVector({1: 2.0, 3: 1.0}), 10, set(), None, [], dict(snap.items), collab={1: 0.4})
    env = PipelineEnv(None, snap, svc.cfg, snap.built_at)
    score, f = LinearRanker().score(item, ctx, env)
    expected_genre = cosine(ctx.vector, item.vec)
    expected_rec = math.exp(-item.age_days(snap.built_at) / 60.0)
    assert f["genre"] == pytest.approx(expected_genre)
    assert f["recency"] == pytest.approx(expected_rec)
    assert score == pytest.approx(0.45 * expected_genre + 0.25 * 0.5 + 0.15 * expected_rec + 0.15 * 0.4)

    a, b = SparseVector({1: 1.0, 2: 1.0}), SparseVector({2: 1.0, 3: 1.0})
    assert cosine(a, b) == pytest.approx(0.5)
    assert cosine(a, SparseVector()) == 0.0
    assert minmax_normalize({1: 2.0, 2: 4.0, 3: 6.0}) == {1: 0.0, 2: 0.5, 3: 1.0}
    assert minmax_normalize({1: 3.0, 2: 3.0}) == {1: 0.0, 2: 0.0}


# ----------------------------------------------------------------------------- 5. Единый гостевой профиль, hero-banners, for-you, watched_penalty

def test_unified_guest_profile_and_no_uid_leak(svc):
    g1 = svc.recommend_hero_banners(None, limit=10)
    g2 = svc.recommend_hero_banners("", limit=10)
    g3 = svc.recommend_hero_banners("guest", limit=10)
    assert g1["profile_type"] == "guest"
    assert g1["cached"] is False
    assert g2["cached"] is True and g3["cached"] is True  # один общий кэш для всех гостей
    assert g1["ids"] == g2["ids"] == g3["ids"]
    assert "user_id" not in g1
    # Строго фильмы с is_hero_banner = True
    assert set(g1["ids"]) == {1, 2, 13, 14, 25, 26, 36}
    assert g1["pnrs"] == [f"P{mid:05d}" for mid in g1["ids"]]

    fy_guest = svc.recommend_for_you(None, limit=10)
    assert fy_guest["profile_type"] == "guest"
    assert fy_guest["section_key"] == "new_popular"
    assert fy_guest["section_title"] == "Новое и популярное"
    assert set(fy_guest["ids"]) <= {1, 2, 12, 13, 14, 24, 25, 36}  # только new/popular/new_popular
    assert "user_id" not in fy_guest


def test_personal_hero_banners_for_you_and_watched_penalty(svc):
    svc.seed_synthetic(n_users=30)
    # Пользователь любит sci-fi/action (1..12); фильм 1 досмотрел (is_hero_banner=True)
    push(svc, UID_1, 1, EventType.COMPLETED)
    for mid in (3, 4, 5, 6, 7, 8, 9, 10, 11):
        push(svc, UID_1, mid, EventType.FAVORITE_ADDED)
    svc.refresh()

    hb = svc.recommend_hero_banners(UID_1, limit=10, force=True)
    assert hb["profile_type"] == "user"
    assert hb["strategy"] == "personal"
    assert "user_id" not in hb
    # Все 7 hero-баннеров на месте (не выкинуты!), досмотренный id=1 опустился ниже непросмотренного sci-fi id=2
    assert len(hb["ids"]) == 7
    assert 1 in hb["ids"]
    assert hb["ids"].index(2) < hb["ids"].index(1)
    entry_1 = next(it for it in hb["items"] if it["id"] == 1)
    assert entry_1["reason"] == "watched_fallback"

    fy = svc.recommend_for_you(UID_1, limit=10, force=True)
    assert fy["section_key"] == "for_you"
    assert fy["section_title"] == "Для вас"
    assert fy["strategy"] == "personal"
    assert "user_id" not in fy
    # Верх «Для вас» — sci-fi/action (id 1..12)
    assert sum(1 for mid in fy["ids"][:5] if 1 <= mid <= 12) >= 4

    # rank_candidates сохраняет неизвестные ID в конце
    ordered = svc.rank_candidates(UID_1, [25, 2, 1, 99999], mode="hero")
    assert set(ordered) == {25, 2, 1, 99999}
    assert ordered[-1] == 99999
    assert ordered.index(2) < ordered.index(1)


def test_strategy_selector_and_graceful_degradation(svc, monkeypatch):
    sel = StrategySelector(RecommendationConfig())
    assert isinstance(sel.select(None, 100), ColdStartStrategy)
    assert isinstance(sel.select("guest", 100), ColdStartStrategy)
    assert isinstance(sel.select(UID_1, 0), ColdStartStrategy)
    assert isinstance(sel.select(UID_1, 4), ColdStartStrategy)
    assert isinstance(sel.select(UID_1, 5), HybridStrategy)
    assert isinstance(sel.select(UID_1, 9), HybridStrategy)
    assert isinstance(sel.select(UID_1, 10), PersonalStrategy)

    def boom(*_a, **_kw):
        raise RuntimeError("snapshot broken")

    monkeypatch.setattr(svc, "get_snapshot", boom)
    fb_hb = svc.recommend_hero_banners(UID_1, limit=5, force=True)
    assert fb_hb["degraded"] is True and fb_hb["strategy"] == "fallback_trending"
    assert len(fb_hb["ids"]) == 5 and set(fb_hb["ids"]) <= {1, 2, 13, 14, 25, 26, 36}

    fb_fy = svc.recommend_for_you(None, limit=5, force=True)
    assert fb_fy["degraded"] is True and len(fb_fy["ids"]) == 5


# ----------------------------------------------------------------------------- 6. Этап A: read-only синхронизация из users.db

def test_stage_a_users_db_sync_idempotent_and_series_aware(dual_dbs):
    users_file = dual_dbs["users_file"]
    now = datetime(2026, 12, 5, 12, 0, 0)
    stale_ts = (now - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
    fresh_ts = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")

    conn = sqlite3.connect(str(users_file))
    try:
        conn.executescript(USERS_TEST_SCHEMA)
        conn.execute("INSERT INTO Users (UID, Login, Password, Role) VALUES (?, 'alice', 'h', 'User')", (UID_1,))
        conn.execute("INSERT INTO Users (UID, Login, Password, Role) VALUES (?, 'bob', 'h', 'User')", (UID_2,))
        # Избранное и Смотреть позже (+ одна несуществующая запись movie_id=9999)
        conn.execute("INSERT INTO Favorites_Link VALUES (?, 1, ?)", (UID_1, fresh_ts))
        conn.execute("INSERT INTO Favorites_Link VALUES (?, 9999, ?)", (UID_1, fresh_ts))
        conn.execute("INSERT INTO Watch_Later VALUES (?, 2, ?)", (UID_1, fresh_ts))
        # История фильмов: 3 -> досмотрен, 4 -> активный (300с), 13 -> короткий зависший (30с, 48ч назад)
        conn.execute("INSERT INTO History VALUES (?, 3, 5800, ?, 1, NULL, NULL)", (UID_1, fresh_ts))
        conn.execute("INSERT INTO History VALUES (?, 4, 300, ?, 0, NULL, NULL)", (UID_1, fresh_ts))
        conn.execute("INSERT INTO History VALUES (?, 13, 30, ?, 0, NULL, NULL)", (UID_1, stale_ts))
        # Сериал id=36 (всего 3 серии):
        #   UID_1 досмотрел 1 серию -> ACTIVE_VIEW, сериал НЕ completed
        #   UID_2 досмотрел все 3 серии -> ACTIVE_VIEW x3 + COMPLETED
        conn.execute("INSERT INTO Episode_History VALUES (?, 36, 1, 1, 2700, ?, 1)", (UID_1, fresh_ts))
        for ep in (1, 2, 3):
            conn.execute("INSERT INTO Episode_History VALUES (?, 36, 1, ?, 2700, ?, 1)", (UID_2, ep, fresh_ts))
        conn.commit()
    finally:
        conn.close()

    cfg = RecommendationConfig(infer_early_exit=True)
    service = RecommendationService(
        dual_dbs["rec_factory"],
        cfg=cfg,
        clock=lambda: now,
        catalog_session_factory=dual_dbs["cat_factory"],
        users_db_path=users_file,
    )
    service.ensure_schema()

    first = service.sync_users_db()
    assert first["source_available"] is True
    assert first["favorites_added"] == 1
    assert first["watch_later_added"] == 1
    assert first["completed_added"] == 2      # фильм 3 (UID_1) + сериал 36 (UID_2)
    assert first["active_views_added"] == 5   # фильм 4 + ep1 (UID_1) + ep1..3 (UID_2)
    assert first["early_exits_added"] == 1    # фильм 13 (UID_1)
    assert first["skipped_missing_movie"] == 1
    assert first["total_inserted"] == 10

    service.refresh(force=True, sync_users=False)

    # Проверяем, что сериал 36 не считается досмотренным у UID_1, но считается у UID_2
    with service._rec_session() as s:
        assert 3 in repo.load_watched_ids(s, UID_1)
        assert 36 not in repo.load_watched_ids(s, UID_1)
        assert 36 in repo.load_watched_ids(s, UID_2)

        # Даже после purge_old_events (сдвиг на +200 дней) записи с source_key сохраняются
        purged = repo.purge_old_events(s, now + timedelta(days=200))
        assert purged == 0

    # Повторная синхронизация полностью идемпотентна
    second = service.sync_users_db()
    assert second["total_inserted"] == 0
    assert second["skipped_existing"] == 10


# ----------------------------------------------------------------------------- 7. Этап B: серверные хуки

def test_stage_b_hooks_sync_async_guards_and_failsafe(svc, monkeypatch):
    assert hooks.record_favorite_added(UID_1, 1, service=svc) == "accepted"
    assert hooks.record_favorite_added(UID_1, 1, service=svc) == "duplicate"
    assert hooks.record_favorite_removed(UID_1, 1, service=svc) == "accepted"
    assert hooks.record_watch_later_added(UID_1, 2, service=svc) == "accepted"
    assert hooks.record_watch_later_removed(UID_1, 2, service=svc) == "accepted"

    # Прогресс: короткий -> skipped; >= 120с -> ACTIVE_VIEW; >= 90% -> COMPLETED
    assert hooks.record_progress_saved(UID_1, 3, 20, duration_seconds=6000, service=svc) == "skipped"
    assert hooks.record_progress_saved(UID_1, 3, 180, duration_seconds=6000, service=svc) == "accepted"
    assert hooks.record_progress_saved(UID_1, 4, 5500, duration_seconds=6000, service=svc) == "accepted"

    # Сериал: 1 досмотренная серия не должна пометить весь сериал completed=1
    assert hooks.record_progress_saved(
        UID_1, 36, 2700, finished=True, is_series_episode=True, all_episodes_finished=False, service=svc
    ) == "accepted"

    # EARLY_EXIT guards
    assert hooks.record_early_exit(UID_1, 13, 5, duration_seconds=6000, service=svc) == "skipped"      # < 10с
    assert hooks.record_early_exit(UID_1, 13, 300, duration_seconds=6000, service=svc) == "skipped"    # > 120с
    assert hooks.record_early_exit(UID_1, 13, 30, duration_seconds=100, service=svc) == "skipped"      # >= 10%
    assert hooks.record_early_exit(UID_1, 13, 30, duration_seconds=6000, session_start_pos=60, service=svc) == "skipped"
    assert hooks.record_early_exit(UID_1, 13, 30, duration_seconds=6000, was_finished=True, service=svc) == "skipped"
    assert hooks.record_early_exit(UID_1, 13, 45, duration_seconds=6000, service=svc) == "accepted"

    # Гость и синтетик игнорируются
    assert hooks.record_favorite_added(None, 1, service=svc) == "skipped"
    assert hooks.record_favorite_added("synth_000001", 1, service=svc) == "skipped"

    # Async-обёртка
    assert asyncio.run(hooks.emit_favorite_added(UID_2, 5, service=svc)) == "accepted"

    # Этап C: мягкий сигнал гостя уходит в rec_guest_hits
    assert hooks.record_soft_signal(None, 14, EventType.TRAILER_VIEW, service=svc) == "accepted"

    svc.refresh(sync_users=False)
    with svc._rec_session() as s:
        watched = repo.load_watched_ids(s, UID_1)
        assert 4 in watched and 36 not in watched

    # Отключение через REC_HOOKS_ENABLED=0
    monkeypatch.setenv("REC_HOOKS_ENABLED", "0")
    assert hooks.record_favorite_added(UID_1, 6, service=svc) == "disabled"
    monkeypatch.delenv("REC_HOOKS_ENABLED")

    # Fail-safe: внутренняя ошибка никогда не пробрасывается
    monkeypatch.setattr(svc, "ingest_event", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("db locked")))
    assert hooks.record_favorite_added(UID_1, 7, service=svc) == "dropped"


# ----------------------------------------------------------------------------- 8. Этап C: анонимные гостевые хиты

def test_stage_c_guest_hits_boost_popularity_and_purge(dual_dbs):
    now = datetime(2026, 12, 5, 12, 0, 0)
    service = RecommendationService(
        dual_dbs["rec_factory"],
        RecommendationConfig(),
        clock=lambda: now,
        catalog_session_factory=dual_dbs["cat_factory"],
    )
    service.ensure_schema()

    for _ in range(25):
        assert service.ingest_guest_hit(26, "TRAILER_VIEW") == "accepted"  # 25 * 0.5 = 12.5
    service.refresh(force=True)

    # Фильм 26 (is_hero_banner=True) стал самым популярным и поднялся в топ гостевого Hero Banner
    snap = service.get_snapshot()
    assert snap.items[26].pop_norm == pytest.approx(1.0)
    hb = service.recommend_hero_banners(None, limit=3, force=True)
    assert hb["ids"][0] == 26

    # В rec_guest_hits ровно 1 агрегированная строка, без колонок PII
    with service._rec_session() as s:
        cols = {r["name"] for r in s.execute(text("PRAGMA table_info(rec_guest_hits)")).mappings().all()}
        assert cols == {"content_id", "hit_date", "event_type", "hits", "updated_at"}
        purged = repo.purge_old_guest_hits(s, (now + timedelta(days=1)).strftime("%Y-%m-%d"))
        assert purged == 1


# ----------------------------------------------------------------------------- 9. Конфиг и планировщик

def test_config_env_overrides_and_event_weights(monkeypatch):
    monkeypatch.setenv("REC_W_GENRE", "0.55")
    monkeypatch.setenv("REC_PERSONAL_TTL", "900")
    monkeypatch.setenv("REC_SYNTHETIC_IN_POPULARITY", "false")
    monkeypatch.setenv("REC_IGNORED_GENRE_SLUGS", "movies, series, promo")
    monkeypatch.setenv("REC_SYNTHETIC_ID_PREFIX", "bot_")
    monkeypatch.setenv("REC_WEIGHT_FAVORITE_ADDED", "4.5")
    cfg = load_config()
    assert cfg.w_genre == 0.55
    assert cfg.personal_ttl == 900
    assert cfg.synthetic_in_popularity is False
    assert cfg.ignored_genre_slugs == ("movies", "series", "promo")
    assert cfg.synthetic_id_prefix == "bot_"
    assert cfg.is_synthetic("bot_000001") and not cfg.is_synthetic("synth_000001")
    assert cfg.event_weights["FAVORITE_ADDED"] == 4.5


def test_scheduler_ticks_and_survives_failing_tick(svc, monkeypatch):
    calls = []

    def flaky_refresh(force=False):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("tick failure")
        return {"skipped": False}

    monkeypatch.setattr(svc, "refresh", flaky_refresh)

    async def scenario():
        sched = RecommendationScheduler(svc, interval=0.04, initial_delay=0)
        sched.start()
        await asyncio.sleep(0.25)
        await sched.stop()
        return sched._task

    assert asyncio.run(scenario()) is None
    assert len(calls) >= 2


# ----------------------------------------------------------------------------- 10. HTTP API и безопасность (реальный auth/)

@pytest.fixture()
def secure_env(dual_dbs, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from auth.config import get_settings, reset_settings_cache
    from auth.cookies import ACCESS_COOKIE_NAME
    from auth.db import init_auth_db
    from auth.security import create_access_token
    from recommendations.router import set_user_resolver

    users_file = dual_dbs["users_file"]
    monkeypatch.setenv("JWT_SECRET_KEY", TEST_JWT_SECRET)
    monkeypatch.setenv("USERS_DB_PATH", str(users_file))
    monkeypatch.setenv("MOVIES_DB_PATH", str(dual_dbs["cat_file"]))
    monkeypatch.setenv("ALLOWED_ORIGINS", '["http://localhost:8080","http://127.0.0.1:8080"]')
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    monkeypatch.delenv("REC_ADMIN_TOKEN", raising=False)
    reset_settings_cache()
    set_user_resolver(None)

    settings = get_settings()
    init_auth_db(settings)

    user_uid = str(uuid.uuid4())
    admin_uid = str(uuid.uuid4())
    conn = sqlite3.connect(str(users_file))
    try:
        conn.execute("INSERT INTO Users (UID, Login, Password, Role) VALUES (?, 'regular_user', 'hash', 'User')", (user_uid,))
        conn.execute("INSERT INTO Users (UID, Login, Password, Role) VALUES (?, 'admin_user', 'hash', 'Admin')", (admin_uid,))
        conn.commit()
    finally:
        conn.close()

    user_token = create_access_token(user_uid, "User", settings)
    admin_token = create_access_token(admin_uid, "Admin", settings)

    app = FastAPI()
    service = setup_recommendations(
        app,
        start_scheduler=False,
        expose_admin_routes=True,
        expose_legacy_routes=False,
        session_factory=dual_dbs["rec_factory"],
        catalog_session_factory=dual_dbs["cat_factory"],
        users_db_path=users_file,
        cfg=RecommendationConfig(),
    )
    service.ensure_schema()

    with TestClient(app) as client:
        yield {
            "client": client,
            "service": service,
            "user_uid": user_uid,
            "admin_uid": admin_uid,
            "user_cookie": {ACCESS_COOKIE_NAME: user_token},
            "admin_cookie": {ACCESS_COOKIE_NAME: admin_token},
            "user_bearer": {"Authorization": f"Bearer {user_token}"},
            "admin_bearer": {"Authorization": f"Bearer {admin_token}"},
        }

    from recommendations.service import configure_service

    configure_service(None)
    reset_settings_cache()


def test_http_security_jwt_csrf_no_x_user_id_and_admin_roles(secure_env, monkeypatch):
    client = secure_env["client"]
    user_uid = secure_env["user_uid"]
    user_bearer = secure_env["user_bearer"]
    admin_bearer = secure_env["admin_bearer"]
    good_origin = {"Origin": "http://localhost:8080"}
    evil_origin = {"Origin": "https://evil.example"}

    # 1. Поддельный X-User-Id игнорируется: клиент остаётся гостем и получает 401 на /events
    r_spoof = client.post("/api/recommendations/hero-banners", headers={"X-User-Id": user_uid})
    assert r_spoof.status_code == 200
    body = r_spoof.json()
    assert body["profile_type"] == "guest"
    assert "user_id" not in body
    assert "public, max-age=" in r_spoof.headers["cache-control"]
    assert client.post(
        "/api/recommendations/events",
        json={"event": "FAVORITE_ADDED", "item_id": 1},
        headers={"X-User-Id": user_uid},
    ).status_code == 401

    # 2. CSRF-защита Origin отклоняет чужой origin с 403
    for path, payload in (
        ("/api/recommendations/hero-banners", {}),
        ("/api/recommendations/for-you", {}),
        ("/api/recommendations/events", {"event": "FAVORITE_ADDED", "item_id": 1}),
        ("/api/recommendations/guest-hits", {"event": "BANNER_CLICK", "item_id": 1}),
    ):
        resp = client.post(path, json=payload, headers={**user_bearer, **evil_origin})
        assert resp.status_code == 403, f"Expected 403 CSRF on {path}, got {resp.status_code}"

    # 3. Авторизованный пользователь по реальному httpOnly cookie (и Bearer)
    r_hb = client.post(
        "/api/recommendations/hero-banners",
        json={"limit": 5},
        headers=good_origin,
        cookies=secure_env["user_cookie"],
    )
    assert r_hb.status_code == 200
    hb_data = r_hb.json()
    assert hb_data["profile_type"] == "user"
    assert "user_id" not in hb_data
    assert user_uid not in r_hb.text  # гарантия отсутствия утечки UUID в ответе
    assert len(hb_data["ids"]) == len(hb_data["pnrs"]) == 5
    assert r_hb.headers["cache-control"] == "private, no-store"

    r_fy = client.post(
        "/api/v1/recommendations/for-you",
        json={"limit": 6},
        headers={**user_bearer, **good_origin},
    )
    assert r_fy.status_code == 200
    fy_data = r_fy.json()
    assert fy_data["section_key"] == "for_you"
    assert fy_data["section_title"] == "Для вас"
    assert len(fy_data["ids"]) == 6

    # 4. Приём событий авторизованного (по item_id и по pnr) + фильтр ложного EARLY_EXIT + extra="forbid"
    assert client.post(
        "/api/recommendations/events",
        json={"event": "FAVORITE_ADDED", "pnr": "P00001"},
        headers={**user_bearer, **good_origin},
    ).status_code == 202
    assert client.post(
        "/api/recommendations/events",
        json={"event": "EARLY_EXIT", "item_id": 2, "progress_seconds": 30, "duration_seconds": 6000, "session_start_pos": 100},
        headers={**user_bearer, **good_origin},
    ).json()["status"] == "skipped"
    assert client.post(
        "/api/recommendations/events",
        json={"event": "FAVORITE_ADDED", "item_id": 1, "unexpected": 1},
        headers={**user_bearer, **good_origin},
    ).status_code == 422

    # 5. Этап C: анонимные гостевые хиты
    assert client.post(
        "/api/recommendations/guest-hits",
        json={"event": "DETAIL_VIEW", "pnr": "P00013"},
        headers=good_origin,
    ).status_code == 202
    assert client.post(
        "/api/recommendations/guest-hits",
        json={"event": "FAVORITE_ADDED", "item_id": 13},
        headers=good_origin,
    ).status_code == 422

    # 6. Legacy-роуты скрыты по умолчанию
    assert client.get("/api/recommendations/personal").status_code == 404
    assert client.get("/api/recommendations/trending").status_code == 404

    # 7. Админка: нет обхода по localhost/testclient! Гостю 401, обычному User 403, Admin 200
    assert client.get("/api/recommendations/admin/matrix").status_code == 401
    assert client.get("/api/recommendations/admin/matrix", headers=user_bearer).status_code == 403
    assert client.post("/api/recommendations/admin/refresh", headers=user_bearer).status_code == 403

    assert client.post("/api/recommendations/admin/synthetic/seed", params={"users": 9}, headers=admin_bearer).status_code == 200
    assert client.post("/api/recommendations/admin/sync-users", headers=admin_bearer).status_code == 200
    r_mat = client.get("/api/recommendations/admin/matrix", headers=admin_bearer)
    assert r_mat.status_code == 200 and len(r_mat.json()["rows"]) == 10  # 9 synth + 1 user
    assert client.get(f"/api/recommendations/admin/profile/{user_uid}", headers=admin_bearer).status_code == 200
    assert client.delete("/api/recommendations/admin/synthetic", headers=admin_bearer).status_code == 200

    # 8. REC_ADMIN_TOKEN: неверный токен -> 403, верный -> 200
    monkeypatch.setenv("REC_ADMIN_TOKEN", "secret-admin-cli-token")
    assert client.get("/api/recommendations/admin/matrix", headers={"X-Admin-Token": "wrong"}).status_code == 403
    assert client.get("/api/recommendations/admin/matrix", headers={"X-Admin-Token": "secret-admin-cli-token"}).status_code == 200


def test_http_legacy_routes_when_explicitly_enabled(dual_dbs):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from recommendations.router import set_user_resolver
    from recommendations.service import configure_service

    set_user_resolver(lambda _req: None)
    app = FastAPI()
    setup_recommendations(
        app,
        start_scheduler=False,
        expose_admin_routes=False,
        expose_legacy_routes=True,
        session_factory=dual_dbs["rec_factory"],
        catalog_session_factory=dual_dbs["cat_factory"],
    )
    try:
        with TestClient(app) as client:
            assert client.get("/api/recommendations/trending").status_code == 200
            r_p = client.get("/api/recommendations/personal")
            assert r_p.status_code == 200 and r_p.json()["profile_type"] == "guest" and "user_id" not in r_p.json()
            assert client.get("/api/recommendations/similar/1").status_code == 200
            assert client.get("/api/recommendations/next", params={"after": 1, "progress": 95}).status_code == 200
    finally:
        set_user_resolver(None)
        configure_service(None)


def test_works_with_real_sqlalchemy_project_models(tmp_path: Path):
    from backend.models import Base, Category, Movie

    cat_file = tmp_path / "models_cat.db"
    rec_file = tmp_path / "models_rec.db"
    cat_init_eng = create_engine(f"sqlite:///{cat_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(cat_init_eng)
    init_sess = sessionmaker(bind=cat_init_eng, autoflush=False)
    with init_sess() as s:
        s.add_all([
            Category(id=1, name="Фильмы", slug="movies"),
            Category(id=2, name="Фантастика", slug="sci-fi"),
            Category(id=3, name="Драмы", slug="drama"),
        ])
        s.add(Movie(
            pnr="BBBBBB", title="A", description="d", duration="1 ч", quality="FHD",
            poster_url="/p", banner="/b", mobile_poster="/m", movie_page_url="/a",
            category_ids="1,2", rating=8.0, year=2024, is_hero_banner=True, category_tag="new_popular",
        ))
        s.add(Movie(
            pnr="CCCCCC", title="B", description="d", duration="1 ч", quality="FHD",
            poster_url="/p", banner="/b", mobile_poster="/m", movie_page_url="/b",
            category_ids="1,2,3", category_tag="new", year=2025,
        ))
        s.commit()
    cat_init_eng.dispose()

    rec_eng, rec_f = create_sqlite_session_factory(rec_file, readonly=False)
    cat_eng, cat_f = create_sqlite_session_factory(cat_file, readonly=True)
    try:
        service = RecommendationService(rec_f, catalog_session_factory=cat_f)
        assert service.ingest_event(UID_1, 1, "FAVORITE_ADDED") == "accepted"
        service.refresh(force=True)
        mat = service.export_matrix()
        assert mat["columns"] == ["user_id", "Фантастика", "Драмы"]  # «Фильмы» исключены
        assert mat["rows"] == [[UID_1, 3.0, 0.0]]
        assert service.recommend_hero_banners(UID_1)["pnrs"] == ["BBBBBB"]
    finally:
        rec_eng.dispose()
        cat_eng.dispose()


# ----------------------------------------------------------------------------- 11. Dry-run на копиях реальных БД проекта

def test_dry_run_on_copied_project_databases(tmp_path: Path):
    src_cinema = PROJECT_ROOT / "data" / "cinema.db"
    src_users = PROJECT_ROOT / "data" / "users.db"
    if not src_cinema.is_file() or not src_users.is_file():
        pytest.skip("Реальные БД data/cinema.db или data/users.db отсутствуют")

    cat_copy = tmp_path / "cinema_copy.db"
    users_copy = tmp_path / "users_copy.db"
    rec_copy = tmp_path / "recommendations_copy.db"
    shutil.copy2(src_cinema, cat_copy)
    shutil.copy2(src_users, users_copy)

    rec_eng, rec_f = create_sqlite_session_factory(rec_copy, readonly=False)
    cat_eng, cat_f = create_sqlite_session_factory(cat_copy, readonly=True)
    try:
        service = RecommendationService(
            rec_f,
            RecommendationConfig(),
            catalog_session_factory=cat_f,
            users_db_path=users_copy,
        )
        summary = service.refresh(force=True)
        assert summary["items_in_catalog"] >= 1
        assert summary["users_db_synced"] >= 1
        assert summary["events_processed"] == summary["users_db_synced"]

        # Повторный refresh не дублирует события из users.db
        second = service.refresh(force=False)
        assert second["users_db_synced"] == 0

        hb = service.recommend_hero_banners(None, limit=10)
        fy = service.recommend_for_you(None, limit=10)
        assert hb["degraded"] is False and hb["ids"]
        assert fy["degraded"] is False and fy["ids"]
    finally:
        rec_eng.dispose()
        cat_eng.dispose()


# ----------------------------------------------------------------------------- 12. Node.js тест front-end/JS/rec-tracker.js

_JSC_BIN = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


def test_frontend_rec_tracker_js_behavior(tmp_path: Path):
    """Проверяет реальный `front-end/JS/rec-tracker.js` через JavaScriptCore (как в test_user_data.py) или Node.js."""
    node_bin = shutil.which("node")
    use_jsc = _JSC_BIN.is_file()
    if not use_jsc and not node_bin:
        pytest.skip("Ни JavaScriptCore (jsc), ни Node.js не найдены")

    tracker_path = PROJECT_ROOT / "front-end" / "JS" / "rec-tracker.js"
    assert tracker_path.is_file()
    tracker_source = tracker_path.read_text(encoding="utf-8")

    harness = """
    function assert(cond, msg) {
        if (!cond) throw new Error('ASSERT_FAILED: ' + (msg || ''));
    }
    function assertEq(actual, expected, msg) {
        const a = JSON.stringify(actual);
        const e = JSON.stringify(expected);
        if (a !== e) throw new Error('ASSERT_EQ_FAILED: ' + (msg || '') + ' got=' + a + ' expected=' + e);
    }

    const calls = [];
    const timers = [];
    let nextTimerId = 1;
    let authed = false;
    let consented = false;
    const store = new Map();

    globalThis.setTimeout = function (fn, ms) {
        const id = nextTimerId++;
        timers.push({ id, fn, ms, cleared: false });
        return id;
    };
    globalThis.clearTimeout = function (id) {
        for (let i = 0; i < timers.length; i += 1) {
            if (timers[i].id === id) timers[i].cleared = true;
        }
    };

    class FakeEmitter {
        constructor() { this.map = {}; }
        addEventListener(ev, fn) { (this.map[ev] = this.map[ev] || []).push(fn); }
        removeEventListener(ev, fn) { this.map[ev] = (this.map[ev] || []).filter(f => f !== fn); }
        emit(ev, payload) { (this.map[ev] || []).slice().forEach(fn => fn(payload || {})); }
    }

    const winEmitter = new FakeEmitter();
    globalThis.addEventListener = winEmitter.addEventListener.bind(winEmitter);
    globalThis.removeEventListener = winEmitter.removeEventListener.bind(winEmitter);
    globalThis.emitWindow = winEmitter.emit.bind(winEmitter);

    globalThis.document = Object.assign(new FakeEmitter(), {
        visibilityState: 'visible',
        cookie: '',
        currentScript: null,
        querySelector: () => null,
    });
    globalThis.location = {
        protocol: 'http:',
        hostname: 'localhost',
        port: '8080',
        origin: 'http://localhost:8080',
        href: 'http://localhost:8080/HTML/index.html',
        pathname: '/HTML/index.html',
        search: '',
    };
    globalThis.sessionStorage = {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => store.set(k, String(v)),
        removeItem: (k) => store.delete(k),
    };
    globalThis.BochflixCookieBanner = { hasConsent: () => consented };
    globalThis.BochflixAuth = {
        isAuthenticated: () => authed,
        apiFetch: async (path, opts) => {
            calls.push({ via: 'apiFetch', url: path, opts });
            return { ok: true, status: 202 };
        },
    };
    globalThis.fetch = async (url, opts) => {
        calls.push({ via: 'fetch', url, opts });
        return { ok: true, status: 202 };
    };
    globalThis.window = globalThis;
    """ + "\n" + tracker_source + """
    const T = globalThis.BochflixRecTracker;
    assert(T, 'BochflixRecTracker must be exported');

    let finished = false;
    let failure = null;

    (async () => {
        // 1. Без cookie-согласия события блокируются
        let r = await T.trackEvent('DETAIL_VIEW', 9);
        assertEq(r.sent, false, 'no consent sent');
        assertEq(r.reason, 'no_consent', 'no consent reason');
        assertEq(calls.length, 0, 'no calls without consent');

        // 2. Гость с согласием: мягкий сигнал -> /guest-hits с credentials: omit (без PII)
        consented = true;
        r = await T.trackEvent('DETAIL_VIEW', 9);
        assertEq(r.sent, true, 'guest detail sent');
        assertEq(r.mode, 'guest', 'guest mode');
        assertEq(calls.length, 1, '1 guest call');
        assert(calls[0].url.endsWith('/api/recommendations/guest-hits'), 'guest-hits endpoint');
        assertEq(calls[0].opts.credentials, 'omit', 'guest credentials omit');
        assertEq(JSON.parse(calls[0].opts.body), { event: 'DETAIL_VIEW', item_id: 9 }, 'guest body');

        // Дедупликация в рамках сессии
        r = await T.trackEvent('DETAIL_VIEW', 9);
        assertEq(r.sent, false, 'dedup sent');
        assertEq(r.reason, 'duplicate', 'dedup reason');

        // Гость НЕ может слать FAVORITE_ADDED / EARLY_EXIT
        r = await T.trackEvent('FAVORITE_ADDED', 9);
        assertEq(r.sent, false, 'guest favorite blocked');
        assertEq(r.reason, 'auth_required', 'guest favorite auth_required');

        // 3. Авторизованный: BANNER_CLICK -> keepalive fetch с credentials: include
        authed = true;
        r = await T.trackBannerClick({ pnr: 'WJHL0B' });
        assertEq(r.sent, true, 'banner click sent');
        assert(calls[1].url.endsWith('/api/recommendations/events'), 'events endpoint');
        assertEq(calls[1].opts.credentials, 'include', 'auth credentials include');
        assertEq(calls[1].opts.keepalive, true, 'banner keepalive');
        assertEq(JSON.parse(calls[1].opts.body), { event: 'BANNER_CLICK', pnr: 'WJHL0B' }, 'banner body');

        // 4. Этап B: EARLY_EXIT игнорирует перемотку и срабатывает при 10..120с (< 10%)
        const video = Object.assign(new FakeEmitter(), { currentTime: 0, duration: 3600, paused: false });
        T.attachPlayer(video, { movieId: 12, durationSec: 3600, initialPosition: 0, initialFinished: false });
        for (const t of [0, 3, 6, 9, 12, 15, 18]) {
            video.currentTime = t;
            video.emit('timeupdate');
        }
        // Перемотка вперёд на 500с не должна засчитываться в watchedSec
        video.currentTime = 500;
        video.emit('timeupdate');
        assertEq(T._internal.getPlayerState().watchedSec, 18, 'seek ignored');

        const exitRes = await T.flushEarlyExit();
        assertEq(exitRes.sent, true, 'early exit sent');
        const exitBody = JSON.parse(calls[2].opts.body);
        assertEq(exitBody.event, 'EARLY_EXIT', 'early exit event');
        assertEq(exitBody.item_id, 12, 'early exit item');
        assertEq(exitBody.progress_seconds, 18, 'early exit watched');
        assertEq(exitBody.session_start_pos, 0, 'early exit start');

        // Повторный flush не дублирует
        const exitRes2 = await T.flushEarlyExit();
        assertEq(exitRes2.sent, false, 'double flush blocked');

        // Продолжение просмотра с 60с не считается EARLY_EXIT
        const video2 = Object.assign(new FakeEmitter(), { currentTime: 60, duration: 3600, paused: false });
        T.attachPlayer(video2, { movieId: 13, durationSec: 3600, initialPosition: 60, initialFinished: false });
        for (const t of [60, 64, 68, 72, 76]) {
            video2.currentTime = t;
            video2.emit('timeupdate');
        }
        const resumedRes = await T.flushEarlyExit();
        assertEq(resumedRes.sent, false, 'resumed blocked');
        assertEq(resumedRes.reason, 'resumed_session', 'resumed reason');

        // 5. Этап C: attachTrailer срабатывает после >= 10с воспроизведения
        const tr = Object.assign(new FakeEmitter(), { currentTime: 0, duration: 120, paused: false });
        T.attachTrailer(tr, 15, { minSec: 10 });
        for (const t of [0, 4, 8, 12]) {
            tr.currentTime = t;
            tr.emit('timeupdate');
        }
        assertEq(calls.length, 4, 'trailer call fired');
        assertEq(JSON.parse(calls[3].opts.body), { event: 'TRAILER_VIEW', item_id: 15, progress_seconds: 12 }, 'trailer body');

        // 6. Этап C: trackDetailView (таймер видимости 5с)
        const beforeTimers = timers.length;
        T.trackDetailView(14, { delayMs: 5000 });
        assert(timers.length === beforeTimers + 1, 'detail timer registered');
        assertEq(timers[timers.length - 1].ms, 5000, 'detail delay 5000');
        timers[timers.length - 1].fn();
        await Promise.resolve();
        assertEq(calls.length, 5, 'detail view fired after timer');
        assertEq(JSON.parse(calls[4].opts.body), { event: 'DETAIL_VIEW', item_id: 14 }, 'detail body');

        finished = true;
    })().catch((err) => {
        failure = err;
    });

    if (typeof drainMicrotasks === 'function') {
        drainMicrotasks();
        if (failure) throw failure;
        if (!finished) throw new Error('Async test did not finish');
        print('JS_TRACKER_OK');
    } else {
        process.on('beforeExit', () => {
            if (failure) { console.error(failure); process.exit(1); }
            if (!finished) { console.error('Async test did not finish'); process.exit(1); }
            console.log('JS_TRACKER_OK');
        });
    }
    """

    script_file = tmp_path / "test_rec_tracker.js"
    script_file.write_text(harness, encoding="utf-8")
    cmd = [str(_JSC_BIN), str(script_file)] if use_jsc else [str(node_bin), str(script_file)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "JS_TRACKER_OK" in proc.stdout


# ----------------------------------------------------------------------------- 13. Сквозная интеграция с реальным backend.main:app

def test_main_app_end_to_end_user_data_hooks_and_post_recommendations(dual_dbs, monkeypatch):
    """Проверяет реальный `backend.main:app`: user_data -> хуки этапа B -> refresh -> POST hero-banners / for-you."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from auth.config import get_settings, reset_settings_cache
    from auth.db import init_auth_db
    from auth.security import create_access_token
    from backend.main import app as main_app
    from recommendations.router import set_user_resolver
    from recommendations.service import configure_service, get_service
    from user_data.db import init_user_data_db

    users_file = dual_dbs["users_file"]
    cat_file = dual_dbs["cat_file"]
    rec_file = dual_dbs["rec_file"]

    monkeypatch.setenv("JWT_SECRET_KEY", TEST_JWT_SECRET)
    monkeypatch.setenv("USERS_DB_PATH", str(users_file))
    monkeypatch.setenv("MOVIES_DB_PATH", str(cat_file))
    monkeypatch.setenv("REC_DB_PATH", str(rec_file))
    monkeypatch.setenv("REC_CATALOG_DB_PATH", str(cat_file))
    monkeypatch.setenv("REC_USERS_DB_PATH", str(users_file))
    monkeypatch.setenv("REC_SCHEDULER_ENABLED", "0")
    monkeypatch.setenv("ALLOWED_ORIGINS", '["http://localhost:8080","http://127.0.0.1:8080"]')
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    reset_settings_cache()
    set_user_resolver(None)
    configure_service(None)

    settings = get_settings()
    init_auth_db(settings)
    init_user_data_db(settings)

    uid = str(uuid.uuid4())
    admin_uid = str(uuid.uuid4())
    conn = sqlite3.connect(str(users_file))
    try:
        conn.execute("INSERT INTO Users (UID, Login, Password, Role) VALUES (?, 'e2e_user', 'h', 'User')", (uid,))
        conn.execute("INSERT INTO Users (UID, Login, Password, Role) VALUES (?, 'e2e_admin', 'h', 'Admin')", (admin_uid,))
        conn.commit()
    finally:
        conn.close()

    user_h = {"Authorization": f"Bearer {create_access_token(uid, 'User', settings)}", "Origin": "http://localhost:8080"}
    admin_h = {"Authorization": f"Bearer {create_access_token(admin_uid, 'Admin', settings)}", "Origin": "http://localhost:8080"}

    try:
        with TestClient(main_app) as tc:
            # Корневой статус показывает recommendations
            root_resp = tc.get("/")
            assert root_resp.status_code == 200
            assert root_resp.json()["endpoints"]["recommendations"] == "/api/v1/recommendations"

            # Этап B: реальные вызовы user_data автоматически пишут события в rec_events
            assert tc.put("/api/user/favorites/1", headers=user_h).status_code == 200
            assert tc.put("/api/user/watch-later/2", headers=user_h).status_code == 200
            assert tc.post("/api/user/progress", json={"movie_id": 3, "position": 5600}, headers=user_h).status_code == 200
            assert tc.post("/api/user/progress", json={"movie_id": 4, "position": 300}, headers=user_h).status_code == 200
            assert tc.delete("/api/user/favorites/1", headers=user_h).status_code == 200

            # Пересчёт через защищённый админский эндпоинт (sync_users=false -> проверяем именно хуки этапа B!)
            ref = tc.post("/api/recommendations/admin/refresh", params={"sync_users": "false"}, headers=admin_h)
            assert ref.status_code == 200
            assert ref.json()["events_processed"] == 5

            # Проверяем целевые POST-запросы
            hb = tc.post("/api/recommendations/hero-banners", json={"limit": 7}, headers=user_h)
            fy = tc.post("/api/recommendations/for-you", json={"limit": 10}, headers=user_h)
            assert hb.status_code == 200 and hb.json()["profile_type"] == "user" and uid not in hb.text
            assert fy.status_code == 200 and fy.json()["section_title"] == "Для вас" and uid not in fy.text

            # Гость получает единый профиль «Новое и популярное»
            fy_guest = tc.post("/api/recommendations/for-you", json={"limit": 10})
            assert fy_guest.status_code == 200
            assert fy_guest.json()["profile_type"] == "guest"
            assert fy_guest.json()["section_title"] == "Новое и популярное"

            # Убеждаемся, что использовалась именно временная rec_file
            assert get_service()._catalog_db_path == cat_file.resolve()
    finally:
        configure_service(None)
        reset_settings_cache()


def test_shorts_points_hooks_and_stage_a_sync_end_to_end(dual_dbs, monkeypatch, tmp_path):
    """Проверяет начисление баллов рекомендаций от всех действий в Кино-shorts (этапы A, B и C)."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from auth.config import get_settings, reset_settings_cache
    from auth.db import init_auth_db
    from auth.security import create_access_token
    from backend.main import app as main_app
    from recommendations.router import set_user_resolver
    from recommendations.service import configure_service, get_service
    from user_data import shorts_db as sh_db
    from user_data.db import init_user_data_db

    users_file = dual_dbs["users_file"]
    cat_file = dual_dbs["cat_file"]
    rec_file = dual_dbs["rec_file"]
    media_dir = tmp_path / "shorts_media"
    (media_dir / "shorts").mkdir(parents=True, exist_ok=True)
    (media_dir / "shorts" / "1_1.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
    (media_dir / "shorts" / "2_1.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")

    monkeypatch.setenv("JWT_SECRET_KEY", TEST_JWT_SECRET)
    monkeypatch.setenv("USERS_DB_PATH", str(users_file))
    monkeypatch.setenv("MOVIES_DB_PATH", str(cat_file))
    monkeypatch.setenv("MEDIA_DIR", str(media_dir))
    monkeypatch.setenv("REC_DB_PATH", str(rec_file))
    monkeypatch.setenv("REC_CATALOG_DB_PATH", str(cat_file))
    monkeypatch.setenv("REC_USERS_DB_PATH", str(users_file))
    monkeypatch.setenv("REC_SCHEDULER_ENABLED", "0")
    monkeypatch.setenv("ALLOWED_ORIGINS", '["http://localhost:8080","http://127.0.0.1:8080"]')
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    reset_settings_cache()
    sh_db.reset_shorts_caches()
    set_user_resolver(None)
    configure_service(None)

    settings = get_settings()
    init_auth_db(settings)
    init_user_data_db(settings)

    s1 = sh_db.admin_create_short(settings, 1, "/media/shorts/1_1.mp4", media_dir=media_dir)["shorts_id"]
    s2 = sh_db.admin_create_short(settings, 2, "/media/shorts/2_1.mp4", media_dir=media_dir)["shorts_id"]

    uid = str(uuid.uuid4())
    uid_hist = str(uuid.uuid4())
    admin_uid = str(uuid.uuid4())
    conn = sqlite3.connect(str(users_file))
    try:
        conn.execute("INSERT INTO Users (UID, Login, Password, Role) VALUES (?, 'sh_user', 'h', 'User')", (uid,))
        conn.execute("INSERT INTO Users (UID, Login, Password, Role) VALUES (?, 'sh_hist', 'h', 'User')", (uid_hist,))
        conn.execute("INSERT INTO Users (UID, Login, Password, Role) VALUES (?, 'sh_admin', 'h', 'Admin')", (admin_uid,))
        # Исторические записи для проверки этапа A (sync_from_users_db)
        ts = "2026-12-08T12:00:00.000000Z"
        conn.execute("INSERT INTO Shorts_Saved (uid, shorts_id, added_at) VALUES (?, ?, ?)", (uid_hist, s2, ts))
        conn.execute(
            "INSERT INTO Shorts_Reactions (uid, shorts_id, reaction, created_at, updated_at) VALUES (?, ?, 1, ?, ?)",
            (uid_hist, s2, ts, ts),
        )
        conn.commit()
    finally:
        conn.close()

    user_h = {"Authorization": f"Bearer {create_access_token(uid, 'User', settings)}", "Origin": "http://localhost:8080"}
    guest_h = {"Origin": "http://localhost:8080"}
    admin_h = {"Authorization": f"Bearer {create_access_token(admin_uid, 'Admin', settings)}", "Origin": "http://localhost:8080"}

    try:
        with TestClient(main_app) as tc:
            # Этап B: лайк (+2), сохранение (+2), шеринг (+0.5), снятие лайка (-1), снятие сохранения (-1)
            assert tc.put(f"/api/user/shorts/{s1}/reaction", json={"reaction": 1}, headers=user_h).status_code == 200
            assert tc.put(f"/api/user/shorts/{s1}/save", headers=user_h).status_code == 200
            assert tc.post(f"/api/user/shorts/{s1}/share", headers=user_h).status_code == 200
            assert tc.delete(f"/api/user/shorts/{s1}/reaction", headers=user_h).status_code == 200
            assert tc.delete(f"/api/user/shorts/{s1}/save", headers=user_h).status_code == 200

            # Этап C: гость шерит шорт + смотрит шорт + кликает на фильм -> rec_guest_hits
            assert tc.post(f"/api/user/shorts/{s1}/share", headers=guest_h).status_code == 200
            assert tc.post("/api/recommendations/guest-hits", json={"event": "SHORT_VIEW", "item_id": 1}, headers=guest_h).status_code == 202
            assert tc.post("/api/recommendations/guest-hits", json={"event": "SHORT_CLICK", "item_id": 1}, headers=guest_h).status_code == 202

            # Пересчёт с включённой синхронизацией этапа A
            ref = tc.post("/api/recommendations/admin/refresh", params={"sync_users": "true"}, headers=admin_h)
            assert ref.status_code == 200
            ref_body = ref.json()
            assert ref_body["users_db_synced"] == 2       # SHORT_SAVED + SHORT_LIKED для uid_hist
            assert ref_body["events_processed"] == 7      # 5 хуков этапа B + 2 синхронизированных этапа A

            svc = get_service()
            # У uid: фильм 1 (жанры 1 и 2): +2.0 + 2.0 + 0.5 - 1.0 - 1.0 = +2.5 балла, 2 positive_actions (SHORT_LIKED, SHORT_SAVED)
            with svc._rec_session() as s:
                vec_uid = repo.load_user_vector(s, uid)
                assert vec_uid[1] == pytest.approx(2.5)
                assert vec_uid[2] == pytest.approx(2.5)
                assert repo.load_positive_actions(s, uid) == 2

                # У uid_hist (этап A): фильм 2 (жанр 1): SHORT_SAVED (+2.0) + SHORT_LIKED (+2.0) = +4.0
                vec_hist = repo.load_user_vector(s, uid_hist)
                assert vec_hist[1] == pytest.approx(4.0)
                assert repo.load_positive_actions(s, uid_hist) == 2

                # Гостевые хиты (SHORT_SHARED + SHORT_VIEW + SHORT_CLICK) записались в rec_guest_hits
                gh_rows = s.execute(text("SELECT event_type, hits FROM rec_guest_hits WHERE content_id = 1")).fetchall()
                gh_map = {r[0]: r[1] for r in gh_rows}
                assert gh_map == {"SHORT_SHARED": 1, "SHORT_VIEW": 1, "SHORT_CLICK": 1}

            # Повторный refresh идемпотентен по этапу A
            ref2 = tc.post("/api/recommendations/admin/refresh", params={"sync_users": "true"}, headers=admin_h)
            assert ref2.status_code == 200
            assert ref2.json()["users_db_synced"] == 0
    finally:
        sh_db.reset_shorts_caches()
        configure_service(None)
        reset_settings_cache()



"""Автотесты системы шортов и баллов фильма (этапы 1-5)."""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from auth.config import get_settings, reset_settings_cache
from backend.main import app
from user_data import db as ud_db
from user_data import shorts_db as sh_db
from user_data.router import reset_user_data_log_limiter

TEST_SECRET = "super-secret-jwt-key-for-shorts-tests-32chars!"


def _create_movies_db(db_path: Path, count: int = 10) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute(
        """
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(100) NOT NULL,
            slug VARCHAR(100) UNIQUE NOT NULL,
            icon_path VARCHAR(500)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE movies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pnr VARCHAR(6) UNIQUE NOT NULL,
            title VARCHAR(255) NOT NULL,
            description TEXT NOT NULL,
            plot TEXT DEFAULT NULL,
            duration VARCHAR(50) NOT NULL,
            duration_sec INTEGER DEFAULT NULL,
            quality VARCHAR(50) NOT NULL,
            poster_url VARCHAR(500) NOT NULL,
            banner VARCHAR(500) NOT NULL,
            mobile_poster VARCHAR(500) NOT NULL,
            movie_page_url VARCHAR(500) NOT NULL,
            logo_url VARCHAR(500) DEFAULT NULL,
            trailer VARCHAR(500) DEFAULT NULL,
            is_hero_banner BOOLEAN NOT NULL DEFAULT 0,
            is_series BOOLEAN NOT NULL DEFAULT 0,
            category_tag VARCHAR(50) NOT NULL DEFAULT 'none',
            category_ids VARCHAR(255) NOT NULL DEFAULT '',
            banner_desktop_url VARCHAR(500),
            banner_mobile_url VARCHAR(500),
            trailer_url VARCHAR(500),
            rating FLOAT DEFAULT NULL,
            year INTEGER DEFAULT NULL,
            imdb_id VARCHAR(20) DEFAULT NULL,
            rating_updated_at VARCHAR(64) DEFAULT NULL,
            rating_manual BOOLEAN NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        "INSERT INTO categories (id, name, slug, icon_path) VALUES (1, 'Боевики', 'action', '/images/icons/catalog.svg')"
    )
    rows = []
    for idx in range(1, count + 1):
        pnr = f"S{idx:05d}".replace("0", "B").replace("1", "C").replace("2", "D").replace("3", "F").replace("4", "G").replace("5", "H").replace("6", "J").replace("7", "K").replace("8", "L").replace("9", "M")
        pnr = pnr[:6].ljust(6, "Z")
        rows.append(
            (
                idx,
                pnr,
                f"Фильм {idx}",
                f"Описание {idx}",
                "1 ч 30 мин",
                5400,
                "FHD",
                f"/media/posters/{pnr}.webp",
                f"/media/banners/{pnr}.webp",
                f"/media/banners/{pnr}_m.webp",
                f"/movie/video/{pnr}.mp4",
                "none",
                "1",
                8.0,
                2025,
            )
        )
    conn.executemany(
        """
        INSERT INTO movies (
            id, pnr, title, description, duration, duration_sec, quality,
            poster_url, banner, mobile_poster, movie_page_url,
            category_tag, category_ids, rating, year
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    conn.close()


def _write_dummy_short_file(media_dir: Path, rel_path: str, content: bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom") -> Path:
    target = media_dir / "shorts" / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return target


@pytest.fixture()
def shorts_env(tmp_path, monkeypatch):
    users_db = tmp_path / "users.db"
    movies_db = tmp_path / "cinema.db"
    media_dir = tmp_path / "media"
    (media_dir / "shorts").mkdir(parents=True, exist_ok=True)
    _create_movies_db(movies_db, count=10)

    monkeypatch.setenv("JWT_SECRET_KEY", TEST_SECRET)
    monkeypatch.delenv("JWT_SECRET_KEY_PREVIOUS", raising=False)
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("COOKIE_SAMESITE", "lax")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080")
    monkeypatch.setenv("USERS_DB_PATH", str(users_db))
    monkeypatch.setenv("MOVIES_DB_PATH", str(movies_db))
    monkeypatch.setenv("MEDIA_DIR", str(media_dir))
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    monkeypatch.setenv("DEBUG", "true")
    monkeypatch.setenv("REG_IP_PER_MINUTE_LIMIT", "100")
    monkeypatch.setenv("REG_IP_DAILY_LIMIT", "200")
    monkeypatch.setenv("SHORTS_SHARE_PATH_TEMPLATE", "/shorts.html?id={id}")
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)

    reset_settings_cache()
    reset_user_data_log_limiter()
    sh_db.reset_shorts_caches()
    ud_db.init_user_data_db()
    yield {
        "users_db": users_db,
        "movies_db": movies_db,
        "media_dir": media_dir,
        "tmp_path": tmp_path,
    }
    sh_db.reset_shorts_caches()
    reset_settings_cache()
    reset_user_data_log_limiter()


def _register_login_client(username: str, password: str = "StrongPass123!") -> TestClient:
    tc = TestClient(app)
    tc.__enter__()
    r1 = tc.post("/auth/registration", json={"username": username, "password": password})
    assert r1.status_code == 200
    r2 = tc.post("/auth/login", json={"username": username, "password": password})
    assert r2.status_code == 200
    return tc


def _get_uid(users_db: Path, username: str) -> str:
    conn = sqlite3.connect(str(users_db))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT UID FROM Users WHERE Login = ?", (username,)).fetchone()
        assert row is not None
        return str(row["UID"])
    finally:
        conn.close()


def _seed_short(movies_db: Path, movie_id: int, shorts_path: str, created_at: str) -> int:
    conn = sqlite3.connect(str(movies_db))
    try:
        cur = conn.execute(
            "INSERT INTO Shorts (movie_id, shorts_path, created_at) VALUES (?, ?, ?)",
            (movie_id, shorts_path, created_at),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


# ==============================================================================
# ЭТАП 1: СХЕМА БД, МИГРАЦИИ, ОГРАНИЧЕНИЯ, ВАЛИДАЦИЯ SHORTS_PATH
# ==============================================================================

def test_stage1_migrations_idempotent_and_schema(shorts_env):
    # Повторные вызовы миграции не падают
    ud_db.init_user_data_db()
    sh_db.init_shorts_db()

    mconn = sqlite3.connect(str(shorts_env["movies_db"]))
    try:
        shorts_cols = {row[1]: row[2] for row in mconn.execute("PRAGMA table_info(Shorts)").fetchall()}
        assert set(shorts_cols.keys()) == {"shorts_id", "movie_id", "shorts_path", "description", "created_at"}
        movies_cols = {row[1]: row[2] for row in mconn.execute("PRAGMA table_info(movies)").fetchall()}
        assert shorts_cols["movie_id"].upper() == movies_cols["id"].upper() == "INTEGER"

        shorts_indexes = {
            row[1]
            for row in mconn.execute("PRAGMA index_list(Shorts)").fetchall()
        }
        assert {"idx_shorts_movie_shorts", "idx_shorts_created_at"}.issubset(shorts_indexes)
    finally:
        mconn.close()

    uconn = sqlite3.connect(str(shorts_env["users_db"]))
    try:
        tables = {
            row[0]
            for row in uconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"Shorts_Reactions", "Shorts_Saved", "Shorts_Points", "Movie_Points"}.issubset(tables)

        sp_cols = {row[1] for row in uconn.execute("PRAGMA table_info(Shorts_Points)").fetchall()}
        assert sp_cols == {"uid", "shorts_id", "movie_id", "contribution", "updated_at"}

        mp_cols = {row[1] for row in uconn.execute("PRAGMA table_info(Movie_Points)").fetchall()}
        assert mp_cols == {"movie_id", "points", "updated_at"}
    finally:
        uconn.close()


def test_stage1_check_constraints_and_shorts_cascade(shorts_env):
    uconn = sqlite3.connect(str(shorts_env["users_db"]))
    uconn.execute("PRAGMA foreign_keys = ON;")
    try:
        uconn.execute(
            "INSERT INTO Users (UID, Login, Password, Role) VALUES ('u1', 'user1', 'hash', 'User')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            uconn.execute(
                "INSERT INTO Shorts_Reactions (uid, shorts_id, reaction, created_at, updated_at) "
                "VALUES ('u1', 1, 0, '2026-01-01T00:00:00.000000Z', '2026-01-01T00:00:00.000000Z')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            uconn.execute(
                "INSERT INTO Shorts_Reactions (uid, shorts_id, reaction, created_at, updated_at) "
                "VALUES ('u1', 1, 2, '2026-01-01T00:00:00.000000Z', '2026-01-01T00:00:00.000000Z')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            uconn.execute(
                "INSERT INTO Shorts_Points (uid, shorts_id, movie_id, contribution, updated_at) "
                "VALUES ('u1', 1, 1, 3, '2026-01-01T00:00:00.000000Z')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            uconn.execute(
                "INSERT INTO Shorts_Points (uid, shorts_id, movie_id, contribution, updated_at) "
                "VALUES ('u1', 1, 1, -3, '2026-01-01T00:00:00.000000Z')"
            )
    finally:
        uconn.close()

    mconn = sqlite3.connect(str(shorts_env["movies_db"]))
    mconn.execute("PRAGMA foreign_keys = ON;")
    try:
        mconn.execute(
            "INSERT INTO Shorts (movie_id, shorts_path, created_at) VALUES (1, '/media/shorts/1_1.mp4', '2026-01-01T00:00:00.000000Z')"
        )
        mconn.commit()
        assert mconn.execute("SELECT COUNT(*) FROM Shorts WHERE movie_id = 1").fetchone()[0] == 1
        mconn.execute("DELETE FROM movies WHERE id = 1")
        mconn.commit()
        assert mconn.execute("SELECT COUNT(*) FROM Shorts WHERE movie_id = 1").fetchone()[0] == 0
    finally:
        mconn.close()


def test_stage1_short_path_validation_and_symlink_escape(shorts_env):
    media_dir = shorts_env["media_dir"]
    _write_dummy_short_file(media_dir, "1_1.mp4")
    _write_dummy_short_file(media_dir, "sub/1_2.webm")

    assert sh_db.validate_short_file_on_disk("/media/shorts/1_1.mp4", media_dir).name == "1_1.mp4"
    assert sh_db.validate_short_file_on_disk("/media/shorts/sub/1_2.webm", media_dir).name == "1_2.webm"

    bad_paths = [
        "",
        "media/shorts/1_1.mp4",
        "/media/video/1_1.mp4",
        "/media/shorts/../video/1_1.mp4",
        "/media/shorts/%2e%2e/1_1.mp4",
        "/media/shorts/1_1.mkv",
        "/media/shorts/1_1.mp4?x=1",
        "/media/shorts/1_1.mp4#frag",
        "/media/shorts/a\\b.mp4",
        "/media/shorts/.mp4",
        "/media/shorts//1_1.mp4",
    ]
    for p in bad_paths:
        with pytest.raises(sh_db.InvalidShortPathError):
            sh_db.validate_short_path_format(p)

    with pytest.raises(sh_db.ShortFileNotFoundError):
        sh_db.validate_short_file_on_disk("/media/shorts/missing.mp4", media_dir)

    outside = shorts_env["tmp_path"] / "outside.mp4"
    outside.write_bytes(b"secret-video")
    symlink_path = media_dir / "shorts" / "link_out.mp4"
    symlink_path.symlink_to(outside)
    with pytest.raises(sh_db.InvalidShortPathError):
        sh_db.validate_short_file_on_disk("/media/shorts/link_out.mp4", media_dir)


# ==============================================================================
# ЭТАП 2: ПУБЛИЧНЫЕ РУЧКИ (ЛЕНТА, КАРТОЧКА, КЭШ, ВАЛИДАЦИЯ)
# ==============================================================================

def test_stage2_empty_feed_and_validation(shorts_env):
    with TestClient(app) as tc:
        r = tc.get("/api/shorts/feed")
        assert r.status_code == 200
        body = r.json()
        assert body["items"] == []
        assert body["next_cursor"] is None
        assert body["has_more"] is False
        assert isinstance(body["seed"], int) and 0 <= body["seed"] <= 2_147_483_647

        # Неверные параметры: limit > 50, cursor < 0, seed < 0, seed > 2^31-1
        for url in [
            "/api/shorts/feed?limit=51",
            "/api/shorts/feed?limit=0",
            "/api/shorts/feed?cursor=-1",
            "/api/shorts/feed?seed=-1",
            "/api/shorts/feed?seed=2147483648",
            "/api/shorts/feed?movie_id=0",
        ]:
            bad = tc.get(url)
            assert bad.status_code == 400
            assert bad.json()["detail"]["code"] == "validation_error"

        # Несуществующий шорт -> 404 short_not_found
        nf = tc.get("/api/shorts/99999")
        assert nf.status_code == 404
        assert nf.json()["detail"]["code"] == "short_not_found"


def test_stage2_feed_determinism_movie_priority_and_pagination(shorts_env):
    mdb = shorts_env["movies_db"]
    # Создаём 7 шортов для разных фильмов
    s1 = _seed_short(mdb, 2, "/media/shorts/2_1.mp4", "2026-01-01T00:00:01.000000Z")
    s2 = _seed_short(mdb, 1, "/media/shorts/1_1.mp4", "2026-01-01T00:00:02.000000Z")
    s3 = _seed_short(mdb, 3, "/media/shorts/3_1.mp4", "2026-01-01T00:00:03.000000Z")
    s4 = _seed_short(mdb, 2, "/media/shorts/2_2.mp4", "2026-01-01T00:00:04.000000Z")
    s5 = _seed_short(mdb, 4, "/media/shorts/4_1.mp4", "2026-01-01T00:00:05.000000Z")
    s6 = _seed_short(mdb, 5, "/media/shorts/5_1.mp4", "2026-01-01T00:00:06.000000Z")
    s7 = _seed_short(mdb, 2, "/media/shorts/2_0.mp4", "2026-01-01T00:00:00.500000Z")

    with TestClient(app) as tc:
        # 1. Детерминированная пагинация с seed=0 без дублей и пропусков
        seen_ids = []
        cursor = 0
        while True:
            r = tc.get(f"/api/shorts/feed?seed=0&cursor={cursor}&limit=3")
            assert r.status_code == 200
            data = r.json()
            assert data["seed"] == 0
            seen_ids.extend(item["shorts_id"] for item in data["items"])
            if not data["has_more"]:
                assert data["next_cursor"] is None
                break
            assert data["next_cursor"] is not None
            cursor = data["next_cursor"]

        assert len(seen_ids) == 7
        assert set(seen_ids) == {s1, s2, s3, s4, s5, s6, s7}

        # Повторный запрос с тем же seed=0 даёт абсолютно тот же порядок
        full_again = tc.get("/api/shorts/feed?seed=0&limit=50").json()
        assert [i["shorts_id"] for i in full_again["items"]] == seen_ids
        assert full_again["has_more"] is False
        assert full_again["next_cursor"] is None

        # 2. С movie_id=2: сначала все шорты фильма 2 по created_at ASC (s7, s1, s4), затем остальные
        r_m2 = tc.get("/api/shorts/feed?movie_id=2&seed=42&limit=50").json()
        ids_m2 = [i["shorts_id"] for i in r_m2["items"]]
        assert ids_m2[:3] == [s7, s1, s4]
        assert set(ids_m2[3:]) == {s2, s3, s5, s6}

        # Гость видит my_reaction=0, is_saved=False
        for item in r_m2["items"]:
            assert item["my_reaction"] == 0
            assert item["is_saved"] is False
            assert item["movie_points"] == 0


def test_stage2_guest_vs_user_personal_fields_and_caches(shorts_env, monkeypatch):
    mdb = shorts_env["movies_db"]
    udb = shorts_env["users_db"]
    s1 = _seed_short(mdb, 1, "/media/shorts/1_1.mp4", "2026-01-01T00:00:01.000000Z")
    s2 = _seed_short(mdb, 2, "/media/shorts/2_1.mp4", "2026-01-01T00:00:02.000000Z")

    tc_u1 = _register_login_client("feed_user1")
    try:
        uid1 = _get_uid(udb, "feed_user1")
        now_iso = "2026-01-01T00:00:10.000000Z"
        uconn = sqlite3.connect(str(udb))
        try:
            uconn.execute(
                "INSERT INTO Shorts_Reactions (uid, shorts_id, reaction, created_at, updated_at) VALUES (?, ?, 1, ?, ?)",
                (uid1, s1, now_iso, now_iso),
            )
            uconn.execute(
                "INSERT INTO Shorts_Saved (uid, shorts_id, added_at) VALUES (?, ?, ?)",
                (uid1, s1, now_iso),
            )
            uconn.execute(
                "INSERT INTO Movie_Points (movie_id, points, updated_at) VALUES (1, 2, ?)",
                (now_iso,),
            )
            uconn.commit()
        finally:
            uconn.close()

        # Авторизованный пользователь видит свои реакции и сохранения
        r_auth = tc_u1.get(f"/api/shorts/{s1}")
        assert r_auth.status_code == 200
        d_auth = r_auth.json()
        assert d_auth["my_reaction"] == 1
        assert d_auth["is_saved"] is True
        assert d_auth["likes"] == 1
        assert d_auth["dislikes"] == 0
        assert d_auth["movie_points"] == 2
        assert d_auth["movie_title"] == "Фильм 1"
        assert d_auth["video_url"] == "/media/shorts/1_1.mp4"

        # Гость видит счётчики и movie_points, но личные поля пустые
        with TestClient(app) as tc_guest:
            r_guest = tc_guest.get(f"/api/shorts/{s1}")
            assert r_guest.status_code == 200
            d_guest = r_guest.json()
            assert d_guest["my_reaction"] == 0
            assert d_guest["is_saved"] is False
            assert d_guest["likes"] == 1
            assert d_guest["movie_points"] == 2

            # Кэш счётчиков работает: COUNT не вызывается повторно в пределах TTL
            calls = {"n": 0}
            orig_fetch = sh_db._fetch_reaction_counts_batch

            def _counting_fetch(settings, conn, shorts_ids):
                calls["n"] += 1
                return orig_fetch(settings, conn, shorts_ids)

            monkeypatch.setattr(sh_db, "_fetch_reaction_counts_batch", _counting_fetch)
            r_feed = tc_guest.get("/api/shorts/feed?seed=7&limit=10")
            assert r_feed.status_code == 200
            assert calls["n"] == 1
            # s1 уже в кэше, при прямом изменении БД без инвалидации до TTL вернёт старое значение (1)
            uconn2 = sqlite3.connect(str(udb))
            try:
                uconn2.execute("DELETE FROM Shorts_Reactions WHERE shorts_id = ?", (s1,))
                uconn2.commit()
            finally:
                uconn2.close()
            r_cached = tc_guest.get(f"/api/shorts/{s1}").json()
            assert r_cached["likes"] == 1

            # После принудительной инвалидации счётчик обновляется
            sh_db.invalidate_short_counts_cache(get_settings(), [s1])
            r_fresh = tc_guest.get(f"/api/shorts/{s1}").json()
            assert r_fresh["likes"] == 0
            assert s2 != s1
    finally:
        tc_u1.__exit__(None, None, None)


# ==============================================================================
# ЭТАП 3 И ЭТАП 3A: РЕАКЦИИ, БАЛЛЫ ФИЛЬМА, СОХРАНЕНИЕ, ШЕРИНГ, ЗАЩИТА
# ==============================================================================

def test_stage3_reaction_lifecycle_validation_and_no_db_write_on_repeat(shorts_env):
    mdb = shorts_env["movies_db"]
    udb = shorts_env["users_db"]
    s1 = _seed_short(mdb, 1, "/media/shorts/1_1.mp4", "2026-01-01T00:00:01.000000Z")

    tc = _register_login_client("react_u1")
    try:
        uid = _get_uid(udb, "react_u1")

        # 1. Невалидные значения реакции (bool, float, str, 0, 2, null, extra) -> 400 validation_error
        for bad_json in [
            {"reaction": True},
            {"reaction": False},
            {"reaction": 1.0},
            {"reaction": 1.5},
            {"reaction": "1"},
            {"reaction": 0},
            {"reaction": 2},
            {"reaction": None},
            {"reaction": 1, "extra": 123},
        ]:
            resp = tc.put(f"/api/user/shorts/{s1}/reaction", json=bad_json)
            assert resp.status_code == 400, f"Ожидался 400 для {bad_json}, получен {resp.status_code}"
            assert resp.json()["detail"]["code"] == "validation_error"

        # 2. Несуществующий шорт -> 404 short_not_found
        nf1 = tc.put("/api/user/shorts/9999/reaction", json={"reaction": 1})
        assert nf1.status_code == 404
        assert nf1.json()["detail"]["code"] == "short_not_found"
        nf2 = tc.delete("/api/user/shorts/9999/reaction")
        assert nf2.status_code == 404
        assert nf2.json()["detail"]["code"] == "short_not_found"

        # 3. Холостое снятие при отсутствии реакции -> points_delta=0, запись в БД не делается
        probe = sqlite3.connect(str(udb))
        try:
            ver_before = probe.execute("PRAGMA data_version").fetchone()[0]
            r_noop = tc.delete(f"/api/user/shorts/{s1}/reaction")
            assert r_noop.status_code == 200
            assert r_noop.json() == {
                "my_reaction": 0,
                "likes": 0,
                "dislikes": 0,
                "movie_id": 1,
                "movie_points": 0,
                "my_contribution": 0,
                "points_delta": 0,
            }
            ver_after = probe.execute("PRAGMA data_version").fetchone()[0]
            assert ver_after == ver_before
            assert probe.execute("SELECT COUNT(*) FROM Shorts_Points").fetchone()[0] == 0
            assert probe.execute("SELECT COUNT(*) FROM Movie_Points").fetchone()[0] == 0

            # 4. Создание лайка
            r_like = tc.put(f"/api/user/shorts/{s1}/reaction", json={"reaction": 1})
            assert r_like.status_code == 200
            assert r_like.json()["points_delta"] == 2
            assert r_like.json()["movie_points"] == 2
            assert r_like.json()["likes"] == 1

            row1 = probe.execute(
                "SELECT created_at, updated_at FROM Shorts_Reactions WHERE uid = ? AND shorts_id = ?",
                (uid, s1),
            ).fetchone()
            assert row1 is not None
            created_at_1, updated_at_1 = row1

            # 5. Повторный лайк -> 0, запись в БД не выполняется (data_version и updated_at не меняются)
            ver_before_rep = probe.execute("PRAGMA data_version").fetchone()[0]
            time.sleep(0.01)
            r_rep = tc.put(f"/api/user/shorts/{s1}/reaction", json={"reaction": 1})
            assert r_rep.status_code == 200
            assert r_rep.json()["points_delta"] == 0
            assert r_rep.json()["movie_points"] == 2
            assert r_rep.json()["my_contribution"] == 2
            ver_after_rep = probe.execute("PRAGMA data_version").fetchone()[0]
            assert ver_after_rep == ver_before_rep

            row_after_rep = probe.execute(
                "SELECT created_at, updated_at FROM Shorts_Reactions WHERE uid = ? AND shorts_id = ?",
                (uid, s1),
            ).fetchone()
            assert tuple(row_after_rep) == (created_at_1, updated_at_1)

            # 6. Смена 1 -> -1 сохраняет created_at и обновляет updated_at
            time.sleep(0.01)
            r_switch = tc.put(f"/api/user/shorts/{s1}/reaction", json={"reaction": -1})
            assert r_switch.status_code == 200
            assert r_switch.json() == {
                "my_reaction": -1,
                "likes": 0,
                "dislikes": 1,
                "movie_id": 1,
                "movie_points": -1,
                "my_contribution": -1,
                "points_delta": -3,
            }
            row_switched = probe.execute(
                "SELECT created_at, updated_at FROM Shorts_Reactions WHERE uid = ? AND shorts_id = ?",
                (uid, s1),
            ).fetchone()
            assert row_switched[0] == created_at_1
            assert row_switched[1] != updated_at_1

            # 7. Кэш счётчиков гостя инвалидировался после реакции
            with TestClient(app) as tc_guest:
                g_card = tc_guest.get(f"/api/shorts/{s1}").json()
                assert g_card["likes"] == 0
                assert g_card["dislikes"] == 1
                assert g_card["movie_points"] == -1
        finally:
            probe.close()
    finally:
        tc.__exit__(None, None, None)


def test_stage3a_all_examples_rules_and_clamping(shorts_env):
    mdb = shorts_env["movies_db"]
    udb = shorts_env["users_db"]
    shorts_ids = [
        _seed_short(mdb, idx, f"/media/shorts/{idx}_1.mp4", f"2026-01-01T00:00:0{idx}.000000Z")
        for idx in range(1, 9)
    ]

    tc = _register_login_client("rules_user")
    try:
        # Пример 1: лайк даёт +2
        r = tc.put(f"/api/user/shorts/{shorts_ids[0]}/reaction", json={"reaction": 1}).json()
        assert (r["points_delta"], r["my_contribution"], r["movie_points"]) == (2, 2, 2)

        # Пример 2: лайк и снятие дают +1
        tc.put(f"/api/user/shorts/{shorts_ids[1]}/reaction", json={"reaction": 1})
        r = tc.delete(f"/api/user/shorts/{shorts_ids[1]}/reaction").json()
        assert (r["points_delta"], r["my_contribution"], r["movie_points"]) == (-1, 1, 1)

        # Пример 3: дизлайк даёт -2
        r = tc.put(f"/api/user/shorts/{shorts_ids[2]}/reaction", json={"reaction": -1}).json()
        assert (r["points_delta"], r["my_contribution"], r["movie_points"]) == (-2, -2, -2)

        # Пример 4: дизлайк и снятие дают -1
        tc.put(f"/api/user/shorts/{shorts_ids[3]}/reaction", json={"reaction": -1})
        r = tc.delete(f"/api/user/shorts/{shorts_ids[3]}/reaction").json()
        assert (r["points_delta"], r["my_contribution"], r["movie_points"]) == (1, -1, -1)

        # Пример 5: лайк, затем дизлайк даёт -1
        tc.put(f"/api/user/shorts/{shorts_ids[4]}/reaction", json={"reaction": 1})
        r = tc.put(f"/api/user/shorts/{shorts_ids[4]}/reaction", json={"reaction": -1}).json()
        assert (r["points_delta"], r["my_contribution"], r["movie_points"]) == (-3, -1, -1)

        # Пример 6: дизлайк, затем лайк даёт +1
        tc.put(f"/api/user/shorts/{shorts_ids[5]}/reaction", json={"reaction": -1})
        r = tc.put(f"/api/user/shorts/{shorts_ids[5]}/reaction", json={"reaction": 1}).json()
        assert (r["points_delta"], r["my_contribution"], r["movie_points"]) == (3, 1, 1)

        # Пример 7: лайк, снятие, лайк даёт +2 (не +3)
        tc.put(f"/api/user/shorts/{shorts_ids[6]}/reaction", json={"reaction": 1})
        tc.delete(f"/api/user/shorts/{shorts_ids[6]}/reaction")
        r = tc.put(f"/api/user/shorts/{shorts_ids[6]}/reaction", json={"reaction": 1}).json()
        assert (r["points_delta"], r["my_contribution"], r["movie_points"]) == (1, 2, 2)

        # Пример 8: 100 циклов «лайк, снятие» не выводят вклад за [-2, 2]
        s_loop = shorts_ids[7]
        for _ in range(100):
            r_on = tc.put(f"/api/user/shorts/{s_loop}/reaction", json={"reaction": 1}).json()
            assert -2 <= r_on["my_contribution"] <= 2
            assert -2 <= r_on["movie_points"] <= 2
            r_off = tc.delete(f"/api/user/shorts/{s_loop}/reaction").json()
            assert -2 <= r_off["my_contribution"] <= 2
            assert -2 <= r_off["movie_points"] <= 2

        assert r_on["my_contribution"] == 2
        assert r_off["my_contribution"] == 1
        assert r_off["movie_points"] == 1

        # Проверка, что при снятии строка Shorts_Points остаётся (остаток +1), а Shorts_Reactions пуста
        uconn = sqlite3.connect(str(udb))
        try:
            assert uconn.execute(
                "SELECT COUNT(*) FROM Shorts_Reactions WHERE shorts_id = ?", (s_loop,)
            ).fetchone()[0] == 0
            assert uconn.execute(
                "SELECT contribution FROM Shorts_Points WHERE shorts_id = ?", (s_loop,)
            ).fetchone()[0] == 1
        finally:
            uconn.close()
    finally:
        tc.__exit__(None, None, None)


def test_stage3a_concurrent_likes_and_tx_rollback(shorts_env):
    mdb = shorts_env["movies_db"]
    udb = shorts_env["users_db"]
    s1 = _seed_short(mdb, 1, "/media/shorts/1_1.mp4", "2026-01-01T00:00:01.000000Z")
    s2 = _seed_short(mdb, 2, "/media/shorts/2_1.mp4", "2026-01-01T00:00:02.000000Z")

    tc = _register_login_client("concurrent_user")
    try:
        uid = _get_uid(udb, "concurrent_user")
        cfg = get_settings()

        # Параллельные запросы одного пользователя: 6 одновременных лайков дают ровно +2
        barrier = threading.Barrier(6)

        def _worker():
            barrier.wait()
            return sh_db.apply_short_reaction(cfg, uid, s1, 1)

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: _worker(), range(6)))

        deltas = [r["points_delta"] for r in results]
        assert sum(deltas) == 2
        assert deltas.count(2) == 1
        assert deltas.count(0) == 5
        assert all(r["movie_points"] == 2 for r in results)

        # Проверка отката всех 3 таблиц (Shorts_Reactions, Shorts_Points, Movie_Points) при сбое посреди транзакции
        uconn = sqlite3.connect(str(udb))
        try:
            uconn.execute(
                """
                CREATE TRIGGER fail_movie_points_insert
                BEFORE INSERT ON Movie_Points
                WHEN NEW.movie_id = 2
                BEGIN
                    SELECT RAISE(ABORT, 'simulated_movie_points_failure');
                END;
                """
            )
            uconn.commit()
        finally:
            uconn.close()

        with pytest.raises(sqlite3.IntegrityError, match="simulated_movie_points_failure"):
            sh_db.apply_short_reaction(cfg, uid, s2, 1)

        uconn = sqlite3.connect(str(udb))
        try:
            uconn.execute("DROP TRIGGER fail_movie_points_insert;")
            uconn.commit()
            assert uconn.execute(
                "SELECT COUNT(*) FROM Shorts_Reactions WHERE uid = ? AND shorts_id = ?", (uid, s2)
            ).fetchone()[0] == 0
            assert uconn.execute(
                "SELECT COUNT(*) FROM Shorts_Points WHERE uid = ? AND shorts_id = ?", (uid, s2)
            ).fetchone()[0] == 0
            assert uconn.execute(
                "SELECT COUNT(*) FROM Movie_Points WHERE movie_id = 2"
            ).fetchone()[0] == 0
        finally:
            uconn.close()
    finally:
        tc.__exit__(None, None, None)


def test_stage3a_multi_user_multi_short_movie_isolation_and_public_points(shorts_env):
    mdb = shorts_env["movies_db"]
    s1_m1 = _seed_short(mdb, 1, "/media/shorts/1_1.mp4", "2026-01-01T00:00:01.000000Z")
    s2_m1 = _seed_short(mdb, 1, "/media/shorts/1_2.mp4", "2026-01-01T00:00:02.000000Z")
    s1_m2 = _seed_short(mdb, 2, "/media/shorts/2_1.mp4", "2026-01-01T00:00:03.000000Z")

    tc1 = _register_login_client("agg_u1")
    tc2 = _register_login_client("agg_u2")
    try:
        # Фильм 1: u1 лайкает s1_m1 (+2) и s2_m1 (+2) -> 4; u2 дизлайкает s1_m1 (-2) -> итог 2
        assert tc1.put(f"/api/user/shorts/{s1_m1}/reaction", json={"reaction": 1}).json()["movie_points"] == 2
        assert tc1.put(f"/api/user/shorts/{s2_m1}/reaction", json={"reaction": 1}).json()["movie_points"] == 4
        r_u2 = tc2.put(f"/api/user/shorts/{s1_m1}/reaction", json={"reaction": -1}).json()
        assert r_u2["movie_points"] == 2
        assert r_u2["likes"] == 1 and r_u2["dislikes"] == 1

        # Фильм 2: оба дизлайкают -> -4 (изолирован от фильма 1)
        assert tc1.put(f"/api/user/shorts/{s1_m2}/reaction", json={"reaction": -1}).json()["movie_points"] == -2
        assert tc2.put(f"/api/user/shorts/{s1_m2}/reaction", json={"reaction": -1}).json()["movie_points"] == -4

        # Гость видит GET /api/movies/{id}/points, 404 для несуществующего фильма, и movie_points в ленте
        with TestClient(app) as tc_guest:
            p1 = tc_guest.get("/api/movies/1/points")
            assert p1.status_code == 200
            assert p1.json() == {"movie_id": 1, "points": 2}

            p2 = tc_guest.get("/api/movies/2/points")
            assert p2.status_code == 200
            assert p2.json() == {"movie_id": 2, "points": -4}

            p3 = tc_guest.get("/api/movies/3/points")
            assert p3.status_code == 200
            assert p3.json() == {"movie_id": 3, "points": 0}

            p_nf = tc_guest.get("/api/movies/9999/points")
            assert p_nf.status_code == 404
            assert p_nf.json()["detail"]["code"] == "movie_not_found"

            guest_feed = tc_guest.get("/api/shorts/feed?seed=5&limit=10").json()["items"]
            user1_feed = tc1.get("/api/shorts/feed?seed=5&limit=10").json()["items"]
            assert [i["movie_points"] for i in guest_feed] == [i["movie_points"] for i in user1_feed]
    finally:
        tc1.__exit__(None, None, None)
        tc2.__exit__(None, None, None)


def test_stage3_save_limit_500_lazy_cleanup_and_share(shorts_env, monkeypatch):
    mdb = shorts_env["movies_db"]
    udb = shorts_env["users_db"]
    s1 = _seed_short(mdb, 1, "/media/shorts/1_1.mp4", "2026-01-01T00:00:01.000000Z")
    s2 = _seed_short(mdb, 2, "/media/shorts/2_1.mp4", "2026-01-01T00:00:02.000000Z")
    s3 = _seed_short(mdb, 3, "/media/shorts/3_1.mp4", "2026-01-01T00:00:03.000000Z")

    tc1 = _register_login_client("save_u1")
    tc2 = _register_login_client("save_u2")
    try:
        uid1 = _get_uid(udb, "save_u1")

        # Идемпотентное сохранение и снятие
        assert tc1.put(f"/api/user/shorts/{s1}/save").json() == {"shorts_id": s1, "is_saved": True}
        assert tc1.put(f"/api/user/shorts/{s1}/save").json() == {"shorts_id": s1, "is_saved": True}
        time.sleep(0.01)
        assert tc1.put(f"/api/user/shorts/{s2}/save").json() == {"shorts_id": s2, "is_saved": True}

        # Сортировка по added_at DESC + ids
        saved_page = tc1.get("/api/user/shorts/saved?limit=10&offset=0").json()
        assert [i["shorts_id"] for i in saved_page["items"]] == [s2, s1]
        assert saved_page["has_more"] is False
        assert tc1.get("/api/user/shorts/saved/ids").json()["ids"] == [s2, s1]

        # Изоляция пользователей: u2 не видит сохранения u1
        assert tc2.get("/api/user/shorts/saved/ids").json()["ids"] == []
        assert tc2.get("/api/user/shorts/saved").json()["items"] == []

        # Удаление одного шорта напрямую из cinema.db -> лениво удаляется из Shorts_Saved при чтении
        mconn = sqlite3.connect(str(mdb))
        try:
            mconn.execute("DELETE FROM Shorts WHERE shorts_id = ?", (s2,))
            mconn.commit()
        finally:
            mconn.close()

        saved_after = tc1.get("/api/user/shorts/saved").json()
        assert [i["shorts_id"] for i in saved_after["items"]] == [s1]
        assert tc1.get("/api/user/shorts/saved/ids").json()["ids"] == [s1]

        # Удаление из сохранённых (и повторное без ошибки)
        assert tc1.delete(f"/api/user/shorts/{s1}/save").json() == {"shorts_id": s1, "is_saved": False}
        assert tc1.delete(f"/api/user/shorts/{s1}/save").json() == {"shorts_id": s1, "is_saved": False}

        # Лимит 500 сохранённых -> 409 limit_reached
        uconn = sqlite3.connect(str(udb))
        try:
            rows = [
                (uid1, 10_000 + i, f"2026-01-01T00:00:00.{i:06d}Z")
                for i in range(500)
            ]
            uconn.executemany(
                "INSERT INTO Shorts_Saved (uid, shorts_id, added_at) VALUES (?, ?, ?)",
                rows,
            )
            uconn.commit()
        finally:
            uconn.close()

        over = tc1.put(f"/api/user/shorts/{s3}/save")
        assert over.status_code == 409
        assert over.json()["detail"]["code"] == "limit_reached"

        # Шеринг: дефолт, кастом, игнорирование Host/X-Forwarded-Host
        sh1 = tc1.post(
            f"/api/user/shorts/{s3}/share",
            headers={"Host": "evil.example.com", "X-Forwarded-Host": "evil2.example.com"},
        )
        assert sh1.status_code == 200
        assert sh1.json() == {"url": f"/shorts.html?id={s3}"}

        monkeypatch.setenv("SHORTS_SHARE_PATH_TEMPLATE", "/watch-short/{id}")
        monkeypatch.setenv("PUBLIC_BASE_URL", "https://cinema.example.org/")
        sh2 = tc1.post(
            f"/api/user/shorts/{s3}/share",
            headers={"Host": "attacker.local"},
        )
        assert sh2.status_code == 200
        assert sh2.json() == {"url": f"https://cinema.example.org/watch-short/{s3}"}
    finally:
        tc1.__exit__(None, None, None)
        tc2.__exit__(None, None, None)


def test_stage3_guest_401_csrf_403_and_user_delete_cascade(shorts_env):
    mdb = shorts_env["movies_db"]
    udb = shorts_env["users_db"]
    s1 = _seed_short(mdb, 1, "/media/shorts/1_1.mp4", "2026-01-01T00:00:01.000000Z")
    s2 = _seed_short(mdb, 1, "/media/shorts/1_2.mp4", "2026-01-01T00:00:02.000000Z")

    # 1. Гость получает 401 auth_required на защищённых ручках, но шеринг доступен без авторизации
    with TestClient(app) as tc_guest:
        for method, url, kwargs in [
            ("put", f"/api/user/shorts/{s1}/reaction", {"json": {"reaction": 1}}),
            ("delete", f"/api/user/shorts/{s1}/reaction", {}),
            ("put", f"/api/user/shorts/{s1}/save", {}),
            ("delete", f"/api/user/shorts/{s1}/save", {}),
            ("get", "/api/user/shorts/saved", {}),
            ("get", "/api/user/shorts/saved/ids", {}),
        ]:
            resp = getattr(tc_guest, method)(url, **kwargs)
            assert resp.status_code == 401, f"{method.upper()} {url} вернул {resp.status_code}"
            assert resp.json()["detail"]["code"] == "auth_required"

        # Шеринг шорта без авторизации: 200 для существующего, 404 для несуществующего, 403 на чужой Origin
        g_share = tc_guest.post(f"/api/user/shorts/{s1}/share")
        assert g_share.status_code == 200
        assert g_share.json() == {"url": f"/shorts.html?id={s1}"}

        g_share_nf = tc_guest.post("/api/user/shorts/999999/share")
        assert g_share_nf.status_code == 404
        assert g_share_nf.json()["detail"]["code"] == "short_not_found"

        g_share_csrf = tc_guest.post(
            f"/api/user/shorts/{s1}/share",
            headers={"Origin": "https://evil.site"},
        )
        assert g_share_csrf.status_code == 403
        assert g_share_csrf.json()["detail"]["code"] == "csrf_failed"

    # 2. CSRF 403 на чужой Origin и каскадное удаление пользователя с пересчётом Movie_Points
    tc1 = _register_login_client("casc_u1")
    tc2 = _register_login_client("casc_u2")
    try:
        uid1 = _get_uid(udb, "casc_u1")
        for method, url, kwargs in [
            ("put", f"/api/user/shorts/{s1}/reaction", {"json": {"reaction": 1}}),
            ("delete", f"/api/user/shorts/{s1}/reaction", {}),
            ("put", f"/api/user/shorts/{s1}/save", {}),
            ("delete", f"/api/user/shorts/{s1}/save", {}),
            ("post", f"/api/user/shorts/{s1}/share", {}),
        ]:
            resp = getattr(tc1, method)(url, headers={"Origin": "https://evil.site"}, **kwargs)
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "csrf_failed"

        # u1: s1(+2), s2(+1 после снятия); u2: s1(-2) -> Movie_Points(1) = +1
        tc1.put(f"/api/user/shorts/{s1}/reaction", json={"reaction": 1})
        tc1.put(f"/api/user/shorts/{s2}/reaction", json={"reaction": 1})
        tc1.delete(f"/api/user/shorts/{s2}/reaction")
        tc1.put(f"/api/user/shorts/{s1}/save")
        tc2.put(f"/api/user/shorts/{s1}/reaction", json={"reaction": -1})
        assert tc2.get("/api/movies/1/points").json()["points"] == 1

        # Удаляем u1 -> каскадно уходят реакции/сохранения/вклады u1, а его вклад (+3) вычитается из Movie_Points (1 -> -2)
        uconn = sqlite3.connect(str(udb))
        uconn.execute("PRAGMA foreign_keys = ON;")
        try:
            uconn.execute("DELETE FROM Users WHERE UID = ?", (uid1,))
            uconn.commit()
            assert uconn.execute("SELECT COUNT(*) FROM Shorts_Reactions WHERE uid = ?", (uid1,)).fetchone()[0] == 0
            assert uconn.execute("SELECT COUNT(*) FROM Shorts_Saved WHERE uid = ?", (uid1,)).fetchone()[0] == 0
            assert uconn.execute("SELECT COUNT(*) FROM Shorts_Points WHERE uid = ?", (uid1,)).fetchone()[0] == 0
        finally:
            uconn.close()

        assert tc2.get("/api/movies/1/points").json()["points"] == -2
    finally:
        tc1.__exit__(None, None, None)
        tc2.__exit__(None, None, None)


# ==============================================================================
# ЭТАП 4: АДМИНИСТРИРОВАНИЕ ШОРТОВ И СКРИПТ РЕГИСТРАЦИИ
# ==============================================================================

def _promote_to_admin(users_db: Path, username: str) -> None:
    conn = sqlite3.connect(str(users_db))
    try:
        conn.execute("UPDATE Users SET Role = 'Admin' WHERE Login = ?", (username,))
        conn.commit()
    finally:
        conn.close()


def test_stage4_admin_create_delete_permissions_and_cleanup(shorts_env):
    udb = shorts_env["users_db"]
    mdb = shorts_env["movies_db"]
    media_dir = shorts_env["media_dir"]

    f1 = _write_dummy_short_file(media_dir, "1_10.mp4")
    f2 = _write_dummy_short_file(media_dir, "1_11.webm")

    # 1. Гость -> 401 auth_required; обычный пользователь -> 403 forbidden
    with TestClient(app) as tc_guest:
        r_g1 = tc_guest.post("/api/admin/shorts", json={"movie_id": 1, "shorts_path": "/media/shorts/1_10.mp4"})
        assert r_g1.status_code == 401
        assert r_g1.json()["detail"]["code"] == "auth_required"
        r_g2 = tc_guest.delete("/api/admin/shorts/1")
        assert r_g2.status_code == 401
        assert r_g2.json()["detail"]["code"] == "auth_required"

    tc_user = _register_login_client("plain_user")
    tc_admin = _register_login_client("admin_user")
    try:
        _promote_to_admin(udb, "admin_user")

        r_u1 = tc_user.post("/api/admin/shorts", json={"movie_id": 1, "shorts_path": "/media/shorts/1_10.mp4"})
        assert r_u1.status_code == 403
        assert r_u1.json()["detail"]["code"] == "forbidden"
        r_u2 = tc_user.delete("/api/admin/shorts/1")
        assert r_u2.status_code == 403
        assert r_u2.json()["detail"]["code"] == "forbidden"

        # CSRF 403 на чужой Origin даже для админа
        r_csrf = tc_admin.post(
            "/api/admin/shorts",
            headers={"Origin": "https://evil.example"},
            json={"movie_id": 1, "shorts_path": "/media/shorts/1_10.mp4"},
        )
        assert r_csrf.status_code == 403
        assert r_csrf.json()["detail"]["code"] == "csrf_failed"

        # Предварительно прогреваем кэш ленты, чтобы проверить его инвалидацию после создания
        assert tc_user.get("/api/shorts/feed").json()["items"] == []

        # Создание шортов (.mp4 и .webm) админом
        c1 = tc_admin.post("/api/admin/shorts", json={"movie_id": 1, "shorts_path": "/media/shorts/1_10.mp4"})
        assert c1.status_code == 201
        s1 = c1.json()["shorts_id"]
        assert c1.json()["movie_id"] == 1
        assert c1.json()["video_url"] == "/media/shorts/1_10.mp4"

        c2 = tc_admin.post("/api/admin/shorts", json={"movie_id": 1, "shorts_path": "/media/shorts/1_11.webm"})
        assert c2.status_code == 201
        s2 = c2.json()["shorts_id"]

        # После создания лента сразу видит новые шорты (кэш инвалидирован)
        feed_ids = {item["shorts_id"] for item in tc_user.get("/api/shorts/feed").json()["items"]}
        assert feed_ids == {s1, s2}

        # Ошибки создания: дубликат пути (409), несуществующий файл (400), плохой путь (400), несуществующий фильм (404)
        dup = tc_admin.post("/api/admin/shorts", json={"movie_id": 1, "shorts_path": "/media/shorts/1_10.mp4"})
        assert dup.status_code == 409
        assert dup.json()["detail"]["code"] == "short_path_exists"

        no_file = tc_admin.post("/api/admin/shorts", json={"movie_id": 1, "shorts_path": "/media/shorts/absent.mp4"})
        assert no_file.status_code == 400
        assert no_file.json()["detail"]["code"] == "short_file_not_found"

        bad_path = tc_admin.post("/api/admin/shorts", json={"movie_id": 1, "shorts_path": "/media/shorts/../1_10.mp4"})
        assert bad_path.status_code == 400
        assert bad_path.json()["detail"]["code"] == "validation_error"

        no_movie = tc_admin.post("/api/admin/shorts", json={"movie_id": 9999, "shorts_path": "/media/shorts/1_10.mp4"})
        assert no_movie.status_code == 404
        assert no_movie.json()["detail"]["code"] == "movie_not_found"

        # Пользователи реагируют и сохраняют s1 и s2:
        # plain_user лайкает s1 (+2) и снимает (+1 остаток), лайкает s2 (+2)
        # admin_user дизлайкает s1 (-2)
        # Итог фильма 1: +1 + 2 - 2 = +1
        tc_user.put(f"/api/user/shorts/{s1}/reaction", json={"reaction": 1})
        tc_user.delete(f"/api/user/shorts/{s1}/reaction")
        tc_user.put(f"/api/user/shorts/{s1}/save")
        tc_user.put(f"/api/user/shorts/{s2}/reaction", json={"reaction": 1})
        tc_admin.put(f"/api/user/shorts/{s1}/reaction", json={"reaction": -1})
        assert tc_user.get("/api/movies/1/points").json()["points"] == 1

        # Удаление s1 админом: удаляет строку Shorts, чистит реакции, сохранения и вклады s1,
        # вычитает чистый вклад s1 (-1) из Movie_Points (1 - (-1) = 2, т.к. остаётся вклад s2=+2!),
        # и НЕ удаляет файл на диске.
        del_resp = tc_admin.delete(f"/api/admin/shorts/{s1}")
        assert del_resp.status_code == 200
        del_body = del_resp.json()
        assert del_body["deleted"] is True
        assert del_body["shorts_id"] == s1
        assert del_body["removed_reactions"] == 1
        assert del_body["removed_saved"] == 1
        assert del_body["removed_contributions"] == 2
        assert del_body["points_subtracted"] == -1

        assert f1.is_file() and f2.is_file()
        assert tc_user.get("/api/movies/1/points").json()["points"] == 2
        assert tc_user.get(f"/api/shorts/{s1}").status_code == 404

        uconn = sqlite3.connect(str(udb))
        try:
            assert uconn.execute("SELECT COUNT(*) FROM Shorts_Reactions WHERE shorts_id = ?", (s1,)).fetchone()[0] == 0
            assert uconn.execute("SELECT COUNT(*) FROM Shorts_Saved WHERE shorts_id = ?", (s1,)).fetchone()[0] == 0
            assert uconn.execute("SELECT COUNT(*) FROM Shorts_Points WHERE shorts_id = ?", (s1,)).fetchone()[0] == 0
            assert uconn.execute("SELECT COUNT(*) FROM Shorts_Points WHERE shorts_id = ?", (s2,)).fetchone()[0] == 1
        finally:
            uconn.close()

        # Повторное удаление -> 404 short_not_found
        del_again = tc_admin.delete(f"/api/admin/shorts/{s1}")
        assert del_again.status_code == 404
        assert del_again.json()["detail"]["code"] == "short_not_found"
        assert mdb.is_file()
    finally:
        tc_user.__exit__(None, None, None)
        tc_admin.__exit__(None, None, None)


def test_stage4_register_shorts_script_idempotent(shorts_env):
    from scripts.register_shorts import register_shorts_from_directory

    media_dir = shorts_env["media_dir"]
    mdb = shorts_env["movies_db"]

    _write_dummy_short_file(media_dir, "1_1.mp4")
    _write_dummy_short_file(media_dir, "2_1.mp4")
    _write_dummy_short_file(media_dir, "999_1.mp4")  # несуществующий фильм
    _write_dummy_short_file(media_dir, "badname.mp4")  # не по шаблону

    rep1 = register_shorts_from_directory(media_dir=media_dir, movies_db_path=mdb)
    assert rep1["scanned"] == 4
    assert rep1["registered"] == 2
    assert rep1["skipped_existing"] == 0
    assert rep1["skipped_invalid_name"] == 1
    assert rep1["skipped_missing_movie"] == 1
    assert rep1["registered_paths"] == ["/media/shorts/1_1.mp4", "/media/shorts/2_1.mp4"]

    # Повторный запуск полностью идемпотентен
    rep2 = register_shorts_from_directory(media_dir=media_dir, movies_db_path=mdb)
    assert rep2["registered"] == 0
    assert rep2["skipped_existing"] == 2
    assert rep2["skipped_invalid_name"] == 1
    assert rep2["skipped_missing_movie"] == 1


# ==============================================================================
# ЭТАП 5: NGINX ДИРЕКТИВЫ ДЛЯ ШОРТОВ
# ==============================================================================

def test_stage5_nginx_shorts_directives():
    conf = Path("deploy/nginx.conf").read_text(encoding="utf-8")
    assert "zone=shorts_feed_limit:10m" in conf
    assert "zone=shorts_reaction_limit:10m" in conf
    assert "zone=shorts_save_limit:10m" in conf
    assert "zone=conn_per_ip_shorts:10m" in conf
    assert "location = /api/shorts/feed" in conf
    assert "location ~ ^/api/user/shorts/[^/]+/reaction$" in conf
    assert "location ~ ^/api/user/shorts/[^/]+/save$" in conf
    assert "location ^~ /media/shorts/" in conf
    assert "limit_conn conn_per_ip_shorts" in conf
    assert "error_page 429 = @auth_rate_limited;" in conf
    # На /media/shorts/ нет auth_request
    shorts_media_block = conf.split("location ^~ /media/shorts/", 1)[1].split("location ^~ /media/", 1)[0]
    assert "auth_request" not in shorts_media_block
    assert "mp4;" in shorts_media_block
    # В самой папке media/shorts/ не лежат полные фильмы из media/video/
    video_dir = Path("media/video")
    shorts_dir = Path("media/shorts")
    if video_dir.is_dir() and shorts_dir.is_dir():
        video_names = {p.name for p in video_dir.iterdir() if p.is_file()}
        short_names = {p.name for p in shorts_dir.iterdir() if p.is_file()}
        assert video_names.isdisjoint(short_names)
    assert "location = /shorts.html" in conf


# ==============================================================================
# ЭТАП 6: ПОСТЕР/ОПИСАНИЕ В КАРТОЧКЕ + ВЫГРУЗКА ШОРТСОВ В MANAGE_DB.PY (МОНОЛИТНЫЙ MP4 + PNR)
# ==============================================================================

def _generate_test_video(dst: Path, *, fmt: str = "mp4", codec: str = "libx264", options: dict | None = None) -> Path:
    import av
    from fractions import Fraction

    dst.parent.mkdir(parents=True, exist_ok=True)
    container = av.open(str(dst), mode="w", format=fmt, options=options or {})
    stream = container.add_stream(codec, rate=Fraction(24, 1))
    stream.width = 144
    stream.height = 256
    stream.pix_fmt = "yuv420p"
    for i in range(12):
        frame = av.VideoFrame(144, 256, "yuv420p")
        frame.pts = i
        frame.time_base = Fraction(1, 24)
        for pkt in stream.encode(frame):
            container.mux(pkt)
    for pkt in stream.encode(None):
        container.mux(pkt)
    container.close()
    return dst


def test_stage6_manage_db_upload_short_by_pnr_monolithic_mp4(shorts_env):
    from manage_db import upload_short_for_pnr
    from scripts.remux_to_monolithic import is_fragmented_mp4

    tmp = shorts_env["tmp_path"]
    media_dir = shorts_env["media_dir"]

    # Узнаём PNR первого фильма из cinema.db
    with sqlite3.connect(str(shorts_env["movies_db"])) as mconn:
        movie_id, pnr, title, poster_url, desc = mconn.execute(
            "SELECT id, pnr, title, poster_url, description FROM movies WHERE id = 1"
        ).fetchone()

    # 1. Создаём фрагментированный fMP4 (moof/mdat) — проверяем, что он действительно фрагментированный
    fmp4_src = _generate_test_video(
        tmp / "raw_frag.mp4",
        fmt="mp4",
        codec="libx264",
        options={"movflags": "frag_keyframe+empty_moov"},
    )
    assert is_fragmented_mp4(fmp4_src)[0] is True

    # Выгружаем по PNR (в нижнем регистре — должен нормализоваться)
    card1 = upload_short_for_pnr(pnr.lower(), fmp4_src, media_dir=media_dir)
    assert card1["movie_id"] == movie_id
    assert card1["movie_pnr"] == pnr
    assert card1["movie_title"] == title
    assert card1["movie_poster_url"] == poster_url
    assert card1["movie_description"] == desc
    assert card1["video_url"] == f"/media/shorts/{movie_id}_1.mp4"

    dest1 = media_dir / "shorts" / f"{movie_id}_1.mp4"
    assert dest1.is_file()
    # Итоговый файл обязан быть монолитным faststart MP4
    assert is_fragmented_mp4(dest1) == (False, True)

    # 2. Создаём не-MP4 файл с кодеком mpeg4 в контейнере matroska — должен перекодироваться в монолитный H.264 MP4
    mkv_src = _generate_test_video(tmp / "raw_clip.mkv", fmt="matroska", codec="mpeg4")
    card2 = upload_short_for_pnr(pnr, mkv_src, media_dir=media_dir)
    assert card2["video_url"] == f"/media/shorts/{movie_id}_2.mp4"

    dest2 = media_dir / "shorts" / f"{movie_id}_2.mp4"
    assert dest2.is_file()
    assert is_fragmented_mp4(dest2) == (False, True)

    # 3. Неизвестный PNR отклоняется с LookupError
    with pytest.raises(LookupError):
        upload_short_for_pnr("ZZZZZZ", fmp4_src, media_dir=media_dir)

    # 4. Выгруженные шорты сразу отдаются через GET /api/shorts/feed с постером и описанием
    with TestClient(app) as tc:
        r = tc.get("/api/shorts/feed", params={"limit": 10})
        assert r.status_code == 200
        items = r.json()["items"]
        assert len(items) == 2
        assert {it["shorts_id"] for it in items} == {card1["shorts_id"], card2["shorts_id"]}
        for it in items:
            assert it["movie_pnr"] == pnr
            assert it["movie_poster_url"] == poster_url
            assert it["movie_description"] == desc


def test_stage7_shorts_history_independent_clear_and_pagination(shorts_env):
    """История просмотров Shorts записывается, пагинируется и очищается полностью независимо от истории фильмов."""
    origin = {"Origin": "http://localhost:8080"}
    movies_db = shorts_env["movies_db"]
    media_dir = shorts_env["media_dir"]
    for name in ("h1.mp4", "h2.mp4", "h3.mp4"):
        (media_dir / "shorts" / name).write_bytes(b"\x00\x00\x00\x18ftypmp42")
    s1 = _seed_short(movies_db, 1, "/media/shorts/h1.mp4", "2026-01-01T10:00:00Z")
    s2 = _seed_short(movies_db, 2, "/media/shorts/h2.mp4", "2026-01-01T10:01:00Z")
    s3 = _seed_short(movies_db, 3, "/media/shorts/h3.mp4", "2026-01-01T10:02:00Z")
    movie_id = 1

    # 1. Гость получает 401 на всех ручках истории шортов
    with TestClient(app) as guest:
        assert guest.get("/api/user/shorts/history").status_code == 401
        assert guest.put(f"/api/user/shorts/{s1}/history", headers=origin).status_code == 401
        assert guest.delete(f"/api/user/shorts/{s1}/history", headers=origin).status_code == 401
        assert guest.delete("/api/user/shorts/history", headers=origin).status_code == 401

    tc = _register_login_client("shorts_hist_user")
    try:
        # 2. Записываем фильм в обычную историю фильмов
        r_prog = tc.post(
            "/api/user/progress",
            json={"movie_id": movie_id, "position": 120},
            headers=origin,
        )
        assert r_prog.status_code == 200

        # 3. Записываем просмотры шортов s1 -> s2 -> s3, затем повторно s1 (должен подняться в начало)
        for sid in (s1, s2, s3):
            r = tc.put(f"/api/user/shorts/{sid}/history", headers=origin)
            assert r.status_code == 200
            assert r.json()["shorts_id"] == sid
            assert r.json()["watched_at"]

        r_bump = tc.put(f"/api/user/shorts/{s1}/history", headers=origin)
        assert r_bump.status_code == 200

        # 4. Проверяем порядок (watched_at DESC) и пагинацию
        r_page1 = tc.get("/api/user/shorts/history", params={"limit": 2, "offset": 0})
        assert r_page1.status_code == 200
        body1 = r_page1.json()
        assert body1["has_more"] is True
        assert [it["shorts_id"] for it in body1["items"]] == [s1, s3]
        assert body1["items"][0]["watched_at"]

        r_page2 = tc.get("/api/user/shorts/history", params={"limit": 2, "offset": 2})
        assert r_page2.status_code == 200
        body2 = r_page2.json()
        assert body2["has_more"] is False
        assert [it["shorts_id"] for it in body2["items"]] == [s2]

        # 5. Удаляем один шорт из истории
        r_rm_one = tc.delete(f"/api/user/shorts/{s3}/history", headers=origin)
        assert r_rm_one.status_code == 200
        assert r_rm_one.json()["removed"] == 1

        r_after_one = tc.get("/api/user/shorts/history")
        assert [it["shorts_id"] for it in r_after_one.json()["items"]] == [s1, s2]

        # 6. Очищаем ТОЛЬКО историю шортов — история фильмов должна остаться нетронутой!
        r_clear_shorts = tc.delete("/api/user/shorts/history", headers=origin)
        assert r_clear_shorts.status_code == 200
        assert r_clear_shorts.json()["removed"] == 2
        assert tc.get("/api/user/shorts/history").json()["items"] == []

        r_movie_hist = tc.get("/api/user/history")
        assert r_movie_hist.status_code == 200
        assert [it["id"] for it in r_movie_hist.json()["items"]] == [movie_id]

        # 7. И наоборот: записываем s1 в историю шортов, очищаем историю фильмов — история шортов цела!
        assert tc.put(f"/api/user/shorts/{s1}/history", headers=origin).status_code == 200
        assert tc.delete("/api/user/history", headers=origin).status_code == 200
        assert tc.get("/api/user/history").json()["items"] == []
        assert [it["shorts_id"] for it in tc.get("/api/user/shorts/history").json()["items"]] == [s1]
    finally:
        tc.__exit__(None, None, None)


"""Автотесты модуля user_data (прогресс, история, избранное, смотреть позже, импорт, защита)."""

from __future__ import annotations

import logging
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from auth.config import get_settings, reset_settings_cache
from backend.main import app
from user_data import db as ud_db
from user_data.router import reset_user_data_log_limiter

TEST_SECRET = "super-secret-jwt-key-for-tests-minimum-32-chars!"


def _create_movies_db(db_path: Path, count: int = 5) -> None:
    conn = sqlite3.connect(str(db_path))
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
    # 1: duration_sec=100 (проверка 90% порога)
    # 2: duration_sec=1000 (проверка 899 vs 900)
    # 3: duration_sec=NULL (проверка фильма без duration_sec)
    # 4..count: duration_sec=3600
    for idx in range(1, count + 1):
        if idx == 1:
            dur_sec = 100
        elif idx == 2:
            dur_sec = 1000
        elif idx == 3:
            dur_sec = None
        else:
            dur_sec = 3600
        pnr = f"M{idx:05d}".replace("0", "B").replace("1", "C").replace("2", "D").replace("3", "F").replace("4", "G").replace("5", "H").replace("6", "J").replace("7", "K").replace("8", "L").replace("9", "M")
        pnr = pnr[:6].ljust(6, "Z")
        rows.append(
            (
                idx,
                pnr,
                f"Фильм {idx}",
                f"Описание фильма {idx}",
                "1 ч 00 мин",
                dur_sec,
                "FHD",
                f"/media/posters/{pnr}_poster.webp",
                f"/media/banners/{pnr}_desktop.webp",
                f"/media/banners/{pnr}_mobile.webp",
                f"/movie/video/{pnr}.mp4",
                "none",
                "1",
                8.1,
                2024,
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


@pytest.fixture()
def ud_env(tmp_path, monkeypatch):
    users_db = tmp_path / "users.db"
    movies_db = tmp_path / "cinema.db"
    _create_movies_db(movies_db, count=20)

    monkeypatch.setenv("JWT_SECRET_KEY", TEST_SECRET)
    monkeypatch.delenv("JWT_SECRET_KEY_PREVIOUS", raising=False)
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("COOKIE_SAMESITE", "lax")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080")
    monkeypatch.setenv("USERS_DB_PATH", str(users_db))
    monkeypatch.setenv("MOVIES_DB_PATH", str(movies_db))
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    monkeypatch.setenv("DEBUG", "true")
    monkeypatch.setenv("REG_IP_PER_MINUTE_LIMIT", "50")
    monkeypatch.setenv("REG_IP_DAILY_LIMIT", "100")
    reset_settings_cache()
    reset_user_data_log_limiter()
    yield {"users_db": users_db, "movies_db": movies_db}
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
    row = conn.execute("SELECT UID FROM Users WHERE Login = ?", (username,)).fetchone()
    conn.close()
    assert row is not None
    return row["UID"]


# ==============================================================================
# 1. ГОСТЬ (401), CSRF (403) И ИЗОЛЯЦИЯ ПОЛЬЗОВАТЕЛЕЙ
# ==============================================================================

def test_guest_401_and_csrf_403_on_state_changing_endpoints(ud_env):
    with TestClient(app) as guest:
        for method, path, kwargs in [
            ("GET", "/api/user/progress/1", {}),
            ("POST", "/api/user/progress", {"json": {"movie_id": 1, "position": 10}}),
            ("GET", "/api/user/history", {}),
            ("DELETE", "/api/user/history/1", {}),
            ("DELETE", "/api/user/history", {}),
            ("GET", "/api/user/favorites", {}),
            ("GET", "/api/user/favorites/ids", {}),
            ("PUT", "/api/user/favorites/1", {}),
            ("DELETE", "/api/user/favorites/1", {}),
            ("GET", "/api/user/watch-later", {}),
            ("GET", "/api/user/watch-later/ids", {}),
            ("PUT", "/api/user/watch-later/1", {}),
            ("DELETE", "/api/user/watch-later/1", {}),
            ("POST", "/api/user/import", {"json": {}}),
        ]:
            res = guest.request(method, path, **kwargs)
            assert res.status_code == 401, f"Expected 401 for guest {method} {path}, got {res.status_code}"
            assert res.json()["detail"]["code"] == "auth_required"

    tc = _register_login_client("csrf_ud_user")
    try:
        evil = {"Origin": "https://evil.example"}
        for method, path, kwargs in [
            ("POST", "/api/user/progress", {"json": {"movie_id": 1, "position": 10}}),
            ("DELETE", "/api/user/history/1", {}),
            ("DELETE", "/api/user/history", {}),
            ("PUT", "/api/user/favorites/1", {}),
            ("DELETE", "/api/user/favorites/1", {}),
            ("PUT", "/api/user/watch-later/1", {}),
            ("DELETE", "/api/user/watch-later/1", {}),
            ("POST", "/api/user/import", {"json": {}}),
        ]:
            res = tc.request(method, path, headers=evil, **kwargs)
            assert res.status_code == 403, f"Expected 403 csrf_failed on {method} {path}, got {res.status_code}"
            assert res.json()["detail"]["code"] == "csrf_failed"
    finally:
        tc.__exit__(None, None, None)


def test_user_isolation(ud_env):
    tc_a = _register_login_client("user_alpha")
    tc_b = _register_login_client("user_beta")
    try:
        assert tc_a.post("/api/user/progress", json={"movie_id": 1, "position": 45}).status_code == 200
        assert tc_a.put("/api/user/favorites/1").status_code == 200
        assert tc_a.put("/api/user/watch-later/2").status_code == 200

        # Пользователь B ничего из этого не видит
        assert tc_b.get("/api/user/progress/1").json()["position"] == 0
        assert tc_b.get("/api/user/progress/1").json()["finished"] is False
        assert tc_b.get("/api/user/history").json()["items"] == []
        assert tc_b.get("/api/user/favorites/ids").json()["ids"] == []
        assert tc_b.get("/api/user/favorites").json()["items"] == []
        assert tc_b.get("/api/user/watch-later/ids").json()["ids"] == []
        assert tc_b.get("/api/user/watch-later").json()["items"] == []

        # Удаление у B не затрагивает данные A
        assert tc_b.delete("/api/user/favorites/1").status_code == 200
        assert tc_b.delete("/api/user/history").status_code == 200
        assert tc_a.get("/api/user/favorites/ids").json()["ids"] == [1]
        assert tc_a.get("/api/user/progress/1").json()["position"] == 45
    finally:
        tc_a.__exit__(None, None, None)
        tc_b.__exit__(None, None, None)


# ==============================================================================
# 2. ПРОГРЕСС: UPSERT, ВАЛИДАЦИЯ, ПОРОГИ FINISHED, РАВНОЕ ЗНАЧЕНИЕ, БЕЗ DURATION_SEC
# ==============================================================================

def test_progress_upsert_validation_finished_and_no_equal_write(ud_env, monkeypatch):
    tc = _register_login_client("prog_user")
    try:
        # Запись отсутствует -> {position: 0, finished: false}
        r0 = tc.get("/api/user/progress/1")
        assert r0.status_code == 200
        assert r0.json()["position"] == 0
        assert r0.json()["finished"] is False

        # Валидация: отрицательное, больше duration_sec, строка, булево, дробное, extra, несуществующий фильм
        for bad_payload in [
            {"movie_id": 1, "position": -1},
            {"movie_id": 1, "position": 101},  # duration_sec=100
            {"movie_id": 1, "position": "50"},
            {"movie_id": 1, "position": True},
            {"movie_id": 1, "position": False},
            {"movie_id": 1, "position": 50.0},
            {"movie_id": 1, "position": 50.5},
            {"movie_id": 1, "position": 50, "updated_at": "2020-01-01T00:00:00Z"},
            {"movie_id": 1, "position": 50, "uid": "spoofed"},
            {"movie_id": "1", "position": 50},
            {"movie_id": True, "position": 50},
        ]:
            r_bad = tc.post("/api/user/progress", json=bad_payload)
            assert r_bad.status_code == 400, f"Expected 400 for {bad_payload}, got {r_bad.status_code}"
            assert r_bad.json()["detail"]["code"] == "validation_error"

        r_missing = tc.post("/api/user/progress", json={"movie_id": 99999, "position": 10})
        assert r_missing.status_code == 404
        assert r_missing.json()["detail"]["code"] == "movie_not_found"

        # В БД ничего не записалось после невалидных попыток
        assert tc.get("/api/user/history").json()["items"] == []

        # Порог Finished: чуть ниже 90% (89 из 100 -> False; 899 из 1000 -> False)
        r_89 = tc.post("/api/user/progress", json={"movie_id": 1, "position": 89})
        assert r_89.status_code == 200
        assert r_89.json()["position"] == 89
        assert r_89.json()["finished"] is False

        r_899 = tc.post("/api/user/progress", json={"movie_id": 2, "position": 899})
        assert r_899.status_code == 200
        assert r_899.json()["finished"] is False

        # Ровно 90% (90 из 100 -> True; 900 из 1000 -> True)
        r_90 = tc.post("/api/user/progress", json={"movie_id": 1, "position": 90})
        assert r_90.status_code == 200
        assert r_90.json()["position"] == 90
        assert r_90.json()["finished"] is True
        ts_at_90 = r_90.json()["updated_at"]

        r_900 = tc.post("/api/user/progress", json={"movie_id": 2, "position": 900})
        assert r_900.status_code == 200
        assert r_900.json()["finished"] is True

        # Повторное равное значение (90) НЕ пишет в БД (Updated_At и не вызывается _trim / commit)
        time.sleep(0.02)
        trim_calls = {"cnt": 0}
        orig_trim = ud_db._trim_history_excess

        def spy_trim(*args, **kwargs):
            trim_calls["cnt"] += 1
            return orig_trim(*args, **kwargs)

        monkeypatch.setattr(ud_db, "_trim_history_excess", spy_trim)
        r_eq = tc.post("/api/user/progress", json={"movie_id": 1, "position": 90})
        assert r_eq.status_code == 200
        assert r_eq.json()["updated_at"] == ts_at_90
        assert trim_calls["cnt"] == 0
        monkeypatch.undo()

        # Перемотка назад (UPSERT перезаписывает на 20, Finished пересчитывается на False!)
        r_rewind = tc.post("/api/user/progress", json={"movie_id": 1, "position": 20})
        assert r_rewind.status_code == 200
        assert r_rewind.json()["position"] == 20
        assert r_rewind.json()["finished"] is False

        # Фильм без duration_sec (id=3): верхний предел 86400, Finished всегда False
        r_nodur_ok = tc.post("/api/user/progress", json={"movie_id": 3, "position": 86400})
        assert r_nodur_ok.status_code == 200
        assert r_nodur_ok.json()["position"] == 86400
        assert r_nodur_ok.json()["finished"] is False

        r_nodur_over = tc.post("/api/user/progress", json={"movie_id": 3, "position": 86401})
        assert r_nodur_over.status_code == 400
        assert r_nodur_over.json()["detail"]["code"] == "validation_error"
    finally:
        tc.__exit__(None, None, None)


# ==============================================================================
# 3. ИЗБРАННОЕ, СМОТРЕТЬ ПОЗЖЕ, ЛИМИТЫ 500 И 1000, ПАГИНАЦИЯ, ОЧИСТКА УДАЛЁННЫХ
# ==============================================================================

def test_favorites_watch_later_idempotent_and_pagination_limit(ud_env, monkeypatch):
    tc = _register_login_client("lists_user")
    try:
        # Пагинация с limit > 50 отклоняется
        for ep in ("/api/user/favorites", "/api/user/watch-later", "/api/user/history"):
            r_bad = tc.get(f"{ep}?limit=51")
            assert r_bad.status_code == 400
            assert r_bad.json()["detail"]["code"] == "validation_error"

        # Идемпотентное добавление в избранное и смотреть позже
        assert tc.put("/api/user/favorites/1").status_code == 200
        assert tc.put("/api/user/favorites/1").status_code == 200
        assert tc.put("/api/user/favorites/2").status_code == 200
        assert tc.get("/api/user/favorites/ids").json()["ids"] == [2, 1]

        assert tc.put("/api/user/watch-later/3").status_code == 200
        assert tc.put("/api/user/watch-later/3").status_code == 200
        assert tc.get("/api/user/watch-later/ids").json()["ids"] == [3]

        # Замеряем, что _fetch_movies_by_ids вызывается 1 раз на страницу (одним IN запросом, не по одному)
        fetch_calls = []
        orig_fetch = ud_db._fetch_movies_by_ids

        def spy_fetch(settings, movie_ids):
            fetch_calls.append(list(movie_ids))
            return orig_fetch(settings, movie_ids)

        monkeypatch.setattr(ud_db, "_fetch_movies_by_ids", spy_fetch)
        page1 = tc.get("/api/user/favorites?limit=1&offset=0").json()
        assert len(page1["items"]) == 1
        assert page1["items"][0]["id"] == 2
        assert page1["has_more"] is True
        assert len(fetch_calls) == 1
        monkeypatch.undo()

        # Удаление фильма из каталога cinema.db -> пропускается в выдаче и удаляется из таблицы
        mconn = sqlite3.connect(str(ud_env["movies_db"]))
        mconn.execute("DELETE FROM movies WHERE id = 2")
        mconn.commit()
        mconn.close()

        page_after_del = tc.get("/api/user/favorites?limit=10&offset=0").json()
        assert [it["id"] for it in page_after_del["items"]] == [1]
        assert page_after_del["has_more"] is False

        uconn = sqlite3.connect(str(ud_env["users_db"]))
        cnt = uconn.execute("SELECT COUNT(*) FROM Favorites_Link WHERE movie_id = 2").fetchone()[0]
        uconn.close()
        assert cnt == 0
    finally:
        tc.__exit__(None, None, None)


def test_limits_500_and_1000(ud_env):
    # Создаём 1005 фильмов во временной movies.db для честной проверки лимитов 500 и 1000
    mconn = sqlite3.connect(str(ud_env["movies_db"]))
    existing_max = mconn.execute("SELECT MAX(id) FROM movies").fetchone()[0] or 0
    extra = [
        (
            i,
            f"X{i:05d}"[:6],
            f"Film {i}",
            "Desc",
            "1 ч",
            3600,
            "FHD",
            "/p.jpg",
            "/b.jpg",
            "/m.jpg",
            f"/movie/video/{i}.mp4",
            "none",
            "1",
        )
        for i in range(existing_max + 1, 1006)
    ]
    mconn.executemany(
        """
        INSERT INTO movies (
            id, pnr, title, description, duration, duration_sec, quality,
            poster_url, banner, mobile_poster, movie_page_url, category_tag, category_ids
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        extra,
    )
    mconn.commit()
    mconn.close()

    tc = _register_login_client("limit_user")
    try:
        uid = _get_uid(ud_env["users_db"], "limit_user")
        uconn = sqlite3.connect(str(ud_env["users_db"]))
        base_dt = datetime(2025, 1, 1, tzinfo=timezone.utc)

        # Заполняем 500 записей в Favorites_Link и Watch_Later
        uconn.executemany(
            "INSERT INTO Favorites_Link (UID, movie_id, Added_At) VALUES (?, ?, ?)",
            [(uid, i, ud_db.to_utc_iso(base_dt + timedelta(seconds=i))) for i in range(1, 501)],
        )
        uconn.executemany(
            "INSERT INTO Watch_Later (UID, movie_id, Added_At) VALUES (?, ?, ?)",
            [(uid, i, ud_db.to_utc_iso(base_dt + timedelta(seconds=i))) for i in range(1, 501)],
        )
        # Заполняем 1000 записей в History (movie_id=1 самый старый)
        uconn.executemany(
            "INSERT INTO History (UID, movie_id, Time_code, Updated_At, Finished) VALUES (?, ?, ?, ?, ?)",
            [(uid, i, 100, ud_db.to_utc_iso(base_dt + timedelta(seconds=i)), 0) for i in range(1, 1001)],
        )
        uconn.commit()
        uconn.close()

        # Повторное добавление уже существующего (1) при 500 -> идемпотентно 200!
        assert tc.put("/api/user/favorites/1").status_code == 200
        assert tc.put("/api/user/watch-later/1").status_code == 200

        # 501-й новый -> 409 limit_reached
        r_fav_over = tc.put("/api/user/favorites/501")
        assert r_fav_over.status_code == 409
        assert r_fav_over.json()["detail"]["code"] == "limit_reached"

        r_wl_over = tc.put("/api/user/watch-later/501")
        assert r_wl_over.status_code == 409
        assert r_wl_over.json()["detail"]["code"] == "limit_reached"

        # 1001-й в History -> сохраняется, а самый старый (movie_id=1) удаляется!
        r_hist_1001 = tc.post("/api/user/progress", json={"movie_id": 1001, "position": 123})
        assert r_hist_1001.status_code == 200

        uconn = sqlite3.connect(str(ud_env["users_db"]))
        cnt_hist = uconn.execute("SELECT COUNT(*) FROM History WHERE UID = ?", (uid,)).fetchone()[0]
        oldest_exists = uconn.execute(
            "SELECT 1 FROM History WHERE UID = ? AND movie_id = 1", (uid,)
        ).fetchone()
        newest_exists = uconn.execute(
            "SELECT 1 FROM History WHERE UID = ? AND movie_id = 1001", (uid,)
        ).fetchone()
        uconn.close()

        assert cnt_hist == 1000
        assert oldest_exists is None
        assert newest_exists is not None
    finally:
        tc.__exit__(None, None, None)


# ==============================================================================
# 4. КАСКАДНОЕ УДАЛЕНИЕ И ИМПОРТ (ЛИМИТЫ, ДУБЛИ, НЕВЕРНЫЕ ЗАПИСИ)
# ==============================================================================

def test_cascade_delete_user_data(ud_env):
    tc = _register_login_client("cascade_ud_user")
    try:
        uid = _get_uid(ud_env["users_db"], "cascade_ud_user")
        assert tc.post("/api/user/progress", json={"movie_id": 1, "position": 50}).status_code == 200
        assert tc.put("/api/user/favorites/1").status_code == 200
        assert tc.put("/api/user/watch-later/2").status_code == 200

        conn = sqlite3.connect(str(ud_env["users_db"]))
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("DELETE FROM Users WHERE UID = ?", (uid,))
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM History WHERE UID = ?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM Favorites_Link WHERE UID = ?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM Watch_Later WHERE UID = ?", (uid,)).fetchone()[0] == 0
        conn.close()

        # Попытка сохранить прогресс после удаления пользователя -> 401 (не 500!)
        r_after = tc.post("/api/user/progress", json={"movie_id": 1, "position": 60})
        assert r_after.status_code == 401
        assert r_after.json()["detail"]["code"] == "token_invalid"
    finally:
        tc.__exit__(None, None, None)


def test_import_validation_limits_duplicates_and_idempotency(ud_env):
    tc = _register_login_client("import_user")
    try:
        # 1. Превышение размеров пачки (>500 favorites, >500 watch_later, >200 history) -> 400 validation_error
        assert tc.post("/api/user/import", json={"favorites": list(range(1, 502))}).status_code == 400
        assert tc.post("/api/user/import", json={"watch_later": list(range(1, 502))}).status_code == 400
        assert tc.post(
            "/api/user/import",
            json={"history": [{"movie_id": 1, "position": 10} for _ in range(201)]},
        ).status_code == 400

        # Узнаем PNR фильма id=4 для проверки миграции legacy localStorage PNR
        mconn = sqlite3.connect(str(ud_env["movies_db"]))
        pnr_4 = mconn.execute("SELECT pnr FROM movies WHERE id = 4").fetchone()[0]
        mconn.close()

        # 2. Смесь валидных и невалидных записей + дубли в одной пачке
        payload = {
            "favorites": [1, 1, {"pnr": pnr_4}, "bad", True, -5, 99999],
            "watch_later": [2, False, "2", 88888],
            "history": [
                {"movie_id": 1, "position": 90},     # валидно, finished=True
                {"pnr": pnr_4, "position": 120},     # валидно по PNR, finished=False
                {"movie_id": 1, "position": 50},     # дубль в пачке -> пропущен
                {"movie_id": 1, "position": 101},    # > duration_sec -> пропущен
                {"movie_id": 1, "position": -1},     # отрицательное -> пропущен
                {"movie_id": 1, "position": "50"},   # строка -> пропущен
                {"movie_id": 1, "position": True},   # булево -> пропущен
                {"movie_id": 1, "position": 10.5},   # дробное -> пропущен
                {"movie_id": 99999, "position": 10}, # несуществующий -> пропущен
            ],
        }
        r1 = tc.post("/api/user/import", json=payload)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["details"]["favorites"] == {"accepted": 2, "skipped": 5}
        assert d1["details"]["watch_later"] == {"accepted": 1, "skipped": 3}
        assert d1["details"]["history"] == {"accepted": 2, "skipped": 7}
        assert d1["accepted"] == 5
        assert d1["skipped"] == 15

        assert set(tc.get("/api/user/favorites/ids").json()["ids"]) == {1, 4}
        assert tc.get("/api/user/watch-later/ids").json()["ids"] == [2]
        assert tc.get("/api/user/progress/1").json()["finished"] is True
        assert tc.get("/api/user/progress/4").json()["position"] == 120

        # 3. Повторный импорт не создаёт дублей и пропускает уже существующие
        r2 = tc.post("/api/user/import", json=payload)
        assert r2.status_code == 200
        assert r2.json()["accepted"] == 0
        assert r2.json()["skipped"] == 20
        assert set(tc.get("/api/user/favorites/ids").json()["ids"]) == {1, 4}
    finally:
        tc.__exit__(None, None, None)


def test_history_delete_single_and_clear(ud_env):
    tc = _register_login_client("hist_del_user")
    try:
        assert tc.post("/api/user/progress", json={"movie_id": 1, "position": 30}).status_code == 200
        assert tc.post("/api/user/progress", json={"movie_id": 2, "position": 40}).status_code == 200
        assert tc.post("/api/user/progress", json={"movie_id": 3, "position": 50}).status_code == 200

        assert tc.delete("/api/user/history/2").json()["deleted"] is True
        ids_left = [it["id"] for it in tc.get("/api/user/history").json()["items"]]
        assert set(ids_left) == {1, 3}

        r_clear = tc.delete("/api/user/history")
        assert r_clear.status_code == 200
        assert r_clear.json()["deleted_count"] == 2
        assert tc.get("/api/user/history").json()["items"] == []
    finally:
        tc.__exit__(None, None, None)


def test_user_data_error_log_rate_limiting(ud_env, monkeypatch, caplog):
    monkeypatch.setenv("LOG_ERROR_RATE_PER_SEC", "1.0")
    monkeypatch.setenv("LOG_ERROR_BURST", "2")
    reset_settings_cache()
    reset_user_data_log_limiter()

    tc = _register_login_client("log_limit_user")
    try:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="cinema.user_data.router"):
            for _ in range(25):
                r = tc.post("/api/user/progress", json={"movie_id": 1, "position": -5})
                assert r.status_code == 400

        records = [r for r in caplog.records if r.name == "cinema.user_data.router" and "user_data_error" in r.message]
        assert len(records) <= 3
    finally:
        tc.__exit__(None, None, None)


def test_idempotent_movie_id_type_migration(tmp_path, monkeypatch):
    users_db = tmp_path / "legacy_users.db"
    movies_db = tmp_path / "cinema.db"
    _create_movies_db(movies_db, count=3)

    # Создаём устаревшую схему с TEXT movie_id
    conn = sqlite3.connect(str(users_db))
    conn.execute("CREATE TABLE Users (UID TEXT PRIMARY KEY, Login TEXT NOT NULL, Password TEXT NOT NULL, Role TEXT NOT NULL DEFAULT 'User', Link_Status TEXT DEFAULT NULL)")
    conn.execute("INSERT INTO Users (UID, Login, Password) VALUES ('u1', 'legacy', 'hash')")
    conn.execute("CREATE TABLE History (UID TEXT NOT NULL, movie_id TEXT NOT NULL, Time_code INTEGER NOT NULL DEFAULT 0, Updated_At TEXT NOT NULL, Finished INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (UID, movie_id), FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE)")
    conn.execute("CREATE TABLE Favorites_Link (UID TEXT NOT NULL, movie_id TEXT NOT NULL, Added_At TEXT NOT NULL, PRIMARY KEY (UID, movie_id), FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE)")
    conn.execute("CREATE TABLE Watch_Later (UID TEXT NOT NULL, movie_id TEXT NOT NULL, Added_At TEXT NOT NULL, PRIMARY KEY (UID, movie_id), FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE)")
    conn.execute("INSERT INTO History VALUES ('u1', '1', 42, '2026-01-01T00:00:00.000000Z', 0)")
    conn.execute("INSERT INTO History VALUES ('u1', 'bad-id', 10, '2026-01-01T00:00:00.000000Z', 0)")
    conn.execute("INSERT INTO Favorites_Link VALUES ('u1', '2', '2026-01-01T00:00:00.000000Z')")
    conn.commit()
    conn.close()

    monkeypatch.setenv("JWT_SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("USERS_DB_PATH", str(users_db))
    monkeypatch.setenv("MOVIES_DB_PATH", str(movies_db))
    monkeypatch.setenv("DEBUG", "true")
    reset_settings_cache()

    cfg = get_settings()
    ud_db.init_user_data_db(cfg)
    ud_db.init_user_data_db(cfg)  # Повторный запуск идемпотентен

    conn = sqlite3.connect(str(users_db))
    for tbl in ("History", "Favorites_Link", "Watch_Later"):
        cols = {c[1]: c[2] for c in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
        assert cols["movie_id"].upper() == "INTEGER"
    hist_rows = conn.execute("SELECT movie_id, Time_code FROM History").fetchall()
    fav_rows = conn.execute("SELECT movie_id FROM Favorites_Link").fetchall()
    conn.close()

    assert hist_rows == [(1, 42)]
    assert fav_rows == [(2,)]
    reset_settings_cache()


_JSC_BIN = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


def _run_jsc_script(tmp_path: Path, name: str, script: str) -> None:
    assert _JSC_BIN.is_file(), f"JSC binary not found: {_JSC_BIN}"
    script_file = tmp_path / name
    script_file.write_text(script, encoding="utf-8")
    res = subprocess.run(
        [str(_JSC_BIN), str(script_file)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if res.returncode != 0:
        raise AssertionError(
            f"JSC failed ({res.returncode}):\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )


def test_js_progress_tracker_behavior(tmp_path):
    """Проверка progress-tracker.js в JSC: интервал, повторы [5с,10с,20с], 4xx, coalesce, flushOnExit."""
    tracker_js = Path("front-end/JS/progress-tracker.js").read_text(encoding="utf-8")
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    let nowMs = 1000000;
    Date.now = () => nowMs;

    let nextTimerId = 1;
    const timers = new Map();
    globalThis.setTimeout = (fn, delay) => {
        const id = nextTimerId++;
        timers.set(id, { id, fn, runAt: nowMs + Math.max(0, Number(delay) || 0), interval: null });
        return id;
    };
    globalThis.clearTimeout = (id) => timers.delete(id);
    globalThis.setInterval = (fn, delay) => {
        const id = nextTimerId++;
        const d = Math.max(1, Number(delay) || 1);
        timers.set(id, { id, fn, runAt: nowMs + d, interval: d });
        return id;
    };
    globalThis.clearInterval = (id) => timers.delete(id);

    function advanceTime(ms) {
        const target = nowMs + ms;
        while (true) {
            let earliest = null;
            for (const t of timers.values()) {
                if (t.runAt <= target && (!earliest || t.runAt < earliest.runAt)) {
                    earliest = t;
                }
            }
            if (!earliest) break;
            nowMs = earliest.runAt;
            if (earliest.interval !== null) {
                earliest.runAt = nowMs + earliest.interval;
            } else {
                timers.delete(earliest.id);
            }
            earliest.fn();
            drainMicrotasks();
        }
        nowMs = target;
        drainMicrotasks();
    }

    function assert(cond, msg) {
        if (!cond) throw new Error("ASSERT FAILED: " + msg);
    }

    const docListeners = new Map();
    const winListeners = new Map();
    globalThis.addEventListener = (ev, fn) => {
        if (!winListeners.has(ev)) winListeners.set(ev, []);
        winListeners.get(ev).push(fn);
    };
    globalThis.document = {
        visibilityState: 'visible',
        addEventListener: (ev, fn) => {
            if (!docListeners.has(ev)) docListeners.set(ev, []);
            docListeners.get(ev).push(fn);
        },
        getElementById: () => null,
        dispatchEvent: (e) => {
            const list = docListeners.get(e.type) || [];
            for (const fn of list) fn(e);
        },
    };
    globalThis.location = { origin: 'http://localhost:8080', href: 'http://localhost:8080/HTML/movie.html?id=1' };

    let authed = true;
    const apiCalls = [];
    let apiImpl = async (url, opts) => ({ ok: true, status: 200, json: async () => ({ position: 0, finished: false }), headers: { get: () => null } });

    globalThis.BochflixAuth = {
        isAuthenticated: () => authed,
        apiFetch: async (url, opts) => {
            apiCalls.push({ url, opts, at: nowMs });
            return apiImpl(url, opts);
        },
    };

    const keepaliveCalls = [];
    const beaconCalls = [];
    globalThis.fetch = async (url, opts) => {
        keepaliveCalls.push({ url, opts });
        return { ok: true, status: 200 };
    };
    globalThis.Blob = function(parts, opts) { this.parts = parts; this.type = opts && opts.type; };
    globalThis.navigator = { sendBeacon: (url, blob) => { beaconCalls.push({ url, blob }); return true; } };
    globalThis.Request = function(url) { this.url = url; this.keepalive = true; };

    function makeMockVideo() {
        const listeners = new Map();
        return {
            currentTime: 0,
            duration: 3600,
            readyState: 4,
            addEventListener: (ev, fn) => {
                if (!listeners.has(ev)) listeners.set(ev, []);
                listeners.get(ev).push(fn);
            },
            removeEventListener: (ev, fn) => {
                const arr = listeners.get(ev) || [];
                listeners.set(ev, arr.filter((f) => f !== fn));
            },
            emit: (ev) => {
                const arr = listeners.get(ev) || [];
                for (const fn of arr) fn({});
                drainMicrotasks();
            },
            play: async () => {},
        };
    }

    __TRACKER_CODE__

    const PT = globalThis.BochflixProgressTracker;
    assert(PT && PT.PROGRESS_SYNC_INTERVAL_MS >= 15000 && PT.PROGRESS_SYNC_INTERVAL_MS <= 30000, "sync interval");

    // 1. Трейлер и гость не отправляют запросы
    const vTrailer = makeMockVideo();
    vTrailer.currentTime = 55;
    PT.attach(vTrailer, { movieId: 1, isTrailer: true });
    advanceTime(60000);
    assert(apiCalls.length === 0, "trailer must not send progress");

    authed = false;
    PT.attach(vTrailer, { movieId: 1, isTrailer: false });
    advanceTime(60000);
    assert(apiCalls.length === 0, "guest must not send progress");

    // 2. Конечные повторы (500 -> +5с, +10с, +20с -> всего 4 вызова, затем стоп до нового тика)
    authed = true;
    const v1 = makeMockVideo();
    PT.attach(v1, { movieId: 10, isTrailer: false, skipInitialFetch: true });
    v1.currentTime = 42.9;
    v1.emit('playing');

    let failAll500 = true;
    apiImpl = async () => failAll500
        ? { ok: false, status: 500, headers: { get: () => null } }
        : { ok: true, status: 200, headers: { get: () => null } };

    // Запускаем первый тик вручную (20000ms) -> 1й запрос ушёл
    // Сдвиг времени на 20000ms вызовет sendTick, плюс дальше только retry timers если остановим интервал на тесте:
    // Вместо бесконечного тика проверим через _internal.sendTick один цикл без повторного интервала:
    PT.stop();
    PT.attach(v1, { movieId: 10, isTrailer: false, skipInitialFetch: true });
    apiCalls.length = 0;
    v1.currentTime = 42;
    v1.emit('playing');
    // Делаем один immediate seeked чтобы не ждать 20с интервал (интервал пойдёт на 20с,35с...)
    // Упростим: проверим интервал 20000ms отдельно, а для retry выставим кастомный интервал 200000ms!
    PT.stop();
    globalThis.BOCHFLIX_PROGRESS_SYNC_INTERVAL_MS = 200000;
    PT.attach(v1, { movieId: 10, isTrailer: false, skipInitialFetch: true });
    apiCalls.length = 0;
    v1.currentTime = 77;
    v1.emit('playing');
    PT._internal.sendTick();
    drainMicrotasks();
    assert(apiCalls.length === 1, "initial failed attempt = 1, got " + apiCalls.length);
    advanceTime(4999);
    assert(apiCalls.length === 1, "retry 1 must wait 5000ms");
    advanceTime(1);
    assert(apiCalls.length === 2, "retry 1 at 5000ms, got " + apiCalls.length);
    advanceTime(9999);
    assert(apiCalls.length === 2, "retry 2 must wait 10000ms");
    advanceTime(1);
    assert(apiCalls.length === 3, "retry 2 at +10000ms");
    advanceTime(19999);
    assert(apiCalls.length === 3, "retry 3 must wait 20000ms");
    advanceTime(1);
    assert(apiCalls.length === 4, "retry 3 at +20000ms");
    advanceTime(100000);
    assert(apiCalls.length === 4, "no 5th retry after exhausting 3 retries");

    // 3. 400 / 404 без повторов
    apiCalls.length = 0;
    apiImpl = async () => ({ ok: false, status: 400, headers: { get: () => null } });
    v1.currentTime = 88;
    PT._internal.sendTick();
    drainMicrotasks();
    advanceTime(60000);
    assert(apiCalls.length === 1, "400 must never retry, got " + apiCalls.length);

    apiCalls.length = 0;
    apiImpl = async () => ({ ok: false, status: 404, headers: { get: () => null } });
    v1.currentTime = 89;
    PT._internal.sendTick();
    drainMicrotasks();
    advanceTime(60000);
    assert(apiCalls.length === 1, "404 must never retry");
    assert(PT._internal.getState().stopped === true, "404 stops tracker");

    // 4. Coalescing на seeked/pause (<= 1 раза в 5с, лишние схлопываются в последнюю позицию) + skip одинакового значения
    delete globalThis.BOCHFLIX_PROGRESS_SYNC_INTERVAL_MS;
    PT.attach(v1, { movieId: 11, isTrailer: false, skipInitialFetch: true });
    apiCalls.length = 0;
    apiImpl = async () => ({ ok: true, status: 200, headers: { get: () => null } });

    v1.currentTime = 120;
    v1.emit('playing');
    v1.emit('seeked');
    assert(apiCalls.length === 1, "first seeked sends immediately");
    assert(JSON.parse(apiCalls[0].opts.body).position === 120, "pos=120 sent");

    // Повторное pause на той же позиции 120 не отправляется
    advanceTime(6000);
    v1.emit('pause');
    assert(apiCalls.length === 1, "same pos 120 must be skipped");

    // Быстрая серия из 4 перемоток -> первая сразу (elapsed >= 5с), следующие 3 схлопываются в 1 после 5с с последней позицией
    v1.currentTime = 200;
    v1.emit('seeked');
    assert(apiCalls.length === 2, "seek 200 sent");
    v1.currentTime = 210;
    v1.emit('seeked');
    v1.currentTime = 220;
    v1.emit('seeked');
    v1.currentTime = 255;
    v1.emit('seeked');
    assert(apiCalls.length === 2, "burst seeks must coalesce");
    advanceTime(5000);
    assert(apiCalls.length === 3, "coalesced seek fires once after 5s");
    assert(JSON.parse(apiCalls[2].opts.body).position === 255, "coalesced sends latest position 255");

    // 5. Выход со страницы: fetch keepalive + sendBeacon fallback + skip дублей
    v1.currentTime = 333;
    PT.flushOnExit();
    PT.flushOnExit();
    assert(keepaliveCalls.length === 1, "keepalive sent once for 333");
    assert(keepaliveCalls[0].opts.keepalive === true && keepaliveCalls[0].opts.credentials === 'include', "keepalive options");
    assert(JSON.parse(keepaliveCalls[0].opts.body).position === 333, "keepalive body position 333");

    // Без Request.keepalive падает на sendBeacon
    globalThis.Request = function(url) { this.url = url; };
    v1.currentTime = 340;
    globalThis.document.visibilityState = 'hidden';
    globalThis.document.dispatchEvent({ type: 'visibilitychange' });
    assert(beaconCalls.length === 1, "sendBeacon fallback triggered on visibilitychange=hidden");
    assert(JSON.parse(beaconCalls[0].blob.parts[0]).position === 340, "sendBeacon body position 340");

    // 6. Остановка по bochflix:video-auth-stopped и при смене фильма
    globalThis.document.dispatchEvent({ type: 'bochflix:video-auth-stopped' });
    assert(PT._internal.getState().stopped === true, "stopped on video-auth-stopped");
    v1.currentTime = 400;
    v1.emit('pause');
    advanceTime(30000);
    assert(apiCalls.length === 3, "no requests after auth stop");
    """.replace("__TRACKER_CODE__", tracker_js)

    _run_jsc_script(tmp_path, "test_progress_tracker.js", harness)


def test_js_user_data_import_and_toggles(tmp_path):
    """Проверка user-data.js в JSC: одноразовый импорт, хранение ключей при ошибке, защита от двойного клика и откат."""
    user_data_js = Path("front-end/JS/user-data.js").read_text(encoding="utf-8")
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;

    function assert(cond, msg) {
        if (!cond) throw new Error("ASSERT FAILED: " + msg);
    }

    const storageData = new Map();
    globalThis.localStorage = {
        getItem: (k) => (storageData.has(k) ? storageData.get(k) : null),
        setItem: (k, v) => storageData.set(k, String(v)),
        removeItem: (k) => storageData.delete(k),
    };
    globalThis.CustomEvent = function(type, init) { this.type = type; this.detail = init && init.detail; };
    globalThis.document = {
        readyState: 'complete',
        addEventListener: () => {},
        querySelectorAll: () => [],
        getElementById: () => null,
        dispatchEvent: () => {},
        body: null,
    };
    globalThis.location = { href: 'http://localhost:8080/HTML/index.html' };
    globalThis.setTimeout = (fn) => { fn(); return 1; };
    globalThis.clearTimeout = () => {};

    let authed = true;
    const requests = [];
    let importStatus = 500;
    let putFavHandler = async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) });

    globalThis.BochflixAuth = {
        init: async () => {},
        isAuthenticated: () => authed,
        showAuthPrompt: () => {},
        apiFetch: async (url, opts) => {
            requests.push({ url, opts });
            if (url === '/api/user/import') {
                return {
                    ok: importStatus >= 200 && importStatus < 300,
                    status: importStatus,
                    json: async () => ({ accepted: 2, skipped: 0 }),
                };
            }
            if (url === '/api/user/favorites/ids' || url === '/api/user/watch-later/ids') {
                return { ok: true, status: 200, json: async () => ({ ids: [] }) };
            }
            if (url.startsWith('/api/user/favorites/')) {
                return putFavHandler(url, opts);
            }
            return { ok: true, status: 200, json: async () => ({}) };
        },
    };

    // 1. Ошибка 500 при импорте -> ключи сохранены, повторной попытки в этой сессии нет
    storageData.set('bochflix_favorites', JSON.stringify(['BCDFGH', '2']));
    storageData.set('bochflix_watch_progress', JSON.stringify({
        'BCDFGH': { time: 140, updatedAt: 200 },
        'BCDFGH_s1e2': { time: 300, updatedAt: 500 },
        'BCDFGH_trailer': { time: 50, updatedAt: 900 },
    }));

    __USER_DATA_CODE__
    drainMicrotasks();

    const importCalls1 = requests.filter((r) => r.url === '/api/user/import');
    assert(importCalls1.length === 1, "import attempted once on init");
    const sentPayload = JSON.parse(importCalls1[0].opts.body);
    assert(sentPayload.favorites.length === 2, "2 favorites parsed");
    assert(sentPayload.history.length === 1 && sentPayload.history[0].position === 300, "newest non-trailer collapsed to 300");
    assert(storageData.get('bochflix_favorites') !== undefined, "legacy fav kept on 500");
    assert(storageData.get('bochflix_watch_progress') !== undefined, "legacy prog kept on 500");

    // Второй вызов reload в той же сессии не должен повторять import
    globalThis.BochflixUserData.reload();
    drainMicrotasks();
    assert(requests.filter((r) => r.url === '/api/user/import').length === 1, "at most 1 import attempt per session");

    // 2. Двойной клик по избранному + откат при ошибке 409
    let resolvePending = null;
    putFavHandler = () => new Promise((res) => { resolvePending = res; });
    const mockBtn = {
        disabled: false,
        attrs: {},
        classList: { toggle: () => {}, contains: () => false },
        setAttribute: (k, v) => { mockBtn.attrs[k] = v; },
        removeAttribute: (k) => { delete mockBtn.attrs[k]; },
        querySelector: () => null,
        matches: () => false,
    };

    requests.length = 0;
    const pA = globalThis.BochflixUserData.toggleFavorite(77, mockBtn);
    assert(globalThis.BochflixUserData.isFavorite(77) === true, "optimistically marked favorite");
    assert(mockBtn.disabled === true, "button locked while inFlight");
    const pB = globalThis.BochflixUserData.toggleFavorite(77, mockBtn);
    assert(requests.filter((r) => r.url === '/api/user/favorites/77').length === 1, "double click blocked while inFlight");

    resolvePending({
        ok: false,
        status: 409,
        json: async () => ({ detail: { code: 'limit_reached', message: 'limit' } }),
    });
    drainMicrotasks();
    assert(globalThis.BochflixUserData.isFavorite(77) === false, "rolled back on 409 error");
    assert(mockBtn.disabled === false, "button unlocked after error");

    // 3. Проверка успешного 200 импорта и отсутствия запроса при пустом localStorage (в новом инстансе)
    """.replace("__USER_DATA_CODE__", user_data_js)

    harness_success = harness + r"""
    // Отдельное окно/сфера через eval для свежего importAttemptedThisSession
    requests.length = 0;
    importStatus = 200;
    __USER_DATA_CODE__
    drainMicrotasks();
    assert(requests.filter((r) => r.url === '/api/user/import').length === 1, "fresh session import succeeds");
    assert(!storageData.has('bochflix_favorites') && !storageData.has('bochflix_watch_progress'), "legacy keys removed after 200");

    // При пустых ключах запросы на /import не отправляются
    requests.length = 0;
    __USER_DATA_CODE__
    drainMicrotasks();
    assert(requests.filter((r) => r.url === '/api/user/import').length === 0, "no /import call when empty localStorage");
    """.replace("__USER_DATA_CODE__", user_data_js)

    _run_jsc_script(tmp_path, "test_user_data.js", harness_success)


def test_js_favorites_pagination_stopper(tmp_path):
    """Проверка library.js в JSC: предел limit <= 50, остановка на has_more=false/пустом списке и <= 2 повтора на сбой."""
    fav_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    globalThis.document = undefined;
    globalThis.setTimeout = (fn) => { fn(); return 1; };

    function assert(cond, msg) {
        if (!cond) throw new Error("ASSERT FAILED: " + msg);
    }

    __FAV_JS__

    const FP = globalThis.BochflixLibraryPage;
    assert(FP.clampLimit(100) === 50, "limit clamped to <= 50");
    assert(FP.clampLimit(20) === 20, "limit 20 preserved");
    assert(FP.formatTime(125) === '02:05', "formatTime mm:ss");
    assert(FP.formatTime(3661) === '1:01:01', "formatTime h:mm:ss");

    // 1. Нормальная остановка на has_more = false
    let pageCalls = 0;
    const pOk = FP.createSectionPaginator({
        limit: 2,
        fetchFn: async (offset, limit) => {
            pageCalls++;
            assert(limit === 2, "limit respected");
            if (offset === 0) {
                return { ok: true, status: 200, json: async () => ({ items: [{ id: 1 }, { id: 2 }], limit: 2, offset: 0, has_more: true }) };
            }
            return { ok: true, status: 200, json: async () => ({ items: [{ id: 3 }], limit: 2, offset: 2, has_more: false }) };
        },
        waitFn: async () => {},
    });

    pOk.loadNextPage();
    drainMicrotasks();
    assert(pOk.state.items.length === 2 && pOk.state.hasMore === true, "after page 1");
    pOk.loadNextPage();
    drainMicrotasks();
    assert(pOk.state.items.length === 3 && pOk.state.hasMore === false, "after page 2 stops");
    pOk.loadNextPage();
    drainMicrotasks();
    assert(pageCalls === 2, "extra loadNextPage does not fetch when hasMore=false");

    // 2. Остановка на 500 после максимум 2 повторов (всего 3 вызова)
    let errCalls = 0;
    const pErr = FP.createSectionPaginator({
        limit: 20,
        fetchFn: async () => {
            errCalls++;
            return { ok: false, status: 500 };
        },
        waitFn: async () => {},
    });
    pErr.loadNextPage();
    drainMicrotasks();
    assert(errCalls === 3, "1 initial + 2 retries = 3 calls total, got " + errCalls);
    assert(Boolean(pErr.state.error), "error message exposed for Retry button");

    // 3. Ошибка 404 без повторов
    let err404Calls = 0;
    const p404 = FP.createSectionPaginator({
        limit: 20,
        fetchFn: async () => {
            err404Calls++;
            return { ok: false, status: 404 };
        },
        waitFn: async () => {},
    });
    p404.loadNextPage();
    drainMicrotasks();
    assert(err404Calls === 1, "404 must not retry");
    """.replace("__FAV_JS__", fav_js)

    _run_jsc_script(tmp_path, "test_favorites_paginator.js", harness)


# ==============================================================================
# ЭТАП 4: ШЕРИНГ ИЗБРАННОГО
# ==============================================================================

def test_favorites_share_lifecycle_and_privacy(ud_env, caplog):
    """Проверка /api/user/share/* и /api/public/favorites/{token}: включение, выключение, перевыпуск, 404, приватность."""
    # 1. Гость не может управлять шерингом
    with TestClient(app) as guest:
        for method, path in [
            ("GET", "/api/user/share"),
            ("POST", "/api/user/share/enable"),
            ("POST", "/api/user/share/disable"),
            ("POST", "/api/user/share/regenerate"),
        ]:
            r_g = guest.request(method, path)
            assert r_g.status_code == 401
            assert r_g.json()["detail"]["code"] == "auth_required"

    tc = _register_login_client("share_owner_login")
    try:
        uid = _get_uid(ud_env["users_db"], "share_owner_login")

        # 2. Защита CSRF на POST /share/*
        evil = {"Origin": "https://evil.example"}
        for path in ("/api/user/share/enable", "/api/user/share/disable", "/api/user/share/regenerate"):
            assert tc.post(path, headers=evil).status_code == 403

        # 3. Начальное состояние выключено
        st0 = tc.get("/api/user/share")
        assert st0.status_code == 200
        assert st0.headers.get("cache-control") == "no-store"
        assert st0.json() == {"enabled": False, "token": None, "share_url": None}

        # Добавляем два фильма в избранное владельца
        assert tc.put("/api/user/favorites/1").status_code == 200
        assert tc.put("/api/user/favorites/2").status_code == 200

        # 4. Включение и идемпотентность
        en1 = tc.post("/api/user/share/enable")
        assert en1.status_code == 200
        d1 = en1.json()
        assert d1["enabled"] is True
        token1 = d1["token"]
        assert isinstance(token1, str) and len(token1) >= 32
        assert uid not in token1 and "share_owner_login" not in token1

        en2 = tc.post("/api/user/share/enable")
        assert en2.status_code == 200 and en2.json()["token"] == token1

        # 5. Публичное чтение без авторизации (с пагинацией и проверкой отсутствия приватных полей)
        with TestClient(app) as pub:
            r_pub1 = pub.get(f"/api/public/favorites/{token1}?limit=1&offset=0")
            assert r_pub1.status_code == 200
            assert r_pub1.headers.get("cache-control") == "public, max-age=15"
            body1 = r_pub1.json()
            assert len(body1["items"]) == 1 and body1["has_more"] is True
            raw_json = r_pub1.text.lower()
            assert uid.lower() not in raw_json
            assert "share_owner_login" not in raw_json
            assert token1.lower() not in raw_json
            assert "link_status" not in raw_json

            r_pub2 = pub.get(f"/api/public/favorites/{token1}?limit=1&offset=1")
            assert r_pub2.status_code == 200
            body2 = r_pub2.json()
            assert len(body2["items"]) == 1 and body2["has_more"] is False
            assert {body1["items"][0]["id"], body2["items"][0]["id"]} == {1, 2}

            # Верхний предел limit <= 50
            assert pub.get(f"/api/public/favorites/{token1}?limit=51").status_code == 400

        # 6. Перевыпуск аннулирует прежнюю ссылку
        reg = tc.post("/api/user/share/regenerate")
        assert reg.status_code == 200
        token2 = reg.json()["token"]
        assert token2 and token2 != token1

        with TestClient(app) as pub:
            r_old = pub.get(f"/api/public/favorites/{token1}")
            r_unknown = pub.get("/api/public/favorites/unknown_nonexistent_token_1234567890")
            r_short = pub.get("/api/public/favorites/abc")
            assert r_old.status_code == 404
            assert r_unknown.status_code == 404
            assert r_short.status_code == 404
            assert r_old.json() == r_unknown.json() == r_short.json() == {
                "detail": {"code": "share_not_found", "message": "Shared list not found"}
            }

            # Новая ссылка работает
            assert pub.get(f"/api/public/favorites/{token2}").status_code == 200

        # 7. Отключение сбрасывает Link_Status в NULL и закрывает доступ + токен не утекает в логи
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="cinema.user_data.router"):
            dis = tc.post("/api/user/share/disable")
            assert dis.status_code == 200
            assert dis.json() == {"enabled": False, "token": None, "share_url": None}
            with sqlite3.connect(str(ud_env["users_db"])) as uconn:
                row = uconn.execute("SELECT Link_Status FROM Users WHERE UID = ?", (uid,)).fetchone()
                assert row is not None and row[0] is None
            with TestClient(app) as pub:
                r_dis = pub.get(f"/api/public/favorites/{token2}")
                assert r_dis.status_code == 404
                assert r_dis.json() == {"detail": {"code": "share_not_found", "message": "Shared list not found"}}

        log_blob = "\n".join(r.message for r in caplog.records)
        assert token2 not in log_blob
        assert token1 not in log_blob
    finally:
        tc.__exit__(None, None, None)


def test_nginx_user_data_directives():
    """Проверяет директивы Nginx для /api/user/progress и /api/public/favorites/."""
    conf = Path("deploy/nginx.conf").read_text(encoding="utf-8")
    assert "zone=progress_limit:10m" in conf
    assert "location = /api/user/progress" in conf
    assert "limit_req zone=progress_limit" in conf
    assert "keys_zone=public_fav_cache:10m" in conf
    assert "zone=public_fav_limit:10m" in conf
    assert "location ^~ /api/public/favorites/" in conf
    assert "limit_req zone=public_fav_limit" in conf
    assert "proxy_cache public_fav_cache;" in conf
    assert "proxy_cache_valid 200 15s;" in conf
    assert "proxy_cache_valid 404 10s;" in conf


def test_js_favorites_public_share_mode(tmp_path):
    """Проверка library.js в JSC: режим ?share=<token> читает публичный список и не шлёт запросов на /api/user/*."""
    fav_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;

    function assert(cond, msg) {
        if (!cond) throw new Error("ASSERT FAILED: " + msg);
    }

    globalThis.URLSearchParams = function(q) {
        this.map = {};
        String(q || '').replace(/^\?/, '').split('&').forEach((part) => {
            if (!part) return;
            const eq = part.indexOf('=');
            const k = decodeURIComponent(eq >= 0 ? part.slice(0, eq) : part);
            const v = decodeURIComponent(eq >= 0 ? part.slice(eq + 1) : '');
            this.map[k] = v;
        });
        this.get = (k) => (k in this.map ? this.map[k] : null);
    };

    const domNodes = {};
    function makeEl(id) {
        const el = {
            id,
            hidden: false,
            textContent: '',
            innerHTML: '',
            className: '',
            attrs: {},
            dataset: {},
            children: [],
            classList: { toggle: () => {}, add: () => {}, remove: () => {} },
            setAttribute: (k, v) => { el.attrs[k] = String(v); },
            getAttribute: (k) => el.attrs[k] || null,
            querySelectorAll: () => [],
            appendChild: (c) => el.children.push(c),
            addEventListener: () => {},
        };
        domNodes[id] = el;
        return el;
    }
    ['library-guest-state', 'library-all-empty', 'library-sections', 'library-tabs', 'favorites-section-title',
     'public-readonly-badge', 'section-continue', 'section-favorites', 'section-watch-later',
     'section-history', 'favorites-share-slot', 'grid-favorites', 'footer-favorites'].forEach(makeEl);

    globalThis.document = {
        readyState: 'complete',
        getElementById: (id) => domNodes[id] || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: (tag) => makeEl(tag + '_' + Math.random()),
        createDocumentFragment: () => ({ appendChild: () => {} }),
        addEventListener: () => {},
    };
    globalThis.addEventListener = () => {};
    globalThis.location = {
        protocol: 'http:',
        hostname: 'localhost',
        port: '8080',
        origin: 'http://localhost:8080',
        search: '?share=SHARE_TOKEN_TEST_123456',
        hash: '',
    };

    const publicFetchCalls = [];
    const userApiCalls = [];
    globalThis.fetch = async (url, opts) => {
        publicFetchCalls.push({ url, opts });
        return {
            ok: true,
            status: 200,
            json: async () => ({
                items: [{ id: 5, pnr: 'H3J4K5', title: 'Shared Movie', poster_url: '/media/p.jpg' }],
                limit: 20,
                offset: 0,
                has_more: false,
            }),
        };
    };
    globalThis.BochflixAuth = {
        init: async () => {},
        isAuthenticated: () => false,
        apiFetch: async (url) => { userApiCalls.push(url); return { ok: false, status: 401 }; },
    };

    __FAV_JS__
    drainMicrotasks();

    assert(publicFetchCalls.length === 1, "one public favorites request sent, got " + publicFetchCalls.length);
    assert(publicFetchCalls[0].url.includes('/api/public/favorites/SHARE_TOKEN_TEST_123456'), "public endpoint called");
    assert(userApiCalls.length === 0, "must not call /api/user/* in ?share mode");
    assert(domNodes['section-favorites'].hidden === false, "favorites section visible");
    assert(domNodes['section-history'].hidden === true, "history hidden in ?share mode");
    assert(domNodes['public-readonly-badge'].hidden === false, "readonly badge visible");
    """.replace("__FAV_JS__", fav_js)

    _run_jsc_script(tmp_path, "test_favorites_public_share.js", harness)


def test_js_library_hides_empty_sections_on_all_tab(tmp_path):
    """Проверка library.js в JSC: вкладка «Все» удалена, по умолчанию открывается «Избранное» и видны только выбранные разделы."""
    lib_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;

    function assert(cond, msg) {
        if (!cond) throw new Error("ASSERT FAILED: " + msg);
    }

    globalThis.URLSearchParams = function() {
        this.get = () => null;
    };

    const domNodes = {};
    function makeEl(id) {
        const el = {
            id,
            hidden: false,
            textContent: '',
            innerHTML: '',
            className: '',
            attrs: {},
            dataset: {},
            children: [],
            classList: {
                _set: new Set(),
                toggle: (cls, force) => {
                    if (force === undefined) {
                        if (el.classList._set.has(cls)) el.classList._set.delete(cls);
                        else el.classList._set.add(cls);
                    } else if (force) el.classList._set.add(cls);
                    else el.classList._set.delete(cls);
                },
                add: (c) => el.classList._set.add(c),
                remove: (c) => el.classList._set.delete(c),
                contains: (c) => el.classList._set.has(c),
            },
            setAttribute: (k, v) => { el.attrs[k] = String(v); },
            getAttribute: (k) => el.attrs[k] || null,
            querySelector: () => null,
            querySelectorAll: () => [],
            appendChild: (c) => el.children.push(c),
            addEventListener: () => {},
        };
        domNodes[id] = el;
        return el;
    }
    ['library-guest-state', 'library-sections', 'library-tabs', 'favorites-section-title',
     'public-readonly-badge', 'section-continue', 'section-favorites', 'section-watch-later',
     'section-history', 'favorites-share-slot', 'grid-continue', 'footer-continue',
     'grid-favorites', 'footer-favorites', 'grid-watch-later', 'footer-watch-later',
     'grid-history', 'footer-history', 'btn-clear-history'].forEach(makeEl);

    globalThis.document = {
        readyState: 'complete',
        title: '',
        getElementById: (id) => domNodes[id] || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: (tag) => makeEl(tag + '_' + Math.random()),
        createDocumentFragment: () => ({ appendChild: () => {} }),
        addEventListener: () => {},
    };
    globalThis.addEventListener = () => {};
    globalThis.location = { protocol: 'http:', hostname: 'localhost', port: '8080', origin: 'http://localhost:8080', search: '', hash: '' };
    globalThis.history = { replaceState: () => {} };

    const apiCalls = [];
    globalThis.BochflixAuth = {
        init: async () => {},
        isAuthenticated: () => true,
        apiFetch: async (url) => {
            apiCalls.push(url);
            if (url.startsWith('/api/user/share')) {
                return { ok: true, status: 200, json: async () => ({ enabled: false, token: null, share_url: null }) };
            }
            if (url.startsWith('/api/user/favorites?')) {
                return { ok: true, status: 200, json: async () => ({ items: [{ id: 14, pnr: 'K2JFC7', title: 'Movie', poster_url: '/media/posters/K2JFC7_poster.webp' }], limit: 20, offset: 0, has_more: false }) };
            }
            return { ok: true, status: 200, json: async () => ({ items: [], limit: 20, offset: 0, has_more: false }) };
        },
    };
    globalThis.BochflixUserData = {
        init: async () => {},
        isFavorite: () => true,
        isWatchLater: () => false,
        syncAllButtons: () => {},
        showNotice: () => {},
    };

    __LIB_JS__
    drainMicrotasks();

    assert(domNodes['library-sections'].classList.contains('library-sections--single'), "single-tab layout always active");
    assert(domNodes['section-favorites'].hidden === false, "favorites visible by default");
    assert(domNodes['section-continue'].hidden === true, "continue hidden when favorites active");
    assert(domNodes['section-watch-later'].hidden === true, "watch-later hidden when favorites active");
    assert(domNodes['section-history'].hidden === true, "history hidden when favorites active");
    assert(apiCalls.some((u) => u.startsWith('/api/user/favorites?')), "favorites fetched initially");
    assert(!apiCalls.some((u) => u.startsWith('/api/user/history')), "history not fetched until selected");

    globalThis.BochflixLibraryPage.selectTab('all');
    drainMicrotasks();
    assert(domNodes['section-favorites'].hidden === false, "#all falls back to favorites");

    globalThis.BochflixLibraryPage.selectTab('watch-later');
    drainMicrotasks();
    assert(domNodes['section-watch-later'].hidden === false, "single tab watch-later is shown even when empty");
    assert(domNodes['section-favorites'].hidden === true, "other tabs hidden when watch-later tab active");
    """.replace("__LIB_JS__", lib_js)

    _run_jsc_script(tmp_path, "test_library_visibility.js", harness)


def test_ui_fixes_white_fav_mobile_wl_and_multi_device_auth(ud_env):
    """Проверяет: (1) отсутствие розового #ff4081; (2) mobile watch-later без текста в ряду с 'Смотреть'; (3) мгновенный logout-all на 2-м устройстве и LAN CSRF."""
    # 1. Нигде во фронтенде не осталось розового цвета избранного
    for path in Path("front-end").rglob("*"):
        if path.suffix in (".css", ".js", ".html") and path.is_file():
            text = path.read_text(encoding="utf-8").lower()
            assert "ff4081" not in text, f"Pink #ff4081 found in {path}"
            assert "255, 64, 129" not in text, f"Pink rgba(255,64,129) found in {path}"

    # 2. Компактная мобильная/планшетная кнопка Смотреть позже (только иконка) в ряду с Смотреть
    info_html = Path("front-end/HTML/information.html").read_text(encoding="utf-8")
    assert "main__top--mobile-primary" in info_html
    assert 'class="main__top--mobile-watch-later"' in info_html
    assert "Позже" not in info_html

    # 3. Отдельные файлы библиотеки и редирект favorites.html -> library.html
    assert Path("front-end/HTML/library.html").is_file()
    assert Path("front-end/STYLES/library.css").is_file()
    assert Path("front-end/JS/library.js").is_file()
    fav_redirect = Path("front-end/HTML/favorites.html").read_text(encoding="utf-8")
    assert "library.html" in fav_redirect

    # 4. Мгновенный отзыв access_token второго устройства при /auth/logout-all + same-origin LAN login
    with TestClient(app) as tc1, TestClient(app) as tc2:
        r_reg = tc1.post(
            "/auth/registration",
            json={"username": "multi_dev_user", "password": "StrongPassword123!"},
            headers={"Origin": "http://172.22.172.244:8080", "Host": "172.22.172.244:8080"},
        )
        assert r_reg.status_code == 200
        assert tc1.post(
            "/auth/login",
            json={"username": "multi_dev_user", "password": "StrongPassword123!"},
            headers={"Origin": "http://172.22.172.244:8080", "Host": "172.22.172.244:8080"},
        ).status_code == 200
        assert tc2.post(
            "/auth/login",
            json={"username": "multi_dev_user", "password": "StrongPassword123!"},
            headers={"Origin": "http://172.31.99.5:8080", "Host": "172.31.99.5:8080"},
        ).status_code == 200

        # Второе устройство авторизовано
        assert tc2.get("/auth/me").status_code == 200
        assert tc2.get("/api/user/favorites/ids").status_code == 200

        # Первое устройство нажимает «Выйти на всех устройствах»
        assert tc1.post("/auth/logout-all").status_code == 200

        # МГНОВЕННО оба устройства (включая второе с действующим ранее access JWT!) теряют доступ
        r_me1 = tc1.get("/auth/me")
        r_me2 = tc2.get("/auth/me")
        assert r_me1.status_code == 401
        assert r_me2.status_code == 401
        assert r_me2.json()["detail"]["code"] == "token_revoked"
        assert tc2.get("/api/user/favorites/ids").status_code == 401
        assert tc2.post("/auth/refresh").status_code == 401

        # Повторный вход сразу после logout-all работает нормально
        assert tc2.post(
            "/auth/login",
            json={"username": "multi_dev_user", "password": "StrongPassword123!"},
            headers={"Origin": "http://172.31.99.5:8080", "Host": "172.31.99.5:8080"},
        ).status_code == 200
        assert tc2.get("/auth/me").status_code == 200


def test_ui_polish_badge_sync_remove_cross_library_icon_and_mobile_hover_disabled():
    """Проверяет 4 правки UI: синхронный подъём бейджа тайм-кода, SVG-крестик по центру, иконки Библиотеки и отключение hover-плашек на мобиле."""
    lib_css = Path("front-end/STYLES/library.css").read_text(encoding="utf-8")
    opt_css = Path("front-end/STYLES/optimize.css").read_text(encoding="utf-8")
    cat_opt_css = Path("front-end/STYLES/catalog-optimize.css").read_text(encoding="utf-8")
    lib_html = Path("front-end/HTML/library.html").read_text(encoding="utf-8")
    lib_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")

    # 1. Бейдж тайм-кода поднимается синхронно с UI карточки (задержка 0.7s, длительность 0.3s)
    assert "transition: bottom 0.3s ease 0.7s;" in lib_css
    assert "transition: bottom 0s;" in lib_css

    # 2. Крестик удаления из истории — центрированный SVG, а не текстовый &times;
    assert "main__card-btn--remove-icon" in lib_js
    assert "&times;</button>" not in lib_js
    assert ".main__card-btn--remove-icon" in lib_css

    # 3. Навигация library.html приведена к index.html: поиск в aside, Кино-shorts/Shorts, без «Вся библиотека», «Все» и стрелок
    assert 'class="aside__search-input"' in lib_html
    assert ".aside__search-input" in lib_css
    assert "Кино-shorts" in lib_html
    assert "Shorts" in lib_html
    assert "Вся библиотека" not in lib_html
    assert 'data-lib-tab="all"' not in lib_html
    assert 'data-tab="all"' not in lib_html
    assert "main__standart-card--arrow" not in lib_html
    assert "arrow-link_icon.svg" not in lib_html
    assert "data-open-tab" not in lib_html
    assert "../IMAGES/icons/library.svg" not in lib_html
    assert "../IMAGES/icons/library.svg" not in lib_js

    # 4. В мобильной версии (<= 767px, где нижнее мобильное меню) отключены все hover-плашки поверх карточек
    for name, css in [("library.css", lib_css), ("optimize.css", opt_css), ("catalog-optimize.css", cat_opt_css)]:
        mobile_idx = css.find("@media (max-width: 767px)")
        assert mobile_idx != -1, f"Missing @media (max-width: 767px) in {name}"
        mobile_chunk = css[mobile_idx:]
        assert ".main__card-btn--watch" in mobile_chunk, f"watch overlay not hidden in mobile media of {name}"
        assert ".main__card-btn--fav" in mobile_chunk, f"fav overlay not hidden in mobile media of {name}"
        assert ".main__card-btn--watch-later" in mobile_chunk, f"watch-later overlay not hidden in mobile media of {name}"
        assert "display: none !important;" in mobile_chunk, f"display: none !important missing in mobile media of {name}"


def test_mobile_nav_and_page_transitions(tmp_path):
    """Проверяет плавные анимации нижнего мобильного меню, скользящий индикатор и переходы между страницами."""
    nav_css = Path("front-end/STYLES/mobile-nav-transitions.css").read_text(encoding="utf-8")
    nav_js = Path("front-end/JS/mobile-nav-transitions.js").read_text(encoding="utf-8")

    # 1. CSS содержит нативные @view-transition, закрепление .aside--mobile, чёрную панель без стеклянной подложки и reduced-motion
    assert "@view-transition" in nav_css
    assert "view-transition-name: bf-mobile-nav;" in nav_css
    assert ".aside--mobile-pill" not in nav_css
    assert "backdrop-filter: none" in nav_css
    assert "prefers-reduced-motion: reduce" in nav_css
    assert "MutationObserver" not in nav_js

    # 2. Все 4 страницы подключают CSS и JS плавных переходов
    for page in ("index.html", "catalog.html", "library.html", "information.html"):
        html = Path(f"front-end/HTML/{page}").read_text(encoding="utf-8")
        assert "../STYLES/mobile-nav-transitions.css" in html, f"missing CSS in {page}"
        assert "../JS/mobile-nav-transitions.js" in html, f"missing JS in {page}"

    # 3. JSC поведенческая проверка скользящей подложки и переходов
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    globalThis.self = globalThis;
    globalThis.top = globalThis;

    function assert(cond, msg) {
        if (!cond) throw new Error("ASSERT FAILED: " + msg);
    }

    const sess = new Map();
    globalThis.sessionStorage = {
        getItem: (k) => (sess.has(k) ? sess.get(k) : null),
        setItem: (k, v) => sess.set(k, String(v)),
        removeItem: (k) => sess.delete(k),
    };
    if (typeof globalThis.URL !== 'function') {
        globalThis.URL = function(input, base) {
            const raw = String(input);
            const b = String(base || 'http://localhost:8080/HTML/index.html');
            const mBase = b.match(/^(https?:\/\/[^\/]+)(\/[^?#]*\/)?/);
            const origin = mBase ? mBase[1] : 'http://localhost:8080';
            const baseDir = (mBase && mBase[2]) ? mBase[2] : '/HTML/';
            let full = raw.startsWith('http') ? raw : (raw.startsWith('/') ? origin + raw : origin + baseDir + raw);
            const hashIdx = full.indexOf('#');
            const hash = hashIdx >= 0 ? full.slice(hashIdx) : '';
            if (hashIdx >= 0) full = full.slice(0, hashIdx);
            const qIdx = full.indexOf('?');
            const search = qIdx >= 0 ? full.slice(qIdx) : '';
            if (qIdx >= 0) full = full.slice(0, qIdx);
            const pathname = full.slice(origin.length) || '/';
            this.origin = origin;
            this.pathname = pathname;
            this.search = search;
            this.hash = hash;
            this.href = origin + pathname + search + hash;
        };
    }

    function makeClassList(onChange) {
        const s = new Set();
        return {
            _set: s,
            add: (...cls) => { cls.forEach((c) => s.add(c)); if (onChange) onChange(); },
            remove: (...cls) => { cls.forEach((c) => s.delete(c)); if (onChange) onChange(); },
            toggle: (c, force) => {
                if (force === undefined) { if (s.has(c)) s.delete(c); else s.add(c); }
                else if (force) s.add(c); else s.delete(c);
                if (onChange) onChange();
            },
            contains: (c) => s.has(c),
        };
    }

    const rootEl = { classList: makeClassList() };
    function makeNavItem(idx) {
        return {
            className: 'aside-item--mobile',
            classList: makeClassList(),
            offsetLeft: idx * 72,
            offsetWidth: 72,
            attrs: {},
            setAttribute: function(k, v) { this.attrs[k] = String(v); },
            getAttribute: function(k) { return this.attrs[k] || null; },
            hasAttribute: function(k) { return k in this.attrs; },
            closest: () => null,
        };
    }

    const items = [0, 1, 2, 3, 4].map(makeNavItem);
    const navChildren = [...items];
    const navEl = {
        offsetWidth: 360,
        firstChild: navChildren[0],
        classList: makeClassList(),
        querySelector: (sel) => (sel === '.aside--mobile-pill' ? navChildren.find((c) => c.className.includes('aside--mobile-pill')) || null : null),
        querySelectorAll: (sel) => (sel === '.aside-item--mobile' ? items : []),
        insertBefore: (el, ref) => { navChildren.unshift(el); },
        addEventListener: () => {},
    };

    const listeners = {};
    const timeouts = [];
    let scrolledTop = false;
    globalThis.scrollTo = () => { scrolledTop = true; };
    globalThis.setTimeout = (fn, ms) => { timeouts.push({ fn, ms }); return timeouts.length; };
    globalThis.clearTimeout = () => {};
    globalThis.requestAnimationFrame = (fn) => { fn(); return 1; };
    globalThis.matchMedia = () => ({ matches: false });
    globalThis.addEventListener = (ev, fn) => { listeners[ev] = listeners[ev] || []; listeners[ev].push(fn); };

    globalThis.document = {
        readyState: 'complete',
        documentElement: rootEl,
        querySelector: (sel) => (sel === '.aside--mobile' ? navEl : null),
        querySelectorAll: (sel) => (sel === '.aside--mobile' ? [navEl] : []),
        createElement: (tag) => ({
            tagName: tag.toUpperCase(),
            className: '',
            classList: makeClassList(),
            style: {},
            attrs: {},
            offsetWidth: 64,
            parentElement: navEl,
            setAttribute: function(k, v) { this.attrs[k] = String(v); },
        }),
        addEventListener: () => {},
    };

    globalThis.location = {
        href: 'http://localhost:8080/HTML/catalog.html',
        origin: 'http://localhost:8080',
        pathname: '/HTML/catalog.html',
        search: '',
        hash: '',
    };

    // Имитация перехода со страницы Главная (prevIdx: 0) на Каталог (idx: 1)
    globalThis.sessionStorage.setItem('bf_nav_tx_v1', JSON.stringify({ prevIdx: 0, targetIdx: 1, dir: 'forward', ts: Date.now() }));

    __NAV_JS__

    // Активен пункт Каталог (idx = 1), без создания стеклянной подложки .aside--mobile-pill
    assert(items[1].classList.contains('is-active'), "Catalog mobile nav item must be active");
    assert(!items[0].classList.contains('is-active'), "Home mobile nav item must be inactive");
    assert(items[1].classList.contains('is-popping'), "Incoming active mobile nav item gets subtle icon pop");
    assert(navEl.querySelector('.aside--mobile-pill') === null, "Glass pill must not be created");
    assert(rootEl.classList.contains('bf-nav-entering'), "Incoming fallback animation class applied");

    // Повторный клик по текущей странице (Catalog -> Catalog) не перезагружает страницу, а скроллит вверх
    globalThis.BochflixNav.go('catalog.html');
    assert(scrolledTop === true, "Tapping active page nav item smooth-scrolls to top instead of reload");

    // Переход на library.html#favorites (idx 1 -> idx 3) выставляет forward направление и leaving-класс
    globalThis.BochflixNav.go('library.html#favorites');
    assert(rootEl.classList.contains('bf-vt-dir-forward'), "Moving tab 1->3 sets forward direction");
    assert(rootEl.classList.contains('bf-nav-leaving'), "Fallback leaving animation class applied before navigation");
    assert(items[3].classList.contains('is-active') && items[3].classList.contains('is-popping'), "Target tab 3 highlights with icon pop");

    // BFCache pageshow сбрасывает bf-nav-leaving и очищает блокировку
    (listeners.pageshow || []).forEach((fn) => fn({ persisted: true }));
    assert(!rootEl.classList.contains('bf-nav-leaving'), "pageshow must clear leaving state");
    """.replace("__NAV_JS__", nav_js)

    _run_jsc_script(tmp_path, "test_mobile_nav_transitions.js", harness)


def test_favorites_card_click_not_blocked_by_drag_or_navlock():
    """Проверяет, что карточки в Избранном не блокируются циклом перерисовки DOM, перетаскиванием <a> и navLock."""
    lib_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")
    user_data_js = Path("front-end/JS/user-data.js").read_text(encoding="utf-8")
    nav_js = Path("front-end/JS/mobile-nav-transitions.js").read_text(encoding="utf-8")
    lib_html = Path("front-end/HTML/library.html").read_text(encoding="utf-8")

    assert "card.draggable = false;" in lib_js
    assert "'dragstart'" in lib_js
    assert "delta > 14" in lib_js
    assert "track.scrollWidth <= track.clientWidth + 2" in lib_js
    assert "library.js?v=11" in lib_html
    assert "user-data.js?v=2" in lib_html
    assert "mobile-nav-transitions.js?v=5" in lib_html
    assert "clickHandledAt" in lib_js
    assert "syncAllButtons({ emitEvent: false })" in user_data_js
    assert "syncAllButtons({ emitEvent: false })" in lib_js
    assert "nextItems.length !== prevItems.length" in lib_js
    # При нативном переходе navLock не должен удерживаться после назначения location.href
    assert "navLock = false;\n            global.location.href = parsed.href;" in nav_js


def test_mobile_header_no_login_guest_favorites_register_and_catalog_bottom_padding(tmp_path):
    """Проверяет 3 мобильные правки:
    1. В мобильной шапке нет кнопки «Войти» (.bf-mobile-auth-btn).
    2. Клик по папке «Избранное» гостем открывает регистрацию (mode: 'register') без перехода на пустую страницу.
    3. На мобильной странице каталога у .main задан отступ снизу >= высоты нижнего меню (.aside--mobile).
    """
    auth_client_js = Path("front-end/JS/auth-client.js").read_text(encoding="utf-8")
    user_data_js = Path("front-end/JS/user-data.js").read_text(encoding="utf-8")
    library_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")
    cat_opt_css = Path("front-end/STYLES/catalog-optimize.css").read_text(encoding="utf-8")

    # 1. В auth-client.js не создаётся мобильная кнопка «Войти» в шапке
    assert "mobBtn.textContent = 'Войти'" not in auth_client_js
    assert "document.createElement('button')" not in auth_client_js

    # 2. JSC: клик гостем по Избранному открывает регистрацию, а не перебрасывает на library.html#favorites
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;

    function assert(cond, msg) {
        if (!cond) throw new Error("ASSERT FAILED: " + msg);
    }

    function makeEl(label) {
        const listeners = {};
        return {
            style: {},
            textContent: label,
            hasAttribute: () => false,
            removeAttribute: () => {},
            querySelector: () => ({ textContent: label }),
            addEventListener: (ev, fn) => { listeners[ev] = listeners[ev] || []; listeners[ev].push(fn); },
            triggerClick: () => {
                let prevented = false;
                (listeners.click || []).forEach((fn) => fn({ preventDefault: () => { prevented = true; } }));
                return prevented;
            },
        };
    }

    const desktopFav = makeEl('Избранное');
    const mobileFav = makeEl('Избранное');
    const navigated = [];
    const authCalls = [];
    let isAuthed = false;

    globalThis.BochflixNav = { go: (url) => navigated.push(url) };
    globalThis.BochflixAuth = {
        init: async () => ({ authenticated: isAuthed }),
        isAuthenticated: () => isAuthed,
        getState: () => ({ authenticated: isAuthed }),
        requireAuth: (cb, opts) => {
            authCalls.push({ cb, opts });
            if (isAuthed && typeof cb === 'function') cb();
            return Promise.resolve(isAuthed);
        },
        apiFetch: async () => ({ ok: true, status: 200, json: async () => ({ ids: [] }) }),
    };

    globalThis.CustomEvent = function(type, init) { this.type = type; this.detail = init && init.detail; };
    globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
    globalThis.location = { href: 'http://localhost:8080/HTML/index.html' };
    globalThis.document = {
        readyState: 'complete',
        body: null,
        addEventListener: () => {},
        dispatchEvent: () => {},
        getElementById: () => null,
        querySelectorAll: (sel) => {
            if (sel.includes('.aside-item')) return [desktopFav];
            if (sel.includes('.aside__favorires--mobile')) return [mobileFav];
            return [];
        },
    };

    __USER_DATA_CODE__
    drainMicrotasks();

    // Гость нажимает на Избранное в мобильном меню -> открывается регистрация, перехода нет
    assert(mobileFav.triggerClick() === true, "mobile favorites click prevented default");
    assert(navigated.length === 0, "guest must NOT be redirected to library.html#favorites");
    assert(authCalls.length === 1 && authCalls[0].opts.mode === 'register', "guest mobile click opens register modal");

    // Гость нажимает на Избранное в боковом меню -> открывается регистрация, перехода нет
    assert(desktopFav.triggerClick() === true, "desktop favorites click prevented default");
    assert(navigated.length === 0, "guest desktop click must NOT redirect");
    assert(authCalls.length === 2 && authCalls[1].opts.mode === 'register', "guest desktop click opens register modal");

    // После успешной регистрации callback ведёт в Избранное
    isAuthed = true;
    authCalls[0].cb();
    assert(navigated.length === 1 && navigated[0] === 'library.html#favorites', "onSuccess opens library.html#favorites");

    // Авторизованный пользователь сразу переходит в Избранное
    mobileFav.triggerClick();
    assert(navigated.length === 2 && navigated[1] === 'library.html#favorites', "authenticated user goes directly to favorites");
    """.replace("__USER_DATA_CODE__", user_data_js)

    _run_jsc_script(tmp_path, "test_guest_favorites_register.js", harness)

    # На странице library.html [data-lib-tab="favorites"] тоже требует регистрацию для гостя
    assert "tab === 'favorites' && !isAuthenticated()" in library_js
    assert "mode: 'register'" in library_js

    # 3. В мобильной версии catalog-optimize.css (<= 767px) у .main задан padding-bottom >= 60px (высота .aside--mobile) и margin-bottom: 0
    mobile_idx = cat_opt_css.find("@media (max-width: 767px)")
    assert mobile_idx != -1
    mobile_chunk = cat_opt_css[mobile_idx:]
    assert "margin-bottom: 0;" in mobile_chunk
    assert "padding: 16px 14px calc(80px + env(safe-area-inset-bottom, 0px));" in mobile_chunk


def test_adaptive_slider_banner_loading_desktop_and_mobile(tmp_path):
    """Проверяет адаптивную загрузку баннеров слайдера:
    - На десктопе (>767px): первые 3 видимые карточки (0, 1 и последняя для левого клона) получают loading='eager',
      остальные — loading='lazy', и script.js прогревает окно ±2.
    - На мобильных (<=767px): loading='eager' и fetchpriority='high' только у первой карточки (0), остальные lazy.
    """
    loader_js = Path("front-end/JS/frontend_loader.js").read_text(encoding="utf-8")
    script_js = Path("front-end/JS/script.js").read_text(encoding="utf-8")

    # Проверяем предзагрузку соседних слайдов в script.js
    assert "function promoteSlideWindow(centerIdx, radius)" in script_js
    assert "const lookaheadRadius = isMobileSlider() ? 1 : 2;" in script_js
    assert "promoteSlideWindow(index, isMobileSlider() ? 1 : 2);" in script_js

    # Выделяем createSliderElement и вспомогательные функции для проверки в JSC
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;

    function assert(cond, msg) {
        if (!cond) throw new Error("ASSERT FAILED: " + msg);
    }

    let mockMobile = false;
    globalThis.matchMedia = (q) => ({ matches: q.includes('767px') ? mockMobile : false });
    globalThis.navigator = { onLine: true };
    globalThis.location = { protocol: 'http:', hostname: '127.0.0.1', port: '8080', search: '', pathname: '/HTML/index.html' };
    globalThis.addEventListener = () => {};
    globalThis.setTimeout = () => 1;
    globalThis.clearTimeout = () => {};
    globalThis.document = {
        readyState: 'loading',
        head: { appendChild: () => {} },
        body: { appendChild: () => {} },
        addEventListener: () => {},
        querySelector: () => null,
        querySelectorAll: () => [],
        getElementById: () => null,
        createElement: (tag) => ({
            tagName: tag.toUpperCase(),
            className: '',
            innerHTML: '',
            attrs: {},
            setAttribute(k, v) { this.attrs[k] = String(v); },
            getAttribute(k) { return this.attrs[k] || null; },
            querySelectorAll() { return []; },
            addEventListener() {},
        }),
    };

    __LOADER_JS__

    const banners = [0, 1, 2, 3, 4, 5, 6].map((i) => ({
        id: i + 1,
        pnr: 'PNR00' + i,
        title: 'Movie ' + i,
        banner_desktop_url: '/media/banners/d' + i + '.webp',
        banner_mobile_url: '/media/banners/m' + i + '.webp',
        logo_url: '/media/logos/l' + i + '.webp',
        rating: 8.1,
    }));

    // 1. Десктоп (>767px): 0 (центр), 1 (справа) и 6 (клон слева) — eager; 2, 3, 4, 5 — lazy
    mockMobile = false;
    const desktopCards = banners.map((b, idx) => createSliderElement(b, idx, banners.length));
    const desktopStates = desktopCards.map((c) => {
        const bgMatch = c.innerHTML.match(/main__item-poster-bg[\s\S]*?loading="(eager|lazy)"/);
        const logoMatch = c.innerHTML.match(/main__item-poster-logo"[^>]*loading="(eager|lazy)"/);
        return { bg: bgMatch && bgMatch[1], logo: logoMatch && logoMatch[1], high: c.innerHTML.includes('fetchpriority="high"') };
    });
    assert(desktopStates[0].bg === 'eager' && desktopStates[0].logo === 'eager' && desktopStates[0].high, "desktop slide 0 eager + high");
    assert(desktopStates[1].bg === 'eager' && desktopStates[1].logo === 'eager' && !desktopStates[1].high, "desktop slide 1 eager");
    assert(desktopStates[6].bg === 'eager' && desktopStates[6].logo === 'eager' && !desktopStates[6].high, "desktop last slide (left clone) eager");
    [2, 3, 4, 5].forEach((i) => {
        assert(desktopStates[i].bg === 'lazy' && desktopStates[i].logo === 'lazy', "desktop offscreen slide " + i + " lazy");
    });

    // 2. Мобильный (<=767px): только 0 — eager + high; 1..6 — lazy
    mockMobile = true;
    const mobileCards = banners.map((b, idx) => createSliderElement(b, idx, banners.length));
    const mobileStates = mobileCards.map((c) => {
        const bgMatch = c.innerHTML.match(/main__item-poster-bg[\s\S]*?loading="(eager|lazy)"/);
        const logoMatch = c.innerHTML.match(/main__item-poster-logo"[^>]*loading="(eager|lazy)"/);
        return { bg: bgMatch && bgMatch[1], logo: logoMatch && logoMatch[1], high: c.innerHTML.includes('fetchpriority="high"') };
    });
    assert(mobileStates[0].bg === 'eager' && mobileStates[0].logo === 'eager' && mobileStates[0].high, "mobile slide 0 eager + high");
    [1, 2, 3, 4, 5, 6].forEach((i) => {
        assert(mobileStates[i].bg === 'lazy' && mobileStates[i].logo === 'lazy' && !mobileStates[i].high, "mobile offscreen slide " + i + " lazy");
    });
    """.replace("__LOADER_JS__", loader_js)

    _run_jsc_script(tmp_path, "test_adaptive_slider_loading.js", harness)


def test_static_optimization_webp_pipeline_fonts_and_nginx_cache(tmp_path):
    """Проверяет оптимизацию статики:
    1. manage_db.process_media_file автоматически конвертирует и ресайзит реальные PNG в WebP через to_webp.sh.
    2. font.css указывает на существующий ../FONTS/NAMU-Pro.woff2 без @import waterfall.
    3. deploy/nginx.conf задаёт кэширование статики (/STYLES/, /JS/, /FONTS/, /HTML/) и витринных API.
    """
    from PIL import Image
    from manage_db import process_media_file, LOGO_STORAGE_DIR, BANNER_STORAGE_DIR

    # 1. Проверка автоматической конвертации и ресайза PNG -> WebP в manage_db.py (через to_webp.sh)
    test_pnr = "88OPT8"
    big_logo = tmp_path / "source_logo.png"
    Image.new("RGBA", (1400, 700), (255, 255, 255, 220)).save(big_logo, format="PNG")
    big_mobile = tmp_path / "source_mobile.png"
    Image.new("RGB", (1600, 1333), (30, 40, 55)).save(big_mobile, format="PNG")

    logo_url = process_media_file(str(big_logo), "logos", test_pnr, "logo")
    mobile_url = process_media_file(str(big_mobile), "banners", test_pnr, "mobile")

    out_logo = LOGO_STORAGE_DIR / f"{test_pnr}_logo.webp"
    out_mobile = BANNER_STORAGE_DIR / f"{test_pnr}_mobile.webp"
    try:
        assert logo_url == f"/media/logos/{test_pnr}_logo.webp"
        assert mobile_url == f"/media/banners/{test_pnr}_mobile.webp"
        assert out_logo.is_file() and out_mobile.is_file()
        with Image.open(out_logo) as im_logo:
            assert im_logo.format == "WEBP"
            assert im_logo.width <= 500
        with Image.open(out_mobile) as im_mob:
            assert im_mob.format == "WEBP"
            assert im_mob.width == 1600
    finally:
        for f in (out_logo, out_mobile):
            if f.is_file():
                f.unlink()

    # 2. В font.css исправлен битый путь, а в CSS убраны блокирующие @import
    font_css = Path("front-end/STYLES/font.css").read_text(encoding="utf-8")
    assert "NANU-Pro" not in font_css
    assert "../FONTS/NAMU-Pro.woff2" in font_css
    assert Path("front-end/FONTS/NAMU-Pro.woff2").is_file()
    for css_name in ("catalog.css", "informaton.css", "library.css"):
        assert "@import url('font.css')" not in Path(f"front-end/STYLES/{css_name}").read_text(encoding="utf-8")

    # 3. В nginx.conf настроено кэширование статики и публичных витрин
    nginx_conf = Path("deploy/nginx.conf").read_text(encoding="utf-8")
    assert "location ^~ /FONTS/" in nginx_conf
    assert "location ~ ^/(?:STYLES|JS)/" in nginx_conf
    assert "location ^~ /HTML/" in nginx_conf
    assert "proxy_cache catalog_api_cache;" in nginx_conf


def test_share_widget_web_share_api_and_bochflix_id_logo(tmp_path):
    """Проверяет: (1) ассеты Project_29 и права чтения; (2) единый логотип BOCHFLIX ID в auth-modal и profile-modal;
    (3) жизненный цикл виджета .share__widget (включение, копирование, замена, Web Share API, фоллбэк и удаление -> null)."""
    # 1. Все 4 новых ассета скопированы и доступны на чтение
    for rel in (
        "front-end/IMAGES/logos/bochflix-share_icon.png",
        "front-end/IMAGES/logos/bochflix-id_icon.png",
        "front-end/IMAGES/icons/trash_icon.svg",
        "front-end/IMAGES/icons/share_icon.svg",
    ):
        p = Path(rel)
        assert p.is_file(), f"Missing asset: {rel}"
        assert (p.stat().st_mode & 0o444) == 0o444, f"Asset not readable by all: {rel}"

    # 2. Единый логотип bochflix-id_icon.png без отдельного текста ID
    auth_js = Path("front-end/JS/auth-modal.js").read_text(encoding="utf-8")
    auth_css = Path("front-end/STYLES/auth-modal.css").read_text(encoding="utf-8")
    prof_js = Path("front-end/JS/profile-modal.js").read_text(encoding="utf-8")
    prof_css = Path("front-end/STYLES/profile-modal.css").read_text(encoding="utf-8")

    assert "../IMAGES/logos/bochflix-id_icon.png" in auth_js
    assert "profile__title--text" not in auth_js
    assert "profile__title--text" not in auth_css
    assert "profile__title--logo" in auth_css

    assert "../IMAGES/logos/bochflix-id_icon.png" in prof_js
    assert "profile-card__brand-text" not in prof_js
    assert "profile-card__brand-text" not in prof_css

    # 3. JSC поведенческая проверка виджета .share__widget, Web Share API и фоллбэка
    lib_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;

    function assert(cond, msg) {
        if (!cond) throw new Error("ASSERT FAILED: " + msg);
    }

    globalThis.URLSearchParams = function() {
        this.get = () => null;
    };
    globalThis.matchMedia = () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} });
    globalThis.requestAnimationFrame = () => 1;
    globalThis.cancelAnimationFrame = () => {};
    globalThis.setTimeout = (fn) => { fn(); return 1; };
    globalThis.clearTimeout = () => {};
    globalThis.performance = { now: () => 100 };

    const byId = {};
    function makeClassList() {
        const s = new Set();
        return {
            _set: s,
            add: (...cls) => cls.forEach((c) => c && s.add(c)),
            remove: (...cls) => cls.forEach((c) => s.delete(c)),
            toggle: (c, force) => {
                if (force === undefined) { if (s.has(c)) s.delete(c); else s.add(c); return s.has(c); }
                if (force) s.add(c); else s.delete(c);
                return Boolean(force);
            },
            contains: (c) => s.has(c),
        };
    }

    function createNode(tag) {
        const listeners = {};
        const cl = makeClassList();
        const el = {
            tagName: String(tag || 'DIV').toUpperCase(),
            _id: '',
            _className: '',
            hidden: false,
            inert: false,
            disabled: false,
            value: '',
            textContent: '',
            href: '',
            target: '',
            rel: '',
            attrs: {},
            dataset: {},
            style: {},
            children: [],
            parentElement: null,
            clientWidth: 500,
            clientHeight: 160,
            classList: cl,
            get id() { return el._id; },
            set id(v) { el._id = String(v); if (v) byId[v] = el; },
            get className() { return el._className; },
            set className(v) {
                el._className = String(v);
                cl._set.clear();
                el._className.split(/\s+/).filter(Boolean).forEach((c) => cl._set.add(c));
            },
            set innerHTML(html) {
                if (html === '') {
                    el.children = [];
                }
            },
            get innerHTML() { return ''; },
            setAttribute: (k, v) => {
                el.attrs[k] = String(v);
                if (k === 'class') el.className = String(v);
                if (k === 'id') el.id = String(v);
            },
            getAttribute: (k) => (k === 'class' ? Array.from(cl._set).join(' ') : (el.attrs[k] || null)),
            appendChild: (c) => {
                if (c && c._isFrag) {
                    c.children.forEach((item) => { item.parentElement = el; el.children.push(item); });
                } else if (c) {
                    c.parentElement = el;
                    el.children.push(c);
                }
                return c;
            },
            addEventListener: (ev, fn) => { listeners[ev] = listeners[ev] || []; listeners[ev].push(fn); },
            removeEventListener: () => {},
            click: () => (listeners.click || []).forEach((fn) => fn({ target: el, preventDefault: () => {}, stopPropagation: () => {} })),
            getBoundingClientRect: () => ({ left: 10, top: 10, width: 100, height: 40 }),
            select: () => {},
            blur: () => {},
            closest: (sel) => {
                const cls = sel.startsWith('.') ? sel.slice(1) : '';
                return cls && cl.contains(cls) ? el : null;
            },
            querySelector: (sel) => el.querySelectorAll(sel)[0] || null,
            querySelectorAll: (sel) => {
                const out = [];
                const cls = sel.startsWith('.') ? sel.slice(1) : null;
                function walk(node) {
                    node.children.forEach((ch) => {
                        if (cls && ch.classList && ch.classList.contains(cls)) out.push(ch);
                        walk(ch);
                    });
                }
                walk(el);
                return out;
            },
        };
        return el;
    }

    ['library-guest-state', 'library-sections', 'library-tabs', 'favorites-section-title',
     'public-readonly-badge', 'section-continue', 'section-favorites', 'section-watch-later',
     'section-history', 'favorites-share-slot', 'grid-continue', 'footer-continue',
     'grid-favorites', 'footer-favorites', 'grid-watch-later', 'footer-watch-later',
     'grid-history', 'footer-history', 'btn-clear-history'].forEach((id) => {
        const n = createNode('div');
        n.id = id;
    });

    const docListeners = {};
    globalThis.document = {
        readyState: 'complete',
        hidden: false,
        title: '',
        getElementById: (id) => byId[id] || null,
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: (tag) => createNode(tag),
        createElementNS: (_ns, tag) => createNode(tag),
        createDocumentFragment: () => ({ _isFrag: true, children: [], appendChild(c) { this.children.push(c); } }),
        addEventListener: (ev, fn) => { docListeners[ev] = docListeners[ev] || []; docListeners[ev].push(fn); },
        removeEventListener: () => {},
    };
    globalThis.addEventListener = () => {};
    globalThis.location = { protocol: 'http:', hostname: 'localhost', port: '8080', origin: 'http://localhost:8080', search: '', hash: '' };
    globalThis.history = { replaceState: () => {} };

    const copiedTexts = [];
    const webShareCalls = [];
    let webShareMode = 'ok'; // 'ok' | 'abort' | 'error' | 'unavailable'
    globalThis.navigator = {
        clipboard: {
            writeText: async (txt) => { copiedTexts.push(txt); },
        },
        canShare: () => true,
        share: async (payload) => {
            if (webShareMode === 'unavailable') throw new Error('should not happen');
            webShareCalls.push(payload);
            if (webShareMode === 'abort') {
                const err = new Error('cancelled');
                err.name = 'AbortError';
                throw err;
            }
            if (webShareMode === 'error') {
                throw new Error('NotAllowedError');
            }
        },
    };

    const notices = [];
    const postEndpoints = [];
    let serverToken = null;
    globalThis.BochflixAuth = {
        init: async () => {},
        isAuthenticated: () => true,
        apiFetch: async (url, opts) => {
            if (opts && opts.method === 'POST') postEndpoints.push(url);
            if (url === '/api/user/share') {
                return { ok: true, status: 200, json: async () => ({ enabled: false, token: null, share_url: null }) };
            }
            if (url === '/api/user/share/enable') {
                serverToken = 'TOKEN_ONE_1234567890';
                return { ok: true, status: 200, json: async () => ({ enabled: true, token: serverToken, share_url: '/HTML/library.html?share=' + serverToken }) };
            }
            if (url === '/api/user/share/regenerate') {
                serverToken = 'TOKEN_TWO_9876543210';
                return { ok: true, status: 200, json: async () => ({ enabled: true, token: serverToken, share_url: '/HTML/library.html?share=' + serverToken }) };
            }
            if (url === '/api/user/share/disable') {
                serverToken = null;
                return { ok: true, status: 200, json: async () => ({ enabled: false, token: null, share_url: null }) };
            }
            return { ok: true, status: 200, json: async () => ({ items: [], limit: 20, offset: 0, has_more: false }) };
        },
    };
    globalThis.BochflixUserData = {
        init: async () => {},
        isFavorite: () => false,
        isWatchLater: () => false,
        syncAllButtons: () => {},
        showNotice: (msg) => notices.push(msg),
    };

    __LIB_JS__
    drainMicrotasks();

    const slot = byId['favorites-share-slot'];
    const widget = slot.querySelector('.share__widget');
    assert(widget !== null, "share__widget mounted");
    assert(widget.classList.contains('share__widget--disabled'), "widget initially disabled");

    // 1. Включение токена
    byId['btn-share-toggle'].click();
    drainMicrotasks();
    assert(postEndpoints.includes('/api/user/share/enable'), "POST /api/user/share/enable called");
    assert(!widget.classList.contains('share__widget--disabled'), "widget expands after enable");
    assert(byId['share-link-input'].value.includes('TOKEN_ONE_1234567890'), "input receives share URL");

    // 2. Копирование ссылки
    byId['btn-share-copy'].click();
    drainMicrotasks();
    assert(copiedTexts.length === 1 && copiedTexts[0].includes('TOKEN_ONE_1234567890'), "clipboard receives share URL");

    // 3. Замена токена (DOM-узел виджета сохраняется, input обновляется)
    byId['btn-share-regen'].click();
    drainMicrotasks();
    assert(postEndpoints.includes('/api/user/share/regenerate'), "POST /api/user/share/regenerate called");
    assert(slot.querySelector('.share__widget') === widget, "widget DOM node stays persistent across regenerate");
    assert(byId['share-link-input'].value.includes('TOKEN_TWO_9876543210'), "input updated with regenerated URL");

    // 4. Web Share API (успех и AbortError без открытия фоллбэк-поповера)
    const popover = byId['share-fallback-popover'];
    byId['btn-share-native'].click();
    drainMicrotasks();
    assert(webShareCalls.length === 1 && webShareCalls[0].url.includes('TOKEN_TWO_9876543210'), "navigator.share called with URL");
    assert(popover.hidden === true, "popover stays hidden when Web Share succeeds");

    webShareMode = 'abort';
    byId['btn-share-native'].click();
    drainMicrotasks();
    assert(popover.hidden === true, "popover stays hidden on AbortError");

    // 5. Ошибка / отсутствие Web Share API -> открывается фоллбэк-список приложений (Telegram, WhatsApp, VK, Facebook, SMS, Email)
    webShareMode = 'error';
    byId['btn-share-native'].click();
    drainMicrotasks();
    assert(popover.hidden === false, "fallback popover opens when Web Share fails");
    const channels = popover.querySelectorAll('.share__popover-item').map((n) => n.getAttribute('data-share-channel'));
    ['telegram', 'whatsapp', 'vk', 'facebook', 'sms', 'email', 'copy'].forEach((ch) => {
        assert(channels.includes(ch), "fallback share channel present: " + ch);
    });
    const smsLink = popover.querySelectorAll('.share__popover-item').find((n) => n.getAttribute('data-share-channel') === 'sms');
    assert(smsLink.href.startsWith('sms:') && smsLink.href.includes('TOKEN_TWO_9876543210'), "SMS share link encodes URL");

    // 6. Удаление токена -> NULL и сворачивание виджета
    byId['btn-share-toggle'].click();
    drainMicrotasks();
    assert(postEndpoints.includes('/api/user/share/disable'), "POST /api/user/share/disable called");
    assert(widget.classList.contains('share__widget--disabled'), "widget collapses after disable");
    assert(byId['share-link-input'].value === '', "input cleared on disable");
    assert(popover.hidden === true, "popover closed on disable");
    """.replace("__LIB_JS__", lib_js)

    _run_jsc_script(tmp_path, "test_share_widget_web_share_api.js", harness)


def test_series_episode_progress_and_resume_summary(ud_env):
    """Per-episode прогресс: Episode_History, сводка в History по незавершённым сериям, очистка и валидация."""
    movies_db = ud_env["movies_db"]
    mconn = sqlite3.connect(str(movies_db))
    mconn.execute(
        """
        CREATE TABLE IF NOT EXISTS episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            movie_id INTEGER NOT NULL,
            season INTEGER NOT NULL,
            episode INTEGER NOT NULL,
            title TEXT NOT NULL,
            duration TEXT,
            quality TEXT,
            video_url TEXT
        )
        """
    )
    # Делаем фильм id=4 сериалом с длительностью movies.duration_sec=3600 и сериями разной длительности
    mconn.execute("UPDATE movies SET is_series = 1, duration = '53 мин', duration_sec = 3180 WHERE id = 4")
    mconn.executemany(
        """
        INSERT INTO episodes (movie_id, season, episode, title, duration, quality, video_url)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (4, 1, 1, "Серия 1", "45 мин", "FHD", "/movie/video/test_s01e01.mp4"),
            (4, 1, 2, "Серия 2", "53 мин", "FHD", "/movie/video/test_s01e02.mp4"),
            (4, 1, 3, "Серия 3", "53 мин", "FHD", "/movie/video/test_s01e03.mp4"),
            (4, 1, 4, "Серия 4", "1 ч 9 мин", "FHD", "/movie/video/test_s01e04.mp4"),
        ],
    )
    mconn.commit()
    mconn.close()

    tc = _register_login_client("series_prog_user")
    try:
        # 1. Сохраняем незавершённую 3-ю серию на 34:00 (2040с из 3180с -> finished=False)
        r3 = tc.post("/api/user/progress", json={"movie_id": 4, "position": 2040, "season": 1, "episode": 3})
        assert r3.status_code == 200
        j3 = r3.json()
        assert j3["position"] == 2040
        assert j3["finished"] is False
        assert j3["season"] == 1
        assert j3["episode"] == 3

        # 2. Просмотр 1-й серии до конца (45 мин = 2700с; >=90% = 2430с) НЕ перетирает незавершённую 3-ю серию в History
        time.sleep(0.01)
        r1 = tc.post("/api/user/progress", json={"movie_id": 4, "position": 2430, "season": 1, "episode": 1})
        assert r1.status_code == 200
        assert r1.json()["finished"] is True

        # Запрос прогресса конкретной 2-й серии должен вернуть 0, а не таймкод 3-й серии
        r_ep2 = tc.get("/api/user/progress/4?season=1&episode=2")
        assert r_ep2.status_code == 200
        assert r_ep2.json()["position"] == 0
        assert r_ep2.json()["finished"] is False
        assert r_ep2.json()["season"] == 1
        assert r_ep2.json()["episode"] == 2

        # Сериальный прогресс без season/episode возвращает сводку по незавершённой 3-й серии и список episodes
        r_all = tc.get("/api/user/progress/4")
        assert r_all.status_code == 200
        all_data = r_all.json()
        assert all_data["season"] == 1
        assert all_data["episode"] == 3
        assert all_data["position"] == 2040
        assert all_data["finished"] is False
        assert len(all_data["episodes"]) == 2

        # История "Продолжить просмотр" содержит именно 3-ю серию и 2040с
        hist_unfin = tc.get("/api/user/history?unfinished_only=true")
        assert hist_unfin.status_code == 200
        items = hist_unfin.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == 4
        assert items[0]["season"] == 1
        assert items[0]["episode"] == 3
        assert items[0]["position"] == 2040
        assert items[0]["finished"] is False

        # 3. Серия 4 ('1 ч 9 мин' = 4140с + 60с округления = max 4200с), больше movies.duration_sec (3180с)
        r4_big = tc.post("/api/user/progress", json={"movie_id": 4, "position": 3600, "season": 1, "episode": 4})
        assert r4_big.status_code == 200
        assert r4_big.json()["finished"] is False  # 3600 < 0.9 * 4140 (3726)

        r4_grace = tc.post("/api/user/progress", json={"movie_id": 4, "position": 4200, "season": 1, "episode": 4})
        assert r4_grace.status_code == 200
        assert r4_grace.json()["finished"] is True

        r4_over = tc.post("/api/user/progress", json={"movie_id": 4, "position": 4201, "season": 1, "episode": 4})
        assert r4_over.status_code == 400
        assert r4_over.json()["detail"]["code"] == "validation_error"

        # Поскольку серия 4 завершена, сводка должна по-прежнему указывать на незавершённую 3-ю серию!
        hist_after_ep4 = tc.get("/api/user/history?unfinished_only=true").json()["items"]
        assert len(hist_after_ep4) == 1
        assert hist_after_ep4[0]["episode"] == 3
        assert hist_after_ep4[0]["position"] == 2040

        # 4. Завершаем 3-ю серию -> сериал полностью уходит из unfinished_only=true, остаётся в общей истории
        r3_done = tc.post("/api/user/progress", json={"movie_id": 4, "position": 2900, "season": 1, "episode": 3})
        assert r3_done.status_code == 200
        assert r3_done.json()["finished"] is True
        assert tc.get("/api/user/history?unfinished_only=true").json()["items"] == []
        full_hist = tc.get("/api/user/history").json()["items"]
        assert len(full_hist) == 1
        assert full_hist[0]["finished"] is True

        # 5. Частичная пара season/episode -> 400, несуществующая серия -> 404
        assert tc.post("/api/user/progress", json={"movie_id": 4, "position": 100, "season": 1}).status_code == 400
        assert tc.post("/api/user/progress", json={"movie_id": 4, "position": 100, "episode": 1}).status_code == 400
        assert tc.get("/api/user/progress/4?season=1").status_code == 400
        assert tc.get("/api/user/progress/4?episode=2").status_code == 400

        r_no_ep = tc.post("/api/user/progress", json={"movie_id": 4, "position": 100, "season": 9, "episode": 9})
        assert r_no_ep.status_code == 404
        assert r_no_ep.json()["detail"]["code"] == "episode_not_found"

        # 6. Удаление из истории чистит и Episode_History
        assert tc.delete("/api/user/history/4").status_code == 200
        uconn = sqlite3.connect(str(ud_env["users_db"]))
        ep_left = uconn.execute("SELECT COUNT(*) FROM Episode_History WHERE movie_id = 4").fetchone()[0]
        uconn.close()
        assert ep_left == 0

        # Проверка clear_history
        assert tc.post("/api/user/progress", json={"movie_id": 4, "position": 500, "season": 1, "episode": 2}).status_code == 200
        assert tc.delete("/api/user/history").status_code == 200
        uconn = sqlite3.connect(str(ud_env["users_db"]))
        ep_after_clear = uconn.execute("SELECT COUNT(*) FROM Episode_History").fetchone()[0]
        uconn.close()
        assert ep_after_clear == 0
    finally:
        tc.__exit__(None, None, None)


def test_js_progress_tracker_episode_support(tmp_path):
    """progress-tracker.js в JSC: передаёт season/episode для серий (POST и GET) и не добавляет их для фильмов."""
    tracker_js = Path("front-end/JS/progress-tracker.js").read_text(encoding="utf-8")
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    let nowMs = 500000;
    Date.now = () => nowMs;
    globalThis.setTimeout = () => 1;
    globalThis.clearTimeout = () => {};
    globalThis.setInterval = () => 2;
    globalThis.clearInterval = () => {};
    globalThis.addEventListener = () => {};
    globalThis.document = { visibilityState: 'visible', addEventListener: () => {}, getElementById: () => null };
    globalThis.location = { origin: 'http://localhost:8080', href: 'http://localhost:8080/HTML/movie.html?id=15' };
    function assert(c, m) { if (!c) throw new Error("ASSERT FAILED: " + m); }

    const calls = [];
    globalThis.BochflixAuth = {
        isAuthenticated: () => true,
        apiFetch: async (url, opts) => {
            calls.push({ url, method: (opts && opts.method) || 'GET', body: opts && opts.body ? JSON.parse(opts.body) : null });
            return { ok: true, status: 200, json: async () => ({ position: 0, finished: false }), headers: { get: () => null } };
        },
    };
    globalThis.fetch = async () => ({ ok: true, status: 200 });

    __TRACKER_JS__

    const vListeners = {};
    const video = {
        currentTime: 2040,
        duration: 3180,
        readyState: 1,
        addEventListener: (ev, fn) => { vListeners[ev] = fn; },
        removeEventListener: () => {},
        play: async () => {},
    };

    // 1. Серия 1x3 -> GET c ?season=1&episode=3, POST c season=1, episode=3
    BochflixProgressTracker.attach(video, { movieId: 15, season: 1, episode: 3, isTrailer: false });
    drainMicrotasks();
    assert(calls[0].url === '/api/user/progress/15?season=1&episode=3', "initial GET includes season & episode: " + calls[0].url);
    assert(BochflixProgressTracker._internal.getState().season === 1, "state exposes season=1");
    assert(BochflixProgressTracker._internal.getState().episode === 3, "state exposes episode=3");

    vListeners.playing();
    nowMs += 10000;
    vListeners.pause();
    drainMicrotasks();
    assert(calls[1].method === 'POST', "POST triggered on pause");
    assert(calls[1].body.movie_id === 15 && calls[1].body.position === 2040 && calls[1].body.season === 1 && calls[1].body.episode === 3,
        "POST payload contains season=1, episode=3: " + JSON.stringify(calls[1].body));

    // 2. Обычный фильм -> GET и POST без season/episode
    calls.length = 0;
    video.currentTime = 120;
    BochflixProgressTracker.attach(video, { movieId: 1, isTrailer: false });
    drainMicrotasks();
    assert(calls[0].url === '/api/user/progress/1', "movie GET omits season/episode");
    vListeners.playing();
    nowMs += 10000;
    BochflixProgressTracker._internal.sendTick();
    drainMicrotasks();
    assert(calls[1].body.movie_id === 1 && calls[1].body.position === 120, "movie POST sends movie_id and position");
    assert(!('season' in calls[1].body) && !('episode' in calls[1].body), "movie POST omits season and episode keys");
    """.replace("__TRACKER_JS__", tracker_js)
    _run_jsc_script(tmp_path, "test_progress_tracker_episode.js", harness)


def test_js_share_widget_optimistic_skeleton_and_series_card(tmp_path):
    """library.js в JSC: мгновенное открытие виджета со скелетоном, откат при ошибке и URL серии в Continue Watching."""
    lib_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    globalThis.setTimeout = () => 1;
    globalThis.clearTimeout = () => {};
    function assert(c, m) { if (!c) throw new Error("ASSERT FAILED: " + m); }

    const byId = {};
    function createClassList(el) {
        const set = new Set();
        return {
            _set: set,
            add: (...cls) => cls.forEach((c) => { set.add(c); el._className = Array.from(set).join(' '); }),
            remove: (...cls) => cls.forEach((c) => { set.delete(c); el._className = Array.from(set).join(' '); }),
            contains: (c) => set.has(c),
            toggle: (c, force) => {
                if (force === undefined ? !set.has(c) : Boolean(force)) { set.add(c); } else { set.delete(c); }
                el._className = Array.from(set).join(' ');
                return set.has(c);
            },
        };
    }
    function createNode(tag) {
        const listeners = {};
        const el = {
            tagName: String(tag).toUpperCase(),
            _id: '', _className: '', textContent: '', value: '', href: '', hidden: false,
            disabled: false, inert: false, attrs: {}, dataset: {}, style: {}, children: [],
            clientWidth: 400, clientHeight: 160,
            getBoundingClientRect: () => ({ left: 10, top: 10, width: 120, height: 44 }),
            get id() { return el._id; },
            set id(v) { el._id = String(v); if (v) byId[v] = el; },
            get className() { return el._className; },
            set className(v) { el._className = String(v); el.classList._set.clear(); el._className.split(/\s+/).filter(Boolean).forEach((c) => el.classList._set.add(c)); },
            set innerHTML(h) { el._innerHTML = String(h); if (h === '') el.children = []; },
            get innerHTML() { return el._innerHTML || ''; },
            setAttribute: (k, v) => { el.attrs[k] = String(v); if (k === 'class') el.className = String(v); if (k === 'id') el.id = String(v); },
            getAttribute: (k) => (k === 'class' ? Array.from(el.classList._set).join(' ') : (el.attrs[k] || null)),
            appendChild: (c) => {
                if (c && c._isFrag) {
                    c.children.forEach((item) => el.children.push(item));
                } else if (c) {
                    el.children.push(c);
                }
                return c;
            },
            addEventListener: (ev, fn) => { listeners[ev] = listeners[ev] || []; listeners[ev].push(fn); },
            removeEventListener: () => {},
            click: () => (listeners.click || []).forEach((fn) => fn({ target: el, preventDefault: () => {}, stopPropagation: () => {}, stopImmediatePropagation: () => {} })),
            querySelector: (sel) => el.querySelectorAll(sel)[0] || null,
            querySelectorAll: (sel) => {
                const out = [];
                const cls = sel.startsWith('.') ? sel.slice(1) : null;
                (function walk(node) {
                    (node.children || []).forEach((ch) => {
                        if (cls && ch.classList && ch.classList.contains(cls)) out.push(ch);
                        walk(ch);
                    });
                })(el);
                return out;
            },
        };
        el.classList = createClassList(el);
        return el;
    }

    ['library-guest-state', 'library-sections', 'library-tabs', 'favorites-section-title',
     'public-readonly-badge', 'section-continue', 'section-favorites', 'section-watch-later',
     'section-history', 'favorites-share-slot', 'grid-continue', 'footer-continue',
     'grid-favorites', 'footer-favorites', 'grid-watch-later', 'footer-watch-later',
     'grid-history', 'footer-history', 'btn-clear-history'].forEach((id) => {
        const n = createNode('div'); n.id = id;
    });

    const tabContinueBtn = createNode('button');
    tabContinueBtn.setAttribute('data-lib-tab', 'continue');

    globalThis.document = {
        readyState: 'complete', hidden: false, title: '',
        getElementById: (id) => byId[id] || null,
        querySelector: () => null,
        querySelectorAll: (sel) => (sel === '[data-lib-tab]' ? [tabContinueBtn] : []),
        createElement: (t) => createNode(t),
        createElementNS: (_ns, t) => createNode(t),
        createDocumentFragment: () => ({ _isFrag: true, children: [], appendChild(c) { this.children.push(c); } }),
        addEventListener: () => {}, removeEventListener: () => {},
    };
    globalThis.addEventListener = () => {};
    globalThis.location = { protocol: 'http:', hostname: 'localhost', port: '8080', origin: 'http://localhost:8080', search: '', hash: '' };
    globalThis.history = { replaceState: () => {} };
    globalThis.URLSearchParams = function () { return { get: () => '' }; };

    let resolveEnable = null;
    let rejectEnable = null;
    let failNextEnable = false;
    globalThis.BochflixAuth = {
        init: async () => {},
        isAuthenticated: () => true,
        apiFetch: (url) => {
            if (url === '/api/user/share') {
                return Promise.resolve({ ok: true, status: 200, json: async () => ({ enabled: false, token: null, share_url: null }) });
            }
            if (url === '/api/user/share/enable') {
                return new Promise((res, rej) => { resolveEnable = res; rejectEnable = rej; });
            }
            if (url === '/api/user/history?unfinished_only=true&limit=20&offset=0') {
                return Promise.resolve({
                    ok: true, status: 200,
                    json: async () => ({
                        items: [{ id: 15, pnr: 'HSWHQ0', title: 'Квест Вижна', is_series: true, season: 1, episode: 3, position: 2040, finished: false }],
                        limit: 20, offset: 0, has_more: false,
                    }),
                });
            }
            return Promise.resolve({ ok: true, status: 200, json: async () => ({ items: [], limit: 20, offset: 0, has_more: false }) });
        },
    };
    globalThis.BochflixUserData = { init: async () => {}, isFavorite: () => false, isWatchLater: () => false, syncAllButtons: () => {}, showNotice: () => {} };

    __LIB_JS__
    drainMicrotasks();

    const slot = byId['favorites-share-slot'];
    const widget = slot.querySelector('.share__widget');
    const inputWrap = slot.querySelector('.share__widget--input-wrap');
    assert(widget.classList.contains('share__widget--disabled'), "initially collapsed");
    assert(inputWrap.querySelector('.share__widget--skeleton') !== null, "skeleton element exists");

    // Синхронно при клике "Включить" ДО ответа сервера окно уже раскрыто и показывается скелетон
    byId['btn-share-toggle'].click();
    assert(!widget.classList.contains('share__widget--disabled'), "widget expands synchronously before backend response");
    assert(inputWrap.classList.contains('is-loading'), "inputWrap shows skeleton loading immediately");
    assert(byId['share-link-input'].value === '', "input text hidden during skeleton loading");

    // 1. При ошибке сервера виджет аккуратно откатывается обратно
    rejectEnable(new Error('network error'));
    drainMicrotasks();
    assert(widget.classList.contains('share__widget--disabled'), "widget rolls back to collapsed on failure");
    assert(!inputWrap.classList.contains('is-loading'), "loading cleared on failure");

    // 2. Повторное включение -> успех -> ссылка отрисована, скелетон снят
    byId['btn-share-toggle'].click();
    assert(!widget.classList.contains('share__widget--disabled') && inputWrap.classList.contains('is-loading'), "optimistic on retry");
    resolveEnable({ ok: true, status: 200, json: async () => ({ enabled: true, token: 'OPTIMISTIC_TOK', share_url: '/HTML/library.html?share=OPTIMISTIC_TOK' }) });
    drainMicrotasks();
    assert(!inputWrap.classList.contains('is-loading'), "skeleton removed after token resolves");
    assert(byId['share-link-input'].value.includes('OPTIMISTIC_TOK'), "resolved link rendered cleanly");

    // 3. Проверка карточки сериала в разделе "Продолжить просмотр" (season=1, episode=3, t=2040)
    tabContinueBtn.click();
    drainMicrotasks();
    const continueCard = byId['grid-continue'].children[0];
    assert(continueCard && continueCard.href === 'movie.html?id=15&season=1&episode=3&t=2040',
        "series Continue Watching card href must include season, episode, t: " + (continueCard && continueCard.href));
    assert(continueCard.innerHTML.includes('3 сер.') && continueCard.innerHTML.includes('34:00'),
        "badge shows episode and time");
    """.replace("__LIB_JS__", lib_js)
    _run_jsc_script(tmp_path, "test_share_optimistic_and_series_card.js", harness)


def test_ui_fixes_catalog_mobile_episode_16_9_series_button_and_player_watch_later(tmp_path):
    """Проверка правок 2, 3, 4 и 5: каталог на мобильных, превью серий 16:9, кнопка продолжить для сериала и верхняя кнопка Позже в плеере."""
    # 2. Каталог на мобильных: сетка и карточки как в «Продолжить просмотр»
    cat_opt = Path("front-end/STYLES/catalog-optimize.css").read_text(encoding="utf-8")
    cat_html = Path("front-end/HTML/catalog.html").read_text(encoding="utf-8")
    mobile_cat = cat_opt.split("@media (max-width: 767px)")[1].split("@media")[0]
    assert "grid-template-columns: repeat(2, minmax(0, 1fr));" in mobile_cat
    assert "padding: 4px 0 24px;" in mobile_cat
    assert "aspect-ratio: 2 / 3;" in mobile_cat
    assert "border: 1px solid grey;" in mobile_cat
    assert "catalog-optimize.css?v=2" in cat_html

    # 3 и 4. Инфо-страница: строгий 16:9 превью серий + единый стиль «Смотреть»/«Продолжить» для сериала + без 6:5 у серий
    info_css = Path("front-end/STYLES/informaton.css").read_text(encoding="utf-8")
    info_opt = Path("front-end/STYLES/information-optimize.css").read_text(encoding="utf-8")
    info_html = Path("front-end/HTML/information.html").read_text(encoding="utf-8")
    info_js = Path("front-end/JS/information.js").read_text(encoding="utf-8")
    assert "aspect-ratio: 16 / 9;" in info_css
    assert ".main__episode-video" in info_css and "aspect-ratio: 16 / 9;" in info_css.split(".main__episode-video")[1].split("}")[0]
    assert info_opt.count("aspect-ratio: 16 / 9;") >= 2
    assert ".main.is-series-page .main__info--duration" in info_css
    assert ".main.is-series-page .main__top-btn--watch" not in info_css
    assert ".main.is-series-page .main__top--mobile-play" not in info_css
    assert ".main.has-series-resume .main__top--mobile-play" not in info_opt
    assert "Продолжить просмотр" not in info_js
    assert "setWatchLabel('Продолжить')" in info_js and "setWatchLabel('Смотреть')" in info_js
    assert "informaton.css?v=3" in info_html
    assert "information-optimize.css?v=3" in info_html
    assert "information.js?v=3" in info_html

    # Проверка helper-функций information.js через JSC
    info_harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    globalThis.innerWidth = 375;
    function assert(c, m) { if (!c) throw new Error("ASSERT FAILED: " + m); }
    globalThis.document = { readyState: 'loading', addEventListener: () => {} };
    globalThis.location = { protocol: 'http:', hostname: 'localhost', port: '8080', search: '?id=15' };
    globalThis.URLSearchParams = function () {
        const pairs = [];
        return {
            set: (k, v) => {
                const idx = pairs.findIndex((p) => p[0] === k);
                if (idx >= 0) pairs[idx][1] = String(v);
                else pairs.push([k, String(v)]);
            },
            toString: () => pairs.map(([k, v]) => encodeURIComponent(k) + '=' + encodeURIComponent(v)).join('&'),
        };
    };
    __INFO_JS__

    // Превью серий игнорирует banner_mobile_url / mobile_poster на мобильной ширине 375
    const poster = window.BochflixInfoHelpers.resolveEpisodePreviewPoster(
        { banner_mobile_url: '/mobile_6x5.webp', mobile_poster: '/mobile_6x5.webp', banner_desktop_url: '/desktop_16x9.webp' },
        {}
    );
    assert(poster === '/desktop_16x9.webp', "episode preview must pick 16:9 desktop banner on 375px screen, got: " + poster);
    const posterFallback = window.BochflixInfoHelpers.resolveEpisodePreviewPoster(
        { banner_mobile_url: '/mobile_6x5.webp', mobile_poster: '/mobile_6x5.webp' },
        {}
    );
    assert(!posterFallback.includes('6x5'), "episode preview must never fall back to mobile 6:5 banner: " + posterFallback);

    // findLastUnfinishedEpisode пропускает finished=true и выбирает самую свежую начатую серию
    const movie = { id: 15, is_series: true, episodes: [{ season: 1, episode: 1 }, { season: 1, episode: 2 }, { season: 1, episode: 3 }, { season: 1, episode: 4 }] };
    const picked = window.BochflixInfoHelpers.findLastUnfinishedEpisode({
        episodes: [
            { season: 1, episode: 4, position: 3800, finished: true, updated_at: '2026-12-04T10:00:00Z' },
            { season: 1, episode: 3, position: 2040, finished: false, updated_at: '2026-12-04T09:00:00Z' },
            { season: 1, episode: 2, position: 500, finished: false, updated_at: '2026-12-04T08:00:00Z' },
        ],
    }, movie);
    assert(picked && picked.season === 1 && picked.episode === 3 && picked.position === 2040,
        "must skip finished S1E4 and pick latest unfinished S1E3");

    const nonePicked = window.BochflixInfoHelpers.findLastUnfinishedEpisode({
        episodes: [{ season: 1, episode: 1, position: 2500, finished: true, updated_at: '2026-12-04T10:00:00Z' }],
    }, movie);
    assert(nonePicked === null, "all finished episodes -> null");

    const url = window.BochflixInfoHelpers.buildPlayerUrl(movie, { season: 1, episode: 3, startSec: 2040 });
    assert(url.includes('id=15') && url.includes('season=1') && url.includes('episode=3') && url.includes('t=2040'),
        "player url must encode season, episode, t: " + url);

    const firstEp = window.BochflixInfoHelpers.getFirstSeriesEpisode({
        episodes: [{ season: 2, episode: 1 }, { season: 1, episode: 3 }, { season: 1, episode: 1 }]
    });
    assert(firstEp && firstEp.season === 1 && firstEp.episode === 1,
        "getFirstSeriesEpisode must pick earliest season & episode");
    """.replace("__INFO_JS__", info_js)
    _run_jsc_script(tmp_path, "test_info_helpers.js", info_harness)

    # 5. Плеер movie.html: кнопка #btn-watch-later в .player-top-right и отсутствует в .player-actions-left
    movie_html = Path("front-end/HTML/movie.html").read_text(encoding="utf-8")
    top_right = movie_html.split('<div class="player-top-right">')[1].split("</header>")[0]
    actions_left = movie_html.split('<div class="player-actions-left">')[1].split('<div class="player-actions-right">')[0]
    assert 'id="btn-watch-later"' in top_right
    assert top_right.index('id="btn-watch-later"') < top_right.index('id="speed-control"') < top_right.index('id="volume-control"')
    assert 'id="btn-watch-later"' not in actions_left
    assert "movie.css?v=2" in movie_html
    assert "progress-tracker.js?v=2" in movie_html
    assert "movie.js?v=2" in movie_html


def test_header_autohide_aside_collapsed_and_share_popover_icons_wave(tmp_path):
    """Проверка автоскрытия шапки при закрытом aside в библиотеке и обновлённого поповера Поделиться."""
    lib_css = Path("front-end/STYLES/library.css").read_text(encoding="utf-8")
    lib_html = Path("front-end/HTML/library.html").read_text(encoding="utf-8")
    lib_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")

    assert "library.css?v=7" in lib_html
    assert "library.js?v=11" in lib_html

    # 1. CSS и JS для шапки: автоскрытие работает и на свёрнутом сайдбаре, и на мобильной ширине (без !important на transform)
    assert "pointer-events: none !important;" in lib_css.split(".header.header--hidden")[1].split("}")[0]
    mobile_header_block = lib_css.split("@media (max-width: 767px)")[1].split(".header {")[1].split("}")[0]
    assert "transform: translateY(0);" in mobile_header_block
    assert "transform: translateY(0) !important;" not in mobile_header_block
    assert "transition: transform .3s ease;" in mobile_header_block
    assert "capture: true" in lib_js
    assert "transitionDelay = '0s'" in lib_js

    # 2. CSS поповера Поделиться: override [hidden] (grid !important), крестик 0.4 -> 1 при hover + 3px рамка + выдвижение сверху вниз + фон точек
    hidden_block = lib_css.split(".share__popover.share__popover[hidden]")[1].split("}")[0]
    assert "display: grid !important;" in hidden_block
    assert "grid-template-rows: 0fr;" in hidden_block
    assert "grid-template-rows: 1fr;" in lib_css.split(".share__popover.is-open:not([hidden])")[1].split("}")[0]
    assert "transform: translateY(-100%);" in lib_css.split(".share__popover-card {")[1].split("}")[0]
    assert "transform: translateY(0);" in lib_css.split(".share__popover.is-open:not([hidden]) .share__popover-card {")[1].split("}")[0]
    close_css = lib_css.split(".share__popover-close {")[1].split("}")[0]
    assert "border: 3px solid" in close_css
    assert "opacity: 0.4;" in lib_css.split(".share__popover-close svg {")[1].split("}")[0]
    assert "opacity: 1;" in lib_css.split(".share__popover-close:hover svg {")[1].split("}")[0]
    assert ".share__popover-bg" in lib_css and ".share__popover-dots" in lib_css
    # Проверка порядка в openPopover: hidden=false -> layout flush -> classList.add('is-open')
    open_pop_body = lib_js.split("function openPopover()")[1].split("function clearRevealTimer")[0]
    assert open_pop_body.index("popover.hidden = false;") < open_pop_body.index("getBoundingClientRect") < open_pop_body.index("popover.classList.add('is-open')")

    # 3. JSC-тест поведения scroll-hide и DOM обновлённого поповера (иконки каналов, крестик 3.2px, волны точек)
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    globalThis.innerWidth = 1440;
    globalThis.scrollY = 0;
    globalThis.setTimeout = () => 1;
    globalThis.clearTimeout = () => {};
    function assert(c, m) { if (!c) throw new Error("ASSERT FAILED: " + m); }

    const byId = {};
    const bySelector = {};
    function createClassList(el) {
        const set = new Set();
        return {
            _set: set,
            add: (...cls) => cls.forEach((c) => { set.add(c); el._className = Array.from(set).join(' '); }),
            remove: (...cls) => cls.forEach((c) => { set.delete(c); el._className = Array.from(set).join(' '); }),
            contains: (c) => set.has(c),
            toggle: (c, force) => {
                if (force === undefined ? !set.has(c) : Boolean(force)) set.add(c);
                else set.delete(c);
                el._className = Array.from(set).join(' ');
                return set.has(c);
            },
        };
    }
    function createNode(tag) {
        const listeners = {};
        const el = {
            tagName: String(tag).toUpperCase(),
            _id: '', _className: '', textContent: '', value: '', href: '', hidden: false,
            disabled: false, inert: false, attrs: {}, dataset: {}, style: {}, children: [],
            clientWidth: 400, clientHeight: 160,
            getBoundingClientRect: () => ({ left: 10, top: 10, width: 120, height: 44 }),
            get id() { return el._id; },
            set id(v) { el._id = String(v); if (v) byId[v] = el; },
            get className() { return el._className; },
            set className(v) { el._className = String(v); el.classList._set.clear(); el._className.split(/\s+/).filter(Boolean).forEach((c) => el.classList._set.add(c)); },
            set innerHTML(h) { el._innerHTML = String(h); if (h === '') el.children = []; },
            get innerHTML() { return el._innerHTML || ''; },
            setAttribute: (k, v) => { el.attrs[k] = String(v); if (k === 'class') el.className = String(v); if (k === 'id') el.id = String(v); },
            getAttribute: (k) => (k === 'class' ? Array.from(el.classList._set).join(' ') : (el.attrs[k] || null)),
            appendChild: (c) => { el.children.push(c); return c; },
            addEventListener: (ev, fn) => { listeners[ev] = listeners[ev] || []; listeners[ev].push(fn); },
            removeEventListener: () => {},
            click: () => (listeners.click || []).forEach((fn) => fn({ target: el, preventDefault: () => {}, stopPropagation: () => {}, stopImmediatePropagation: () => {} })),
            querySelector: (sel) => el.querySelectorAll(sel)[0] || null,
            querySelectorAll: (sel) => {
                const out = [];
                const cls = sel.startsWith('.') ? sel.slice(1) : null;
                (function walk(node) {
                    (node.children || []).forEach((ch) => {
                        if (cls && ch.classList && ch.classList.contains(cls)) out.push(ch);
                        walk(ch);
                    });
                })(el);
                return out;
            },
        };
        el.classList = createClassList(el);
        return el;
    }

    ['library-guest-state', 'library-sections', 'library-tabs', 'favorites-section-title',
     'public-readonly-badge', 'section-continue', 'section-favorites', 'section-watch-later',
     'section-history', 'favorites-share-slot', 'grid-continue', 'footer-continue',
     'grid-favorites', 'footer-favorites', 'grid-watch-later', 'footer-watch-later',
     'grid-history', 'footer-history', 'btn-clear-history'].forEach((id) => {
        const n = createNode('div'); n.id = id;
    });

    const wrapperEl = createNode('div');
    wrapperEl.className = 'wrapper';
    const headerEl = createNode('header');
    headerEl.className = 'header';
    const arrowAsideEl = createNode('div');
    arrowAsideEl.className = 'aside__top-arrow';
    bySelector['.wrapper'] = wrapperEl;
    bySelector['.header'] = headerEl;
    bySelector['.aside__top-arrow'] = arrowAsideEl;

    const copiedTexts = [];
    let rafCalls = 0;
    globalThis.requestAnimationFrame = () => { rafCalls += 1; return rafCalls; };
    globalThis.cancelAnimationFrame = () => {};
    globalThis.navigator = {
        clipboard: {
            writeText: async (txt) => { copiedTexts.push(txt); },
        },
    };

    const winListeners = {};
    globalThis.addEventListener = (ev, fn) => {
        winListeners[ev] = winListeners[ev] || [];
        winListeners[ev].push(fn);
    };
    globalThis.document = {
        readyState: 'complete', hidden: false, title: '',
        scrollingElement: { scrollTop: 0 },
        body: { scrollTop: 0 },
        getElementById: (id) => byId[id] || null,
        querySelector: (sel) => bySelector[sel] || null,
        querySelectorAll: () => [],
        createElement: (t) => createNode(t),
        createElementNS: (_ns, t) => createNode(t),
        addEventListener: () => {}, removeEventListener: () => {},
    };
    globalThis.location = { protocol: 'http:', hostname: 'localhost', port: '8080', origin: 'http://localhost:8080', search: '', hash: '' };
    globalThis.history = { replaceState: () => {} };
    globalThis.URLSearchParams = function () { return { get: () => '' }; };
    globalThis.BochflixAuth = {
        init: async () => {},
        isAuthenticated: () => true,
        apiFetch: async (url) => {
            if (url === '/api/user/share') {
                return { ok: true, status: 200, json: async () => ({ enabled: true, token: 'POP_TEST_TOK', share_url: '/HTML/library.html?share=POP_TEST_TOK' }) };
            }
            return { ok: true, status: 200, json: async () => ({ items: [], limit: 20, offset: 0, has_more: false }) };
        },
    };
    globalThis.BochflixUserData = { init: async () => {}, isFavorite: () => false, isWatchLater: () => false, syncAllButtons: () => {}, showNotice: () => {} };

    __LIB_JS__
    drainMicrotasks();

    // Проверка скрытия .header при свёрнутом сайдбаре
    arrowAsideEl.click();
    assert(wrapperEl.classList.contains('wrapper--aside-collapsed'), "aside collapsed on arrow click");
    globalThis.scrollY = 220;
    (winListeners.scroll || []).forEach((fn) => fn());
    assert(headerEl.classList.contains('header--hidden'), "header hides when scrolling down with collapsed aside");
    globalThis.scrollY = 140;
    (winListeners.scroll || []).forEach((fn) => fn());
    assert(!headerEl.classList.contains('header--hidden'), "header reveals on scroll up");

    // Проверка поповера Поделиться
    byId['btn-share-native'].click();
    const pop = byId['share-fallback-popover'];
    assert(pop.hidden === false && pop.classList.contains('is-open'), "popover opens smoothly with .is-open");
    assert(pop.querySelector('.share__popover-bg') !== null && pop.querySelector('.share__popover-dots') !== null,
        "popover contains duplicated dot-wave background SVG");
    const closeBtn = pop.querySelector('.share__popover-close');
    const closeSvg = closeBtn && closeBtn.children[0];
    assert(closeSvg && closeSvg.attrs['stroke-width'] === '3.2', "close cross stroke-width is bold 3.2px");

    const icons = pop.querySelectorAll('.share__popover-item--icon');
    assert(icons.length === 7, "all 7 channels rendered as icon buttons");
    icons.forEach((node) => {
        assert(node.textContent === '' && node.children[0] && node.children[0].tagName === 'SVG',
            "channel button must be icon-only SVG: " + node.getAttribute('data-share-channel'));
        assert(Boolean(node.getAttribute('aria-label')), "icon channel keeps accessible label");
    });

    const copyBtn = pop.querySelector('.share__popover-copy');
    assert(copyBtn && copyBtn.textContent === 'Скопировать', "copy CTA stays Скопировать");
    const rafBeforeCopy = rafCalls;
    copyBtn.click();
    drainMicrotasks();
    assert(copiedTexts.length === 1 && copiedTexts[0].includes('POP_TEST_TOK'), "copy button copies link");
    assert(pop.hidden === false && pop.classList.contains('is-open'), "copy keeps popover open so radial dot-wave plays");
    assert(rafCalls >= rafBeforeCopy, "radial wave scheduled on copy click");
    closeBtn.click();
    assert(pop.hidden === true && !pop.classList.contains('is-open'), "close button collapses popover");
    """.replace("__LIB_JS__", lib_js)
    _run_jsc_script(tmp_path, "test_header_autohide_and_share_popover.js", harness)


def test_unified_og_share_cover_and_meta_tags(tmp_path):
    """Единая OG-обложка 1200x630, Open Graph/Twitter метатеги и передача файла в Web Share API."""
    from PIL import Image

    og_path = Path("front-end/IMAGES/og/bochflix-share-og.png")
    assert og_path.is_file()
    with Image.open(og_path) as im:
        assert im.format == "PNG"
        assert im.size == (1200, 630)

    for html_path in (
        Path("front-end/HTML/library.html"),
        Path("front-end/HTML/favorites.html"),
        Path("front-end/HTML/index.html"),
    ):
        html = html_path.read_text(encoding="utf-8")
        assert 'property="og:image" content="/IMAGES/og/bochflix-share-og.png"' in html
        assert 'property="og:image:width" content="1200"' in html
        assert 'property="og:image:height" content="630"' in html
        assert 'name="twitter:card" content="summary_large_image"' in html
        assert 'name="twitter:image" content="/IMAGES/og/bochflix-share-og.png"' in html

    lib_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")
    harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    globalThis.setTimeout = () => 1;
    globalThis.clearTimeout = () => {};
    function assert(c, m) { if (!c) throw new Error("ASSERT FAILED: " + m); }

    const byId = {};
    function createClassList(el) {
        const set = new Set();
        return {
            _set: set,
            add: (...cls) => cls.forEach((c) => { set.add(c); el._className = Array.from(set).join(' '); }),
            remove: (...cls) => cls.forEach((c) => { set.delete(c); el._className = Array.from(set).join(' '); }),
            contains: (c) => set.has(c),
            toggle: (c, force) => {
                if (force === undefined ? !set.has(c) : Boolean(force)) set.add(c);
                else set.delete(c);
                el._className = Array.from(set).join(' ');
                return set.has(c);
            },
        };
    }
    function createNode(tag) {
        const listeners = {};
        const el = {
            tagName: String(tag).toUpperCase(),
            _id: '', _className: '', textContent: '', value: '', href: '', hidden: false,
            disabled: false, inert: false, attrs: {}, dataset: {}, style: {}, children: [],
            clientWidth: 400, clientHeight: 160,
            getBoundingClientRect: () => ({ left: 10, top: 10, width: 120, height: 44 }),
            get id() { return el._id; },
            set id(v) { el._id = String(v); if (v) byId[v] = el; },
            get className() { return el._className; },
            set className(v) { el._className = String(v); el.classList._set.clear(); el._className.split(/\s+/).filter(Boolean).forEach((c) => el.classList._set.add(c)); },
            set innerHTML(h) { el._innerHTML = String(h); if (h === '') el.children = []; },
            get innerHTML() { return el._innerHTML || ''; },
            setAttribute: (k, v) => { el.attrs[k] = String(v); if (k === 'class') el.className = String(v); if (k === 'id') el.id = String(v); },
            getAttribute: (k) => (k === 'class' ? Array.from(el.classList._set).join(' ') : (el.attrs[k] || null)),
            appendChild: (c) => { el.children.push(c); return c; },
            addEventListener: (ev, fn) => { listeners[ev] = listeners[ev] || []; listeners[ev].push(fn); },
            removeEventListener: () => {},
            click: () => (listeners.click || []).forEach((fn) => fn({ target: el, preventDefault: () => {}, stopPropagation: () => {}, stopImmediatePropagation: () => {} })),
            querySelector: () => null,
            querySelectorAll: () => [],
        };
        el.classList = createClassList(el);
        return el;
    }

    ['library-guest-state', 'library-sections', 'library-tabs', 'favorites-section-title',
     'public-readonly-badge', 'section-continue', 'section-favorites', 'section-watch-later',
     'section-history', 'favorites-share-slot', 'grid-continue', 'footer-continue',
     'grid-favorites', 'footer-favorites', 'grid-watch-later', 'footer-watch-later',
     'grid-history', 'footer-history', 'btn-clear-history'].forEach((id) => {
        const n = createNode('div'); n.id = id;
    });

    globalThis.document = {
        readyState: 'complete', hidden: false, title: '',
        getElementById: (id) => byId[id] || null,
        querySelector: () => null, querySelectorAll: () => [],
        createElement: (t) => createNode(t),
        createElementNS: (_ns, t) => createNode(t),
        addEventListener: () => {}, removeEventListener: () => {},
    };
    globalThis.addEventListener = () => {};
    globalThis.location = { protocol: 'http:', hostname: 'localhost', port: '8080', origin: 'http://localhost:8080', search: '', hash: '' };
    globalThis.history = { replaceState: () => {} };
    globalThis.URLSearchParams = function () { return { get: () => '' }; };

    globalThis.File = function (parts, name, opts) {
        this.parts = parts; this.name = name; this.type = (opts && opts.type) || ''; this.size = 1234;
    };
    const fetchedUrls = [];
    globalThis.fetch = async (url) => {
        fetchedUrls.push(url);
        return { ok: true, blob: async () => ({ size: 1234, type: 'image/png' }) };
    };

    const sharedPayloads = [];
    let failFileShare = false;
    globalThis.navigator = {
        canShare: (p) => Boolean(p && (p.files ? p.files.length > 0 : p.url)),
        share: async (p) => {
            sharedPayloads.push(p);
            if (p.files && failFileShare) {
                throw new Error('files rejected');
            }
        },
    };

    globalThis.BochflixAuth = {
        init: async () => {},
        isAuthenticated: () => true,
        apiFetch: async (url) => {
            if (url === '/api/user/share') {
                return { ok: true, status: 200, json: async () => ({ enabled: true, token: 'OG_SHARE_TOK', share_url: '/HTML/library.html?share=OG_SHARE_TOK' }) };
            }
            return { ok: true, status: 200, json: async () => ({ items: [], limit: 20, offset: 0, has_more: false }) };
        },
    };
    globalThis.BochflixUserData = { init: async () => {}, isFavorite: () => false, isWatchLater: () => false, syncAllButtons: () => {}, showNotice: () => {} };

    __LIB_JS__
    drainMicrotasks();

    assert(fetchedUrls.includes('../IMAGES/og/bochflix-share-og.png'), "OG share cover preloaded");

    // 1. При поддержке Web Share с файлами передаётся обложка + ссылка
    byId['btn-share-native'].click();
    drainMicrotasks();
    assert(sharedPayloads.length === 1 && Array.isArray(sharedPayloads[0].files) && sharedPayloads[0].files.length === 1,
        "Web Share payload attaches preloaded OG cover File");
    assert(sharedPayloads[0].files[0].name === 'bochflix-share.png', "File name is bochflix-share.png");
    assert(sharedPayloads[0].url.includes('OG_SHARE_TOK'), "Web Share payload keeps share URL");

    // 2. Если передача files отклоняется устройством -> автоматический фоллбэк на URL-only Web Share
    sharedPayloads.length = 0;
    failFileShare = true;
    byId['btn-share-native'].click();
    drainMicrotasks();
    assert(sharedPayloads.length === 2, "retried once with URL-only payload");
    assert(Array.isArray(sharedPayloads[0].files) && !sharedPayloads[1].files && sharedPayloads[1].url.includes('OG_SHARE_TOK'),
        "second attempt omits files and keeps share URL");
    """.replace("__LIB_JS__", lib_js)
    _run_jsc_script(tmp_path, "test_og_web_share_file.js", harness)


def test_desktop_tablet_aside_and_header_active_state_and_home_scroll(tmp_path):
    """Проверка активного состояния бокового/верхнего меню на index и library, отступов и возврата наверх по «Главная»."""
    idx_html = Path("front-end/HTML/index.html").read_text(encoding="utf-8")
    lib_html = Path("front-end/HTML/library.html").read_text(encoding="utf-8")
    style_css = Path("front-end/STYLES/style.css").read_text(encoding="utf-8")
    lib_css = Path("front-end/STYLES/library.css").read_text(encoding="utf-8")
    script_js = Path("front-end/JS/script.js").read_text(encoding="utf-8")
    lib_js = Path("front-end/JS/library.js").read_text(encoding="utf-8")

    # 1. HTML: на index.html активен только пункт «Главная» в aside и header__center; на library.html — «Избранное»
    assert idx_html.count('class="aside__home-item aside-item is-active"') == 1
    assert '<div class="aside__home-item aside-item is-active">\n                    <img src="../IMAGES/icons/home_line.svg"' in idx_html
    assert '<div class="header__center-item is-active">Главная</div>' in idx_html
    assert 'class="aside__home-item aside-item is-active" data-lib-tab="favorites"' in lib_html
    assert 'class="header__center-item is-active" data-lib-tab="favorites"' in lib_html

    # 2. CSS: для style.css и library.css — gap >= 10px в списках aside, активное состояние .aside-item.is-active (scale, фон, смена иконки), .header__center-item.is-active
    for name, css in [("style.css", style_css), ("library.css", lib_css)]:
        aside_list_block = css.split(".aside__home,\n.aside__library {")[1].split("}")[0]
        assert "gap: 10px;" in aside_list_block, f"gap: 10px missing in {name}"
        active_block = css.split(".aside-item.is-active {")[1].split("}")[0]
        assert "opacity: 1;" in active_block, f"opacity: 1 missing in .aside-item.is-active of {name}"
        assert "transform: scale(1.1);" in active_block, f"scale(1.1) missing in .aside-item.is-active of {name}"
        assert "background-color: rgba(255, 255, 255, 0.1);" in active_block, f"highlight bg missing in {name}"
        assert ".aside__home-item.is-active .aside__home-item-img" in css, f"active icon hide missing in {name}"
        assert ".aside__home-item.is-active .aside__home-item-img--hover" in css, f"active filled icon show missing in {name}"
        header_active_block = css.split(".header__center-item.is-active {")[1].split("}")[0]
        assert "opacity: 1;" in header_active_block, f"header__center-item.is-active opacity: 1 missing in {name}"

    # 3. JSC-проверка: клик по «Главная» на index.html плавно скроллит вверх и снимает header--hidden
    script_harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    globalThis.innerWidth = 1024;
    globalThis.scrollY = 480;
    let scrolledOpts = null;
    globalThis.scrollTo = (opts) => { scrolledOpts = opts; globalThis.scrollY = 0; };
    globalThis.matchMedia = () => ({ matches: false });
    globalThis.setTimeout = () => 1;
    globalThis.clearTimeout = () => {};
    globalThis.requestAnimationFrame = (fn) => { fn(); return 1; };
    globalThis.MutationObserver = function () { return { observe: () => {}, disconnect: () => {} }; };
    globalThis.ResizeObserver = function () { return { observe: () => {}, disconnect: () => {} }; };
    globalThis.DOMMatrix = function () { this.m41 = 0; };
    globalThis.getComputedStyle = () => ({ columnGap: '0', transform: 'none' });
    globalThis.localStorage = { getItem: () => null, setItem: () => {} };

    function makeClassList(initial) {
        const s = new Set(initial || []);
        return {
            add: (...cls) => cls.forEach((c) => s.add(c)),
            remove: (...cls) => cls.forEach((c) => s.delete(c)),
            contains: (c) => s.has(c),
            toggle: (c, f) => (f === undefined ? (s.has(c) ? (s.delete(c), false) : (s.add(c), true)) : (f ? (s.add(c), true) : (s.delete(c), false))),
        };
    }
    function makeEl(cls, text) {
        const listeners = {};
        return {
            classList: makeClassList(cls ? cls.split(/\s+/) : []),
            style: {},
            textContent: text || '',
            addEventListener: (ev, fn) => { listeners[ev] = listeners[ev] || []; listeners[ev].push(fn); },
            click: () => (listeners.click || []).forEach((fn) => fn({ preventDefault: () => {} })),
            querySelector: (sel) => (sel === '.aside__item-text' ? { textContent: text || '' } : null),
            querySelectorAll: () => [],
            setAttribute: () => {},
        };
    }

    const wrapperEl = makeEl('wrapper');
    const headerEl = makeEl('header header--hidden');
    const arrowEl = makeEl('aside__top-arrow');
    const asideHome = makeEl('aside__home-item aside-item', 'Главная');
    const headerHome = makeEl('header__center-item', 'Главная');
    const scrollingEl = { scrollTop: 480, scrollTo: (opts) => { scrollingEl.scrollTop = opts.top; } };
    const bodyEl = { scrollTop: 480, scrollTo: (opts) => { bodyEl.scrollTop = opts.top; } };

    const winListeners = {};
    globalThis.addEventListener = (ev, fn) => { winListeners[ev] = winListeners[ev] || []; winListeners[ev].push(fn); };
    globalThis.document = {
        hidden: false,
        fonts: { ready: Promise.resolve() },
        scrollingElement: scrollingEl,
        documentElement: { scrollTop: 0 },
        body: bodyEl,
        addEventListener: () => {},
        querySelector: (sel) => {
            if (sel === '.aside__top-arrow') return arrowEl;
            if (sel === '.wrapper') return wrapperEl;
            if (sel === '.header') return headerEl;
            return null;
        },
        querySelectorAll: (sel) => {
            if (sel.includes('.aside-item')) return [asideHome];
            if (sel === '.header__center-item') return [headerHome];
            return [];
        },
    };
    function assert(c, m) { if (!c) throw new Error('ASSERT FAILED: ' + m); }

    __SCRIPT_JS__

    assert(asideHome.classList.contains('is-active'), "aside Главная gets is-active");
    assert(headerHome.classList.contains('is-active'), "header Главная gets is-active");

    // Клик по «Главная» возвращает к верхней части страницы
    asideHome.click();
    assert(scrolledOpts && scrolledOpts.top === 0 && scrolledOpts.behavior === 'smooth', "window smooth-scrolls to top");
    assert(scrollingEl.scrollTop === 0 && bodyEl.scrollTop === 0, "scrollingElement and body scrollTop reset to 0");
    assert(!headerEl.classList.contains('header--hidden'), "header--hidden cleared on return to top");

    // Сворачивание aside после скролла с открытым aside не оставляет header скрытым
    globalThis.scrollY = 300;
    (winListeners.scroll || []).forEach((fn) => fn());
    assert(!headerEl.classList.contains('header--hidden'), "header stays unhidden when aside is open");
    arrowEl.click();
    assert(wrapperEl.classList.contains('wrapper--aside-collapsed'), "aside collapses");
    assert(!headerEl.classList.contains('header--hidden'), "header visible immediately on collapse");
    """.replace("__SCRIPT_JS__", script_js)
    _run_jsc_script(tmp_path, "test_index_nav_active_and_home_scroll.js", script_harness)

    # 4. JSC-проверка library.js: переключение вкладок обновляет active в aside и оставляет «Избранное» активным в header__center
    lib_harness = r"""
    var window = globalThis;
    globalThis.window = globalThis;
    globalThis.innerWidth = 1024;
    globalThis.scrollY = 0;
    globalThis.setTimeout = () => 1;
    globalThis.clearTimeout = () => {};
    function assert(c, m) { if (!c) throw new Error('ASSERT FAILED: ' + m); }
    function makeClassList(initial) {
        const s = new Set(initial || []);
        return {
            add: (...cls) => cls.forEach((c) => s.add(c)),
            remove: (...cls) => cls.forEach((c) => s.delete(c)),
            contains: (c) => s.has(c),
            toggle: (c, f) => (f === undefined ? (s.has(c) ? (s.delete(c), false) : (s.add(c), true)) : (f ? (s.add(c), true) : (s.delete(c), false))),
        };
    }
    const byId = {};
    function makeNode(cls, attrs) {
        const listeners = {};
        const n = {
            classList: makeClassList(cls ? cls.split(/\s+/) : []),
            attrs: Object.assign({}, attrs || {}),
            style: {},
            hidden: false,
            children: [],
            getAttribute: (k) => (k in n.attrs ? n.attrs[k] : null),
            setAttribute: (k, v) => { n.attrs[k] = String(v); },
            addEventListener: (ev, fn) => { listeners[ev] = listeners[ev] || []; listeners[ev].push(fn); },
            querySelector: () => null,
            querySelectorAll: () => [],
            click: () => (listeners.click || []).forEach((fn) => fn({ preventDefault: () => {}, stopImmediatePropagation: () => {}, target: n })),
        };
        return n;
    }
    ['library-guest-state', 'library-sections', 'library-tabs', 'favorites-section-title',
     'public-readonly-badge', 'section-continue', 'section-favorites', 'section-watch-later',
     'section-history', 'favorites-share-slot', 'grid-continue', 'footer-continue',
     'grid-favorites', 'footer-favorites', 'grid-watch-later', 'footer-watch-later',
     'grid-history', 'footer-history', 'btn-clear-history'].forEach((id) => { byId[id] = makeNode(''); });

    const asideFav = makeNode('aside-item', { 'data-lib-tab': 'favorites' });
    const asideCont = makeNode('aside-item', { 'data-lib-tab': 'continue' });
    const asideWl = makeNode('aside-item', { 'data-lib-tab': 'watch-later' });
    const headerFav = makeNode('header__center-item', { 'data-lib-tab': 'favorites' });

    globalThis.addEventListener = () => {};
    globalThis.document = {
        readyState: 'complete', hidden: false, title: '',
        scrollingElement: { scrollTop: 0 }, body: { scrollTop: 0 },
        getElementById: (id) => byId[id] || null,
        querySelector: () => null,
        querySelectorAll: (sel) => {
            if (sel === '[data-lib-tab]') return [asideFav, asideCont, asideWl, headerFav];
            if (sel === '.aside-item[data-lib-tab]') return [asideFav, asideCont, asideWl];
            if (sel === '.header__center-item[data-lib-tab]') return [headerFav];
            return [];
        },
        createElement: () => makeNode(''),
        addEventListener: () => {},
    };
    globalThis.location = { protocol: 'http:', hostname: 'localhost', port: '8080', origin: 'http://localhost:8080', search: '', hash: '' };
    globalThis.history = { replaceState: () => {} };
    globalThis.URLSearchParams = function () { return { get: () => '' }; };
    globalThis.BochflixAuth = { init: async () => {}, isAuthenticated: () => true, apiFetch: async () => ({ ok: true, status: 200, json: async () => ({ items: [], limit: 20, offset: 0, has_more: false }) }) };
    globalThis.BochflixUserData = { init: async () => {}, isFavorite: () => false, isWatchLater: () => false, syncAllButtons: () => {}, showNotice: () => {} };

    __LIB_JS__
    drainMicrotasks();

    assert(asideFav.classList.contains('is-active') && headerFav.classList.contains('is-active'), "default favorites active in aside & header");
    asideCont.click();
    assert(asideCont.classList.contains('is-active') && !asideFav.classList.contains('is-active'), "continue becomes active in aside");
    assert(headerFav.classList.contains('is-active'), "header Favorites remains opaque across library subtabs");
    asideWl.click();
    assert(asideWl.classList.contains('is-active') && !asideCont.classList.contains('is-active'), "watch-later becomes active in aside");
    assert(headerFav.classList.contains('is-active'), "header Favorites remains opaque on watch-later");
    """.replace("__LIB_JS__", lib_js)
    _run_jsc_script(tmp_path, "test_library_aside_and_header_active.js", lib_harness)













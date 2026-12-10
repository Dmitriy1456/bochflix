"""Автотесты модульного адаптера user_data/android_instrument.py и Android-ручек в user_data/router.py."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from auth.config import get_settings, reset_settings_cache
from backend.config import settings as backend_settings
from backend.main import app
from user_data.android_instrument import (
    DEMO_CREDITS,
    get_android_film_detail,
    get_android_films,
    get_mobile_profile,
    resolve_android_video_path,
)
from user_data.router import reset_user_data_log_limiter

TEST_SECRET = "super-secret-jwt-key-for-android-tests-32-chars!"


def _seed_catalog_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(100) NOT NULL,
            slug VARCHAR(100) UNIQUE NOT NULL,
            icon_path VARCHAR(500)
        );
        CREATE TABLE movies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pnr VARCHAR(6) UNIQUE NOT NULL,
            title VARCHAR(255) NOT NULL,
            description TEXT NOT NULL,
            plot TEXT DEFAULT NULL,
            duration VARCHAR(50) NOT NULL,
            quality VARCHAR(50) NOT NULL,
            poster_url VARCHAR(500) NOT NULL,
            banner VARCHAR(500) NOT NULL,
            mobile_poster VARCHAR(500) NOT NULL,
            movie_page_url VARCHAR(500) NOT NULL,
            is_hero_banner BOOLEAN NOT NULL DEFAULT 0,
            is_series BOOLEAN NOT NULL DEFAULT 0,
            category_tag VARCHAR(50) NOT NULL DEFAULT 'none',
            category_ids VARCHAR(255) NOT NULL DEFAULT '',
            rating FLOAT DEFAULT NULL,
            year INTEGER DEFAULT NULL
        );
        CREATE TABLE episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            movie_id INTEGER NOT NULL,
            season INTEGER NOT NULL,
            episode INTEGER NOT NULL,
            title VARCHAR(255) DEFAULT NULL,
            duration VARCHAR(50) NOT NULL,
            quality VARCHAR(50) NOT NULL DEFAULT 'FHD',
            video_url VARCHAR(500) NOT NULL,
            FOREIGN KEY (movie_id) REFERENCES movies(id) ON DELETE CASCADE
        );
        """
    )
    conn.executemany(
        "INSERT INTO categories (id, name, slug, icon_path) VALUES (?, ?, ?, ?)",
        [
            (1, "Боевики", "action", None),
            (2, "Драмы", "drama", None),
            (3, "Сериалы", "series", None),
        ],
    )
    conn.executemany(
        """
        INSERT INTO movies (
            id, pnr, title, description, plot, duration, quality,
            poster_url, banner, mobile_poster, movie_page_url,
            is_series, category_ids, rating, year
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                1,
                "RVR001",
                "Река с дрона",
                "Краткое описание",
                "Полный сюжет демо-ролика",
                "2 мин",
                "FHD",
                "../IMAGES/posters/river.webp",
                "",
                "",
                "/media/video/demo.webm",
                0,
                "1,2",
                8.7,
                2024,
            ),
            (
                2,
                "TST001",
                "Тестовый сериал",
                "Описание сериала",
                None,
                "45 мин",
                "FHD",
                "/media/posters/series.webp",
                "",
                "",
                "",
                1,
                "3,2",
                9.1,
                2025,
            ),
            (
                3,
                "TST002",
                "Сериал без серий",
                "Ещё не вышел",
                None,
                "50 мин",
                "HD",
                "",
                "",
                "",
                "/movie/video/ignored.mp4",
                1,
                "3",
                None,
                None,
            ),
        ],
    )
    conn.executemany(
        """
        INSERT INTO episodes (movie_id, season, episode, title, duration, video_url)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (2, 1, 2, "Вторая серия", "44 мин", "/media/video/s01e02.webm"),
            (2, 1, 1, "Пилот", "48 мин", "/movie/video/s01e01.mp4"),
        ],
    )
    conn.commit()
    conn.close()


@pytest.fixture()
def android_env(tmp_path, monkeypatch):
    users_db = tmp_path / "users.db"
    movies_db = tmp_path / "cinema.db"
    media_dir = tmp_path / "media"
    video_dir = media_dir / "video"
    video_dir.mkdir(parents=True, exist_ok=True)
    (video_dir / "demo.webm").write_bytes(b"0123456789")
    (video_dir / "s01e01.mp4").write_bytes(b"abcdefghij")
    (media_dir / "secret.txt").write_text("top-secret", encoding="utf-8")

    _seed_catalog_db(movies_db)

    monkeypatch.setenv("JWT_SECRET_KEY", TEST_SECRET)
    monkeypatch.delenv("JWT_SECRET_KEY_PREVIOUS", raising=False)
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("COOKIE_SAMESITE", "lax")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080,http://127.0.0.1:8000")
    monkeypatch.setenv("USERS_DB_PATH", str(users_db))
    monkeypatch.setenv("MOVIES_DB_PATH", str(movies_db))
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    monkeypatch.setenv("DEBUG", "true")
    monkeypatch.setenv("REG_IP_PER_MINUTE_LIMIT", "50")
    monkeypatch.setenv("REG_IP_DAILY_LIMIT", "100")
    monkeypatch.setattr(backend_settings, "MEDIA_DIR", media_dir)

    reset_settings_cache()
    reset_user_data_log_limiter()
    yield {"users_db": users_db, "movies_db": movies_db, "media_dir": media_dir}
    reset_settings_cache()
    reset_user_data_log_limiter()


def _login_android_client(username: str = "AndroidUser", password: str = "StrongPass123!") -> TestClient:
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    client.__enter__()
    reg = client.post("/auth/registration", json={"username": username, "password": password})
    assert reg.status_code == 200
    login = client.post("/auth/login", json={"username": username, "password": password})
    assert login.status_code == 200
    return client


def _get_uid(users_db: Path, username: str) -> str:
    conn = sqlite3.connect(str(users_db))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT UID FROM Users WHERE Login = ?", (username,)).fetchone()
    conn.close()
    assert row is not None
    return str(row["UID"])


def test_android_routes_require_authentication(android_env):
    with TestClient(app, base_url="http://127.0.0.1:8000") as guest:
        assert guest.get("/api/mobile/profile").status_code == 401
        assert guest.get("/api/films").status_code == 401
        assert guest.get("/api/films?section=films").status_code == 401
        assert guest.get("/api/films/1").status_code == 401
        assert guest.get("/api/video/demo.webm").status_code == 401
        assert guest.get("/movie/video/demo.webm").status_code == 401


def test_mobile_profile_contract_and_deleted_user(android_env):
    client = _login_android_client("MobileOwner")
    try:
        uid = _get_uid(android_env["users_db"], "MobileOwner")
        expected_owner_id = hashlib.sha256(f"bochflix-android:{uid}".encode("utf-8")).hexdigest()

        res1 = client.get("/api/mobile/profile")
        assert res1.status_code == 200
        assert res1.headers.get("cache-control") == "no-store"
        assert res1.json() == {"id": expected_owner_id, "name": "MobileOwner", "role": "User"}

        res2 = client.get("/api/mobile/profile")
        assert res2.status_code == 200
        assert res2.json()["id"] == res1.json()["id"]

        # Если пользователь удалён из Users, ручка должна вернуть 401 token_invalid
        conn = sqlite3.connect(str(android_env["users_db"]))
        conn.execute("DELETE FROM Users WHERE UID = ?", (uid,))
        conn.commit()
        conn.close()

        res_deleted = client.get("/api/mobile/profile")
        assert res_deleted.status_code == 401
    finally:
        client.__exit__(None, None, None)


def test_android_films_catalog_and_sections(android_env):
    client = _login_android_client("CatalogUser")
    try:
        # Только фильмы
        films_res = client.get("/api/films?section=films")
        assert films_res.status_code == 200
        films = films_res.json()
        assert len(films) == 1
        film = films[0]
        assert film["id"] == 1
        assert film["pnr"] == "RVR001"
        assert film["title"] == "Река с дрона"
        assert film["description"] == "Полный сюжет демо-ролика"
        assert film["year"] == 2024
        assert film["genre"] == "Боевики · Драмы"
        assert film["duration"] == "2 мин"
        assert film["rating"] == pytest.approx(8.7)
        assert film["posterUrl"] == "http://127.0.0.1:8000/images/posters/river.webp"
        assert film["videoUrl"] == "http://127.0.0.1:8000/movie/video/demo.webm"
        assert (film["creator"], film["license"], film["sourceUrl"]) == DEMO_CREDITS["RVR001"]
        assert film["season"] is None
        assert film["episode"] is None
        assert film["episodeTitle"] is None

        # Только сериалы: разворачиваются по сериям в порядке (season, episode)
        series_res = client.get("/api/films?section=series")
        assert series_res.status_code == 200
        series_items = series_res.json()
        assert len(series_items) == 3

        ep1, ep2, empty_series = series_items
        assert (ep1["id"], ep1["season"], ep1["episode"], ep1["episodeTitle"]) == (2, 1, 1, "Пилот")
        assert ep1["duration"] == "48 мин"
        assert ep1["videoUrl"] == "http://127.0.0.1:8000/movie/video/s01e01.mp4"
        assert ep1["posterUrl"] == "http://127.0.0.1:8000/media/posters/series.webp"

        assert (ep2["id"], ep2["season"], ep2["episode"], ep2["episodeTitle"]) == (2, 1, 2, "Вторая серия")
        assert ep2["videoUrl"] == "http://127.0.0.1:8000/movie/video/s01e02.webm"

        assert empty_series["id"] == 3
        assert empty_series["videoUrl"] == ""
        assert empty_series["year"] == 0
        assert empty_series["rating"] == 0
        assert empty_series["season"] is None

        # Без фильтра: все фильмы + серии
        all_res = client.get("/api/films")
        assert all_res.status_code == 200
        assert len(all_res.json()) == 4

        # Невалидный section -> 400 (единый обработчик валидации UserDataAPIRoute)
        assert client.get("/api/films?section=unknown").status_code == 400
    finally:
        client.__exit__(None, None, None)


def test_android_film_detail_and_validation(android_env):
    client = _login_android_client("DetailUser")
    try:
        # Фильм по ID
        res = client.get("/api/films/1")
        assert res.status_code == 200
        assert res.json()["pnr"] == "RVR001"

        # Конкретная серия сериала
        ep_res = client.get("/api/films/2?season=1&episode=2")
        assert ep_res.status_code == 200
        assert ep_res.json()["episodeTitle"] == "Вторая серия"
        assert ep_res.json()["videoUrl"] == "http://127.0.0.1:8000/movie/video/s01e02.webm"

        # Указан только один из параметров season/episode -> 400
        assert client.get("/api/films/2?season=1").status_code == 400
        assert client.get("/api/films/2?episode=1").status_code == 400

        # Несуществующий фильм / серия / серия у обычного фильма -> 404
        assert client.get("/api/films/999").status_code == 404
        assert client.get("/api/films/2?season=1&episode=99").status_code == 404
        assert client.get("/api/films/1?season=1&episode=1").status_code == 404
    finally:
        client.__exit__(None, None, None)


def test_android_protected_video_streaming_and_logout_all(android_env):
    client = _login_android_client("VideoUser")
    try:
        for base_path in ("/api/video/demo.webm", "/movie/video/demo.webm"):
            head = client.head(base_path)
            assert head.status_code == 200
            assert head.headers["content-length"] == "10"
            assert head.headers["cache-control"] == "private, no-store"
            assert "webm" in head.headers["content-type"]

            partial = client.get(base_path, headers={"Range": "bytes=2-5"})
            assert partial.status_code == 206
            assert partial.content == b"2345"

            invalid_range = client.get(base_path, headers={"Range": "bytes=50-60"})
            assert invalid_range.status_code == 416

        # Path traversal и прямой доступ к /media/video/ запрещены
        assert client.get("/api/video/../secret.txt").status_code == 404
        assert client.get("/movie/video/../secret.txt").status_code == 404
        assert client.get("/media/video/demo.webm").status_code == 404

        # После logout-all доступ к видео и профилю отзывается
        assert client.post("/auth/logout-all").status_code == 200
        assert client.get("/api/video/demo.webm").status_code == 401
        assert client.get("/movie/video/demo.webm").status_code == 401
        assert client.get("/api/mobile/profile").status_code == 401
    finally:
        client.__exit__(None, None, None)


def test_android_instrument_async_concurrency(android_env):
    client = _login_android_client("AsyncUser")
    try:
        uid = _get_uid(android_env["users_db"], "AsyncUser")
        settings = get_settings()

        async def run_parallel():
            return await asyncio.gather(
                get_mobile_profile(settings, uid),
                get_android_films(settings, "http://127.0.0.1:8000/", "films"),
                get_android_films(settings, "http://127.0.0.1:8000/", "series"),
                get_android_film_detail(settings, "http://127.0.0.1:8000/", 2, 1, 1),
                resolve_android_video_path(android_env["media_dir"], "demo.webm"),
            )

        profile, films, series, ep1, video_path = asyncio.run(run_parallel())
        assert profile.name == "AsyncUser"
        assert len(films) == 1
        assert len(series) == 3
        assert ep1.episodeTitle == "Пилот"
        assert video_path.name == "demo.webm"
    finally:
        client.__exit__(None, None, None)

"""Комплексные интеграционные тесты для Admin Studio (/admin/api/*) и смены пароля (/auth/change-password)."""

from __future__ import annotations

import io
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from auth.admin_db import init_admin_db
from auth.config import get_settings as get_auth_settings, reset_settings_cache
from auth.cookies import ADMIN_ACCESS_COOKIE_NAME
from auth.db import init_auth_db
from backend.config import settings as backend_settings
from backend.database import Base, get_db
from backend.main import app
from scripts.manage_admin import cmd_init as init_admin_password
from scripts.remux_to_monolithic import is_fragmented_mp4
from user_data.shorts_db import init_shorts_movies_db

TEST_USER_SECRET = "user-jwt-secret-key-for-tests-min-32-characters!"
TEST_ADMIN_SECRET = "admin-jwt-secret-key-for-tests-min-32-characters"
TEST_ADMIN_PEPPER = "admin-uid-hmac-pepper-for-tests-min-32-chars!!!"
CSRF_ORIGIN = "http://localhost:8080"


def _make_png_bytes(width: int = 800, height: int = 1200, color=(40, 120, 220)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_tiny_mp4_bytes(frames: int = 10, width: int = 64, height: int = 64) -> bytes:
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="mp4") as container:
        stream = container.add_stream("h264", rate=24)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        for i in range(frames):
            arr = np.full((height, width, 3), (i * 20) % 255, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(arr, format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return buf.getvalue()


def _chunked_upload(
    client: TestClient,
    *,
    role: str,
    filename: str,
    data: bytes,
    chunk_size: int = 64 * 1024,
    pnr: str | None = None,
) -> str:
    init_resp = client.post(
        "/admin/api/uploads/init",
        json={
            "role": role,
            "filename": filename,
            "total_size": len(data),
            "chunk_size": chunk_size,
            "pnr": pnr,
        },
        headers={"Origin": CSRF_ORIGIN},
    )
    assert init_resp.status_code == 201, init_resp.text
    meta = init_resp.json()
    upload_id = meta["upload_id"]
    eff_chunk = meta["chunk_size"]

    idx = 0
    for offset in range(0, len(data), eff_chunk):
        piece = data[offset : offset + eff_chunk]
        put_resp = client.put(
            f"/admin/api/uploads/{upload_id}/chunk/{idx}",
            content=piece,
            headers={"Content-Type": "application/octet-stream", "Origin": CSRF_ORIGIN},
        )
        assert put_resp.status_code == 200, put_resp.text
        idx += 1

    done_resp = client.post(
        f"/admin/api/uploads/{upload_id}/complete",
        headers={"Origin": CSRF_ORIGIN},
    )
    assert done_resp.status_code == 200, done_resp.text
    return upload_id


@pytest.fixture()
def admin_env(tmp_path, monkeypatch):
    users_db = tmp_path / "users.db"
    movies_db = tmp_path / "cinema.db"
    admin_db = tmp_path / "admin.db"
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("JWT_SECRET_KEY", TEST_USER_SECRET)
    monkeypatch.delenv("JWT_SECRET_KEY_PREVIOUS", raising=False)
    monkeypatch.setenv("ADMIN_JWT_SECRET_KEY", TEST_ADMIN_SECRET)
    monkeypatch.setenv("ADMIN_UID_PEPPER", TEST_ADMIN_PEPPER)
    monkeypatch.setenv("ADMIN_SESSION_EXPIRE_MINUTES", "60")
    monkeypatch.setenv("ADMIN_MAX_FAILED_ATTEMPTS", "3")
    monkeypatch.setenv("ADMIN_COOKIE_PATH", "/admin")
    monkeypatch.setenv("ADMIN_ELEVATE_IP_LIMIT", "100")
    monkeypatch.setenv("ACCESS_EXPIRE_MINUTES", "15")
    monkeypatch.setenv("REFRESH_EXPIRE_DAYS", "3")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("COOKIE_SAMESITE", "lax")
    monkeypatch.setenv("COOKIE_DOMAIN", "")
    monkeypatch.setenv("AUTH_COOKIE_REFRESH_PATH", "/auth")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080")
    monkeypatch.setenv("USERS_DB_PATH", str(users_db))
    monkeypatch.setenv("MOVIES_DB_PATH", str(movies_db))
    monkeypatch.setenv("ADMIN_DB_PATH", str(admin_db))
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    monkeypatch.setenv("DEBUG", "true")

    reset_settings_cache()
    auth_cfg = get_auth_settings()
    init_auth_db(auth_cfg)
    init_admin_db(auth_cfg)

    engine = create_engine(f"sqlite:///{movies_db}", connect_args={"check_same_thread": False})
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    init_shorts_movies_db(auth_cfg)

    orig_media_dir = backend_settings.MEDIA_DIR
    orig_db_path = backend_settings.DB_PATH
    orig_omdb_key = backend_settings.OMDB_API_KEY
    backend_settings.MEDIA_DIR = media_dir
    backend_settings.DB_PATH = movies_db

    def _override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db

    yield {
        "tmp_path": tmp_path,
        "users_db": users_db,
        "movies_db": movies_db,
        "admin_db": admin_db,
        "media_dir": media_dir,
        "auth_cfg": auth_cfg,
        "session_factory": TestingSessionLocal,
    }

    app.dependency_overrides.clear()
    backend_settings.MEDIA_DIR = orig_media_dir
    backend_settings.DB_PATH = orig_db_path
    backend_settings.OMDB_API_KEY = orig_omdb_key
    engine.dispose()
    reset_settings_cache()


def _register_and_elevate_admin(client: TestClient, admin_env, *, username: str = "bossadmin") -> dict:
    reg = client.post(
        "/auth/registration",
        json={"username": username, "password": "UserPass123!"},
        headers={"Origin": CSRF_ORIGIN},
    )
    assert reg.status_code == 200, reg.text

    # Повышаем роль в users.db и задаём пароль 2-го уровня в admin.db
    conn = sqlite3.connect(str(admin_env["users_db"]))
    try:
        conn.execute("UPDATE Users SET Role = 'Admin' WHERE Login = ?", (username,))
        conn.commit()
        row = conn.execute("SELECT UID FROM Users WHERE Login = ?", (username,)).fetchone()
        assert row is not None
        uid = str(row[0])
    finally:
        conn.close()

    init_admin_password(admin_env["auth_cfg"], username, "AdminPass456!")

    login = client.post(
        "/auth/login",
        json={"username": username, "password": "UserPass123!"},
        headers={"Origin": CSRF_ORIGIN},
    )
    assert login.status_code == 200, login.text

    elevate = client.post(
        "/admin/auth/elevate",
        json={"admin_password": "AdminPass456!"},
        headers={"Origin": CSRF_ORIGIN},
    )
    assert elevate.status_code == 200, elevate.text
    return {"uid": uid, "username": username}


# ==============================================================================
# 1. Контроль доступа и Cache-Control: no-store
# ==============================================================================


def test_admin_api_access_control_and_headers(admin_env):
    with TestClient(app) as anon:
        r_anon = anon.get("/admin/api/movies")
        assert r_anon.status_code == 401

    with TestClient(app) as regular_user:
        r_reg = regular_user.post(
            "/auth/registration",
            json={"username": "viewer1", "password": "ViewerPass123!"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_reg.status_code == 200
        r_login = regular_user.post(
            "/auth/login",
            json={"username": "viewer1", "password": "ViewerPass123!"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_login.status_code == 200
        r_forbid = regular_user.get("/admin/api/movies")
        assert r_forbid.status_code == 403

    with TestClient(app) as l1_admin:
        r_reg2 = l1_admin.post(
            "/auth/registration",
            json={"username": "l1admin", "password": "UserPass123!"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_reg2.status_code == 200
        conn = sqlite3.connect(str(admin_env["users_db"]))
        conn.execute("UPDATE Users SET Role = 'Admin' WHERE Login = ?", ("l1admin",))
        conn.commit()
        conn.close()
        r_l1_login = l1_admin.post(
            "/auth/login",
            json={"username": "l1admin", "password": "UserPass123!"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_l1_login.status_code == 200

        # Без 2-го уровня доступ запрещён
        r_no_elev = l1_admin.get("/admin/api/movies")
        assert r_no_elev.status_code == 401
        assert r_no_elev.json()["detail"]["code"] == "admin_elevation_required"

    with TestClient(app) as elevated_client:
        _register_and_elevate_admin(elevated_client, admin_env, username="superadmin")
        r_ok = elevated_client.get("/admin/api/movies")
        assert r_ok.status_code == 200
        assert "no-store" in r_ok.headers.get("Cache-Control", "")


# ==============================================================================
# 2. Смена пароля (POST /auth/change-password)
# ==============================================================================


def test_change_password_revokes_other_sessions_and_clears_admin_token(admin_env):
    with TestClient(app) as client:
        info = _register_and_elevate_admin(client, admin_env, username="pwadmin")
        old_refresh = client.cookies.get("refresh_token")
        assert client.cookies.get(ADMIN_ACCESS_COOKIE_NAME)

        # Неверный текущий пароль -> 401
        r_bad = client.post(
            "/auth/change-password",
            json={"current_password": "WrongPassword!", "new_password": "NewUserPass789!"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_bad.status_code == 401
        assert r_bad.json()["detail"]["code"] == "invalid_current_password"

        # Совпадающий пароль -> 400
        r_same = client.post(
            "/auth/change-password",
            json={"current_password": "UserPass123!", "new_password": "UserPass123!"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_same.status_code == 400
        assert r_same.json()["detail"]["code"] == "same_password"

        # Успешная смена пароля -> 200, очищен admin_access_token
        r_ok = client.post(
            "/auth/change-password",
            json={"current_password": "UserPass123!", "new_password": "NewUserPass789!"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["message"] == "Password updated"
        assert r_ok.json()["expires_in"] > 0

        # Текущая Level-1 сессия продолжает работать
        me_resp = client.get("/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.json()["username"] == info["username"]
        assert me_resp.json()["role"] == "Admin"

        # Admin 2-го уровня сброшен и требует повторного ввода админ-пароля
        r_elev_check = client.get("/admin/api/movies")
        assert r_elev_check.status_code == 401
        assert r_elev_check.json()["detail"]["code"] == "admin_elevation_required"

    # Старый refresh token больше не действителен
    with TestClient(app) as stale_client:
        stale_client.cookies.set("refresh_token", old_refresh)
        r_refresh = stale_client.post("/auth/refresh", headers={"Origin": CSRF_ORIGIN})
        assert r_refresh.status_code == 401

        # Логин со старым паролем отклонён, с новым — успешен
        r_old_login = stale_client.post(
            "/auth/login",
            json={"username": "pwadmin", "password": "UserPass123!"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_old_login.status_code == 401

        r_new_login = stale_client.post(
            "/auth/login",
            json={"username": "pwadmin", "password": "NewUserPass789!"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_new_login.status_code == 200


# ==============================================================================
# 3. Чанковая загрузка, защита SVG и CRUD категорий
# ==============================================================================


def test_chunked_upload_unsafe_svg_and_categories_crud(admin_env):
    with TestClient(app) as client:
        _register_and_elevate_admin(client, admin_env, username="catadmin")

        # Вредоносный SVG с <script> отклоняется на этапе /complete с ERR_UNSAFE_SVG (422)
        bad_svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        r_init_bad = client.post(
            "/admin/api/uploads/init",
            json={"role": "icon", "filename": "evil.svg", "total_size": len(bad_svg), "chunk_size": 65536},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_init_bad.status_code == 201
        bad_uid = r_init_bad.json()["upload_id"]
        r_put_bad = client.put(
            f"/admin/api/uploads/{bad_uid}/chunk/0",
            content=bad_svg,
            headers={"Content-Type": "application/octet-stream", "Origin": CSRF_ORIGIN},
        )
        assert r_put_bad.status_code == 200
        r_done_bad = client.post(
            f"/admin/api/uploads/{bad_uid}/complete",
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_done_bad.status_code == 422
        assert r_done_bad.json()["detail"]["code"] == "ERR_UNSAFE_SVG"

        # Безопасный SVG санитайзится и сохраняется как .svg
        good_svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/></svg>'
        good_uid = _chunked_upload(client, role="icon", filename="good.svg", data=good_svg)
        r_svg_cat = client.post(
            "/admin/api/categories",
            json={"name": "Комедии", "slug": "comedy", "upload_id": good_uid},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_svg_cat.status_code == 201, r_svg_cat.text
        svg_cat = r_svg_cat.json()
        assert svg_cat["icon_path"] == "/media/categories/comedy.svg"
        assert (admin_env["media_dir"] / "categories" / "comedy.svg").is_file()

        # Растровая PNG-иконка конвертируется в WebP (<=128px RGBA)
        png_bytes = _make_png_bytes(300, 300)
        png_uid = _chunked_upload(client, role="icon", filename="action.png", data=png_bytes)
        r_png_cat = client.post(
            "/admin/api/categories",
            json={"name": "Боевики", "slug": "action", "upload_id": png_uid},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_png_cat.status_code == 201, r_png_cat.text
        png_cat = r_png_cat.json()
        assert png_cat["icon_path"] == "/media/categories/action.webp"
        icon_disk = admin_env["media_dir"] / "categories" / "action.webp"
        assert icon_disk.is_file()
        with Image.open(icon_disk) as im:
            assert im.format == "WEBP"
            assert im.width <= 128 and im.height <= 128

        # Создаём фильм со статусом category_tag='new_popular'
        r_mov = client.post(
            "/admin/api/movies",
            json={
                "pnr": "TST001",
                "title": "Тестовый Фильм",
                "category_tag": "new_popular",
                "category_ids": [svg_cat["id"]],
            },
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_mov.status_code == 201, r_mov.text

        # Привязываем фильм к категории 'Боевики' через PUT /categories/{id}
        r_upd = client.put(
            f"/admin/api/categories/{png_cat['id']}",
            json={"movie_pnrs": ["TST001"]},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["movies_count"] == 1
        assert "TST001" in r_upd.json()["movie_pnrs"]

        # Проверяем GET /categories с movies_count и удаление категории с сохранением category_tag фильма
        r_list = client.get("/admin/api/categories")
        assert r_list.status_code == 200
        assert r_list.json()["total"] == 2

        r_del = client.delete(f"/admin/api/categories/{png_cat['id']}", headers={"Origin": CSRF_ORIGIN})
        assert r_del.status_code == 200
        assert not icon_disk.exists()

        r_after = client.get("/admin/api/movies/TST001")
        assert r_after.status_code == 200
        assert r_after.json()["category_ids"] == [svg_cat["id"]]
        assert r_after.json()["category_tag"] == "new_popular"


# ==============================================================================
# 4. Фильмы, WebP, реальный MP4 (faststart), Сериалы/Серии и Shorts
# ==============================================================================


def test_movies_series_episodes_shorts_and_disk_cleanup(admin_env):
    mp4_bytes = _make_tiny_mp4_bytes(frames=12)
    poster_bytes = _make_png_bytes(900, 1350, color=(200, 40, 60))
    poster_v2_bytes = _make_png_bytes(600, 900, color=(30, 180, 90))

    with TestClient(app) as client:
        _register_and_elevate_admin(client, admin_env, username="mediaadmin")

        # Мультичанковая загрузка постера и MP4-фильма
        poster_uid = _chunked_upload(
            client, role="poster", filename="poster.png", data=poster_bytes, chunk_size=len(poster_bytes)
        )
        video_uid = _chunked_upload(
            client, role="video", filename="film.mp4", data=mp4_bytes, chunk_size=max(64 * 1024, len(mp4_bytes))
        )

        r_create = client.post(
            "/admin/api/movies",
            json={
                "pnr": "MV1234",
                "title": "Космический Рубеж",
                "original_title": "Space Frontier",
                "description": "Фантастика про орбитальную станцию.",
                "year": 2025,
                "category_tag": "popular",
                "is_series": False,
                "uploads": {"poster": poster_uid, "video": video_uid},
            },
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_create.status_code == 201, r_create.text
        mov = r_create.json()
        assert mov["pnr"] == "MV1234"
        assert mov["poster_url"] == "/media/posters/MV1234_poster.webp"
        assert mov["movie_page_url"] == "/movie/video/MV1234.mp4"
        assert mov["category_tag"] == "popular"

        poster_path = admin_env["media_dir"] / "posters" / "MV1234_poster.webp"
        video_path = admin_env["media_dir"] / "video" / "MV1234.mp4"
        assert poster_path.is_file()
        assert video_path.is_file()
        with Image.open(poster_path) as im:
            assert im.format == "WEBP"
            assert im.width <= 480

        is_frag, has_fs = is_fragmented_mp4(str(video_path))
        assert is_frag is False and has_fs is True

        # Поиск и PATCH метаданных
        r_search = client.get("/admin/api/movies", params={"q": "Рубеж", "type": "movie"})
        assert r_search.status_code == 200
        assert r_search.json()["total"] == 1

        r_patch = client.patch(
            "/admin/api/movies/MV1234",
            json={"title": "Космический Рубеж 2", "rating": 8.4, "category_tag": "new_popular"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["title"] == "Космический Рубеж 2"
        assert r_patch.json()["category_tag"] == "new_popular"
        assert r_patch.json()["rating"] == 8.4

        # Замена медиаслота постера
        poster2_uid = _chunked_upload(client, role="poster", filename="p2.png", data=poster_v2_bytes)
        r_slot = client.post(
            "/admin/api/movies/MV1234/media/poster",
            json={"upload_id": poster2_uid},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_slot.status_code == 200

        # Shorts CRUD + описание + remux
        short_uid = _chunked_upload(client, role="short", filename="clip.mp4", data=mp4_bytes)
        r_sh = client.post(
            "/admin/api/shorts",
            json={"movie_pnr": "MV1234", "description": "Яркий финал первой сцены", "upload_id": short_uid},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_sh.status_code == 201, r_sh.text
        sh = r_sh.json()
        assert sh["description"] == "Яркий финал первой сцены"
        short_disk = admin_env["media_dir"] / sh["shorts_path"].removeprefix("/media/")
        assert short_disk.is_file()

        r_sh_list = client.get("/admin/api/shorts", params={"q": "Яркий"})
        assert r_sh_list.status_code == 200
        assert len(r_sh_list.json()["items"]) == 1
        assert r_sh_list.json()["items"][0]["video_status"] == "ready"

        r_sh_patch = client.patch(
            f"/admin/api/shorts/{sh['shorts_id']}",
            json={"description": "Обновлённое описание шортса"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_sh_patch.status_code == 200
        assert r_sh_patch.json()["description"] == "Обновлённое описание шортса"

        r_sh_remux = client.post(
            f"/admin/api/shorts/{sh['shorts_id']}/remux",
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_sh_remux.status_code == 200
        assert r_sh_remux.json()["video_status"] == "ready"

        r_sh_del = client.delete(f"/admin/api/shorts/{sh['shorts_id']}", headers={"Origin": CSRF_ORIGIN})
        assert r_sh_del.status_code == 200
        assert r_sh_del.json()["removed_file"] is True
        assert not short_disk.exists()

        # Удаление фильма чистит файлы на диске
        r_del_mov = client.delete("/admin/api/movies/MV1234", headers={"Origin": CSRF_ORIGIN})
        assert r_del_mov.status_code == 200
        assert not poster_path.exists()
        assert not video_path.exists()

        # Сериал и серии (CRUD + 409 на дубликат + удаление файла)
        r_ser = client.post(
            "/admin/api/movies",
            json={"pnr": "SR9999", "title": "Тест Сериал", "is_series": True},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_ser.status_code == 201

        ep_uid = _chunked_upload(client, role="video", filename="s01e01.mp4", data=mp4_bytes, pnr="SR9999")
        r_ep1 = client.post(
            "/admin/api/movies/SR9999/episodes",
            json={"season": 1, "episode": 1, "title": "Пилот", "upload_id": ep_uid},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_ep1.status_code == 201, r_ep1.text
        ep1 = r_ep1.json()
        assert ep1["video_url"] == "/movie/video/SR9999_s01e01.mp4"
        ep_disk = admin_env["media_dir"] / "video" / "SR9999_s01e01.mp4"
        assert ep_disk.is_file()

        # Дубликат S01E01 -> 409
        ep_uid2 = _chunked_upload(client, role="video", filename="s01e01_dup.mp4", data=mp4_bytes, pnr="SR9999")
        r_ep_dup = client.post(
            "/admin/api/movies/SR9999/episodes",
            json={"season": 1, "episode": 1, "title": "Дубль", "upload_id": ep_uid2},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_ep_dup.status_code == 409

        r_ep_del = client.delete(f"/admin/api/movies/SR9999/episodes/{ep1['id']}", headers={"Origin": CSRF_ORIGIN})
        assert r_ep_del.status_code == 200
        assert r_ep_del.json()["removed_file"] is True
        assert not ep_disk.exists()


# ==============================================================================
# 5. Диагностика системы и OMDb (с моками OMDb)
# ==============================================================================


def test_system_diagnostics_and_omdb_sync(admin_env, monkeypatch):
    monkeypatch.setattr(backend_settings, "OMDB_API_KEY", "test-omdb-key")

    def fake_search_omdb(query, **kwargs):
        return (
            [SimpleNamespace(imdb_id="tt15239678", title="Dune: Part Two", year=2024, item_type="movie")],
            None,
        )

    def fake_fetch_omdb(imdb_id, **kwargs):
        return SimpleNamespace(
            ok=True,
            status="ok",
            imdb_id=imdb_id,
            title="Dune: Part Two",
            year=2024,
            rating=8.5,
            plot="Paul Atreides unites with the Fremen.",
            item_type="movie",
            error=None,
        )

    import backend.routes.admin as admin_route_mod

    monkeypatch.setattr(admin_route_mod, "search_omdb", fake_search_omdb)
    monkeypatch.setattr(admin_route_mod, "fetch_omdb_by_id", fake_fetch_omdb)

    with TestClient(app) as client:
        _register_and_elevate_admin(client, admin_env, username="sysadmin")

        # Создаём категорию со сломанной ссылкой на иконку и сериал без серий для проверки system/overview
        r_cat = client.post(
            "/admin/api/categories",
            json={"name": "Драмы", "slug": "drama"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_cat.status_code == 201
        cat_id = r_cat.json()["id"]

        # Подкладываем файл драмы на диск и ставим битый путь временно в БД
        cats_dir = admin_env["media_dir"] / "categories"
        cats_dir.mkdir(parents=True, exist_ok=True)
        (cats_dir / "drama.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")

        r_ser = client.post(
            "/admin/api/movies",
            json={"pnr": "SYS001", "title": "Дюна 2", "original_title": "Dune: Part Two", "is_series": False},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_ser.status_code == 201

        # OMDb поиск и синхронизация
        r_omdb = client.get("/admin/api/omdb/search", params={"q": "Dune"})
        assert r_omdb.status_code == 200
        assert r_omdb.json()["results"][0]["imdb_id"] == "tt15239678"

        r_sync = client.post(
            "/admin/api/movies/SYS001/sync-rating",
            json={"imdb_id": "tt15239678"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_sync.status_code == 200
        assert r_sync.json()["rating"] == 8.5
        assert r_sync.json()["imdb_id"] == "tt15239678"

        # Искусственно проставляем несуществующий icon_path в Categories -> fix-icons найдёт .svg по slug
        conn = sqlite3.connect(str(admin_env["movies_db"]))
        conn.execute("UPDATE categories SET icon_path = '/media/categories/missing.svg' WHERE id = ?", (cat_id,))
        conn.commit()
        conn.close()

        r_over = client.get("/admin/api/system/overview")
        assert r_over.status_code == 200
        assert any(e["code"] == "ERR_MISSING_ICON" for e in r_over.json()["errors"])

        r_fix = client.post("/admin/api/system/fix-icons", headers={"Origin": CSRF_ORIGIN})
        assert r_fix.status_code == 200
        assert r_fix.json()["updated"] == 1

        r_scan = client.post(
            "/admin/api/system/scan-mp4",
            json={"auto_remux": False},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_scan.status_code == 200
        assert r_scan.json()["ok"] is True

        r_db = client.post("/admin/api/system/check-db", headers={"Origin": CSRF_ORIGIN})
        assert r_db.status_code == 200
        assert r_db.json()["ok"] is True
        assert r_db.json()["databases"]["cinema"]["ok"] is True
        assert r_db.json()["databases"]["users"]["ok"] is True
        assert r_db.json()["databases"]["admin"]["ok"] is True


# ==============================================================================
# 6. Реальное описание Shorts на публичном API и каскадный поиск в админке
# ==============================================================================


def test_public_shorts_real_description_feed_and_detail(admin_env):
    mp4_bytes = _make_tiny_mp4_bytes(frames=10)
    with TestClient(app) as client:
        _register_and_elevate_admin(client, admin_env, username="shortdescadmin")

        r_mov = client.post(
            "/admin/api/movies",
            json={
                "pnr": "SHD001",
                "title": "Фильм для шортсов",
                "description": "Описание самого фильма",
            },
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_mov.status_code == 201, r_mov.text

        uid_1 = _chunked_upload(client, role="short", filename="short1.mp4", data=mp4_bytes)
        r_sh1 = client.post(
            "/admin/api/shorts",
            json={
                "movie_pnr": "SHD001",
                "description": "Своё уникальное описание шортса",
                "upload_id": uid_1,
            },
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_sh1.status_code == 201, r_sh1.text
        sid1 = r_sh1.json()["shorts_id"]

        uid_2 = _chunked_upload(client, role="short", filename="short2.mp4", data=mp4_bytes)
        r_sh2 = client.post(
            "/admin/api/shorts",
            json={
                "movie_pnr": "SHD001",
                "description": "",
                "upload_id": uid_2,
            },
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_sh2.status_code == 201, r_sh2.text
        sid2 = r_sh2.json()["shorts_id"]

        # Публичный фид возвращает собственное description каждого шортса, не подменяя его описанием фильма
        feed = client.get("/api/shorts/feed", params={"limit": 10})
        assert feed.status_code == 200, feed.text
        by_sid = {item["shorts_id"]: item for item in feed.json()["items"]}
        assert by_sid[sid1]["description"] == "Своё уникальное описание шортса"
        assert by_sid[sid1]["movie_description"] == "Описание самого фильма"
        assert by_sid[sid2]["description"] == ""

        # Обновление описания через админку сбрасывает кэш и сразу видно в публичной карточке
        r_patch = client.patch(
            f"/admin/api/shorts/{sid1}",
            json={"description": "Новое описание ролика"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_patch.status_code == 200

        detail = client.get(f"/api/shorts/{sid1}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["description"] == "Новое описание ролика"
        assert detail.json()["movie_description"] == "Описание самого фильма"


def test_admin_cascade_search_movies_categories_shorts(admin_env):
    mp4_bytes = _make_tiny_mp4_bytes(frames=10)
    with TestClient(app) as client:
        _register_and_elevate_admin(client, admin_env, username="searchadmin")

        r_cat1 = client.post(
            "/admin/api/categories",
            json={"name": "Комедии", "slug": "comedy"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_cat1.status_code == 201
        r_cat2 = client.post(
            "/admin/api/categories",
            json={"name": "Фантастика", "slug": "sci-fi"},
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_cat2.status_code == 201

        r_m1 = client.post(
            "/admin/api/movies",
            json={
                "pnr": "SPC001",
                "title": "Космический Рубеж",
                "original_title": "Space Frontier",
                "imdb_id": "tt1234567",
                "description": "Фильм про космос",
            },
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_m1.status_code == 201

        r_m2 = client.post(
            "/admin/api/movies",
            json={
                "pnr": "YLK001",
                "title": "Ёлка",
                "original_title": "Elka",
                "description": "Новогодняя история",
            },
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_m2.status_code == 201

        sh_uid = _chunked_upload(client, role="short", filename="orbit.mp4", data=mp4_bytes)
        r_sh = client.post(
            "/admin/api/shorts",
            json={
                "movie_pnr": "SPC001",
                "description": "Эпичный полёт на орбиту",
                "upload_id": sh_uid,
            },
            headers={"Origin": CSRF_ORIGIN},
        )
        assert r_sh.status_code == 201

        # 1. Каскадный поиск фильмов (раскладка EN->RU, RU->EN, транслит, опечатка, ё/е, PNR, IMDb)
        m_cases = [
            ("rjcvbxtcrbq", "layout", "SPC001"),
            ("ызфсу акщтешук", "layout", "SPC001"),
            ("kosmicheskiy", "translit", "SPC001"),
            ("космичский", "fuzzy", "SPC001"),
            ("елка", "direct", "YLK001"),
            ("SPC001", "direct", "SPC001"),
            ("tt1234567", "direct", "SPC001"),
        ]
        for query, expected_match, expected_pnr in m_cases:
            resp = client.get("/admin/api/movies", params={"q": query})
            assert resp.status_code == 200, resp.text
            payload = resp.json()
            assert payload["match_type"] == expected_match, (query, payload)
            assert [m["pnr"] for m in payload["items"]][0] == expected_pnr, (query, payload)

        # 2. Каскадный поиск категорий (раскладка и транслит)
        c_layout = client.get("/admin/api/categories", params={"q": "rjvtlbb"})
        assert c_layout.status_code == 200
        assert c_layout.json()["match_type"] == "layout"
        assert [c["slug"] for c in c_layout.json()["items"]] == ["comedy"]

        c_translit = client.get("/admin/api/categories", params={"q": "komedii"})
        assert c_translit.status_code == 200
        assert c_translit.json()["match_type"] == "translit"
        assert [c["slug"] for c in c_translit.json()["items"]] == ["comedy"]

        # 3. Каскадный поиск Shorts (по описанию в неправильной раскладке, английскому названию в русской раскладке, транслиту)
        for s_query, expected_type in [("gjkt", "layout"), ("ызфсу", "layout"), ("kosmicheskiy", "translit")]:
            s_resp = client.get("/admin/api/shorts", params={"q": s_query})
            assert s_resp.status_code == 200, s_resp.text
            s_data = s_resp.json()
            assert s_data["match_type"] == expected_type, (s_query, s_data)
            assert len(s_data["items"]) == 1
            assert s_data["items"][0]["pnr"] == "SPC001"

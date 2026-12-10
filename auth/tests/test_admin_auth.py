"""Тесты 2-го уровня админ-авторизации (admin.db, 1-часовой JWT без refresh, блокировка после 3 ошибок, CLI)."""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from auth.admin_db import compute_admin_uid_hmac, get_admin_credentials, init_admin_db
from auth.admin_router import router as admin_auth_router
from auth.config import get_settings, reset_settings_cache
from auth.cookies import ADMIN_ACCESS_COOKIE_NAME
from auth.db import get_db_connection, init_auth_db
from auth.dependencies import require_admin_elevated
from auth.router import router as auth_router
from auth.security import ADMIN_TOKEN_AUDIENCE
from scripts.manage_admin import (
    AdminCLIError,
    cmd_change_password,
    cmd_deactivate,
    cmd_init,
    cmd_reactivate,
    cmd_status,
)

TEST_USER_SECRET = "user-jwt-secret-key-for-tests-min-32-characters!"
TEST_ADMIN_SECRET = "admin-jwt-secret-key-for-tests-min-32-characters"
TEST_ADMIN_PEPPER = "admin-uid-hmac-pepper-for-tests-min-32-chars!!!"


def _create_app() -> FastAPI:
    app = FastAPI()
    app.include_router(auth_router, prefix="/auth")
    app.include_router(admin_auth_router, prefix="/admin/auth")

    @app.get("/admin/probe")
    def admin_probe(uid: str = Depends(require_admin_elevated)):
        return {"elevated_uid": uid}

    return app


@pytest.fixture()
def admin_env(tmp_path, monkeypatch):
    users_db = tmp_path / "users.db"
    movies_db = tmp_path / "movies.db"
    admin_db = tmp_path / "admin.db"

    monkeypatch.setenv("JWT_SECRET_KEY", TEST_USER_SECRET)
    monkeypatch.delenv("JWT_SECRET_KEY_PREVIOUS", raising=False)
    monkeypatch.setenv("ADMIN_JWT_SECRET_KEY", TEST_ADMIN_SECRET)
    monkeypatch.setenv("ADMIN_UID_PEPPER", TEST_ADMIN_PEPPER)
    monkeypatch.setenv("ADMIN_SESSION_EXPIRE_MINUTES", "60")
    monkeypatch.setenv("ADMIN_MAX_FAILED_ATTEMPTS", "3")
    monkeypatch.setenv("ADMIN_COOKIE_PATH", "/admin")
    monkeypatch.setenv("ADMIN_ELEVATE_IP_LIMIT", "100")

    monkeypatch.setenv("ACCESS_EXPIRE_MINUTES", "10")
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
    init_auth_db(get_settings())
    init_admin_db(get_settings())
    yield users_db, admin_db
    reset_settings_cache()


@pytest.fixture()
def client(admin_env):
    app = _create_app()
    with TestClient(app) as tc:
        yield tc


def _get_admin_cookie(client: TestClient) -> str | None:
    for c in client.cookies.jar:
        if c.name == ADMIN_ACCESS_COOKIE_NAME and c.value:
            return c.value
    return None


def _create_user_and_login(
    client: TestClient,
    username: str,
    password: str = "UserPass123!",
    *,
    make_admin: bool = False,
) -> str:
    reg = client.post("/auth/registration", json={"username": username, "password": password})
    assert reg.status_code == 200
    if make_admin:
        settings = get_settings()
        with get_db_connection(settings.USERS_DB_PATH) as conn:
            conn.execute("UPDATE Users SET Role = 'Admin' WHERE Login = ?", (username,))
            conn.commit()
    log = client.post("/auth/login", json={"username": username, "password": password})
    assert log.status_code == 200
    settings = get_settings()
    with get_db_connection(settings.USERS_DB_PATH) as conn:
        row = conn.execute("SELECT UID FROM Users WHERE Login = ?", (username,)).fetchone()
        return str(row["UID"])


def test_admin_schema_constraints_and_status_check(admin_env):
    _, admin_db = admin_env
    settings = get_settings()
    with get_db_connection(admin_db) as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(Admin_Credentials)").fetchall()}
        assert {
            "uid_hmac",
            "admin_password_hash",
            "is_active",
            "failed_attempts",
            "password_reset_required",
            "admin_session_version",
            "created_at",
            "updated_at",
        }.issubset(cols)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO Admin_Credentials (
                    uid_hmac, admin_password_hash, is_active, created_at, updated_at
                ) VALUES ('abc', 'hash', 'invalid_state', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                """
            )
            conn.commit()
    assert settings.ADMIN_DB_PATH == admin_db


def test_regular_user_rejected_on_admin_endpoints(client):
    _create_user_and_login(client, "RegularUser", "UserPass123!", make_admin=False)
    r_status = client.get("/admin/auth/status")
    assert r_status.status_code == 403
    assert r_status.json()["detail"]["code"] == "forbidden"

    r_elevate = client.post("/admin/auth/elevate", json={"admin_password": "AdminPassword99!"})
    assert r_elevate.status_code == 403

    r_probe = client.get("/admin/probe")
    assert r_probe.status_code == 403


def test_admin_requires_elevation_then_gets_1h_token_without_refresh(client):
    uid = _create_user_and_login(client, "AdminOne", "UserPass123!", make_admin=True)
    settings = get_settings()
    cmd_init(settings, "AdminOne", "AdminPass987!")

    st_before = client.get("/admin/auth/status")
    assert st_before.status_code == 200
    assert st_before.headers.get("cache-control") == "no-store"
    assert st_before.json() == {
        "eligible": True,
        "elevated": False,
        "expires_in": 0,
        "is_active": "activated",
        "configured": True,
    }

    assert client.get("/admin/auth/verify").status_code == 401
    assert client.get("/admin/probe").status_code == 401

    elevate = client.post("/admin/auth/elevate", json={"admin_password": "AdminPass987!"})
    assert elevate.status_code == 200
    assert elevate.headers.get("cache-control") == "no-store"
    assert elevate.json() == {"elevated": True, "expires_in": 3600}

    set_cookie_header = " ".join(elevate.headers.get_list("set-cookie"))
    assert f"{ADMIN_ACCESS_COOKIE_NAME}=" in set_cookie_header
    assert "Path=/admin" in set_cookie_header
    assert "HttpOnly" in set_cookie_header
    assert "refresh" not in set_cookie_header.lower()

    admin_token = _get_admin_cookie(client)
    assert admin_token
    decoded = jwt.decode(
        admin_token,
        TEST_ADMIN_SECRET,
        algorithms=["HS256"],
        audience=ADMIN_TOKEN_AUDIENCE,
    )
    assert decoded["sub"] == uid
    assert decoded["role"] == "Admin"
    assert decoded["type"] == "admin_access"
    assert decoded["exp"] - decoded["iat"] == 3600

    assert client.get("/admin/auth/verify").status_code == 200
    assert client.get("/admin/probe").json() == {"elevated_uid": uid}

    st_after = client.get("/admin/auth/status").json()
    assert st_after["elevated"] is True
    assert 3550 <= st_after["expires_in"] <= 3600


def test_cross_user_admin_token_substitution_rejected(admin_env):
    app = _create_app()
    with TestClient(app) as c1, TestClient(app) as c2:
        _create_user_and_login(c1, "AdminA", "UserPassA1!", make_admin=True)
        _create_user_and_login(c2, "AdminB", "UserPassB1!", make_admin=True)
        settings = get_settings()
        cmd_init(settings, "AdminA", "AdminPassA99!")
        cmd_init(settings, "AdminB", "AdminPassB99!")

        assert c1.post("/admin/auth/elevate", json={"admin_password": "AdminPassA99!"}).status_code == 200
        stolen_admin_token = _get_admin_cookie(c1)
        assert stolen_admin_token

        res = c2.get("/admin/probe", headers={"X-Admin-Token": stolen_admin_token})
        assert res.status_code == 401
        assert res.json()["detail"]["code"] == "admin_elevation_required"


def test_refresh_keeps_admin_session_while_logout_all_invalidates_it(client):
    _create_user_and_login(client, "AdminRefresh", "UserPass123!", make_admin=True)
    cmd_init(get_settings(), "AdminRefresh", "AdminSecret456!")
    assert client.post("/admin/auth/elevate", json={"admin_password": "AdminSecret456!"}).status_code == 200

    # Обычный /auth/refresh не ломает 1-часовую админ-сессию
    assert client.post("/auth/refresh").status_code == 200
    assert client.get("/admin/probe").status_code == 200

    # Сохраняем admin_token и вызываем logout-all -> u_ver растёт, admin_token больше не принимается
    saved_admin_token = _get_admin_cookie(client)
    assert saved_admin_token
    assert client.post("/auth/logout-all").status_code == 200

    # Перезаходим обычным пользователем и пробуем подсунуть старый admin_token
    assert client.post("/auth/login", json={"username": "AdminRefresh", "password": "UserPass123!"}).status_code == 200
    res = client.get("/admin/probe", headers={"X-Admin-Token": saved_admin_token})
    assert res.status_code == 401
    assert res.json()["detail"]["code"] == "admin_elevation_required"


def test_expired_admin_jwt_falls_back_to_regular_user_session(client):
    uid = _create_user_and_login(client, "AdminTimeout", "UserPass123!", make_admin=True)
    cmd_init(get_settings(), "AdminTimeout", "AdminSecret789!")

    now = datetime.now(timezone.utc) - timedelta(hours=2)
    expired_token = jwt.encode(
        {
            "sub": uid,
            "role": "Admin",
            "type": "admin_access",
            "aud": ADMIN_TOKEN_AUDIENCE,
            "u_ver": 0,
            "a_ver": 1,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(hours=1)).timestamp()),
            "jti": "expired-jti-123",
        },
        TEST_ADMIN_SECRET,
        algorithm="HS256",
    )

    res_admin = client.get("/admin/probe", headers={"X-Admin-Token": expired_token})
    assert res_admin.status_code == 401
    assert res_admin.json()["detail"]["code"] == "admin_elevation_required"

    # Пользовательская сессия при этом продолжает работать
    me_res = client.get("/auth/me")
    assert me_res.status_code == 200
    assert me_res.json()["username"] == "AdminTimeout"

    st_res = client.get("/admin/auth/status", headers={"X-Admin-Token": expired_token})
    assert st_res.status_code == 200
    assert st_res.json()["elevated"] is False


def test_three_failed_attempts_deactivate_and_require_cli_reactivation_with_new_password(client):
    uid = _create_user_and_login(client, "AdminLock", "UserPass123!", make_admin=True)
    settings = get_settings()
    cmd_init(settings, "AdminLock", "InitialAdmin123!")

    # Сначала получим действующий admin_token, чтобы проверить что блокировка отзывает и его
    assert client.post("/admin/auth/elevate", json={"admin_password": "InitialAdmin123!"}).status_code == 200
    token_before_lock = _get_admin_cookie(client)
    assert token_before_lock
    assert client.get("/admin/probe").status_code == 200

    r1 = client.post("/admin/auth/elevate", json={"admin_password": "Wrong1!"})
    assert r1.status_code == 401
    assert r1.json()["detail"]["code"] == "invalid_admin_password"
    assert r1.json()["detail"]["attempts_remaining"] == 2

    r2 = client.post("/admin/auth/elevate", json={"admin_password": "Wrong2!"})
    assert r2.status_code == 401
    assert r2.json()["detail"]["code"] == "invalid_admin_password"
    assert r2.json()["detail"]["attempts_remaining"] == 1

    # 3-я ошибка деактивирует позицию в admin.db
    r3 = client.post("/admin/auth/elevate", json={"admin_password": "Wrong3!"})
    assert r3.status_code == 403
    assert r3.json()["detail"]["code"] == "admin_deactivated"
    assert r3.json()["detail"]["attempts_remaining"] == 0

    uid_hmac = compute_admin_uid_hmac(uid, settings)
    cred = get_admin_credentials(settings, uid_hmac)
    assert cred is not None
    assert cred["is_active"] == "deactivated"
    assert cred["failed_attempts"] == 3
    assert cred["password_reset_required"] == 1

    # Старая cookie очищена (401 без токена), передача старого токена в заголовке даёт 403, старый пароль тоже 403
    assert client.get("/admin/probe").status_code == 401
    assert client.get("/admin/probe", headers={"X-Admin-Token": token_before_lock}).status_code == 403
    r_old_pw = client.post("/admin/auth/elevate", json={"admin_password": "InitialAdmin123!"})
    assert r_old_pw.status_code == 403
    assert r_old_pw.json()["detail"]["code"] == "admin_deactivated"

    # Ручной перевод is_active='activated' в БД без смены пароля не обходит password_reset_required
    with get_db_connection(settings.ADMIN_DB_PATH) as conn:
        conn.execute("UPDATE Admin_Credentials SET is_active = 'activated' WHERE uid_hmac = ?", (uid_hmac,))
        conn.commit()
    assert client.post("/admin/auth/elevate", json={"admin_password": "InitialAdmin123!"}).status_code == 403

    # CLI reactivate запрещает повторно использовать старый пароль или пароль входа
    with pytest.raises(AdminCLIError):
        cmd_reactivate(settings, "AdminLock", "InitialAdmin123!")
    with pytest.raises(AdminCLIError):
        cmd_reactivate(settings, "AdminLock", "UserPass123!")

    # Реактивация с новым паролем возвращает доступ
    cmd_reactivate(settings, "AdminLock", "BrandNewAdmin456!")
    st = cmd_status(settings, "AdminLock")
    assert st["is_active"] == "activated"
    assert st["failed_attempts"] == 0
    assert st["password_reset_required"] is False

    assert client.post("/admin/auth/elevate", json={"admin_password": "BrandNewAdmin456!"}).status_code == 200
    assert client.get("/admin/probe").status_code == 200


def test_cli_validation_and_admin_logout_blacklist(client):
    _create_user_and_login(client, "AdminCli", "MainUserPass1!", make_admin=True)
    settings = get_settings()

    # Нельзя задать админ-пароль, совпадающий с основным паролем входа
    with pytest.raises(AdminCLIError):
        cmd_init(settings, "AdminCli", "MainUserPass1!")

    cmd_init(settings, "AdminCli", "AdminCliSecret1!")
    assert client.post("/admin/auth/elevate", json={"admin_password": "AdminCliSecret1!"}).status_code == 200
    token_before_logout = _get_admin_cookie(client)
    assert token_before_logout

    # Выход из админ-сессии отзывает jti, но оставляет обычную пользовательскую сессию
    out = client.post("/admin/auth/logout")
    assert out.status_code == 200
    assert client.get("/admin/probe", headers={"X-Admin-Token": token_before_logout}).status_code == 401
    assert client.get("/auth/me").status_code == 200

    # Деактивация через CLI блокирует смену пароля обычным change-password, требует reactivate
    cmd_deactivate(settings, "AdminCli")
    with pytest.raises(AdminCLIError):
        cmd_change_password(settings, "AdminCli", "AnotherPass123!")
    cmd_reactivate(settings, "AdminCli", "AnotherPass123!")
    assert client.post("/admin/auth/elevate", json={"admin_password": "AnotherPass123!"}).status_code == 200

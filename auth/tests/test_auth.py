"""Комплексные тесты модуля авторизации auth/ и миграций БД db/."""

from __future__ import annotations

import logging
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from auth.config import AuthSettings, get_settings, reset_settings_cache, validate_startup_settings
from auth.db import get_db_connection, init_auth_db, to_utc_iso, utc_now
from auth.dependencies import get_current_uid, get_optional_uid, require_admin
from auth.router import router as auth_router
from auth.security import hash_refresh_token
from db.migrate_duration_sec import migrate_duration_sec, parse_duration_to_sec

TEST_SECRET = "super-secret-jwt-key-for-tests-minimum-32-chars!"
PREV_SECRET = "previous-secret-jwt-key-for-rotation-32-chars!!"


def _create_test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(auth_router, prefix="/auth")

    @app.get("/probe/optional")
    def probe_optional(uid: str | None = Depends(get_optional_uid)):
        return {"uid": uid}

    @app.get("/probe/protected")
    def probe_protected(uid: str = Depends(get_current_uid)):
        return {"uid": uid}

    @app.get("/probe/admin")
    def probe_admin(uid: str = Depends(require_admin)):
        return {"admin_uid": uid}

    return app


@pytest.fixture()
def auth_env(tmp_path, monkeypatch):
    users_db = tmp_path / "users.db"
    movies_db = tmp_path / "movies.db"
    monkeypatch.setenv("JWT_SECRET_KEY", TEST_SECRET)
    monkeypatch.delenv("JWT_SECRET_KEY_PREVIOUS", raising=False)
    monkeypatch.setenv("ACCESS_EXPIRE_MINUTES", "10")
    monkeypatch.setenv("REFRESH_EXPIRE_DAYS", "3")
    monkeypatch.setenv("REFRESH_REUSE_GRACE_SECONDS", "10")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("COOKIE_SAMESITE", "lax")
    monkeypatch.setenv("COOKIE_DOMAIN", "")
    monkeypatch.setenv("AUTH_COOKIE_REFRESH_PATH", "/auth")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080")
    monkeypatch.setenv("USERS_DB_PATH", str(users_db))
    monkeypatch.setenv("MOVIES_DB_PATH", str(movies_db))
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    monkeypatch.delenv("AUTH_TEST_UID", raising=False)
    monkeypatch.setenv("DEBUG", "true")
    reset_settings_cache()
    yield users_db
    reset_settings_cache()


@pytest.fixture()
def client(auth_env):
    app = _create_test_app()
    with TestClient(app) as tc:
        yield tc


def _register_and_login(client: TestClient, username: str, password: str = "StrongPass123!"):
    reg = client.post("/auth/registration", json={"username": username, "password": password})
    assert reg.status_code == 200
    assert reg.json() == {"server_answer": True}
    log = client.post("/auth/login", json={"username": username, "password": password})
    assert log.status_code == 200
    return log


# ------------------------------------------------------------------------------
# 1. Регистрация, дубликат (409), валидация (400), кириллица
# ------------------------------------------------------------------------------

def test_registration_and_duplicate_conflict(client, auth_env):
    res1 = client.post(
        "/auth/registration",
        json={"username": "  Alice_01  ", "password": "Password123!"},
    )
    assert res1.status_code == 200
    assert res1.json() == {"server_answer": True}

    # В БД сохраняется Argon2id хэш, роль User и UUID v4
    with get_db_connection(auth_env) as conn:
        row = conn.execute("SELECT UID, Login, Password, Role, Link_Status FROM Users").fetchone()
    assert row is not None
    assert uuid.UUID(row["UID"]).version == 4
    assert row["Login"] == "Alice_01"
    assert row["Password"].startswith("$argon2id$")
    assert row["Role"] == "User"
    assert row["Link_Status"] is None

    # Дубликат без учёта регистра -> 409 username_taken
    res_dup = client.post(
        "/auth/registration",
        json={"username": "alice_01", "password": "OtherPassword123!"},
    )
    assert res_dup.status_code == 409
    assert res_dup.json()["detail"]["code"] == "username_taken"


def test_registration_validation_errors(client):
    # Слишком короткий логин после strip
    r1 = client.post("/auth/registration", json={"username": "  ab  ", "password": "Password123"})
    assert r1.status_code == 400
    assert r1.json()["detail"]["code"] == "validation_error"

    # Слишком короткий пароль (< 8)
    r2 = client.post("/auth/registration", json={"username": "validuser", "password": "short"})
    assert r2.status_code == 400
    assert r2.json()["detail"]["code"] == "validation_error"
    assert "short" not in r2.json()["detail"]["message"]

    # Попытка передать role в запросе регистрации запрещена
    r3 = client.post(
        "/auth/registration",
        json={"username": "hacker01", "password": "Password123", "role": "Admin"},
    )
    assert r3.status_code == 400
    assert r3.json()["detail"]["code"] == "validation_error"


def test_cyrillic_login_and_nfkc(client):
    _register_and_login(client, "Дмитрий_Кино", "КиноПароль123!")
    me_res = client.get("/auth/me")
    assert me_res.status_code == 200
    me_data = me_res.json()
    assert me_data["username"] == "Дмитрий_Кино"
    assert me_data["role"] == "User"
    assert isinstance(me_data["expires_in"], int)
    assert 0 <= me_data["expires_in"] <= 600


# ------------------------------------------------------------------------------
# 2. Неверный пароль, несуществующий пользователь, фиктивная проверка хэша
# ------------------------------------------------------------------------------

def test_wrong_password_and_unknown_user_dummy_check(client, monkeypatch):
    _register_and_login(client, "user_auth", "CorrectPass123!")
    client.post("/auth/logout")

    # Неверный пароль
    bad_pwd = client.post("/auth/login", json={"username": "user_auth", "password": "wrong"})
    assert bad_pwd.status_code == 401
    assert bad_pwd.json()["detail"]["code"] == "invalid_credentials"

    # Несуществующий пользователь -> вызывается dummy-проверка и возвращается та же ошибка
    called = {"dummy": 0}
    import auth.router as router_mod

    orig_dummy = router_mod.verify_dummy_password

    def spy_dummy(pwd: str):
        called["dummy"] += 1
        return orig_dummy(pwd)

    monkeypatch.setattr(router_mod, "verify_dummy_password", spy_dummy)
    no_user = client.post("/auth/login", json={"username": "nonexistent", "password": "WrongPass123"})
    assert no_user.status_code == 401
    assert no_user.json()["detail"]["code"] == "invalid_credentials"
    assert called["dummy"] == 1


# ------------------------------------------------------------------------------
# 3. Атрибуты cookie, отсутствие токенов в теле ответа
# ------------------------------------------------------------------------------

def test_login_cookie_attributes_and_response_body(client, auth_env, monkeypatch):
    res = _register_and_login(client, "cookie_user", "CookiePass123!")
    body = res.json()
    assert set(body.keys()) == {"username", "role", "expires_in", "message"}
    assert body["username"] == "cookie_user"
    assert body["role"] == "User"
    assert body["expires_in"] == 600
    assert "access_token" not in body
    assert "refresh_token" not in body
    assert "uid" not in body

    set_cookies = res.headers.get_list("set-cookie")
    assert len(set_cookies) == 2

    access_hdr = next(h for h in set_cookies if h.startswith("access_token="))
    refresh_hdr = next(h for h in set_cookies if h.startswith("refresh_token="))

    assert "HttpOnly" in access_hdr
    assert "SameSite=lax" in access_hdr.lower().replace("samesite=lax", "samesite=lax") or "samesite=lax" in access_hdr.lower()
    assert "path=/" in access_hdr.lower()
    assert "max-age=600" in access_hdr.lower()
    assert "secure" not in access_hdr.lower()
    assert "domain=" not in access_hdr.lower()

    assert "HttpOnly" in refresh_hdr
    assert "path=/auth" in refresh_hdr.lower()
    assert "max-age=259200" in refresh_hdr.lower()
    assert "samesite=lax" in refresh_hdr.lower()

    # Проверяем одинаковые атрибуты clear_auth_cookies при COOKIE_SECURE=true и COOKIE_DOMAIN
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("COOKIE_DOMAIN", "cinema.local")
    reset_settings_cache()

    logout_res = client.post("/auth/logout")
    assert logout_res.status_code == 200
    del_cookies = logout_res.headers.get_list("set-cookie")
    assert len(del_cookies) == 2
    del_access = next(h for h in del_cookies if h.startswith("access_token="))
    del_refresh = next(h for h in del_cookies if h.startswith("refresh_token="))
    assert "max-age=0" in del_access.lower()
    assert "domain=cinema.local" in del_access.lower()
    assert "secure" in del_access.lower()
    assert "path=/" in del_access.lower()
    assert "max-age=0" in del_refresh.lower()
    assert "domain=cinema.local" in del_refresh.lower()
    assert "secure" in del_refresh.lower()
    assert "path=/auth" in del_refresh.lower()


# ------------------------------------------------------------------------------
# 4. Refresh с ротацией, grace-окно, повторное использование (отзыв семьи)
# ------------------------------------------------------------------------------

def test_refresh_rotation_grace_and_reuse_detection(auth_env):
    app = _create_test_app()
    with TestClient(app) as tc:
        _register_and_login(tc, "rot_user", "RotatePass123!")
        rt1 = tc.cookies.get("refresh_token")
        assert rt1

        # Обычная ротация: выдаются оба новых cookie, в БД старый токен имеет replaced_by
        ref1 = tc.post("/auth/refresh")
        assert ref1.status_code == 200
        assert ref1.json() == {"expires_in": 600}
        rt2 = tc.cookies.get("refresh_token")
        assert rt2 and rt2 != rt1

        with get_db_connection(auth_env) as conn:
            row1 = conn.execute(
                "SELECT revoked_at, replaced_by, family_id FROM Refresh_Tokens WHERE token_hash = ?",
                (hash_refresh_token(rt1),),
            ).fetchone()
            row2 = conn.execute(
                "SELECT revoked_at, replaced_by, family_id FROM Refresh_Tokens WHERE token_hash = ?",
                (hash_refresh_token(rt2),),
            ).fetchone()
        assert row1["revoked_at"] is not None
        assert row1["replaced_by"] == hash_refresh_token(rt2)
        assert row1["family_id"] == row2["family_id"]
        assert row2["revoked_at"] is None

        # Параллельная вкладка в окне grace (<= REFRESH_REUSE_GRACE_SECONDS):
        # отдаём только новый access cookie, refresh не меняем, семью не отзываем
        tc_tab2 = TestClient(app)
        tc_tab2.cookies.set("refresh_token", rt1, path="/auth")
        grace_res = tc_tab2.post("/auth/refresh")
        assert grace_res.status_code == 200
        assert grace_res.json() == {"expires_in": 600}
        grace_cookies = grace_res.headers.get_list("set-cookie")
        assert any(h.startswith("access_token=") for h in grace_cookies)
        assert not any(h.startswith("refresh_token=") for h in grace_cookies)

        # Повторное использование давно отозванного rt1 -> отзыв всей семьи!
        old_iso = to_utc_iso(utc_now() - timedelta(seconds=30))
        with get_db_connection(auth_env) as conn:
            conn.execute(
                "UPDATE Refresh_Tokens SET revoked_at = ? WHERE token_hash = ?",
                (old_iso, hash_refresh_token(rt1)),
            )
            conn.commit()

        reuse_res = tc_tab2.post("/auth/refresh")
        assert reuse_res.status_code == 401
        assert reuse_res.json()["detail"]["code"] == "refresh_invalid"
        assert any(h.startswith("refresh_token=") and "max-age=0" in h.lower() for h in reuse_res.headers.get_list("set-cookie"))

        # После отзыва семьи действующий ранее rt2 тоже отвергается
        tc.cookies.set("refresh_token", rt2, path="/auth")
        after_reuse = tc.post("/auth/refresh")
        assert after_reuse.status_code == 401
        assert after_reuse.json()["detail"]["code"] == "refresh_invalid"


def test_refresh_expired_and_after_logout(auth_env):
    app = _create_test_app()
    with TestClient(app) as tc:
        _register_and_login(tc, "exp_user", "ExpirePass123!")
        rt = tc.cookies.get("refresh_token")

        # Искусственно просрочим refresh-токен в БД
        past_iso = to_utc_iso(utc_now() - timedelta(minutes=5))
        with get_db_connection(auth_env) as conn:
            conn.execute(
                "UPDATE Refresh_Tokens SET expires_at = ? WHERE token_hash = ?",
                (past_iso, hash_refresh_token(rt)),
            )
            conn.commit()

        res_exp = tc.post("/auth/refresh")
        assert res_exp.status_code == 401
        assert res_exp.json()["detail"]["code"] == "refresh_invalid"

        # Новый вход, logout, затем попытка refresh -> 401 без отзыва чужих семей
        tc.post("/auth/login", json={"username": "exp_user", "password": "ExpirePass123!"})
        rt_live = tc.cookies.get("refresh_token")
        tc_other = TestClient(app)
        tc_other.post("/auth/login", json={"username": "exp_user", "password": "ExpirePass123!"})

        assert tc.post("/auth/logout").status_code == 200
        tc.cookies.set("refresh_token", rt_live, path="/auth")
        assert tc.post("/auth/refresh").status_code == 401
        # Другая семья осталась жива
        assert tc_other.post("/auth/refresh").status_code == 200


# ------------------------------------------------------------------------------
# 5. Logout без access cookie и logout-all
# ------------------------------------------------------------------------------

def test_logout_without_access_cookie_and_blacklist(auth_env):
    app = _create_test_app()
    with TestClient(app) as tc:
        _register_and_login(tc, "logout_user", "LogoutPass123!")
        access_tok = tc.cookies.get("access_token")
        refresh_tok = tc.cookies.get("refresh_token")

        # Удаляем access_token cookie (имитация истечения Max-Age), оставляем только refresh
        tc.cookies.clear()
        tc.cookies.set("refresh_token", refresh_tok, path="/auth")
        res = tc.post("/auth/logout")
        assert res.status_code == 200
        del_headers = res.headers.get_list("set-cookie")
        assert any(h.startswith("access_token=") and "max-age=0" in h.lower() for h in del_headers)
        assert any(h.startswith("refresh_token=") and "max-age=0" in h.lower() for h in del_headers)

        with get_db_connection(auth_env) as conn:
            row = conn.execute(
                "SELECT revoked_at, replaced_by FROM Refresh_Tokens WHERE token_hash = ?",
                (hash_refresh_token(refresh_tok),),
            ).fetchone()
        assert row["revoked_at"] is not None
        assert row["replaced_by"] is None

        # Logout с валидным access-токеном добавляет его jti в Access_Blacklist
        tc.post("/auth/login", json={"username": "logout_user", "password": "LogoutPass123!"})
        live_access = tc.cookies.get("access_token")
        assert tc.post("/auth/logout").status_code == 200

        revoked_check = tc.get("/auth/me", headers={"Authorization": f"Bearer {live_access}"})
        assert revoked_check.status_code == 401
        assert revoked_check.json()["detail"]["code"] == "token_revoked"


def test_logout_all_revokes_all_sessions(auth_env):
    app = _create_test_app()
    with TestClient(app) as tc1:
        _register_and_login(tc1, "multi_user", "MultiPass123!")
        tc2 = TestClient(app)
        tc2.post("/auth/login", json={"username": "multi_user", "password": "MultiPass123!"})

        res_all = tc1.post("/auth/logout-all")
        assert res_all.status_code == 200

        # Сессия 2 не может обновить refresh-токен
        res_ref2 = tc2.post("/auth/refresh")
        assert res_ref2.status_code == 401
        assert res_ref2.json()["detail"]["code"] == "refresh_invalid"


# ------------------------------------------------------------------------------
# 6. /auth/me (гость и пользователь), /auth/check, get_optional_uid, ротация ключа
# ------------------------------------------------------------------------------

def test_me_check_and_optional_uid(client, auth_env, monkeypatch):
    # Гость
    assert client.get("/auth/me").status_code == 401
    assert client.get("/auth/me").json()["detail"]["code"] == "auth_required"

    chk_guest = client.get("/auth/check")
    assert chk_guest.status_code == 401

    opt_guest = client.get("/probe/optional")
    assert opt_guest.status_code == 200
    assert opt_guest.json() == {"uid": None}

    # Авторизованный пользователь
    _register_and_login(client, "viewer_1", "ViewerPass123!")
    me_ok = client.get("/auth/me")
    assert me_ok.status_code == 200
    me_ok_json = me_ok.json()
    assert me_ok_json["username"] == "viewer_1"
    assert me_ok_json["role"] == "User"
    assert isinstance(me_ok_json["expires_in"], int)
    assert 0 <= me_ok_json["expires_in"] <= 600

    chk_ok = client.get("/auth/check")
    assert chk_ok.status_code == 200
    assert chk_ok.content == b""

    opt_auth = client.get("/probe/optional")
    assert opt_auth.status_code == 200
    assert uuid.UUID(opt_auth.json()["uid"]).version == 4

    # Ротация ключа через JWT_SECRET_KEY_PREVIOUS
    old_access = client.cookies.get("access_token")
    uid = opt_auth.json()["uid"]
    monkeypatch.setenv("JWT_SECRET_KEY_PREVIOUS", TEST_SECRET)
    monkeypatch.setenv("JWT_SECRET_KEY", PREV_SECRET)
    reset_settings_cache()

    bearer_client = TestClient(client.app)
    bearer_client.cookies.set("access_token", old_access, path="/")
    assert bearer_client.get("/auth/check").status_code == 200

    # Bearer fallback работает, если cookie отсутствует
    bearer_only = TestClient(client.app)
    assert bearer_only.get("/auth/me", headers={"Authorization": f"Bearer {old_access}"}).status_code == 200

    # Токен с неверным type или отсутствующими обязательными claims отвергается
    bad_type_tok = jwt.encode(
        {
            "sub": uid,
            "exp": int((utc_now() + timedelta(minutes=5)).timestamp()),
            "iat": int(utc_now().timestamp()),
            "jti": "jti-1",
            "type": "refresh",
        },
        PREV_SECRET,
        algorithm="HS256",
    )
    bad_res = bearer_only.get("/auth/check", headers={"Authorization": f"Bearer {bad_type_tok}"})
    assert bad_res.status_code == 401
    assert bad_res.json()["detail"]["code"] == "token_invalid"

    # Просроченный access-токен -> token_expired
    expired_tok = jwt.encode(
        {
            "sub": uid,
            "exp": int((utc_now() - timedelta(minutes=1)).timestamp()),
            "iat": int((utc_now() - timedelta(minutes=11)).timestamp()),
            "jti": "jti-exp",
            "type": "access",
        },
        PREV_SECRET,
        algorithm="HS256",
    )
    exp_res = bearer_only.get("/auth/check", headers={"Authorization": f"Bearer {expired_tok}"})
    assert exp_res.status_code == 401
    assert exp_res.json()["detail"]["code"] == "token_expired"

    # Токен без обязательного claim jti -> token_invalid
    no_jti_tok = jwt.encode(
        {
            "sub": uid,
            "exp": int((utc_now() + timedelta(minutes=5)).timestamp()),
            "iat": int(utc_now().timestamp()),
            "type": "access",
        },
        PREV_SECRET,
        algorithm="HS256",
    )
    no_jti_res = bearer_only.get("/auth/check", headers={"Authorization": f"Bearer {no_jti_tok}"})
    assert no_jti_res.status_code == 401
    assert no_jti_res.json()["detail"]["code"] == "token_invalid"

    # get_optional_uid на невалидном токене возвращает None
    assert bearer_only.get("/probe/optional", headers={"Authorization": f"Bearer {bad_type_tok}"}).json() == {"uid": None}


# ------------------------------------------------------------------------------
# 7. Режим тестирования, валидация старта, require_admin, CSRF
# ------------------------------------------------------------------------------

def test_auth_test_mode_and_startup_validation(auth_env, monkeypatch, caplog):
    test_uid = str(uuid.uuid4())
    monkeypatch.setenv("AUTH_TEST_MODE", "true")
    monkeypatch.setenv("AUTH_TEST_UID", test_uid)
    monkeypatch.setenv("DEBUG", "true")
    reset_settings_cache()

    app = _create_test_app()
    with caplog.at_level(logging.WARNING):
        with TestClient(app) as tc:
            res = tc.get("/probe/protected")
            assert res.status_code == 200
            assert res.json() == {"uid": test_uid}

            opt = tc.get("/probe/optional")
            assert opt.status_code == 200
            assert opt.json() == {"uid": test_uid}

    assert any("AUTH_TEST_MODE" in r.message for r in caplog.records)

    # При DEBUG=false + AUTH_TEST_MODE=true приложение не запускается
    monkeypatch.setenv("DEBUG", "false")
    reset_settings_cache()
    with pytest.raises(ValueError):
        validate_startup_settings()

    # При DEBUG=false и COOKIE_SECURE=false пишется предупреждение при старте
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    monkeypatch.setenv("COOKIE_SECURE", "false")
    reset_settings_cache()
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        validate_startup_settings()
    assert any("COOKIE_SECURE" in r.message for r in caplog.records)

    # При пустом или коротком JWT_SECRET_KEY падает
    monkeypatch.setenv("JWT_SECRET_KEY", "too-short")
    reset_settings_cache()
    with pytest.raises(ValueError):
        AuthSettings(_env_file=None)


def test_require_admin_checks_db_role_not_jwt_claim(client, auth_env):
    _register_and_login(client, "regular_user", "AdminTestPass123!")
    uid = client.get("/probe/protected").json()["uid"]

    # Подделаем access JWT с claim role='Admin' (подписанный реальным секретом), но в БД Role='User'
    forged_admin_claim_jwt = jwt.encode(
        {
            "sub": uid,
            "role": "Admin",
            "exp": int((utc_now() + timedelta(minutes=5)).timestamp()),
            "iat": int(utc_now().timestamp()),
            "jti": "jti-forged-claim",
            "type": "access",
        },
        TEST_SECRET,
        algorithm="HS256",
    )
    bearer_only = TestClient(client.app)
    res_denied = bearer_only.get(
        "/probe/admin",
        headers={"Authorization": f"Bearer {forged_admin_claim_jwt}"},
    )
    assert res_denied.status_code == 403
    assert res_denied.json()["detail"]["code"] == "forbidden"

    # Назначаем роль Admin вручную в БД -> доступ открыт
    with get_db_connection(auth_env) as conn:
        conn.execute("UPDATE Users SET Role = 'Admin' WHERE UID = ?", (uid,))
        conn.commit()

    res_ok = client.get("/probe/admin")
    assert res_ok.status_code == 200
    assert res_ok.json() == {"admin_uid": uid}


def test_csrf_origin_check(client):
    res_bad = client.post(
        "/auth/registration",
        json={"username": "csrf_user", "password": "CsrfPassword123!"},
        headers={"Origin": "https://evil.example"},
    )
    assert res_bad.status_code == 403
    assert res_bad.json()["detail"]["code"] == "csrf_failed"

    res_ok = client.post(
        "/auth/registration",
        json={"username": "csrf_user", "password": "CsrfPassword123!"},
        headers={"Origin": "http://localhost:8080"},
    )
    assert res_ok.status_code == 200


# ------------------------------------------------------------------------------
# 8. Каскадное удаление в схеме БД, очистка просроченных записей, миграция duration_sec
# ------------------------------------------------------------------------------

def test_schema_cascade_and_cleanup_on_login(client, auth_env):
    _register_and_login(client, "cascade_user", "CascadePass123!")
    uid = client.get("/probe/protected").json()["uid"]
    now_iso = to_utc_iso(utc_now())
    past_iso = to_utc_iso(utc_now() - timedelta(days=1))

    with get_db_connection(auth_env) as conn:
        conn.execute(
            "INSERT INTO History (UID, movie_id, Time_code, Updated_At, Finished) VALUES (?, ?, ?, ?, ?)",
            (uid, 10, 120, now_iso, 0),
        )
        conn.execute(
            "INSERT INTO Favorites_Link (UID, movie_id, Added_At) VALUES (?, ?, ?)",
            (uid, 10, now_iso),
        )
        conn.execute(
            "INSERT INTO Watch_Later (UID, movie_id, Added_At) VALUES (?, ?, ?)",
            (uid, 11, now_iso),
        )
        conn.execute(
            "INSERT INTO Access_Blacklist (jti, expires_at) VALUES (?, ?)",
            ("expired-jti", past_iso),
        )
        conn.commit()

    # cleanup_expired_tokens удаляет просроченный jti; maybe_cleanup_expired_tokens ограничивает частоту при повторных входах
    client.post("/auth/login", json={"username": "cascade_user", "password": "CascadePass123!"})
    from auth.config import get_settings
    from auth.db import cleanup_expired_tokens, maybe_cleanup_expired_tokens
    settings = get_settings()
    assert maybe_cleanup_expired_tokens(settings) is False
    cleanup_expired_tokens(settings)
    with get_db_connection(auth_env) as conn:
        bl = conn.execute("SELECT 1 FROM Access_Blacklist WHERE jti = 'expired-jti'").fetchone()
        assert bl is None

        # Каскадное удаление пользователя удаляет History, Favorites_Link, Watch_Later, Refresh_Tokens
        conn.execute("DELETE FROM Users WHERE UID = ?", (uid,))
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM History WHERE UID = ?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM Favorites_Link WHERE UID = ?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM Watch_Later WHERE UID = ?", (uid,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM Refresh_Tokens WHERE uid = ?", (uid,)).fetchone()[0] == 0


def test_duration_sec_migration_idempotency(tmp_path):
    assert parse_duration_to_sec("1 ч 55 мин") == 6900
    assert parse_duration_to_sec("55 мин") == 3300
    assert parse_duration_to_sec("2 ч") == 7200
    assert parse_duration_to_sec("неизвестно") is None

    db_file = tmp_path / "cinema_test.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE movies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pnr TEXT NOT NULL,
            title TEXT NOT NULL,
            duration TEXT NOT NULL
        )
        """
    )
    conn.executemany(
        "INSERT INTO movies (pnr, title, duration) VALUES (?, ?, ?)",
        [
            ("M00001", "Фильм 1", "1 ч 55 мин"),
            ("M00002", "Фильм 2", "55 мин"),
            ("M00003", "Фильм 3", "2 ч"),
            ("M00004", "Фильм 4", "не задано"),
        ],
    )
    conn.commit()
    conn.close()

    res1 = migrate_duration_sec(db_file)
    assert res1["column_added"] is True
    assert res1["updated_count"] == 3
    assert len(res1["unparsed_rows"]) == 1
    assert res1["unparsed_rows"][0]["pnr"] == "M00004"
    assert Path(res1["backup_path"]).is_file()

    # Повторный запуск идемпотентен
    res2 = migrate_duration_sec(db_file)
    assert res2["column_added"] is False
    assert res2["updated_count"] == 0
    assert len(res2["unparsed_rows"]) == 1

    conn = sqlite3.connect(str(db_file))
    rows = conn.execute("SELECT pnr, duration, duration_sec FROM movies ORDER BY id").fetchall()
    conn.close()
    assert rows == [
        ("M00001", "1 ч 55 мин", 6900),
        ("M00002", "55 мин", 3300),
        ("M00003", "2 ч", 7200),
        ("M00004", "не задано", None),
    ]


def test_main_app_mount_smoke(auth_env):
    from backend.main import app as main_app

    with TestClient(main_app) as tc:
        assert tc.get("/auth/me").status_code == 401
        _register_and_login(tc, "main_smoke_user", "SmokePass123!")
        me_res = tc.get("/auth/me")
        assert me_res.status_code == 200
        me_data = me_res.json()
        assert me_data["username"] == "main_smoke_user"
        assert me_data["role"] == "User"
        assert isinstance(me_data["expires_in"], int)
        assert 0 <= me_data["expires_in"] <= 600
        assert tc.get("/auth/check").status_code == 200


def test_in_memory_blacklist_avoids_sqlite_on_valid_tokens(auth_env, monkeypatch):
    import auth.db as auth_db
    from backend.main import app as main_app

    with TestClient(main_app) as tc:
        _register_and_login(tc, "mem_bl_user", "MemBlPass123!")
        assert tc.get("/auth/check").status_code == 200

        # Подменяем get_db_connection, чтобы убедиться, что /auth/check проверяет только память
        def fail_db_call(*args, **kwargs):
            raise AssertionError("SQLite must not be queried for /auth/check when JTI is cached in memory")

        monkeypatch.setattr(auth_db, "get_db_connection", fail_db_call)
        assert tc.get("/auth/check").status_code == 200
        monkeypatch.undo()

        # После выхода токен попадает в SQLite И в память, повторный /auth/check отклоняется 401
        old_access = tc.cookies.get("access_token")
        assert tc.post("/auth/logout").status_code == 200
        chk_revoked = tc.get("/auth/check", headers={"Authorization": f"Bearer {old_access}"})
        assert chk_revoked.status_code == 401
        assert chk_revoked.json()["detail"]["code"] == "token_revoked"

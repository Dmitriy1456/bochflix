"""End-to-end тесты ключевых пользовательских путей и безопасности Bochflix.

Запуск против уже поднятого локального стенда или Staging:
    BOCHFLIX_BASE_URL=http://localhost:8080 .venv/bin/pytest e2e/ -v
"""

from __future__ import annotations

import secrets
from typing import Any, Dict, Tuple

import httpx
import pytest


# =============================================================================
# 1. Доступность стенда, веб-страниц и каталога (гостевой пользователь)
# =============================================================================

def test_e2e_availability_and_frontend_pages(
    guest_client: httpx.Client,
    is_nginx_proxy: bool,
) -> None:
    """Сквозная проверка доступности веб-интерфейса (через Nginx) или корневого API."""
    if is_nginx_proxy:
        root = guest_client.get("/")
        assert root.status_code == 302
        assert root.headers.get("location", "").endswith("/HTML/index.html")

        for page in (
            "/HTML/index.html",
            "/HTML/catalog.html",
            "/HTML/information.html",
            "/HTML/movie.html",
            "/HTML/library.html",
            "/HTML/shorts.html",
            "/HTML/profile.html",
        ):
            r = guest_client.get(page, headers={"Accept": "text/html"})
            assert r.status_code == 200, f"Страница {page} недоступна: {r.status_code}"
            assert "<html" in r.text.lower()
    else:
        health = guest_client.get("/health")
        assert health.status_code == 200
        assert health.json().get("status") == "ok"


def test_e2e_catalog_browsing_banners_and_movie_detail(
    guest_client: httpx.Client,
    sample_movie: Dict[str, Any],
) -> None:
    """Гость открывает главную (баннеры), каталог категорий и карточку фильма по PNR + проверка /api/v1."""
    banners = guest_client.get("/api/banners")
    assert banners.status_code == 200
    assert isinstance(banners.json(), list)

    catalog_cats = guest_client.get("/api/catalog/categories")
    assert catalog_cats.status_code == 200
    cats_data = catalog_cats.json()
    assert isinstance(cats_data, list) and len(cats_data) > 0

    categories_with_movies = guest_client.get("/api/categories", params={"limit": 5})
    assert categories_with_movies.status_code == 200
    assert isinstance(categories_with_movies.json(), list)

    pnr = sample_movie["pnr"]
    assert isinstance(pnr, str) and len(pnr) == 6

    detail = guest_client.get(f"/api/movies/{pnr}")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["pnr"] == pnr
    assert payload["id"] == sample_movie["id"]
    assert isinstance(payload.get("category_ids"), list)

    # Проверка обратной совместимости алиаса /api/v1/movies/{pnr}
    detail_v1 = guest_client.get(f"/api/v1/movies/{pnr}")
    assert detail_v1.status_code == 200
    assert detail_v1.json()["pnr"] == pnr


def test_e2e_cascade_search_and_sqli_safety(
    guest_client: httpx.Client,
    sample_movie: Dict[str, Any],
) -> None:
    """Каскадный поиск по реальному названию, пустому результату и защищённости от SQLi-нагрузки."""
    title = str(sample_movie["title"]).strip()
    query = title[: max(2, min(6, len(title)))]

    found = guest_client.get("/api/movies/search", params={"q": query, "limit": 10})
    assert found.status_code == 200
    body = found.json()
    items = body.get("items", body) if isinstance(body, dict) else body
    assert isinstance(items, list) and len(items) > 0
    assert any(item.get("pnr") == sample_movie["pnr"] for item in items)

    empty = guest_client.get("/api/movies/search", params={"q": "zz_nonexistent_bochflix_99999"})
    assert empty.status_code == 200
    empty_items = empty.json().get("items", [])
    assert empty_items == []

    # Ввод с SQL-инъекцией не вызывает 500 и не возвращает весь каталог
    sqli = guest_client.get("/api/movies/search", params={"q": "' OR '1'='1' --"})
    assert sqli.status_code == 200
    assert sqli.json().get("items", []) == []


# =============================================================================
# 2. Полный жизненный цикл аутентификации (JWT + HttpOnly cookies + logout-all)
# =============================================================================

def test_e2e_auth_registration_login_refresh_and_logout_all(
    base_url: str,
    origin_header: str,
    is_nginx_proxy: bool,
) -> None:
    """Полный путь: регистрация -> конфликт дубликата 409 -> вход -> /me -> /refresh -> /logout-all."""
    username = f"e2e_lc_{secrets.token_hex(4)}"
    password = f"LifeCycle_{secrets.token_hex(5)}!"

    with httpx.Client(
        base_url=base_url,
        headers={"Origin": origin_header, "Accept": "application/json"},
        timeout=15.0,
        follow_redirects=False,
    ) as client:
        reg = client.post("/auth/registration", json={"username": username, "password": password})
        assert reg.status_code in (200, 201)
        assert reg.json().get("server_answer") is True

        # Повторная регистрация тем же логином -> 409 Conflict
        dup = client.post("/auth/registration", json={"username": username, "password": password})
        assert dup.status_code == 409

        # Неверный пароль -> 401
        bad = client.post("/auth/login", json={"username": username, "password": "WrongPassword123!"})
        assert bad.status_code == 401

        # Успешный вход -> установка HttpOnly cookie
        login = client.post("/auth/login", json={"username": username, "password": password})
        assert login.status_code == 200
        login_data = login.json()
        assert login_data["username"] == username
        assert login_data["role"] == "User"
        assert "access_token" in client.cookies
        assert "refresh_token" in client.cookies

        # Профиль текущего пользователя без раскрытия UID
        me = client.get("/auth/me")
        assert me.status_code == 200
        me_data = me.json()
        assert me_data["username"] == username
        assert "uid" not in {k.lower() for k in me_data.keys()}

        # Проверка эндпоинта /auth/check (через Nginx закрыт снаружи с 404, на FastAPI — 200)
        chk = client.get("/auth/check")
        if is_nginx_proxy:
            assert chk.status_code == 404
        else:
            assert chk.status_code == 200

        # Ротация refresh-токена
        ref = client.post("/auth/refresh")
        assert ref.status_code == 200
        assert ref.json().get("expires_in", 0) > 0

        # Глобальный выход со всех устройств
        out = client.post("/auth/logout-all")
        assert out.status_code == 200

        # После logout-all защищённый /auth/me возвращает 401
        me_after = client.get("/auth/me")
        assert me_after.status_code == 401


# =============================================================================
# 3. Библиотека пользователя, прогресс просмотра (>= 90%), импорт и шеринг
# =============================================================================

def test_e2e_user_library_favorites_watch_later_and_progress(
    user_client: httpx.Client,
    sample_movie: Dict[str, Any],
) -> None:
    """Сквозной путь зрителя: прогресс просмотра, история, Избранное, Смотреть позже, импорт."""
    mid = int(sample_movie["id"])

    # 1. Сохранение промежуточного прогресса просмотра
    p1 = user_client.post("/api/user/progress", json={"movie_id": mid, "position": 20})
    assert p1.status_code == 200
    assert p1.json()["position"] == 20

    # Проверка чтения прогресса и наличия фильма в истории
    p_get = user_client.get(f"/api/user/progress/{mid}")
    assert p_get.status_code == 200
    assert p_get.json()["position"] == 20

    hist = user_client.get("/api/user/history")
    assert hist.status_code == 200
    assert any(item["id"] == mid for item in hist.json()["items"])

    # 2. Граничная проверка: позиция, превышающая длительность фильма, отклоняется (400 Bad Request)
    p_overflow = user_client.post("/api/user/progress", json={"movie_id": mid, "position": 10_000_000})
    assert p_overflow.status_code == 400

    # Проверка обновления прогресса на валидную позицию
    p2 = user_client.post("/api/user/progress", json={"movie_id": mid, "position": 45})
    assert p2.status_code == 200
    assert p2.json()["position"] == 45

    # 3. Избранное (PUT -> GET ids -> GET list -> DELETE)
    fav_add = user_client.put(f"/api/user/favorites/{mid}")
    assert fav_add.status_code == 200
    assert fav_add.json()["active"] is True

    fav_ids = user_client.get("/api/user/favorites/ids")
    assert fav_ids.status_code == 200
    assert mid in fav_ids.json()["ids"]

    fav_del = user_client.delete(f"/api/user/favorites/{mid}")
    assert fav_del.status_code == 200
    assert fav_del.json()["active"] is False

    # 4. Смотреть позже
    wl_add = user_client.put(f"/api/user/watch-later/{mid}")
    assert wl_add.status_code == 200
    assert mid in user_client.get("/api/user/watch-later/ids").json()["ids"]
    assert user_client.delete(f"/api/user/watch-later/{mid}").status_code == 200

    # 5. Одноразовый импорт из localStorage (идемпотентный)
    imp = user_client.post(
        "/api/user/import",
        json={"favorites": [mid], "watch_later": [mid], "history": []},
    )
    assert imp.status_code == 200
    assert imp.json()["accepted"] >= 1


def test_e2e_public_favorites_sharing_and_privacy(
    user_client: httpx.Client,
    guest_client: httpx.Client,
    sample_movie: Dict[str, Any],
) -> None:
    """Включение публичного шеринга Избранного, гостевой просмотр без утечки PII и отключение."""
    mid = int(sample_movie["id"])
    assert user_client.put(f"/api/user/favorites/{mid}").status_code == 200

    enabled = user_client.post("/api/user/share/enable")
    assert enabled.status_code == 200
    share_data = enabled.json()
    assert share_data["enabled"] is True
    token = share_data["token"]
    assert isinstance(token, str) and len(token) >= 16

    # Гость открывает публичный список по токену
    pub = guest_client.get(f"/api/public/favorites/{token}")
    assert pub.status_code == 200
    pub_json = pub.json()
    assert any(item["id"] == mid for item in pub_json["items"])
    # Приватность: в ответе нет UID, логина или пароля владельца
    raw_text = pub.text.lower()
    assert "password" not in raw_text
    assert '"uid"' not in raw_text

    # Отключение шеринга -> ссылка перестаёт работать (404 на новом cache-key мимо 15-сек. Nginx кэша)
    disabled = user_client.post("/api/user/share/disable")
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False
    assert guest_client.get(f"/api/public/favorites/{token}", params={"limit": 5}).status_code == 404


# =============================================================================
# 4. Рекомендации и вертикальная лента Кино-shorts
# =============================================================================

def test_e2e_recommendations_guest_and_authenticated(
    guest_client: httpx.Client,
    user_client: httpx.Client,
    sample_movie: Dict[str, Any],
) -> None:
    """Анонимный гостевой хит и персональные витрины hero-banners / for-you (+ алиас /api/v1)."""
    mid = int(sample_movie["id"])

    guest_hit = guest_client.post(
        "/api/recommendations/guest-hits",
        json={"item_id": mid, "event": "DETAIL_VIEW"},
    )
    assert guest_hit.status_code == 202

    for path in (
        "/api/recommendations/hero-banners",
        "/api/recommendations/for-you",
        "/api/v1/recommendations/for-you",
    ):
        r = user_client.post(path, json={"limit": 10})
        assert r.status_code == 200, f"Ошибка на {path}: {r.status_code} {r.text}"
        body = r.json()
        assert "ids" in body and "pnrs" in body
        assert '"uid"' not in r.text.lower()


def test_e2e_shorts_feed_reactions_and_save(
    guest_client: httpx.Client,
    user_client: httpx.Client,
) -> None:
    """Лента Кино-shorts, реакции и сохранение с последующей очисткой."""
    feed = guest_client.get("/api/shorts/feed", params={"limit": 5})
    assert feed.status_code == 200
    data = feed.json()
    items = data.get("items", []) if isinstance(data, dict) else data
    assert isinstance(items, list)

    if not items:
        pytest.skip("В тестовом окружении отсутствуют записи Shorts — проверена пустая выдача ленты.")

    short_id = int(items[0]["shorts_id"] if "shorts_id" in items[0] else items[0]["id"])
    movie_id = int(items[0]["movie_id"])

    react = user_client.put(f"/api/user/shorts/{short_id}/reaction", json={"reaction": 1})
    assert react.status_code == 200

    save = user_client.put(f"/api/user/shorts/{short_id}/save")
    assert save.status_code == 200

    pts = guest_client.get(f"/api/movies/{movie_id}/points")
    assert pts.status_code == 200

    # Очистка реакций и сохранений
    assert user_client.delete(f"/api/user/shorts/{short_id}/reaction").status_code == 200
    assert user_client.delete(f"/api/user/shorts/{short_id}/save").status_code == 200


# =============================================================================
# 5. Контроль доступа и безопасность (сквозные проверки против живого стенда)
# =============================================================================

def test_e2e_security_guest_blocked_from_protected_resources(
    guest_client: httpx.Client,
) -> None:
    """Вектор 1: неавторизованный гость получает 401 на приватных API и медиа, и 404 на /media/video/*."""
    for path in (
        "/auth/me",
        "/api/user/favorites",
        "/api/user/history",
        "/api/user/watch-later",
        "/admin/auth/status",
        "/admin/api/movies",
        "/admin/api/system/overview",
        "/movie/video/nonexistent.mp4",
    ):
        r = guest_client.get(path)
        assert r.status_code == 401, f"Ожидался 401 на GET {path}, получено {r.status_code}"

    # Прямой обход защиты через /media/video/* закрыт с 404
    bypass = guest_client.get("/media/video/test.mp4")
    assert bypass.status_code == 404


def test_e2e_security_regular_user_blocked_from_admin_and_catalog_mutations(
    user_client: httpx.Client,
    sample_movie: Dict[str, Any],
) -> None:
    """Вектор 2: обычный пользователь (Role='User') не имеет доступа к админ-панели и мутациям каталога."""
    assert user_client.get("/admin/auth/status").status_code == 403
    assert user_client.post("/admin/auth/elevate", json={"admin_password": "any-password"}).status_code == 403
    assert user_client.get("/admin/api/movies").status_code == 403
    assert user_client.get("/admin/api/system/overview").status_code == 403

    # Мутирующие маршруты каталога закрыты require_admin_elevated (403 для Role='User')
    assert user_client.post("/api/categories", json={"name": "HackCat", "slug": "hack-cat"}).status_code == 403
    assert user_client.delete(f"/api/movies/{sample_movie['pnr']}").status_code == 403


def test_e2e_security_user_isolation_and_csrf_origin_rejection(
    user_client: httpx.Client,
    secondary_user_session: Tuple[httpx.Client, Dict[str, str]],
    sample_movie: Dict[str, Any],
) -> None:
    """Векторы 3 и 4: изоляция данных между пользователями (IDOR) и блокировка чужого Origin (CSRF 403)."""
    user2_client, _ = secondary_user_session
    mid = int(sample_movie["id"])

    # User 1 добавляет фильм в избранное — User 2 его не видит
    assert user_client.put(f"/api/user/favorites/{mid}").status_code == 200
    u2_favs = user2_client.get("/api/user/favorites/ids")
    assert u2_favs.status_code == 200
    assert mid not in u2_favs.json()["ids"]

    # Запрос с поддельным внешним Origin отклоняется CSRF-проверкой (403)
    csrf_resp = user_client.put(
        f"/api/user/favorites/{mid}",
        headers={"Origin": "https://evil-attacker.example.com"},
    )
    assert csrf_resp.status_code == 403


def test_e2e_security_payload_limit_413_and_path_traversal(
    guest_client: httpx.Client,
    user_client: httpx.Client,
) -> None:
    """Векторы 5 и 6: ограничение тела запроса 413 (MaxBodySizeMiddleware) и защита от Path Traversal."""
    oversized = '{"username":"a","password":"' + ("x" * 70_000) + '"}'
    resp_413 = guest_client.post(
        "/auth/login",
        content=oversized.encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert resp_413.status_code == 413, f"Ожидался 413 Payload Too Large, получено {resp_413.status_code}"

    # Попытка path traversal через защищённый видеомаршрут
    trav = user_client.get("/movie/video/..%2F..%2F.env")
    assert trav.status_code in (400, 403, 404)
    assert "JWT_SECRET_KEY" not in trav.text

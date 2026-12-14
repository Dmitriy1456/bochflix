"""Конфигурация и фикстуры отдельного набора end-to-end тестов Bochflix.

Набор предназначен для запуска против уже поднятого окружения (локального стенда
Nginx + FastAPI или контура Staging). Адрес проверяемой системы передаётся снаружи
через переменную окружения BOCHFLIX_BASE_URL (или BASE_URL) либо CLI-флаг --base-url.
"""

from __future__ import annotations

import os
import secrets
import time
from typing import Any, Dict, Iterator, Optional, Tuple
from urllib.parse import urlparse

import httpx
import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--base-url",
        action="store",
        default=None,
        help="Базовый URL уже запущенного окружения Bochflix (напр. http://localhost:8080).",
    )


def _resolve_base_url(config: pytest.Config) -> str:
    raw = (
        config.getoption("--base-url")
        or os.getenv("BOCHFLIX_BASE_URL")
        or os.getenv("BASE_URL")
    )
    if not raw or not raw.strip():
        raise pytest.UsageError(
            "Не задан адрес проверяемой системы для E2E-тестов. "
            "Передайте BOCHFLIX_BASE_URL=http://localhost:8080 или --base-url=http://localhost:8080."
        )
    url = raw.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise pytest.UsageError(f"Некорректный URL окружения для E2E-тестов: {raw!r}")
    return url


def _origin_from_url(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


@pytest.fixture(scope="session")
def base_url(request: pytest.FixtureRequest) -> str:
    """Возвращает внешний адрес проверяемой системы и проверяет её доступность."""
    url = _resolve_base_url(request.config)
    try:
        resp = httpx.get(f"{url}/api/banners", timeout=5.0)
    except httpx.HTTPError as exc:
        pytest.fail(
            f"Целевое окружение E2E ({url}) недоступно: {exc}. "
            "Поднимите стенд заранее (например, `./server.sh start -d`) и повторите запуск."
        )
    if resp.status_code != 200:
        pytest.fail(
            f"Целевое окружение E2E ({url}) вернуло неожиданный статус {resp.status_code} на GET /api/banners."
        )
    return url


@pytest.fixture(scope="session")
def origin_header(base_url: str) -> str:
    return _origin_from_url(base_url)


@pytest.fixture(scope="session")
def is_nginx_proxy(base_url: str) -> bool:
    """Определяет, работает ли проверяемый адрес через Nginx-фронтенд (редирект / -> /HTML/index.html)."""
    resp = httpx.get(f"{base_url}/", follow_redirects=False, timeout=5.0)
    return resp.status_code in (301, 302) and "/HTML/index.html" in resp.headers.get("location", "")


class _PacedTransport(httpx.HTTPTransport):
    """Аккуратный HTTP-транспорт для функциональных E2E-тестов (учитывает Nginx rate-limit 30r/s)."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        for attempt in range(4):
            resp = super().handle_request(request)
            if resp.status_code != 429 or attempt == 3:
                return resp
            resp.read()
            resp.close()
            time.sleep(0.35 * (attempt + 1))
        return resp


def _make_client(base_url: str, origin: str) -> httpx.Client:
    return httpx.Client(
        base_url=base_url,
        headers={"Origin": origin, "Accept": "application/json"},
        timeout=15.0,
        follow_redirects=False,
        transport=_PacedTransport(),
    )


@pytest.fixture()
def guest_client(base_url: str, origin_header: str) -> Iterator[httpx.Client]:
    """Чистый HTTP-клиент без cookies (гостевой пользователь)."""
    with _make_client(base_url, origin_header) as client:
        yield client


@pytest.fixture(scope="session")
def sample_movie(base_url: str) -> Dict[str, Any]:
    """Берёт существующий полнометражный фильм из каталога живого окружения (без модификации медиатеки)."""
    resp = httpx.get(f"{base_url}/api/movies", params={"limit": 30}, timeout=10.0)
    assert resp.status_code == 200, f"Не удалось получить каталог фильмов: {resp.status_code}"
    items = resp.json()
    assert isinstance(items, list) and len(items) > 0, "Каталог фильмов пуст — заполните тестовые данные."
    for item in items:
        if not item.get("is_series") and "ч" in str(item.get("duration") or ""):
            return item
    for item in items:
        if not item.get("is_series"):
            return item
    return items[0]


@pytest.fixture(scope="session")
def sample_second_movie(base_url: str, sample_movie: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Второй фильм из каталога (если в БД >= 2 фильмов) для проверок списков и шеринга."""
    resp = httpx.get(f"{base_url}/api/movies", params={"limit": 10}, timeout=10.0)
    assert resp.status_code == 200
    items = resp.json()
    for item in items:
        if item.get("id") != sample_movie.get("id"):
            return item
    return None


def _register_and_login(base_url: str, origin: str, prefix: str) -> Tuple[httpx.Client, Dict[str, str]]:
    client = _make_client(base_url, origin)
    username = f"{prefix}_{secrets.token_hex(4)}"
    password = f"E2ePass_{secrets.token_hex(6)}!"

    reg_resp = client.post(
        "/auth/registration",
        json={"username": username, "password": password},
    )
    assert reg_resp.status_code in (200, 201), (
        f"Ошибка регистрации тестового пользователя {username}: {reg_resp.status_code} {reg_resp.text}"
    )

    login_resp = client.post(
        "/auth/login",
        json={"username": username, "password": password},
    )
    assert login_resp.status_code == 200, (
        f"Ошибка входа тестового пользователя {username}: {login_resp.status_code} {login_resp.text}"
    )
    return client, {"username": username, "password": password}


def _cleanup_user_state(client: httpx.Client) -> None:
    """Очищает изменяемые пользовательские данные после прогона, обеспечивая воспроизводимость."""
    try:
        client.delete("/api/user/history")
        client.post("/api/user/share/disable")
        favs = client.get("/api/user/favorites/ids")
        if favs.status_code == 200:
            for mid in favs.json().get("ids", []):
                client.delete(f"/api/user/favorites/{mid}")
        wl = client.get("/api/user/watch-later/ids")
        if wl.status_code == 200:
            for mid in wl.json().get("ids", []):
                client.delete(f"/api/user/watch-later/{mid}")
    except httpx.HTTPError:
        pass


@pytest.fixture(scope="session")
def primary_user_session(base_url: str, origin_header: str) -> Iterator[Tuple[httpx.Client, Dict[str, str]]]:
    """Основной тестовый пользователь (Role='User') на время E2E-сессии."""
    client, creds = _register_and_login(base_url, origin_header, "e2e_u1")
    try:
        yield client, creds
    finally:
        _cleanup_user_state(client)
        try:
            client.post("/auth/logout-all")
        except httpx.HTTPError:
            pass
        client.close()


@pytest.fixture(scope="session")
def secondary_user_session(base_url: str, origin_header: str) -> Iterator[Tuple[httpx.Client, Dict[str, str]]]:
    """Второй изолированный пользователь для проверки разграничения доступа (IDOR / isolation)."""
    client, creds = _register_and_login(base_url, origin_header, "e2e_u2")
    try:
        yield client, creds
    finally:
        _cleanup_user_state(client)
        try:
            client.post("/auth/logout-all")
        except httpx.HTTPError:
            pass
        client.close()


@pytest.fixture()
def user_client(primary_user_session: Tuple[httpx.Client, Dict[str, str]]) -> Iterator[httpx.Client]:
    """Очищает состояние основного пользователя до и после каждого теста."""
    client, _ = primary_user_session
    _cleanup_user_state(client)
    yield client
    _cleanup_user_state(client)

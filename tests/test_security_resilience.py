"""Автотесты защитных механизмов: лимиты параметров, Argon2id, body-size, логи, SQLite 503 и JS-повторы."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from auth.config import reset_settings_cache
from auth.security import hash_password, verify_password
from backend.main import app

TEST_SECRET = "super-secret-jwt-key-for-tests-minimum-32-chars!"
JSC_BIN = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    users_db = tmp_path / "users.db"
    movies_db = tmp_path / "cinema.db"
    monkeypatch.setenv("JWT_SECRET_KEY", TEST_SECRET)
    monkeypatch.delenv("JWT_SECRET_KEY_PREVIOUS", raising=False)
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("COOKIE_SAMESITE", "lax")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:8080,http://127.0.0.1:8080")
    monkeypatch.setenv("USERS_DB_PATH", str(users_db))
    monkeypatch.setenv("MOVIES_DB_PATH", str(movies_db))
    monkeypatch.setenv("AUTH_TEST_MODE", "false")
    monkeypatch.setenv("DEBUG", "true")
    reset_settings_cache()
    yield users_db
    reset_settings_cache()


def test_parameter_and_schema_bounds(isolated_env):
    from auth.dependencies import require_admin_elevated

    app.dependency_overrides[require_admin_elevated] = lambda: "test-admin-uid"
    try:
        with TestClient(app) as tc:
            # Query limits
            assert tc.get("/api/movies?limit=201").status_code == 422
            assert tc.get("/api/movies?offset=100001").status_code == 422
            assert tc.get("/api/movies?category_slug=" + ("a" * 101)).status_code == 422
            assert tc.get("/api/categories?offset=100001").status_code == 422
            assert tc.get("/api/categories?limit=51").status_code == 422
            assert tc.get("/api/movies/" + ("X" * 33)).status_code == 422

            # extra="forbid" on MovieCreate & CategoryCreate & EpisodeCreate
            r_extra_cat = tc.post("/api/categories", json={"name": "TestCat", "extra_field": 1})
            assert r_extra_cat.status_code == 422

            # Arbitrary local file path rejection in HTTP POST /api/categories
            r_local_file = tc.post("/api/categories", json={"name": "LeakTest", "icon_path": str(Path("requirements.txt").resolve())})
            assert r_local_file.status_code == 400

            # Too many categories in MovieCreate
            r_many_cats = tc.post(
                "/api/movies",
                json={
                    "title": "Test",
                    "description": "Desc",
                    "duration": "1 ч",
                    "quality": "FHD",
                    "poster_url": "/p.jpg",
                    "banner": "/b.jpg",
                    "mobile_poster": "/m.jpg",
                    "categories": [f"cat{i}" for i in range(25)],
                },
            )
            assert r_many_cats.status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_password_length_checked_before_argon2(isolated_env, monkeypatch):
    import auth.security as sec_mod

    argon_calls = {"hash": 0, "verify": 0}
    real_hasher = sec_mod._PASSWORD_HASHER

    class _SpyHasher:
        def hash(self, pwd):
            argon_calls["hash"] += 1
            return real_hasher.hash(pwd)

        def verify(self, h, pwd):
            argon_calls["verify"] += 1
            return real_hasher.verify(h, pwd)

        def check_needs_rehash(self, h):
            return real_hasher.check_needs_rehash(h)

    monkeypatch.setattr(sec_mod, "_PASSWORD_HASHER", _SpyHasher())

    # Прямая проверка защитных функций
    with pytest.raises(ValueError):
        hash_password("A" * 129)
    assert verify_password("$argon2id$v=19$m=65536,t=3,p=4$dummy$dummy", "A" * 129) is False
    assert argon_calls == {"hash": 0, "verify": 0}

    # HTTP-уровень: 200-символьный пароль отвергается на 400 validation_error без вызова Argon2id
    with TestClient(app) as tc:
        r_reg = tc.post("/auth/registration", json={"username": "pwd_test_user", "password": "A" * 200})
        assert r_reg.status_code == 400
        assert r_reg.json()["detail"]["code"] == "validation_error"

        r_log = tc.post("/auth/login", json={"username": "pwd_test_user", "password": "A" * 200})
        assert r_log.status_code == 400
        assert r_log.json()["detail"]["code"] == "validation_error"

    assert argon_calls == {"hash": 0, "verify": 0}


def test_argon2_concurrency_limit_returns_503_and_keeps_me_responsive(isolated_env, monkeypatch):
    import httpx
    import auth.router as router_mod

    monkeypatch.setenv("ARGON2_MAX_CONCURRENCY", "1")
    monkeypatch.setenv("ARGON2_ACQUIRE_TIMEOUT_SEC", "0.15")
    reset_settings_cache()

    entered = threading.Event()
    release = threading.Event()

    def slow_dummy(pwd: str):
        entered.set()
        release.wait(timeout=2.0)

    monkeypatch.setattr(router_mod, "verify_dummy_password", slow_dummy)

    with TestClient(app) as tc:
        assert tc.post("/auth/registration", json={"username": "fast_me_user", "password": "StrongPass123!"}).status_code == 200
        assert tc.post("/auth/login", json={"username": "fast_me_user", "password": "StrongPass123!"}).status_code == 200
        valid_cookies = dict(tc.cookies)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            t_first = asyncio.create_task(
                client.post("/auth/login", json={"username": "ghost_1", "password": "Wrong123!"})
            )
            # Ждём входа первого запроса в Argon2-исполнитель (в отдельном потоке)
            while not entered.is_set():
                await asyncio.sleep(0.01)

            # Пока первый запрос держит единственный слот Argon2id:
            # 1) /auth/me остаётся отзывчивым (< 0.5s)
            async with httpx.AsyncClient(transport=transport, base_url="http://test", cookies=valid_cookies) as me_client:
                t_me = time.perf_counter()
                r_me = await me_client.get("/auth/me")
                me_ms = (time.perf_counter() - t_me) * 1000
            assert r_me.status_code == 200
            assert me_ms < 500

            # 2) Второй одновременный /auth/login получает 503 server_busy по таймауту семафора
            r2 = await client.post("/auth/login", json={"username": "ghost_2", "password": "Wrong123!"})
            assert r2.status_code == 503
            assert r2.json()["detail"]["code"] == "server_busy"
            assert r2.headers.get("retry-after") == "2"

            release.set()
            r1 = await t_first
            assert r1.status_code == 401

    asyncio.run(scenario())


def test_request_body_size_limit_middleware(isolated_env, monkeypatch):
    monkeypatch.setenv("AUTH_MAX_BODY_BYTES", "2048")
    monkeypatch.setenv("API_MAX_BODY_BYTES", "8192")
    reset_settings_cache()

    with TestClient(app) as tc:
        # Auth limit (2 KB)
        r_auth_big = tc.post(
            "/auth/login",
            content=json.dumps({"username": "u", "password": "p", "pad": "A" * 3000}),
            headers={"Content-Type": "application/json"},
        )
        assert r_auth_big.status_code == 413
        assert r_auth_big.json()["detail"]["code"] == "payload_too_large"

        # Streaming chunked body without Content-Length
        def chunk_gen():
            yield b'{"username":"u","password":"p","pad":"'
            for _ in range(10):
                yield b"A" * 400
            yield b'"}'

        r_auth_chunked = tc.post(
            "/auth/login",
            content=chunk_gen(),
            headers={"Content-Type": "application/json"},
        )
        assert r_auth_chunked.status_code == 413

        # API limit (8 KB)
        r_api_big = tc.post(
            "/api/movies",
            content=json.dumps({"title": "T", "pad": "B" * 10000}),
            headers={"Content-Type": "application/json"},
        )
        assert r_api_big.status_code == 413


def test_auth_error_log_rate_limiting(isolated_env, monkeypatch, caplog):
    monkeypatch.setenv("LOG_ERROR_RATE_PER_SEC", "1.0")
    monkeypatch.setenv("LOG_ERROR_BURST", "3")
    reset_settings_cache()

    with TestClient(app) as tc:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="cinema.auth.dependencies"):
            for _ in range(30):
                res = tc.get("/auth/me")
                assert res.status_code == 401

        auth_records = [r for r in caplog.records if r.name == "cinema.auth.dependencies" and "auth_error" in r.message]
        assert len(auth_records) <= 4


def test_login_bruteforce_and_registration_quota(isolated_env, monkeypatch):
    monkeypatch.setenv("LOGIN_FAIL_PAIR_SOFT_THRESHOLD", "3")
    monkeypatch.setenv("REG_IP_PER_MINUTE_LIMIT", "2")
    monkeypatch.setenv("REG_IP_DAILY_LIMIT", "5")
    reset_settings_cache()

    with TestClient(app) as tc:
        assert tc.post("/auth/registration", json={"username": "bf_user1", "password": "StrongPass123!"}).status_code == 200
        assert tc.post("/auth/registration", json={"username": "bf_user2", "password": "StrongPass123!"}).status_code == 200
        # 3-я регистрация с того же IP за минуту -> 429
        r_reg_limit = tc.post("/auth/registration", json={"username": "bf_user3", "password": "StrongPass123!"})
        assert r_reg_limit.status_code == 429
        assert r_reg_limit.json()["detail"]["code"] == "rate_limited"

        # 3 неудачных входа по паре (IP, логин) -> 4-й возвращает 429 с Retry-After до Argon2id
        for _ in range(3):
            r_bad = tc.post("/auth/login", json={"username": "bf_user1", "password": "wrong"})
            assert r_bad.status_code == 401
        r_throttled = tc.post("/auth/login", json={"username": "bf_user1", "password": "wrong"})
        assert r_throttled.status_code == 429
        assert int(r_throttled.headers["retry-after"]) >= 1

        # Другой пользователь bf_user2 с тем же IP по-прежнему может войти (нет блокировки других логинов)
        r_other_ok = tc.post("/auth/login", json={"username": "bf_user2", "password": "StrongPass123!"})
        assert r_other_ok.status_code == 200


def test_sqlite_locked_returns_503_not_500(isolated_env, monkeypatch):
    import auth.router as router_mod

    def raise_locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(router_mod, "get_refresh_token", raise_locked)

    with TestClient(app) as tc:
        tc.cookies.set("refresh_token", "dummy-token-value", path="/auth")
        res = tc.post("/auth/refresh")
        assert res.status_code == 503
        assert res.json()["detail"]["code"] == "db_busy"
        assert res.headers.get("retry-after") == "1"


def test_nginx_hardening_directives():
    nginx_conf = Path("deploy/nginx.conf").read_text(encoding="utf-8")
    assert "@fallback_movie_video" not in nginx_conf
    assert "error_page 500 502 503 504 = @auth_unavailable;" in nginx_conf
    assert "proxy_cache auth_check_cache;" in nginx_conf
    assert "proxy_cache_lock on;" in nginx_conf
    assert "max_ranges 2;" in nginx_conf
    assert "limit_conn conn_per_ip_video" in nginx_conf
    assert "limit_rate " in nginx_conf
    assert "large_client_header_buffers 4 8k;" in nginx_conf
    assert "client_header_timeout 10s;" in nginx_conf
    assert "client_body_timeout 10s;" in nginx_conf


@pytest.mark.skipif(not JSC_BIN.is_file(), reason="JavaScriptCore (jsc) недоступен")
def test_js_client_finite_retries_and_cross_tab_logout():
    """Проверяет реальный JS-код auth-client.js и frontend_loader.js в движке JavaScriptCore."""
    auth_client_js = Path("front-end/JS/auth-client.js").read_text(encoding="utf-8")
    loader_js = Path("front-end/JS/frontend_loader.js").read_text(encoding="utf-8")

    harness = r"""
    let nowMs = 1000000;
    Date.now = () => nowMs;
    const console = { log() {}, info() {}, warn() {}, error() {} };
    const timers = [];
    let nextTimerId = 1;
    function setTimeout(fn, delay) {
        const id = nextTimerId++;
        timers.push({ id, fn, runAt: nowMs + Math.max(0, delay || 0), delay: delay || 0 });
        return id;
    }
    function clearTimeout(id) {
        const idx = timers.findIndex(t => t.id === id);
        if (idx >= 0) timers.splice(idx, 1);
    }
    function setInterval() { return 0; }
    function clearInterval() {}

    async function flushTimers(maxSteps = 50) {
        for (let step = 0; step < maxSteps && timers.length > 0; step++) {
            timers.sort((a, b) => a.runAt - b.runAt);
            const next = timers.shift();
            if (next.runAt > nowMs) nowMs = next.runAt;
            await next.fn();
            await Promise.resolve();
            await Promise.resolve();
        }
    }

    function createEnv(tabName, channelBus, fetchHandler) {
        const docListeners = {};
        const winListeners = {};
        const storageMap = {};
        function makeEl(id) {
            const listeners = {};
            const attrs = {};
            return {
                id,
                tagName: id === 'movie-video' ? 'VIDEO' : 'DIV',
                dataset: {},
                classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
                style: {},
                children: [],
                childNodes: [],
                _src: '',
                paused: false,
                currentTime: 42,
                duration: 600,
                loadCalls: 0,
                pauseCalls: 0,
                get src() { return this._src; },
                set src(v) { this._src = v; attrs.src = v; },
                get currentSrc() { return this._src; },
                setAttribute(k, v) { attrs[k] = String(v); if (k === 'src') this._src = String(v); },
                getAttribute(k) { return attrs[k] !== undefined ? attrs[k] : null; },
                hasAttribute(k) { return attrs[k] !== undefined; },
                removeAttribute(k) { delete attrs[k]; if (k === 'src') this._src = ''; },
                load() { this.loadCalls++; },
                pause() { this.paused = true; this.pauseCalls++; },
                play() { this.paused = false; return Promise.resolve(); },
                addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
                dispatchEvent(ev) {
                    ev.stopImmediatePropagation = () => { ev._stopped = true; };
                    ev.preventDefault = () => {};
                    ev.stopPropagation = () => {};
                    for (const fn of (listeners[ev.type] || [])) {
                        fn(ev);
                        if (ev._stopped) break;
                    }
                },
                querySelector() { return null; },
                querySelectorAll() { return []; },
                appendChild() {},
                insertBefore() {},
            };
        }
        const videoEl = makeEl('movie-video');
        const document = {
            readyState: 'complete',
            visibilityState: 'visible',
            hidden: false,
            head: makeEl('head'),
            body: makeEl('body'),
            addEventListener(ev, fn) { (docListeners[ev] = docListeners[ev] || []).push(fn); },
            dispatchEvent(ev) {
                for (const fn of (docListeners[ev.type] || [])) fn(ev);
            },
            getElementById(id) { return id === 'movie-video' ? videoEl : null; },
            querySelector() { return null; },
            querySelectorAll() { return []; },
            createElement(tag) { return makeEl(tag); },
        };
        class CustomEvent { constructor(type, init) { this.type = type; this.detail = init && init.detail; } }
        class BroadcastChannel {
            constructor(name) {
                this.name = name;
                this._listeners = [];
                channelBus.push(this);
            }
            addEventListener(ev, fn) { if (ev === 'message') this._listeners.push(fn); }
            postMessage(data) {
                for (const ch of channelBus) {
                    if (ch !== this && ch.name === this.name) {
                        for (const fn of ch._listeners) fn({ data });
                    }
                }
            }
        }
        const window = {
            location: { protocol: 'http:', port: '8080', hostname: 'localhost', pathname: '/HTML/movie.html', search: '', href: 'http://localhost:8080/HTML/movie.html' },
            localStorage: {
                getItem: (k) => storageMap[k] || null,
                setItem: (k, v) => { storageMap[k] = String(v); },
                removeItem: (k) => { delete storageMap[k]; },
            },
            sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
            addEventListener(ev, fn) { (winListeners[ev] = winListeners[ev] || []).push(fn); },
            dispatchEvent() {},
            BOCHFLIX_VIDEO_RETRY_DELAYS_MS: [2000, 4000, 8000],
            BOCHFLIX_AUTH_RETRY_DELAYS_MS: [2000, 4000, 8000],
            document,
            CustomEvent,
            BroadcastChannel,
            fetch: fetchHandler,
        };
        return { window, document, videoEl };
    }

    async function runTests() {
        const bus = [];

        // Тест 1: Транзиентная ошибка 500 при видео -> ровно 3 попытки с нарастающей паузой (2s, 4s, 8s) без сброса на playing, затем остановка
        let refreshCalls1 = 0;
        const env1 = createEnv('tab1', bus, async (url) => {
            if (url.endsWith('/auth/me')) return { ok: true, status: 200, json: async () => ({ username: 'u1', role: 'User' }) };
            if (url.endsWith('/auth/refresh')) {
                refreshCalls1++;
                return { ok: false, status: 500, headers: { get: () => null }, json: async () => ({}) };
            }
            return { ok: false, status: 500, json: async () => ({}) };
        });
        const fn1 = new Function('window', 'document', 'CustomEvent', 'BroadcastChannel', 'fetch', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', AUTH_CLIENT_SRC);
        fn1(env1.window, env1.document, env1.window.CustomEvent, env1.window.BroadcastChannel, env1.window.fetch, setTimeout, clearTimeout, setInterval, clearInterval);
        await env1.window.BochflixAuth.init();
        await env1.window.BochflixAuth.guardVideoSource(env1.videoEl, '/movie/video/K2JFC7.mp4', { isTrailer: false });
        if (env1.videoEl.src !== '/movie/video/K2JFC7.mp4') throw new Error('Video src not set after init');

        // Имитируем ошибку и вспышку playing между ними: playing НЕ должен сбрасывать счётчик!
        env1.videoEl.dispatchEvent({ type: 'error' });
        env1.videoEl.dispatchEvent({ type: 'playing' });
        await flushTimers(20);
        if (refreshCalls1 !== 3) throw new Error('Expected exactly 3 recovery attempts, got ' + refreshCalls1);
        if (env1.videoEl.src !== '') throw new Error('Expected video src cleared after exhaustion');
        if (env1.window.BochflixAuth.isAuthenticated() !== false) throw new Error('Expected guest state after exhaustion');

        // Повторный error не запускает повторы после исчерпания и перехода в гостя
        env1.videoEl.dispatchEvent({ type: 'error' });
        await flushTimers(10);
        if (refreshCalls1 !== 3) throw new Error('Expected no further refresh calls, got ' + refreshCalls1);

        // Тест 2: Два таба с видео, в tab2 вызывается logoutAll -> tab1 мгновенно останавливает видео и не шлёт запросов
        const bus2 = [];
        let tabA_refresh = 0;
        const envA = createEnv('tabA', bus2, async (url) => {
            if (url.endsWith('/auth/me')) return { ok: true, status: 200, json: async () => ({ username: 'u2', role: 'User' }) };
            if (url.endsWith('/auth/refresh')) { tabA_refresh++; return { ok: false, status: 401, json: async () => ({}) }; }
            return { ok: true, status: 200, json: async () => ({}) };
        });
        const envB = createEnv('tabB', bus2, async (url) => {
            if (url.endsWith('/auth/me')) return { ok: true, status: 200, json: async () => ({ username: 'u2', role: 'User' }) };
            if (url.endsWith('/auth/logout-all')) return { ok: true, status: 200, json: async () => ({ message: 'ok' }) };
            return { ok: true, status: 200, json: async () => ({}) };
        });
        fn1(envA.window, envA.document, envA.window.CustomEvent, envA.window.BroadcastChannel, envA.window.fetch, setTimeout, clearTimeout, setInterval, clearInterval);
        fn1(envB.window, envB.document, envB.window.CustomEvent, envB.window.BroadcastChannel, envB.window.fetch, setTimeout, clearTimeout, setInterval, clearInterval);
        await envA.window.BochflixAuth.init();
        await envB.window.BochflixAuth.init();
        await envA.window.BochflixAuth.guardVideoSource(envA.videoEl, '/movie/video/WJHL0B.mp4', { isTrailer: false });
        await envB.window.BochflixAuth.logoutAll();
        if (envA.window.BochflixAuth.isAuthenticated() !== false) throw new Error('Tab A did not transition to guest on logoutAll');
        if (envA.videoEl.src !== '') throw new Error('Tab A did not clear video src on logoutAll');
        if (tabA_refresh !== 0) throw new Error('Tab A unexpectedly called refresh');

        // Тест 3: InfiniteCategoriesLoader в frontend_loader.js при ошибке 500 останавливается за 1 запрос
        let catCalls = 0;
        const envL = createEnv('loader', [], async (url) => {
            if (url.includes('/api/categories')) { catCalls++; return { ok: false, status: 500, statusText: 'Err', json: async () => ({}) }; }
            return { ok: true, status: 200, json: async () => ([]) };
        });
        envL.document.readyState = 'loading';
        envL.window.IntersectionObserver = class { observe() {} disconnect() {} };
        envL.window.navigator = { onLine: true };
        envL.document.querySelector = (sel) => sel === '.main__other' ? envL.document.body : null;
        class AbortController { constructor() { this.signal = {}; } abort() {} }
        const fnL = new Function('window', 'document', 'navigator', 'IntersectionObserver', 'AbortController', 'fetch', 'setTimeout', 'clearTimeout', LOADER_SRC + '; return InfiniteCategoriesLoader;');
        const LoaderCls = fnL(envL.window, envL.document, envL.window.navigator, envL.window.IntersectionObserver, AbortController, envL.window.fetch, setTimeout, clearTimeout);
        const loader = new LoaderCls();
        loader.init();
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
        await flushTimers(10);
        if (catCalls !== 1) throw new Error('Expected 1 category fetch before stopping on 500, got ' + catCalls);
        if (loader.hasMore !== false) throw new Error('Expected loader.hasMore === false after error');

        print('JS_TESTS_PASSED');
    }

    runTests().catch(err => { print('JS_TEST_ERR:', err && err.stack || err); quit(1); });
    """

    script = (
        f"const AUTH_CLIENT_SRC = {json.dumps(auth_client_js)};\n"
        f"const LOADER_SRC = {json.dumps(loader_js)};\n"
        + harness
    )
    proc = subprocess.run(
        [str(JSC_BIN), "-e", script],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout} stderr={proc.stderr}"
    assert "JS_TESTS_PASSED" in proc.stdout

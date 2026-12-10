/**
 * ==============================================================================
 * BOCHFLIX — RECOMMENDATIONS EVENT TRACKER (rec-tracker.js)
 * ==============================================================================
 * Автономный клиентский модуль для этапов B и C (не изменяет существующий код
 * до явного подключения `<script>` и вызова `BochflixRecTracker.autoInit()`):
 *
 * - Уважает согласие на cookie (`BochflixCookieBanner.hasConsent()`).
 * - Дедупликация событий в рамках сессии (`sessionStorage` + fallback `Set`).
 * - Этап B (`EARLY_EXIT`): отслеживает реальное время воспроизведения с начала
 *   фильма (< 15с) без учёта перемоток; при уходе со страницы (`pagehide` /
 *   `visibilitychange=hidden`) отправляет `EARLY_EXIT` через `fetch(keepalive)`
 *   или `sendBeacon`, если просмотрено 10..120с (< 10% длительности) и фильм
 *   ранее не был досмотрен. Только для авторизованных пользователей.
 * - Этап C (`DETAIL_VIEW`, `TRAILER_VIEW`, `BANNER_CLICK`):
 *     * для авторизованного -> `POST /api/recommendations/events` (cookie JWT);
 *     * для гостя -> `POST /api/recommendations/guest-hits` (строго анонимно,
 *       `credentials: 'omit'`, без user_id / cookie / fingerprint).
 * - Клиентские хелперы `fetchHeroBanners()` и `fetchForYou()` для двух
 *   целевых POST-запросов, возвращающих `{ ids, pnrs, items, section_title }`.
 */
(function (global) {
    'use strict';

    const CONSENT_STORAGE_KEY = 'bochflix_cookie_consent_v1';
    const CONSENT_COOKIE_NAME = 'bochflix_cookie_consent';
    const GUEST_ALLOWED_EVENTS = new Set([
        'TRAILER_VIEW',
        'DETAIL_VIEW',
        'BANNER_CLICK',
        'SHORT_VIEW',
        'SHORT_SHARED',
        'SHORT_CLICK',
    ]);
    const PNR_RE = /^[0-9A-Z]{6}$/;
    const MAX_PLAYBACK_DELTA_SEC = 5;
    const MAX_SESSION_DEDUP_KEYS = 300;

    const defaults = {
        eventsEndpoint: '/api/recommendations/events',
        guestHitsEndpoint: '/api/recommendations/guest-hits',
        heroBannersEndpoint: '/api/recommendations/hero-banners',
        forYouEndpoint: '/api/recommendations/for-you',
        detailViewDelayMs: 5000,
        trailerViewMinSec: 10,
        earlyExitStartMaxSec: 15,
        earlyExitMinSec: 10,
        earlyExitMaxSec: 120,
        earlyExitMaxRatio: 0.10,
        requireConsent: true,
        sessionStorageKey: 'bochflix_rec_sent_v1',
        requestTimeoutMs: 8000,
    };

    let config = Object.assign({}, defaults, global.BOCHFLIX_REC_TRACKER_CONFIG || {});
    const memorySentKeys = new Set();

    const playerState = {
        active: false,
        videoEl: null,
        target: null,
        durationSec: null,
        sessionStartPos: 0,
        initialFinished: false,
        isTrailer: false,
        lastTime: null,
        watchedSec: 0,
        flushed: false,
        handlers: null,
        lifecycleBound: false,
    };

    const bannerBoundRoots = typeof WeakSet !== 'undefined' ? new WeakSet() : null;

    // ------------------------------------------------------------------ утилиты

    function configure(overrides) {
        if (overrides && typeof overrides === 'object') {
            config = Object.assign({}, config, overrides);
        }
        return Object.assign({}, config);
    }

    function getApiBaseUrl() {
        if (global.BOCHFLIX_API_URL) {
            return String(global.BOCHFLIX_API_URL).replace(/\/+$/, '');
        }
        if (global.location && global.location.protocol && /^https?:/i.test(global.location.protocol)) {
            if (['8080', '80', '443', '8000', ''].includes(String(global.location.port || ''))) {
                return '';
            }
            const host = global.location.hostname || '127.0.0.1';
            return `http://${host}:8000`;
        }
        return '';
    }

    function buildUrl(path) {
        if (/^https?:\/\//i.test(path)) return path;
        const clean = path.startsWith('/') ? path : `/${path}`;
        const base = getApiBaseUrl();
        if (base) return `${base}${clean}`;
        if (global.location && global.location.origin && /^https?:/i.test(global.location.origin)) {
            return `${global.location.origin}${clean}`;
        }
        return clean;
    }

    function isAuthenticated() {
        return Boolean(
            global.BochflixAuth
            && typeof global.BochflixAuth.isAuthenticated === 'function'
            && global.BochflixAuth.isAuthenticated()
        );
    }

    function hasConsent() {
        if (!config.requireConsent) return true;
        if (global.BochflixCookieBanner && typeof global.BochflixCookieBanner.hasConsent === 'function') {
            try {
                return Boolean(global.BochflixCookieBanner.hasConsent());
            } catch (_) {}
        }
        try {
            if (global.localStorage && global.localStorage.getItem(CONSENT_STORAGE_KEY) === 'accepted') {
                return true;
            }
        } catch (_) {}
        try {
            const raw = (typeof document !== 'undefined' && document.cookie) ? document.cookie : '';
            const pairs = raw ? raw.split(';') : [];
            for (let i = 0; i < pairs.length; i += 1) {
                const pair = pairs[i].trim();
                if (pair.startsWith(`${CONSENT_COOKIE_NAME}=`)) {
                    return pair.slice(CONSENT_COOKIE_NAME.length + 1) === '1';
                }
            }
        } catch (_) {}
        return false;
    }

    function normalizeTarget(rawTarget) {
        if (rawTarget === null || rawTarget === undefined) return null;
        if (typeof rawTarget === 'number') {
            return Number.isInteger(rawTarget) && rawTarget >= 1
                ? { item_id: rawTarget, key: `id:${rawTarget}` }
                : null;
        }
        if (typeof rawTarget === 'string') {
            const s = rawTarget.trim();
            if (/^\d+$/.test(s)) {
                const id = parseInt(s, 10);
                return id >= 1 ? { item_id: id, key: `id:${id}` } : null;
            }
            const upper = s.toUpperCase();
            if (PNR_RE.test(upper)) {
                return { pnr: upper, key: `pnr:${upper}` };
            }
            return null;
        }
        if (typeof rawTarget === 'object') {
            const rawId = rawTarget.item_id ?? rawTarget.movieId ?? rawTarget.movie_id ?? rawTarget.content_id ?? rawTarget.id;
            const idNum = Number(rawId);
            if (Number.isInteger(idNum) && idNum >= 1) {
                return { item_id: idNum, key: `id:${idNum}` };
            }
            const rawPnr = rawTarget.pnr ? String(rawTarget.pnr).trim().toUpperCase() : '';
            if (rawPnr && PNR_RE.test(rawPnr)) {
                return { pnr: rawPnr, key: `pnr:${rawPnr}` };
            }
        }
        return null;
    }

    function loadSessionSentSet() {
        try {
            if (global.sessionStorage) {
                const raw = global.sessionStorage.getItem(config.sessionStorageKey);
                if (raw) {
                    const parsed = JSON.parse(raw);
                    if (Array.isArray(parsed)) {
                        parsed.forEach((k) => {
                            if (typeof k === 'string') memorySentKeys.add(k);
                        });
                    }
                }
            }
        } catch (_) {}
        return memorySentKeys;
    }

    function markSessionSent(dedupKey) {
        const set = loadSessionSentSet();
        if (set.has(dedupKey)) return false;
        set.add(dedupKey);
        while (set.size > MAX_SESSION_DEDUP_KEYS) {
            const first = set.values().next().value;
            set.delete(first);
        }
        try {
            if (global.sessionStorage) {
                global.sessionStorage.setItem(config.sessionStorageKey, JSON.stringify(Array.from(set)));
            }
        } catch (_) {}
        return true;
    }

    function unmarkSessionSent(dedupKey) {
        memorySentKeys.delete(dedupKey);
        try {
            if (global.sessionStorage) {
                global.sessionStorage.setItem(config.sessionStorageKey, JSON.stringify(Array.from(memorySentKeys)));
            }
        } catch (_) {}
    }

    function resetSessionDedup() {
        memorySentKeys.clear();
        try {
            if (global.sessionStorage) {
                global.sessionStorage.removeItem(config.sessionStorageKey);
            }
        } catch (_) {}
    }

    function supportsFetchKeepalive() {
        try {
            if (typeof Request === 'function') {
                const ref = (global.location && global.location.href && /^https?:/i.test(global.location.href))
                    ? global.location.href
                    : 'http://localhost/';
                return 'keepalive' in new Request(ref);
            }
        } catch (_) {}
        return false;
    }

    function postJsonKeepalive(endpoint, payload, includeCredentials) {
        const url = buildUrl(endpoint);
        const body = JSON.stringify(payload);
        const creds = includeCredentials ? 'include' : 'omit';
        const doFetch = () => Promise.resolve(
            global.fetch(url, {
                method: 'POST',
                credentials: creds,
                keepalive: true,
                headers: {
                    'Content-Type': 'application/json',
                    Accept: 'application/json',
                },
                body,
            })
        ).then((r) => Boolean(r && r.ok)).catch(() => false);

        if (typeof global.fetch === 'function' && (supportsFetchKeepalive() || !includeCredentials)) {
            try {
                return doFetch();
            } catch (_) {}
        }
        if (
            includeCredentials
            && global.navigator
            && typeof global.navigator.sendBeacon === 'function'
            && typeof Blob === 'function'
        ) {
            try {
                const blob = new Blob([body], { type: 'application/json' });
                return Promise.resolve(Boolean(global.navigator.sendBeacon(url, blob)));
            } catch (_) {}
        }
        if (typeof global.fetch === 'function') {
            try {
                return doFetch();
            } catch (_) {}
        }
        return Promise.resolve(false);
    }

    async function postJson(endpoint, payload, options) {
        const opts = options || {};
        const includeCreds = Boolean(opts.credentials);
        if (opts.keepalive) {
            return postJsonKeepalive(endpoint, payload, includeCreds);
        }
        const headers = {
            'Content-Type': 'application/json',
            Accept: 'application/json',
        };
        const body = JSON.stringify(payload);
        try {
            if (includeCreds && global.BochflixAuth && typeof global.BochflixAuth.apiFetch === 'function') {
                const res = await global.BochflixAuth.apiFetch(endpoint, { method: 'POST', headers, body });
                return Boolean(res && res.ok);
            }
            if (typeof global.fetch !== 'function') return false;
            const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
            const timer = controller ? setTimeout(() => controller.abort(), config.requestTimeoutMs) : null;
            try {
                const res = await global.fetch(buildUrl(endpoint), {
                    method: 'POST',
                    credentials: includeCreds ? 'include' : 'omit',
                    headers,
                    body,
                    signal: controller ? controller.signal : undefined,
                });
                return Boolean(res && res.ok);
            } finally {
                if (timer !== null) clearTimeout(timer);
            }
        } catch (_) {
            return false;
        }
    }

    // ------------------------------------------------------------------ отправка событий (этапы B и C)

    async function trackEvent(eventType, rawTarget, options) {
        const opts = options || {};
        const etype = String(eventType || '').trim().toUpperCase();
        if (!etype) return { sent: false, reason: 'invalid_event' };
        if (!hasConsent()) return { sent: false, reason: 'no_consent' };

        const target = normalizeTarget(rawTarget);
        if (!target) return { sent: false, reason: 'invalid_target' };

        const authed = isAuthenticated();
        const mode = authed ? 'user' : 'guest';
        if (!authed && !GUEST_ALLOWED_EVENTS.has(etype)) {
            return { sent: false, reason: 'auth_required' };
        }

        const dedupKey = `${mode}:${etype}:${target.key}`;
        if (!opts.skipDedup && !markSessionSent(dedupKey)) {
            return { sent: false, reason: 'duplicate' };
        }

        let endpoint;
        let payload;
        let sendCreds;
        if (authed) {
            endpoint = config.eventsEndpoint;
            sendCreds = true;
            payload = { event: etype };
            if (target.item_id !== undefined) payload.item_id = target.item_id;
            else payload.pnr = target.pnr;
            if (Number.isFinite(opts.progressSeconds) && opts.progressSeconds >= 0) {
                payload.progress_seconds = Math.round(opts.progressSeconds);
            }
            if (Number.isFinite(opts.durationSeconds) && opts.durationSeconds > 0) {
                payload.duration_seconds = Math.round(opts.durationSeconds);
            }
            if (typeof opts.completed === 'boolean') {
                payload.completed = opts.completed;
            }
            if (Number.isFinite(opts.sessionStartPos) && opts.sessionStartPos >= 0) {
                payload.session_start_pos = Math.round(opts.sessionStartPos);
            }
            if (typeof opts.wasFinished === 'boolean') {
                payload.was_finished = opts.wasFinished;
            }
        } else {
            // Строго анонимный хит гостя (без cookies и без персональных полей)
            endpoint = config.guestHitsEndpoint;
            sendCreds = false;
            payload = { event: etype };
            if (target.item_id !== undefined) payload.item_id = target.item_id;
            else payload.pnr = target.pnr;
        }

        const ok = await postJson(endpoint, payload, {
            credentials: sendCreds,
            keepalive: Boolean(opts.keepalive),
        });
        if (!ok && !opts.keepalive && !opts.skipDedup) {
            unmarkSessionSent(dedupKey);
        }
        return { sent: ok, mode, event: etype, target };
    }

    // ------------------------------------------------------------------ этап B: EARLY_EXIT плеера

    function evaluateEarlyExit() {
        if (!playerState.active || playerState.flushed || playerState.isTrailer || playerState.initialFinished) {
            return { eligible: false, reason: 'inactive_or_finished' };
        }
        if (!isAuthenticated()) return { eligible: false, reason: 'auth_required' };
        if (!hasConsent()) return { eligible: false, reason: 'no_consent' };
        if (playerState.sessionStartPos >= config.earlyExitStartMaxSec) {
            return { eligible: false, reason: 'resumed_session' };
        }
        const watched = playerState.watchedSec;
        if (watched < config.earlyExitMinSec) {
            return { eligible: false, reason: 'too_short' };
        }
        if (watched > config.earlyExitMaxSec) {
            return { eligible: false, reason: 'exceeds_max_seconds' };
        }
        const dur = playerState.durationSec;
        if (Number.isFinite(dur) && dur > 0 && config.earlyExitMaxRatio > 0) {
            if ((watched / dur) >= config.earlyExitMaxRatio) {
                return { eligible: false, reason: 'exceeds_max_ratio' };
            }
        }
        return { eligible: true, watchedSec: watched, durationSec: dur };
    }

    function flushEarlyExit() {
        const check = evaluateEarlyExit();
        if (!check.eligible || !playerState.target) {
            return Promise.resolve({ sent: false, reason: check.reason });
        }
        playerState.flushed = true;
        return trackEvent('EARLY_EXIT', playerState.target, {
            progressSeconds: check.watchedSec,
            durationSeconds: check.durationSec,
            sessionStartPos: playerState.sessionStartPos,
            wasFinished: playerState.initialFinished,
            keepalive: true,
        });
    }

    function bindPlayerLifecycle() {
        if (playerState.lifecycleBound) return;
        playerState.lifecycleBound = true;
        if (typeof global.addEventListener === 'function') {
            global.addEventListener('pagehide', () => {
                flushEarlyExit();
            });
        }
        if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
            document.addEventListener('visibilitychange', () => {
                if (document.visibilityState === 'hidden') {
                    flushEarlyExit();
                }
            });
            document.addEventListener('bochflix:auth-change', (ev) => {
                if (!ev || !ev.detail || !ev.detail.authenticated) {
                    detachPlayer({ flush: false });
                }
            });
        }
    }

    function detachPlayer(options) {
        const opts = options || {};
        if (opts.flush) {
            flushEarlyExit();
        }
        if (playerState.videoEl && playerState.handlers && typeof playerState.videoEl.removeEventListener === 'function') {
            Object.entries(playerState.handlers).forEach(([ev, fn]) => {
                playerState.videoEl.removeEventListener(ev, fn);
            });
        }
        playerState.active = false;
        playerState.videoEl = null;
        playerState.target = null;
        playerState.durationSec = null;
        playerState.sessionStartPos = 0;
        playerState.initialFinished = false;
        playerState.isTrailer = false;
        playerState.lastTime = null;
        playerState.watchedSec = 0;
        playerState.flushed = false;
        playerState.handlers = null;
    }

    function attachPlayer(videoEl, options) {
        const opts = options || {};
        detachPlayer({ flush: false });
        const target = normalizeTarget(opts.movieId ?? opts.item_id ?? opts.pnr ?? opts);
        if (!videoEl || !target || opts.isTrailer) {
            return false;
        }
        bindPlayerLifecycle();

        const rawStart = Number(opts.initialPosition ?? videoEl.currentTime ?? 0);
        const rawDur = Number(opts.durationSec ?? videoEl.duration);

        playerState.active = true;
        playerState.videoEl = videoEl;
        playerState.target = target;
        playerState.durationSec = Number.isFinite(rawDur) && rawDur > 0 ? rawDur : null;
        playerState.sessionStartPos = Number.isFinite(rawStart) && rawStart >= 0 ? rawStart : 0;
        playerState.initialFinished = Boolean(opts.initialFinished);
        playerState.isTrailer = false;
        playerState.lastTime = null;
        playerState.watchedSec = 0;
        playerState.flushed = false;

        const syncDuration = () => {
            const d = Number(videoEl.duration);
            if (Number.isFinite(d) && d > 0) {
                playerState.durationSec = d;
            }
        };
        const onTimeUpdate = () => {
            if (!playerState.active) return;
            syncDuration();
            const cur = Number(videoEl.currentTime);
            if (!Number.isFinite(cur) || cur < 0) return;
            if (!videoEl.paused && playerState.lastTime !== null) {
                const dt = cur - playerState.lastTime;
                // Засчитываем только естественный шаг воспроизведения (игнорируем перемотку)
                if (dt > 0 && dt <= MAX_PLAYBACK_DELTA_SEC) {
                    playerState.watchedSec += dt;
                }
            }
            playerState.lastTime = cur;
        };
        const onSeeked = () => {
            const cur = Number(videoEl.currentTime);
            playerState.lastTime = Number.isFinite(cur) && cur >= 0 ? cur : null;
        };
        const onEnded = () => {
            playerState.initialFinished = true;
            playerState.flushed = true;
        };

        playerState.handlers = {
            loadedmetadata: syncDuration,
            timeupdate: onTimeUpdate,
            seeked: onSeeked,
            ended: onEnded,
        };
        if (typeof videoEl.addEventListener === 'function') {
            Object.entries(playerState.handlers).forEach(([ev, fn]) => {
                videoEl.addEventListener(ev, fn);
            });
        }
        return true;
    }

    // ------------------------------------------------------------------ этап C: DETAIL_VIEW / TRAILER_VIEW / BANNER_CLICK

    function trackDetailView(rawTarget, options) {
        const opts = options || {};
        const target = normalizeTarget(rawTarget);
        if (!target) return () => {};
        const delayMs = Number.isFinite(opts.delayMs) && opts.delayMs >= 0 ? opts.delayMs : config.detailViewDelayMs;

        let remainingMs = delayMs;
        let timerId = null;
        let startedAt = null;
        let done = false;

        const clear = () => {
            if (timerId !== null) {
                clearTimeout(timerId);
                timerId = null;
            }
        };

        const isVisible = () => typeof document === 'undefined' || document.visibilityState !== 'hidden';

        const schedule = () => {
            if (done || timerId !== null || !isVisible()) return;
            startedAt = Date.now();
            timerId = setTimeout(() => {
                timerId = null;
                if (done) return;
                done = true;
                cleanupListeners();
                trackEvent('DETAIL_VIEW', target);
            }, Math.max(0, remainingMs));
        };

        const pause = () => {
            if (timerId === null) return;
            clear();
            if (startedAt !== null) {
                remainingMs = Math.max(0, remainingMs - (Date.now() - startedAt));
                startedAt = null;
            }
        };

        const onVis = () => {
            if (done) return;
            if (isVisible()) schedule();
            else pause();
        };

        const cleanupListeners = () => {
            if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
                document.removeEventListener('visibilitychange', onVis);
            }
        };

        if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
            document.addEventListener('visibilitychange', onVis);
        }
        schedule();

        return () => {
            done = true;
            clear();
            cleanupListeners();
        };
    }

    function attachTrailer(videoEl, rawTarget, options) {
        const opts = options || {};
        const target = normalizeTarget(rawTarget);
        if (!videoEl || !target) return () => {};
        const minSec = Number.isFinite(opts.minSec) && opts.minSec > 0 ? opts.minSec : config.trailerViewMinSec;

        let lastTime = null;
        let watched = 0;
        let fired = false;

        const onTimeUpdate = () => {
            if (fired) return;
            const cur = Number(videoEl.currentTime);
            if (!Number.isFinite(cur) || cur < 0) return;
            if (!videoEl.paused && lastTime !== null) {
                const dt = cur - lastTime;
                if (dt > 0 && dt <= MAX_PLAYBACK_DELTA_SEC) {
                    watched += dt;
                }
            }
            lastTime = cur;
            if (watched >= minSec) {
                fired = true;
                detach();
                trackEvent('TRAILER_VIEW', target, { progressSeconds: watched });
            }
        };

        const onSeeked = () => {
            const cur = Number(videoEl.currentTime);
            lastTime = Number.isFinite(cur) && cur >= 0 ? cur : null;
        };

        const detach = () => {
            if (typeof videoEl.removeEventListener === 'function') {
                videoEl.removeEventListener('timeupdate', onTimeUpdate);
                videoEl.removeEventListener('seeked', onSeeked);
            }
        };

        if (typeof videoEl.addEventListener === 'function') {
            videoEl.addEventListener('timeupdate', onTimeUpdate);
            videoEl.addEventListener('seeked', onSeeked);
        }
        return detach;
    }

    function trackBannerClick(rawTarget) {
        return trackEvent('BANNER_CLICK', rawTarget, { keepalive: true });
    }

    function trackShortView(rawTarget, progressSeconds) {
        return trackEvent('SHORT_VIEW', rawTarget, { progressSeconds });
    }

    function trackShortClick(rawTarget) {
        return trackEvent('SHORT_CLICK', rawTarget, { keepalive: true });
    }

    function bindBannerClicks(rootEl) {
        const root = rootEl || (typeof document !== 'undefined' ? document.querySelector('.main__slider') : null);
        if (!root || typeof root.addEventListener !== 'function') return false;
        if (bannerBoundRoots && bannerBoundRoots.has(root)) return true;
        if (bannerBoundRoots) bannerBoundRoots.add(root);

        root.addEventListener('click', (event) => {
            const btn = event.target && typeof event.target.closest === 'function'
                ? event.target.closest('.poster-button__action, .poster-button__info')
                : null;
            if (!btn) return;
            const slide = btn.closest('.main__slider-item');
            if (!slide) return;
            const idAttr = slide.getAttribute('data-id');
            const pnrAttr = slide.getAttribute('data-pnr');
            const target = normalizeTarget({ id: idAttr, pnr: pnrAttr });
            if (target) {
                trackBannerClick(target);
            }
        });
        return true;
    }

    // ------------------------------------------------------------------ целевые POST-запросы рекомендаций

    async function postRecommendEndpoint(endpoint, bodyObj) {
        const headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
        const body = JSON.stringify(bodyObj || {});
        let res;
        if (isAuthenticated() && global.BochflixAuth && typeof global.BochflixAuth.apiFetch === 'function') {
            res = await global.BochflixAuth.apiFetch(endpoint, { method: 'POST', headers, body });
        } else {
            res = await global.fetch(buildUrl(endpoint), {
                method: 'POST',
                credentials: 'include',
                headers,
                body,
            });
        }
        if (!res || !res.ok) {
            throw new Error(`HTTP_${res ? res.status : 0}`);
        }
        return res.json();
    }

    function fetchHeroBanners(payload) {
        return postRecommendEndpoint(config.heroBannersEndpoint, payload);
    }

    function fetchForYou(payload) {
        return postRecommendEndpoint(config.forYouEndpoint, payload);
    }

    // ------------------------------------------------------------------ явная автоинициализация

    function autoInit() {
        if (typeof document === 'undefined') return;
        bindBannerClicks();
        const path = (global.location && global.location.pathname) ? global.location.pathname.toLowerCase() : '';
        if (path.endsWith('/information.html') || path === 'information.html') {
            try {
                const params = new URLSearchParams(global.location.search || '');
                const ident = params.get('id') || params.get('pnr');
                if (ident) {
                    trackDetailView(ident);
                }
            } catch (_) {}
        }
    }

    global.BochflixRecTracker = {
        configure,
        hasConsent,
        trackEvent,
        attachPlayer,
        detachPlayer,
        flushEarlyExit,
        trackDetailView,
        attachTrailer,
        trackBannerClick,
        trackShortView,
        trackShortClick,
        bindBannerClicks,
        fetchHeroBanners,
        fetchForYou,
        autoInit,
        resetSessionDedup,
        _internal: {
            evaluateEarlyExit,
            normalizeTarget,
            getPlayerState: () => ({
                active: playerState.active,
                target: playerState.target,
                watchedSec: playerState.watchedSec,
                durationSec: playerState.durationSec,
                sessionStartPos: playerState.sessionStartPos,
                initialFinished: playerState.initialFinished,
                flushed: playerState.flushed,
            }),
        },
    };

    // Автозапуск ТОЛЬКО если скрипт явно подключён с атрибутом data-auto-init="true"
    if (typeof document !== 'undefined' && document.currentScript && document.currentScript.getAttribute('data-auto-init') === 'true') {
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', autoInit);
        } else {
            autoInit();
        }
    }
})(typeof window !== 'undefined' ? window : globalThis);

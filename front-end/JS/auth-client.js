/**
 * ==============================================================================
 * BOCHFLIX — AUTH CLIENT (auth-client.js)
 * ==============================================================================
 * Клиентский модуль авторизации без хранения токенов в JS / Web Storage.
 * - Все fetch-запросы выполняются с credentials: 'include' (httpOnly cookie).
 * - Состояние { authenticated, username, role } хранится только в памяти страницы.
 * - Инициализация: GET /auth/me -> при 401 один POST /auth/refresh -> повтор GET /auth/me.
 * - apiFetch: при 401 единый общий refresh (single-flight) + один повтор запроса.
 * - Превентивное обновление: таймер по expires_in (за 60 сек, не меньше 30 сек) + visibilitychange.
 * - Защита просмотра фильмов ("Смотреть" и video.error), открытый доступ к трейлерам и каталогу.
 */
(function (global) {
    'use strict';

    const REFRESH_LEAD_SECONDS = 60;
    const MIN_TIMER_SECONDS = 30;
    const REQUEST_TIMEOUT_MS = 10000;
    const REFRESH_BACKOFF_MS = [2000, 4000, 8000];
    const MAX_REFRESH_BACKOFF_FAILURES = 3;
    const VIDEO_RECOVERY_BACKOFF_MS = [2000, 4000, 8000];
    const MAX_VIDEO_RECOVERY_PER_VIEW = 3;
    const MAX_VIDEO_RECOVERY_PER_SESSION = 5;
    const AUTH_SYNC_CHANNEL = 'bochflix_auth_sync';
    const AUTH_SYNC_STORAGE_KEY = 'bochflix_auth_sync_event';
    const TAB_ID = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

    const ERROR_MESSAGES = {
        invalid_credentials: 'Неверный логин или пароль.',
        username_taken: 'Этот логин уже занят. Выберите другой.',
        validation_error: 'Проверьте данные: логин 3–32 символа, пароль 8–128 символов.',
        rate_limited: 'Слишком много попыток. Подождите немного и попробуйте снова.',
        csrf_failed: 'Запрос отклонён проверкой безопасности (Origin).',
        auth_required: 'Войдите или зарегистрируйтесь, чтобы продолжить просмотр.',
        token_expired: 'Сессия истекла. Войдите снова.',
        token_invalid: 'Сессия недействительна. Войдите снова.',
        token_revoked: 'Сессия завершена. Войдите снова.',
        refresh_invalid: 'Сессия истекла. Войдите снова.',
        forbidden: 'Недостаточно прав для выполнения действия.',
        network_error: 'Нет связи с сервером. Проверьте подключение к сети.',
    };

    const state = {
        authenticated: false,
        username: null,
        role: null,
        expiresAtMs: 0,
    };

    let refreshTimerId = null;
    let refreshInFlight = null;
    let initPromise = null;
    let authResolved = false;
    let secondaryMediaAuthCheck = null;
    let pendingSuccessAction = null;
    let promptElements = null;
    let refreshConsecutiveFailures = 0;
    let refreshCooldownUntilMs = 0;
    let refreshBlockedUntilManualAuth = false;
    let syncChannel = null;
    let sessionRecoveryAttempts = 0;
    let lastSessionCheckMs = 0;
    const videoRecoveryControllers = typeof WeakMap !== 'undefined' ? new WeakMap() : null;

    function getAuthBaseUrl() {
        if (global.BOCHFLIX_AUTH_URL) {
            return String(global.BOCHFLIX_AUTH_URL).replace(/\/+$/, '');
        }
        if (global.BOCHFLIX_API_URL) {
            return String(global.BOCHFLIX_API_URL).replace(/\/+$/, '');
        }
        if (global.location && global.location.protocol && global.location.protocol.startsWith('http')) {
            if (['8080', '80', '443', '8000', ''].includes(global.location.port)) {
                return '';
            }
            const hostname = global.location.hostname || '127.0.0.1';
            return `http://${hostname}:8000`;
        }
        return 'http://127.0.0.1:8000';
    }

    function buildUrl(path) {
        if (/^https?:\/\//i.test(path)) return path;
        const clean = path.startsWith('/') ? path : `/${path}`;
        return `${getAuthBaseUrl()}${clean}`;
    }

    function extractErrorCode(payload) {
        if (!payload || typeof payload !== 'object') return null;
        if (payload.detail && typeof payload.detail === 'object' && typeof payload.detail.code === 'string') {
            return payload.detail.code;
        }
        if (typeof payload.code === 'string') {
            return payload.code;
        }
        return null;
    }

    function getReadableError(payload, statusCode, fallbackMessage) {
        const code = extractErrorCode(payload);
        if (code && ERROR_MESSAGES[code]) {
            return ERROR_MESSAGES[code];
        }
        if (statusCode === 429) {
            return ERROR_MESSAGES.rate_limited;
        }
        if (payload && payload.detail && typeof payload.detail === 'object' && payload.detail.message) {
            return String(payload.detail.message);
        }
        return fallbackMessage || 'Произошла ошибка. Попробуйте ещё раз.';
    }

    function clearRefreshTimer() {
        if (refreshTimerId !== null) {
            clearTimeout(refreshTimerId);
            refreshTimerId = null;
        }
    }

    function broadcastAuthEvent(payload) {
        const msg = Object.assign({ tabId: TAB_ID, ts: Date.now() }, payload || {});
        if (syncChannel && typeof syncChannel.postMessage === 'function') {
            try {
                syncChannel.postMessage(msg);
            } catch (_) {}
        }
        try {
            if (global.localStorage) {
                global.localStorage.setItem(AUTH_SYNC_STORAGE_KEY, JSON.stringify(msg));
            }
        } catch (_) {}
    }

    function stopProtectedVideo(videoEl) {
        if (!videoEl) return;
        const currentSrc = videoEl.currentSrc || (videoEl.getAttribute && videoEl.getAttribute('src')) || '';
        if (currentSrc && isTrailerRequest(currentSrc)) return;

        const ctrl = videoRecoveryControllers && videoRecoveryControllers.get(videoEl);
        if (ctrl) {
            ctrl.stopped = true;
            if (ctrl.timerId !== null) {
                clearTimeout(ctrl.timerId);
                ctrl.timerId = null;
            }
            ctrl.inProgress = false;
        }

        try {
            if (typeof videoEl.pause === 'function') videoEl.pause();
            if (typeof videoEl.removeAttribute === 'function') videoEl.removeAttribute('src');
            if (typeof videoEl.load === 'function') videoEl.load();
        } catch (_) {}

        try {
            document.dispatchEvent(new CustomEvent('bochflix:video-auth-stopped', {
                detail: { video: videoEl },
            }));
        } catch (_) {}
    }

    function stopAllProtectedVideos() {
        const videoEl = document.getElementById('movie-video');
        if (videoEl) {
            stopProtectedVideo(videoEl);
        }
    }

    function resetRefreshBackoff() {
        refreshConsecutiveFailures = 0;
        refreshCooldownUntilMs = 0;
        refreshBlockedUntilManualAuth = false;
    }

    function setAuthenticatedState(username, role, expiresInSec, options) {
        const opts = options || {};
        resetRefreshBackoff();
        authResolved = true;
        lastSessionCheckMs = Date.now();
        state.authenticated = true;
        state.username = username || state.username;
        state.role = role || state.role;
        if (Number.isFinite(expiresInSec) && expiresInSec > 0) {
            scheduleProactiveRefresh(expiresInSec);
        }
        syncAuthUI();
        dispatchAuthStateEvent();
        if (opts.broadcast !== false) {
            broadcastAuthEvent({ type: 'session_active', expiresAtMs: state.expiresAtMs });
        }
    }

    function setGuestState(options) {
        const opts = options || {};
        const wasAuthenticated = Boolean(state.authenticated);
        clearRefreshTimer();
        authResolved = true;
        state.authenticated = false;
        state.username = null;
        state.role = null;
        state.expiresAtMs = 0;
        stopAllProtectedVideos();
        syncAuthUI();
        dispatchAuthStateEvent();
        if (opts.broadcast && wasAuthenticated) {
            broadcastAuthEvent({ type: 'logged_out', reason: opts.reason || 'logout' });
        }
    }

    function dispatchAuthStateEvent() {
        document.dispatchEvent(new CustomEvent('bochflix:auth-change', {
            detail: getState(),
        }));
    }

    function getState() {
        return {
            authenticated: Boolean(state.authenticated),
            username: state.username,
            role: state.role,
        };
    }

    function scheduleProactiveRefresh(expiresInSeconds) {
        clearRefreshTimer();
        const expiresIn = Number(expiresInSeconds);
        if (!Number.isFinite(expiresIn) || expiresIn <= 0) return;

        state.expiresAtMs = Date.now() + expiresIn * 1000;
        const delaySeconds = Math.max(MIN_TIMER_SECONDS, expiresIn - REFRESH_LEAD_SECONDS);
        refreshTimerId = setTimeout(() => {
            refreshSession().catch(() => {});
        }, delaySeconds * 1000);
    }

    async function rawFetch(path, options) {
        const opts = Object.assign({}, options || {});
        opts.credentials = 'include';
        if (!opts.signal && typeof AbortController !== 'undefined') {
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
            opts.signal = controller.signal;
            try {
                return await fetch(buildUrl(path), opts);
            } finally {
                clearTimeout(timer);
            }
        }
        return fetch(buildUrl(path), opts);
    }

    function getRetryDelayMs(failureIndex, response) {
        const custom = Array.isArray(global.BOCHFLIX_AUTH_RETRY_DELAYS_MS)
            ? global.BOCHFLIX_AUTH_RETRY_DELAYS_MS
            : REFRESH_BACKOFF_MS;
        const idx = Math.min(Math.max(0, failureIndex), custom.length - 1);
        const base = Number(custom[idx]) || 2000;
        const jitter = Math.floor(Math.random() * Math.min(600, Math.max(50, Math.round(base * 0.25))));
        let delayMs = base + jitter;
        if (response && response.headers && typeof response.headers.get === 'function') {
            const ra = Number(response.headers.get('Retry-After'));
            if (Number.isFinite(ra) && ra > 0) {
                delayMs = Math.max(delayMs, Math.min(60000, ra * 1000));
            }
        }
        return delayMs;
    }

    /**
     * Единый single-flight refreshAccessToken(): параллельные 401 ждут один общий POST /auth/refresh.
     * Включает backoff при 429/5xx/обрыве и немедленную остановку при 401 refresh_invalid.
     */
    async function refreshSession(options) {
        const opts = options || {};
        if (refreshInFlight) {
            return refreshInFlight;
        }
        if (!opts.force && (refreshBlockedUntilManualAuth || Date.now() < refreshCooldownUntilMs)) {
            return false;
        }

        refreshInFlight = (async () => {
            try {
                const res = await rawFetch('/auth/refresh', {
                    method: 'POST',
                    headers: { Accept: 'application/json' },
                });

                if (res.ok) {
                    const data = await res.json().catch(() => ({}));
                    resetRefreshBackoff();
                    authResolved = true;
                    state.authenticated = true;
                    if (data && Number.isFinite(Number(data.expires_in))) {
                        scheduleProactiveRefresh(Number(data.expires_in));
                    }
                    syncAuthUI();
                    dispatchAuthStateEvent();
                    broadcastAuthEvent({ type: 'session_active', expiresAtMs: state.expiresAtMs });
                    return true;
                }

                if (res.status === 401 || res.status === 403) {
                    refreshConsecutiveFailures = 0;
                    refreshCooldownUntilMs = 0;
                    refreshBlockedUntilManualAuth = true;
                    setGuestState({ broadcast: true, reason: 'refresh_invalid' });
                    return false;
                }

                const delayMs = getRetryDelayMs(refreshConsecutiveFailures, res);
                refreshConsecutiveFailures += 1;
                refreshCooldownUntilMs = Date.now() + delayMs;
                if (refreshConsecutiveFailures >= MAX_REFRESH_BACKOFF_FAILURES) {
                    refreshBlockedUntilManualAuth = true;
                }
                return false;
            } catch (_) {
                const delayMs = getRetryDelayMs(refreshConsecutiveFailures, null);
                refreshConsecutiveFailures += 1;
                refreshCooldownUntilMs = Date.now() + delayMs;
                if (refreshConsecutiveFailures >= MAX_REFRESH_BACKOFF_FAILURES) {
                    refreshBlockedUntilManualAuth = true;
                }
                return false;
            } finally {
                refreshInFlight = null;
            }
        })();

        return refreshInFlight;
    }

    function isAuthEndpoint(urlOrPath) {
        const s = String(urlOrPath || '');
        return /\/auth\/(login|registration|refresh)\b/.test(s);
    }

    /**
     * Обёртка над fetch с credentials: 'include' и автоматическим single-flight refresh на 401.
     */
    async function apiFetch(path, options) {
        const reqOpts = Object.assign({}, options || {});
        reqOpts.credentials = 'include';

        let response = await rawFetch(path, reqOpts);

        if (response.status === 401 && !isAuthEndpoint(path)) {
            const refreshed = await refreshSession();
            if (refreshed) {
                const retryOpts = Object.assign({}, options || {});
                retryOpts.credentials = 'include';
                response = await rawFetch(path, retryOpts);
            } else {
                setGuestState({ broadcast: true, reason: 'refresh_invalid' });
                showAuthPrompt({
                    mode: 'login',
                    message: ERROR_MESSAGES.auth_required,
                });
            }
        }

        return response;
    }

    /**
     * Инициализация сессии при загрузке страницы:
     * GET /auth/me -> при 401 один POST /auth/refresh и повтор GET /auth/me -> иначе гость.
     */
    async function initAuth() {
        if (initPromise) return initPromise;

        initPromise = (async () => {
            try {
                let res = await rawFetch('/auth/me', {
                    method: 'GET',
                    headers: { Accept: 'application/json' },
                });

                if (res.status === 401) {
                    const refreshed = await refreshSession();
                    if (refreshed) {
                        res = await rawFetch('/auth/me', {
                            method: 'GET',
                            headers: { Accept: 'application/json' },
                        });
                    }
                }

                if (res.ok) {
                    const user = await res.json().catch(() => null);
                    if (user && user.username) {
                        setAuthenticatedState(
                            user.username,
                            user.role || 'User',
                            Number(user.expires_in),
                            { broadcast: false }
                        );
                        return getState();
                    }
                }
            } catch (_) {
                // При сетевой ошибке остаёмся в состоянии гостя без выброса исключений
            }

            setGuestState({ broadcast: false });
            return getState();
        })();

        return initPromise;
    }

    async function login(username, password) {
        try {
            const res = await rawFetch('/auth/login', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    Accept: 'application/json',
                },
                body: JSON.stringify({ username, password }),
            });
            const data = await res.json().catch(() => null);
            if (!res.ok) {
                return {
                    ok: false,
                    status: res.status,
                    code: extractErrorCode(data),
                    message: getReadableError(data, res.status, ERROR_MESSAGES.invalid_credentials),
                };
            }

            setAuthenticatedState(data.username, data.role, Number(data.expires_in));
            return { ok: true, data };
        } catch (_) {
            return {
                ok: false,
                status: 0,
                code: 'network_error',
                message: ERROR_MESSAGES.network_error,
            };
        }
    }

    async function register(username, password) {
        try {
            const regRes = await rawFetch('/auth/registration', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    Accept: 'application/json',
                },
                body: JSON.stringify({ username, password }),
            });
            const regData = await regRes.json().catch(() => null);
            if (!regRes.ok || !regData || regData.server_answer !== true) {
                return {
                    ok: false,
                    status: regRes.status,
                    code: extractErrorCode(regData),
                    message: getReadableError(regData, regRes.status, 'Не удалось выполнить регистрацию.'),
                };
            }

            // Переносим подход из старого клиента: сразу после успешной регистрации выполняем вход
            return await login(username, password);
        } catch (_) {
            return {
                ok: false,
                status: 0,
                code: 'network_error',
                message: ERROR_MESSAGES.network_error,
            };
        }
    }

    async function logout() {
        try {
            await rawFetch('/auth/logout', {
                method: 'POST',
                headers: { Accept: 'application/json' },
            });
        } catch (_) {
            // Состояние клиента очищается независимо от ответа сети
        } finally {
            refreshBlockedUntilManualAuth = true;
            setGuestState({ broadcast: true, reason: 'logout' });
        }
    }

    async function logoutAll() {
        try {
            await apiFetch('/auth/logout-all', {
                method: 'POST',
                headers: { Accept: 'application/json' },
            });
        } catch (_) {
            // Ignore network failures
        } finally {
            refreshBlockedUntilManualAuth = true;
            setGuestState({ broadcast: true, reason: 'logout_all' });
        }
    }

    // --------------------------------------------------------------------------
    // --------------------------------------------------------------------------
    // Интеграция с окном авторизации Project_28 (.profile / #authModal)
    // и замена «Смотреть» -> «Зарегистрироваться» для гостей
    // --------------------------------------------------------------------------

    const REGISTER_CTA_TEXT = 'Зарегистрироваться';
    const WATCH_CTA_TEXT = 'Смотреть';
    let isSyncingWatchUI = false;
    let isModalSubmitting = false;
    let closingForAuthSuccess = false;

    function injectPromptStyles() {
        if (document.getElementById('bochflix-auth-prompt-styles')) return;
        const style = document.createElement('style');
        style.id = 'bochflix-auth-prompt-styles';
        style.textContent = `
            [hidden] { display: none !important; }
            .header__right-button.is-auth-pending {
                visibility: hidden;
                pointer-events: none;
            }
            .header__right-button.is-auth-hidden {
                display: none !important;
            }
            .header__right-button {
                width: auto;
                min-width: 80px;
                padding: 0 16px;
                white-space: nowrap;
            }
            .poster-button__action.is-auth-register-cta .poster-button__icon,
            .main__top-btn--watch.is-auth-register-cta img,
            .main__top--mobile-play.is-auth-register-cta img {
                display: none !important;
            }
            .poster-button__action.is-auth-register-cta,
            #btn-act.is-auth-register-cta {
                width: auto;
                min-width: 155px;
                padding: 0 20px;
                white-space: nowrap;
            }
            @media (max-width: 1200px) {
                .poster-button__action.is-auth-register-cta,
                #btn-act.is-auth-register-cta {
                    min-width: 135px;
                    padding: 0 16px;
                }
            }
            .main__card-btn--watch.is-auth-register-cta {
                font-size: clamp(0.66rem, 0.78vw, 0.84rem);
                padding: 0 8px;
                white-space: nowrap;
                overflow: hidden;
                text-overflow: ellipsis;
            }
            .bf-profile-error {
                display: none;
                width: 75%;
                margin-top: 10px;
                text-align: center;
                font-size: 0.88rem;
                font-weight: 600;
                line-height: 1.35;
                color: #ff6b6b;
            }
            .bf-profile-error.is-visible {
                display: block;
            }
            .profile.is-session #authForm,
            .profile.is-session .profile__footer,
            .profile.is-session .profile__header--animate {
                display: none !important;
            }
            .bf-profile-session {
                display: none;
                flex-direction: column;
                align-items: center;
                gap: 12px;
                width: 100%;
                padding: 8px 0 6px;
            }
            .profile.is-session .bf-profile-session {
                display: flex;
            }
            .bf-profile-session__info {
                width: 75%;
                text-align: center;
                font-size: 1rem;
                font-weight: 600;
                line-height: 1.45;
                color: #d6d6d6;
            }
            .bf-profile-session__actions {
                width: 100%;
                display: flex;
                flex-direction: column;
                align-items: center;
                gap: 10px;
                margin-top: 6px;
            }
            .bf-profile-session__btn {
                margin-top: 0;
                height: 48px;
            }
            .bf-profile-session__btn--secondary {
                background-color: rgba(255, 255, 255, 0.1);
                color: #ffffff;
                border: 1px solid rgba(255, 255, 255, 0.22);
            }
            @media (max-width: 540px) {
                .bf-profile-error,
                .bf-profile-session__info,
                .bf-profile-session__btn {
                    width: 88%;
                }
            }
        `;
        document.head.appendChild(style);
    }

    function setProfileError(message) {
        const errorBox = document.getElementById('bfProfileError');
        if (!errorBox) return;
        const text = typeof message === 'string' ? message.trim() : '';
        errorBox.textContent = text;
        errorBox.classList.toggle('is-visible', Boolean(text));
    }

    function shakeProfileInputs(profile, selectors) {
        if (!profile) return;
        selectors.forEach((selector) => {
            const input = profile.querySelector(selector);
            const box = input && input.closest ? input.closest('.input-box') : null;
            if (!box) return;
            box.classList.remove('is-error');
            void box.offsetWidth;
            box.classList.add('is-error');
        });
    }

    function ensurePromptElement() {
        if (promptElements && document.body.contains(promptElements.modal)) {
            return promptElements;
        }
        injectPromptStyles();

        const modal = document.getElementById('authModal');
        if (!modal) return null;
        const profile = modal.querySelector('.profile');
        const form = modal.querySelector('#authForm');
        const submitBtn = modal.querySelector('#submitBtn');
        const lineEl = profile ? profile.querySelector('.profile__line') : null;
        if (!profile || !form || !submitBtn) return null;

        let errorBox = form.querySelector('#bfProfileError');
        if (!errorBox) {
            errorBox = document.createElement('div');
            errorBox.id = 'bfProfileError';
            errorBox.className = 'bf-profile-error';
            errorBox.setAttribute('role', 'alert');
            form.insertBefore(errorBox, submitBtn);
        }

        let sessionBox = profile.querySelector('#bfProfileSession');
        if (!sessionBox) {
            sessionBox = document.createElement('div');
            sessionBox.id = 'bfProfileSession';
            sessionBox.className = 'bf-profile-session';
            sessionBox.hidden = true;
            sessionBox.innerHTML = `
                <div class="bf-profile-session__info">
                    Вы вошли как <strong id="bfProfileSessionUser"></strong>
                </div>
                <div class="bf-profile-session__actions">
                    <button type="button" class="profile__main--btn bf-profile-session__btn" id="bfProfileLogoutBtn">
                        <span class="btn-text">Выйти</span>
                    </button>
                    <button type="button" class="profile__main--btn bf-profile-session__btn bf-profile-session__btn--secondary" id="bfProfileLogoutAllBtn">
                        <span class="btn-text">Выйти на всех устройствах</span>
                    </button>
                </div>
            `.trim();
            if (lineEl) {
                profile.insertBefore(sessionBox, lineEl);
            } else {
                profile.appendChild(sessionBox);
            }
        }

        const sessionUserEl = sessionBox.querySelector('#bfProfileSessionUser');
        const logoutBtn = sessionBox.querySelector('#bfProfileLogoutBtn');
        const logoutAllBtn = sessionBox.querySelector('#bfProfileLogoutAllBtn');
        const modeLink = profile.querySelector('#link');

        if (modal.dataset.bfIntegrated !== 'true') {
            modal.dataset.bfIntegrated = 'true';

            form.querySelectorAll('input').forEach((input) => {
                input.addEventListener('input', () => setProfileError(''));
            });

            if (modeLink) {
                modeLink.addEventListener('click', () => setProfileError(''));
            }

            if (logoutBtn) {
                logoutBtn.addEventListener('click', async () => {
                    await logout();
                    hideAuthPrompt();
                });
            }

            if (logoutAllBtn) {
                logoutAllBtn.addEventListener('click', async () => {
                    await logoutAll();
                    hideAuthPrompt();
                });
            }

            const closeObserver = new MutationObserver(() => {
                const isClosed = modal.getAttribute('aria-hidden') === 'true' && !modal.classList.contains('is-open');
                if (isClosed) {
                    setProfileError('');
                    if (!closingForAuthSuccess) {
                        pendingSuccessAction = null;
                    }
                    if (modal.hasAttribute('hidden')) {
                        profile.classList.remove('is-session');
                        sessionBox.hidden = true;
                    }
                }
            });
            closeObserver.observe(modal, {
                attributes: true,
                attributeFilter: ['class', 'aria-hidden', 'hidden'],
            });
        }

        promptElements = { modal, profile, form, submitBtn, errorBox, sessionBox, sessionUserEl };
        return promptElements;
    }

    function openModalWithMode(targetMode, options) {
        const opts = options || {};

        if (
            targetMode === 'profile'
            && global.BochflixProfileModal
            && typeof global.BochflixProfileModal.open === 'function'
        ) {
            global.BochflixProfileModal.open(getState(), opts.triggerEl);
            return;
        }

        const modalApi = global.BochflixAuthModal;
        const ui = ensurePromptElement();
        if (!modalApi || !ui) {
            if (document.readyState === 'loading') {
                document.addEventListener('DOMContentLoaded', () => showAuthPrompt(opts), { once: true });
            }
            return;
        }

        if (targetMode === 'profile') {
            ui.profile.classList.add('is-session');
            ui.sessionBox.hidden = false;
            if (ui.sessionUserEl) {
                ui.sessionUserEl.textContent = state.username || 'Пользователь';
            }
            setProfileError('');
            if (!ui.modal.classList.contains('is-open')) {
                modalApi.open();
            }
            return;
        }

        if (global.BochflixProfileModal && typeof global.BochflixProfileModal.close === 'function') {
            global.BochflixProfileModal.close();
        }

        ui.profile.classList.remove('is-session');
        ui.sessionBox.hidden = true;
        const formMode = targetMode === 'login' ? 'login' : 'register';
        setProfileError(opts.isError ? opts.message : '');

        if (ui.modal.classList.contains('is-open')) {
            if (typeof modalApi.setMode === 'function') {
                modalApi.setMode(formMode);
            }
        } else {
            modalApi.open(formMode);
        }
    }

    function showAuthPrompt(options) {
        const opts = options || {};
        if (typeof opts.onSuccess === 'function') {
            pendingSuccessAction = opts.onSuccess;
        }
        const targetMode = opts.mode || (state.authenticated ? 'profile' : 'register');
        openModalWithMode(targetMode, opts);
    }

    function hideAuthPrompt() {
        pendingSuccessAction = null;
        setProfileError('');
        if (global.BochflixAuthModal && typeof global.BochflixAuthModal.close === 'function') {
            global.BochflixAuthModal.close();
        }
        if (global.BochflixProfileModal && typeof global.BochflixProfileModal.close === 'function') {
            global.BochflixProfileModal.close();
        }
    }

    function updateWatchButtonLabel(el, nextText) {
        if (!el) return;
        for (let i = 0; i < el.childNodes.length; i += 1) {
            const node = el.childNodes[i];
            if (node.nodeType === 3 && node.nodeValue && node.nodeValue.trim()) {
                const desired = `\n                    ${nextText}\n                `;
                if (node.nodeValue.trim() !== nextText) {
                    node.nodeValue = desired;
                }
                return;
            }
        }
        if (el.childNodes.length === 0 && el.textContent.trim() !== nextText) {
            el.textContent = nextText;
        }
    }

    function syncWatchButtonsUI() {
        if (!authResolved || isSyncingWatchUI || !document.body) return;
        isSyncingWatchUI = true;
        try {
            const isGuest = !state.authenticated;
            const ctaLabel = isGuest ? REGISTER_CTA_TEXT : WATCH_CTA_TEXT;

            document.querySelectorAll('.poster-button__action').forEach((btn) => {
                if (btn.classList.contains('is-auth-register-cta') !== isGuest) {
                    btn.classList.toggle('is-auth-register-cta', isGuest);
                }
                const textEl = btn.querySelector('.poster-button__text');
                if (textEl && textEl.textContent.trim() !== ctaLabel) {
                    textEl.textContent = ctaLabel;
                }
                const targetTitle = isGuest ? REGISTER_CTA_TEXT : 'Смотреть фильм';
                if (btn.getAttribute('title') !== targetTitle) {
                    btn.setAttribute('title', targetTitle);
                }
            });

            document.querySelectorAll('.main__card-btn--watch').forEach((btn) => {
                if (btn.classList.contains('is-auth-register-cta') !== isGuest) {
                    btn.classList.toggle('is-auth-register-cta', isGuest);
                }
                if (btn.textContent.trim() !== ctaLabel) {
                    btn.textContent = ctaLabel;
                }
                if (btn.getAttribute('title') !== ctaLabel) {
                    btn.setAttribute('title', ctaLabel);
                }
            });

            document.querySelectorAll('.main__top-btn--watch, .main__top--mobile-play').forEach((btn) => {
                if (btn.classList.contains('is-auth-register-cta') !== isGuest) {
                    btn.classList.toggle('is-auth-register-cta', isGuest);
                }
                updateWatchButtonLabel(btn, ctaLabel);
                if (btn.getAttribute('title') !== ctaLabel) {
                    btn.setAttribute('title', ctaLabel);
                }
            });

            const nextEpBtn = document.getElementById('btn-next-ep-now');
            if (nextEpBtn) {
                if (nextEpBtn.classList.contains('is-auth-register-cta') !== isGuest) {
                    nextEpBtn.classList.toggle('is-auth-register-cta', isGuest);
                }
                if (nextEpBtn.textContent.trim() !== ctaLabel) {
                    nextEpBtn.textContent = ctaLabel;
                }
            }
        } finally {
            isSyncingWatchUI = false;
        }
    }

    function syncAuthUI() {
        const isAuth = Boolean(state.authenticated && state.username);
        document.querySelectorAll('.header__right-button').forEach((headerBtn) => {
            if (!authResolved) {
                headerBtn.classList.add('is-auth-pending');
                headerBtn.classList.remove('is-auth-user', 'is-auth-hidden');
                headerBtn.hidden = false;
            } else {
                headerBtn.classList.remove('is-auth-pending', 'is-auth-user');
                headerBtn.classList.toggle('is-auth-hidden', isAuth);
                headerBtn.hidden = isAuth;
                headerBtn.textContent = isAuth ? '' : 'Войти';
            }
        });

        // На мобильных устройствах вход и регистрация доступны через кнопку профиля в нижнем меню
        document.querySelectorAll('.bf-mobile-auth-btn').forEach((el) => {
            if (typeof el.remove === 'function') {
                el.remove();
            } else {
                el.hidden = true;
            }
        });
        if (global.BochflixProfileModal && typeof global.BochflixProfileModal.syncNav === 'function') {
            global.BochflixProfileModal.syncNav(authResolved ? getState() : { authenticated: false, username: null, role: null });
        }
        if (authResolved) {
            syncWatchButtonsUI();
        }
    }

    async function handleSecondaryVideoAuthError() {
        if (!state.authenticated) return false;
        if (secondaryMediaAuthCheck) return secondaryMediaAuthCheck;
        secondaryMediaAuthCheck = (async () => {
            const mainVideo = document.getElementById('movie-video');
            const mainCtrl = mainVideo && videoRecoveryControllers ? videoRecoveryControllers.get(mainVideo) : null;
            // Основной плеер уже выполняет или завершил восстановление — второй цикл повторов не запускаем
            if (mainCtrl && (mainCtrl.inProgress || mainCtrl.stopped)) {
                return false;
            }
            const refreshed = await refreshSession();
            if (refreshed) {
                return true;
            }
            if (refreshBlockedUntilManualAuth || !state.authenticated) {
                setGuestState({ broadcast: true, reason: 'auth_required' });
                showAuthPrompt({
                    mode: 'login',
                    isError: true,
                    message: ERROR_MESSAGES.token_expired,
                });
            }
            return false;
        })().finally(() => {
            secondaryMediaAuthCheck = null;
        });
        return secondaryMediaAuthCheck;
    }

    async function requireAuth(onAuthorized, promptOptions) {
        await initAuth();
        if (state.authenticated) {
            if (typeof onAuthorized === 'function') onAuthorized();
            return true;
        }
        showAuthPrompt(Object.assign({ mode: 'register' }, promptOptions || {}, {
            onSuccess: onAuthorized,
        }));
        return false;
    }

    function isTrailerRequest(urlOrEl) {
        if (!urlOrEl) return false;
        if (typeof urlOrEl === 'string') {
            return /type=trailer|trailer=1|\/media\/trailers\//i.test(urlOrEl);
        }
        if (urlOrEl.closest && urlOrEl.closest('.main__top-btn--trailer, .main__top--mobile-trailer')) {
            return true;
        }
        const href = urlOrEl.getAttribute ? (urlOrEl.getAttribute('href') || urlOrEl.dataset.movieUrl || '') : '';
        return /type=trailer|trailer=1|\/media\/trailers\//i.test(href);
    }

    function getOrCreateVideoController(videoEl) {
        if (!videoRecoveryControllers) {
            return { viewAttempts: 0, inProgress: false, stopped: false, timerId: null, lastSrc: '' };
        }
        let ctrl = videoRecoveryControllers.get(videoEl);
        if (!ctrl) {
            ctrl = { viewAttempts: 0, inProgress: false, stopped: false, timerId: null, lastSrc: '' };
            videoRecoveryControllers.set(videoEl, ctrl);
        }
        return ctrl;
    }

    /**
     * Защищает подстановку src и запуск <video> для полного фильма (трейлеры не блокируются).
     */
    async function guardVideoSource(videoEl, srcUrl, options) {
        if (!videoEl || !srcUrl) return false;
        const opts = options || {};
        const isTrailer = Boolean(opts.isTrailer || isTrailerRequest(srcUrl));

        const startPlayback = () => {
            const ctrl = getOrCreateVideoController(videoEl);
            if (ctrl.timerId !== null) {
                clearTimeout(ctrl.timerId);
                ctrl.timerId = null;
            }
            ctrl.inProgress = false;
            ctrl.stopped = false;
            if (ctrl.lastSrc !== srcUrl) {
                ctrl.viewAttempts = 0;
                ctrl.lastSrc = srcUrl;
            }
            videoEl.src = srcUrl;
            videoEl.load();
            if (typeof opts.onAuthorized === 'function') {
                opts.onAuthorized();
            }
            if (Number.isFinite(opts.resumeSec) && opts.resumeSec > 0) {
                videoEl.addEventListener('loadedmetadata', () => {
                    if (Number.isFinite(videoEl.duration) && opts.resumeSec < videoEl.duration) {
                        videoEl.currentTime = opts.resumeSec;
                    }
                }, { once: true });
            }
            if (opts.autoPlay !== false) {
                videoEl.play().catch(() => {});
            }
        };

        if (isTrailer) {
            startPlayback();
            return true;
        }

        await initAuth();
        if (state.authenticated) {
            startPlayback();
            return true;
        }

        // Важно: src не подставляется до успешного входа; при закрытии окна плеер не запускается
        videoEl.removeAttribute('src');
        showAuthPrompt({
            mode: 'register',
            onSuccess: startPlayback,
        });
        return false;
    }

    function getVideoRetryDelayMs(attemptIdx) {
        const custom = Array.isArray(global.BOCHFLIX_VIDEO_RETRY_DELAYS_MS)
            ? global.BOCHFLIX_VIDEO_RETRY_DELAYS_MS
            : VIDEO_RECOVERY_BACKOFF_MS;
        const idx = Math.min(Math.max(0, attemptIdx), custom.length - 1);
        const base = Number(custom[idx]) || 2000;
        const jitter = Math.floor(Math.random() * Math.min(600, Math.max(20, Math.round(base * 0.25))));
        return base + jitter;
    }

    /**
     * Обработка ошибки воспроизведения видео посреди просмотра:
     * конечное число повторов с нарастающей паузой (2, 4, 8 сек + разброс), общий лимит на просмотр/сессию,
     * без сброса счётчика на playing; при отзыве или исчерпании — остановка и плашка входа.
     */
    function attachVideoRecovery(videoEl, options) {
        if (!videoEl || (videoEl.dataset && videoEl.dataset.authRecoveryAttached === 'true')) return;
        if (videoEl.dataset) {
            videoEl.dataset.authRecoveryAttached = 'true';
        }

        const opts = options || {};
        const ctrl = getOrCreateVideoController(videoEl);

        videoEl.addEventListener('error', (event) => {
            const currentSrc = videoEl.currentSrc || (videoEl.getAttribute && videoEl.getAttribute('src')) || '';
            if (!currentSrc || isTrailerRequest(currentSrc) || (typeof opts.isTrailer === 'function' && opts.isTrailer())) {
                return;
            }

            if (typeof event.stopImmediatePropagation === 'function') {
                event.stopImmediatePropagation();
            }

            if (ctrl.inProgress || ctrl.stopped) {
                return;
            }

            const savedTime = Number.isFinite(videoEl.currentTime) ? videoEl.currentTime : 0;

            const reloadAtSavedTime = () => {
                ctrl.stopped = false;
                videoEl.src = currentSrc;
                videoEl.load();
                videoEl.addEventListener('loadedmetadata', () => {
                    if (savedTime > 0 && Number.isFinite(videoEl.duration) && savedTime < videoEl.duration) {
                        videoEl.currentTime = savedTime;
                    }
                    videoEl.play().catch(() => {});
                }, { once: true });
            };

            const failOut = (msg) => {
                ctrl.inProgress = false;
                stopProtectedVideo(videoEl);
                setGuestState({ broadcast: true, reason: 'auth_required' });
                showAuthPrompt({
                    mode: 'login',
                    isError: true,
                    message: msg || ERROR_MESSAGES.token_expired,
                    onSuccess: () => {
                        ctrl.viewAttempts = 0;
                        ctrl.stopped = false;
                        reloadAtSavedTime();
                    },
                });
            };

            const scheduleNextAttempt = () => {
                if (
                    !state.authenticated
                    || refreshBlockedUntilManualAuth
                    || ctrl.viewAttempts >= MAX_VIDEO_RECOVERY_PER_VIEW
                    || sessionRecoveryAttempts >= MAX_VIDEO_RECOVERY_PER_SESSION
                ) {
                    failOut(ERROR_MESSAGES.token_expired);
                    return;
                }

                const attemptIdx = ctrl.viewAttempts;
                ctrl.viewAttempts += 1;
                sessionRecoveryAttempts += 1;
                ctrl.inProgress = true;
                const delayMs = getVideoRetryDelayMs(attemptIdx);

                ctrl.timerId = setTimeout(async () => {
                    ctrl.timerId = null;
                    if (ctrl.stopped || !state.authenticated) {
                        ctrl.inProgress = false;
                        return;
                    }
                    const refreshed = await refreshSession();
                    if (ctrl.stopped) {
                        ctrl.inProgress = false;
                        return;
                    }
                    if (refreshed) {
                        ctrl.inProgress = false;
                        reloadAtSavedTime();
                        return;
                    }
                    ctrl.inProgress = false;
                    if (
                        refreshBlockedUntilManualAuth
                        || !state.authenticated
                        || ctrl.viewAttempts >= MAX_VIDEO_RECOVERY_PER_VIEW
                        || sessionRecoveryAttempts >= MAX_VIDEO_RECOVERY_PER_SESSION
                    ) {
                        failOut(ERROR_MESSAGES.token_expired);
                        return;
                    }
                    scheduleNextAttempt();
                }, delayMs);
            };

            scheduleNextAttempt();
        }, true);
    }

    function findProfileTrigger(target) {
        if (!target || typeof target.closest !== 'function') return null;
        const direct = target.closest('.header__right-profile, .aside__profile--mobile, [data-auth-trigger]');
        if (direct) return direct;

        const asideItem = target.closest('.aside-item');
        if (asideItem) {
            const textEl = asideItem.querySelector('.aside__item-text');
            if (textEl && textEl.textContent.trim().toLowerCase() === 'мой профиль') {
                return asideItem;
            }
        }
        return null;
    }

    function handleCrossTabSyncMessage(msg) {
        if (!msg || typeof msg !== 'object' || msg.tabId === TAB_ID) return;
        if (msg.type === 'logged_out') {
            refreshBlockedUntilManualAuth = true;
            const videoEl = document.getElementById('movie-video');
            const activeSrc = videoEl ? (videoEl.currentSrc || (videoEl.getAttribute && videoEl.getAttribute('src')) || '') : '';
            const hadProtectedVideo = Boolean(activeSrc && !isTrailerRequest(activeSrc));
            setGuestState({ broadcast: false });
            if (hadProtectedVideo) {
                showAuthPrompt({
                    mode: 'login',
                    isError: true,
                    message: ERROR_MESSAGES.token_revoked,
                });
            }
        } else if (msg.type === 'session_active') {
            resetRefreshBackoff();
            state.authenticated = true;
            const expMs = Number(msg.expiresAtMs);
            if (Number.isFinite(expMs) && expMs > Date.now()) {
                scheduleProactiveRefresh((expMs - Date.now()) / 1000);
            }
            syncAuthUI();
            dispatchAuthStateEvent();
        }
    }

    function setupCrossTabSync() {
        if (!syncChannel && typeof BroadcastChannel !== 'undefined') {
            try {
                syncChannel = new BroadcastChannel(AUTH_SYNC_CHANNEL);
                syncChannel.addEventListener('message', (event) => {
                    handleCrossTabSyncMessage(event.data);
                });
            } catch (_) {
                syncChannel = null;
            }
        }
        if (typeof global.addEventListener === 'function') {
            global.addEventListener('storage', (event) => {
                if (event && event.key === AUTH_SYNC_STORAGE_KEY && event.newValue) {
                    try {
                        handleCrossTabSyncMessage(JSON.parse(event.newValue));
                    } catch (_) {}
                }
            });
        }
    }

    let watchButtonsSyncScheduled = false;

    function scheduleWatchButtonsSync() {
        if (!authResolved || watchButtonsSyncScheduled) return;
        watchButtonsSyncScheduled = true;
        const flush = () => {
            watchButtonsSyncScheduled = false;
            if (authResolved) {
                syncWatchButtonsUI();
            }
        };
        if (typeof global.requestAnimationFrame === 'function') {
            global.requestAnimationFrame(flush);
        } else {
            setTimeout(flush, 16);
        }
    }

    function bindPageIntegration() {
        setupCrossTabSync();
        injectPromptStyles();
        syncAuthUI();

        if (document.body && typeof MutationObserver === 'function') {
            const watchButtonsObserver = new MutationObserver((mutations) => {
                if (!authResolved) return;
                for (let i = 0; i < mutations.length; i += 1) {
                    const added = mutations[i].addedNodes;
                    if (!added || added.length === 0) continue;
                    for (let j = 0; j < added.length; j += 1) {
                        if (added[j] && added[j].nodeType === 1) {
                            scheduleWatchButtonsSync();
                            return;
                        }
                    }
                }
            });
            watchButtonsObserver.observe(document.body, { childList: true, subtree: true });
        }

        // Интеграция с .profile (Project_28 / auth-modal.js) в capture-фазе до обработчика на .profile
        document.addEventListener('auth:submit', async (event) => {
            const detail = event.detail || {};
            const mode = detail.mode === 'login' ? 'login' : 'register';
            const username = String(detail.login || '').trim();
            const password = String(detail.password || '');

            event.preventDefault();
            if (isModalSubmitting) return;

            const ui = ensurePromptElement();
            const profile = (event.target && event.target.closest ? event.target.closest('.profile') : null)
                || (ui && ui.profile)
                || null;
            const submitBtn = profile ? profile.querySelector('#submitBtn') : null;

            setProfileError('');

            if (mode === 'register') {
                if (username.length < 3 || username.length > 32) {
                    shakeProfileInputs(profile, ['#loginInput']);
                    setProfileError('Логин должен содержать от 3 до 32 символов.');
                    return;
                }
                if (password.length < 8 || password.length > 128) {
                    shakeProfileInputs(profile, ['#passwordInput']);
                    setProfileError('Пароль должен содержать от 8 до 128 символов.');
                    return;
                }
            }

            isModalSubmitting = true;
            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.classList.add('is-loading');
                submitBtn.setAttribute('aria-busy', 'true');
            }

            let result;
            try {
                result = mode === 'login'
                    ? await login(username, password)
                    : await register(username, password);
            } finally {
                isModalSubmitting = false;
                if (submitBtn) {
                    submitBtn.disabled = false;
                    submitBtn.classList.remove('is-loading');
                    submitBtn.removeAttribute('aria-busy');
                }
            }

            if (!result || !result.ok) {
                const code = result && result.code ? result.code : '';
                if (code === 'username_taken') {
                    shakeProfileInputs(profile, ['#loginInput']);
                } else {
                    shakeProfileInputs(profile, ['#loginInput', '#passwordInput']);
                }
                setProfileError((result && result.message) || 'Не удалось выполнить вход. Попробуйте снова.');
                return;
            }

            setProfileError('');
            const callback = pendingSuccessAction;
            pendingSuccessAction = null;

            closingForAuthSuccess = true;
            if (global.BochflixAuthModal && typeof global.BochflixAuthModal.close === 'function') {
                global.BochflixAuthModal.close();
            }
            Promise.resolve().then(() => {
                closingForAuthSuccess = false;
            });

            setTimeout(() => {
                const modal = document.getElementById('authModal');
                if (
                    modal
                    && !modal.classList.contains('is-open')
                    && global.BochflixAuthModal
                    && typeof global.BochflixAuthModal.reset === 'function'
                ) {
                    global.BochflixAuthModal.reset();
                }
            }, 320);

            if (typeof callback === 'function') {
                callback();
            }
        }, true);

        // Перехват кнопки «Смотреть» / «Зарегистрироваться» на карточках, баннерах и странице фильма
        document.addEventListener('click', (event) => {
            const watchEl = event.target && event.target.closest
                ? event.target.closest(
                    '.poster-button__action, .main__card-btn--watch, .main__top-btn--watch, .main__top--mobile-play, .main__episode-card, #btn-next-ep-now, [data-action="watch"]'
                )
                : null;
            if (!watchEl || isTrailerRequest(watchEl)) return;
            if (state.authenticated) return;

            event.preventDefault();
            event.stopPropagation();
            if (typeof event.stopImmediatePropagation === 'function') {
                event.stopImmediatePropagation();
            }

            const posterCard = watchEl.closest('[data-movie-url], .bochflix-card-item, .main__item-poster');
            const targetUrl = watchEl.dataset.movieUrl
                || watchEl.getAttribute('href')
                || (posterCard && (posterCard.dataset.movieUrl || posterCard.getAttribute('href')))
                || '';

            requireAuth(() => {
                if (targetUrl) {
                    global.location.href = targetUrl;
                } else {
                    watchEl.click();
                }
            }, { mode: 'register' });
        }, true);

        // Кнопки входа, профиля и выхода
        document.addEventListener('click', (event) => {
            const logoutEl = event.target && event.target.closest ? event.target.closest('[data-auth-logout]') : null;
            if (logoutEl) {
                event.preventDefault();
                logout();
                return;
            }

            const headerBtn = event.target && event.target.closest ? event.target.closest('.header__right-button') : null;
            if (headerBtn) {
                event.preventDefault();
                event.stopPropagation();
                if (typeof event.stopImmediatePropagation === 'function') {
                    event.stopImmediatePropagation();
                }
                if (state.authenticated) {
                    logout();
                } else {
                    showAuthPrompt({ mode: 'login' });
                }
                return;
            }

            const profileTrigger = findProfileTrigger(event.target);
            if (profileTrigger) {
                event.preventDefault();
                event.stopPropagation();
                if (typeof event.stopImmediatePropagation === 'function') {
                    event.stopImmediatePropagation();
                }
                const triggerAttr = profileTrigger.getAttribute && profileTrigger.getAttribute('data-auth-trigger');
                const guestMode = triggerAttr === 'login' ? 'login' : 'register';
                showAuthPrompt({
                    mode: state.authenticated ? 'profile' : guestMode,
                    triggerEl: profileTrigger,
                });
            }
        }, true);

        // Обновление access cookie и проверка отзыва сессии (logout-all) при возврате на вкладку
        document.addEventListener('visibilitychange', () => {
            if (
                document.visibilityState === 'visible'
                && state.authenticated
                && !refreshBlockedUntilManualAuth
                && Date.now() >= refreshCooldownUntilMs
            ) {
                if (state.expiresAtMs > 0 && state.expiresAtMs - Date.now() < REFRESH_LEAD_SECONDS * 1000) {
                    lastSessionCheckMs = Date.now();
                    refreshSession().catch(() => {});
                } else if (Date.now() - lastSessionCheckMs >= 15000) {
                    lastSessionCheckMs = Date.now();
                    apiFetch('/auth/me', {
                        method: 'GET',
                        headers: { Accept: 'application/json' },
                    }).catch(() => {});
                }
            }
        });

        const videoEl = document.getElementById('movie-video');
        if (videoEl) {
            attachVideoRecovery(videoEl);
        }
    }

    function boot() {
        bindPageIntegration();
        initAuth();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }

    global.BochflixAuth = {
        init: initAuth,
        apiFetch,
        refreshSession,
        login,
        register,
        logout,
        logoutAll,
        isAuthenticated: () => Boolean(state.authenticated),
        getState,
        showAuthPrompt,
        hideAuthPrompt,
        requireAuth,
        guardVideoSource,
        attachVideoRecovery,
        handleSecondaryVideoAuthError,
    };
})(window);

/**
 * ==============================================================================
 * BOCHFLIX — VIDEO PROGRESS TRACKER (progress-tracker.js)
 * ==============================================================================
 * Серверное отслеживание позиции просмотра (<video>):
 * - Отслеживает currentTime постоянно, отправляет целое значение раз в PROGRESS_SYNC_INTERVAL_MS (20с).
 * - Не отправляет для гостей, для трейлеров и при неизменившейся позиции.
 * - Немедленная отправка на pause / seeked / ended (не чаще 1 раза в 5с, лишние схлопываются).
 * - При закрытии/скрытии вкладки (pagehide / visibilitychange=hidden) отправка вне очереди
 *   через fetch(keepalive: true, credentials: 'include') или sendBeacon(Blob application/json).
 * - Не больше 1 параллельного POST /api/user/progress.
 * - Повторы: сеть/5xx до 3 попыток (5с, 10с, 20с), затем сброс до следующего тика;
 *   400/404 без повторов; 429 с нарастающей паузой; 401 обрабатывает BochflixAuth.apiFetch.
 * - Останавливается при смене фильма и при отзыве сессии (BroadcastChannel / auth-change).
 */
(function (global) {
    'use strict';

    const PROGRESS_SYNC_INTERVAL_MS = 20000;
    const IMMEDIATE_THROTTLE_MS = 5000;
    const RETRY_DELAYS_MS = [5000, 10000, 20000];
    const RESUME_MIN_SECONDS = 10;
    const PROGRESS_ENDPOINT = '/api/user/progress';

    function getSyncIntervalMs() {
        const custom = Number(global.BOCHFLIX_PROGRESS_SYNC_INTERVAL_MS);
        return Number.isFinite(custom) && custom >= 100 ? custom : PROGRESS_SYNC_INTERVAL_MS;
    }

    function getImmediateThrottleMs() {
        const custom = Number(global.BOCHFLIX_PROGRESS_IMMEDIATE_THROTTLE_MS);
        return Number.isFinite(custom) && custom >= 0 ? custom : IMMEDIATE_THROTTLE_MS;
    }

    function getRetryDelaysMs() {
        return Array.isArray(global.BOCHFLIX_PROGRESS_RETRY_DELAYS_MS) && global.BOCHFLIX_PROGRESS_RETRY_DELAYS_MS.length > 0
            ? global.BOCHFLIX_PROGRESS_RETRY_DELAYS_MS
            : RETRY_DELAYS_MS;
    }

    function formatTime(seconds) {
        if (!Number.isFinite(seconds) || seconds < 0) return '00:00';
        const total = Math.floor(seconds);
        const h = Math.floor(total / 3600);
        const m = Math.floor((total % 3600) / 60);
        const s = total % 60;
        const mm = String(m).padStart(2, '0');
        const ss = String(s).padStart(2, '0');
        return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
    }

    function supportsFetchKeepalive() {
        try {
            if (typeof Request === 'function') {
                const originUrl = (global.location && global.location.href) || 'http://localhost/';
                return 'keepalive' in new Request(originUrl);
            }
        } catch (_) {}
        return false;
    }

    function sameOriginProgressUrl() {
        if (global.location && global.location.origin && /^https?:/i.test(global.location.origin)) {
            return `${global.location.origin}${PROGRESS_ENDPOINT}`;
        }
        return PROGRESS_ENDPOINT;
    }

    const tracker = {
        videoEl: null,
        movieId: null,
        season: null,
        episode: null,
        isTrailer: false,
        stopped: true,
        hasPlaybackProgressed: false,
        inFlight: false,
        pendingFollowUp: false,
        lastAckedPosition: null,
        lastSentOrQueuedPosition: null,
        lastFlushSentPosition: null,
        lastImmediateSentAt: 0,
        intervalId: null,
        immediateTimerId: null,
        retryTimerId: null,
        retryAttempt: 0,
        pendingRetryPosition: null,
        boundVideoHandlers: null,
        boundDocHandlers: false,
        resumeBannerEl: null,
        resumeBannerTimer: null,
        sessionId: 0,
    };

    function isAuthenticated() {
        return Boolean(global.BochflixAuth && typeof global.BochflixAuth.isAuthenticated === 'function' && global.BochflixAuth.isAuthenticated());
    }

    function getCurrentIntPosition() {
        if (!tracker.videoEl) return null;
        const t = Number(tracker.videoEl.currentTime);
        if (!Number.isFinite(t) || t < 0) return null;
        return Math.floor(t);
    }

    function clearTimers() {
        if (tracker.intervalId !== null) {
            clearInterval(tracker.intervalId);
            tracker.intervalId = null;
        }
        if (tracker.immediateTimerId !== null) {
            clearTimeout(tracker.immediateTimerId);
            tracker.immediateTimerId = null;
        }
        if (tracker.retryTimerId !== null) {
            clearTimeout(tracker.retryTimerId);
            tracker.retryTimerId = null;
        }
        tracker.retryAttempt = 0;
        tracker.pendingRetryPosition = null;
    }

    function hideResumePrompt() {
        if (tracker.resumeBannerTimer !== null) {
            clearTimeout(tracker.resumeBannerTimer);
            tracker.resumeBannerTimer = null;
        }
        if (tracker.resumeBannerEl) {
            tracker.resumeBannerEl.classList.remove('is-visible');
            tracker.resumeBannerEl.setAttribute('aria-hidden', 'true');
        }
    }

    function showResumePrompt(positionSec) {
        const videoEl = tracker.videoEl;
        if (!videoEl || !Number.isFinite(positionSec) || positionSec < RESUME_MIN_SECONDS) return;

        let banner = document.getElementById('player-resume-prompt');
        if (!banner) {
            const stage = document.getElementById('player-stage') || document.body;
            if (!stage || typeof document.createElement !== 'function') return;
            banner = document.createElement('div');
            banner.id = 'player-resume-prompt';
            banner.className = 'player-resume-prompt glass-surface';
            banner.setAttribute('role', 'region');
            banner.setAttribute('aria-label', 'Продолжить просмотр');
            banner.innerHTML = `
                <button type="button" class="player-resume-prompt__btn" id="btn-resume-continue">
                    <span id="resume-prompt-text">Продолжить</span>
                </button>
                <button type="button" class="player-resume-prompt__close" id="btn-resume-dismiss" aria-label="Скрыть">&times;</button>
            `.trim();
            stage.appendChild(banner);
        }

        tracker.resumeBannerEl = banner;
        const btnContinue = banner.querySelector('#btn-resume-continue');
        const textEl = banner.querySelector('#resume-prompt-text');
        const btnClose = banner.querySelector('#btn-resume-dismiss');

        if (textEl) {
            textEl.textContent = `Продолжить с ${formatTime(positionSec)}`;
        }
        if (btnContinue) {
            btnContinue.onclick = (e) => {
                if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
                hideResumePrompt();
                seekVideoSafely(videoEl, positionSec, true);
            };
        }
        if (btnClose) {
            btnClose.onclick = (e) => {
                if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
                hideResumePrompt();
            };
        }

        banner.setAttribute('aria-hidden', 'false');
        banner.classList.add('is-visible');
        if (tracker.resumeBannerTimer !== null) {
            clearTimeout(tracker.resumeBannerTimer);
        }
        tracker.resumeBannerTimer = setTimeout(() => {
            hideResumePrompt();
        }, 15000);
    }

    function seekVideoSafely(videoEl, targetSec, shouldPlay) {
        if (!videoEl || !Number.isFinite(targetSec) || targetSec <= 0) return;
        const applySeek = () => {
            if (tracker.stopped || tracker.videoEl !== videoEl) return;
            const dur = Number(videoEl.duration);
            const safeSec = Number.isFinite(dur) && dur > 0 ? Math.min(targetSec, Math.max(0, dur - 1)) : targetSec;
            try {
                videoEl.currentTime = safeSec;
                tracker.hasPlaybackProgressed = true;
            } catch (_) {}
            if (shouldPlay && typeof videoEl.play === 'function') {
                Promise.resolve(videoEl.play()).catch(() => {});
            }
        };

        if (Number(videoEl.readyState) >= 1 && Number.isFinite(videoEl.duration) && videoEl.duration > 0) {
            applySeek();
        } else if (typeof videoEl.addEventListener === 'function') {
            videoEl.addEventListener('loadedmetadata', applySeek, { once: true });
        }
    }

    function detachVideoListeners() {
        if (tracker.videoEl && tracker.boundVideoHandlers && typeof tracker.videoEl.removeEventListener === 'function') {
            const entries = Object.entries(tracker.boundVideoHandlers);
            for (let i = 0; i < entries.length; i += 1) {
                tracker.videoEl.removeEventListener(entries[i][0], entries[i][1]);
            }
        }
        tracker.boundVideoHandlers = null;
    }

    function stop() {
        tracker.stopped = true;
        tracker.sessionId += 1;
        clearTimers();
        hideResumePrompt();
        detachVideoListeners();
        tracker.videoEl = null;
        tracker.movieId = null;
        tracker.season = null;
        tracker.episode = null;
        tracker.isTrailer = false;
        tracker.hasPlaybackProgressed = false;
        tracker.inFlight = false;
        tracker.pendingFollowUp = false;
        tracker.lastAckedPosition = null;
        tracker.lastSentOrQueuedPosition = null;
        tracker.lastFlushSentPosition = null;
    }

    function cancelRetries() {
        if (tracker.retryTimerId !== null) {
            clearTimeout(tracker.retryTimerId);
            tracker.retryTimerId = null;
        }
        tracker.retryAttempt = 0;
        tracker.pendingRetryPosition = null;
    }

    function scheduleRetry(responseOrNull) {
        const delays = getRetryDelaysMs();
        if (tracker.stopped || tracker.isTrailer || !isAuthenticated() || !tracker.movieId) {
            cancelRetries();
            return;
        }
        if (tracker.retryAttempt >= delays.length) {
            // После исчерпания 3 попыток сбрасываем и ждём следующий тик
            cancelRetries();
            return;
        }

        const attemptIdx = tracker.retryAttempt;
        tracker.retryAttempt += 1;

        let delayMs = Number(delays[attemptIdx]) || 5000;
        if (responseOrNull && responseOrNull.headers && typeof responseOrNull.headers.get === 'function') {
            const ra = Number(responseOrNull.headers.get('Retry-After'));
            if (Number.isFinite(ra) && ra > 0) {
                delayMs = Math.max(delayMs, Math.min(60000, ra * 1000));
            }
        }

        if (tracker.retryTimerId !== null) {
            clearTimeout(tracker.retryTimerId);
        }
        const capturedSession = tracker.sessionId;
        tracker.retryTimerId = setTimeout(() => {
            tracker.retryTimerId = null;
            if (tracker.stopped || tracker.sessionId !== capturedSession || !isAuthenticated()) {
                cancelRetries();
                return;
            }
            const latestPos = getCurrentIntPosition();
            const targetPos = latestPos !== null ? latestPos : tracker.pendingRetryPosition;
            if (targetPos === null || targetPos === tracker.lastAckedPosition) {
                cancelRetries();
                return;
            }
            sendProgress(targetPos, { isRetry: true });
        }, delayMs);
    }

    function buildProgressPayload(movieId, pos, season, episode) {
        const payload = { movie_id: movieId, position: pos };
        if (Number.isInteger(season) && season >= 1 && Number.isInteger(episode) && episode >= 1) {
            payload.season = season;
            payload.episode = episode;
        }
        return payload;
    }

    async function sendProgress(pos, options) {
        const opts = options || {};
        if (tracker.stopped || tracker.isTrailer || !tracker.movieId || !isAuthenticated()) {
            return false;
        }
        if (!Number.isInteger(pos) || pos < 0) return false;
        if (!tracker.hasPlaybackProgressed && pos === 0) return false;
        if (pos === tracker.lastAckedPosition) return false;
        if (tracker.inFlight) {
            // Параллельно не больше 1 запроса — запоминаем, что нужно догнать последнюю позицию
            tracker.pendingRetryPosition = pos;
            tracker.pendingFollowUp = true;
            return false;
        }

        if (!opts.isRetry && tracker.retryTimerId !== null) {
            clearTimeout(tracker.retryTimerId);
            tracker.retryTimerId = null;
        }

        const capturedSession = tracker.sessionId;
        const movieId = tracker.movieId;
        const season = tracker.season;
        const episode = tracker.episode;
        tracker.inFlight = true;
        tracker.pendingFollowUp = false;
        tracker.lastSentOrQueuedPosition = pos;

        try {
            const fetcher = global.BochflixAuth && typeof global.BochflixAuth.apiFetch === 'function'
                ? global.BochflixAuth.apiFetch
                : global.fetch;

            const res = await fetcher(PROGRESS_ENDPOINT, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    Accept: 'application/json',
                },
                body: JSON.stringify(buildProgressPayload(movieId, pos, season, episode)),
            });

            if (tracker.stopped || tracker.sessionId !== capturedSession) {
                return false;
            }

            if (res && res.ok) {
                tracker.lastAckedPosition = pos;
                tracker.lastFlushSentPosition = pos;
                cancelRetries();
                return true;
            }

            const statusCode = res ? Number(res.status) : 0;
            if (statusCode === 400 || statusCode === 404) {
                // На 400/404 повтор запрещён
                cancelRetries();
                tracker.pendingFollowUp = false;
                if (statusCode === 404) {
                    stop();
                }
                return false;
            }

            if (statusCode === 401 || statusCode === 403) {
                // 401 уже обработал apiFetch (1 попытка refresh); если гость — останавливаемся
                cancelRetries();
                tracker.pendingFollowUp = false;
                if (!isAuthenticated()) {
                    stop();
                }
                return false;
            }

            if (statusCode === 429 || statusCode >= 500 || statusCode === 0) {
                tracker.pendingRetryPosition = pos;
                tracker.pendingFollowUp = false;
                scheduleRetry(res);
                return false;
            }

            cancelRetries();
            tracker.pendingFollowUp = false;
            return false;
        } catch (_) {
            if (tracker.stopped || tracker.sessionId !== capturedSession) {
                return false;
            }
            tracker.pendingRetryPosition = pos;
            tracker.pendingFollowUp = false;
            scheduleRetry(null);
            return false;
        } finally {
            tracker.inFlight = false;
            if (tracker.pendingFollowUp && !tracker.stopped && tracker.sessionId === capturedSession) {
                tracker.pendingFollowUp = false;
                requestImmediateSend();
            }
        }
    }

    function sendTick() {
        if (tracker.stopped || tracker.isTrailer || !isAuthenticated()) return;
        const pos = getCurrentIntPosition();
        if (pos === null) return;
        if (pos === tracker.lastAckedPosition) return;
        if (!tracker.hasPlaybackProgressed && pos === 0) return;
        sendProgress(pos, { isRetry: false });
    }

    function requestImmediateSend() {
        if (tracker.stopped || tracker.isTrailer || !isAuthenticated() || !tracker.movieId) return;
        const pos = getCurrentIntPosition();
        if (pos === null || pos === tracker.lastAckedPosition) return;
        if (!tracker.hasPlaybackProgressed && pos === 0) return;

        const now = Date.now();
        const throttleMs = getImmediateThrottleMs();
        const elapsed = now - tracker.lastImmediateSentAt;

        if (elapsed >= throttleMs && !tracker.inFlight) {
            if (tracker.immediateTimerId !== null) {
                clearTimeout(tracker.immediateTimerId);
                tracker.immediateTimerId = null;
            }
            tracker.lastImmediateSentAt = now;
            sendProgress(pos, { isRetry: false });
            return;
        }

        if (tracker.inFlight) {
            tracker.pendingFollowUp = true;
            return;
        }

        // Схлопываем лишние события в одно отложенное сохранение последнего значения
        if (tracker.immediateTimerId !== null) {
            return;
        }
        const waitMs = Math.max(50, throttleMs - elapsed);
        const capturedSession = tracker.sessionId;
        tracker.immediateTimerId = setTimeout(() => {
            tracker.immediateTimerId = null;
            if (tracker.stopped || tracker.sessionId !== capturedSession || !isAuthenticated()) return;
            const latestPos = getCurrentIntPosition();
            if (latestPos === null || latestPos === tracker.lastAckedPosition) return;
            if (tracker.inFlight) {
                tracker.pendingFollowUp = true;
                return;
            }
            tracker.lastImmediateSentAt = Date.now();
            sendProgress(latestPos, { isRetry: false });
        }, waitMs);
    }

    function flushOnExit() {
        if (tracker.stopped || tracker.isTrailer || !tracker.movieId || !isAuthenticated()) return;
        if (!tracker.hasPlaybackProgressed) return;
        const pos = getCurrentIntPosition();
        if (pos === null) return;
        if (pos === tracker.lastAckedPosition || pos === tracker.lastFlushSentPosition) return;

        tracker.lastFlushSentPosition = pos;
        const url = sameOriginProgressUrl();
        const body = JSON.stringify(buildProgressPayload(tracker.movieId, pos, tracker.season, tracker.episode));

        if (supportsFetchKeepalive() && typeof global.fetch === 'function') {
            try {
                Promise.resolve(
                    global.fetch(url, {
                        method: 'POST',
                        credentials: 'include',
                        keepalive: true,
                        headers: {
                            'Content-Type': 'application/json',
                            Accept: 'application/json',
                        },
                        body,
                    })
                ).catch(() => {});
                return;
            } catch (_) {}
        }

        if (global.navigator && typeof global.navigator.sendBeacon === 'function' && typeof Blob === 'function') {
            try {
                const blob = new Blob([body], { type: 'application/json' });
                global.navigator.sendBeacon(url, blob);
            } catch (_) {}
        }
    }

    function bindGlobalLifecycleHandlers() {
        if (tracker.boundDocHandlers) return;
        tracker.boundDocHandlers = true;

        if (typeof global.addEventListener === 'function') {
            global.addEventListener('pagehide', flushOnExit);
        }
        if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
            document.addEventListener('visibilitychange', () => {
                if (document.visibilityState === 'hidden') {
                    flushOnExit();
                }
            });
            document.addEventListener('bochflix:video-auth-stopped', () => {
                stop();
            });
            document.addEventListener('bochflix:auth-change', (event) => {
                const detail = event && event.detail ? event.detail : null;
                if (!detail || !detail.authenticated) {
                    stop();
                }
            });
        }
    }

    async function fetchAndOfferResume(movieId, options) {
        const opts = options || {};
        const capturedSession = tracker.sessionId;
        if (!movieId || tracker.isTrailer || !isAuthenticated()) return;

        try {
            const fetcher = global.BochflixAuth && typeof global.BochflixAuth.apiFetch === 'function'
                ? global.BochflixAuth.apiFetch
                : global.fetch;

            const season = Number.isInteger(tracker.season) && tracker.season >= 1 ? tracker.season : null;
            const episode = Number.isInteger(tracker.episode) && tracker.episode >= 1 ? tracker.episode : null;
            const querySuffix = (season !== null && episode !== null)
                ? `?season=${encodeURIComponent(season)}&episode=${encodeURIComponent(episode)}`
                : '';

            const res = await fetcher(`${PROGRESS_ENDPOINT}/${encodeURIComponent(movieId)}${querySuffix}`, {
                method: 'GET',
                headers: { Accept: 'application/json' },
            });
            if (!res || !res.ok || tracker.stopped || tracker.sessionId !== capturedSession) return;
            const data = await res.json().catch(() => null);
            if (!data || tracker.stopped || tracker.sessionId !== capturedSession) return;

            const pos = Number(data.position);
            const finished = Boolean(data.finished);

            if (!finished && Number.isFinite(pos) && pos >= RESUME_MIN_SECONDS && !opts.hasExplicitTimeParam) {
                if (opts.autoResumeOnAuthReturn) {
                    seekVideoSafely(tracker.videoEl, pos, true);
                } else {
                    showResumePrompt(pos);
                }
            }
        } catch (_) {}
    }

    function attach(videoEl, options) {
        const opts = options || {};
        stop();
        bindGlobalLifecycleHandlers();

        const movieId = Number(opts.movieId);
        const isTrailer = Boolean(opts.isTrailer);
        if (!videoEl || !Number.isInteger(movieId) || movieId < 1 || isTrailer) {
            return;
        }
        if (!isAuthenticated()) {
            return;
        }

        const rawSeason = Number(opts.season);
        const rawEpisode = Number(opts.episode);
        const hasValidEp = Number.isInteger(rawSeason) && rawSeason >= 1 && Number.isInteger(rawEpisode) && rawEpisode >= 1;

        tracker.videoEl = videoEl;
        tracker.movieId = movieId;
        tracker.season = hasValidEp ? rawSeason : null;
        tracker.episode = hasValidEp ? rawEpisode : null;
        tracker.isTrailer = false;
        tracker.stopped = false;
        tracker.hasPlaybackProgressed = Boolean(opts.hasExplicitTimeParam || opts.autoResumeOnAuthReturn);
        tracker.lastImmediateSentAt = 0;

        const onPlaying = () => {
            if (!tracker.stopped) tracker.hasPlaybackProgressed = true;
        };
        const onTimeUpdate = () => {
            if (tracker.stopped) return;
            const pos = getCurrentIntPosition();
            if (pos !== null && pos >= 1) {
                tracker.hasPlaybackProgressed = true;
            }
            if (tracker.resumeBannerEl && tracker.resumeBannerEl.classList.contains('is-visible')) {
                if (pos !== null && pos > 30) {
                    hideResumePrompt();
                }
            }
        };
        const onPause = () => {
            if (tracker.stopped) return;
            requestImmediateSend();
        };
        const onSeeked = () => {
            if (tracker.stopped) return;
            tracker.hasPlaybackProgressed = true;
            hideResumePrompt();
            requestImmediateSend();
        };
        const onEnded = () => {
            if (tracker.stopped) return;
            tracker.hasPlaybackProgressed = true;
            requestImmediateSend();
        };

        tracker.boundVideoHandlers = {
            playing: onPlaying,
            timeupdate: onTimeUpdate,
            pause: onPause,
            seeked: onSeeked,
            ended: onEnded,
        };

        if (typeof videoEl.addEventListener === 'function') {
            Object.entries(tracker.boundVideoHandlers).forEach(([ev, fn]) => {
                videoEl.addEventListener(ev, fn);
            });
        }

        tracker.intervalId = setInterval(sendTick, getSyncIntervalMs());

        if (!opts.skipInitialFetch) {
            fetchAndOfferResume(movieId, opts);
        }
    }

    function notify(forceImmediate) {
        if (tracker.stopped || tracker.isTrailer || !isAuthenticated()) return;
        if (forceImmediate) {
            requestImmediateSend();
        }
    }

    global.BochflixProgressTracker = {
        PROGRESS_SYNC_INTERVAL_MS,
        IMMEDIATE_THROTTLE_MS,
        RETRY_DELAYS_MS,
        attach,
        stop,
        notify,
        flushOnExit,
        formatTime,
        _internal: {
            getState: () => ({
                stopped: tracker.stopped,
                movieId: tracker.movieId,
                season: tracker.season,
                episode: tracker.episode,
                inFlight: tracker.inFlight,
                retryAttempt: tracker.retryAttempt,
                lastAckedPosition: tracker.lastAckedPosition,
                lastFlushSentPosition: tracker.lastFlushSentPosition,
                hasPlaybackProgressed: tracker.hasPlaybackProgressed,
            }),
            sendTick,
            requestImmediateSend,
        },
    };
})(window);

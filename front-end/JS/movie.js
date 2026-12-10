/**
 * ==============================================================================
 * BOCHFLIX — VIDEO PLAYER SCRIPT (movie.js)
 * ==============================================================================
 * Изолированный модуль страницы видеопроигрывателя (movie.html):
 * 1. Загрузка метаданных фильма, сериала (с сериями) или трейлера из API.
 * 2. Адаптивный видеопоток, логотип из БД, баннер 16:9 для карточки «О фильме».
 * 3. Эффект воспроизведения в стиле Samsung One UI (многослойные волны на таймлайне).
 * 4. Умное освещение (Ambient Mode) — выключено по умолчанию, строго скрыто через display:none.
 * 5. Быстрое ускорение 2x: удержание Пробела (Desktop), Long Press + свайп вниз/вверх (Mobile).
 * 6. Плавающий PiP с возвратом на предыдущую страницу (без отдельной страницы) и Native PiP API.
 */

(function () {
    'use strict';

    // ==========================================================================
    // 1. КОНФИГУРАЦИЯ И УТИЛИТЫ
    // ==========================================================================

    const STORAGE_KEYS = {
        VOLUME: 'bochflix_player_volume',
        MUTED: 'bochflix_player_muted',
        AMBIENT: 'bochflix_ambient_mode_v2',
    };

    const DEFAULT_BANNER = '../IMAGES/error_items/error_items-img/bochflix-test-img.webp';
    const SPEED_MIN = 0.25;
    const SPEED_MAX = 2.0;
    const SPEED_STEP = 0.25;
    const SEEK_STEP = 10;
    const HUD_HIDE_DELAY = 3000;
    const SPACE_HOLD_MS = 220;
    const TOUCH_HOLD_MS = 260;

    function getApiBaseUrl() {
        if (window.BOCHFLIX_API_URL) {
            return window.BOCHFLIX_API_URL.replace(/\/+$/, '');
        }
        if (window.location.protocol.startsWith('http')) {
            if (['8080', '80', '443', ''].includes(window.location.port)) {
                return '';
            }
            const hostname = window.location.hostname || '127.0.0.1';
            return `http://${hostname}:8000`;
        }
        return 'http://127.0.0.1:8000';
    }

    function resolveUrl(url) {
        if (!url) return '';
        const s = String(url).trim();
        if (!s || s === 'null' || s === 'undefined') return '';
        if (/^(https?:)?\/\//i.test(s) || s.startsWith('data:') || s.startsWith('..') || s.startsWith('blob:')) {
            return s;
        }
        const cleanPath = s.startsWith('/') ? s : `/${s}`;
        const base = getApiBaseUrl();
        return base ? `${base}${cleanPath}` : cleanPath;
    }

    async function apiFetch(endpoint) {
        const base = getApiBaseUrl();
        const url = `${base}${endpoint}`;
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 10000);

        try {
            const res = await fetch(url, {
                method: 'GET',
                headers: { Accept: 'application/json' },
                signal: controller.signal,
            });
            clearTimeout(timer);

            if (res.status === 404 && endpoint.startsWith('/api/') && !endpoint.startsWith('/api/v1/')) {
                return await apiFetch(endpoint.replace('/api/', '/api/v1/'));
            }
            if (!res.ok) {
                const err = new Error(`HTTP_${res.status}`);
                err.status = res.status;
                throw err;
            }
            return await res.json();
        } catch (err) {
            clearTimeout(timer);
            throw err;
        }
    }

    function clamp(val, min, max) {
        return Math.min(Math.max(val, min), max);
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

    function formatSpeedReadout(rate) {
        return `${rate.toFixed(2).replace('.', ',')}x`;
    }

    function safeJsonGet(key, fallback) {
        try {
            const raw = localStorage.getItem(key);
            return raw ? JSON.parse(raw) : fallback;
        } catch (_) {
            return fallback;
        }
    }

    function safeJsonSet(key, val) {
        try {
            localStorage.setItem(key, JSON.stringify(val));
        } catch (_) { }
    }

    function escapeText(str) {
        const div = document.createElement('div');
        div.textContent = str == null ? '' : String(str);
        return div.innerHTML;
    }

    // ==========================================================================
    // 2. DOM-ССЫЛКИ И СОСТОЯНИЕ
    // ==========================================================================

    const dom = {
        body: document.body,
        pipFrame: document.getElementById('pip-prev-frame'),
        stage: document.getElementById('player-stage'),
        ambientLayer: document.getElementById('player-ambient-layer'),
        ambientCanvas: document.getElementById('player-ambient-canvas'),
        brightnessVeil: document.getElementById('player-brightness-veil'),
        videoShell: document.getElementById('player-video-shell'),
        video: document.getElementById('movie-video'),

        // Mini player
        miniDragHandle: document.getElementById('mini-player-drag-handle'),
        miniTitle: document.getElementById('mini-player-title'),
        btnMiniNativePip: document.getElementById('btn-mini-native-pip'),
        btnMiniExpand: document.getElementById('btn-mini-expand'),
        btnMiniClose: document.getElementById('btn-mini-close'),
        btnMiniPlay: document.getElementById('btn-mini-play'),
        miniPlaySvg: document.querySelector('.mini-play-svg'),
        miniPauseSvg: document.querySelector('.mini-pause-svg'),
        miniProgress: document.getElementById('mini-player-progress'),
        miniProgressFill: document.getElementById('mini-player-progress-fill'),
        miniTime: document.getElementById('mini-player-time'),

        // Gestures & HUD
        gestures: document.getElementById('player-gestures'),
        zoneLeft: document.getElementById('gesture-zone-left'),
        zoneRight: document.getElementById('gesture-zone-right'),
        seekRippleLeft: document.getElementById('seek-ripple-left'),
        seekRippleLeftText: document.getElementById('seek-ripple-left-text'),
        seekRippleRight: document.getElementById('seek-ripple-right'),
        seekRippleRightText: document.getElementById('seek-ripple-right-text'),
        swipeHud: document.getElementById('swipe-hud'),
        swipeHudIcon: document.getElementById('swipe-hud-icon'),
        swipeHudLabel: document.getElementById('swipe-hud-label'),
        swipeHudFill: document.getElementById('swipe-hud-fill'),
        speed2xPill: document.getElementById('speed-2x-pill'),
        speed2xPillText: document.getElementById('speed-2x-pill-text'),
        buffering: document.getElementById('player-buffering'),
        hud: document.getElementById('player-hud'),

        // Top bar
        btnBack: document.getElementById('btn-back'),
        brandLogoLink: document.getElementById('player-brand-logo-link'),
        volumeControl: document.getElementById('volume-control'),
        btnVolume: document.getElementById('btn-volume'),
        volumeIconImg: document.getElementById('volume-icon-img'),
        volumeDrawer: document.getElementById('volume-drawer'),
        volumePercent: document.getElementById('volume-percent'),
        volumeTrack: document.getElementById('volume-slider-track'),
        volumeFill: document.getElementById('volume-slider-fill'),
        volumeThumb: document.getElementById('volume-slider-thumb'),
        btnVolumeMute: document.getElementById('btn-volume-mute'),
        volumeMuteMiniIcon: document.getElementById('volume-mute-mini-icon'),

        logoContainer: document.getElementById('player-logo-container'),
        subtitleBadge: document.getElementById('player-subtitle-badge'),

        speedControl: document.getElementById('speed-control'),
        btnSpeed: document.getElementById('btn-speed'),
        speedIconImg: document.getElementById('speed-icon-img'),
        speedBadgeText: document.getElementById('speed-badge-text'),
        speedPopover: document.getElementById('speed-popover'),
        btnSpeedDec: document.getElementById('btn-speed-dec'),
        btnSpeedReset: document.getElementById('btn-speed-reset'),
        btnSpeedInc: document.getElementById('btn-speed-inc'),
        speedTrack: document.getElementById('speed-slider-track'),
        speedFill: document.getElementById('speed-slider-fill'),
        speedThumb: document.getElementById('speed-slider-thumb'),
        speedPresets: document.querySelectorAll('.speed-preset-btn'),

        // Center
        btnPlayCenter: document.getElementById('btn-play-center'),
        btnSeekBack: document.getElementById('btn-seek-back'),
        btnSeekFwd: document.getElementById('btn-seek-fwd'),

        // Bottom bar
        timeCurrent: document.getElementById('time-current'),
        timeDuration: document.getElementById('time-duration'),
        btnPip: document.getElementById('btn-pip'),
        timelineWrap: document.getElementById('player-timeline-wrap'),
        timelineTooltip: document.getElementById('timeline-tooltip'),
        timelinePreviewCanvas: document.getElementById('timeline-preview-canvas'),
        timelineTooltipTime: document.getElementById('timeline-tooltip-time'),
        timelineTrack: document.getElementById('timeline-track'),
        timelineBuffered: document.getElementById('timeline-buffered'),
        timelinePlayed: document.getElementById('timeline-played'),
        timelineWavesCanvas: document.getElementById('timeline-waves-canvas'),
        timelineThumb: document.getElementById('timeline-thumb'),

        btnFavorite: document.getElementById('btn-favorite'),
        favIconImg: document.getElementById('fav-icon-img'),
        btnWatchLater: document.getElementById('btn-watch-later'),
        wlIconImg: document.getElementById('wl-icon-img'),
        btnAmbient: document.getElementById('btn-ambient'),
        btnEpisodes: document.getElementById('btn-episodes'),
        btnAbout: document.getElementById('btn-about'),
        aboutThumbImg: document.getElementById('about-thumb-img'),
        btnFullscreen: document.getElementById('btn-fullscreen'),

        // Drawers & Overlays
        episodesDrawer: document.getElementById('episodes-drawer'),
        episodesDrawerList: document.getElementById('episodes-drawer-list'),
        btnEpisodesClose: document.getElementById('btn-episodes-close'),
        nextEpBanner: document.getElementById('next-episode-banner'),
        nextEpLabel: document.getElementById('next-episode-label'),
        nextEpTitle: document.getElementById('next-episode-title'),
        btnNextEpNow: document.getElementById('btn-next-ep-now'),
        btnNextEpCancel: document.getElementById('btn-next-ep-cancel'),
        errorOverlay: document.getElementById('player-error-overlay'),
        errorTitle: document.getElementById('player-error-title'),
        errorDesc: document.getElementById('player-error-desc'),
        btnErrorRetry: document.getElementById('btn-error-retry'),
        toast: document.getElementById('player-toast'),
    };

    const state = {
        movie: null,
        episodes: [],
        currentEpisode: null,
        isTrailer: false,
        streamUrl: '',
        progressKey: '',
        ambientEnabled: false, // Выключено по умолчанию
        isMiniPlayer: false,
        pipFrameLoadedUrl: '',
        brightness: 1.0,
        lastNonZeroVolume: 0.85,
        hudTimer: null,
        toastTimer: null,
        nextEpTimer: null,
        nextEpCountdown: 5,
        isScrubbingTimeline: false,
        timelineRatio: 0,
        lastSavedProgressAt: 0,
        corsRetried: false,
        canReadPixels: true,
        isSpeed2xHold: false,
        isSpeed2xLocked: false,
    };

    // ==========================================================================
    // 3. ТОСТ-УВЕДОМЛЕНИЯ И ТАЙМЕР СКРЫТИЯ HUD
    // ==========================================================================

    function showToast(text) {
        if (!dom.toast) return;
        dom.toast.textContent = text;
        dom.toast.classList.add('is-visible');
        clearTimeout(state.toastTimer);
        state.toastTimer = setTimeout(() => {
            dom.toast.classList.remove('is-visible');
        }, 2000);
    }

    function hasOpenOverlay() {
        return (
            dom.volumeControl.classList.contains('is-open') ||
            dom.speedControl.classList.contains('is-open') ||
            dom.episodesDrawer.classList.contains('is-open')
        );
    }

    function showHud(autoHide = true) {
        dom.body.classList.remove('is-hud-hidden');
        if (typeof visualFx !== 'undefined' && visualFx && typeof visualFx.start === 'function') {
            visualFx.start();
        }
        clearTimeout(state.hudTimer);
        if (autoHide && !dom.video.paused && !hasOpenOverlay() && !state.isScrubbingTimeline && !state.isMiniPlayer) {
            state.hudTimer = setTimeout(() => {
                if (!dom.video.paused && !hasOpenOverlay() && !state.isScrubbingTimeline && !state.isMiniPlayer) {
                    dom.body.classList.add('is-hud-hidden');
                }
            }, HUD_HIDE_DELAY);
        }
    }

    function closeAllPopovers(except = null) {
        if (except !== 'volume') {
            dom.volumeControl.classList.remove('is-open');
            dom.btnVolume.setAttribute('aria-expanded', 'false');
            dom.volumeDrawer.setAttribute('aria-hidden', 'true');
        }
        if (except !== 'speed') {
            dom.speedControl.classList.remove('is-open');
            dom.btnSpeed.setAttribute('aria-expanded', 'false');
            dom.speedPopover.setAttribute('aria-hidden', 'true');
            updateSpeedVisuals();
        }
        if (except !== 'episodes') {
            dom.episodesDrawer.classList.remove('is-open');
            dom.episodesDrawer.setAttribute('aria-hidden', 'true');
            dom.body.classList.remove('is-episodes-open');
        }
    }

    // ==========================================================================
    // 4. SAMSUNG ONE UI ВОЛНЫ НА ТАЙМЛАЙНЕ + AMBIENT MODE (СТРОГО ПО ВКЛЮЧЕНИЮ)
    // ==========================================================================

    const visualFx = (() => {
        const sampleCanvas = document.createElement('canvas');
        sampleCanvas.width = 48;
        sampleCanvas.height = 27;
        const sampleCtx = sampleCanvas.getContext('2d', { willReadFrequently: true });

        const ambientCtx = dom.ambientCanvas ? dom.ambientCanvas.getContext('2d', { alpha: false }) : null;
        const timelineWavesCtx = dom.timelineWavesCanvas ? dom.timelineWavesCanvas.getContext('2d') : null;

        if (dom.ambientCanvas) {
            dom.ambientCanvas.width = 160;
            dom.ambientCanvas.height = 90;
        }

        function syncTimelineWavesCanvasSize(measuredWidth = null) {
            if (!dom.timelineWavesCanvas || !dom.timelineTrack) return;
            const widthPx = Number.isFinite(measuredWidth) && measuredWidth > 0
                ? measuredWidth
                : dom.timelineTrack.getBoundingClientRect().width;
            const dpr = Math.min(window.devicePixelRatio || 1, 2);
            const w = Math.max(100, Math.round(widthPx * dpr));
            const h = Math.round(26 * dpr);
            if (dom.timelineWavesCanvas.width !== w || dom.timelineWavesCanvas.height !== h) {
                dom.timelineWavesCanvas.width = w;
                dom.timelineWavesCanvas.height = h;
            }
        }
        syncTimelineWavesCanvasSize();
        if (dom.timelineTrack && typeof ResizeObserver === 'function') {
            const timelineResizeObserver = new ResizeObserver((entries) => {
                const entry = entries && entries[0];
                const w = entry && entry.contentRect ? entry.contentRect.width : null;
                syncTimelineWavesCanvasSize(w);
            });
            timelineResizeObserver.observe(dom.timelineTrack);
        } else {
            window.addEventListener('resize', () => syncTimelineWavesCanvasSize(), { passive: true });
        }

        const currentColors = [
            [79, 124, 255],
            [180, 92, 255],
            [255, 92, 141],
        ];
        const targetColors = [
            [79, 124, 255],
            [180, 92, 255],
            [255, 92, 141],
        ];
        let activeCrop = { sx: 0, sy: 0, sw: 1, sh: 1 };

        let rafId = null;
        let lastFrameTime = 0;
        let lastSampleTime = 0;
        let lastCssSyncTime = 0;
        let wavePhase = 0;
        let waveAmp = 0;
        let timelineAccentRgb = [255, 255, 255];

        function setTimelineColor(r, g, b) {
            const rr = clamp(Math.round(r), 0, 255);
            const gg = clamp(Math.round(g), 0, 255);
            const bb = clamp(Math.round(b), 0, 255);
            timelineAccentRgb = [rr, gg, bb];
            const rootStyle = document.documentElement.style;
            rootStyle.setProperty('--bf-accent-oneui', `rgb(${rr}, ${gg}, ${bb})`);
            rootStyle.setProperty('--bf-accent-oneui-rgb', `${rr}, ${gg}, ${bb}`);
        }

        const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

        function enhanceColor(r, g, b, fallbackRgb) {
            const max = Math.max(r, g, b);
            const avg = (r + g + b) / 3;
            if (max < 24) {
                return [
                    Math.round(fallbackRgb[0] * 0.45 + 14),
                    Math.round(fallbackRgb[1] * 0.45 + 14),
                    Math.round(fallbackRgb[2] * 0.45 + 22),
                ];
            }
            const boost = 1.48;
            let nr = avg + (r - avg) * boost;
            let ng = avg + (g - avg) * boost;
            let nb = avg + (b - avg) * boost;
            const scale = max < 110 ? 120 / Math.max(max, 1) : 1;
            return [
                clamp(Math.round(nr * scale), 18, 255),
                clamp(Math.round(ng * scale), 18, 255),
                clamp(Math.round(nb * scale), 24, 255),
            ];
        }

        function sampleAmbientFrame() {
            if (!state.ambientEnabled || state.isMiniPlayer) return;
            const video = dom.video;
            if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) return;

            if (sampleCtx && state.canReadPixels) {
                try {
                    const W = sampleCanvas.width;
                    const H = sampleCanvas.height;
                    sampleCtx.drawImage(video, 0, 0, W, H);
                    const data = sampleCtx.getImageData(0, 0, W, H).data;

                    let top = 0;
                    for (let y = 0; y < Math.floor(H * 0.32); y++) {
                        let sum = 0;
                        for (let x = 0; x < W; x++) {
                            const i = (y * W + x) * 4;
                            sum += (data[i] + data[i + 1] + data[i + 2]) / 3;
                        }
                        if (sum / W < 13) top++;
                        else break;
                    }

                    let bottom = H - 1;
                    for (let y = H - 1; y >= Math.ceil(H * 0.68); y--) {
                        let sum = 0;
                        for (let x = 0; x < W; x++) {
                            const i = (y * W + x) * 4;
                            sum += (data[i] + data[i + 1] + data[i + 2]) / 3;
                        }
                        if (sum / W < 13) bottom--;
                        else break;
                    }

                    let left = 0;
                    for (let x = 0; x < Math.floor(W * 0.32); x++) {
                        let sum = 0;
                        for (let y = 0; y < H; y++) {
                            const i = (y * W + x) * 4;
                            sum += (data[i] + data[i + 1] + data[i + 2]) / 3;
                        }
                        if (sum / H < 13) left++;
                        else break;
                    }

                    let right = W - 1;
                    for (let x = W - 1; x >= Math.ceil(W * 0.68); x--) {
                        let sum = 0;
                        for (let y = 0; y < H; y++) {
                            const i = (y * W + x) * 4;
                            sum += (data[i] + data[i + 1] + data[i + 2]) / 3;
                        }
                        if (sum / H < 13) right--;
                        else break;
                    }

                    const cw = Math.max(8, right - left + 1);
                    const ch = Math.max(6, bottom - top + 1);
                    activeCrop = { sx: left / W, sy: top / H, sw: cw / W, sh: ch / H };

                    let r1 = 0, g1 = 0, b1 = 0, c1 = 0;
                    let r2 = 0, g2 = 0, b2 = 0, c2 = 0;
                    let bestSat = -1;
                    let accent = [210, 90, 175];

                    const midY = top + Math.floor(ch / 2);
                    for (let y = top; y <= bottom; y++) {
                        for (let x = left; x <= right; x++) {
                            const i = (y * W + x) * 4;
                            const r = data[i], g = data[i + 1], b = data[i + 2];
                            if (y <= midY) { r1 += r; g1 += g; b1 += b; c1++; }
                            else { r2 += r; g2 += g; b2 += b; c2++; }
                            const sat = Math.max(r, g, b) - Math.min(r, g, b);
                            if (sat > bestSat && (r + g + b) > 75) {
                                bestSat = sat;
                                accent = [r, g, b];
                            }
                        }
                    }

                    if (c1 > 0) targetColors[0] = enhanceColor(r1 / c1, g1 / c1, b1 / c1, [79, 124, 255]);
                    if (c2 > 0) targetColors[1] = enhanceColor(r2 / c2, g2 / c2, b2 / c2, [160, 95, 255]);
                    targetColors[2] = enhanceColor(accent[0], accent[1], accent[2], [255, 92, 141]);
                } catch (_) {
                    state.canReadPixels = false;
                }
            }

            if (ambientCtx) {
                try {
                    const vw = video.videoWidth;
                    const vh = video.videoHeight;
                    const sx = activeCrop.sx * vw;
                    const sy = activeCrop.sy * vh;
                    const sw = Math.max(1, activeCrop.sw * vw);
                    const sh = Math.max(1, activeCrop.sh * vh);
                    ambientCtx.drawImage(video, sx, sy, sw, sh, 0, 0, dom.ambientCanvas.width, dom.ambientCanvas.height);
                } catch (_) { }
            }
        }

        function clearAmbientCanvas() {
            if (ambientCtx && dom.ambientCanvas) {
                ambientCtx.clearRect(0, 0, dom.ambientCanvas.width, dom.ambientCanvas.height);
            }
        }

        // Рисование многослойных переливающихся волн Samsung One UI прямо поверх проигранной полосы таймлайна
        function drawTimelineWaves(dt) {
            if (!timelineWavesCtx || !dom.timelineWavesCanvas || state.isMiniPlayer) return;

            const w = dom.timelineWavesCanvas.width;
            const h = dom.timelineWavesCanvas.height;
            const isPlaying = !dom.video.paused && !dom.video.ended;

            const desiredAmp = (isPlaying && !prefersReducedMotion) ? 1.0 : (isPlaying ? 0.45 : 0.0);
            waveAmp += (desiredAmp - waveAmp) * Math.min(1, dt * 6);
            if (!prefersReducedMotion && isPlaying) {
                wavePhase += dt * 2.5;
            }

            timelineWavesCtx.clearRect(0, 0, w, h);

            const playedWidth = state.timelineRatio * w;
            if (playedWidth < 8 || waveAmp < 0.02) return;

            const dpr = Math.min(window.devicePixelRatio || 1, 2);
            const barBaseY = h - 4.5 * dpr;

            timelineWavesCtx.save();
            timelineWavesCtx.beginPath();
            timelineWavesCtx.rect(0, 0, playedWidth, h);
            timelineWavesCtx.clip();

            const [ar, ag, ab] = timelineAccentRgb;
            const mixChannel = (ch, target, amt) => clamp(Math.round(ch + (target - ch) * amt), 0, 255);
            const layers = [
                {
                    fill: `rgba(${mixChannel(ar, 190, 0.42)}, ${mixChannel(ag, 195, 0.42)}, ${mixChannel(ab, 205, 0.42)}, 0.32)`,
                    amp: 9.5 * dpr, freq: 0.024 / dpr, speed: 0.65, offset: 0.8,
                },
                {
                    fill: `rgba(${ar}, ${ag}, ${ab}, 0.50)`,
                    amp: 11.5 * dpr, freq: 0.032 / dpr, speed: 1.05, offset: 2.1,
                },
                {
                    fill: `rgba(${mixChannel(ar, 255, 0.36)}, ${mixChannel(ag, 255, 0.36)}, ${mixChannel(ab, 255, 0.36)}, 0.68)`,
                    amp: 13.0 * dpr, freq: 0.028 / dpr, speed: 1.38, offset: 3.7,
                },
                {
                    fill: `rgba(${mixChannel(ar, 255, 0.74)}, ${mixChannel(ag, 255, 0.74)}, ${mixChannel(ab, 255, 0.74)}, 0.62)`,
                    amp: 10.0 * dpr, freq: 0.036 / dpr, speed: -0.9, offset: 5.0,
                },
            ];

            const stepPx = Math.max(3, Math.round(4 * dpr));
            const fadeLeft = Math.min(playedWidth * 0.25, 28 * dpr);
            const fadeRight = Math.min(playedWidth * 0.32, 42 * dpr);

            layers.forEach((layer) => {
                timelineWavesCtx.fillStyle = layer.fill;
                timelineWavesCtx.beginPath();
                timelineWavesCtx.moveTo(0, barBaseY);

                for (let x = 0; x <= playedWidth; x += stepPx) {
                    const envLeft = fadeLeft > 0 ? Math.min(1, x / fadeLeft) : 1;
                    const envRight = fadeRight > 0 ? Math.min(1, (playedWidth - x) / fadeRight) : 1;
                    const envelope = Math.pow(Math.min(envLeft, envRight), 0.75);

                    const s1 = Math.sin(x * layer.freq - wavePhase * layer.speed + layer.offset);
                    const s2 = Math.cos(x * layer.freq * 1.55 + wavePhase * 0.75 + layer.offset);
                    const crest = Math.max(0, 0.52 + 0.34 * s1 + 0.14 * s2);
                    const y = barBaseY - crest * layer.amp * waveAmp * envelope;
                    timelineWavesCtx.lineTo(x, y);
                }

                timelineWavesCtx.lineTo(playedWidth, barBaseY);
                timelineWavesCtx.closePath();
                timelineWavesCtx.fill();
            });

            timelineWavesCtx.restore();
        }

        function shouldRunFx() {
            if (document.hidden) return false;
            const isPaused = Boolean(dom.video.paused || dom.video.ended);
            const isHudHidden = dom.body.classList.contains('is-hud-hidden');
            if (isPaused && isHudHidden && !state.ambientEnabled) return false;
            return true;
        }

        function tick(now) {
            if (!shouldRunFx()) {
                rafId = null;
                return;
            }
            const dt = lastFrameTime ? Math.min(0.06, (now - lastFrameTime) / 1000) : 0.016;
            lastFrameTime = now;

            if (state.ambientEnabled && !state.isMiniPlayer) {
                const isPlaying = !dom.video.paused && !dom.video.ended;
                const sampleInterval = isPlaying ? 90 : 450;
                if (now - lastSampleTime >= sampleInterval) {
                    lastSampleTime = now;
                    sampleAmbientFrame();
                }

                const lerpK = Math.min(1, dt * 3.5);
                for (let c = 0; c < 3; c++) {
                    for (let ch = 0; ch < 3; ch++) {
                        currentColors[c][ch] += (targetColors[c][ch] - currentColors[c][ch]) * lerpK;
                    }
                }

                if (now - lastCssSyncTime >= 180) {
                    lastCssSyncTime = now;
                    document.documentElement.style.setProperty('--wave-c1', `rgb(${currentColors[0].map(Math.round).join(',')})`);
                    document.documentElement.style.setProperty('--wave-c2', `rgb(${currentColors[1].map(Math.round).join(',')})`);
                    document.documentElement.style.setProperty('--wave-c3', `rgb(${currentColors[2].map(Math.round).join(',')})`);
                }
            }

            drawTimelineWaves(dt);
            rafId = requestAnimationFrame(tick);
        }

        function start() {
            if (!rafId && shouldRunFx()) {
                lastFrameTime = 0;
                rafId = requestAnimationFrame(tick);
            }
        }

        function forceSample() {
            if (state.ambientEnabled) {
                sampleAmbientFrame();
            }
        }

        document.addEventListener('visibilitychange', () => {
            if (document.hidden) {
                if (rafId) {
                    cancelAnimationFrame(rafId);
                    rafId = null;
                }
            } else {
                start();
            }
        });

        return { start, forceSample, clearAmbientCanvas, setTimelineColor };
    })();

    // ==========================================================================
    // 5. УПРАВЛЕНИЕ ГРОМКОСТЬЮ (ВЕРТИКАЛЬНЫЙ СЛАЙДЕР СПРАВА + MUTE)
    // ==========================================================================

    function getVolumeIconPath(volume, muted) {
        if (muted || volume <= 0.005) return '../IMAGES/icons/sound-0_icon.svg';
        if (volume <= 0.34) return '../IMAGES/icons/sound-1_icon.svg';
        if (volume <= 0.67) return '../IMAGES/icons/sound-2_icon.svg';
        return '../IMAGES/icons/sound-3_icon.svg';
    }

    function updateVolumeUI() {
        const muted = dom.video.muted || dom.video.volume <= 0.005;
        const vol = muted ? 0 : dom.video.volume;
        const pct = Math.round(vol * 100);

        dom.volumeIconImg.src = getVolumeIconPath(dom.video.volume, dom.video.muted);
        dom.volumePercent.textContent = `${pct}%`;
        dom.volumeFill.style.height = `${pct}%`;
        dom.volumeThumb.style.bottom = `${pct}%`;
        dom.volumeTrack.setAttribute('aria-valuenow', String(pct));
        dom.btnVolumeMute.classList.toggle('is-muted', muted);
    }

    function setVolume(val) {
        const clamped = clamp(val, 0, 1);
        dom.video.volume = clamped;
        if (clamped > 0.01) {
            dom.video.muted = false;
            state.lastNonZeroVolume = clamped;
        } else {
            dom.video.muted = true;
        }
        safeJsonSet(STORAGE_KEYS.VOLUME, dom.video.volume);
        safeJsonSet(STORAGE_KEYS.MUTED, dom.video.muted);
        updateVolumeUI();
    }

    function toggleMute() {
        if (dom.video.muted || dom.video.volume <= 0.005) {
            dom.video.muted = false;
            dom.video.volume = state.lastNonZeroVolume > 0.05 ? state.lastNonZeroVolume : 0.85;
            showToast(`Звук включён (${Math.round(dom.video.volume * 100)}%)`);
        } else {
            state.lastNonZeroVolume = dom.video.volume;
            dom.video.muted = true;
            showToast('Звук выключен');
        }
        safeJsonSet(STORAGE_KEYS.VOLUME, dom.video.volume);
        safeJsonSet(STORAGE_KEYS.MUTED, dom.video.muted);
        updateVolumeUI();
    }

    function setupVolumeControls() {
        const savedVol = safeJsonGet(STORAGE_KEYS.VOLUME, 0.85);
        const savedMuted = safeJsonGet(STORAGE_KEYS.MUTED, false);
        if (typeof savedVol === 'number' && Number.isFinite(savedVol)) {
            dom.video.volume = clamp(savedVol, 0, 1);
            if (dom.video.volume > 0.05) state.lastNonZeroVolume = dom.video.volume;
        }
        dom.video.muted = Boolean(savedMuted);
        updateVolumeUI();

        let lastPointerType = 'mouse';
        dom.btnVolume.addEventListener('pointerdown', (e) => {
            lastPointerType = e.pointerType || 'mouse';
        });

        dom.btnVolume.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            const hasHover = window.matchMedia('(hover: hover) and (pointer: fine)').matches;

            if (lastPointerType === 'mouse' && hasHover) {
                toggleMute();
                showHud(true);
            } else {
                const opening = !dom.volumeControl.classList.contains('is-open');
                closeAllPopovers(opening ? 'volume' : null);
                dom.volumeControl.classList.toggle('is-open', opening);
                dom.btnVolume.setAttribute('aria-expanded', String(opening));
                dom.volumeDrawer.setAttribute('aria-hidden', String(!opening));
                showHud(!opening);
            }
        });

        dom.btnVolumeMute.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            toggleMute();
            showHud(true);
        });

        let draggingVol = false;
        const applyVolFromClientY = (clientY) => {
            const rect = dom.volumeTrack.getBoundingClientRect();
            if (!rect.height) return;
            const ratio = 1 - (clientY - rect.top) / rect.height;
            setVolume(ratio);
        };

        dom.volumeTrack.addEventListener('pointerdown', (e) => {
            e.preventDefault();
            e.stopPropagation();
            draggingVol = true;
            try { dom.volumeTrack.setPointerCapture(e.pointerId); } catch (_) { }
            applyVolFromClientY(e.clientY);
            showHud(false);
        });

        dom.volumeTrack.addEventListener('pointermove', (e) => {
            if (!draggingVol) return;
            applyVolFromClientY(e.clientY);
        });

        const endVolDrag = (e) => {
            if (!draggingVol) return;
            draggingVol = false;
            try { dom.volumeTrack.releasePointerCapture(e.pointerId); } catch (_) { }
            showHud(true);
        };
        dom.volumeTrack.addEventListener('pointerup', endVolDrag);
        dom.volumeTrack.addEventListener('pointercancel', endVolDrag);

        dom.volumeTrack.addEventListener('keydown', (e) => {
            if (e.key === 'ArrowUp' || e.key === 'ArrowRight') {
                e.preventDefault();
                setVolume((dom.video.muted ? 0 : dom.video.volume) + 0.05);
            } else if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') {
                e.preventDefault();
                setVolume((dom.video.muted ? 0 : dom.video.volume) - 0.05);
            }
        });

        dom.video.addEventListener('volumechange', updateVolumeUI);
    }

    // ==========================================================================
    // 6. УПРАВЛЕНИЕ СКОРОСТЬЮ И БЫСТРЫЙ РЕЖИМ 2X
    // ==========================================================================

    function updateSpeed2xIndicator() {
        const rate = dom.video.playbackRate || 1;
        const is2xActive = state.isSpeed2xHold || state.isSpeed2xLocked || Math.abs(rate - 2.0) < 0.015;
        dom.body.classList.toggle('is-speed-2x', is2xActive);
        if (state.isSpeed2xLocked) {
            dom.speed2xPillText.textContent = 'Скорость 2x · Закреплено';
        } else {
            dom.speed2xPillText.textContent = 'Скорость 2x';
        }
    }

    function updateSpeedVisuals() {
        const rate = dom.video.playbackRate || 1;
        const pct = ((rate - SPEED_MIN) / (SPEED_MAX - SPEED_MIN)) * 100;
        const isOpen = dom.speedControl.classList.contains('is-open');
        const isCustom = Math.abs(rate - 1) > 0.01;

        dom.btnSpeedReset.textContent = formatSpeedReadout(rate);
        dom.speedFill.style.width = `${clamp(pct, 0, 100)}%`;
        dom.speedThumb.style.left = `${clamp(pct, 0, 100)}%`;
        dom.speedTrack.setAttribute('aria-valuenow', rate.toFixed(2));

        dom.btnSpeed.classList.toggle('is-open', isOpen);
        dom.btnSpeed.classList.toggle('is-custom-speed', isCustom);
        dom.speedBadgeText.textContent = `${Number(rate.toFixed(2))}x`;
        dom.speedIconImg.src = (isOpen || isCustom) ? '../IMAGES/icons/speed.svg' : '../IMAGES/icons/speed_line.svg';

        dom.speedPresets.forEach((btn) => {
            const pRate = parseFloat(btn.dataset.speed);
            btn.classList.toggle('is-active', Math.abs(rate - pRate) < 0.015);
        });

        updateSpeed2xIndicator();
    }

    function setPlaybackSpeed(rate, notify = false) {
        const snapped = Math.round(clamp(rate, SPEED_MIN, SPEED_MAX) * 20) / 20;
        dom.video.playbackRate = snapped;
        if (Math.abs(snapped - 2.0) >= 0.015) {
            state.isSpeed2xLocked = false;
            state.isSpeed2xHold = false;
        }
        updateSpeedVisuals();
        if (notify) {
            showToast(`Скорость: ${formatSpeedReadout(snapped)}`);
        }
    }

    function enter2xMode(locked = false) {
        state.isSpeed2xHold = !locked;
        state.isSpeed2xLocked = locked;
        dom.video.playbackRate = 2.0;
        if (dom.video.paused && !dom.video.ended) {
            dom.video.play().catch(() => { });
        }
        updateSpeedVisuals();
    }

    function exit2xToNormal(notify = false) {
        state.isSpeed2xHold = false;
        state.isSpeed2xLocked = false;
        setPlaybackSpeed(1.0, notify);
    }

    function setupSpeedControls() {
        updateSpeedVisuals();

        dom.btnSpeed.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            const opening = !dom.speedControl.classList.contains('is-open');
            closeAllPopovers(opening ? 'speed' : null);
            dom.speedControl.classList.toggle('is-open', opening);
            dom.btnSpeed.setAttribute('aria-expanded', String(opening));
            dom.speedPopover.setAttribute('aria-hidden', String(!opening));
            updateSpeedVisuals();
            showHud(!opening);
        });

        dom.btnSpeedDec.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            setPlaybackSpeed(dom.video.playbackRate - SPEED_STEP);
        });

        dom.btnSpeedInc.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            setPlaybackSpeed(dom.video.playbackRate + SPEED_STEP);
        });

        dom.btnSpeedReset.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            exit2xToNormal(true);
        });

        dom.speed2xPill.addEventListener('click', (e) => {
            e.stopPropagation();
            exit2xToNormal(true);
        });

        dom.speedPresets.forEach((btn) => {
            btn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                const val = parseFloat(btn.dataset.speed);
                if (Number.isFinite(val)) {
                    state.isSpeed2xLocked = Math.abs(val - 2.0) < 0.015;
                    setPlaybackSpeed(val);
                }
            });
        });

        let draggingSpeed = false;
        const applySpeedFromClientX = (clientX) => {
            const rect = dom.speedTrack.getBoundingClientRect();
            if (!rect.width) return;
            const ratio = clamp((clientX - rect.left) / rect.width, 0, 1);
            setPlaybackSpeed(SPEED_MIN + ratio * (SPEED_MAX - SPEED_MIN));
        };

        dom.speedTrack.addEventListener('pointerdown', (e) => {
            e.preventDefault();
            e.stopPropagation();
            draggingSpeed = true;
            try { dom.speedTrack.setPointerCapture(e.pointerId); } catch (_) { }
            applySpeedFromClientX(e.clientX);
        });

        dom.speedTrack.addEventListener('pointermove', (e) => {
            if (!draggingSpeed) return;
            applySpeedFromClientX(e.clientX);
        });

        const endSpeedDrag = (e) => {
            if (!draggingSpeed) return;
            draggingSpeed = false;
            try { dom.speedTrack.releasePointerCapture(e.pointerId); } catch (_) { }
        };
        dom.speedTrack.addEventListener('pointerup', endSpeedDrag);
        dom.speedTrack.addEventListener('pointercancel', endSpeedDrag);

        dom.speedTrack.addEventListener('keydown', (e) => {
            if (e.key === 'ArrowRight' || e.key === 'ArrowUp') {
                e.preventDefault();
                setPlaybackSpeed(dom.video.playbackRate + 0.05);
            } else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') {
                e.preventDefault();
                setPlaybackSpeed(dom.video.playbackRate - 0.05);
            }
        });
    }

    // ==========================================================================
    // 7. ТАЙМЛАЙН, ПЕРЕМОТКА И ПРЕДПРОСМОТР КАДРА
    // ==========================================================================

    const previewController = (() => {
        const ctx = dom.timelinePreviewCanvas ? dom.timelinePreviewCanvas.getContext('2d') : null;
        let previewVideo = null;
        let pendingPreviewSrc = '';
        let currentPreviewSrc = '';
        let seekTimer = null;
        let pendingTargetSec = null;
        let previewErrorCount = 0;

        function clearSource(keepPending = false) {
            clearTimeout(seekTimer);
            seekTimer = null;
            pendingTargetSec = null;
            currentPreviewSrc = '';
            if (!keepPending) {
                pendingPreviewSrc = '';
            }
            if (previewVideo) {
                try {
                    previewVideo.pause();
                    previewVideo.removeAttribute('src');
                    previewVideo.load();
                } catch (_) { }
            }
            if (dom.timelinePreviewCanvas) {
                dom.timelinePreviewCanvas.classList.add('is-unavailable');
            }
        }

        function ensurePreviewVideo() {
            if (previewVideo) return previewVideo;
            const pv = document.createElement('video');
            pv.muted = true;
            pv.playsInline = true;
            pv.preload = 'none';
            pv.crossOrigin = 'anonymous';

            pv.addEventListener('loadeddata', () => {
                previewErrorCount = 0;
                if (pendingTargetSec !== null && Number.isFinite(pv.duration) && pv.duration > 0) {
                    const target = clamp(pendingTargetSec, 0, pv.duration);
                    pendingTargetSec = null;
                    if (Math.abs(pv.currentTime - target) > 0.35) {
                        try {
                            pv.currentTime = target;
                            return;
                        } catch (_) { }
                    }
                }
                if (ctx && pv.readyState >= 2) {
                    try {
                        ctx.drawImage(pv, 0, 0, dom.timelinePreviewCanvas.width, dom.timelinePreviewCanvas.height);
                        dom.timelinePreviewCanvas.classList.remove('is-unavailable');
                    } catch (_) { }
                }
            });

            pv.addEventListener('error', () => {
                if (!currentPreviewSrc) return;
                previewErrorCount += 1;
                if (dom.timelinePreviewCanvas) {
                    dom.timelinePreviewCanvas.classList.add('is-unavailable');
                }
                if (!state.isTrailer && previewErrorCount >= 1) {
                    // Очищаем предпросмотр без запуска второго цикла повторов и делегируем единую обработку ошибки авторизации
                    clearSource(false);
                    if (window.BochflixAuth && typeof window.BochflixAuth.handleSecondaryVideoAuthError === 'function') {
                        window.BochflixAuth.handleSecondaryVideoAuthError();
                    }
                }
            });

            pv.addEventListener('seeked', () => {
                if (!ctx || pv.readyState < 2) return;
                try {
                    ctx.drawImage(pv, 0, 0, dom.timelinePreviewCanvas.width, dom.timelinePreviewCanvas.height);
                    dom.timelinePreviewCanvas.classList.remove('is-unavailable');
                } catch (_) {
                    dom.timelinePreviewCanvas.classList.add('is-unavailable');
                }
            });

            previewVideo = pv;
            return pv;
        }

        document.addEventListener('bochflix:video-auth-stopped', () => {
            if (!state.isTrailer) {
                clearSource(false);
            }
        });

        document.addEventListener('bochflix:auth-change', (e) => {
            if (!state.isTrailer && e && e.detail && !e.detail.authenticated) {
                clearSource(false);
            }
        });

        function setSource(src) {
            if (!src || src === pendingPreviewSrc) return;
            previewErrorCount = 0;
            pendingPreviewSrc = src;
            // Второй <video> не грузится автоматически: очищаем активную загрузку до наведения на таймлайн
            clearSource(true);
        }

        function requestFrame(timeSec) {
            if (!pendingPreviewSrc || !Number.isFinite(timeSec)) return;
            if (!state.isTrailer && window.BochflixAuth && !window.BochflixAuth.isAuthenticated()) {
                return;
            }
            const pv = ensurePreviewVideo();
            if (currentPreviewSrc !== pendingPreviewSrc) {
                previewErrorCount = 0;
                currentPreviewSrc = pendingPreviewSrc;
                pendingTargetSec = timeSec;
                pv.preload = 'metadata';
                pv.src = pendingPreviewSrc;
                pv.load();
                return;
            }
            clearTimeout(seekTimer);
            seekTimer = setTimeout(() => {
                if (!Number.isFinite(pv.duration) || pv.duration <= 0) {
                    pendingTargetSec = timeSec;
                    return;
                }
                const target = clamp(timeSec, 0, pv.duration);
                if (Math.abs(pv.currentTime - target) > 0.35) {
                    try {
                        pv.currentTime = target;
                    } catch (_) { }
                }
            }, 180);
        }

        return { setSource, clearSource, requestFrame };
    })();

    function updateTimelineUI(overrideRatio = null) {
        const duration = dom.video.duration;
        const hasDuration = Number.isFinite(duration) && duration > 0;
        const current = dom.video.currentTime || 0;
        const ratio = overrideRatio !== null ? clamp(overrideRatio, 0, 1) : (hasDuration ? clamp(current / duration, 0, 1) : 0);
        state.timelineRatio = ratio;
        const pct = (ratio * 100).toFixed(3);

        dom.timelinePlayed.style.width = `${pct}%`;
        dom.timelineThumb.style.left = `${pct}%`;
        dom.timelineTrack.setAttribute('aria-valuenow', String(Math.round(ratio * 100)));

        const displayTime = overrideRatio !== null && hasDuration ? ratio * duration : current;
        dom.timeCurrent.textContent = formatTime(displayTime);
        dom.timeDuration.textContent = hasDuration ? formatTime(duration) : '00:00';

        dom.miniProgressFill.style.width = `${pct}%`;
        dom.miniTime.textContent = formatTime(displayTime);

        if (hasDuration && dom.video.buffered && dom.video.buffered.length > 0) {
            try {
                let maxEnd = 0;
                for (let i = 0; i < dom.video.buffered.length; i++) {
                    if (dom.video.buffered.start(i) <= current && dom.video.buffered.end(i) > maxEnd) {
                        maxEnd = dom.video.buffered.end(i);
                    }
                }
                const bufPct = clamp((maxEnd / duration) * 100, 0, 100);
                dom.timelineBuffered.style.width = `${bufPct.toFixed(2)}%`;
            } catch (_) { }
        }
    }

    function setupTimeline() {
        const positionTooltip = (clientX, ratio) => {
            const rect = dom.timelineWrap.getBoundingClientRect();
            if (!rect.width) return;
            const halfTooltip = 84;
            const localX = clamp(clientX - rect.left, halfTooltip, Math.max(halfTooltip, rect.width - halfTooltip));
            dom.timelineTooltip.style.left = `${localX}px`;

            const duration = dom.video.duration;
            const targetSec = Number.isFinite(duration) && duration > 0 ? ratio * duration : 0;
            dom.timelineTooltipTime.textContent = formatTime(targetSec);
            previewController.requestFrame(targetSec);
        };

        const ratioFromClientX = (clientX) => {
            const rect = dom.timelineTrack.getBoundingClientRect();
            if (!rect.width) return 0;
            return clamp((clientX - rect.left) / rect.width, 0, 1);
        };

        dom.timelineWrap.addEventListener('pointerenter', (e) => {
            if (e.pointerType !== 'mouse') return;
            const ratio = ratioFromClientX(e.clientX);
            positionTooltip(e.clientX, ratio);
            dom.timelineTooltip.classList.add('is-visible');
        });

        dom.timelineWrap.addEventListener('pointermove', (e) => {
            if (!state.isScrubbingTimeline && e.pointerType !== 'mouse') return;
            const ratio = ratioFromClientX(e.clientX);
            positionTooltip(e.clientX, ratio);
            dom.timelineTooltip.classList.add('is-visible');
            if (state.isScrubbingTimeline) {
                updateTimelineUI(ratio);
            }
        });

        dom.timelineWrap.addEventListener('pointerleave', () => {
            if (!state.isScrubbingTimeline) {
                dom.timelineTooltip.classList.remove('is-visible');
            }
        });

        dom.timelineWrap.addEventListener('pointerdown', (e) => {
            e.preventDefault();
            e.stopPropagation();
            state.isScrubbingTimeline = true;
            dom.timelineWrap.classList.add('is-scrubbing');
            try { dom.timelineWrap.setPointerCapture(e.pointerId); } catch (_) { }

            const ratio = ratioFromClientX(e.clientX);
            updateTimelineUI(ratio);
            positionTooltip(e.clientX, ratio);
            dom.timelineTooltip.classList.add('is-visible');
            showHud(false);
        });

        const endScrub = (e) => {
            if (!state.isScrubbingTimeline) return;
            state.isScrubbingTimeline = false;
            dom.timelineWrap.classList.remove('is-scrubbing');
            dom.timelineTooltip.classList.remove('is-visible');
            try { dom.timelineWrap.releasePointerCapture(e.pointerId); } catch (_) { }

            const ratio = ratioFromClientX(e.clientX);
            if (Number.isFinite(dom.video.duration) && dom.video.duration > 0) {
                dom.video.currentTime = ratio * dom.video.duration;
                saveWatchProgress(true);
            }
            updateTimelineUI();
            showHud(true);
        };

        dom.timelineWrap.addEventListener('pointerup', endScrub);
        dom.timelineWrap.addEventListener('pointercancel', endScrub);

        dom.miniProgress.addEventListener('click', (e) => {
            e.stopPropagation();
            const rect = dom.miniProgress.getBoundingClientRect();
            if (!rect.width || !Number.isFinite(dom.video.duration) || dom.video.duration <= 0) return;
            const ratio = clamp((e.clientX - rect.left) / rect.width, 0, 1);
            dom.video.currentTime = ratio * dom.video.duration;
            updateTimelineUI();
        });
    }

    // ==========================================================================
    // 8. PLAY / PAUSE, ПЕРЕМОТКА, ПОЛНЫЙ ЭКРАН И СОХРАНЕНИЕ ПРОГРЕССА
    // ==========================================================================

    function syncPlayStateUI() {
        const paused = dom.video.paused || dom.video.ended;
        dom.body.classList.toggle('is-paused', paused);
        dom.btnPlayCenter.setAttribute('aria-label', paused ? 'Воспроизвести' : 'Пауза');

        if (dom.miniPlaySvg && dom.miniPauseSvg) {
            dom.miniPlaySvg.style.display = paused ? 'block' : 'none';
            dom.miniPauseSvg.style.display = paused ? 'none' : 'block';
        }

        if ('mediaSession' in navigator) {
            try {
                navigator.mediaSession.playbackState = paused ? 'paused' : 'playing';
            } catch (_) { }
        }

        if (paused) {
            showHud(false);
        } else {
            showHud(true);
        }
    }

    function togglePlayPause() {
        if (!dom.video.src) return;
        cancelNextEpisodeCountdown();
        if (dom.video.paused || dom.video.ended) {
            dom.video.play().catch((err) => {
                console.warn('[Player] Автозапуск отложен:', err);
            });
        } else {
            dom.video.pause();
        }
    }

    let rippleLeftTimer = null;
    let rippleRightTimer = null;
    let rippleLeftSum = 0;
    let rippleRightSum = 0;

    function triggerSeekRipple(direction, seconds) {
        if (direction < 0) {
            rippleLeftSum += Math.abs(seconds);
            dom.seekRippleLeftText.textContent = `-${rippleLeftSum} сек`;
            dom.seekRippleLeft.classList.add('is-visible');
            clearTimeout(rippleLeftTimer);
            rippleLeftTimer = setTimeout(() => {
                dom.seekRippleLeft.classList.remove('is-visible');
                rippleLeftSum = 0;
            }, 650);
        } else {
            rippleRightSum += Math.abs(seconds);
            dom.seekRippleRightText.textContent = `+${rippleRightSum} сек`;
            dom.seekRippleRight.classList.add('is-visible');
            clearTimeout(rippleRightTimer);
            rippleRightTimer = setTimeout(() => {
                dom.seekRippleRight.classList.remove('is-visible');
                rippleRightSum = 0;
            }, 650);
        }
    }

    function seekBy(deltaSeconds, withRipple = true) {
        if (!Number.isFinite(dom.video.duration) || dom.video.duration <= 0) return;
        const target = clamp(dom.video.currentTime + deltaSeconds, 0, dom.video.duration);
        dom.video.currentTime = target;
        updateTimelineUI();
        saveWatchProgress(true);
        if (withRipple) {
            triggerSeekRipple(deltaSeconds < 0 ? -1 : 1, Math.abs(deltaSeconds));
        }
    }

    function isFullscreenActive() {
        return Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    }

    function syncFullscreenUI() {
        const active = isFullscreenActive();
        dom.body.classList.toggle('is-fullscreen', active);
        dom.btnFullscreen.setAttribute('aria-pressed', String(active));
    }

    function toggleFullscreen() {
        if (isFullscreenActive()) {
            const exit = document.exitFullscreen || document.webkitExitFullscreen;
            if (exit) Promise.resolve(exit.call(document)).catch(() => { });
            return;
        }
        const target = dom.stage;
        const req = target.requestFullscreen || target.webkitRequestFullscreen;
        if (req) {
            Promise.resolve(req.call(target)).catch(() => {
                if (typeof dom.video.webkitEnterFullscreen === 'function') {
                    dom.video.webkitEnterFullscreen();
                }
            });
        } else if (typeof dom.video.webkitEnterFullscreen === 'function') {
            dom.video.webkitEnterFullscreen();
        } else {
            showToast('Полноэкранный режим не поддерживается браузером');
        }
    }

    function saveWatchProgress(force = false) {
        if (force && window.BochflixProgressTracker && typeof window.BochflixProgressTracker.flushOnExit === 'function') {
            window.BochflixProgressTracker.flushOnExit();
        }
    }

    // ==========================================================================
    // 9. ИЗБРАННОЕ, СМОТРЕТЬ ПОЗЖЕ, AMBIENT MODE (STRICT DISPLAY: NONE) И СЕРИИ
    // ==========================================================================

    function isFavorite(movieId) {
        if (!movieId || !window.BochflixUserData) return false;
        return window.BochflixUserData.isFavorite(movieId);
    }

    function isWatchLater(movieId) {
        if (!movieId || !window.BochflixUserData) return false;
        return window.BochflixUserData.isWatchLater(movieId);
    }

    function updateFavoriteUI() {
        const movieId = state.movie && state.movie.id ? Number(state.movie.id) : null;
        const fav = Boolean(movieId && isFavorite(movieId));
        if (dom.btnFavorite) {
            if (movieId) dom.btnFavorite.setAttribute('data-movie-id', String(movieId));
            dom.btnFavorite.classList.toggle('is-favorite', fav);
            dom.btnFavorite.setAttribute('aria-pressed', String(fav));
            dom.btnFavorite.title = fav ? 'Удалить из избранного' : 'Добавить в избранное';
        }
        if (dom.favIconImg) {
            dom.favIconImg.src = fav ? '../IMAGES/icons/favorites.svg' : '../IMAGES/icons/favorites_line.svg';
        }

        const wl = Boolean(movieId && isWatchLater(movieId));
        if (dom.btnWatchLater) {
            if (movieId) dom.btnWatchLater.setAttribute('data-movie-id', String(movieId));
            dom.btnWatchLater.classList.toggle('is-watch-later', wl);
            dom.btnWatchLater.setAttribute('aria-pressed', String(wl));
            dom.btnWatchLater.title = wl ? 'Убрать из «Смотреть позже»' : 'Смотреть позже';
        }
        if (dom.wlIconImg) {
            dom.wlIconImg.src = wl ? '../IMAGES/icons/watch-later.svg' : '../IMAGES/icons/watch-later_line.svg';
        }
    }

    function toggleFavorite() {
        if (!state.movie || !state.movie.id) return;
        if (window.BochflixUserData && typeof window.BochflixUserData.toggleFavorite === 'function') {
            window.BochflixUserData.toggleFavorite(state.movie.id, dom.btnFavorite).then((res) => {
                if (res && res.changed) {
                    showToast(res.active ? 'Добавлено в избранное' : 'Удалено из избранного');
                }
            }).catch(() => {});
            return;
        }
        if (window.BochflixAuth && typeof window.BochflixAuth.requireAuth === 'function') {
            window.BochflixAuth.requireAuth(null, { mode: 'login' });
        }
    }

    function toggleWatchLater() {
        if (!state.movie || !state.movie.id) return;
        if (window.BochflixUserData && typeof window.BochflixUserData.toggleWatchLater === 'function') {
            window.BochflixUserData.toggleWatchLater(state.movie.id, dom.btnWatchLater).then((res) => {
                if (res && res.changed) {
                    showToast(res.active ? 'Добавлено в «Смотреть позже»' : 'Удалено из «Смотреть позже»');
                }
            }).catch(() => {});
            return;
        }
        if (window.BochflixAuth && typeof window.BochflixAuth.requireAuth === 'function') {
            window.BochflixAuth.requireAuth(null, { mode: 'login' });
        }
    }

    function updateAmbientUI() {
        dom.body.classList.toggle('is-ambient-on', state.ambientEnabled);
        dom.btnAmbient.classList.toggle('is-active', state.ambientEnabled);
        dom.btnAmbient.setAttribute('aria-pressed', String(state.ambientEnabled));
        if (dom.ambientLayer) {
            dom.ambientLayer.style.display = state.ambientEnabled ? 'block' : 'none';
        }
        if (state.ambientEnabled) {
            visualFx.start();
        } else {
            visualFx.clearAmbientCanvas();
        }
    }

    function toggleAmbientMode() {
        state.ambientEnabled = !state.ambientEnabled;
        safeJsonSet(STORAGE_KEYS.AMBIENT, state.ambientEnabled);
        updateAmbientUI();
        if (state.ambientEnabled) {
            visualFx.start();
            visualFx.forceSample();
        }
        showToast(state.ambientEnabled ? 'Умное освещение включено' : 'Умное освещение выключено');
    }

    function renderEpisodesList() {
        const hasSeriesEpisodes = Boolean(
            state.movie &&
            state.movie.is_series &&
            !state.isTrailer &&
            Array.isArray(state.episodes) &&
            state.episodes.length > 0
        );
        if (!hasSeriesEpisodes) {
            dom.btnEpisodes.style.display = 'none';
            dom.episodesDrawerList.innerHTML = '';
            if (dom.episodesDrawer.classList.contains('is-open')) {
                dom.episodesDrawer.classList.remove('is-open');
                dom.episodesDrawer.setAttribute('aria-hidden', 'true');
                dom.body.classList.remove('is-episodes-open');
            }
            return;
        }

        dom.btnEpisodes.style.display = 'inline-flex';
        dom.episodesDrawerList.innerHTML = '';

        const multiSeason = new Set(state.episodes.map((e) => e.season)).size > 1;

        state.episodes.forEach((ep) => {
            const isCurrent = state.currentEpisode &&
                ep.season === state.currentEpisode.season &&
                ep.episode === state.currentEpisode.episode;
            const epLabel = multiSeason
                ? `${ep.season} сезон · ${ep.episode} серия`
                : `${ep.episode} серия`;

            const rowBtn = document.createElement('button');
            rowBtn.type = 'button';
            rowBtn.className = `episode-row-btn${isCurrent ? ' is-current' : ''}`;
            rowBtn.innerHTML = `
                <div class="episode-row-main">
                    <span class="episode-row-num">${epLabel}</span>
                    <span class="episode-row-name">${escapeText(ep.title || `Серия ${ep.episode}`)}</span>
                </div>
                <span class="episode-row-dur">${escapeText(ep.duration || '')}</span>
            `;
            rowBtn.addEventListener('click', () => {
                selectEpisode(ep, true);
                closeAllPopovers();
            });
            dom.episodesDrawerList.appendChild(rowBtn);
        });
    }

    function selectEpisode(ep, autoPlay = true) {
        if (!ep || !state.movie) return;
        saveWatchProgress(true);
        if (window.BochflixProgressTracker && typeof window.BochflixProgressTracker.flushOnExit === 'function') {
            window.BochflixProgressTracker.flushOnExit();
        }
        if (window.BochflixRecTracker && typeof window.BochflixRecTracker.detachPlayer === 'function') {
            window.BochflixRecTracker.detachPlayer({ flush: true });
        }
        cancelNextEpisodeCountdown();

        state.currentEpisode = ep;
        state.isTrailer = false;
        const stream = resolveUrl(
            ep.video_url ||
            `/movie/video/${state.movie.pnr}_s${String(ep.season).padStart(2, '0')}e${String(ep.episode).padStart(2, '0')}.mp4`
        );
        state.progressKey = `${state.movie.pnr}_s${ep.season}e${ep.episode}`;

        const multiSeason = new Set(state.episodes.map((e) => e.season)).size > 1;
        const prefix = multiSeason ? `${ep.season} сезон · ${ep.episode} серия` : `${ep.episode} серия`;
        dom.subtitleBadge.textContent = ep.title ? `${prefix} — ${ep.title}` : prefix;
        dom.subtitleBadge.style.display = 'inline-block';
        dom.miniTitle.textContent = `${state.movie.title} · ${prefix}`;

        const url = new URL(window.location.href);
        url.searchParams.set('id', state.movie.id || state.movie.pnr);
        url.searchParams.set('season', ep.season);
        url.searchParams.set('episode', ep.episode);
        url.searchParams.delete('t');
        url.searchParams.delete('type');
        history.replaceState({}, '', url.toString());

        loadVideoStream(stream, autoPlay, 0, { skipInitialProgressFetch: false });
        renderEpisodesList();
    }

    function getNextEpisode() {
        if (!state.episodes.length || !state.currentEpisode) return null;
        const idx = state.episodes.findIndex(
            (e) => e.season === state.currentEpisode.season && e.episode === state.currentEpisode.episode
        );
        if (idx >= 0 && idx + 1 < state.episodes.length) {
            return state.episodes[idx + 1];
        }
        return null;
    }

    function startNextEpisodeCountdown() {
        const nextEp = getNextEpisode();
        if (!nextEp) return;
        cancelNextEpisodeCountdown();
        state.nextEpCountdown = 5;
        dom.nextEpTitle.textContent = nextEp.title ? `${nextEp.episode} серия — ${nextEp.title}` : `${nextEp.episode} серия`;
        dom.nextEpLabel.textContent = `Следующая серия через ${state.nextEpCountdown} сек`;
        dom.nextEpBanner.classList.add('is-visible');

        state.nextEpTimer = setInterval(() => {
            state.nextEpCountdown -= 1;
            if (state.nextEpCountdown <= 0) {
                cancelNextEpisodeCountdown();
                selectEpisode(nextEp, true);
            } else {
                dom.nextEpLabel.textContent = `Следующая серия через ${state.nextEpCountdown} сек`;
            }
        }, 1000);
    }

    function cancelNextEpisodeCountdown() {
        clearInterval(state.nextEpTimer);
        state.nextEpTimer = null;
        dom.nextEpBanner.classList.remove('is-visible');
    }

    // ==========================================================================
    // 10. ПЛАВАЮЩИЙ РЕЖИМ PiP + ВОЗВРАТ НА ПРЕДЫДУЩУЮ СТРАНИЦУ
    // ==========================================================================

    function getPreviousPageUrl() {
        if (document.referrer) {
            try {
                const refUrl = new URL(document.referrer);
                if (refUrl.origin === window.location.origin && !/\/movie\.html$/i.test(refUrl.pathname)) {
                    return refUrl.href;
                }
            } catch (_) { }
        }
        if (state.movie) {
            return `information.html?id=${encodeURIComponent(state.movie.id || state.movie.pnr)}`;
        }
        return 'index.html';
    }

    function setMiniPlayerMode(enabled) {
        state.isMiniPlayer = Boolean(enabled);
        dom.body.classList.toggle('is-mini-player', state.isMiniPlayer);
        dom.btnPip.setAttribute('aria-pressed', String(state.isMiniPlayer));

        if (state.isMiniPlayer) {
            closeAllPopovers();
            if (isFullscreenActive()) {
                toggleFullscreen();
            }
            const targetUrl = getPreviousPageUrl();
            if (dom.pipFrame && state.pipFrameLoadedUrl !== targetUrl) {
                state.pipFrameLoadedUrl = targetUrl;
                dom.pipFrame.src = targetUrl;
            }
        } else {
            dom.videoShell.style.left = '';
            dom.videoShell.style.top = '';
            dom.videoShell.style.right = '';
            dom.videoShell.style.bottom = '';
            showHud(true);
        }
    }

    function closeMiniPlayerToCurrentPage() {
        saveWatchProgress(true);
        dom.video.pause();
        let targetUrl = getPreviousPageUrl();
        try {
            if (dom.pipFrame && dom.pipFrame.contentWindow && dom.pipFrame.contentWindow.location) {
                const href = dom.pipFrame.contentWindow.location.href;
                if (href && href !== 'about:blank') {
                    targetUrl = href;
                }
            }
        } catch (_) { }
        window.location.href = targetUrl;
    }

    async function toggleNativePictureInPicture() {
        try {
            if (document.pictureInPictureElement) {
                await document.exitPictureInPicture();
                return;
            }
            if (document.pictureInPictureEnabled && !dom.video.disablePictureInPicture && typeof dom.video.requestPictureInPicture === 'function') {
                await dom.video.requestPictureInPicture();
                showToast('Окно поверх вкладок (PiP) активно');
                return;
            }
            if (typeof dom.video.webkitSetPresentationMode === 'function') {
                const nextMode = dom.video.webkitPresentationMode === 'picture-in-picture' ? 'inline' : 'picture-in-picture';
                dom.video.webkitSetPresentationMode(nextMode);
                return;
            }
            if (!state.isMiniPlayer) {
                setMiniPlayerMode(true);
            }
            showToast('Используется встроенный мини-плеер');
        } catch (err) {
            console.warn('[Player] Native PiP ошибка:', err);
            if (!state.isMiniPlayer) {
                setMiniPlayerMode(true);
            }
            showToast('Включён встроенный плавающий мини-плеер');
        }
    }

    function setupPipFrameWatcher() {
        if (!dom.pipFrame) return;
        dom.pipFrame.addEventListener('load', () => {
            if (!state.isMiniPlayer) return;
            try {
                const win = dom.pipFrame.contentWindow;
                if (!win || !win.location) return;
                const path = win.location.pathname || '';
                const href = win.location.href || '';
                // Если пользователь внутри предыдущей страницы запустил другой фильм — переключаемся на него в плеере
                if (/\/movie\/video\//i.test(path) || /\/movie\.html$/i.test(path)) {
                    const ctx = parseQueryContextFromSearch(win.location.search || '', href);
                    state.pipFrameLoadedUrl = '';
                    dom.pipFrame.src = 'about:blank';
                    setMiniPlayerMode(false);
                    if (ctx.id) {
                        fetchMovieRecord(ctx.id).then((movie) => applyMovieToPlayer(movie, ctx)).catch(() => { });
                    } else if (ctx.rawSrc) {
                        loadVideoStream(resolveUrl(ctx.rawSrc), true, 0);
                    }
                }
            } catch (_) { }
        });
    }

    function setupMiniPlayerDrag() {
        let dragging = false;
        let offsetX = 0;
        let offsetY = 0;

        dom.miniDragHandle.addEventListener('pointerdown', (e) => {
            if (!state.isMiniPlayer) return;
            e.preventDefault();
            dragging = true;
            dom.videoShell.classList.add('is-dragging');
            const rect = dom.videoShell.getBoundingClientRect();
            offsetX = e.clientX - rect.left;
            offsetY = e.clientY - rect.top;
            dom.videoShell.style.left = `${rect.left}px`;
            dom.videoShell.style.top = `${rect.top}px`;
            dom.videoShell.style.right = 'auto';
            dom.videoShell.style.bottom = 'auto';
            try { dom.miniDragHandle.setPointerCapture(e.pointerId); } catch (_) { }
        });

        dom.miniDragHandle.addEventListener('pointermove', (e) => {
            if (!dragging) return;
            const rect = dom.videoShell.getBoundingClientRect();
            const margin = 12;
            const maxX = Math.max(margin, window.innerWidth - rect.width - margin);
            const maxY = Math.max(margin, window.innerHeight - rect.height - margin);
            dom.videoShell.style.left = `${clamp(e.clientX - offsetX, margin, maxX)}px`;
            dom.videoShell.style.top = `${clamp(e.clientY - offsetY, margin, maxY)}px`;
        });

        const stopDrag = (e) => {
            if (!dragging) return;
            dragging = false;
            dom.videoShell.classList.remove('is-dragging');
            try { dom.miniDragHandle.releasePointerCapture(e.pointerId); } catch (_) { }
        };
        dom.miniDragHandle.addEventListener('pointerup', stopDrag);
        dom.miniDragHandle.addEventListener('pointercancel', stopDrag);
    }

    // ==========================================================================
    // 11. ЖЕСТЫ (MOBILE / TIKTOK 2X) И ГОРЯЧИЕ КЛАВИШИ (DESKTOP)
    // ==========================================================================

    function showSwipeHud(kind, percent) {
        const pct = Math.round(clamp(percent, 0, 100));
        dom.swipeHudFill.style.width = `${pct}%`;

        if (kind === 'brightness') {
            dom.swipeHudIcon.innerHTML = `
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                    <circle cx="12" cy="12" r="4"/>
                    <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/>
                </svg>`;
            dom.swipeHudLabel.textContent = `Яркость ${pct}%`;
        } else {
            const iconSrc = getVolumeIconPath(pct / 100, pct === 0);
            dom.swipeHudIcon.innerHTML = `<img src="${iconSrc}" alt="">`;
            dom.swipeHudLabel.textContent = `Громкость ${pct}%`;
        }
        dom.swipeHud.classList.add('is-visible');
    }

    function hideSwipeHud() {
        dom.swipeHud.classList.remove('is-visible');
    }

    function setScreenBrightness(val) {
        state.brightness = clamp(val, 0.35, 1.0);
        dom.brightnessVeil.style.opacity = String((1 - state.brightness).toFixed(3));
    }

    function setupGesturesAndShortcuts() {
        let lastTapTime = 0;
        let lastTapSide = null;
        let singleTapTimer = null;
        let touchState = null;

        function clearTouchHoldTimer(ts) {
            if (ts && ts.holdTimer) {
                clearTimeout(ts.holdTimer);
                ts.holdTimer = null;
            }
        }

        dom.gestures.addEventListener('touchstart', (e) => {
            if (e.touches.length !== 1 || state.isMiniPlayer) return;
            const t = e.touches[0];
            const isRightOrFrontZone = t.clientX >= window.innerWidth * 0.42;

            const ts = {
                startX: t.clientX,
                startY: t.clientY,
                startVol: dom.video.muted ? 0 : dom.video.volume,
                startBright: state.brightness,
                mode: null, // 'volume' | 'brightness' | 'minimize' | 'hold2x' | 'unlock2xHold'
                side: t.clientX < window.innerWidth * 0.5 ? 'left' : 'right',
                isRightOrFrontZone,
                inTopMinimizeBand: t.clientY < window.innerHeight * 0.25 &&
                    t.clientX > window.innerWidth * 0.24 &&
                    t.clientX < window.innerWidth * 0.76,
                holdTimer: null,
                lockedDuringHold: false,
                unlockedDuringHold: false,
            };

            // Долгое нажатие (Long Press): активация 2x или разблокировка закреплённого 2x
            if (state.isSpeed2xLocked || isRightOrFrontZone) {
                ts.holdTimer = setTimeout(() => {
                    if (!touchState || touchState !== ts || ts.mode) return;
                    if (state.isSpeed2xLocked) {
                        ts.mode = 'unlock2xHold';
                        dom.speed2xPillText.textContent = 'Потяните вверх для 1x';
                    } else {
                        ts.mode = 'hold2x';
                        enter2xMode(false);
                        if (navigator.vibrate) {
                            try { navigator.vibrate(14); } catch (_) { }
                        }
                    }
                }, TOUCH_HOLD_MS);
            }

            touchState = ts;
        }, { passive: true });

        dom.gestures.addEventListener('touchmove', (e) => {
            if (!touchState || e.touches.length !== 1) return;
            const t = e.touches[0];
            const dx = t.clientX - touchState.startX;
            const dy = t.clientY - touchState.startY;

            // В режиме удержания 2x: свайп вниз фиксирует 2x
            if (touchState.mode === 'hold2x') {
                if (dy > 46 && !touchState.lockedDuringHold) {
                    touchState.lockedDuringHold = true;
                    state.isSpeed2xLocked = true;
                    state.isSpeed2xHold = false;
                    updateSpeed2xIndicator();
                    if (navigator.vibrate) {
                        try { navigator.vibrate([12, 30, 12]); } catch (_) { }
                    }
                }
                return;
            }

            // В режиме удержания при закреплённом 2x: свайп вверх возвращает 1x
            if (touchState.mode === 'unlock2xHold') {
                if (dy < -36 && !touchState.unlockedDuringHold) {
                    touchState.unlockedDuringHold = true;
                    exit2xToNormal(true);
                    if (navigator.vibrate) {
                        try { navigator.vibrate(12); } catch (_) { }
                    }
                }
                return;
            }

            if (!touchState.mode) {
                if (Math.hypot(dx, dy) > 14) {
                    clearTouchHoldTimer(touchState);
                }
                if (Math.abs(dy) < 18 || Math.abs(dy) < Math.abs(dx) * 1.2) return;
                if (touchState.inTopMinimizeBand && dy > 22) {
                    touchState.mode = 'minimize';
                } else {
                    touchState.mode = touchState.side === 'right' ? 'volume' : 'brightness';
                }
            }

            if (touchState.mode === 'volume') {
                const delta = -dy / Math.max(180, window.innerHeight * 0.48);
                const nextVol = clamp(touchState.startVol + delta, 0, 1);
                setVolume(nextVol);
                showSwipeHud('volume', nextVol * 100);
            } else if (touchState.mode === 'brightness') {
                const delta = -dy / Math.max(180, window.innerHeight * 0.48);
                const nextBright = clamp(touchState.startBright + delta * 0.65, 0.35, 1.0);
                setScreenBrightness(nextBright);
                const uiPct = ((nextBright - 0.35) / 0.65) * 100;
                showSwipeHud('brightness', uiPct);
            }
        }, { passive: true });

        const finishTouch = (e) => {
            if (!touchState) return;
            clearTouchHoldTimer(touchState);
            const t = e.changedTouches && e.changedTouches[0];
            const dy = t ? t.clientY - touchState.startY : 0;

            if (touchState.mode === 'hold2x') {
                if (!state.isSpeed2xLocked) {
                    exit2xToNormal(false);
                }
                touchState = null;
                if (e.cancelable) e.preventDefault();
                return;
            }

            if (touchState.mode === 'unlock2xHold') {
                if (state.isSpeed2xLocked) {
                    updateSpeed2xIndicator();
                }
                touchState = null;
                if (e.cancelable) e.preventDefault();
                return;
            }

            if (touchState.mode === 'minimize') {
                if (dy > 75) {
                    setMiniPlayerMode(true);
                }
                touchState = null;
                return;
            }

            if (touchState.mode) {
                hideSwipeHud();
                touchState = null;
                return;
            }

            const now = Date.now();
            const side = touchState.side;
            touchState = null;

            if (now - lastTapTime < 300 && lastTapSide === side) {
                clearTimeout(singleTapTimer);
                lastTapTime = 0;
                lastTapSide = null;
                seekBy(side === 'left' ? -SEEK_STEP : SEEK_STEP, true);
                if (e.cancelable) e.preventDefault();
            } else {
                lastTapTime = now;
                lastTapSide = side;
                clearTimeout(singleTapTimer);
                singleTapTimer = setTimeout(() => {
                    if (hasOpenOverlay()) {
                        closeAllPopovers();
                        showHud(true);
                    } else if (dom.body.classList.contains('is-hud-hidden')) {
                        showHud(true);
                    } else {
                        dom.body.classList.add('is-hud-hidden');
                    }
                }, 260);
                if (e.cancelable) e.preventDefault();
            }
        };

        dom.gestures.addEventListener('touchend', finishTouch);
        dom.gestures.addEventListener('touchcancel', finishTouch);

        // Клик мышью по зоне видео: Play/Pause, двойной клик — Fullscreen
        let mouseClickTimer = null;
        dom.gestures.addEventListener('click', (e) => {
            if (e.pointerType && e.pointerType !== 'mouse') return;
            if (hasOpenOverlay()) {
                closeAllPopovers();
                showHud(true);
                return;
            }
            if (e.detail >= 2) {
                clearTimeout(mouseClickTimer);
                toggleFullscreen();
                return;
            }
            clearTimeout(mouseClickTimer);
            mouseClickTimer = setTimeout(() => {
                togglePlayPause();
            }, 180);
        });

        dom.stage.addEventListener('mousemove', () => {
            if (!state.isMiniPlayer) showHud(true);
        }, { passive: true });

        // Горячие клавиши на десктопе: короткий Пробел = Play/Pause, удержание Пробела = 2x, I = PiP + возврат
        let volFlashTimer = null;
        let spaceDown = false;
        let spaceHoldTimer = null;
        let spaceHoldActivated = false;

        document.addEventListener('keydown', (e) => {
            const tag = e.target && e.target.tagName ? e.target.tagName.toLowerCase() : '';
            if (tag === 'input' || tag === 'textarea' || (e.target && e.target.isContentEditable)) return;
            if (e.ctrlKey || e.metaKey || e.altKey) return;

            const code = e.code;
            const key = e.key ? e.key.toLowerCase() : '';

            if (code === 'Space') {
                e.preventDefault();
                if (e.target && e.target.tagName === 'BUTTON' && typeof e.target.blur === 'function') {
                    e.target.blur();
                }
                if (!spaceDown && !e.repeat) {
                    spaceDown = true;
                    spaceHoldActivated = false;
                    clearTimeout(spaceHoldTimer);
                    spaceHoldTimer = setTimeout(() => {
                        if (!spaceDown) return;
                        spaceHoldActivated = true;
                        enter2xMode(false);
                    }, SPACE_HOLD_MS);
                }
                return;
            }

            if (code === 'KeyK') {
                e.preventDefault();
                togglePlayPause();
                showHud(true);
            } else if (code === 'ArrowLeft' || code === 'KeyJ') {
                e.preventDefault();
                seekBy(-SEEK_STEP, true);
                showHud(true);
            } else if (code === 'ArrowRight' || code === 'KeyL') {
                e.preventDefault();
                seekBy(SEEK_STEP, true);
                showHud(true);
            } else if (code === 'ArrowUp') {
                e.preventDefault();
                const nextVol = (dom.video.muted ? 0 : dom.video.volume) + 0.05;
                setVolume(nextVol);
                dom.volumeControl.classList.add('is-open');
                clearTimeout(volFlashTimer);
                volFlashTimer = setTimeout(() => dom.volumeControl.classList.remove('is-open'), 1300);
                showHud(true);
            } else if (code === 'ArrowDown') {
                e.preventDefault();
                const nextVol = (dom.video.muted ? 0 : dom.video.volume) - 0.05;
                setVolume(nextVol);
                dom.volumeControl.classList.add('is-open');
                clearTimeout(volFlashTimer);
                volFlashTimer = setTimeout(() => dom.volumeControl.classList.remove('is-open'), 1300);
                showHud(true);
            } else if (code === 'KeyF' || key === 'а') {
                e.preventDefault();
                toggleFullscreen();
            } else if (code === 'KeyM' || key === 'ь') {
                e.preventDefault();
                toggleMute();
                showHud(true);
            } else if (code === 'KeyA' || key === 'ф') {
                e.preventDefault();
                toggleAmbientMode();
                showHud(true);
            } else if (code === 'KeyI' || key === 'ш') {
                e.preventDefault();
                setMiniPlayerMode(!state.isMiniPlayer);
            } else if (code === 'KeyP' || key === 'з') {
                e.preventDefault();
                if (e.shiftKey) {
                    toggleNativePictureInPicture();
                } else {
                    setMiniPlayerMode(!state.isMiniPlayer);
                }
            } else if (code === 'Escape') {
                if (hasOpenOverlay()) {
                    closeAllPopovers();
                    showHud(true);
                } else if (state.isMiniPlayer) {
                    setMiniPlayerMode(false);
                }
            } else if (/^Digit[0-9]$/.test(code)) {
                const digit = Number(code.replace('Digit', ''));
                if (Number.isFinite(dom.video.duration) && dom.video.duration > 0) {
                    dom.video.currentTime = (digit / 10) * dom.video.duration;
                    updateTimelineUI();
                    showHud(true);
                }
            }
        });

        document.addEventListener('keyup', (e) => {
            if (e.code !== 'Space' || !spaceDown) return;
            e.preventDefault();
            clearTimeout(spaceHoldTimer);
            spaceDown = false;
            if (spaceHoldActivated) {
                spaceHoldActivated = false;
                exit2xToNormal(false);
            } else {
                togglePlayPause();
                showHud(true);
            }
        });

        window.addEventListener('blur', () => {
            if (spaceDown) {
                clearTimeout(spaceHoldTimer);
                spaceDown = false;
                if (spaceHoldActivated) {
                    spaceHoldActivated = false;
                    exit2xToNormal(false);
                }
            }
        });
    }

    // ==========================================================================
    // 12. ЗАГРУЗКА ДАННЫХ И ПОТОКА ВИДЕО
    // ==========================================================================

    function parseQueryContextFromSearch(searchStr, fallbackHref = '') {
        const params = new URLSearchParams(searchStr || '');
        const rawSrc = params.get('src') || params.get('video') || (/\/movie\/video\//i.test(fallbackHref) ? fallbackHref : '');
        let id = params.get('id') || params.get('pnr') || params.get('movie_id') || '';
        let season = parseInt(params.get('season') || params.get('s') || '', 10);
        let episode = parseInt(params.get('episode') || params.get('e') || '', 10);
        const typeParam = (params.get('type') || params.get('mode') || '').toLowerCase();
        let isTrailer = typeParam === 'trailer' || params.get('trailer') === '1' || params.get('trailer') === 'true';
        const startSec = parseFloat(params.get('t') || '0');

        if (!id && rawSrc) {
            const epMatch = rawSrc.match(/([A-Z0-9]{6})_s(\d+)e(\d+)/i);
            const trMatch = rawSrc.match(/([A-Z0-9]{6})_trailer/i);
            const mvMatch = rawSrc.match(/([A-Z0-9]{6})\.mp4/i);
            if (epMatch) {
                id = epMatch[1].toUpperCase();
                if (!Number.isFinite(season)) season = parseInt(epMatch[2], 10);
                if (!Number.isFinite(episode)) episode = parseInt(epMatch[3], 10);
            } else if (trMatch) {
                id = trMatch[1].toUpperCase();
                isTrailer = true;
            } else if (mvMatch) {
                id = mvMatch[1].toUpperCase();
            }
        }

        return { id, season, episode, isTrailer, rawSrc, startSec };
    }

    function parseQueryContext() {
        return parseQueryContextFromSearch(window.location.search, '');
    }

    async function fetchMovieRecord(identifier) {
        if (identifier) {
            return await apiFetch(`/api/movies/${encodeURIComponent(identifier)}`);
        }
        const list = await apiFetch('/api/movies?limit=1');
        if (Array.isArray(list) && list.length > 0) {
            const first = list[0];
            return await apiFetch(`/api/movies/${encodeURIComponent(first.id || first.pnr)}`);
        }
        const err = new Error('NO_MOVIES');
        err.status = 404;
        throw err;
    }

    function renderLogo(container, movie, imgClass, textClass) {
        if (!container || !movie) return;
        const logoUrl = resolveUrl(movie.logo_url);
        if (logoUrl) {
            const img = document.createElement('img');
            img.src = logoUrl;
            img.alt = movie.title || 'Логотип';
            img.className = imgClass;
            img.onerror = () => {
                const txt = document.createElement('div');
                txt.className = textClass;
                txt.textContent = movie.title || 'BOCHFLIX';
                container.replaceChildren(txt);
            };
            container.replaceChildren(img);
        } else {
            const txt = document.createElement('div');
            txt.className = textClass;
            txt.textContent = movie.title || 'BOCHFLIX';
            container.replaceChildren(txt);
        }
    }

    let bannerColorReqId = 0;

    function computeDominantColorFromPixels(data) {
        if (!data || !data.length) return [255, 255, 255];
        const BINS = 12;
        const binWeight = new Array(BINS).fill(0);
        const binR = new Array(BINS).fill(0);
        const binG = new Array(BINS).fill(0);
        const binB = new Array(BINS).fill(0);

        let sumR = 0;
        let sumG = 0;
        let sumB = 0;
        let sumCount = 0;

        for (let i = 0; i < data.length; i += 4) {
            if (data[i + 3] < 128) continue;
            const r = data[i];
            const g = data[i + 1];
            const b = data[i + 2];

            if (r + g + b >= 36) {
                sumR += r;
                sumG += g;
                sumB += b;
                sumCount++;
            }

            const max = Math.max(r, g, b);
            const min = Math.min(r, g, b);
            const chroma = max - min;
            const luma = 0.2126 * r + 0.7152 * g + 0.0722 * b;

            if (chroma >= 20 && luma >= 20 && luma <= 242) {
                let hue = 0;
                if (max === r) {
                    hue = ((g - b) / chroma) % 6;
                } else if (max === g) {
                    hue = (b - r) / chroma + 2;
                } else {
                    hue = (r - g) / chroma + 4;
                }
                if (hue < 0) hue += 6;
                const bin = Math.min(BINS - 1, Math.floor((hue / 6) * BINS));
                const satNorm = chroma / Math.max(1, max);
                const weight = Math.pow(satNorm, 1.35) * (0.45 + 0.55 * (luma / 255));
                binWeight[bin] += weight;
                binR[bin] += r * weight;
                binG[bin] += g * weight;
                binB[bin] += b * weight;
            }
        }

        let bestBin = -1;
        let bestWeight = 0;
        for (let b = 0; b < BINS; b++) {
            if (binWeight[b] > bestWeight) {
                bestWeight = binWeight[b];
                bestBin = b;
            }
        }

        let r = 255;
        let g = 255;
        let b = 255;
        if (bestBin >= 0 && bestWeight > 0) {
            r = binR[bestBin] / bestWeight;
            g = binG[bestBin] / bestWeight;
            b = binB[bestBin] / bestWeight;
        } else if (sumCount > 0) {
            r = sumR / sumCount;
            g = sumG / sumCount;
            b = sumB / sumCount;
        } else {
            return [255, 255, 255];
        }

        const avg = (r + g + b) / 3;
        if (Math.max(r, g, b) < 12) return [255, 255, 255];

        const satBoost = (Math.max(r, g, b) - Math.min(r, g, b)) > 12 ? 1.24 : 1.0;
        r = avg + (r - avg) * satBoost;
        g = avg + (g - avg) * satBoost;
        b = avg + (b - avg) * satBoost;

        const boostedMax = Math.max(r, g, b, 1);
        const lumScale = boostedMax < 168 ? (176 / boostedMax) : 1;
        return [
            clamp(Math.round(r * lumScale), 16, 255),
            clamp(Math.round(g * lumScale), 16, 255),
            clamp(Math.round(b * lumScale), 16, 255),
        ];
    }

    function extractBannerDominantColor(bannerUrl) {
        const reqId = ++bannerColorReqId;
        if (!bannerUrl) {
            visualFx.setTimelineColor(255, 255, 255);
            return;
        }

        const img = new Image();
        img.crossOrigin = 'anonymous';
        img.onload = () => {
            if (reqId !== bannerColorReqId) return;
            try {
                const canvas = document.createElement('canvas');
                canvas.width = 48;
                canvas.height = 27;
                const ctx = canvas.getContext('2d', { willReadFrequently: true });
                if (!ctx) return;
                ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
                const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
                const rgb = computeDominantColorFromPixels(data);
                visualFx.setTimelineColor(rgb[0], rgb[1], rgb[2]);
            } catch (_) {
                visualFx.setTimelineColor(255, 255, 255);
            }
        };
        img.onerror = () => {
            if (reqId !== bannerColorReqId) return;
            visualFx.setTimelineColor(255, 255, 255);
        };
        img.src = bannerUrl;
    }

    function updateAboutCard(movie) {
        if (!movie) return;
        const infoUrl = `information.html?id=${encodeURIComponent(movie.id || movie.pnr)}`;
        dom.btnAbout.href = infoUrl;

        const bannerRaw = movie.banner_desktop_url || movie.banner || movie.poster_url || movie.banner_mobile_url || movie.mobile_poster;
        const bannerUrl = resolveUrl(bannerRaw) || DEFAULT_BANNER;
        extractBannerDominantColor(bannerUrl);
        if (dom.aboutThumbImg) {
            dom.aboutThumbImg.src = bannerUrl;
            dom.aboutThumbImg.alt = movie.title || 'О фильме';
            dom.aboutThumbImg.onerror = () => {
                dom.aboutThumbImg.onerror = null;
                dom.aboutThumbImg.src = DEFAULT_BANNER;
            };
        }
    }

    function updateMediaSession(movie) {
        if (!('mediaSession' in navigator) || !movie) return;
        try {
            const artworkSrc = resolveUrl(movie.poster_url || movie.banner_desktop_url || movie.banner);
            navigator.mediaSession.metadata = new MediaMetadata({
                title: state.currentEpisode
                    ? `${movie.title} — ${state.currentEpisode.episode} серия`
                    : (state.isTrailer ? `${movie.title} (Трейлер)` : movie.title),
                artist: 'BOCHFLIX',
                artwork: artworkSrc ? [{ src: artworkSrc }] : [],
            });
            navigator.mediaSession.setActionHandler('play', () => dom.video.play().catch(() => { }));
            navigator.mediaSession.setActionHandler('pause', () => dom.video.pause());
            navigator.mediaSession.setActionHandler('seekbackward', () => seekBy(-SEEK_STEP, false));
            navigator.mediaSession.setActionHandler('seekforward', () => seekBy(SEEK_STEP, false));
        } catch (_) { }
    }

    let activeMetadataHandler = null;

    function loadVideoStream(url, autoPlay = true, resumeSec = 0, trackOpts = {}) {
        state.streamUrl = url;
        state.corsRetried = false;
        state.canReadPixels = true;
        dom.errorOverlay.classList.remove('is-visible');
        dom.buffering.classList.add('is-visible');

        if (window.BochflixProgressTracker && typeof window.BochflixProgressTracker.stop === 'function') {
            window.BochflixProgressTracker.stop();
        }
        if (typeof state.detachRecTrailer === 'function') {
            state.detachRecTrailer();
            state.detachRecTrailer = null;
        }
        if (window.BochflixRecTracker && typeof window.BochflixRecTracker.detachPlayer === 'function') {
            window.BochflixRecTracker.detachPlayer({ flush: false });
        }

        if (activeMetadataHandler) {
            dom.video.removeEventListener('loadedmetadata', activeMetadataHandler);
            activeMetadataHandler = null;
        }

        const onLoaded = () => {
            activeMetadataHandler = null;
            dom.buffering.classList.remove('is-visible');
            if (resumeSec >= 1 && Number.isFinite(dom.video.duration) && dom.video.duration > 1 && resumeSec < dom.video.duration - 1) {
                dom.video.currentTime = Math.min(resumeSec, Math.max(0, dom.video.duration - 1));
            }
            updateTimelineUI();
            visualFx.forceSample();
            if (autoPlay) {
                dom.video.play().catch(() => {
                    syncPlayStateUI();
                });
            }
        };

        activeMetadataHandler = onLoaded;
        dom.video.addEventListener('loadedmetadata', onLoaded, { once: true });
        dom.video.crossOrigin = 'anonymous';
        if (window.BochflixAuth && typeof window.BochflixAuth.guardVideoSource === 'function') {
            let blockedAsGuest = false;
            window.BochflixAuth.guardVideoSource(dom.video, url, {
                isTrailer: state.isTrailer,
                autoPlay,
                resumeSec,
                onAuthorized: () => {
                    previewController.setSource(url);
                    if (
                        !state.isTrailer
                        && state.movie
                        && state.movie.id
                        && window.BochflixProgressTracker
                        && typeof window.BochflixProgressTracker.attach === 'function'
                    ) {
                        window.BochflixProgressTracker.attach(dom.video, {
                            movieId: Number(state.movie.id),
                            season: state.currentEpisode ? Number(state.currentEpisode.season) : null,
                            episode: state.currentEpisode ? Number(state.currentEpisode.episode) : null,
                            isTrailer: false,
                            hasExplicitTimeParam: Boolean(resumeSec > 0),
                            autoResumeOnAuthReturn: blockedAsGuest,
                            skipInitialFetch: Boolean(trackOpts.skipInitialProgressFetch),
                        });
                    }
                    if (state.movie && (state.movie.id || state.movie.pnr) && window.BochflixRecTracker) {
                        if (state.isTrailer && typeof window.BochflixRecTracker.attachTrailer === 'function') {
                            state.detachRecTrailer = window.BochflixRecTracker.attachTrailer(dom.video, {
                                id: state.movie.id,
                                pnr: state.movie.pnr,
                            });
                        } else if (!state.isTrailer && typeof window.BochflixRecTracker.attachPlayer === 'function') {
                            window.BochflixRecTracker.attachPlayer(dom.video, {
                                movieId: Number(state.movie.id),
                                durationSec: state.movie.duration_sec,
                                initialPosition: resumeSec,
                                initialFinished: false,
                                isTrailer: false,
                            });
                        }
                    }
                },
            }).then((allowed) => {
                if (!allowed) {
                    blockedAsGuest = true;
                    dom.buffering.classList.remove('is-visible');
                }
            });
        } else {
            dom.video.src = url;
            dom.video.load();
            previewController.setSource(url);
        }
        updateMediaSession(state.movie);
    }

    function applyMovieToPlayer(movie, ctx) {
        state.movie = movie;
        state.episodes = Array.isArray(movie.episodes) ? movie.episodes : [];
        state.currentEpisode = null;
        state.isTrailer = Boolean(ctx.isTrailer && (movie.trailer || movie.trailer_url));

        document.title = `${movie.title} — BOCHFLIX`;
        renderLogo(dom.logoContainer, movie, 'player-logo-img', 'player-logo-text');
        updateAboutCard(movie);
        updateFavoriteUI();

        let streamUrl = '';
        let resumeTime = Number.isFinite(ctx.startSec) && ctx.startSec > 0 ? ctx.startSec : 0;

        if (ctx.rawSrc && !ctx.isTrailer && !movie.is_series) {
            streamUrl = resolveUrl(ctx.rawSrc);
            state.progressKey = movie.pnr || streamUrl;
            dom.subtitleBadge.style.display = 'none';
            dom.miniTitle.textContent = movie.title || 'BOCHFLIX';
            renderEpisodesList();
        } else if (state.isTrailer) {
            streamUrl = resolveUrl(movie.trailer || movie.trailer_url);
            state.progressKey = `${movie.pnr}_trailer`;
            dom.subtitleBadge.textContent = 'Трейлер';
            dom.subtitleBadge.style.display = 'inline-block';
            dom.miniTitle.textContent = `${movie.title} · Трейлер`;
            renderEpisodesList();
        } else if (movie.is_series && state.episodes.length > 0) {
            let chosen = null;
            if (Number.isFinite(ctx.season) && Number.isFinite(ctx.episode)) {
                chosen = state.episodes.find((e) => e.season === ctx.season && e.episode === ctx.episode);
            } else if (Number.isFinite(ctx.episode)) {
                chosen = state.episodes.find((e) => e.episode === ctx.episode);
            }
            if (!chosen) chosen = state.episodes[0];

            state.currentEpisode = chosen;
            state.progressKey = `${movie.pnr}_s${chosen.season}e${chosen.episode}`;
            const multiSeason = new Set(state.episodes.map((e) => e.season)).size > 1;
            const prefix = multiSeason ? `${chosen.season} сезон · ${chosen.episode} серия` : `${chosen.episode} серия`;
            dom.subtitleBadge.textContent = chosen.title ? `${prefix} — ${chosen.title}` : prefix;
            dom.subtitleBadge.style.display = 'inline-block';
            dom.miniTitle.textContent = `${movie.title} · ${prefix}`;
            streamUrl = resolveUrl(
                chosen.video_url ||
                `/movie/video/${movie.pnr}_s${String(chosen.season).padStart(2, '0')}e${String(chosen.episode).padStart(2, '0')}.mp4`
            );
            renderEpisodesList();
        } else {
            state.progressKey = movie.pnr || String(movie.id);
            streamUrl = resolveUrl(movie.movie_page_url || `/movie/video/${movie.pnr}.mp4`);
            dom.subtitleBadge.style.display = 'none';
            dom.miniTitle.textContent = movie.title || 'BOCHFLIX';
            renderEpisodesList();
        }

        loadVideoStream(streamUrl, true, resumeTime);
    }

    // ==========================================================================
    // 13. ИНИЦИАЛИЗАЦИЯ И СОБЫТИЯ
    // ==========================================================================

    function setupButtonsAndEvents() {
        // Ambient Mode строго выключен по умолчанию
        state.ambientEnabled = false;
        updateAmbientUI();

        dom.btnBack.addEventListener('click', (e) => {
            e.preventDefault();
            saveWatchProgress(true);
            if (window.history.length > 1) {
                window.history.back();
            } else if (state.movie) {
                window.location.href = `information.html?id=${encodeURIComponent(state.movie.id || state.movie.pnr)}`;
            } else {
                window.location.href = 'index.html';
            }
        });

        dom.btnAbout.addEventListener('click', () => {
            saveWatchProgress(true);
        });

        if (dom.brandLogoLink) {
            dom.brandLogoLink.addEventListener('click', () => {
                saveWatchProgress(true);
            });
        }

        dom.btnPlayCenter.addEventListener('click', (e) => {
            e.stopPropagation();
            togglePlayPause();
        });
        dom.btnMiniPlay.addEventListener('click', (e) => {
            e.stopPropagation();
            togglePlayPause();
        });
        dom.btnSeekBack.addEventListener('click', (e) => {
            e.stopPropagation();
            seekBy(-SEEK_STEP, true);
            showHud(true);
        });
        dom.btnSeekFwd.addEventListener('click', (e) => {
            e.stopPropagation();
            seekBy(SEEK_STEP, true);
            showHud(true);
        });

        dom.btnFavorite.addEventListener('click', (e) => {
            e.stopPropagation();
            toggleFavorite();
            showHud(true);
        });
        if (dom.btnWatchLater) {
            dom.btnWatchLater.addEventListener('click', (e) => {
                e.stopPropagation();
                toggleWatchLater();
                showHud(true);
            });
        }
        document.addEventListener('bochflix:user-lists-updated', updateFavoriteUI);
        dom.btnAmbient.addEventListener('click', (e) => {
            e.stopPropagation();
            toggleAmbientMode();
            showHud(true);
        });

        dom.btnEpisodes.addEventListener('click', (e) => {
            e.stopPropagation();
            const opening = !dom.episodesDrawer.classList.contains('is-open');
            closeAllPopovers(opening ? 'episodes' : null);
            dom.episodesDrawer.classList.toggle('is-open', opening);
            dom.episodesDrawer.setAttribute('aria-hidden', String(!opening));
            dom.body.classList.toggle('is-episodes-open', opening);
            showHud(!opening);
        });
        dom.btnEpisodesClose.addEventListener('click', (e) => {
            e.stopPropagation();
            closeAllPopovers();
            showHud(true);
        });

        dom.btnNextEpNow.addEventListener('click', () => {
            const nextEp = getNextEpisode();
            cancelNextEpisodeCountdown();
            if (nextEp) selectEpisode(nextEp, true);
        });
        dom.btnNextEpCancel.addEventListener('click', cancelNextEpisodeCountdown);

        dom.btnFullscreen.addEventListener('click', (e) => {
            e.stopPropagation();
            toggleFullscreen();
        });
        document.addEventListener('fullscreenchange', syncFullscreenUI);
        document.addEventListener('webkitfullscreenchange', syncFullscreenUI);

        // PiP: сворачивает плеер и возвращает на предыдущую страницу с плавающим окном
        dom.btnPip.addEventListener('click', (e) => {
            e.stopPropagation();
            setMiniPlayerMode(!state.isMiniPlayer);
        });
        dom.btnMiniExpand.addEventListener('click', (e) => {
            e.stopPropagation();
            setMiniPlayerMode(false);
        });
        dom.btnMiniClose.addEventListener('click', (e) => {
            e.stopPropagation();
            closeMiniPlayerToCurrentPage();
        });
        dom.btnMiniNativePip.addEventListener('click', (e) => {
            e.stopPropagation();
            toggleNativePictureInPicture();
        });

        dom.video.addEventListener('play', () => {
            syncPlayStateUI();
            visualFx.start();
        });
        dom.video.addEventListener('playing', () => {
            dom.buffering.classList.remove('is-visible');
            syncPlayStateUI();
            visualFx.start();
        });
        dom.video.addEventListener('pause', () => {
            syncPlayStateUI();
            saveWatchProgress(true);
        });
        dom.video.addEventListener('waiting', () => {
            dom.buffering.classList.add('is-visible');
        });
        dom.video.addEventListener('canplay', () => {
            dom.buffering.classList.remove('is-visible');
        });
        dom.video.addEventListener('timeupdate', () => {
            if (!state.isScrubbingTimeline) {
                updateTimelineUI();
            }
            saveWatchProgress(false);
        });
        dom.video.addEventListener('progress', () => {
            if (!state.isScrubbingTimeline) {
                updateTimelineUI();
            }
        });
        dom.video.addEventListener('seeked', () => {
            visualFx.forceSample();
        });
        dom.video.addEventListener('ended', () => {
            syncPlayStateUI();
            saveWatchProgress(true);
            if (state.movie && state.movie.is_series) {
                startNextEpisodeCountdown();
            }
        });

        dom.video.addEventListener('error', () => {
            dom.buffering.classList.remove('is-visible');
            const isAuthed = Boolean(window.BochflixAuth && window.BochflixAuth.isAuthenticated());
            if (
                (state.isTrailer || isAuthed)
                && dom.video.hasAttribute('crossorigin')
                && !state.corsRetried
                && state.streamUrl
            ) {
                state.corsRetried = true;
                state.canReadPixels = false;
                dom.video.removeAttribute('crossorigin');
                dom.video.src = state.streamUrl;
                dom.video.load();
                dom.video.play().catch(() => { });
                return;
            }
            dom.errorTitle.textContent = 'Ошибка воспроизведения видео';
            dom.errorDesc.textContent = 'Видеофайл недоступен или соединение с сервером прервано.';
            dom.errorOverlay.classList.add('is-visible');
        });

        let wasStoppedByAuth = false;
        document.addEventListener('bochflix:video-auth-stopped', () => {
            wasStoppedByAuth = true;
            dom.buffering.classList.remove('is-visible');
            syncPlayStateUI();
        });
        document.addEventListener('bochflix:auth-change', (e) => {
            if (
                wasStoppedByAuth
                && e && e.detail && e.detail.authenticated
                && !state.isTrailer && state.movie && state.movie.id
                && window.BochflixProgressTracker
            ) {
                wasStoppedByAuth = false;
                window.BochflixProgressTracker.attach(dom.video, {
                    movieId: Number(state.movie.id),
                    season: state.currentEpisode ? Number(state.currentEpisode.season) : null,
                    episode: state.currentEpisode ? Number(state.currentEpisode.episode) : null,
                    isTrailer: false,
                    skipInitialFetch: true,
                    hasExplicitTimeParam: true,
                });
                if (window.BochflixRecTracker && typeof window.BochflixRecTracker.attachPlayer === 'function') {
                    window.BochflixRecTracker.attachPlayer(dom.video, {
                        movieId: Number(state.movie.id),
                        durationSec: state.movie.duration_sec,
                        initialPosition: Number(dom.video.currentTime) || 0,
                        initialFinished: false,
                        isTrailer: false,
                    });
                }
            }
        });

        let lastRetryClickAt = 0;
        dom.btnErrorRetry.addEventListener('click', () => {
            const now = Date.now();
            if (now - lastRetryClickAt < 1500) return;
            lastRetryClickAt = now;
            if (state.streamUrl) {
                if (!state.isTrailer && window.BochflixAuth && !window.BochflixAuth.isAuthenticated()) {
                    window.BochflixAuth.requireAuth(() => loadVideoStream(state.streamUrl, true), { mode: 'login' });
                    return;
                }
                loadVideoStream(state.streamUrl, true);
            } else {
                init();
            }
        });

        document.addEventListener('click', (e) => {
            if (
                !e.target.closest('#volume-control') &&
                !e.target.closest('#speed-control') &&
                !e.target.closest('#episodes-drawer') &&
                !e.target.closest('#btn-episodes')
            ) {
                closeAllPopovers();
            }
        });

        window.addEventListener('beforeunload', () => saveWatchProgress(true));
    }

    function pickResumeEpisodeFromProgress(progressData, episodes) {
        if (!progressData || !Array.isArray(episodes) || episodes.length === 0) return null;
        const matchEpisode = (s, ep) => episodes.find(
            (item) => Number(item.season) === Number(s) && Number(item.episode) === Number(ep)
        );
        const candidates = [];
        if (Array.isArray(progressData.episodes) && progressData.episodes.length > 0) {
            for (const row of progressData.episodes) {
                if (!row || row.finished) continue;
                const pos = Math.floor(Number(row.position));
                if (!Number.isFinite(pos) || pos <= 0) continue;
                const s = Number(row.season);
                const ep = Number(row.episode);
                const episodeObj = matchEpisode(s, ep);
                if (!episodeObj) continue;
                candidates.push({
                    episodeObj,
                    position: pos,
                    updated_at: String(row.updated_at || ''),
                });
            }
        } else if (!progressData.finished && Number(progressData.position) > 0) {
            const s = Number(progressData.season);
            const ep = Number(progressData.episode);
            const episodeObj = (Number.isInteger(s) && s >= 1 && Number.isInteger(ep) && ep >= 1)
                ? matchEpisode(s, ep)
                : null;
            if (episodeObj) {
                candidates.push({
                    episodeObj,
                    position: Math.floor(Number(progressData.position)),
                    updated_at: String(progressData.updated_at || ''),
                });
            }
        }
        if (candidates.length === 0) return null;
        candidates.sort((a, b) => {
            const tsCmp = b.updated_at.localeCompare(a.updated_at);
            if (tsCmp !== 0) return tsCmp;
            const sCmp = Number(b.episodeObj.season) - Number(a.episodeObj.season);
            if (sCmp !== 0) return sCmp;
            return Number(b.episodeObj.episode) - Number(a.episodeObj.episode);
        });
        return { episodeObj: candidates[0].episodeObj, position: candidates[0].position };
    }

    async function init() {
        setupVolumeControls();
        setupSpeedControls();
        setupTimeline();
        setupMiniPlayerDrag();
        setupPipFrameWatcher();
        setupGesturesAndShortcuts();
        setupButtonsAndEvents();
        visualFx.start();

        const ctx = parseQueryContext();
        dom.buffering.classList.add('is-visible');

        try {
            const movie = await fetchMovieRecord(ctx.id);
            if (
                movie
                && movie.is_series
                && !ctx.isTrailer
                && Array.isArray(movie.episodes)
                && movie.episodes.length > 0
                && !Number.isFinite(ctx.season)
                && !Number.isFinite(ctx.episode)
            ) {
                try {
                    if (window.BochflixAuth && typeof window.BochflixAuth.init === 'function') {
                        await window.BochflixAuth.init();
                    }
                    if (window.BochflixAuth && window.BochflixAuth.isAuthenticated()) {
                        const progRes = await window.BochflixAuth.apiFetch(
                            `/api/user/progress/${encodeURIComponent(movie.id)}`,
                            { method: 'GET', headers: { Accept: 'application/json' } }
                        );
                        if (progRes && progRes.ok) {
                            const progData = await progRes.json().catch(() => null);
                            const resolved = pickResumeEpisodeFromProgress(progData, movie.episodes);
                            if (resolved) {
                                ctx.season = Number(resolved.episodeObj.season);
                                ctx.episode = Number(resolved.episodeObj.episode);
                                if (!Number.isFinite(ctx.startSec) || ctx.startSec <= 0) {
                                    ctx.startSec = resolved.position;
                                }
                                try {
                                    const url = new URL(window.location.href);
                                    url.searchParams.set('id', movie.id || movie.pnr);
                                    url.searchParams.set('season', String(ctx.season));
                                    url.searchParams.set('episode', String(ctx.episode));
                                    history.replaceState({}, '', url.toString());
                                } catch (_) {}
                            }
                        }
                    }
                } catch (_) {}
            }
            applyMovieToPlayer(movie, ctx);
        } catch (err) {
            console.warn('[Player] Ошибка загрузки фильма:', err);
            dom.buffering.classList.remove('is-visible');
            if (ctx.rawSrc) {
                const fallbackTitle = ctx.rawSrc.split('/').pop() || 'Видео';
                const synthetic = {
                    id: '',
                    pnr: '',
                    title: fallbackTitle,
                    description: '',
                    poster_url: '',
                    banner: DEFAULT_BANNER,
                    movie_page_url: ctx.rawSrc,
                    is_series: false,
                };
                applyMovieToPlayer(synthetic, ctx);
            } else {
                dom.errorTitle.textContent = err.status === 404 ? 'Фильм не найден' : 'Нет связи с сервером';
                dom.errorDesc.textContent = 'Проверьте корректность ссылки или подключение к серверу Bochflix.';
                dom.errorOverlay.classList.add('is-visible');
            }
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();

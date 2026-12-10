(() => {
    'use strict';

    // ==========================================================================
    // КОНФИГУРАЦИЯ API И ХЕЛПЕРЫ СЕТИ / АВТОРИЗАЦИИ
    // ==========================================================================
    const ASIDE_COLLAPSED_KEY = 'bochflix_aside_collapsed';
    const SHORTS_AUDIO_PREF_KEY = 'bochflix_shorts_audio_v2';
    const SHORTS_FEED_CACHE_KEY = 'bochflix_shorts_feed_cache_v1';
    const FEED_CACHE_TTL_MS = 120000;
    const DEFAULT_POSTER_URL = '../IMAGES/error_items/error_items-img/bochflix-test-img-2.jpg';
    const FEED_PAGE_SIZE = 10;
    const FEED_PREFETCH_THRESHOLD = 3;
    const SHORT_HISTORY_TRACK_SEC = 1.0;
    const SHORT_VIEW_TRACK_SEC = 5;
    const SPEED_MIN = 0.25;
    const SPEED_MAX = 2.0;
    const SPEED_STEP = 0.25;
    const TOUCH_HOLD_MS = 320;
    const DOUBLE_TAP_MS = 280;
    const prefersReducedMotion = Boolean(
        window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
    );

    const clamp = (val, min, max) => Math.max(min, Math.min(max, val));

    function escapeHtml(raw) {
        return String(raw == null ? '' : raw)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function getApiBaseUrl() {
        if (window.BOCHFLIX_API_URL) {
            return String(window.BOCHFLIX_API_URL).replace(/\/+$/, '');
        }
        if (window.location && window.location.protocol && /^https?:/i.test(window.location.protocol)) {
            if (['8080', '80', '443', '8000', ''].includes(String(window.location.port || ''))) {
                return '';
            }
            const hostname = window.location.hostname || '127.0.0.1';
            return `http://${hostname}:8000`;
        }
        return 'http://127.0.0.1:8000';
    }

    function buildApiUrl(path) {
        if (/^https?:\/\//i.test(path)) return path;
        const clean = path.startsWith('/') ? path : `/${path}`;
        const base = getApiBaseUrl();
        return base ? `${base}${clean}` : clean;
    }

    function resolveMediaUrl(url) {
        if (!url) return '';
        if (/^(https?:)?\/\//i.test(url) || url.startsWith('data:') || url.startsWith('..')) {
            return url;
        }
        return buildApiUrl(url);
    }

    function isAuthenticated() {
        return Boolean(
            window.BochflixAuth
            && typeof window.BochflixAuth.isAuthenticated === 'function'
            && window.BochflixAuth.isAuthenticated()
        );
    }

    async function waitForAuthInit() {
        if (!window.BochflixAuth || typeof window.BochflixAuth.initAuth !== 'function') {
            return;
        }
        try {
            await Promise.race([
                window.BochflixAuth.initAuth(),
                new Promise((resolve) => setTimeout(resolve, 2500)),
            ]);
        } catch (_) { }
    }

    async function apiFetch(path, options = {}) {
        const headers = Object.assign({ Accept: 'application/json' }, options.headers || {});
        const reqOpts = Object.assign({}, options, { headers });
        if (window.BochflixAuth && typeof window.BochflixAuth.apiFetch === 'function') {
            return window.BochflixAuth.apiFetch(path, reqOpts);
        }
        return window.fetch(buildApiUrl(path), Object.assign({ credentials: 'include' }, reqOpts));
    }

    function mapShortCard(card) {
        const likes = Math.max(0, Number(card.likes) || 0);
        const dislikes = Math.max(0, Number(card.dislikes) || 0);
        const myReaction = Number(card.my_reaction) || 0;
        const posterResolved = card.movie_poster_url ? resolveMediaUrl(card.movie_poster_url) : DEFAULT_POSTER_URL;
        return {
            id: Number(card.shorts_id),
            movieId: Number(card.movie_id),
            moviePnr: card.movie_pnr ? String(card.movie_pnr).trim().toUpperCase() : '',
            movieTitle: String(card.movie_title || 'Фильм'),
            posterUrl: posterResolved || DEFAULT_POSTER_URL,
            description: typeof card.description === 'string' ? card.description.trim() : '',
            videoUrl: resolveMediaUrl(card.video_url),
            likes,
            dislikes,
            moviePoints: Number(card.movie_points) || 0,
            myReaction,
            liked: myReaction === 1,
            saved: Boolean(card.is_saved),
        };
    }

    function normalizeShareUrl(rawUrl, fallbackId) {
        const candidate = String(rawUrl || '').trim();
        if (candidate) {
            try {
                if (/^https?:\/\//i.test(candidate)) {
                    return candidate;
                }
                if (window.location && window.location.origin && /^https?:/i.test(window.location.origin)) {
                    return new URL(candidate, window.location.origin).href;
                }
                return candidate;
            } catch (_) { }
        }
        try {
            return new URL(`/shorts.html?id=${encodeURIComponent(fallbackId)}`, window.location.origin).href;
        } catch (_) {
            return `/shorts.html?id=${encodeURIComponent(fallbackId)}`;
        }
    }

    function formatTime(sec) {
        if (!Number.isFinite(sec) || sec < 0) return '00:00';
        const total = Math.floor(sec);
        const mins = Math.floor(total / 60);
        const secs = total % 60;
        return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
    }

    function formatLikes(num) {
        if (num >= 1000000) return `${(num / 1000000).toFixed(1).replace('.0', '')}M`;
        if (num >= 1000) return `${(num / 1000).toFixed(1).replace('.0', '')}K`;
        return String(num);
    }

    function formatSpeedReadout(rate) {
        return `${rate.toFixed(2).replace('.', ',')}x`;
    }

    function getVolumeIconPath(volume, muted) {
        if (muted || volume <= 0.005) return '../IMAGES/icons/sound-0_icon.svg';
        if (volume <= 0.34) return '../IMAGES/icons/sound-1_icon.svg';
        if (volume <= 0.67) return '../IMAGES/icons/sound-2_icon.svg';
        return '../IMAGES/icons/sound-3_icon.svg';
    }

    // ==========================================================================
    // ГЛОБАЛЬНОЕ СОСТОЯНИЕ И ССЫЛКИ НА DOM
    // ==========================================================================
    const wrapper = document.querySelector('.wrapper');
    const feedEl = document.getElementById('shorts-feed');
    const btnPrev = document.getElementById('btn-short-prev');
    const btnNext = document.getElementById('btn-short-next');
    const speed2xPill = document.getElementById('shorts-speed-2x-pill');
    const speed2xText = document.getElementById('shorts-speed-2x-text');
    const toastEl = document.getElementById('shorts-toast');

    const speedModalEl = document.getElementById('shorts-speed-modal');
    const btnSpeedModalClose = document.getElementById('btn-speed-modal-close');
    const btnSpeedDec = document.getElementById('btn-speed-dec');
    const btnSpeedInc = document.getElementById('btn-speed-inc');
    const btnSpeedReset = document.getElementById('btn-speed-reset');
    const speedTrack = document.getElementById('speed-slider-track');
    const speedFill = document.getElementById('speed-slider-fill');
    const speedThumb = document.getElementById('speed-slider-thumb');
    const speedPresets = Array.from(document.querySelectorAll('#speed-presets .speed-preset-btn'));

    const shareModalEl = document.getElementById('shorts-share-modal');
    const shareBgEl = document.getElementById('shorts-share-bg');
    const shareDotsSvg = document.getElementById('shorts-share-dots');
    const btnShareModalClose = document.getElementById('btn-share-modal-close');
    const shareUrlInput = document.getElementById('shorts-share-url-input');
    const shareGridEl = document.getElementById('shorts-share-grid');
    const btnShareCopy = document.getElementById('btn-share-copy');

    const mobileTimelineWrap = document.getElementById('shorts-mobile-timeline');
    const mobileTimelineTrack = document.getElementById('shorts-mobile-timeline-track');
    const mobileTimelineBuffered = document.getElementById('shorts-mobile-timeline-buffered');
    const mobileTimelinePlayed = document.getElementById('shorts-mobile-timeline-played');
    const mobileTimelineWavesCanvas = document.getElementById('shorts-mobile-timeline-waves');
    const mobileTimelineWavesCtx = mobileTimelineWavesCanvas ? mobileTimelineWavesCanvas.getContext('2d') : null;
    const mobileTimelineThumb = document.getElementById('shorts-mobile-timeline-thumb');
    const mobileTimelineTooltip = document.getElementById('shorts-mobile-timeline-tooltip');
    const mobileTimelineMedia = window.matchMedia ? window.matchMedia('(max-width: 767px)') : null;

    const MODAL_CLOSE_ANIM_MS = 350;

    function loadAudioPrefs() {
        try {
            const raw = localStorage.getItem(SHORTS_AUDIO_PREF_KEY);
            if (!raw) return { volume: 1.0, muted: false };
            const parsed = JSON.parse(raw);
            const volume = Number.isFinite(Number(parsed && parsed.volume))
                ? clamp(Number(parsed.volume), 0, 1)
                : 1.0;
            const muted = Boolean(parsed && parsed.muted) || volume <= 0.005;
            return { volume, muted };
        } catch (_) {
            return { volume: 1.0, muted: false };
        }
    }

    function saveAudioPrefs(volume, muted) {
        try {
            localStorage.setItem(SHORTS_AUDIO_PREF_KEY, JSON.stringify({
                volume: clamp(Number(volume) || 0, 0, 1),
                muted: Boolean(muted),
            }));
        } catch (_) { }
    }

    const initialAudioPrefs = loadAudioPrefs();

    const globalState = {
        activeIndex: 0,
        volume: initialAudioPrefs.volume,
        muted: initialAudioPrefs.muted, // По умолчанию звук включён; если пользователь выключил — сохраняется выключенным
        userManuallyMuted: initialAudioPrefs.muted,
        autoMutedByPolicy: false,
        playbackRate: 1.0,
        isSpeed2xHold: false,
        isSpeed2xLocked: false,
        isLandscapeBlocked: false,
    };

    const slides = [];
    const feedState = {
        seed: null,
        nextCursor: 0,
        hasMore: true,
        loading: false,
        movieIdFilter: null,
        initialShortId: null,
        loadedIds: new Set(),
        observer: null,
    };
    let hasActivatedInitialSlide = false;
    let suppressNextTapPauseUntil = 0;
    let toastTimer = null;
    let speedModalCloseTimer = null;
    let speedModalOpenRaf = null;
    let shareModalCloseTimer = null;
    let shareModalOpenRaf = null;
    let wavePhase = 0;
    let waveAmp = 0;
    let lastWaveTs = 0;
    let rafId = null;

    function isMobileTimelineVisible() {
        return Boolean(mobileTimelineWrap && mobileTimelineMedia && mobileTimelineMedia.matches);
    }

    function showToast(text) {
        if (!toastEl) return;
        toastEl.textContent = text;
        toastEl.classList.add('is-visible');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => {
            toastEl.classList.remove('is-visible');
        }, 1800);
    }

    // ==========================================================================
    // БЛОКИРОВКА ГОРИЗОНТАЛЬНОЙ ОРИЕНТАЦИИ (ТОЛЬКО ДЛЯ СМАРТФОНОВ)
    // ==========================================================================
    function setupOrientationLock() {
        const minScreenDim = Math.min(
            window.screen && window.screen.width ? window.screen.width : window.innerWidth,
            window.screen && window.screen.height ? window.screen.height : window.innerHeight
        );
        const isPhoneDevice = minScreenDim <= 540;
        if (!isPhoneDevice) return;

        document.body.classList.add('is-phone-device');

        const tryLockPortrait = () => {
            try {
                if (window.screen && window.screen.orientation && typeof window.screen.orientation.lock === 'function') {
                    const p = window.screen.orientation.lock('portrait');
                    if (p && typeof p.catch === 'function') {
                        p.catch(() => { });
                    }
                }
            } catch (_) { }
        };

        const syncLandscapeState = () => {
            const isLandscape = window.innerWidth > window.innerHeight && window.innerHeight <= 540;
            globalState.isLandscapeBlocked = isLandscape;
            document.body.classList.toggle('is-landscape-blocked', isLandscape);

            const active = slides[globalState.activeIndex];
            if (!active) return;
            if (isLandscape) {
                active.video.pause();
            } else {
                active.video.play().catch(() => { });
            }
        };

        tryLockPortrait();
        syncLandscapeState();

        window.addEventListener('resize', syncLandscapeState, { passive: true });
        window.addEventListener('orientationchange', () => {
            tryLockPortrait();
            setTimeout(syncLandscapeState, 60);
        }, { passive: true });

        // Повторная попытка блокировки на первом касании (если браузер требует user gesture)
        document.addEventListener('touchstart', tryLockPortrait, { once: true, passive: true });
    }

    // ==========================================================================
    // ЛОГИКА БОКОВОГО МЕНЮ (.aside) И МОБИЛЬНОЙ НАВИГАЦИИ
    // ==========================================================================
    let syncAsideAutoCollapse = () => { };

    function setupNavigation() {
        const asideEl = document.querySelector('.aside');
        const arrowAside = document.querySelector('.aside__top-arrow');
        const openAsideBtn = document.getElementById('btn-open-aside');
        const stageEl = document.getElementById('shorts-stage');

        let userManuallyOpenedOnOverlap = false;
        let prevOverlapping = false;

        const isSavedCollapsed = () => {
            try {
                return localStorage.getItem(ASIDE_COLLAPSED_KEY) === 'true';
            } catch (_) {
                return false;
            }
        };

        const isAsideOverlappingVideo = () => {
            if (window.innerWidth < 768) return false;
            const asideWidth = (asideEl && asideEl.offsetWidth) || 300;
            const active = slides[globalState.activeIndex];
            const frame = active && active.el ? active.el.querySelector('.short-video-frame') : null;
            let frameLeft = 0;
            if (frame) {
                const rect = frame.getBoundingClientRect();
                if (rect.width > 0) {
                    frameLeft = rect.left;
                } else {
                    const padY = window.innerWidth <= 1279 ? 28 : 36;
                    const frameH = Math.min(window.innerHeight - padY, 920);
                    const frameW = Math.min(frameH * 9 / 16, window.innerWidth - 170);
                    frameLeft = (window.innerWidth - frameW) / 2;
                }
            } else {
                const padY = window.innerWidth <= 1279 ? 28 : 36;
                const frameH = Math.min(window.innerHeight - padY, 920);
                const frameW = Math.min(frameH * 9 / 16, window.innerWidth - 170);
                frameLeft = (window.innerWidth - frameW) / 2;
            }
            return frameLeft < asideWidth + 12;
        };

        syncAsideAutoCollapse = () => {
            if (!wrapper || window.innerWidth < 768) return;
            const overlapping = isAsideOverlappingVideo();
            if (overlapping) {
                if (!prevOverlapping || !userManuallyOpenedOnOverlap) {
                    wrapper.classList.add('wrapper--aside-collapsed');
                    userManuallyOpenedOnOverlap = false;
                }
            } else if (prevOverlapping) {
                userManuallyOpenedOnOverlap = false;
                if (!isSavedCollapsed()) {
                    wrapper.classList.remove('wrapper--aside-collapsed');
                }
            }
            prevOverlapping = overlapping;
        };

        if (wrapper && (isSavedCollapsed() || isAsideOverlappingVideo())) {
            wrapper.classList.add('wrapper--aside-collapsed');
        }
        prevOverlapping = isAsideOverlappingVideo();

        if (arrowAside && wrapper) {
            arrowAside.addEventListener('click', (e) => {
                e.preventDefault();
                userManuallyOpenedOnOverlap = false;
                wrapper.classList.add('wrapper--aside-collapsed');
                try {
                    localStorage.setItem(ASIDE_COLLAPSED_KEY, 'true');
                } catch (_) { }
            });
        }

        if (openAsideBtn && wrapper) {
            openAsideBtn.addEventListener('click', (e) => {
                e.preventDefault();
                wrapper.classList.remove('wrapper--aside-collapsed');
                if (isAsideOverlappingVideo()) {
                    userManuallyOpenedOnOverlap = true;
                } else {
                    userManuallyOpenedOnOverlap = false;
                    try {
                        localStorage.setItem(ASIDE_COLLAPSED_KEY, 'false');
                    } catch (_) { }
                }
            });
        }

        // Если на узком планшете пользователь временно открыл боковое меню поверх видео — клик по сцене сворачивает его обратно
        if (stageEl && wrapper) {
            stageEl.addEventListener('pointerdown', () => {
                if (userManuallyOpenedOnOverlap && !wrapper.classList.contains('wrapper--aside-collapsed')) {
                    userManuallyOpenedOnOverlap = false;
                    wrapper.classList.add('wrapper--aside-collapsed');
                }
            }, { passive: true });
        }

        window.addEventListener('resize', syncAsideAutoCollapse, { passive: true });
        window.addEventListener('orientationchange', () => setTimeout(syncAsideAutoCollapse, 80), { passive: true });

        // Пункты «Мой профиль» / «Профиль» намеренно не перехватываем — их обрабатывают auth-client.js и profile-modal.js
        const routeMap = {
            'Главная': 'index.html',
            'Новое & популярное': 'catalog.html?genre=popular',
            'Каталог': 'catalog.html',
            'Избранное': 'library.html#favorites',
            'Продолжить просмотр': 'library.html#continue',
            'Смотреть позже': 'library.html#watch-later',
        };

        const navigateTo = (dest) => {
            if (!dest) return;
            if (window.BochflixNav && typeof window.BochflixNav.go === 'function') {
                window.BochflixNav.go(dest);
            } else {
                window.location.href = dest;
            }
        };

        document.querySelectorAll('.aside-item, .aside-item--mobile').forEach((item) => {
            item.addEventListener('click', (e) => {
                const labelEl = item.querySelector('.aside__item-text, .aside__title--mobile');
                const label = labelEl ? labelEl.textContent.trim() : '';
                if (label === 'Кино-shorts' || label === 'Shorts') return;
                const dest = routeMap[label];
                if (dest) {
                    e.preventDefault();
                    navigateTo(dest);
                }
            });
        });
    }

    // ==========================================================================
    // ГЕНЕРАЦИЯ КАРТОЧЕК ШОРТОВ
    // ==========================================================================
    function createSlideElement(item, index) {
        const slide = document.createElement('article');
        slide.className = 'short-slide';
        slide.dataset.shortIndex = String(index);
        slide.dataset.shortId = String(item.id);

        const movieHref = item.moviePnr
            ? `information.html?pnr=${encodeURIComponent(item.moviePnr)}`
            : `information.html?id=${encodeURIComponent(item.movieId)}`;
        const safeVideoUrl = escapeHtml(item.videoUrl);
        const safePosterUrl = escapeHtml(item.posterUrl);
        const safeTitle = escapeHtml(item.movieTitle);
        const safeDesc = escapeHtml(item.description);
        const likeIconSrc = item.liked ? '../IMAGES/icons/Like_icon.svg' : '../IMAGES/icons/Like_icon_line.svg';
        const saveIconSrc = item.saved ? '../IMAGES/icons/favorites.svg' : '../IMAGES/icons/favorites_line.svg';

        slide.innerHTML = `
            <div class="short-unit">
                <div class="short-video-frame">
                    <video class="short-video" playsinline loop preload="none"
                        disablepictureinpicture disableremoteplayback x-webkit-airplay="deny"
                        data-src="${safeVideoUrl}"></video>

                    <div class="short-gesture-layer" aria-label="Управление видео жестами"></div>

                    <div class="short-play-flash" aria-hidden="true">
                        <img src="../IMAGES/icons/play_icon.svg" alt="" class="flash-play-icon">
                        <svg class="flash-pause-icon" viewBox="0 0 24 24" fill="currentColor" style="display: none;">
                            <rect x="4" y="2" width="5.5" height="20" rx="2.4" />
                            <rect x="14.5" y="2" width="5.5" height="20" rx="2.4" />
                        </svg>
                    </div>

                    <div class="short-hearts-layer" aria-hidden="true"></div>

                    <div class="short-top-bar">
                        <div class="volume-control">
                            <button type="button" class="glass-btn glass-btn--volume" title="Громкость / Без звука"
                                aria-label="Громкость" aria-expanded="false">
                                <img src="../IMAGES/icons/sound-3_icon.svg" alt="" class="btn-icon volume-icon-img">
                            </button>

                            <div class="volume-drawer" aria-hidden="true">
                                <div class="volume-percent">100%</div>
                                <div class="volume-slider-track" role="slider" aria-label="Уровень громкости"
                                    aria-valuemin="0" aria-valuemax="100" aria-valuenow="100" tabindex="0">
                                    <div class="volume-slider-fill"></div>
                                    <div class="volume-slider-thumb"></div>
                                </div>
                                <button type="button" class="volume-mute-mini" title="Без звука"
                                    aria-label="Отключить или включить звук">
                                    <img src="../IMAGES/icons/sound-0_icon.svg" alt="" class="btn-icon-sm volume-mute-mini-icon">
                                </button>
                            </div>
                        </div>
                    </div>

                    <div class="short-meta">
                        <a href="${movieHref}" class="short-movie-pill"
                            title="Перейти на страницу фильма">
                            <div class="short-movie-thumb">
                                <img src="${safePosterUrl}" alt="${safeTitle}" class="short-movie-thumb-img" loading="lazy">
                            </div>
                            <div class="short-movie-pill-text">
                                <span class="short-movie-pill-title">${safeTitle}</span>
                                <span class="short-movie-pill-cta">
                                    <img src="../IMAGES/icons/play_icon.svg" alt="" class="short-movie-pill-cta-icon">
                                    <span>Смотреть</span>
                                </span>
                            </div>
                        </a>
                        <p class="short-description">${safeDesc}</p>
                    </div>

                    <div class="short-timeline-wrap" title="Перемотка">
                        <div class="short-timeline-tooltip" aria-hidden="true">00:00</div>
                        <div class="short-timeline-track" role="slider" aria-label="Прогресс шорта"
                            aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" tabindex="0">
                            <div class="short-timeline-buffered"></div>
                            <div class="short-timeline-played"></div>
                            <canvas class="short-timeline-waves" aria-hidden="true"></canvas>
                            <div class="short-timeline-thumb"></div>
                        </div>
                    </div>
                </div>

                <button type="button" class="short-sound-hint" aria-label="Включить звук">
                    <img src="../IMAGES/icons/sound-3_icon.svg" alt="" class="short-sound-hint-icon">
                    <span>Включить звук</span>
                </button>

                <div class="short-actions">
                    <div class="short-action-item short-action-item--like">
                        <button type="button" class="short-action-btn short-action-btn--like${item.liked ? ' is-active' : ''}" title="Нравится"
                            aria-label="Поставить лайк" aria-pressed="${item.liked ? 'true' : 'false'}">
                            <img src="${likeIconSrc}" alt="" class="short-action-icon short-like-icon">
                        </button>
                        <span class="short-action-label short-like-count">${formatLikes(item.likes)}</span>
                    </div>

                    <div class="short-action-item short-action-item--save">
                        <button type="button" class="short-action-btn short-action-btn--save${item.saved ? ' is-active' : ''}" title="Избранное"
                            aria-label="Добавить в избранное" aria-pressed="${item.saved ? 'true' : 'false'}">
                            <img src="${saveIconSrc}" alt="" class="short-action-icon short-save-icon">
                        </button>
                        <span class="short-action-label">Избранное</span>
                    </div>

                    <div class="short-action-item short-action-item--share">
                        <button type="button" class="short-action-btn short-action-btn--share" title="Поделиться"
                            aria-label="Поделиться шортом">
                            <img src="../IMAGES/icons/share_icon.svg" alt="" class="short-action-icon">
                        </button>
                        <span class="short-action-label">Поделиться</span>
                    </div>

                    <div class="short-action-item short-action-item--speed">
                        <button type="button" class="short-action-btn short-action-btn--speed" title="Скорость"
                            aria-label="Скорость воспроизведения" aria-expanded="false">
                            <img src="../IMAGES/icons/speed_line.svg" alt="" class="short-action-icon short-speed-icon">
                            <span class="short-speed-badge">1x</span>
                        </button>
                        <span class="short-action-label">Скорость</span>
                    </div>
                </div>
            </div>
        `;

        const videoEl = slide.querySelector('.short-video');
        videoEl.defaultMuted = globalState.muted;
        videoEl.muted = globalState.muted;
        videoEl.volume = globalState.volume;
        videoEl.disablePictureInPicture = true;
        videoEl.disableRemotePlayback = true;

        return {
            index,
            data: { ...item },
            el: slide,
            video: videoEl,
            moviePill: slide.querySelector('.short-movie-pill'),
            gestureLayer: slide.querySelector('.short-gesture-layer'),
            playFlash: slide.querySelector('.short-play-flash'),
            flashPlayIcon: slide.querySelector('.flash-play-icon'),
            flashPauseIcon: slide.querySelector('.flash-pause-icon'),
            heartsLayer: slide.querySelector('.short-hearts-layer'),
            volumeControl: slide.querySelector('.volume-control'),
            btnVolume: slide.querySelector('.glass-btn--volume'),
            volumeIconImg: slide.querySelector('.volume-icon-img'),
            volumeDrawer: slide.querySelector('.volume-drawer'),
            volumePercent: slide.querySelector('.volume-percent'),
            volumeTrack: slide.querySelector('.volume-slider-track'),
            volumeFill: slide.querySelector('.volume-slider-fill'),
            volumeThumb: slide.querySelector('.volume-slider-thumb'),
            btnVolumeMute: slide.querySelector('.volume-mute-mini'),
            volumeMuteMiniIcon: slide.querySelector('.volume-mute-mini-icon'),
            soundHintBtn: slide.querySelector('.short-sound-hint'),
            timelineWrap: slide.querySelector('.short-timeline-wrap'),
            timelineTrack: slide.querySelector('.short-timeline-track'),
            timelineBuffered: slide.querySelector('.short-timeline-buffered'),
            timelinePlayed: slide.querySelector('.short-timeline-played'),
            timelineWavesCanvas: slide.querySelector('.short-timeline-waves'),
            timelineWavesCtx: slide.querySelector('.short-timeline-waves').getContext('2d'),
            timelineThumb: slide.querySelector('.short-timeline-thumb'),
            timelineTooltip: slide.querySelector('.short-timeline-tooltip'),
            btnLike: slide.querySelector('.short-action-btn--like'),
            likeIcon: slide.querySelector('.short-like-icon'),
            likeCount: slide.querySelector('.short-like-count'),
            btnSave: slide.querySelector('.short-action-btn--save'),
            saveIcon: slide.querySelector('.short-save-icon'),
            btnShare: slide.querySelector('.short-action-btn--share'),
            btnSpeed: slide.querySelector('.short-action-btn--speed'),
            speedIcon: slide.querySelector('.short-speed-icon'),
            speedBadge: slide.querySelector('.short-speed-badge'),
            timelineRatio: 0,
            bufferedRatio: 0,
            isScrubbing: false,
            pendingResetToStart: false,
            userPaused: false,
            srcAttached: false,
            likeInFlight: false,
            saveInFlight: false,
            recLastTime: null,
            recWatchedSec: 0,
            recViewSent: false,
            historyRecorded: false,
        };
    }

    // ==========================================================================
    // ГРОМКОСТЬ, МОДАЛКА СКОРОСТИ И ИНДИКАТОР 2X
    // ==========================================================================
    function syncAutoMutedClass() {
        document.body.classList.toggle(
            'is-auto-muted',
            Boolean(globalState.autoMutedByPolicy && !globalState.userManuallyMuted)
        );
    }

    function closeVolumePopovers(exceptSlide = null) {
        slides.forEach((s) => {
            if (s !== exceptSlide) {
                s.volumeControl.classList.remove('is-open');
                s.btnVolume.setAttribute('aria-expanded', 'false');
                s.volumeDrawer.setAttribute('aria-hidden', 'true');
            }
        });
    }

    function syncVolumeUIAll() {
        const effVol = globalState.muted ? 0 : globalState.volume;
        const pct = Math.round(effVol * 100);
        const iconPath = getVolumeIconPath(globalState.volume, globalState.muted);
        const miniPath = (globalState.muted || globalState.volume <= 0.005)
            ? '../IMAGES/icons/sound-3_icon.svg'
            : '../IMAGES/icons/sound-0_icon.svg';

        syncAutoMutedClass();

        slides.forEach((s) => {
            s.video.volume = globalState.volume;
            s.video.muted = globalState.muted;
            s.volumeIconImg.src = iconPath;
            s.volumePercent.textContent = `${pct}%`;
            s.volumeFill.style.height = `${pct}%`;
            s.volumeThumb.style.bottom = `${pct}%`;
            s.volumeTrack.setAttribute('aria-valuenow', String(pct));
            s.volumeMuteMiniIcon.src = miniPath;
        });
    }

    function setGlobalVolume(nextVal) {
        const clamped = clamp(nextVal, 0, 1);
        globalState.volume = clamped;
        globalState.muted = clamped <= 0.005;
        globalState.userManuallyMuted = globalState.muted;
        globalState.autoMutedByPolicy = false;
        saveAudioPrefs(globalState.volume, globalState.muted);
        syncVolumeUIAll();
    }

    function toggleGlobalMute() {
        globalState.autoMutedByPolicy = false;
        if (globalState.muted || globalState.volume <= 0.005) {
            if (globalState.volume <= 0.05) globalState.volume = 0.7;
            globalState.muted = false;
            globalState.userManuallyMuted = false;
        } else {
            globalState.muted = true;
            globalState.userManuallyMuted = true;
        }
        saveAudioPrefs(globalState.volume, globalState.muted);
        syncVolumeUIAll();
    }

    function restoreAudioAfterGesture(fromVideoSurface = false) {
        if (!globalState.autoMutedByPolicy || globalState.userManuallyMuted) return false;
        globalState.autoMutedByPolicy = false;
        globalState.muted = false;
        if (globalState.volume <= 0.05) {
            globalState.volume = 1.0;
        }
        if (fromVideoSurface) {
            // Первый тап по видео при авто-глушении браузером только включает звук и не ставит паузу
            suppressNextTapPauseUntil = Date.now() + 500;
        }
        syncVolumeUIAll();
        const active = slides[globalState.activeIndex];
        if (active && !globalState.isLandscapeBlocked && !active.userPaused) {
            active.video.muted = false;
            active.video.volume = globalState.volume;
            const playRes = active.video.play();
            if (playRes && typeof playRes.catch === 'function') {
                playRes.catch((err) => {
                    // Если жест не был засчитан браузером для звука — возвращаем подсказку
                    if (!err || err.name === 'NotAllowedError') {
                        if (!globalState.userManuallyMuted) {
                            globalState.autoMutedByPolicy = true;
                            globalState.muted = true;
                            syncVolumeUIAll();
                            active.video.play().catch(() => { });
                        }
                    }
                });
            }
        }
        return true;
    }

    function isSpeedModalOpen() {
        return Boolean(
            speedModalEl &&
            !speedModalEl.hidden &&
            (speedModalEl.classList.contains('is-open') || speedModalOpenRaf !== null)
        );
    }

    function openSpeedModal() {
        if (!speedModalEl) return;
        closeVolumePopovers();
        closeShareModal(true);

        clearTimeout(speedModalCloseTimer);
        speedModalCloseTimer = null;
        if (speedModalOpenRaf !== null) {
            cancelAnimationFrame(speedModalOpenRaf);
            speedModalOpenRaf = null;
        }

        speedModalEl.hidden = false;
        speedModalEl.setAttribute('aria-hidden', 'false');
        void speedModalEl.offsetHeight;

        if (prefersReducedMotion) {
            speedModalEl.classList.add('is-open');
            syncSpeedUIAll();
            return;
        }

        speedModalOpenRaf = requestAnimationFrame(() => {
            speedModalOpenRaf = null;
            speedModalEl.classList.add('is-open');
            syncSpeedUIAll();
        });
        syncSpeedUIAll();
    }

    function closeSpeedModal(immediate = false) {
        if (!speedModalEl) return;
        if (speedModalOpenRaf !== null) {
            cancelAnimationFrame(speedModalOpenRaf);
            speedModalOpenRaf = null;
        }
        clearTimeout(speedModalCloseTimer);
        speedModalCloseTimer = null;

        speedModalEl.classList.remove('is-open');
        speedModalEl.setAttribute('aria-hidden', 'true');
        syncSpeedUIAll();

        if (immediate === true || prefersReducedMotion || speedModalEl.hidden) {
            speedModalEl.hidden = true;
            return;
        }

        speedModalCloseTimer = setTimeout(() => {
            speedModalCloseTimer = null;
            if (!speedModalEl.classList.contains('is-open')) {
                speedModalEl.hidden = true;
            }
        }, MODAL_CLOSE_ANIM_MS);
    }

    function updateSpeed2xPill() {
        const rate = globalState.playbackRate || 1;
        const active2x = globalState.isSpeed2xHold || globalState.isSpeed2xLocked || Math.abs(rate - 2.0) < 0.015;
        const hideOverlayUi = Boolean(globalState.isSpeed2xHold || globalState.isSpeed2xLocked);
        document.body.classList.toggle('is-speed-2x', active2x);
        document.body.classList.toggle('is-speed-2x-clean', hideOverlayUi);
        if (!speed2xText) return;
        if (globalState.isSpeed2xLocked) {
            speed2xText.textContent = 'Скорость 2x · Закреплено';
        } else if (globalState.isSpeed2xHold) {
            speed2xText.textContent = 'Скорость 2x · Вниз — закрепить';
        } else {
            speed2xText.textContent = 'Скорость 2x';
        }
    }

    function syncSpeedUIAll() {
        const rate = globalState.playbackRate || 1;
        const pct = ((rate - SPEED_MIN) / (SPEED_MAX - SPEED_MIN)) * 100;
        const isCustom = Math.abs(rate - 1.0) > 0.01;
        const modalOpen = isSpeedModalOpen();

        if (btnSpeedReset) btnSpeedReset.textContent = formatSpeedReadout(rate);
        if (speedFill) speedFill.style.width = `${clamp(pct, 0, 100)}%`;
        if (speedThumb) speedThumb.style.left = `${clamp(pct, 0, 100)}%`;
        if (speedTrack) speedTrack.setAttribute('aria-valuenow', rate.toFixed(2));
        speedPresets.forEach((btn) => {
            const pRate = parseFloat(btn.dataset.speed);
            btn.classList.toggle('is-active', Math.abs(rate - pRate) < 0.015);
        });

        slides.forEach((s) => {
            s.video.playbackRate = rate;
            s.btnSpeed.setAttribute('aria-expanded', String(modalOpen));
            s.btnSpeed.classList.toggle('is-custom-speed', isCustom);
            s.speedBadge.textContent = `${Number(rate.toFixed(2))}x`;
            s.speedIcon.src = (modalOpen || isCustom) ? '../IMAGES/icons/speed.svg' : '../IMAGES/icons/speed_line.svg';
        });

        updateSpeed2xPill();
    }

    function setPlaybackSpeed(rate, notify = false) {
        const snapped = Math.round(clamp(rate, SPEED_MIN, SPEED_MAX) * 20) / 20;
        globalState.playbackRate = snapped;
        if (Math.abs(snapped - 2.0) >= 0.015) {
            globalState.isSpeed2xLocked = false;
            globalState.isSpeed2xHold = false;
        }
        syncSpeedUIAll();
        if (notify) {
            showToast(`Скорость: ${formatSpeedReadout(snapped)}`);
        }
    }

    function enter2xMode(locked = false) {
        globalState.isSpeed2xHold = !locked;
        globalState.isSpeed2xLocked = locked;
        globalState.playbackRate = 2.0;
        const activeSlide = slides[globalState.activeIndex];
        if (activeSlide && activeSlide.video.paused && !activeSlide.video.ended && !globalState.isLandscapeBlocked) {
            activeSlide.video.play().catch(() => { });
        }
        syncSpeedUIAll();
    }

    function exit2xToNormal(notify = false) {
        globalState.isSpeed2xHold = false;
        globalState.isSpeed2xLocked = false;
        setPlaybackSpeed(1.0, notify);
    }

    function setupSpeedModal() {
        if (!speedModalEl) return;

        if (btnSpeedModalClose) {
            btnSpeedModalClose.addEventListener('click', () => closeSpeedModal(false));
        }

        speedModalEl.addEventListener('click', (e) => {
            if (e.target === speedModalEl) {
                closeSpeedModal();
            }
        });

        if (btnSpeedDec) {
            btnSpeedDec.addEventListener('click', () => setPlaybackSpeed(globalState.playbackRate - SPEED_STEP));
        }
        if (btnSpeedInc) {
            btnSpeedInc.addEventListener('click', () => setPlaybackSpeed(globalState.playbackRate + SPEED_STEP));
        }
        if (btnSpeedReset) {
            btnSpeedReset.addEventListener('click', () => exit2xToNormal(true));
        }

        speedPresets.forEach((btn) => {
            btn.addEventListener('click', () => {
                const val = parseFloat(btn.dataset.speed);
                if (Number.isFinite(val)) {
                    globalState.isSpeed2xHold = false;
                    globalState.isSpeed2xLocked = false;
                    setPlaybackSpeed(val);
                }
            });
        });

        if (speedTrack) {
            let draggingSpeed = false;
            const applySpeedFromClientX = (clientX) => {
                const rect = speedTrack.getBoundingClientRect();
                if (!rect.width) return;
                const ratio = clamp((clientX - rect.left) / rect.width, 0, 1);
                setPlaybackSpeed(SPEED_MIN + ratio * (SPEED_MAX - SPEED_MIN));
            };

            speedTrack.addEventListener('pointerdown', (e) => {
                e.preventDefault();
                draggingSpeed = true;
                try { speedTrack.setPointerCapture(e.pointerId); } catch (_) { }
                applySpeedFromClientX(e.clientX);
            });

            speedTrack.addEventListener('pointermove', (e) => {
                if (!draggingSpeed) return;
                applySpeedFromClientX(e.clientX);
            });

            const endSpeedDrag = (e) => {
                if (!draggingSpeed) return;
                draggingSpeed = false;
                try { speedTrack.releasePointerCapture(e.pointerId); } catch (_) { }
            };
            speedTrack.addEventListener('pointerup', endSpeedDrag);
            speedTrack.addEventListener('pointercancel', endSpeedDrag);
        }
    }

    // ==========================================================================
    // МОНОХРОМНЫЙ КОМПОНЕНТ ШЕРИНГА BOCHFLIX (из library.js, без авторизации)
    // ==========================================================================
    const SHARE_SVG_NS = 'http://www.w3.org/2000/svg';

    const SHARE_ICON_SPECS = {
        telegram: {
            paths: [{ d: 'M21.4 4.2L2.9 11.3c-1.2.5-1.2 1.2-.2 1.5l4.7 1.5 10.9-6.9c.5-.3 1-.1.6.2L10 15.6l-.3 4.8c.5 0 .7-.2 1-.5l2.3-2.2 4.8 3.5c.9.5 1.5.2 1.7-.8l3.1-14.6c.3-1.3-.5-1.9-1.2-1.6z' }],
        },
        whatsapp: {
            paths: [{ d: 'M12.04 2C6.58 2 2.13 6.45 2.13 11.91c0 1.75.46 3.45 1.32 4.95L2.05 22l5.25-1.38c1.45.79 3.08 1.21 4.74 1.21 5.46 0 9.91-4.45 9.91-9.91C21.95 6.45 17.5 2 12.04 2zm5.79 14.01c-.24.68-1.42 1.3-1.96 1.38-.51.08-1.15.11-1.85-.12-.43-.14-.98-.32-1.69-.63-2.98-1.29-4.92-4.29-5.07-4.49-.15-.2-1.21-1.61-1.21-3.07 0-1.46.77-2.18 1.04-2.48.27-.3.6-.37.8-.37.2 0 .4 0 .57.01.18.01.43-.07.67.51.24.59.84 2.04.91 2.19.07.15.12.32.02.52-.1.2-.15.32-.3.5-.15.17-.31.39-.45.52-.15.15-.3.31-.13.61.17.3.77 1.27 1.65 2.05 1.13 1.01 2.09 1.32 2.39 1.47.3.15.47.12.65-.07.17-.2.74-.87.94-1.16.2-.3.4-.25.67-.15.27.1 1.74.82 2.04.97.3.15.5.22.57.35.07.12.07.72-.17 1.4z' }],
        },
        vk: {
            paths: [{ d: 'M12.785 16.241s.288-.032.436-.194c.136-.148.132-.427.132-.427s-.02-1.304.587-1.496c.598-.188 1.366 1.259 2.181 1.815.616.42 1.084.328 1.084.328l2.178-.03s1.14-.07.6-.96c-.045-.073-.314-.661-1.618-1.869-1.365-1.265-1.182-1.06.462-3.248.999-1.332 1.4-2.145 1.275-2.493-.12-.332-.855-.244-.855-.244l-2.451.015s-.182-.025-.317.056c-.132.079-.216.263-.216.263s-.387 1.028-.903 1.902c-1.088 1.845-1.524 1.943-1.702 1.829-.414-.267-.31-1.075-.31-1.648 0-1.793.272-2.54-.529-2.733-.266-.064-.461-.107-1.141-.114-.872-.009-1.609.003-2.027.207-.278.136-.492.439-.361.456.161.022.527.099.721.362.25.339.241 1.101.241 1.101s.144 2.104-.336 2.365c-.329.179-.78-.187-1.748-1.86-.496-.857-.871-1.805-.871-1.805s-.072-.177-.201-.272c-.156-.115-.375-.151-.375-.151l-2.328.015s-.35.01-.478.161c-.114.135-.009.414-.009.414s1.823 4.258 3.887 6.404c1.893 1.969 4.041 1.84 4.041 1.84h.974z' }],
        },
        facebook: {
            paths: [{ d: 'M14 13.5h2.5l1-4H14v-2c0-1.03 0-2 2-2h1.5V2.14c-.326-.043-1.557-.14-2.857-.14C11.928 2 10 3.657 10 6.7v2.8H7v4h3V22h4v-8.5z' }],
        },
        x: {
            paths: [{ d: 'M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z' }],
        },
        sms: {
            paths: [{ d: 'M20 2H4c-1.1 0-2 .9-2 2v18l4-4h14c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2zM8 11.2a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4zm4 0a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4zm4 0a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4z', 'fill-rule': 'evenodd' }],
        },
        email: {
            paths: [{ d: 'M20 4H4c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V6c0-1.1-.9-2-2-2zm0 4.2l-8 5-8-5V6l8 5 8-5v2.2z' }],
        },
    };

    function createShareIconSvg(paths) {
        const svg = document.createElementNS(SHARE_SVG_NS, 'svg');
        svg.setAttribute('viewBox', '0 0 24 24');
        svg.setAttribute('aria-hidden', 'true');
        svg.setAttribute('fill', 'currentColor');
        svg.setAttribute('stroke', 'none');
        paths.forEach((p) => {
            const pathEl = document.createElementNS(SHARE_SVG_NS, 'path');
            Object.keys(p).forEach((k) => pathEl.setAttribute(k, p[k]));
            svg.appendChild(pathEl);
        });
        return svg;
    }

    function createShareDotWaveEngine(bgEl, svgEl, visibleFn) {
        const GAP = 16;
        const BASE_R = 1.1;
        const WAVE_AMP_R = 0.8;
        const RIPPLE_AMP_R = 1.65;
        const BASE_OP = 0.04;
        const WAVE_AMP_OP = 0.1;
        const RIPPLE_AMP_OP = 0.2;
        const MAX_OP = 0.34;
        const WAVE_PERIOD_SEC = 7.4;
        const WAVE_SIGMA = 0.24;
        const RIPPLE_SPEED = 420;
        const RING_WIDTH = 44;

        let dotRaf = null;
        let lastW = 0;
        let lastH = 0;
        let dots = [];
        const ripples = [];

        function applyDotAttrs(dot, r, op) {
            const qR = Math.round(r * 20) / 20;
            const qOp = Math.round(op * 200) / 200;
            if (qR !== dot.lastR) {
                dot.el.setAttribute('r', qR);
                dot.lastR = qR;
            }
            if (qOp !== dot.lastOp) {
                dot.el.setAttribute('fill-opacity', qOp);
                dot.lastOp = qOp;
            }
        }

        function buildGrid(force) {
            if (!bgEl || !svgEl) return;
            const width = bgEl.clientWidth || 0;
            const height = bgEl.clientHeight || 0;
            if (width <= 0 || height <= 0) return;
            if (!force && width === lastW && height === lastH && dots.length > 0) return;

            lastW = width;
            lastH = height;
            svgEl.setAttribute('viewBox', `0 0 ${width} ${height}`);
            svgEl.textContent = '';
            dots = [];

            const cols = Math.floor((width - 8) / GAP) + 1;
            const rows = Math.floor((height - 8) / GAP) + 1;
            const startX = (width - (cols - 1) * GAP) / 2;
            const startY = (height - (rows - 1) * GAP) / 2;
            const frag = document.createDocumentFragment();

            for (let row = 0; row < rows; row += 1) {
                const y = startY + row * GAP;
                const normY = y / height;
                for (let col = 0; col < cols; col += 1) {
                    const x = startX + col * GAP;
                    const el = document.createElementNS(SHARE_SVG_NS, 'circle');
                    el.setAttribute('cx', x.toFixed(1));
                    el.setAttribute('cy', y.toFixed(1));
                    el.setAttribute('r', BASE_R);
                    el.setAttribute('fill', '#000000');
                    el.setAttribute('fill-opacity', BASE_OP);
                    frag.appendChild(el);
                    dots.push({ el, x, y, diag: (x / width + normY) * 0.5, lastR: BASE_R, lastOp: BASE_OP });
                }
            }
            svgEl.appendChild(frag);
        }

        function tick(now) {
            if (!visibleFn() || prefersReducedMotion) {
                dotRaf = null;
                return;
            }
            const tSec = now / 1000;
            const wavePos = -0.35 + ((tSec % WAVE_PERIOD_SEC) / WAVE_PERIOD_SEC) * 1.7;
            const twoSigmaSq = 2 * WAVE_SIGMA * WAVE_SIGMA;
            const twoRingWidthSq = 2 * RING_WIDTH * RING_WIDTH;

            for (let i = ripples.length - 1; i >= 0; i -= 1) {
                if (((now - ripples[i].startTime) / 1000) * RIPPLE_SPEED > ripples[i].maxDist + 140) {
                    ripples.splice(i, 1);
                }
            }

            for (let i = 0; i < dots.length; i += 1) {
                const dot = dots[i];
                const dDiag = dot.diag - wavePos;
                const idleWave = Math.exp(-(dDiag * dDiag) / twoSigmaSq);
                let rippleSum = 0;
                for (let j = 0; j < ripples.length; j += 1) {
                    const ripple = ripples[j];
                    const ringR = ((now - ripple.startTime) / 1000) * RIPPLE_SPEED;
                    const fade = Math.max(0, 1 - ringR / (ripple.maxDist + 90));
                    if (fade <= 0) continue;
                    const dRing = Math.hypot(dot.x - ripple.cx, dot.y - ripple.cy) - ringR;
                    rippleSum += Math.exp(-(dRing * dRing) / twoRingWidthSq) * fade * fade;
                }
                const rippleBoost = Math.min(1, rippleSum);
                applyDotAttrs(
                    dot,
                    BASE_R + idleWave * WAVE_AMP_R + rippleBoost * RIPPLE_AMP_R,
                    Math.min(MAX_OP, BASE_OP + idleWave * WAVE_AMP_OP + rippleBoost * RIPPLE_AMP_OP)
                );
            }
            dotRaf = requestAnimationFrame(tick);
        }

        function start() {
            if (!visibleFn()) return;
            buildGrid(false);
            if (prefersReducedMotion) return;
            if (dotRaf === null) {
                dotRaf = requestAnimationFrame(tick);
            }
        }

        function stop() {
            if (dotRaf !== null) {
                cancelAnimationFrame(dotRaf);
                dotRaf = null;
            }
        }

        function spawnRipple(btn) {
            if (!visibleFn() || prefersReducedMotion || !bgEl || !btn) return;
            if (dots.length === 0) buildGrid(true);
            const bgRect = bgEl.getBoundingClientRect();
            const btnRect = btn.getBoundingClientRect();
            if (!bgRect.width || !bgRect.height) return;
            const cx = btnRect.left + btnRect.width / 2 - bgRect.left;
            const cy = btnRect.top + btnRect.height / 2 - bgRect.top;
            const maxDist = Math.max(
                Math.hypot(cx, cy),
                Math.hypot(bgRect.width - cx, cy),
                Math.hypot(cx, bgRect.height - cy),
                Math.hypot(bgRect.width - cx, bgRect.height - cy)
            );
            ripples.push({ cx, cy, startTime: performance.now(), maxDist });
            start();
        }

        return { buildGrid, start, stop, spawnRipple };
    }

    let currentShareUrl = '';
    const shareDotEngine = createShareDotWaveEngine(
        shareBgEl,
        shareDotsSvg,
        () => Boolean(shareModalEl && !shareModalEl.hidden && shareModalEl.classList.contains('is-open'))
    );

    async function copyShareText(text) {
        if (!text) return false;
        try {
            if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
                await navigator.clipboard.writeText(text);
                return true;
            }
        } catch (_) { }
        try {
            if (shareUrlInput) {
                shareUrlInput.select();
                shareUrlInput.setSelectionRange(0, text.length);
                return Boolean(document.execCommand && document.execCommand('copy'));
            }
        } catch (_) { }
        return false;
    }

    function isShareModalOpen() {
        return Boolean(
            shareModalEl &&
            !shareModalEl.hidden &&
            (shareModalEl.classList.contains('is-open') || shareModalOpenRaf !== null)
        );
    }

    let shareModalRequestSeq = 0;

    function renderShareLinksForUrl(item, shareUrl) {
        if (!shareGridEl) return;
        currentShareUrl = shareUrl;
        if (shareUrlInput) {
            shareUrlInput.value = shareUrl;
        }

        const title = `${item.movieTitle} — Кино-shorts BOCHFLIX`;
        const text = `Смотри шортс «${item.movieTitle}» на BOCHFLIX`;
        const encUrl = encodeURIComponent(shareUrl);
        const encText = encodeURIComponent(text);
        const encTitle = encodeURIComponent(title);
        const encCombo = encodeURIComponent(`${text} ${shareUrl}`);
        const encMailBody = encodeURIComponent(`${text}\n${shareUrl}`);

        const targets = [
            { id: 'telegram', label: 'Telegram', href: `https://t.me/share/url?url=${encUrl}&text=${encText}`, external: true },
            { id: 'whatsapp', label: 'WhatsApp', href: `https://wa.me/?text=${encCombo}`, external: true },
            { id: 'vk', label: 'VK', href: `https://vk.com/share.php?url=${encUrl}&title=${encTitle}`, external: true },
            { id: 'facebook', label: 'Facebook', href: `https://www.facebook.com/sharer/sharer.php?u=${encUrl}`, external: true },
            { id: 'x', label: 'X', href: `https://twitter.com/intent/tweet?url=${encUrl}&text=${encText}`, external: true },
            { id: 'sms', label: 'SMS', href: `sms:?&body=${encCombo}`, external: false },
            { id: 'email', label: 'Email', href: `mailto:?subject=${encTitle}&body=${encMailBody}`, external: false },
        ];

        shareGridEl.innerHTML = '';
        targets.forEach((t) => {
            const link = document.createElement('a');
            link.className = 'share__popover-item share__popover-item--icon';
            link.href = t.href;
            link.setAttribute('data-share-channel', t.id);
            link.setAttribute('aria-label', t.label);
            link.setAttribute('title', t.label);
            if (t.external) {
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
            }
            const spec = SHARE_ICON_SPECS[t.id];
            if (spec) {
                link.appendChild(createShareIconSvg(spec.paths));
            }
            link.addEventListener('click', () => {
                shareDotEngine.spawnRipple(link);
            });
            shareGridEl.appendChild(link);
        });
    }

    function openShareModalForItem(item) {
        if (!shareModalEl || !shareGridEl) return;
        closeVolumePopovers();
        closeSpeedModal(true);

        clearTimeout(shareModalCloseTimer);
        shareModalCloseTimer = null;
        if (shareModalOpenRaf !== null) {
            cancelAnimationFrame(shareModalOpenRaf);
            shareModalOpenRaf = null;
        }

        const fallbackUrl = normalizeShareUrl('', item.id);
        renderShareLinksForUrl(item, fallbackUrl);

        shareModalEl.hidden = false;
        shareModalEl.setAttribute('aria-hidden', 'false');
        void shareModalEl.offsetHeight;
        shareDotEngine.buildGrid(true);

        if (prefersReducedMotion) {
            shareModalEl.classList.add('is-open');
            shareDotEngine.start();
        } else {
            shareModalOpenRaf = requestAnimationFrame(() => {
                shareModalOpenRaf = null;
                shareModalEl.classList.add('is-open');
                shareDotEngine.start();
            });
        }

        // Запрашиваем каноническую ссылку на сервере (работает без авторизации и начисляет сигнал SHORT_SHARED)
        const reqSeq = ++shareModalRequestSeq;
        apiFetch(`/api/user/shorts/${encodeURIComponent(item.id)}/share`, {
            method: 'POST',
        })
            .then((res) => (res && res.ok ? res.json().catch(() => null) : null))
            .then((data) => {
                if (reqSeq !== shareModalRequestSeq || !data || !data.url) return;
                const canonicalUrl = normalizeShareUrl(data.url, item.id);
                if (canonicalUrl !== currentShareUrl) {
                    renderShareLinksForUrl(item, canonicalUrl);
                }
            })
            .catch(() => { });
    }

    function closeShareModal(immediate = false) {
        if (!shareModalEl) return;
        if (shareModalOpenRaf !== null) {
            cancelAnimationFrame(shareModalOpenRaf);
            shareModalOpenRaf = null;
        }
        clearTimeout(shareModalCloseTimer);
        shareModalCloseTimer = null;

        shareModalEl.classList.remove('is-open');
        shareModalEl.setAttribute('aria-hidden', 'true');

        if (immediate === true || prefersReducedMotion || shareModalEl.hidden) {
            shareModalEl.hidden = true;
            shareDotEngine.stop();
            return;
        }

        shareModalCloseTimer = setTimeout(() => {
            shareModalCloseTimer = null;
            if (!shareModalEl.classList.contains('is-open')) {
                shareModalEl.hidden = true;
                shareDotEngine.stop();
            }
        }, MODAL_CLOSE_ANIM_MS);
    }

    function setupShareModal() {
        if (!shareModalEl) return;

        if (btnShareModalClose) {
            btnShareModalClose.addEventListener('click', () => closeShareModal(false));
        }

        shareModalEl.addEventListener('click', (e) => {
            if (e.target === shareModalEl) {
                closeShareModal();
            }
        });

        if (btnShareCopy) {
            btnShareCopy.addEventListener('click', async () => {
                shareDotEngine.spawnRipple(btnShareCopy);
                const copied = await copyShareText(currentShareUrl || (shareUrlInput ? shareUrlInput.value : ''));
                showToast(copied ? 'Ссылка скопирована' : 'Скопируйте ссылку из поля выше');
            });
        }
    }

    // ==========================================================================
    // ВОЛНОВОЙ ТАЙМЛАЙН SAMSUNG ONE UI (4-СЛОЙНЫЙ CANVAS + МОБИЛЬНЫЙ ОВЕРЛЕЙ)
    // ==========================================================================
    function syncCanvasToTrack(canvas, track) {
        if (!canvas || !track) return;
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const w = Math.max(1, Math.round(track.clientWidth * dpr));
        const h = Math.max(1, Math.round(24 * dpr));
        if (canvas.width !== w || canvas.height !== h) {
            canvas.width = w;
            canvas.height = h;
        }
    }

    function syncWaveCanvasSize(s) {
        if (s) syncCanvasToTrack(s.timelineWavesCanvas, s.timelineTrack);
        if (isMobileTimelineVisible()) {
            syncCanvasToTrack(mobileTimelineWavesCanvas, mobileTimelineTrack);
        }
    }

    function syncMobileTimelineFromSlide(s) {
        if (!mobileTimelineTrack || !s || s.index !== globalState.activeIndex) return;
        const pct = `${(s.timelineRatio * 100).toFixed(3)}%`;
        if (mobileTimelinePlayed) mobileTimelinePlayed.style.width = pct;
        if (mobileTimelineThumb) mobileTimelineThumb.style.left = pct;
        if (mobileTimelineBuffered) {
            mobileTimelineBuffered.style.width = `${(clamp(s.bufferedRatio || 0, 0, 1) * 100).toFixed(2)}%`;
        }
        mobileTimelineTrack.setAttribute('aria-valuenow', String(Math.round(s.timelineRatio * 100)));
    }

    function drawTimelineWaves(s, dt) {
        const useMobile = isMobileTimelineVisible() && mobileTimelineWavesCtx && mobileTimelineWavesCanvas;
        const canvas = useMobile ? mobileTimelineWavesCanvas : s.timelineWavesCanvas;
        const ctx = useMobile ? mobileTimelineWavesCtx : s.timelineWavesCtx;
        const track = useMobile ? mobileTimelineTrack : s.timelineTrack;
        if (!ctx || !canvas || !track) return;

        syncCanvasToTrack(canvas, track);
        const w = canvas.width;
        const h = canvas.height;
        const isPlaying = !s.video.paused && !s.video.ended;

        const desiredAmp = (isPlaying && !prefersReducedMotion) ? 1.0 : (isPlaying ? 0.45 : 0.0);
        waveAmp += (desiredAmp - waveAmp) * Math.min(1, dt * 6);
        if (!prefersReducedMotion && isPlaying) {
            wavePhase += dt * 2.5;
        }

        ctx.clearRect(0, 0, w, h);
        const playedWidth = s.timelineRatio * w;
        if (playedWidth < 8 || waveAmp < 0.02) return;

        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const barBaseY = h - 3.5 * dpr;

        ctx.save();
        ctx.beginPath();
        ctx.rect(0, 0, playedWidth, h);
        ctx.clip();

        const layers = [
            { fill: 'rgba(218, 222, 232, 0.30)', amp: 8.5 * dpr, freq: 0.024 / dpr, speed: 0.65, offset: 0.8 },
            { fill: 'rgba(255, 255, 255, 0.48)', amp: 10.5 * dpr, freq: 0.032 / dpr, speed: 1.05, offset: 2.1 },
            { fill: 'rgba(255, 255, 255, 0.66)', amp: 12.0 * dpr, freq: 0.028 / dpr, speed: 1.38, offset: 3.7 },
            { fill: 'rgba(255, 255, 255, 0.78)', amp: 9.2 * dpr, freq: 0.036 / dpr, speed: -0.9, offset: 5.0 },
        ];

        const stepPx = Math.max(3, Math.round(4 * dpr));
        const fadeLeft = Math.min(playedWidth * 0.25, 26 * dpr);
        const fadeRight = Math.min(playedWidth * 0.32, 38 * dpr);

        layers.forEach((layer) => {
            ctx.fillStyle = layer.fill;
            ctx.beginPath();
            ctx.moveTo(0, barBaseY);

            for (let x = 0; x <= playedWidth; x += stepPx) {
                const envLeft = fadeLeft > 0 ? Math.min(1, x / fadeLeft) : 1;
                const envRight = fadeRight > 0 ? Math.min(1, (playedWidth - x) / fadeRight) : 1;
                const envelope = Math.pow(Math.min(envLeft, envRight), 0.75);

                const s1 = Math.sin(x * layer.freq - wavePhase * layer.speed + layer.offset);
                const s2 = Math.cos(x * layer.freq * 1.55 + wavePhase * 0.75 + layer.offset);
                const crest = Math.max(0, 0.52 + 0.34 * s1 + 0.14 * s2);
                const y = barBaseY - crest * layer.amp * waveAmp * envelope;
                ctx.lineTo(x, y);
            }

            ctx.lineTo(playedWidth, barBaseY);
            ctx.closePath();
            ctx.fill();
        });

        ctx.restore();
    }

    function updateSlideProgressUI(s) {
        const dur = Number.isFinite(s.video.duration) && s.video.duration > 0 ? s.video.duration : 0;
        const cur = s.video.currentTime || 0;
        const ratio = dur > 0 ? clamp(cur / dur, 0, 1) : 0;
        s.timelineRatio = ratio;

        const pct = `${(ratio * 100).toFixed(3)}%`;
        s.timelinePlayed.style.width = pct;
        s.timelineThumb.style.left = pct;
        s.timelineTrack.setAttribute('aria-valuenow', String(Math.round(ratio * 100)));

        if (dur > 0 && s.video.buffered && s.video.buffered.length > 0) {
            const bufEnd = s.video.buffered.end(s.video.buffered.length - 1);
            s.bufferedRatio = clamp(bufEnd / dur, 0, 1);
            s.timelineBuffered.style.width = `${(s.bufferedRatio * 100).toFixed(2)}%`;
        } else {
            s.bufferedRatio = 0;
            s.timelineBuffered.style.width = '0%';
        }

        if (s.index === globalState.activeIndex) {
            syncMobileTimelineFromSlide(s);
        }
    }

    function positionTimelineTooltip(tooltipEl, trackEl, ratio, dur) {
        if (!tooltipEl || !trackEl) return;
        const rect = trackEl.getBoundingClientRect();
        if (!rect.width) return;
        const trackOffsetLeft = trackEl.offsetLeft || 10;
        tooltipEl.style.left = `${trackOffsetLeft + clamp(ratio * rect.width, 24, Math.max(24, rect.width - 24))}px`;
        tooltipEl.textContent = formatTime(ratio * dur);
    }

    function hideTimelineTooltip(s) {
        if (s && s.timelineWrap) {
            s.timelineWrap.classList.remove('is-tooltip-visible');
        }
        if (mobileTimelineWrap && (!s || s.index === globalState.activeIndex)) {
            mobileTimelineWrap.classList.remove('is-tooltip-visible');
        }
    }

    function resetSlideToStart(s) {
        if (!s || !s.video) return;
        s.isScrubbing = false;
        s.timelineWrap.classList.remove('is-scrubbing', 'is-tooltip-visible');
        if (mobileTimelineWrap && s.index === globalState.activeIndex) {
            mobileTimelineWrap.classList.remove('is-scrubbing', 'is-tooltip-visible');
        }
        try {
            if (s.video.readyState >= 1) {
                s.video.currentTime = 0;
                s.pendingResetToStart = false;
            } else {
                s.pendingResetToStart = true;
            }
        } catch (_) {
            s.pendingResetToStart = true;
        }
        s.timelineRatio = 0;
        s.timelinePlayed.style.width = '0%';
        s.timelineThumb.style.left = '0%';
        s.timelineTrack.setAttribute('aria-valuenow', '0');
        if (s.timelineWavesCtx && s.timelineWavesCanvas) {
            s.timelineWavesCtx.clearRect(0, 0, s.timelineWavesCanvas.width, s.timelineWavesCanvas.height);
        }
        if (s.index === globalState.activeIndex) {
            syncMobileTimelineFromSlide(s);
            if (mobileTimelineWavesCtx && mobileTimelineWavesCanvas) {
                mobileTimelineWavesCtx.clearRect(0, 0, mobileTimelineWavesCanvas.width, mobileTimelineWavesCanvas.height);
            }
        }
    }

    function setupMobileTimeline() {
        if (!mobileTimelineWrap || !mobileTimelineTrack) return;

        let scrubbingSlide = null;

        const applyMobileScrub = (clientX, seekVideo) => {
            const active = scrubbingSlide || slides[globalState.activeIndex];
            if (!active) return;
            const rect = mobileTimelineTrack.getBoundingClientRect();
            if (!rect.width) return;
            const ratio = clamp((clientX - rect.left) / rect.width, 0, 1);
            const dur = Number.isFinite(active.video.duration) && active.video.duration > 0 ? active.video.duration : 0;

            active.timelineRatio = ratio;
            const pct = `${(ratio * 100).toFixed(3)}%`;
            active.timelinePlayed.style.width = pct;
            active.timelineThumb.style.left = pct;
            active.timelineTrack.setAttribute('aria-valuenow', String(Math.round(ratio * 100)));
            syncMobileTimelineFromSlide(active);

            positionTimelineTooltip(mobileTimelineTooltip, mobileTimelineTrack, ratio, dur);

            if (seekVideo && dur > 0) {
                active.pendingResetToStart = false;
                active.video.currentTime = ratio * dur;
            }
        };

        mobileTimelineWrap.addEventListener('pointerdown', (e) => {
            e.preventDefault();
            e.stopPropagation();
            closeVolumePopovers();
            const active = slides[globalState.activeIndex];
            if (!active) return;
            scrubbingSlide = active;
            active.isScrubbing = true;
            mobileTimelineWrap.classList.add('is-scrubbing', 'is-tooltip-visible');
            try { mobileTimelineWrap.setPointerCapture(e.pointerId); } catch (_) { }
            applyMobileScrub(e.clientX, true);
        });

        mobileTimelineWrap.addEventListener('pointermove', (e) => {
            if (scrubbingSlide && scrubbingSlide.isScrubbing) {
                applyMobileScrub(e.clientX, true);
            } else if (e.pointerType === 'mouse') {
                const active = slides[globalState.activeIndex];
                if (!active || !mobileTimelineTooltip) return;
                const rect = mobileTimelineTrack.getBoundingClientRect();
                if (!rect.width) return;
                const ratio = clamp((e.clientX - rect.left) / rect.width, 0, 1);
                const dur = Number.isFinite(active.video.duration) && active.video.duration > 0 ? active.video.duration : 0;
                positionTimelineTooltip(mobileTimelineTooltip, mobileTimelineTrack, ratio, dur);
            }
        });

        const endMobileScrub = (e) => {
            if (!scrubbingSlide) return;
            const finishedSlide = scrubbingSlide;
            finishedSlide.isScrubbing = false;
            scrubbingSlide = null;
            mobileTimelineWrap.classList.remove('is-scrubbing');
            try { mobileTimelineWrap.releasePointerCapture(e.pointerId); } catch (_) { }

            // Если видео играет (ползунок движется) — сразу скрываем секундаш; если на паузе — оставляем над ползунком до старта воспроизведения
            if (!finishedSlide.video.paused && !finishedSlide.video.ended) {
                hideTimelineTooltip(finishedSlide);
            }
        };

        mobileTimelineWrap.addEventListener('pointerup', endMobileScrub);
        mobileTimelineWrap.addEventListener('pointercancel', endMobileScrub);

        if (mobileTimelineMedia) {
            const onMediaChange = () => {
                const active = slides[globalState.activeIndex];
                if (active) {
                    syncWaveCanvasSize(active);
                    updateSlideProgressUI(active);
                }
            };
            if (typeof mobileTimelineMedia.addEventListener === 'function') {
                mobileTimelineMedia.addEventListener('change', onMediaChange);
            } else if (typeof mobileTimelineMedia.addListener === 'function') {
                mobileTimelineMedia.addListener(onMediaChange);
            }
        }
    }

    function waveLoop(now) {
        if (document.hidden) {
            rafId = null;
            return;
        }
        const dt = lastWaveTs ? Math.min(0.06, (now - lastWaveTs) / 1000) : 0.016;
        lastWaveTs = now;

        const active = slides[globalState.activeIndex];
        if (active) {
            if (!active.isScrubbing) {
                updateSlideProgressUI(active);
                if (!active.video.paused && !active.video.ended) {
                    hideTimelineTooltip(active);
                }
            }
            drawTimelineWaves(active, dt);
        }
        rafId = requestAnimationFrame(waveLoop);
    }

    function startWaveLoop() {
        if (rafId === null && !document.hidden) {
            lastWaveTs = 0;
            rafId = requestAnimationFrame(waveLoop);
        }
    }

    // ==========================================================================
    // АНИМАЦИИ ЛАЙКА, PLAY/PAUSE И ЖЕСТЫ (ДВОЙНОЙ ТАП + УМНАЯ СКОРОСТЬ 2X)
    // ==========================================================================
    function triggerButtonPop(btn) {
        btn.classList.remove('is-popping');
        void btn.offsetWidth;
        btn.classList.add('is-popping');
    }

    function updateLikeVisual(s) {
        s.btnLike.classList.toggle('is-active', s.data.liked);
        s.btnLike.setAttribute('aria-pressed', String(s.data.liked));
        s.likeIcon.src = s.data.liked ? '../IMAGES/icons/Like_icon.svg' : '../IMAGES/icons/Like_icon_line.svg';
        s.likeCount.textContent = formatLikes(Math.max(0, Number(s.data.likes) || 0));
    }

    function updateSaveVisual(s) {
        s.btnSave.classList.toggle('is-active', s.data.saved);
        s.btnSave.setAttribute('aria-pressed', String(s.data.saved));
        s.saveIcon.src = s.data.saved ? '../IMAGES/icons/favorites.svg' : '../IMAGES/icons/favorites_line.svg';
    }

    function requireLoginThen(actionFn, triggerEl) {
        if (window.BochflixAuth && typeof window.BochflixAuth.requireAuth === 'function') {
            window.BochflixAuth.requireAuth(() => {
                actionFn();
            }, {
                mode: 'login',
                triggerEl: triggerEl || null,
            });
            return;
        }
        showToast('Войдите в аккаунт для этого действия');
    }

    async function setLikeState(s, targetLiked) {
        if (!isAuthenticated()) {
            requireLoginThen(() => setLikeState(s, targetLiked), s.btnLike);
            return;
        }
        if (s.likeInFlight) return;
        const desiredReaction = targetLiked ? 1 : 0;
        if (s.data.myReaction === desiredReaction) return;

        const prevState = {
            liked: s.data.liked,
            likes: s.data.likes,
            dislikes: s.data.dislikes,
            myReaction: s.data.myReaction,
            moviePoints: s.data.moviePoints,
        };

        // Оптимистичное обновление UI
        s.likeInFlight = true;
        s.data.myReaction = desiredReaction;
        s.data.liked = desiredReaction === 1;
        s.data.likes = Math.max(0, prevState.likes + (desiredReaction === 1 ? 1 : (prevState.liked ? -1 : 0)));
        updateLikeVisual(s);
        triggerButtonPop(s.btnLike);

        try {
            const res = desiredReaction === 1
                ? await apiFetch(`/api/user/shorts/${encodeURIComponent(s.data.id)}/reaction`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ reaction: 1 }),
                })
                : await apiFetch(`/api/user/shorts/${encodeURIComponent(s.data.id)}/reaction`, {
                    method: 'DELETE',
                });

            if (res && res.ok) {
                const body = await res.json().catch(() => null);
                if (body) {
                    s.data.myReaction = Number(body.my_reaction) || 0;
                    s.data.liked = s.data.myReaction === 1;
                    s.data.likes = Math.max(0, Number(body.likes) || 0);
                    s.data.dislikes = Math.max(0, Number(body.dislikes) || 0);
                    s.data.moviePoints = Number(body.movie_points) || 0;
                    updateLikeVisual(s);
                }
                return;
            }

            // Откат при ошибке
            Object.assign(s.data, prevState);
            updateLikeVisual(s);

            if (res && res.status === 401) {
                requireLoginThen(() => setLikeState(s, targetLiked), s.btnLike);
            } else if (res && res.status === 429) {
                showToast('Слишком частые нажатия, подождите немного');
            } else {
                showToast('Не удалось сохранить реакцию');
            }
        } catch (_) {
            Object.assign(s.data, prevState);
            updateLikeVisual(s);
            showToast('Ошибка сети при сохранении реакции');
        } finally {
            s.likeInFlight = false;
        }
    }

    async function toggleSaveState(s) {
        if (!isAuthenticated()) {
            requireLoginThen(() => toggleSaveState(s), s.btnSave);
            return;
        }
        if (s.saveInFlight) return;

        const prevSaved = Boolean(s.data.saved);
        const nextSaved = !prevSaved;

        s.saveInFlight = true;
        s.data.saved = nextSaved;
        updateSaveVisual(s);
        triggerButtonPop(s.btnSave);

        try {
            const res = await apiFetch(`/api/user/shorts/${encodeURIComponent(s.data.id)}/save`, {
                method: nextSaved ? 'PUT' : 'DELETE',
            });

            if (res && res.ok) {
                const body = await res.json().catch(() => null);
                if (body && typeof body.is_saved === 'boolean') {
                    s.data.saved = body.is_saved;
                    updateSaveVisual(s);
                }
                showToast(s.data.saved ? 'Шортс сохранён' : 'Убрано из сохранённых');
                return;
            }

            s.data.saved = prevSaved;
            updateSaveVisual(s);

            if (res && res.status === 401) {
                requireLoginThen(() => toggleSaveState(s), s.btnSave);
            } else if (res && res.status === 409) {
                showToast('Достигнут лимит сохранённых шортсов (500)');
            } else if (res && res.status === 429) {
                showToast('Слишком частые нажатия, подождите немного');
            } else {
                showToast('Не удалось обновить сохранённые');
            }
        } catch (_) {
            s.data.saved = prevSaved;
            updateSaveVisual(s);
            showToast('Ошибка сети при сохранении');
        } finally {
            s.saveInFlight = false;
        }
    }

    function spawnFloatingHeart(s, clientX, clientY) {
        const rect = s.heartsLayer.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const x = clamp(clientX - rect.left, 28, rect.width - 28);
        const y = clamp(clientY - rect.top, 48, rect.height - 48);
        const rotStart = `${Math.round((Math.random() - 0.5) * 26)}deg`;
        const rotEnd = `${Math.round((Math.random() - 0.5) * 20)}deg`;

        const heart = document.createElement('img');
        heart.src = '../IMAGES/icons/Like_icon.svg';
        heart.alt = '';
        heart.className = 'short-heart-burst';
        heart.style.left = `${x}px`;
        heart.style.top = `${y}px`;
        heart.style.setProperty('--heart-rot', rotStart);
        heart.style.setProperty('--heart-rot-end', rotEnd);

        s.heartsLayer.appendChild(heart);
        heart.addEventListener('animationend', () => heart.remove(), { once: true });
        setTimeout(() => {
            if (heart.parentNode) heart.remove();
        }, 900);
    }

    function showPlayPauseFlash(s, isPausedAfterToggle) {
        s.flashPlayIcon.style.display = isPausedAfterToggle ? 'block' : 'none';
        s.flashPauseIcon.style.display = isPausedAfterToggle ? 'none' : 'block';
        s.playFlash.classList.remove('is-visible');
        void s.playFlash.offsetWidth;
        s.playFlash.classList.add('is-visible');
    }

    function toggleSlidePlayPause(s) {
        if (s.video.paused || s.video.ended) {
            s.userPaused = false;
            s.video.play().catch(() => { });
            showPlayPauseFlash(s, false);
        } else {
            s.userPaused = true;
            s.video.pause();
            showPlayPauseFlash(s, true);
        }
    }

    function bindSlideEvents(s) {
        // --- 1. Кнопки действий (лайк, избранное, поделиться, скорость) ---
        s.btnLike.addEventListener('click', (e) => {
            e.stopPropagation();
            closeVolumePopovers();
            setLikeState(s, !s.data.liked);
        });

        s.btnSave.addEventListener('click', (e) => {
            e.stopPropagation();
            closeVolumePopovers();
            toggleSaveState(s);
        });

        // Переход к фильму из шорта: отправляем рекомендательный сигнал SHORT_CLICK (этап C)
        if (s.moviePill) {
            s.moviePill.addEventListener('click', () => {
                if (window.BochflixRecTracker && typeof window.BochflixRecTracker.trackShortClick === 'function') {
                    window.BochflixRecTracker.trackShortClick({
                        item_id: s.data.movieId,
                        pnr: s.data.moviePnr,
                    });
                }
            });
        }

        // Шеринг полностью доступен без авторизации: открывает стандартное окно BOCHFLIX
        s.btnShare.addEventListener('click', (e) => {
            e.stopPropagation();
            triggerButtonPop(s.btnShare);
            openShareModalForItem(s.data);
        });

        // Скорость открывает нижнюю выезжающую шторку
        s.btnSpeed.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (isSpeedModalOpen()) {
                closeSpeedModal();
            } else {
                openSpeedModal();
            }
        });

        // --- 2. Громкость ---
        s.btnVolume.addEventListener('pointerdown', (e) => {
            e.stopPropagation();
        });

        s.btnVolume.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (globalState.autoMutedByPolicy && !globalState.userManuallyMuted) {
                restoreAudioAfterGesture(false);
                return;
            }
            const isTouchLike = window.matchMedia('(hover: none)').matches || e.pointerType === 'touch';
            if (isTouchLike) {
                const opening = !s.volumeControl.classList.contains('is-open');
                closeVolumePopovers(opening ? s : null);
                s.volumeControl.classList.toggle('is-open', opening);
                s.btnVolume.setAttribute('aria-expanded', String(opening));
                s.volumeDrawer.setAttribute('aria-hidden', String(!opening));
            } else {
                toggleGlobalMute();
            }
        });

        s.btnVolumeMute.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            toggleGlobalMute();
        });

        if (s.soundHintBtn) {
            s.soundHintBtn.addEventListener('pointerdown', (e) => {
                e.stopPropagation();
            });
            s.soundHintBtn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                restoreAudioAfterGesture(false);
            });
        }

        let draggingVol = false;
        const applyVolFromClientY = (clientY) => {
            const rect = s.volumeTrack.getBoundingClientRect();
            if (!rect.height) return;
            const ratio = clamp((rect.bottom - clientY) / rect.height, 0, 1);
            setGlobalVolume(ratio);
        };

        s.volumeTrack.addEventListener('pointerdown', (e) => {
            e.preventDefault();
            e.stopPropagation();
            draggingVol = true;
            try { s.volumeTrack.setPointerCapture(e.pointerId); } catch (_) { }
            applyVolFromClientY(e.clientY);
        });

        s.volumeTrack.addEventListener('pointermove', (e) => {
            if (!draggingVol) return;
            applyVolFromClientY(e.clientY);
        });

        const endVolDrag = (e) => {
            if (!draggingVol) return;
            draggingVol = false;
            try { s.volumeTrack.releasePointerCapture(e.pointerId); } catch (_) { }
        };
        s.volumeTrack.addEventListener('pointerup', endVolDrag);
        s.volumeTrack.addEventListener('pointercancel', endVolDrag);

        // --- 3. Скраббинг по волновому таймлайну ---
        const applyScrubAtClientX = (clientX, seekVideo) => {
            const rect = s.timelineTrack.getBoundingClientRect();
            if (!rect.width) return;
            const ratio = clamp((clientX - rect.left) / rect.width, 0, 1);
            const dur = Number.isFinite(s.video.duration) && s.video.duration > 0 ? s.video.duration : 0;
            s.timelineRatio = ratio;
            const pct = `${(ratio * 100).toFixed(3)}%`;
            s.timelinePlayed.style.width = pct;
            s.timelineThumb.style.left = pct;
            positionTimelineTooltip(s.timelineTooltip, s.timelineTrack, ratio, dur);
            if (seekVideo && dur > 0) {
                s.pendingResetToStart = false;
                s.video.currentTime = ratio * dur;
            }
        };

        s.timelineWrap.addEventListener('pointerdown', (e) => {
            e.preventDefault();
            e.stopPropagation();
            closeVolumePopovers();
            s.isScrubbing = true;
            s.timelineWrap.classList.add('is-scrubbing', 'is-tooltip-visible');
            try { s.timelineWrap.setPointerCapture(e.pointerId); } catch (_) { }
            applyScrubAtClientX(e.clientX, true);
        });

        s.timelineWrap.addEventListener('pointermove', (e) => {
            if (s.isScrubbing) {
                applyScrubAtClientX(e.clientX, true);
            } else if (e.pointerType === 'mouse') {
                const rect = s.timelineTrack.getBoundingClientRect();
                if (!rect.width) return;
                const ratio = clamp((e.clientX - rect.left) / rect.width, 0, 1);
                const dur = Number.isFinite(s.video.duration) && s.video.duration > 0 ? s.video.duration : 0;
                positionTimelineTooltip(s.timelineTooltip, s.timelineTrack, ratio, dur);
            }
        });

        const endScrub = (e) => {
            if (!s.isScrubbing) return;
            s.isScrubbing = false;
            s.timelineWrap.classList.remove('is-scrubbing');
            try { s.timelineWrap.releasePointerCapture(e.pointerId); } catch (_) { }
            if (!s.video.paused && !s.video.ended) {
                hideTimelineTooltip(s);
            }
        };
        s.timelineWrap.addEventListener('pointerup', endScrub);
        s.timelineWrap.addEventListener('pointercancel', endScrub);

        // --- 4. Жесты на видео: двойной тап (лайк в любом месте), одиночный тап (пауза), умная скорость 2x ---
        let gestureState = null;
        let lastTapTime = 0;
        let lastTapX = 0;
        let lastTapY = 0;
        let singleTapTimer = null;

        function clearHoldTimer(gs) {
            if (gs && gs.holdTimer) {
                clearTimeout(gs.holdTimer);
                gs.holdTimer = null;
            }
        }

        function handleTapOrDoubleTap(clientX, clientY) {
            const now = Date.now();
            const isCloseEnough = Math.hypot(clientX - lastTapX, clientY - lastTapY) <= 44;
            if (now - lastTapTime <= DOUBLE_TAP_MS && isCloseEnough) {
                clearTimeout(singleTapTimer);
                singleTapTimer = null;
                lastTapTime = 0;
                spawnFloatingHeart(s, clientX, clientY);
                setLikeState(s, true);
                return;
            }
            lastTapTime = now;
            lastTapX = clientX;
            lastTapY = clientY;
            clearTimeout(singleTapTimer);
            if (Date.now() < suppressNextTapPauseUntil) {
                suppressNextTapPauseUntil = 0;
                return;
            }
            singleTapTimer = setTimeout(() => {
                singleTapTimer = null;
                toggleSlidePlayPause(s);
            }, 250);
        }

        let ignoreMouseUntil = 0;

        s.gestureLayer.addEventListener('touchstart', (e) => {
            ignoreMouseUntil = Date.now() + 700;
            if (e.touches.length !== 1) return;
            const t = e.touches[0];
            closeVolumePopovers();

            const gs = {
                startX: t.clientX,
                startY: t.clientY,
                mode: null, // 'hold2x' | 'unlock2xHold' | 'scrolled'
                holdTimer: null,
                lockedDuringHold: false,
                unlockedDuringHold: false,
            };

            gs.holdTimer = setTimeout(() => {
                if (!gestureState || gestureState !== gs || gs.mode) return;
                if (globalState.isSpeed2xLocked) {
                    gs.mode = 'unlock2xHold';
                    if (speed2xText) speed2xText.textContent = 'Потяните вверх для 1x';
                } else {
                    gs.mode = 'hold2x';
                    enter2xMode(false);
                    if (navigator.vibrate) {
                        try { navigator.vibrate(14); } catch (_) { }
                    }
                }
            }, TOUCH_HOLD_MS);

            gestureState = gs;
        }, { passive: true });

        s.gestureLayer.addEventListener('touchmove', (e) => {
            if (!gestureState || e.touches.length !== 1) return;
            const t = e.touches[0];
            const dx = t.clientX - gestureState.startX;
            const dy = t.clientY - gestureState.startY;

            // В режиме удержания 2x: проведение вниз закрепляет 2x
            if (gestureState.mode === 'hold2x') {
                if (e.cancelable) e.preventDefault();
                if (dy > 44 && !gestureState.lockedDuringHold) {
                    gestureState.lockedDuringHold = true;
                    globalState.isSpeed2xLocked = true;
                    globalState.isSpeed2xHold = false;
                    updateSpeed2xPill();
                    if (navigator.vibrate) {
                        try { navigator.vibrate([12, 28, 12]); } catch (_) { }
                    }
                }
                return;
            }

            // При закреплённой 2x: зажимание и проведение вверх убирает 2x
            if (gestureState.mode === 'unlock2xHold') {
                if (e.cancelable) e.preventDefault();
                if (dy < -36 && !gestureState.unlockedDuringHold) {
                    gestureState.unlockedDuringHold = true;
                    exit2xToNormal(true);
                    if (navigator.vibrate) {
                        try { navigator.vibrate(12); } catch (_) { }
                    }
                }
                return;
            }

            if (Math.hypot(dx, dy) > 14) {
                clearHoldTimer(gestureState);
                gestureState.mode = 'scrolled';
            }
        }, { passive: false });

        const finishTouch = (e) => {
            if (!gestureState) return;
            clearHoldTimer(gestureState);
            const t = e.changedTouches && e.changedTouches[0];
            const mode = gestureState.mode;
            gestureState = null;

            if (mode === 'hold2x') {
                if (!globalState.isSpeed2xLocked) {
                    exit2xToNormal(false);
                }
                if (e.cancelable) e.preventDefault();
                return;
            }

            if (mode === 'unlock2xHold') {
                if (globalState.isSpeed2xLocked) {
                    updateSpeed2xPill();
                }
                if (e.cancelable) e.preventDefault();
                return;
            }

            if (mode === 'scrolled') return;

            if (t) {
                handleTapOrDoubleTap(t.clientX, t.clientY);
            }
        };

        s.gestureLayer.addEventListener('touchend', finishTouch, { passive: false });
        s.gestureLayer.addEventListener('touchcancel', () => {
            if (!gestureState) return;
            clearHoldTimer(gestureState);
            const mode = gestureState.mode;
            gestureState = null;
            if (mode === 'hold2x' && !globalState.isSpeed2xLocked) {
                exit2xToNormal(false);
            } else if (mode === 'unlock2xHold' && globalState.isSpeed2xLocked) {
                updateSpeed2xPill();
            }
        });

        // Мышь (десктоп): двойной клик для лайка, клик для паузы, удержание + потянуть вниз/вверх для 2x
        let mouseState = null;

        s.gestureLayer.addEventListener('mousedown', (e) => {
            if (e.button !== 0 || Date.now() < ignoreMouseUntil) return;
            closeVolumePopovers();

            const ms = {
                startX: e.clientX,
                startY: e.clientY,
                mode: null,
                holdTimer: null,
                lockedDuringHold: false,
                unlockedDuringHold: false,
            };

            ms.holdTimer = setTimeout(() => {
                if (!mouseState || mouseState !== ms || ms.mode) return;
                if (globalState.isSpeed2xLocked) {
                    ms.mode = 'unlock2xHold';
                    if (speed2xText) speed2xText.textContent = 'Потяните вверх для 1x';
                } else {
                    ms.mode = 'hold2x';
                    enter2xMode(false);
                }
            }, TOUCH_HOLD_MS);

            mouseState = ms;
        });

        window.addEventListener('mousemove', (e) => {
            if (!mouseState) return;
            const dx = e.clientX - mouseState.startX;
            const dy = e.clientY - mouseState.startY;

            if (mouseState.mode === 'hold2x') {
                if (dy > 44 && !mouseState.lockedDuringHold) {
                    mouseState.lockedDuringHold = true;
                    globalState.isSpeed2xLocked = true;
                    globalState.isSpeed2xHold = false;
                    updateSpeed2xPill();
                }
                return;
            }

            if (mouseState.mode === 'unlock2xHold') {
                if (dy < -36 && !mouseState.unlockedDuringHold) {
                    mouseState.unlockedDuringHold = true;
                    exit2xToNormal(true);
                }
                return;
            }

            if (Math.hypot(dx, dy) > 14) {
                clearHoldTimer(mouseState);
                mouseState.mode = 'dragged';
            }
        });

        window.addEventListener('mouseup', (e) => {
            if (!mouseState) return;
            clearHoldTimer(mouseState);
            const mode = mouseState.mode;
            mouseState = null;

            if (mode === 'hold2x') {
                if (!globalState.isSpeed2xLocked) {
                    exit2xToNormal(false);
                }
                return;
            }

            if (mode === 'unlock2xHold') {
                if (globalState.isSpeed2xLocked) {
                    updateSpeed2xPill();
                }
                return;
            }

            if (mode === 'dragged') return;

            if (e.target === s.gestureLayer) {
                handleTapOrDoubleTap(e.clientX, e.clientY);
            }
        });

        s.video.addEventListener('loadedmetadata', () => {
            if (s.pendingResetToStart) {
                s.pendingResetToStart = false;
                try { s.video.currentTime = 0; } catch (_) { }
            }
            updateSlideProgressUI(s);
        });
        s.video.addEventListener('loadeddata', () => {
            if (s.index === globalState.activeIndex && s.video.paused && !s.userPaused && !globalState.isLandscapeBlocked) {
                attemptPlaySlide(s);
            }
        });
        s.video.addEventListener('play', () => {
            if (!s.isScrubbing) hideTimelineTooltip(s);
            suppressSystemMediaSession();
        });
        s.video.addEventListener('progress', () => updateSlideProgressUI(s));
        s.video.addEventListener('seeked', () => {
            const cur = Number(s.video.currentTime);
            s.recLastTime = Number.isFinite(cur) && cur >= 0 ? cur : null;
        });
        s.video.addEventListener('timeupdate', () => {
            if ((s.recViewSent && s.historyRecorded) || s.video.paused || s.isScrubbing) return;
            const cur = Number(s.video.currentTime);
            if (!Number.isFinite(cur) || cur < 0) return;
            if (s.recLastTime !== null) {
                const dt = cur - s.recLastTime;
                if (dt > 0 && dt <= 5) {
                    s.recWatchedSec += dt;
                }
            }
            s.recLastTime = cur;
            if (!s.historyRecorded && s.recWatchedSec >= SHORT_HISTORY_TRACK_SEC) {
                recordShortHistoryIfAuthed(s);
            }
            if (!s.recViewSent && s.recWatchedSec >= SHORT_VIEW_TRACK_SEC) {
                s.recViewSent = true;
                if (window.BochflixRecTracker && typeof window.BochflixRecTracker.trackShortView === 'function') {
                    window.BochflixRecTracker.trackShortView(
                        { item_id: s.data.movieId, pnr: s.data.moviePnr },
                        s.recWatchedSec
                    );
                }
            }
        });
    }

    function recordShortHistoryIfAuthed(s) {
        if (!s || s.historyRecorded || !isAuthenticated() || !s.data || !s.data.id) return;
        s.historyRecorded = true;
        apiFetch(`/api/user/shorts/${encodeURIComponent(s.data.id)}/history`, {
            method: 'PUT',
            keepalive: true,
        }).catch(() => { });
    }

    // ==========================================================================
    // ПЕРЕКЛЮЧЕНИЕ АКТИВНОГО ШОРТА И ГЛОБАЛЬНЫЕ ХОТКЕИ
    // ==========================================================================
    function updateNavArrows() {
        if (btnPrev) btnPrev.disabled = globalState.activeIndex <= 0;
        if (btnNext) btnNext.disabled = globalState.activeIndex >= slides.length - 1;
    }

    function syncSlideVideoSources(activeIndex) {
        slides.forEach((s, idx) => {
            const dist = Math.abs(idx - activeIndex);
            if (dist <= 1) {
                const targetPreload = idx === activeIndex ? 'auto' : 'metadata';
                if (s.video.preload !== targetPreload) {
                    s.video.preload = targetPreload;
                }
                if (!s.srcAttached && s.data.videoUrl) {
                    s.srcAttached = true;
                    s.video.src = s.data.videoUrl;
                }
            } else if (dist > 2 && s.srcAttached) {
                // Выгружаем далёкие видео, чтобы браузер не держал лишние соединения к /media/shorts/
                try { s.video.pause(); } catch (_) { }
                s.srcAttached = false;
                s.video.preload = 'none';
                s.video.removeAttribute('src');
                try { s.video.load(); } catch (_) { }
            }
        });
    }

    const MEDIA_SESSION_ACTIONS = [
        'play', 'pause', 'stop', 'seekbackward', 'seekforward',
        'seekto', 'previoustrack', 'nexttrack', 'skipad',
    ];

    function suppressSystemMediaSession() {
        try {
            if (!('mediaSession' in navigator) || !navigator.mediaSession) return;
            navigator.mediaSession.metadata = null;
            navigator.mediaSession.playbackState = 'none';
            if (typeof navigator.mediaSession.setPositionState === 'function') {
                try { navigator.mediaSession.setPositionState(); } catch (_) { }
            }
            MEDIA_SESSION_ACTIONS.forEach((action) => {
                try { navigator.mediaSession.setActionHandler(action, null); } catch (_) { }
            });
        } catch (_) { }
    }

    function attemptPlaySlide(s) {
        if (!s || globalState.isLandscapeBlocked || s.userPaused) return;
        suppressSystemMediaSession();
        s.video.volume = globalState.volume;
        s.video.muted = globalState.muted;
        s.video.playbackRate = globalState.playbackRate;
        const playPromise = s.video.play();
        if (playPromise && typeof playPromise.catch === 'function') {
            playPromise.catch((err) => {
                // Только при блокировке автозапуска браузером (NotAllowedError) временно глушим до первого жеста
                const isAutoplayBlocked = !err || err.name === 'NotAllowedError';
                if (isAutoplayBlocked && !globalState.muted && !globalState.userManuallyMuted) {
                    globalState.autoMutedByPolicy = true;
                    globalState.muted = true;
                    syncVolumeUIAll();
                    s.video.play().catch(() => { });
                }
            });
        }
    }

    function activateSlide(nextIndex, options = {}) {
        if (nextIndex < 0 || nextIndex >= slides.length) return;
        const isSlideChanged = hasActivatedInitialSlide && nextIndex !== globalState.activeIndex;
        const shouldReset = Boolean(options.resetToStart) || isSlideChanged;
        hasActivatedInitialSlide = true;
        globalState.activeIndex = nextIndex;
        updateNavArrows();
        closeVolumePopovers();

        if (globalState.autoMutedByPolicy && !globalState.userManuallyMuted && shouldReset) {
            globalState.autoMutedByPolicy = false;
            globalState.muted = false;
            syncVolumeUIAll();
        }

        // Подключаем src только для активного шорта и ближайших соседей (не грузим 10 видео сразу)
        syncSlideVideoSources(nextIndex);

        slides.forEach((s, idx) => {
            s.el.classList.toggle('is-active', idx === nextIndex);
            if (idx === nextIndex) {
                s.userPaused = false;
                if (shouldReset) {
                    resetSlideToStart(s);
                    waveAmp = 0;
                } else {
                    updateSlideProgressUI(s);
                }
                if (globalState.isLandscapeBlocked) {
                    s.video.pause();
                    return;
                }
                attemptPlaySlide(s);
            } else {
                s.video.pause();
                if (shouldReset) {
                    resetSlideToStart(s);
                }
            }
        });

        syncAutoMutedClass();
        startWaveLoop();

        // Подгружаем следующую страницу ленты заранее при приближении к концу
        if (feedState.hasMore && !feedState.loading && nextIndex >= slides.length - FEED_PREFETCH_THRESHOLD) {
            loadMoreShorts();
        }
    }

    function scrollToSlide(index) {
        if (slides.length === 0) return;
        const target = slides[clamp(index, 0, slides.length - 1)];
        if (!target || !feedEl) return;
        target.el.scrollIntoView({ behavior: prefersReducedMotion ? 'auto' : 'smooth', block: 'start' });
    }

    function renderFeedState({ kind, title, desc, actionText, actionHref, onAction }) {
        if (!feedEl) return;
        document.body.classList.add('shorts-empty');
        feedEl.innerHTML = '';
        const wrap = document.createElement('div');
        wrap.className = 'shorts-feed-state';
        const card = document.createElement('div');
        card.className = 'shorts-state-card';

        if (kind === 'loading') {
            const spin = document.createElement('div');
            spin.className = 'shorts-state-spinner';
            spin.setAttribute('aria-hidden', 'true');
            card.appendChild(spin);
        }

        const h = document.createElement('h2');
        h.className = 'shorts-state-title';
        h.textContent = title;
        card.appendChild(h);

        if (desc) {
            const p = document.createElement('p');
            p.className = 'shorts-state-desc';
            p.textContent = desc;
            card.appendChild(p);
        }

        if (actionText) {
            if (actionHref) {
                const a = document.createElement('a');
                a.className = 'shorts-state-btn';
                a.href = actionHref;
                a.textContent = actionText;
                card.appendChild(a);
            } else if (typeof onAction === 'function') {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'shorts-state-btn';
                btn.textContent = actionText;
                btn.addEventListener('click', onAction);
                card.appendChild(btn);
            }
        }

        wrap.appendChild(card);
        feedEl.appendChild(wrap);
        updateNavArrows();
    }

    function appendShortCards(cards) {
        if (!feedEl || !Array.isArray(cards) || cards.length === 0) return 0;
        let addedCount = 0;

        cards.forEach((rawCard) => {
            const item = mapShortCard(rawCard);
            if (!Number.isInteger(item.id) || item.id < 1 || feedState.loadedIds.has(item.id)) {
                return;
            }
            feedState.loadedIds.add(item.id);
            const idx = slides.length;
            const ctx = createSlideElement(item, idx);
            feedEl.appendChild(ctx.el);
            slides.push(ctx);
            bindSlideEvents(ctx);
            if (feedState.observer) {
                feedState.observer.observe(ctx.el);
            }
            addedCount += 1;
        });

        if (addedCount > 0) {
            document.body.classList.remove('shorts-empty');
            syncVolumeUIAll();
            syncSpeedUIAll();
            updateNavArrows();
        }
        return addedCount;
    }

    async function fetchFeedPage({ cursor, seed, limit, movieId }) {
        const params = new URLSearchParams();
        params.set('cursor', String(Math.max(0, cursor || 0)));
        params.set('limit', String(limit || FEED_PAGE_SIZE));
        if (seed !== null && seed !== undefined) {
            params.set('seed', String(seed));
        }
        if (movieId !== null && movieId !== undefined) {
            params.set('movie_id', String(movieId));
        }
        const res = await apiFetch(`/api/shorts/feed?${params.toString()}`, { method: 'GET' });
        if (!res || !res.ok) {
            throw new Error(`HTTP_${res ? res.status : 0}`);
        }
        return res.json();
    }

    async function loadMoreShorts() {
        if (feedState.loading || !feedState.hasMore) return;
        feedState.loading = true;
        try {
            const data = await fetchFeedPage({
                cursor: feedState.nextCursor,
                seed: feedState.seed,
                limit: FEED_PAGE_SIZE,
                movieId: feedState.movieIdFilter,
            });
            if (typeof data.seed === 'number') {
                feedState.seed = data.seed;
            }
            feedState.hasMore = Boolean(data.has_more);
            feedState.nextCursor = data.next_cursor !== null && data.next_cursor !== undefined
                ? Number(data.next_cursor)
                : feedState.nextCursor + (Array.isArray(data.items) ? data.items.length : 0);
            appendShortCards(data.items || []);
        } catch (_) {
            // При подгрузке хвоста тихо оставляем текущие слайды доступными
        } finally {
            feedState.loading = false;
        }
    }

    async function refreshUserShortStates() {
        if (slides.length === 0) return;

        if (!isAuthenticated()) {
            slides.forEach((s) => {
                s.data.myReaction = 0;
                s.data.liked = false;
                s.data.saved = false;
                updateLikeVisual(s);
                updateSaveVisual(s);
            });
            return;
        }

        const updates = new Map();
        try {
            if (feedState.seed !== null) {
                const limit = Math.min(50, Math.max(FEED_PAGE_SIZE, slides.length));
                const data = await fetchFeedPage({
                    cursor: 0,
                    seed: feedState.seed,
                    limit,
                    movieId: feedState.movieIdFilter,
                });
                (data.items || []).forEach((c) => updates.set(Number(c.shorts_id), c));
            }
            if (feedState.initialShortId && !updates.has(feedState.initialShortId)) {
                const r = await apiFetch(`/api/shorts/${encodeURIComponent(feedState.initialShortId)}`, { method: 'GET' });
                if (r && r.ok) {
                    const c = await r.json().catch(() => null);
                    if (c && c.shorts_id) updates.set(Number(c.shorts_id), c);
                }
            }
        } catch (_) {
            return;
        }

        slides.forEach((s) => {
            const fresh = updates.get(s.data.id);
            if (!fresh) return;
            s.data.myReaction = Number(fresh.my_reaction) || 0;
            s.data.liked = s.data.myReaction === 1;
            s.data.likes = Math.max(0, Number(fresh.likes) || 0);
            s.data.dislikes = Math.max(0, Number(fresh.dislikes) || 0);
            s.data.moviePoints = Number(fresh.movie_points) || 0;
            s.data.saved = Boolean(fresh.is_saved);
            updateLikeVisual(s);
            updateSaveVisual(s);
        });
    }

    let lastAuthUid = null;

    function getCurrentAuthIdentity() {
        if (!window.BochflixAuth) return null;
        if (typeof window.BochflixAuth.getState === 'function') {
            const st = window.BochflixAuth.getState();
            return st && st.authenticated ? (st.uid || st.username || 'auth') : null;
        }
        return isAuthenticated() ? 'auth' : null;
    }

    function saveFeedSessionCache(payload) {
        try {
            if (!window.sessionStorage) return;
            window.sessionStorage.setItem(SHORTS_FEED_CACHE_KEY, JSON.stringify({
                ts: Date.now(),
                movieIdFilter: feedState.movieIdFilter,
                initialShortId: feedState.initialShortId,
                seed: payload.seed,
                hasMore: payload.hasMore,
                nextCursor: payload.nextCursor,
                items: payload.items,
            }));
        } catch (_) { }
    }

    function loadFeedSessionCache() {
        try {
            if (!window.sessionStorage) return null;
            const raw = window.sessionStorage.getItem(SHORTS_FEED_CACHE_KEY);
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            if (!parsed || !Array.isArray(parsed.items) || parsed.items.length === 0) return null;
            if (Date.now() - Number(parsed.ts || 0) > FEED_CACHE_TTL_MS) return null;
            if (parsed.movieIdFilter !== feedState.movieIdFilter || parsed.initialShortId !== feedState.initialShortId) {
                return null;
            }
            return parsed;
        } catch (_) {
            return null;
        }
    }

    async function loadInitialFeed() {
        if (!feedEl) return;
        feedState.loading = true;
        feedState.seed = null;
        feedState.nextCursor = 0;
        feedState.hasMore = true;
        feedState.loadedIds.clear();
        slides.forEach((s) => {
            try { s.video.pause(); } catch (_) { }
        });
        slides.length = 0;
        hasActivatedInitialSlide = false;
        globalState.activeIndex = 0;

        renderFeedState({
            kind: 'loading',
            title: 'Загрузка Кино-shorts...',
            desc: 'Подбираем короткие моменты из фильмов BOCHFLIX',
        });

        await waitForAuthInit();
        lastAuthUid = getCurrentAuthIdentity();

        // Разбираем параметры URL: ?id=<shorts_id> (переход по ссылке шеринга) и ?movie_id=<movie_id>
        try {
            const params = new URLSearchParams(window.location.search || '');
            const rawId = params.get('id');
            const rawMovieId = params.get('movie_id');
            feedState.initialShortId = rawId && /^\d+$/.test(rawId) && Number(rawId) >= 1 ? Number(rawId) : null;
            feedState.movieIdFilter = rawMovieId && /^\d+$/.test(rawMovieId) && Number(rawMovieId) >= 1 ? Number(rawMovieId) : null;
        } catch (_) {
            feedState.initialShortId = null;
            feedState.movieIdFilter = null;
        }

        try {
            const initialCards = [];

            if (feedState.initialShortId !== null) {
                const detailRes = await apiFetch(`/api/shorts/${encodeURIComponent(feedState.initialShortId)}`, { method: 'GET' });
                if (detailRes && detailRes.ok) {
                    const detailCard = await detailRes.json().catch(() => null);
                    if (detailCard && detailCard.shorts_id) {
                        initialCards.push(detailCard);
                    }
                } else if (detailRes && detailRes.status === 404) {
                    showToast('Шортс по ссылке не найден');
                }
            }

            const feedData = await fetchFeedPage({
                cursor: 0,
                seed: null,
                limit: FEED_PAGE_SIZE,
                movieId: feedState.movieIdFilter,
            });
            feedState.seed = typeof feedData.seed === 'number' ? feedData.seed : null;
            feedState.hasMore = Boolean(feedData.has_more);
            feedState.nextCursor = feedData.next_cursor !== null && feedData.next_cursor !== undefined
                ? Number(feedData.next_cursor)
                : (Array.isArray(feedData.items) ? feedData.items.length : 0);

            (feedData.items || []).forEach((c) => initialCards.push(c));

            feedEl.innerHTML = '';
            const appended = appendShortCards(initialCards);

            if (appended === 0) {
                renderFeedState({
                    kind: 'empty',
                    title: 'Шортсы пока не добавлены',
                    desc: 'Добавьте короткие видео через утилиту manage_db.py — они сразу появятся в ленте.',
                    actionText: 'На главную',
                    actionHref: 'index.html',
                });
                return;
            }

            saveFeedSessionCache({
                seed: feedState.seed,
                hasMore: feedState.hasMore,
                nextCursor: feedState.nextCursor,
                items: initialCards,
            });

            activateSlide(0, { resetToStart: false });
            syncAsideAutoCollapse();
        } catch (err) {
            const isRateLimited = Boolean(err && String(err.message || '') === 'HTTP_429');
            const cached = loadFeedSessionCache();
            if (cached && cached.items && cached.items.length > 0) {
                feedState.seed = typeof cached.seed === 'number' ? cached.seed : null;
                feedState.hasMore = Boolean(cached.hasMore);
                feedState.nextCursor = Number(cached.nextCursor) || cached.items.length;
                feedEl.innerHTML = '';
                const appendedCached = appendShortCards(cached.items);
                if (appendedCached > 0) {
                    activateSlide(0, { resetToStart: false });
                    syncAsideAutoCollapse();
                    if (isRateLimited) {
                        showToast('Слишком частые обновления — показан кэш');
                    }
                    return;
                }
            }

            renderFeedState(
                isRateLimited
                    ? {
                        kind: 'error',
                        title: 'Слишком частые запросы',
                        desc: 'Сервер временно ограничил частоту обновлений. Подождите пару секунд и попробуйте снова.',
                        actionText: 'Повторить',
                        onAction: () => loadInitialFeed(),
                    }
                    : {
                        kind: 'error',
                        title: 'Не удалось загрузить ленту',
                        desc: 'Проверьте соединение с сервером и попробуйте снова.',
                        actionText: 'Повторить',
                        onAction: () => loadInitialFeed(),
                    }
            );
        } finally {
            feedState.loading = false;
        }
    }

    function setupFeed() {
        if (!feedEl) return;

        updateNavArrows();

        if ('IntersectionObserver' in window) {
            feedState.observer = new IntersectionObserver(
                (entries) => {
                    entries.forEach((entry) => {
                        if (entry.isIntersecting && entry.intersectionRatio >= 0.65) {
                            const idx = parseInt(entry.target.dataset.shortIndex, 10);
                            if (Number.isFinite(idx) && idx !== globalState.activeIndex) {
                                activateSlide(idx, { resetToStart: true });
                            }
                        }
                    });
                },
                { root: feedEl, threshold: [0.65] }
            );
        }

        // Резервная синхронизация при очень быстром свайпе (гарантирует старт видео с 00:00)
        const syncSnappedSlide = () => {
            if (slides.length === 0) return;
            const h = feedEl.clientHeight;
            if (!h) return;
            const idx = clamp(Math.round(feedEl.scrollTop / h), 0, slides.length - 1);
            if (idx !== globalState.activeIndex) {
                activateSlide(idx, { resetToStart: true });
            }
        };
        let scrollSnapTimer = null;
        feedEl.addEventListener('scroll', () => {
            clearTimeout(scrollSnapTimer);
            scrollSnapTimer = setTimeout(syncSnappedSlide, 110);
        }, { passive: true });
        feedEl.addEventListener('scrollend', () => {
            clearTimeout(scrollSnapTimer);
            syncSnappedSlide();
        }, { passive: true });

        if (typeof ResizeObserver === 'function') {
            const ro = new ResizeObserver(() => {
                const active = slides[globalState.activeIndex];
                if (active) syncWaveCanvasSize(active);
            });
            ro.observe(feedEl);
        }

        if (btnPrev) {
            btnPrev.addEventListener('click', () => scrollToSlide(globalState.activeIndex - 1));
        }
        if (btnNext) {
            btnNext.addEventListener('click', () => scrollToSlide(globalState.activeIndex + 1));
        }
        if (speed2xPill) {
            speed2xPill.addEventListener('click', (e) => {
                e.stopPropagation();
                exit2xToNormal(true);
            });
        }

        // Реактивная синхронизация лайков/сохранений при входе или выходе из аккаунта прямо на странице шортсов
        document.addEventListener('bochflix:auth-change', (ev) => {
            const detail = (ev && ev.detail) || {};
            const nextUid = detail.authenticated ? (detail.uid || detail.username || 'auth') : null;
            if (nextUid === lastAuthUid) return;
            lastAuthUid = nextUid;
            if (slides.length > 0) {
                refreshUserShortStates();
                const active = slides[globalState.activeIndex];
                if (active && isAuthenticated() && active.recWatchedSec >= SHORT_HISTORY_TRACK_SEC) {
                    recordShortHistoryIfAuthed(active);
                }
            }
        });

        // Автоматическое возвращение звука после первого реального пользовательского жеста (игнорируем системные хоткеи вроде Cmd+R)
        const IGNORED_UNMUTE_KEYS = new Set([
            'Meta', 'Control', 'Alt', 'Shift', 'CapsLock', 'Tab', 'Escape',
            'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'F8', 'F9', 'F10', 'F11', 'F12',
        ]);
        ['pointerdown', 'click', 'touchstart', 'keydown'].forEach((evtName) => {
            document.addEventListener(evtName, (e) => {
                if (evtName === 'keydown') {
                    if (e.metaKey || e.ctrlKey || e.altKey || IGNORED_UNMUTE_KEYS.has(e.key)) {
                        return;
                    }
                }
                if (e.target && e.target.closest && (
                    e.target.closest('.glass-btn--volume')
                    || e.target.closest('.volume-mute-mini')
                    || e.target.closest('.short-sound-hint')
                )) {
                    return;
                }
                const onVideoSurface = Boolean(e.target && e.target.closest && e.target.closest('.short-gesture-layer'));
                restoreAudioAfterGesture(onVideoSurface);
            }, { passive: true, capture: true });
        });

        document.addEventListener('click', (e) => {
            if (!e.target.closest('.volume-control')) {
                closeVolumePopovers();
            }
        });

        document.addEventListener('visibilitychange', () => {
            if (document.hidden) {
                slides.forEach((s) => s.video.pause());
            } else if (slides.length > 0) {
                activateSlide(globalState.activeIndex, { resetToStart: false });
            }
        });

        // Хоткеи для десктопа (Стрелки вверх/вниз, M — звук, Escape — закрыть модалки, удержание Пробела — 2x)
        let spaceDown = false;
        let spaceTimer = null;
        let spaceUsed2x = false;

        document.addEventListener('keydown', (e) => {
            if (document.body.classList.contains('auth-modal-open') || document.body.classList.contains('profile-modal-open')) return;
            if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA')) return;

            if (e.code === 'Escape') {
                if (isSpeedModalOpen()) {
                    closeSpeedModal();
                    return;
                }
                if (isShareModalOpen()) {
                    closeShareModal();
                    return;
                }
            }
            if (slides.length === 0) return;
            if (e.code === 'ArrowDown') {
                e.preventDefault();
                scrollToSlide(globalState.activeIndex + 1);
                return;
            }
            if (e.code === 'ArrowUp') {
                e.preventDefault();
                scrollToSlide(globalState.activeIndex - 1);
                return;
            }
            if (e.code === 'KeyM') {
                e.preventDefault();
                toggleGlobalMute();
                return;
            }
            if (e.code === 'Space') {
                e.preventDefault();
                if (e.repeat || spaceDown) return;
                spaceDown = true;
                spaceUsed2x = false;
                spaceTimer = setTimeout(() => {
                    spaceUsed2x = true;
                    enter2xMode(false);
                }, 260);
            }
        });

        document.addEventListener('keyup', (e) => {
            if (document.body.classList.contains('auth-modal-open') || document.body.classList.contains('profile-modal-open')) return;
            if (e.code !== 'Space' || !spaceDown) return;
            e.preventDefault();
            clearTimeout(spaceTimer);
            spaceDown = false;
            if (spaceUsed2x) {
                exit2xToNormal(false);
            } else {
                const active = slides[globalState.activeIndex];
                if (active) toggleSlidePlayPause(active);
            }
        });

        loadInitialFeed();
    }

    setupOrientationLock();
    setupNavigation();
    setupSpeedModal();
    setupShareModal();
    setupMobileTimeline();
    setupFeed();
})();

/**
 * ==============================================================================
 * BOCHFLIX — LIBRARY PAGE (library.js)
 * ==============================================================================
 * Вынесенная логика разделов пользователя:
 * - Разделы: «Продолжить просмотр», «Избранное», «Смотреть позже», «История просмотра».
 * - Пользователь самостоятельно переключается между разделами (по умолчанию «Избранное»).
 * - Карточки оформлены по образцу главной страницы (трек + 2-этапный hover).
 * - Пагинация: limit <= 50 (20), остановка на has_more === false или пустом ответе,
 *   не более 2 повторов на сбой (0 повторов на 4xx) с кнопкой «Повторить».
 * - Виджет шеринга избранного из Project_29 с Web Share API и фоллбэком,
 *   а также режим просмотра по публичной ссылке (?share=<token>).
 */
(function (global) {
    'use strict';

    const DEFAULT_LIMIT = 20;
    const MAX_LIMIT = 50;
    const MAX_RETRIES = 2;
    const DEFAULT_RETRY_DELAYS = [1500, 3000];
    const DEFAULT_POSTER = '../IMAGES/error_items/error_items-img/bochflix-test-img-2.jpg';
    const ASIDE_COLLAPSED_KEY = 'bochflix_aside_collapsed';
    const DEFAULT_TAB = 'favorites';

    const TAB_LABELS = {
        continue: 'Продолжить просмотр',
        favorites: 'Избранное',
        'watch-later': 'Смотреть позже',
        history: 'История просмотра',
    };

    function clampLimit(limit) {
        const n = Number(limit);
        if (!Number.isInteger(n) || n < 1) return DEFAULT_LIMIT;
        return Math.min(n, MAX_LIMIT);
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

    function escapeHtml(str) {
        if (str === null || str === undefined) return '';
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#039;');
    }

    function getApiBaseUrl() {
        if (global.BOCHFLIX_API_URL) {
            return global.BOCHFLIX_API_URL.replace(/\/+$/, '');
        }
        if (global.location && global.location.protocol && global.location.protocol.startsWith('http')) {
            if (['8080', '80', '443', ''].includes(global.location.port)) {
                return '';
            }
            const hostname = global.location.hostname || '127.0.0.1';
            return `http://${hostname}:8000`;
        }
        return 'http://127.0.0.1:8000';
    }

    function resolveUrl(url) {
        if (!url) return '';
        if (/^(https?:)?\/\//i.test(url) || url.startsWith('data:') || url.startsWith('..')) {
            return url;
        }
        const cleanPath = url.startsWith('/') ? url : `/${url}`;
        const base = getApiBaseUrl();
        return base ? `${base}${cleanPath}` : cleanPath;
    }

    /**
     * Контроллер постраничной загрузки с защитой от лавины запросов.
     */
    function createSectionPaginator(options) {
        const opts = options || {};
        const limit = clampLimit(opts.limit || DEFAULT_LIMIT);
        const maxRetries = Number.isInteger(opts.maxRetries) ? opts.maxRetries : MAX_RETRIES;
        const retryDelays = Array.isArray(opts.retryDelays) ? opts.retryDelays : DEFAULT_RETRY_DELAYS;
        const fetchFn = opts.fetchFn;
        const waitFn = opts.waitFn || ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));

        const state = {
            items: [],
            offset: 0,
            limit,
            hasMore: true,
            loadedOnce: false,
            loading: false,
            error: null,
        };

        async function loadNextPage() {
            if (state.loading || !state.hasMore) {
                return { ok: false, skipped: true, state };
            }
            if (typeof fetchFn !== 'function') {
                return { ok: false, skipped: true, state };
            }

            state.loading = true;
            state.error = null;

            let attempt = 0;
            try {
                while (true) {
                    let res = null;
                    let networkErr = null;
                    try {
                        res = await fetchFn(state.offset, state.limit);
                    } catch (err) {
                        networkErr = err;
                    }

                    if (res && res.ok) {
                        const data = typeof res.json === 'function' ? await res.json().catch(() => null) : res;
                        const batch = data && Array.isArray(data.items) ? data.items : [];
                        const serverLimit = data && Number.isInteger(Number(data.limit)) && Number(data.limit) > 0
                            ? Math.min(Number(data.limit), MAX_LIMIT)
                            : state.limit;

                        state.items = state.items.concat(batch);
                        state.offset += batch.length;
                        state.loadedOnce = true;

                        if (batch.length === 0 || (data && data.has_more === false) || batch.length < serverLimit) {
                            state.hasMore = false;
                        } else {
                            state.hasMore = Boolean(data && data.has_more);
                        }
                        return { ok: true, items: batch, state };
                    }

                    const status = res ? Number(res.status) : 0;
                    if (status >= 400 && status < 500 && status !== 429) {
                        state.error = typeof opts.formatHttpError === 'function'
                            ? opts.formatHttpError(status)
                            : `Ошибка запроса (${status})`;
                        return { ok: false, status, retried: attempt, state };
                    }

                    if (attempt >= maxRetries) {
                        state.error = networkErr
                            ? 'Нет связи с сервером'
                            : `Не удалось загрузить данные (${status || 'ошибка сети'})`;
                        return { ok: false, status, retried: attempt, state };
                    }

                    const delayMs = retryDelays[Math.min(attempt, retryDelays.length - 1)] || 1500;
                    attempt += 1;
                    await waitFn(delayMs);
                }
            } finally {
                state.loading = false;
            }
        }

        function reset() {
            state.items = [];
            state.offset = 0;
            state.hasMore = true;
            state.loadedOnce = false;
            state.loading = false;
            state.error = null;
        }

        return {
            state,
            loadNextPage,
            reset,
        };
    }

    function isAuthenticated() {
        return Boolean(
            global.BochflixAuth
            && typeof global.BochflixAuth.isAuthenticated === 'function'
            && global.BochflixAuth.isAuthenticated()
        );
    }

    function buildEndpointFetchFn(baseUrl) {
        return (offset, limit) => {
            const sep = baseUrl.includes('?') ? '&' : '?';
            const url = `${baseUrl}${sep}limit=${encodeURIComponent(limit)}&offset=${encodeURIComponent(offset)}`;
            return global.BochflixAuth.apiFetch(url, {
                method: 'GET',
                headers: { Accept: 'application/json' },
            });
        };
    }

    const SECTIONS = {
        continue: {
            key: 'continue',
            endpoint: '/api/user/history?unfinished_only=true',
            emptyText: 'Нет незавершённых просмотров.',
            isHistory: true,
        },
        favorites: {
            key: 'favorites',
            endpoint: '/api/user/favorites',
            emptyText: 'В избранном пока пусто.',
            isHistory: false,
        },
        'watch-later': {
            key: 'watch-later',
            endpoint: '/api/user/watch-later',
            emptyText: 'Список «Смотреть позже» пока пуст.',
            isHistory: false,
        },
        history: {
            key: 'history',
            endpoint: '/api/user/history',
            emptyText: 'История просмотра пока пуста.',
            isHistory: true,
        },
    };

    const SHORTS_SUBSECTIONS = {
        favorites: {
            kind: 'favorites',
            paginatorKey: 'shorts_favorites',
            endpoint: '/api/user/shorts/saved',
            blockId: 'favorites-shorts-block',
            sliderId: 'slider-favorites-shorts',
            stateId: 'state-favorites-shorts',
            countId: 'favorites-shorts-count',
            prevBtnId: 'btn-fav-shorts-prev',
            nextBtnId: 'btn-fav-shorts-next',
            emptyText: 'Сохранённых Shorts пока нет.',
            removeLabel: 'Убрать шортс из избранного',
        },
        history: {
            kind: 'history',
            paginatorKey: 'shorts_history',
            endpoint: '/api/user/shorts/history',
            blockId: 'history-shorts-block',
            sliderId: 'slider-history-shorts',
            stateId: 'state-history-shorts',
            countId: 'history-shorts-count',
            prevBtnId: 'btn-hist-shorts-prev',
            nextBtnId: 'btn-hist-shorts-next',
            clearBtnId: 'btn-clear-shorts-history',
            emptyText: 'История просмотренных Shorts пока пуста.',
            removeLabel: 'Удалить шортс из истории',
        },
    };

    function normalizeTab(tabKey) {
        const clean = String(tabKey || '').trim().toLowerCase();
        return Object.prototype.hasOwnProperty.call(SECTIONS, clean) ? clean : DEFAULT_TAB;
    }

    const paginators = {};
    let activeTab = DEFAULT_TAB;
    let shareState = { enabled: false, token: null, share_url: null, loaded: false, busy: false, loadingLink: false };
    let shareWidgetCtrl = null;
    const SHARE_OG_IMAGE_URL = '../IMAGES/og/bochflix-share-og.png';
    let cachedShareImageFile = null;
    let shareImagePreloadPromise = null;

    function preloadShareImageFile() {
        if (cachedShareImageFile) return Promise.resolve(cachedShareImageFile);
        if (shareImagePreloadPromise) return shareImagePreloadPromise;
        if (typeof global.fetch !== 'function' || typeof global.File !== 'function') {
            return Promise.resolve(null);
        }
        shareImagePreloadPromise = Promise.resolve()
            .then(() => global.fetch(SHARE_OG_IMAGE_URL, { credentials: 'same-origin' }))
            .then((res) => (res && res.ok && typeof res.blob === 'function' ? res.blob() : null))
            .then((blob) => {
                if (!blob || blob.size === 0) return null;
                cachedShareImageFile = new global.File([blob], 'bochflix-share.png', {
                    type: blob.type || 'image/png',
                });
                return cachedShareImageFile;
            })
            .catch(() => null)
            .then((file) => {
                if (!file) shareImagePreloadPromise = null;
                return file;
            });
        return shareImagePreloadPromise;
    }

    function getPublicShareTokenFromUrl() {
        try {
            if (!global.location || typeof global.location.search !== 'string') return '';
            const params = new URLSearchParams(global.location.search);
            return (params.get('share') || '').trim();
        } catch (_) {
            return '';
        }
    }

    function buildFullShareUrl(token) {
        if (!token) return '';
        const origin = (global.location && global.location.origin && /^https?:/i.test(global.location.origin))
            ? global.location.origin
            : '';
        return `${origin}/HTML/library.html?share=${encodeURIComponent(token)}`;
    }

    function getPaginator(sectionKey) {
        if (sectionKey === 'public_favorites') {
            if (!paginators.public_favorites) {
                const token = getPublicShareTokenFromUrl();
                paginators.public_favorites = createSectionPaginator({
                    limit: DEFAULT_LIMIT,
                    formatHttpError: (st) => (st === 404
                        ? 'Ссылка недействительна или владелец закрыл доступ.'
                        : `Ошибка загрузки списка (${st})`),
                    fetchFn: (offset, limit) => {
                        const base = getApiBaseUrl();
                        const url = `${base}/api/public/favorites/${encodeURIComponent(token)}?limit=${encodeURIComponent(limit)}&offset=${encodeURIComponent(offset)}`;
                        const fetchImpl = typeof global.fetch === 'function' ? global.fetch.bind(global) : null;
                        if (!fetchImpl) return Promise.resolve({ ok: false, status: 500 });
                        return fetchImpl(url, {
                            method: 'GET',
                            headers: { Accept: 'application/json' },
                        });
                    },
                });
            }
            return paginators.public_favorites;
        }
        if (!paginators[sectionKey]) {
            const subCfg = Object.values(SHORTS_SUBSECTIONS).find((c) => c.paginatorKey === sectionKey);
            const endpoint = subCfg ? subCfg.endpoint : SECTIONS[sectionKey].endpoint;
            paginators[sectionKey] = createSectionPaginator({
                limit: DEFAULT_LIMIT,
                fetchFn: buildEndpointFetchFn(endpoint),
            });
        }
        return paginators[sectionKey];
    }

    function resolveActiveTabFromHash() {
        const raw = String((global.location && global.location.hash) || '').replace(/^#/, '').trim().toLowerCase();
        return normalizeTab(raw);
    }

    function shouldSectionBeVisible(sectionKey) {
        return activeTab === sectionKey;
    }

    function updateAllEmptyBanner() {
        const emptyAllEl = document.getElementById('library-all-empty');
        if (emptyAllEl) {
            emptyAllEl.hidden = true;
        }
    }

    function syncSidebarActiveState() {
        document.querySelectorAll('.aside-item[data-lib-tab]').forEach((el) => {
            el.classList.toggle('is-active', el.getAttribute('data-lib-tab') === activeTab);
        });
        document.querySelectorAll('.header__center-item[data-lib-tab]').forEach((el) => {
            el.classList.toggle('is-active', el.getAttribute('data-lib-tab') === 'favorites');
        });
        document.querySelectorAll('.aside-item--mobile[data-lib-tab]').forEach((el) => {
            const tab = el.getAttribute('data-lib-tab');
            const isFav = tab === 'favorites';
            el.classList.toggle('is-active', isFav);
            const icon = typeof el.querySelector === 'function' ? el.querySelector('img') : null;
            if (icon && isFav) {
                icon.src = '../IMAGES/icons/favorites.svg';
            }
        });
    }

    function applyTabSelection(tabKey, animateSwitch) {
        activeTab = normalizeTab(tabKey);
        const sectionsEl = document.getElementById('library-sections');
        if (sectionsEl) {
            if (sectionsEl.classList && typeof sectionsEl.classList.add === 'function') {
                sectionsEl.classList.add('library-sections--single');
            }
            if (animateSwitch && sectionsEl.classList) {
                sectionsEl.classList.remove('main__view--entering');
                void sectionsEl.offsetWidth;
                sectionsEl.classList.add('main__view--entering');
            }
        }

        document.querySelectorAll('.library-tab').forEach((btn) => {
            const isSel = btn.getAttribute('data-tab') === activeTab;
            btn.classList.toggle('is-active', isSel);
            btn.setAttribute('aria-selected', String(isSel));
        });

        Object.keys(SECTIONS).forEach((key) => {
            const secEl = document.getElementById(`section-${key}`);
            if (!secEl) return;
            secEl.hidden = !shouldSectionBeVisible(key);
        });

        document.querySelectorAll('.main__standart-card--item').forEach((card) => {
            if (card.classList) card.classList.remove('is-dragging');
            if (card.dataset) delete card.dataset.suppressClick;
        });

        if (!getPublicShareTokenFromUrl()) {
            const tabLabel = TAB_LABELS[activeTab] || TAB_LABELS[DEFAULT_TAB];
            const mobileTitleEl = typeof document.querySelector === 'function'
                ? document.querySelector('.header__right-title--mobile')
                : null;
            if (mobileTitleEl) {
                mobileTitleEl.textContent = tabLabel;
            }
            if (typeof document !== 'undefined' && 'title' in document) {
                document.title = `${tabLabel} — BOCHFLIX`;
            }
        }

        syncSidebarActiveState();
        if (global.BochflixNav && typeof global.BochflixNav.syncPill === 'function') {
            global.BochflixNav.syncPill(Boolean(animateSwitch));
        }
        if (shareWidgetCtrl) {
            shareWidgetCtrl.syncVisibility();
        }
        updateAllEmptyBanner();
    }

    function selectTab(tabKey) {
        const key = normalizeTab(tabKey);
        const changed = key !== activeTab;
        applyTabSelection(key, changed);
        if (global.history && global.history.replaceState) {
            global.history.replaceState(null, '', `library.html#${key}`);
        }
        if (isAuthenticated()) {
            refreshVisibleSections();
        }
    }

    /**
     * Создаёт карточку фильма строго по шаблону главной страницы (.main__standart-card--item).
     */
    function createLibraryCard(item, sectionCfg) {
        const posterUrl = item.poster_url ? resolveUrl(item.poster_url) : DEFAULT_POSTER;
        const infoUrl = `information.html?id=${encodeURIComponent(item.id)}`;
        const qp = [`id=${encodeURIComponent(item.id)}`];
        const epSeason = Number(item.season);
        const epNum = Number(item.episode);
        const hasEpisode = Boolean(
            sectionCfg.isHistory
            && item.is_series
            && Number.isInteger(epSeason) && epSeason >= 1
            && Number.isInteger(epNum) && epNum >= 1
        );
        if (hasEpisode) {
            qp.push(`season=${encodeURIComponent(epSeason)}`);
            qp.push(`episode=${encodeURIComponent(epNum)}`);
        }
        const savedPos = Math.floor(Number(item.position));
        if (sectionCfg.isHistory && item.finished === false && Number.isFinite(savedPos) && savedPos > 0) {
            qp.push(`t=${encodeURIComponent(savedPos)}`);
        }
        const videoUrl = `movie.html?${qp.join('&')}`;

        const isFav = global.BochflixUserData ? global.BochflixUserData.isFavorite(item.id) : false;
        const isWl = global.BochflixUserData ? global.BochflixUserData.isWatchLater(item.id) : false;

        const card = document.createElement('a');
        card.href = sectionCfg.isHistory ? videoUrl : infoUrl;
        card.draggable = false;
        card.className = 'main__standart-card--item bochflix-card-item';
        card.setAttribute('data-id', String(item.id));
        card.setAttribute('data-pnr', item.pnr || '');
        card.setAttribute('title', item.title || '');
        card.addEventListener('dragstart', (e) => e.preventDefault());

        const removeHistoryHtml = sectionCfg.isHistory
            ? `<button class="main__card-btn--remove-history" type="button" aria-label="Удалить из истории" data-action="remove-history" title="Удалить из истории"><svg class="main__card-btn--remove-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="6" y1="6" x2="18" y2="18"></line><line x1="18" y1="6" x2="6" y2="18"></line></svg></button>`
            : '';

        let historyBadgeHtml = '';
        if (sectionCfg.isHistory) {
            if (item.finished === false && Number.isFinite(savedPos) && savedPos > 0) {
                const badgeText = hasEpisode
                    ? `${epSeason > 1 ? `S${epSeason}E${epNum}` : `${epNum} сер.`} · ${formatTime(savedPos)}`
                    : formatTime(savedPos);
                historyBadgeHtml = `<span class="library-card-badge">${escapeHtml(badgeText)}</span>`;
            } else if (item.finished === true) {
                historyBadgeHtml = '<span class="library-card-badge library-card-badge--done">Просмотрено</span>';
            }
        }

        const listActionButtonsHtml = sectionCfg.readOnly
            ? ''
            : `
            <button class="main__card-btn--watch-later${isWl ? ' is-watch-later' : ''}" type="button" aria-label="Смотреть позже" data-action="watch-later" title="Смотреть позже">
                <img src="${isWl ? '../IMAGES/icons/watch-later.svg' : '../IMAGES/icons/watch-later_line.svg'}" alt="" class="main__card-btn--wl-icon">
            </button>
            <button class="main__card-btn--fav${isFav ? ' is-favorite' : ''}" type="button" aria-label="Добавить в избранное" data-action="favorite" title="Добавить в избранное">
                <img src="${isFav ? '../IMAGES/icons/favorites.svg' : '../IMAGES/icons/favorites_line.svg'}" alt="" class="main__card-btn--fav-icon">
            </button>`;

        card.innerHTML = `
            <img class="bochflix-card-poster"
                 src="${escapeHtml(posterUrl)}"
                 alt="${escapeHtml(item.title || '')}"
                 draggable="false"
                 onerror="this.onerror=null; this.src='${DEFAULT_POSTER}';">
            ${historyBadgeHtml}
            ${removeHistoryHtml}
            ${listActionButtonsHtml}
            <button class="main__card-btn--watch" type="button" data-action="watch">Смотреть</button>
        `;

        let clickHandledAt = 0;
        let pressState = null;

        card.addEventListener('mousedown', (e) => {
            if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
                pressState = null;
                return;
            }
            if (e.target && e.target.closest && e.target.closest('.main__card-btn--fav, .main__card-btn--watch-later, [data-action="remove-history"], [data-action="favorite"], [data-action="watch-later"]')) {
                pressState = null;
                return;
            }
            pressState = {
                x: Number(e.clientX) || 0,
                y: Number(e.clientY) || 0,
                ts: Date.now(),
                isWatch: Boolean(e.target && e.target.closest && e.target.closest('.main__card-btn--watch, [data-action="watch"]')),
            };
        });

        card.addEventListener('mouseup', (e) => {
            const pending = pressState;
            pressState = null;
            if (!pending || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
            if (card.dataset.suppressClick === 'true') return;
            const dx = Math.abs((Number(e.clientX) || 0) - pending.x);
            const dy = Math.abs((Number(e.clientY) || 0) - pending.y);
            const dt = Date.now() - pending.ts;
            if (dx <= 14 && dy <= 14 && dt < 650) {
                setTimeout(() => {
                    if (Date.now() - clickHandledAt > 50 && card.dataset.suppressClick !== 'true') {
                        navigatePage((pending.isWatch || sectionCfg.isHistory) ? videoUrl : infoUrl);
                    }
                }, 0);
            }
        });

        card.addEventListener('click', (e) => {
            clickHandledAt = Date.now();
            pressState = null;
            if (card.dataset.suppressClick === 'true') {
                e.preventDefault();
                e.stopPropagation();
                return;
            }
            const removeBtn = e.target.closest('[data-action="remove-history"]');
            if (removeBtn) {
                e.preventDefault();
                e.stopPropagation();
                removeHistoryEntry(item.id);
                return;
            }
            const favBtn = e.target.closest('.main__card-btn--fav, [data-action="favorite"]');
            if (favBtn) {
                e.preventDefault();
                e.stopPropagation();
                if (global.BochflixUserData) {
                    global.BochflixUserData.toggleFavorite(item.id, favBtn);
                }
                return;
            }
            const wlBtn = e.target.closest('.main__card-btn--watch-later, [data-action="watch-later"]');
            if (wlBtn) {
                e.preventDefault();
                e.stopPropagation();
                if (global.BochflixUserData) {
                    global.BochflixUserData.toggleWatchLater(item.id, wlBtn);
                }
                return;
            }
            const watchBtn = e.target.closest('.main__card-btn--watch, [data-action="watch"]');
            if (watchBtn) {
                e.preventDefault();
                e.stopPropagation();
                navigatePage(videoUrl);
                return;
            }
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
                return;
            }
            e.preventDefault();
            navigatePage(sectionCfg.isHistory ? videoUrl : infoUrl);
        });

        return card;
    }

    function renderSection(sectionKey, paginatorOverride, cfgOverride) {
        const cfg = cfgOverride || SECTIONS[sectionKey];
        const p = paginatorOverride || getPaginator(sectionKey);
        const secEl = document.getElementById(`section-${sectionKey}`);
        const gridEl = document.getElementById(`grid-${sectionKey}`);
        const footerEl = document.getElementById(`footer-${sectionKey}`);
        if (!gridEl || !footerEl) return;

        gridEl.innerHTML = '';
        footerEl.innerHTML = '';

        if (sectionKey === 'history') {
            const clearBtn = document.getElementById('btn-clear-history');
            if (clearBtn) {
                clearBtn.hidden = p.state.items.length === 0;
            }
        }

        if (secEl && !cfg.readOnly) {
            secEl.hidden = !shouldSectionBeVisible(sectionKey);
        }

        if (p.state.items.length > 0) {
            const frag = document.createDocumentFragment();
            p.state.items.forEach((item) => {
                frag.appendChild(createLibraryCard(item, cfg));
            });
            gridEl.appendChild(frag);
        } else if (p.state.loadedOnce && !p.state.error && (activeTab === sectionKey || cfg.readOnly)) {
            const empty = document.createElement('div');
            empty.className = 'library-section__empty';
            empty.textContent = cfg.emptyText;
            footerEl.appendChild(empty);
        }

        if (p.state.error) {
            const errBox = document.createElement('div');
            errBox.className = 'library-section__error';
            const msg = document.createElement('span');
            msg.textContent = p.state.error;
            errBox.appendChild(msg);
            if (!cfg.readOnly || p.state.error.indexOf('недействительна') === -1) {
                const retryBtn = document.createElement('button');
                retryBtn.type = 'button';
                retryBtn.className = 'library-action-btn';
                retryBtn.textContent = 'Повторить';
                retryBtn.addEventListener('click', () => (cfg.readOnly ? loadPublicShareSection() : loadSection(sectionKey)));
                errBox.appendChild(retryBtn);
            }
            footerEl.appendChild(errBox);
        } else if (p.state.loading && (activeTab === sectionKey || cfg.readOnly || p.state.items.length > 0)) {
            const loading = document.createElement('div');
            loading.className = 'library-section__empty';
            loading.textContent = 'Загрузка...';
            footerEl.appendChild(loading);
        } else if (p.state.hasMore && p.state.items.length > 0) {
            const moreBtn = document.createElement('button');
            moreBtn.type = 'button';
            moreBtn.className = 'library-action-btn';
            moreBtn.textContent = 'Показать ещё';
            moreBtn.addEventListener('click', () => (cfg.readOnly ? loadPublicShareSection() : loadSection(sectionKey)));
            footerEl.appendChild(moreBtn);
        }

        updateAllEmptyBanner();
    }

    async function loadPublicShareSection() {
        const publicCfg = {
            key: 'favorites',
            emptyText: 'В этом списке избранного пока нет фильмов.',
            isHistory: false,
            readOnly: true,
        };
        const p = getPaginator('public_favorites');
        if (p.state.loading || !p.state.hasMore) {
            renderSection('favorites', p, publicCfg);
            return;
        }
        renderSection('favorites', p, publicCfg);
        await p.loadNextPage();
        renderSection('favorites', p, publicCfg);
    }

    async function copyTextValue(txt, inputEl) {
        if (!txt) return false;
        try {
            if (global.navigator && global.navigator.clipboard && typeof global.navigator.clipboard.writeText === 'function') {
                await global.navigator.clipboard.writeText(txt);
                return true;
            }
            if (inputEl && typeof inputEl.select === 'function') {
                inputEl.select();
                if (typeof document.execCommand === 'function' && document.execCommand('copy')) {
                    return true;
                }
            }
        } catch (_) {}
        return false;
    }

    function createShareIconSvg(pathNodes, opts) {
        const svgNS = 'http://www.w3.org/2000/svg';
        if (typeof document.createElementNS !== 'function') {
            return document.createElement('span');
        }
        const cfg = opts || {};
        const svg = document.createElementNS(svgNS, 'svg');
        svg.setAttribute('viewBox', cfg.viewBox || '0 0 24 24');
        const fill = cfg.fill !== undefined ? cfg.fill : 'none';
        const stroke = cfg.stroke !== undefined ? cfg.stroke : 'currentColor';
        svg.setAttribute('fill', fill);
        svg.setAttribute('stroke', stroke);
        if (stroke !== 'none') {
            svg.setAttribute('stroke-width', cfg.strokeWidth || '2');
            svg.setAttribute('stroke-linecap', 'round');
            svg.setAttribute('stroke-linejoin', 'round');
        }
        if (cfg.className) {
            svg.setAttribute('class', cfg.className);
        }
        svg.setAttribute('aria-hidden', 'true');
        pathNodes.forEach((spec) => {
            const node = document.createElementNS(svgNS, spec.tag || 'path');
            Object.keys(spec).forEach((k) => {
                if (k !== 'tag') node.setAttribute(k, String(spec[k]));
            });
            svg.appendChild(node);
        });
        return svg;
    }

    function mountShareWidget(slot, initialEnabled, initialUrl) {
        const SVG_NS = 'http://www.w3.org/2000/svg';
        const GAP = 16;
        const BASE_R = 0.65;
        const WAVE_AMP_R = 0.75;
        const RIPPLE_AMP_R = 1.25;
        const BASE_OP = 0.045;
        const WAVE_AMP_OP = 0.16;
        const RIPPLE_AMP_OP = 0.55;
        const MAX_OP = 0.75;
        const WAVE_PERIOD_SEC = 4.6;
        const WAVE_SIGMA = 0.16;
        const RIPPLE_SPEED = 460;
        const RING_WIDTH = 44;

        const hasMatchMedia = typeof global.matchMedia === 'function';
        const reducedMotionQuery = hasMatchMedia
            ? global.matchMedia('(prefers-reduced-motion: reduce)')
            : { matches: false };

        slot.innerHTML = '';

        const widget = document.createElement('div');
        widget.className = initialEnabled ? 'share__widget' : 'share__widget share__widget--disabled';

        const bg = document.createElement('div');
        bg.className = 'share__widget--bg';
        bg.setAttribute('aria-hidden', 'true');

        const dotsSvg = typeof document.createElementNS === 'function'
            ? document.createElementNS(SVG_NS, 'svg')
            : document.createElement('svg');
        if (dotsSvg.setAttribute) {
            dotsSvg.setAttribute('class', 'share__widget--dots');
            dotsSvg.setAttribute('xmlns', SVG_NS);
        }
        bg.appendChild(dotsSvg);

        const titleRow = document.createElement('div');
        titleRow.className = 'share__widget--title';

        const logoWrap = document.createElement('div');
        logoWrap.className = 'share__widget--logo';
        const logoImg = document.createElement('img');
        logoImg.src = '../IMAGES/logos/bochflix-share_icon.png';
        logoImg.alt = 'BOCHFLIX share';
        logoImg.className = 'share__widget--title-img';
        logoWrap.appendChild(logoImg);

        const toggleBtn = document.createElement('button');
        toggleBtn.type = 'button';
        toggleBtn.id = 'btn-share-toggle';
        toggleBtn.className = 'share__widget--title-btn';
        toggleBtn.setAttribute('aria-expanded', String(Boolean(initialEnabled)));
        toggleBtn.setAttribute('aria-label', initialEnabled ? 'Удалить' : 'Включить');
        toggleBtn.setAttribute('title', initialEnabled ? 'Удалить' : 'Включить');

        const trashImg = document.createElement('img');
        trashImg.src = '../IMAGES/icons/trash_icon.svg';
        trashImg.alt = 'Удалить';
        trashImg.className = 'share__widget--trash-img icon__widget';

        const toggleText = document.createElement('span');
        toggleText.className = 'share__widget--title-btn-text';
        toggleText.textContent = 'Включить';

        toggleBtn.appendChild(trashImg);
        toggleBtn.appendChild(toggleText);
        titleRow.appendChild(logoWrap);
        titleRow.appendChild(toggleBtn);

        const body = document.createElement('div');
        body.className = 'share__widget--body';
        body.inert = !initialEnabled;
        body.setAttribute('aria-hidden', String(!initialEnabled));

        const bodyInner = document.createElement('div');
        bodyInner.className = 'share__widget--body-inner';

        const formWrap = document.createElement('div');
        formWrap.className = 'share__widget--form';

        const inputWrap = document.createElement('div');
        inputWrap.className = 'share__widget--input-wrap';

        const linkIcon = createShareIconSvg([
            { d: 'M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71' },
            { d: 'M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71' },
        ]);
        if (linkIcon.setAttribute) {
            linkIcon.setAttribute('class', 'share__widget--input-icon');
        }

        const input = document.createElement('input');
        input.id = 'share-link-input';
        input.type = 'text';
        input.readOnly = true;
        input.className = 'share__widget--input';
        input.placeholder = 'BOCHFLIX LINK';
        input.autocomplete = 'off';
        input.spellcheck = false;
        input.value = initialEnabled ? (initialUrl || '') : '';
        input.setAttribute('aria-label', 'Ссылка BOCHFLIX');

        const skeleton = document.createElement('div');
        skeleton.className = 'share__widget--skeleton';
        skeleton.setAttribute('aria-hidden', 'true');

        inputWrap.appendChild(linkIcon);
        inputWrap.appendChild(input);
        inputWrap.appendChild(skeleton);
        formWrap.appendChild(inputWrap);

        const footer = document.createElement('div');
        footer.className = 'share__widget--footer';

        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.id = 'btn-share-copy';
        copyBtn.className = 'share__widget--copy-btn button__widget';
        copyBtn.textContent = 'Скопировать';

        const regenBtn = document.createElement('button');
        regenBtn.type = 'button';
        regenBtn.id = 'btn-share-regen';
        regenBtn.className = 'share__widget--reset-btn button__widget';
        regenBtn.textContent = 'Заменить';

        const shareBtn = document.createElement('button');
        shareBtn.type = 'button';
        shareBtn.id = 'btn-share-native';
        shareBtn.className = 'share__widget--share-btn';
        shareBtn.setAttribute('aria-label', 'Поделиться ссылкой');
        shareBtn.setAttribute('title', 'Поделиться');

        const shareImg = document.createElement('img');
        shareImg.src = '../IMAGES/icons/share_icon.svg';
        shareImg.alt = 'Поделиться';
        shareImg.className = 'share__widget--share-img icon__widget';
        shareBtn.appendChild(shareImg);

        footer.appendChild(copyBtn);
        footer.appendChild(regenBtn);
        footer.appendChild(shareBtn);

        bodyInner.appendChild(formWrap);
        bodyInner.appendChild(footer);
        body.appendChild(bodyInner);

        widget.appendChild(bg);
        widget.appendChild(titleRow);
        widget.appendChild(body);

        const popover = document.createElement('div');
        popover.id = 'share-fallback-popover';
        popover.className = 'share__popover';
        popover.hidden = true;
        popover.inert = true;
        popover.setAttribute('role', 'dialog');
        popover.setAttribute('aria-label', 'Поделиться ссылкой');

        const popClip = document.createElement('div');
        popClip.className = 'share__popover-clip';

        const popCard = document.createElement('div');
        popCard.className = 'share__popover-card';

        const popBg = document.createElement('div');
        popBg.className = 'share__popover-bg';
        popBg.setAttribute('aria-hidden', 'true');

        const popDotsSvg = typeof document.createElementNS === 'function'
            ? document.createElementNS(SVG_NS, 'svg')
            : document.createElement('svg');
        if (popDotsSvg.setAttribute) {
            popDotsSvg.setAttribute('class', 'share__popover-dots');
            popDotsSvg.setAttribute('xmlns', SVG_NS);
        }
        popBg.appendChild(popDotsSvg);

        const popHead = document.createElement('div');
        popHead.className = 'share__popover-head';
        const popTitle = document.createElement('span');
        popTitle.className = 'share__popover-title';
        popTitle.textContent = 'Поделиться ссылкой';
        const popClose = document.createElement('button');
        popClose.type = 'button';
        popClose.className = 'share__popover-close';
        popClose.setAttribute('aria-label', 'Закрыть список приложений');
        popClose.appendChild(createShareIconSvg(
            [
                { tag: 'line', x1: '6.5', y1: '6.5', x2: '17.5', y2: '17.5' },
                { tag: 'line', x1: '17.5', y1: '6.5', x2: '6.5', y2: '17.5' },
            ],
            { strokeWidth: '3.2' }
        ));
        popHead.appendChild(popTitle);
        popHead.appendChild(popClose);

        const popGrid = document.createElement('div');
        popGrid.className = 'share__popover-grid';

        const popFooter = document.createElement('div');
        popFooter.className = 'share__popover-footer';

        popCard.appendChild(popBg);
        popCard.appendChild(popHead);
        popCard.appendChild(popGrid);
        popCard.appendChild(popFooter);
        popClip.appendChild(popCard);
        popover.appendChild(popClip);

        slot.appendChild(widget);
        slot.appendChild(popover);

        let animTimer = null;
        let popAnimTimer = null;
        let revealTimer = null;
        let resizeObserver = null;
        let currentEnabled = Boolean(initialEnabled);
        let currentUrl = initialEnabled ? (initialUrl || '') : '';
        let currentLoading = false;
        let shareInFlight = false;
        let destroyed = false;

        function isDisabledState() {
            return Boolean(widget.classList && widget.classList.contains('share__widget--disabled'));
        }

        function isWidgetVisible() {
            if (destroyed || activeTab !== 'favorites' || isDisabledState()) return false;
            if (typeof document !== 'undefined' && document.hidden) return false;
            return true;
        }

        function isPopoverVisible() {
            if (destroyed || activeTab !== 'favorites' || popover.hidden) return false;
            if (!(popover.classList && popover.classList.contains('is-open'))) return false;
            if (typeof document !== 'undefined' && document.hidden) return false;
            return true;
        }

        function createDotWaveEngine(bgEl, svgEl, visibleFn, blockedFn) {
            let rafId = null;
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

            function renderStaticDots() {
                for (let i = 0; i < dots.length; i += 1) {
                    applyDotAttrs(dots[i], BASE_R, BASE_OP);
                }
            }

            function buildGrid(force) {
                if (destroyed || !bgEl || !svgEl) return;
                if (typeof document.createElementNS !== 'function') return;
                if (blockedFn()) return;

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
                const frag = typeof document.createDocumentFragment === 'function'
                    ? document.createDocumentFragment()
                    : null;

                for (let row = 0; row < rows; row += 1) {
                    const y = startY + row * GAP;
                    const normY = y / height;

                    for (let col = 0; col < cols; col += 1) {
                        const x = startX + col * GAP;
                        const el = document.createElementNS(SVG_NS, 'circle');
                        el.setAttribute('cx', x.toFixed(1));
                        el.setAttribute('cy', y.toFixed(1));
                        el.setAttribute('r', BASE_R);
                        el.setAttribute('fill', '#000000');
                        el.setAttribute('fill-opacity', BASE_OP);
                        if (frag) frag.appendChild(el);
                        else svgEl.appendChild(el);

                        dots.push({
                            el,
                            x,
                            y,
                            diag: (x / width + normY) * 0.5,
                            lastR: BASE_R,
                            lastOp: BASE_OP,
                        });
                    }
                }

                if (frag) svgEl.appendChild(frag);
            }

            function tick(now) {
                if (!visibleFn() || reducedMotionQuery.matches) {
                    rafId = null;
                    return;
                }

                const tSec = now / 1000;
                const wavePos = -0.35 + ((tSec % WAVE_PERIOD_SEC) / WAVE_PERIOD_SEC) * 1.7;
                const twoSigmaSq = 2 * WAVE_SIGMA * WAVE_SIGMA;
                const twoRingWidthSq = 2 * RING_WIDTH * RING_WIDTH;

                for (let i = ripples.length - 1; i >= 0; i -= 1) {
                    const ringR = ((now - ripples[i].startTime) / 1000) * RIPPLE_SPEED;
                    if (ringR > ripples[i].maxDist + 140) {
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

                        const dist = Math.hypot(dot.x - ripple.cx, dot.y - ripple.cy);
                        const dRing = dist - ringR;
                        const band = Math.exp(-(dRing * dRing) / twoRingWidthSq);
                        rippleSum += band * fade * fade;
                    }

                    const rippleBoost = Math.min(1, rippleSum);
                    const r = BASE_R + idleWave * WAVE_AMP_R + rippleBoost * RIPPLE_AMP_R;
                    const op = Math.min(
                        MAX_OP,
                        BASE_OP + idleWave * WAVE_AMP_OP + rippleBoost * RIPPLE_AMP_OP
                    );

                    applyDotAttrs(dot, r, op);
                }

                if (typeof global.requestAnimationFrame === 'function') {
                    rafId = global.requestAnimationFrame(tick);
                }
            }

            function stop() {
                if (rafId !== null && typeof global.cancelAnimationFrame === 'function') {
                    global.cancelAnimationFrame(rafId);
                }
                rafId = null;
            }

            function start() {
                if (!visibleFn()) return;
                buildGrid(false);
                if (reducedMotionQuery.matches) {
                    stop();
                    renderStaticDots();
                    return;
                }
                if (rafId === null && typeof global.requestAnimationFrame === 'function') {
                    rafId = global.requestAnimationFrame(tick);
                }
            }

            function spawnRipple(btn) {
                if (!visibleFn() || reducedMotionQuery.matches) return;
                if (!bgEl || !btn || typeof bgEl.getBoundingClientRect !== 'function' || typeof btn.getBoundingClientRect !== 'function') return;
                if (dots.length === 0) buildGrid(true);

                const bgRect = bgEl.getBoundingClientRect();
                const btnRect = btn.getBoundingClientRect();
                if (!bgRect || !btnRect || bgRect.width <= 0 || bgRect.height <= 0) return;

                const cx = btnRect.left + btnRect.width / 2 - bgRect.left;
                const cy = btnRect.top + btnRect.height / 2 - bgRect.top;
                const maxDist = Math.max(
                    Math.hypot(cx, cy),
                    Math.hypot(bgRect.width - cx, cy),
                    Math.hypot(cx, bgRect.height - cy),
                    Math.hypot(bgRect.width - cx, bgRect.height - cy)
                );
                const nowTs = (global.performance && typeof global.performance.now === 'function')
                    ? global.performance.now()
                    : Date.now();

                ripples.push({
                    cx,
                    cy,
                    startTime: nowTs,
                    maxDist,
                });

                start();
            }

            function clearRipples() {
                ripples.length = 0;
            }

            return {
                buildGrid,
                renderStaticDots,
                start,
                stop,
                spawnRipple,
                clearRipples,
            };
        }

        const widgetDots = createDotWaveEngine(
            bg,
            dotsSvg,
            isWidgetVisible,
            () => isDisabledState() || Boolean(widget.classList && widget.classList.contains('is-animating'))
        );

        const popoverDots = createDotWaveEngine(
            popBg,
            popDotsSvg,
            isPopoverVisible,
            () => popover.hidden || !(popover.classList && popover.classList.contains('is-open'))
        );

        function finishPopoverClose() {
            if (popover.classList) {
                popover.classList.remove('is-animating');
            }
            if (popover.hidden || !(popover.classList && popover.classList.contains('is-open'))) {
                popoverDots.clearRipples();
                popoverDots.stop();
            }
        }

        function closePopover() {
            if (!popover.hidden || (popover.classList && popover.classList.contains('is-open'))) {
                if (popAnimTimer) {
                    clearTimeout(popAnimTimer);
                    popAnimTimer = null;
                }
                if (popover.classList) {
                    popover.classList.add('is-animating');
                    popover.classList.remove('is-open');
                }
                popover.hidden = true;
                popover.inert = true;
                shareBtn.setAttribute('aria-expanded', 'false');
                popAnimTimer = setTimeout(() => {
                    popAnimTimer = null;
                    if (destroyed) return;
                    finishPopoverClose();
                }, 480);
            }
        }

        const SHARE_ICON_SPECS = {
            telegram: {
                paths: [{ d: 'M21.4 4.2L2.9 11.3c-1.2.5-1.2 1.2-.2 1.5l4.7 1.5 10.9-6.9c.5-.3 1-.1.6.2L10 15.6l-.3 4.8c.5 0 .7-.2 1-.5l2.3-2.2 4.8 3.5c.9.5 1.5.2 1.7-.8l3.1-14.6c.3-1.3-.5-1.9-1.2-1.6z' }],
                opts: { fill: 'currentColor', stroke: 'none' },
            },
            whatsapp: {
                paths: [{ d: 'M12.04 2C6.58 2 2.13 6.45 2.13 11.91c0 1.75.46 3.45 1.32 4.95L2.05 22l5.25-1.38c1.45.79 3.08 1.21 4.74 1.21 5.46 0 9.91-4.45 9.91-9.91C21.95 6.45 17.5 2 12.04 2zm5.79 14.01c-.24.68-1.42 1.3-1.96 1.38-.51.08-1.15.11-1.85-.12-.43-.14-.98-.32-1.69-.63-2.98-1.29-4.92-4.29-5.07-4.49-.15-.2-1.21-1.61-1.21-3.07 0-1.46.77-2.18 1.04-2.48.27-.3.6-.37.8-.37.2 0 .4 0 .57.01.18.01.43-.07.67.51.24.59.84 2.04.91 2.19.07.15.12.32.02.52-.1.2-.15.32-.3.5-.15.17-.31.39-.45.52-.15.15-.3.31-.13.61.17.3.77 1.27 1.65 2.05 1.13 1.01 2.09 1.32 2.39 1.47.3.15.47.12.65-.07.17-.2.74-.87.94-1.16.2-.3.4-.25.67-.15.27.1 1.74.82 2.04.97.3.15.5.22.57.35.07.12.07.72-.17 1.4z' }],
                opts: { fill: 'currentColor', stroke: 'none' },
            },
            vk: {
                paths: [{ d: 'M12.785 16.241s.288-.032.436-.194c.136-.148.132-.427.132-.427s-.02-1.304.587-1.496c.598-.188 1.366 1.259 2.181 1.815.616.42 1.084.328 1.084.328l2.178-.03s1.14-.07.6-.96c-.045-.073-.314-.661-1.618-1.869-1.365-1.265-1.182-1.06.462-3.248.999-1.332 1.4-2.145 1.275-2.493-.12-.332-.855-.244-.855-.244l-2.451.015s-.182-.025-.317.056c-.132.079-.216.263-.216.263s-.387 1.028-.903 1.902c-1.088 1.845-1.524 1.943-1.702 1.829-.414-.267-.31-1.075-.31-1.648 0-1.793.272-2.54-.529-2.733-.266-.064-.461-.107-1.141-.114-.872-.009-1.609.003-2.027.207-.278.136-.492.439-.361.456.161.022.527.099.721.362.25.339.241 1.101.241 1.101s.144 2.104-.336 2.365c-.329.179-.78-.187-1.748-1.86-.496-.857-.871-1.805-.871-1.805s-.072-.177-.201-.272c-.156-.115-.375-.151-.375-.151l-2.328.015s-.35.01-.478.161c-.114.135-.009.414-.009.414s1.823 4.258 3.887 6.404c1.893 1.969 4.041 1.84 4.041 1.84h.974z' }],
                opts: { fill: 'currentColor', stroke: 'none' },
            },
            facebook: {
                paths: [{ d: 'M14 13.5h2.5l1-4H14v-2c0-1.03 0-2 2-2h1.5V2.14c-.326-.043-1.557-.14-2.857-.14C11.928 2 10 3.657 10 6.7v2.8H7v4h3V22h4v-8.5z' }],
                opts: { fill: 'currentColor', stroke: 'none' },
            },
            x: {
                paths: [{ d: 'M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z' }],
                opts: { fill: 'currentColor', stroke: 'none' },
            },
            sms: {
                paths: [{ d: 'M20 2H4c-1.1 0-2 .9-2 2v18l4-4h14c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2zM8 11.2a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4zm4 0a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4zm4 0a1.2 1.2 0 1 1 0-2.4 1.2 1.2 0 0 1 0 2.4z', 'fill-rule': 'evenodd' }],
                opts: { fill: 'currentColor', stroke: 'none' },
            },
            email: {
                paths: [{ d: 'M20 4H4c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h16c1.1 0 2-.9 2-2V6c0-1.1-.9-2-2-2zm0 4.2l-8 5-8-5V6l8 5 8-5v2.2z' }],
                opts: { fill: 'currentColor', stroke: 'none' },
            },
        };

        function renderPopoverLinks(url) {
            popGrid.innerHTML = '';
            popFooter.innerHTML = '';
            const title = 'Избранное — BOCHFLIX';
            const text = 'Посмотри мой список избранных фильмов на BOCHFLIX';
            const encUrl = encodeURIComponent(url);
            const encText = encodeURIComponent(text);
            const encTitle = encodeURIComponent(title);
            const encCombo = encodeURIComponent(`${text} ${url}`);
            const encMailBody = encodeURIComponent(`${text}\n${url}`);

            const targets = [
                {
                    id: 'telegram',
                    label: 'Telegram',
                    href: `https://t.me/share/url?url=${encUrl}&text=${encText}`,
                    external: true,
                },
                {
                    id: 'whatsapp',
                    label: 'WhatsApp',
                    href: `https://wa.me/?text=${encCombo}`,
                    external: true,
                },
                {
                    id: 'vk',
                    label: 'VK',
                    href: `https://vk.com/share.php?url=${encUrl}&title=${encTitle}`,
                    external: true,
                },
                {
                    id: 'facebook',
                    label: 'Facebook',
                    href: `https://www.facebook.com/sharer/sharer.php?u=${encUrl}`,
                    external: true,
                },
                {
                    id: 'x',
                    label: 'X',
                    href: `https://twitter.com/intent/tweet?url=${encUrl}&text=${encText}`,
                    external: true,
                },
                {
                    id: 'sms',
                    label: 'SMS',
                    href: `sms:?&body=${encCombo}`,
                    external: false,
                },
                {
                    id: 'email',
                    label: 'Email',
                    href: `mailto:?subject=${encTitle}&body=${encMailBody}`,
                    external: false,
                },
            ];

            targets.forEach((item) => {
                const link = document.createElement('a');
                link.className = 'share__popover-item share__popover-item--icon';
                link.href = item.href;
                link.setAttribute('data-share-channel', item.id);
                link.setAttribute('aria-label', item.label);
                link.setAttribute('title', item.label);
                if (item.external) {
                    link.target = '_blank';
                    link.rel = 'noopener noreferrer';
                }
                const iconSpec = SHARE_ICON_SPECS[item.id];
                if (iconSpec) {
                    link.appendChild(createShareIconSvg(iconSpec.paths, iconSpec.opts));
                }
                link.addEventListener('click', () => {
                    popoverDots.spawnRipple(link);
                    closePopover();
                });
                popGrid.appendChild(link);
            });

            const copyFallbackBtn = document.createElement('button');
            copyFallbackBtn.type = 'button';
            copyFallbackBtn.className = 'share__popover-item share__popover-copy';
            copyFallbackBtn.setAttribute('data-share-channel', 'copy');
            copyFallbackBtn.textContent = 'Скопировать';
            copyFallbackBtn.addEventListener('click', async () => {
                popoverDots.spawnRipple(copyFallbackBtn);
                const copied = await copyTextValue(currentUrl || input.value, input);
                if (global.BochflixUserData) {
                    global.BochflixUserData.showNotice(copied ? 'Ссылка скопирована' : 'Скопируйте ссылку из поля ввода');
                }
            });
            popFooter.appendChild(copyFallbackBtn);
        }

        function openPopover() {
            const url = currentUrl || input.value;
            if (!url) return;
            renderPopoverLinks(url);
            if (popAnimTimer) {
                clearTimeout(popAnimTimer);
                popAnimTimer = null;
            }
            popover.hidden = false;
            popover.inert = false;
            if (popover.classList) {
                popover.classList.remove('is-open');
            }
            if (typeof popover.getBoundingClientRect === 'function') {
                popover.getBoundingClientRect();
            } else {
                void popover.offsetHeight;
            }
            if (typeof popCard.getBoundingClientRect === 'function') {
                popCard.getBoundingClientRect();
            }
            if (popover.classList) {
                popover.classList.add('is-animating');
                popover.classList.add('is-open');
            }
            shareBtn.setAttribute('aria-expanded', 'true');
            popoverDots.buildGrid(true);
            popoverDots.start();
            popAnimTimer = setTimeout(() => {
                popAnimTimer = null;
                if (destroyed) return;
                if (popover.classList) {
                    popover.classList.remove('is-animating');
                }
                if (!popover.hidden && popover.classList && popover.classList.contains('is-open')) {
                    popoverDots.buildGrid(false);
                    popoverDots.start();
                }
            }, 500);
        }

        function clearRevealTimer() {
            if (revealTimer) {
                clearTimeout(revealTimer);
                revealTimer = null;
            }
        }

        function setState(nextState) {
            if (destroyed) return;
            const nextEnabled = Boolean(nextState && nextState.enabled);
            const nextLoading = Boolean(nextEnabled && nextState && nextState.loading);
            const nextUrl = (nextEnabled && !nextLoading) ? String((nextState && nextState.url) || '') : '';
            const nextBusy = Boolean(nextState && nextState.busy);
            const prevEnabled = currentEnabled;
            const prevLoading = currentLoading;
            const changedEnabled = prevEnabled !== nextEnabled;

            currentEnabled = nextEnabled;
            currentUrl = nextUrl;
            currentLoading = nextLoading;

            toggleBtn.disabled = nextBusy;
            copyBtn.disabled = nextBusy || !nextEnabled || nextLoading || !nextUrl;
            regenBtn.disabled = nextBusy || !nextEnabled || nextLoading;
            shareBtn.disabled = nextBusy || !nextEnabled || nextLoading || !nextUrl;

            inputWrap.classList.toggle('is-loading', nextLoading);
            input.setAttribute('aria-busy', String(nextLoading));

            if (!nextEnabled) {
                clearRevealTimer();
                inputWrap.classList.remove('is-revealed');
                input.value = '';
                closePopover();
            } else if (nextLoading) {
                clearRevealTimer();
                inputWrap.classList.remove('is-revealed');
                input.value = '';
                closePopover();
            } else if (prevLoading && nextUrl) {
                clearRevealTimer();
                inputWrap.classList.remove('is-revealed');
                input.value = nextUrl;
                inputWrap.classList.add('is-revealed');
                revealTimer = setTimeout(() => {
                    revealTimer = null;
                    if (!destroyed && inputWrap.classList) {
                        inputWrap.classList.remove('is-revealed');
                    }
                }, 320);
            } else {
                input.value = nextUrl;
            }

            if (!changedEnabled && !nextState.forceSync) {
                if (nextEnabled && !nextLoading && !popover.hidden) {
                    renderPopoverLinks(nextUrl);
                }
                return;
            }

            if (changedEnabled) {
                if (animTimer) {
                    clearTimeout(animTimer);
                    animTimer = null;
                }
                widget.classList.add('is-animating');
            }

            widget.classList.toggle('share__widget--disabled', !nextEnabled);
            toggleBtn.setAttribute('aria-expanded', String(nextEnabled));
            toggleBtn.setAttribute('aria-label', nextEnabled ? 'Удалить' : 'Включить');
            toggleBtn.setAttribute('title', nextEnabled ? 'Удалить' : 'Включить');

            body.inert = !nextEnabled;
            body.setAttribute('aria-hidden', String(!nextEnabled));

            if (!nextEnabled) {
                widgetDots.clearRipples();
                widgetDots.stop();
                if (typeof document !== 'undefined' && document.activeElement === input && typeof input.blur === 'function') {
                    input.blur();
                }
            } else {
                widgetDots.start();
            }

            if (changedEnabled) {
                animTimer = setTimeout(() => {
                    if (destroyed) return;
                    widget.classList.remove('is-animating');
                    animTimer = null;
                    if (!isDisabledState()) {
                        widgetDots.buildGrid(false);
                        widgetDots.start();
                    }
                }, 550);
            }
        }

        input.addEventListener('click', () => {
            if (!isDisabledState() && typeof input.select === 'function') {
                input.select();
            }
        });

        toggleBtn.addEventListener('click', () => {
            if (shareState.busy) return;
            const enabledNow = Boolean(shareState.enabled);
            updateShareSetting(enabledNow ? 'disable' : 'enable');
        });

        copyBtn.addEventListener('click', async () => {
            widgetDots.spawnRipple(copyBtn);
            const txt = currentUrl || input.value;
            const copied = await copyTextValue(txt, input);
            if (global.BochflixUserData) {
                global.BochflixUserData.showNotice(copied ? 'Ссылка скопирована' : 'Скопируйте ссылку из поля ввода');
            }
        });

        regenBtn.addEventListener('click', () => {
            if (shareState.busy) return;
            widgetDots.spawnRipple(regenBtn);
            closePopover();
            updateShareSetting('regenerate');
        });

        shareBtn.addEventListener('click', () => {
            if (shareState.busy || shareInFlight) return;
            widgetDots.spawnRipple(shareBtn);

            const url = currentUrl || input.value;
            if (!url) return;

            if (!popover.hidden) {
                closePopover();
                return;
            }

            const sharePayload = {
                title: 'Избранное — BOCHFLIX',
                text: 'Посмотри мой список избранных фильмов на BOCHFLIX',
                url,
            };

            const nav = global.navigator;
            let canUseWebShare = Boolean(nav && typeof nav.share === 'function');
            let payloadToSend = sharePayload;
            let usedFilePayload = false;

            if (canUseWebShare && cachedShareImageFile && typeof nav.canShare === 'function') {
                const filePayload = {
                    title: sharePayload.title,
                    text: `${sharePayload.text}\n${url}`,
                    url,
                    files: [cachedShareImageFile],
                };
                try {
                    if (nav.canShare(filePayload)) {
                        payloadToSend = filePayload;
                        usedFilePayload = true;
                    }
                } catch (_) {}
            }

            if (!usedFilePayload && canUseWebShare && typeof nav.canShare === 'function') {
                try {
                    if (!nav.canShare(sharePayload)) {
                        if (nav.canShare({ url })) {
                            payloadToSend = { url };
                        } else {
                            canUseWebShare = false;
                        }
                    }
                } catch (_) {}
            }

            if (canUseWebShare) {
                shareInFlight = true;
                let sharePromise;
                try {
                    sharePromise = nav.share(payloadToSend);
                } catch (err) {
                    shareInFlight = false;
                    if (!err || err.name !== 'AbortError') {
                        openPopover();
                    }
                    return;
                }

                Promise.resolve(sharePromise).then(
                    () => {
                        shareInFlight = false;
                    },
                    (err) => {
                        if (err && err.name === 'AbortError') {
                            shareInFlight = false;
                            return;
                        }
                        if (usedFilePayload) {
                            let urlOnlyPromise;
                            try {
                                urlOnlyPromise = nav.share(sharePayload);
                            } catch (retryErr) {
                                shareInFlight = false;
                                if (!retryErr || retryErr.name !== 'AbortError') {
                                    openPopover();
                                }
                                return;
                            }
                            Promise.resolve(urlOnlyPromise).then(
                                () => {
                                    shareInFlight = false;
                                },
                                (retryErr) => {
                                    shareInFlight = false;
                                    if (!retryErr || retryErr.name !== 'AbortError') {
                                        openPopover();
                                    }
                                }
                            );
                            return;
                        }
                        shareInFlight = false;
                        openPopover();
                    }
                );
                return;
            }

            openPopover();
        });

        popClose.addEventListener('click', () => {
            popoverDots.spawnRipple(popClose);
            closePopover();
        });

        body.addEventListener('transitionend', (event) => {
            if (event && event.target === body && event.propertyName === 'grid-template-rows') {
                widget.classList.remove('is-animating');
                if (animTimer) {
                    clearTimeout(animTimer);
                    animTimer = null;
                }
                if (!isDisabledState()) {
                    widgetDots.buildGrid(false);
                    widgetDots.start();
                }
            }
        });

        popover.addEventListener('transitionend', (event) => {
            if (event && event.target === popover && event.propertyName === 'grid-template-rows') {
                if (popAnimTimer) {
                    clearTimeout(popAnimTimer);
                    popAnimTimer = null;
                }
                if (!popover.hidden && popover.classList.contains('is-open')) {
                    popover.classList.remove('is-animating');
                    popoverDots.buildGrid(false);
                    popoverDots.start();
                } else {
                    finishPopoverClose();
                }
            }
        });

        const onOutsideClick = (event) => {
            if (destroyed || popover.hidden) return;
            const target = event && event.target;
            if (target && typeof target.closest === 'function') {
                if (target.closest('.share__popover') || target.closest('.share__widget--share-btn')) {
                    return;
                }
            }
            closePopover();
        };

        const onKeyDown = (event) => {
            if (destroyed || popover.hidden) return;
            if (event && event.key === 'Escape') {
                closePopover();
            }
        };

        const onVisibilityChange = () => {
            if (destroyed) return;
            if (typeof document !== 'undefined' && document.hidden) {
                widgetDots.stop();
                popoverDots.stop();
            } else {
                widgetDots.start();
                popoverDots.start();
            }
        };

        const onReducedMotionChange = () => {
            if (destroyed) return;
            if (reducedMotionQuery.matches) {
                widgetDots.clearRipples();
                widgetDots.stop();
                widgetDots.renderStaticDots();
                popoverDots.clearRipples();
                popoverDots.stop();
                popoverDots.renderStaticDots();
            } else {
                widgetDots.start();
                popoverDots.start();
            }
        };

        if (typeof document.addEventListener === 'function') {
            document.addEventListener('click', onOutsideClick);
            document.addEventListener('keydown', onKeyDown);
            document.addEventListener('visibilitychange', onVisibilityChange);
        }

        if (typeof global.ResizeObserver === 'function') {
            resizeObserver = new global.ResizeObserver(() => {
                if (destroyed) return;
                if (!isDisabledState() && !(widget.classList && widget.classList.contains('is-animating'))) {
                    widgetDots.buildGrid(false);
                }
                if (!popover.hidden && popover.classList && popover.classList.contains('is-open')) {
                    popoverDots.buildGrid(false);
                }
            });
            resizeObserver.observe(bg);
            resizeObserver.observe(popBg);
        }

        if (typeof reducedMotionQuery.addEventListener === 'function') {
            reducedMotionQuery.addEventListener('change', onReducedMotionChange);
        }

        widgetDots.start();

        return {
            update: setState,
            getUrl: () => currentUrl || input.value,
            syncVisibility: () => {
                if (destroyed) return;
                if (activeTab !== 'favorites') {
                    closePopover();
                    widgetDots.stop();
                    popoverDots.stop();
                } else {
                    if (!isDisabledState()) {
                        widgetDots.buildGrid(false);
                        widgetDots.start();
                    }
                    if (!popover.hidden && popover.classList && popover.classList.contains('is-open')) {
                        popoverDots.buildGrid(false);
                        popoverDots.start();
                    }
                }
            },
            destroy: () => {
                destroyed = true;
                clearRevealTimer();
                if (animTimer) {
                    clearTimeout(animTimer);
                    animTimer = null;
                }
                if (popAnimTimer) {
                    clearTimeout(popAnimTimer);
                    popAnimTimer = null;
                }
                widgetDots.stop();
                popoverDots.stop();
                if (resizeObserver && typeof resizeObserver.disconnect === 'function') {
                    resizeObserver.disconnect();
                }
                if (typeof document.removeEventListener === 'function') {
                    document.removeEventListener('click', onOutsideClick);
                    document.removeEventListener('keydown', onKeyDown);
                    document.removeEventListener('visibilitychange', onVisibilityChange);
                }
                if (typeof reducedMotionQuery.removeEventListener === 'function') {
                    reducedMotionQuery.removeEventListener('change', onReducedMotionChange);
                }
            },
        };
    }

    function destroyShareWidget() {
        if (shareWidgetCtrl) {
            shareWidgetCtrl.destroy();
            shareWidgetCtrl = null;
        }
    }

    function renderShareControls() {
        const slot = document.getElementById('favorites-share-slot');
        if (!slot) return;
        if (getPublicShareTokenFromUrl() || !isAuthenticated()) {
            destroyShareWidget();
            slot.innerHTML = '';
            return;
        }
        if (!shareState.loaded) {
            return;
        }

        const enabled = Boolean(shareState.enabled && (shareState.token || shareState.loadingLink));
        const shareUrl = (enabled && shareState.token) ? buildFullShareUrl(shareState.token) : '';

        if (!shareWidgetCtrl) {
            shareWidgetCtrl = mountShareWidget(slot, enabled, shareUrl);
        }
        if (enabled) {
            preloadShareImageFile();
        }
        shareWidgetCtrl.update({
            enabled,
            url: shareUrl,
            busy: shareState.busy,
            loading: Boolean(shareState.loadingLink),
            forceSync: true,
        });
    }

    async function loadShareStatus() {
        if (!isAuthenticated() || getPublicShareTokenFromUrl()) return;
        try {
            const res = await global.BochflixAuth.apiFetch('/api/user/share', {
                method: 'GET',
                headers: { Accept: 'application/json' },
            });
            if (!isAuthenticated() || getPublicShareTokenFromUrl()) return;
            if (res && res.ok) {
                const data = await res.json().catch(() => null);
                if (data) {
                    shareState.enabled = Boolean(data.enabled);
                    shareState.token = data.token || null;
                    shareState.share_url = data.share_url || null;
                }
            }
        } catch (_) {}
        if (!isAuthenticated() || getPublicShareTokenFromUrl()) return;
        shareState.loaded = true;
        renderShareControls();
    }

    async function updateShareSetting(action) {
        if (!isAuthenticated() || getPublicShareTokenFromUrl() || shareState.busy) return;
        const endpointMap = {
            enable: '/api/user/share/enable',
            disable: '/api/user/share/disable',
            regenerate: '/api/user/share/regenerate',
        };
        const endpoint = endpointMap[action];
        if (!endpoint) return;

        const prev = {
            enabled: Boolean(shareState.enabled),
            token: shareState.token || null,
            share_url: shareState.share_url || null,
        };

        const rollback = () => {
            shareState.enabled = prev.enabled;
            shareState.token = prev.token;
            shareState.share_url = prev.share_url;
        };

        shareState.busy = true;
        if (action === 'enable') {
            shareState.enabled = true;
            shareState.token = null;
            shareState.share_url = null;
            shareState.loadingLink = true;
        } else if (action === 'regenerate') {
            shareState.loadingLink = true;
        } else if (action === 'disable') {
            shareState.enabled = false;
            shareState.token = null;
            shareState.share_url = null;
            shareState.loadingLink = false;
        }
        renderShareControls();

        try {
            const res = await global.BochflixAuth.apiFetch(endpoint, {
                method: 'POST',
                headers: { Accept: 'application/json' },
            });
            if (!isAuthenticated() || getPublicShareTokenFromUrl()) return;
            if (res && res.ok) {
                const data = await res.json().catch(() => null);
                if (data) {
                    shareState.enabled = Boolean(data.enabled);
                    shareState.token = data.token || null;
                    shareState.share_url = data.share_url || null;
                    shareState.loaded = true;
                    if (action === 'regenerate' && global.BochflixUserData) {
                        global.BochflixUserData.showNotice('Ссылка обновлена. Прежняя больше не работает.');
                    } else if (action === 'disable' && global.BochflixUserData) {
                        global.BochflixUserData.showNotice('Публичный доступ отключён.');
                    }
                } else {
                    rollback();
                    if (global.BochflixUserData) {
                        global.BochflixUserData.showNotice('Не удалось обновить настройки доступа.');
                    }
                }
            } else {
                rollback();
                if (global.BochflixUserData) {
                    global.BochflixUserData.showNotice('Не удалось обновить настройки доступа.');
                }
            }
        } catch (_) {
            rollback();
            if (global.BochflixUserData) {
                global.BochflixUserData.showNotice('Ошибка соединения с сервером.');
            }
        } finally {
            shareState.loadingLink = false;
            shareState.busy = false;
            if (isAuthenticated() && !getPublicShareTokenFromUrl()) {
                renderShareControls();
            }
        }
    }

    async function loadSection(sectionKey) {
        if (!isAuthenticated()) return;
        const p = getPaginator(sectionKey);
        if (p.state.loading || !p.state.hasMore) {
            renderSection(sectionKey);
            return;
        }
        renderSection(sectionKey);
        await p.loadNextPage();
        renderSection(sectionKey);
        if (global.BochflixUserData && typeof global.BochflixUserData.syncAllButtons === 'function') {
            global.BochflixUserData.syncAllButtons({ emitEvent: false });
        }
    }

    async function reloadSection(sectionKey) {
        const p = getPaginator(sectionKey);
        p.reset();
        await loadSection(sectionKey);
    }

    async function removeHistoryEntry(movieId) {
        if (!isAuthenticated()) return;
        try {
            const res = await global.BochflixAuth.apiFetch(`/api/user/history/${encodeURIComponent(movieId)}`, {
                method: 'DELETE',
                headers: { Accept: 'application/json' },
            });
            if (res && res.ok) {
                ['history', 'continue'].forEach((k) => {
                    const p = getPaginator(k);
                    p.state.items = p.state.items.filter((it) => Number(it.id) !== Number(movieId));
                    renderSection(k);
                });
            }
        } catch (_) {}
    }

    async function handleClearHistory() {
        if (!isAuthenticated()) return;
        const confirmFn = typeof global.confirm === 'function' ? global.confirm : null;
        if (confirmFn && !confirmFn('Очистить всю историю просмотра фильмов?')) {
            return;
        }
        try {
            const res = await global.BochflixAuth.apiFetch('/api/user/history', {
                method: 'DELETE',
                headers: { Accept: 'application/json' },
            });
            if (res && res.ok) {
                ['history', 'continue'].forEach((k) => {
                    const p = getPaginator(k);
                    p.reset();
                    p.state.loadedOnce = true;
                    p.state.hasMore = false;
                    renderSection(k);
                });
            }
        } catch (_) {}
    }

    function formatShortLikes(num) {
        const n = Math.max(0, Number(num) || 0);
        if (n >= 1000000) return `${(n / 1000000).toFixed(1).replace('.0', '')}M`;
        if (n >= 1000) return `${(n / 1000).toFixed(1).replace('.0', '')}K`;
        return String(n);
    }

    function updateShortsSliderArrows(kind) {
        const cfg = SHORTS_SUBSECTIONS[kind];
        if (!cfg) return;
        const slider = document.getElementById(cfg.sliderId);
        const prevBtn = document.getElementById(cfg.prevBtnId);
        const nextBtn = document.getElementById(cfg.nextBtnId);
        if (!slider || !prevBtn || !nextBtn) return;
        const maxScroll = Math.max(0, slider.scrollWidth - slider.clientWidth);
        const hasOverflow = maxScroll > 4;
        prevBtn.disabled = !hasOverflow || slider.scrollLeft <= 2;
        nextBtn.disabled = !hasOverflow || slider.scrollLeft >= maxScroll - 2;
    }

    function createLibraryShortCard(item, kind) {
        const cfg = SHORTS_SUBSECTIONS[kind];
        const card = document.createElement('div');
        card.className = 'library-short-card';
        card.setAttribute('role', 'button');
        card.setAttribute('tabindex', '0');
        card.setAttribute('data-shorts-id', String(item.shorts_id));
        card.setAttribute('title', item.movie_title || 'Шортс');
        card.addEventListener('dragstart', (e) => e.preventDefault());

        const posterUrl = item.movie_poster_url ? resolveUrl(item.movie_poster_url) : DEFAULT_POSTER;
        const videoUrl = item.video_url ? resolveUrl(item.video_url) : '';
        const targetUrl = `shorts.html?id=${encodeURIComponent(item.shorts_id)}`;
        const title = item.movie_title || 'Фильм';
        const likesLabel = formatShortLikes(item.likes);

        card.innerHTML = `
            <img class="library-short-card__poster"
                 src="${escapeHtml(posterUrl)}"
                 alt="${escapeHtml(title)}"
                 loading="lazy"
                 draggable="false"
                 onerror="this.onerror=null; this.src='${DEFAULT_POSTER}';">
            <div class="library-short-card__play" aria-hidden="true">
                <img src="../IMAGES/icons/play_icon.svg" alt="">
            </div>
            <button type="button" class="library-short-card__remove"
                    data-short-remove="${escapeHtml(kind)}"
                    aria-label="${escapeHtml(cfg.removeLabel)}"
                    title="${escapeHtml(cfg.removeLabel)}">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"
                     stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <line x1="6" y1="6" x2="18" y2="18"></line>
                    <line x1="18" y1="6" x2="6" y2="18"></line>
                </svg>
            </button>
            <div class="library-short-card__meta">
                <div class="library-short-card__title">${escapeHtml(title)}</div>
                <div class="library-short-card__sub">
                    <img src="../IMAGES/icons/Like_icon.svg" alt="" aria-hidden="true">
                    <span>${escapeHtml(likesLabel)}</span>
                </div>
            </div>
        `;

        // Лёгкое живое превью видео при наведении на десктопе (без лишней нагрузки при загрузке страницы)
        let hoverTimer = null;
        let previewVideo = null;
        const stopPreview = () => {
            clearTimeout(hoverTimer);
            hoverTimer = null;
            if (previewVideo) {
                try { previewVideo.pause(); } catch (_) {}
                try { previewVideo.removeAttribute('src'); previewVideo.load(); } catch (_) {}
                if (previewVideo.parentNode) previewVideo.parentNode.removeChild(previewVideo);
                previewVideo = null;
            }
        };

        if (videoUrl && typeof global.matchMedia === 'function' && global.matchMedia('(hover: hover) and (pointer: fine)').matches) {
            card.addEventListener('mouseenter', () => {
                hoverTimer = setTimeout(() => {
                    if (previewVideo) return;
                    const v = document.createElement('video');
                    v.className = 'library-short-card__preview';
                    v.muted = true;
                    v.loop = true;
                    v.playsInline = true;
                    v.preload = 'metadata';
                    v.src = videoUrl;
                    v.addEventListener('loadeddata', () => {
                        if (previewVideo === v) {
                            v.classList.add('is-ready');
                            v.play().catch(() => {});
                        }
                    }, { once: true });
                    card.appendChild(v);
                    previewVideo = v;
                }, 260);
            });
            card.addEventListener('mouseleave', stopPreview);
        }

        card.addEventListener('click', (e) => {
            if (card.dataset.suppressClick === 'true') {
                e.preventDefault();
                e.stopPropagation();
                return;
            }
            const rmBtn = e.target && e.target.closest && e.target.closest('[data-short-remove]');
            if (rmBtn) {
                e.preventDefault();
                e.stopPropagation();
                stopPreview();
                removeShortFromSubsection(kind, item.shorts_id);
                return;
            }
            stopPreview();
            navigatePage(targetUrl);
        });

        card.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                stopPreview();
                navigatePage(targetUrl);
            }
        });

        return card;
    }

    function renderShortsSubsection(kind) {
        const cfg = SHORTS_SUBSECTIONS[kind];
        if (!cfg) return;
        const blockEl = document.getElementById(cfg.blockId);
        const sliderEl = document.getElementById(cfg.sliderId);
        const stateEl = document.getElementById(cfg.stateId);
        const countEl = document.getElementById(cfg.countId);
        const clearBtn = cfg.clearBtnId ? document.getElementById(cfg.clearBtnId) : null;
        if (!blockEl || !sliderEl || !stateEl) return;

        const isPublicReadOnly = Boolean(getPublicShareTokenFromUrl());
        if (!isAuthenticated() || isPublicReadOnly) {
            blockEl.hidden = true;
            sliderEl.innerHTML = '';
            stateEl.innerHTML = '';
            if (clearBtn) clearBtn.hidden = true;
            return;
        }

        blockEl.hidden = false;
        const p = getPaginator(cfg.paginatorKey);
        const items = p.state.items || [];

        if (countEl) {
            countEl.textContent = String(items.length);
            countEl.hidden = items.length === 0;
        }
        if (clearBtn) {
            clearBtn.hidden = items.length === 0;
        }

        sliderEl.innerHTML = '';
        stateEl.innerHTML = '';

        if (items.length > 0) {
            const frag = document.createDocumentFragment();
            items.forEach((it) => {
                frag.appendChild(createLibraryShortCard(it, kind));
            });
            if (p.state.hasMore && !p.state.loading) {
                const moreCard = document.createElement('button');
                moreCard.type = 'button';
                moreCard.className = 'library-short-card library-short-card--more';
                moreCard.textContent = 'Показать ещё';
                moreCard.addEventListener('click', () => loadShortsSubsection(kind));
                frag.appendChild(moreCard);
            }
            sliderEl.appendChild(frag);
        } else if (p.state.loading) {
            const loading = document.createElement('div');
            loading.className = 'library-shorts-panel__empty';
            loading.textContent = 'Загрузка Shorts...';
            stateEl.appendChild(loading);
        } else if (p.state.error) {
            const errWrap = document.createElement('div');
            errWrap.className = 'library-shorts-panel__empty';
            const msg = document.createElement('span');
            msg.textContent = p.state.error;
            const retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'library-action-btn';
            retry.textContent = 'Повторить';
            retry.addEventListener('click', () => loadShortsSubsection(kind));
            errWrap.appendChild(msg);
            errWrap.appendChild(retry);
            stateEl.appendChild(errWrap);
        } else if (p.state.loadedOnce) {
            const empty = document.createElement('div');
            empty.className = 'library-shorts-panel__empty';
            empty.textContent = cfg.emptyText;
            stateEl.appendChild(empty);
        }

        if (typeof global.requestAnimationFrame === 'function') {
            global.requestAnimationFrame(() => updateShortsSliderArrows(kind));
        } else {
            updateShortsSliderArrows(kind);
        }
    }

    async function loadShortsSubsection(kind) {
        const cfg = SHORTS_SUBSECTIONS[kind];
        if (!cfg || !isAuthenticated() || getPublicShareTokenFromUrl()) return;
        const p = getPaginator(cfg.paginatorKey);
        if (p.state.loading || !p.state.hasMore) {
            renderShortsSubsection(kind);
            return;
        }
        renderShortsSubsection(kind);
        await p.loadNextPage();
        renderShortsSubsection(kind);
    }

    async function removeShortFromSubsection(kind, shortsId) {
        const cfg = SHORTS_SUBSECTIONS[kind];
        if (!cfg || !isAuthenticated()) return;
        const endpoint = kind === 'favorites'
            ? `/api/user/shorts/${encodeURIComponent(shortsId)}/save`
            : `/api/user/shorts/${encodeURIComponent(shortsId)}/history`;
        try {
            const res = await global.BochflixAuth.apiFetch(endpoint, {
                method: 'DELETE',
                headers: { Accept: 'application/json' },
            });
            if (res && res.ok) {
                const p = getPaginator(cfg.paginatorKey);
                p.state.items = p.state.items.filter((it) => Number(it.shorts_id) !== Number(shortsId));
                renderShortsSubsection(kind);
            }
        } catch (_) {}
    }

    async function handleClearShortsHistory() {
        if (!isAuthenticated()) return;
        const confirmFn = typeof global.confirm === 'function' ? global.confirm : null;
        if (confirmFn && !confirmFn('Очистить историю просмотренных Shorts?')) {
            return;
        }
        try {
            const res = await global.BochflixAuth.apiFetch('/api/user/shorts/history', {
                method: 'DELETE',
                headers: { Accept: 'application/json' },
            });
            if (res && res.ok) {
                const p = getPaginator(SHORTS_SUBSECTIONS.history.paginatorKey);
                p.reset();
                p.state.loadedOnce = true;
                p.state.hasMore = false;
                renderShortsSubsection('history');
                if (global.BochflixUserData && typeof global.BochflixUserData.showNotice === 'function') {
                    global.BochflixUserData.showNotice('История Shorts очищена.');
                }
            }
        } catch (_) {}
    }

    function setupShortsSliderControls(kind) {
        const cfg = SHORTS_SUBSECTIONS[kind];
        if (!cfg) return;
        const slider = document.getElementById(cfg.sliderId);
        const prevBtn = document.getElementById(cfg.prevBtnId);
        const nextBtn = document.getElementById(cfg.nextBtnId);
        const clearBtn = cfg.clearBtnId ? document.getElementById(cfg.clearBtnId) : null;

        if (prevBtn && slider) {
            prevBtn.addEventListener('click', () => {
                const step = Math.max(240, Math.round(slider.clientWidth * 0.72));
                slider.scrollBy({ left: -step, behavior: 'smooth' });
            });
        }
        if (nextBtn && slider) {
            nextBtn.addEventListener('click', () => {
                const step = Math.max(240, Math.round(slider.clientWidth * 0.72));
                slider.scrollBy({ left: step, behavior: 'smooth' });
            });
        }
        if (clearBtn) {
            clearBtn.addEventListener('click', handleClearShortsHistory);
        }

        if (!slider || slider.dataset.sliderInit === 'true') return;
        slider.dataset.sliderInit = 'true';

        slider.addEventListener('scroll', () => {
            updateShortsSliderArrows(kind);
            const p = getPaginator(cfg.paginatorKey);
            if (p.state.hasMore && !p.state.loading && slider.scrollLeft + slider.clientWidth >= slider.scrollWidth - 260) {
                loadShortsSubsection(kind);
            }
        }, { passive: true });

        if (typeof global.addEventListener === 'function') {
            global.addEventListener('resize', () => updateShortsSliderArrows(kind), { passive: true });
        }

        // Перетаскивание мышью влево/вправо на десктопе
        let isDown = false;
        let hasDragged = false;
        let startX = 0;
        let startScroll = 0;

        const setSuppressClicks = (flag) => {
            slider.querySelectorAll('.library-short-card').forEach((card) => {
                if (flag) {
                    card.dataset.suppressClick = 'true';
                } else {
                    setTimeout(() => {
                        delete card.dataset.suppressClick;
                    }, 0);
                }
            });
        };

        slider.addEventListener('mousedown', (e) => {
            if (e.button !== 0 || slider.scrollWidth <= slider.clientWidth + 2) return;
            if (e.target && e.target.closest && e.target.closest('[data-short-remove], .library-short-card--more')) return;
            isDown = true;
            hasDragged = false;
            startX = e.pageX - slider.offsetLeft;
            startScroll = slider.scrollLeft;
            slider.classList.add('is-dragging');
        });

        slider.addEventListener('mousemove', (e) => {
            if (!isDown) return;
            const x = e.pageX - slider.offsetLeft;
            if (Math.abs(x - startX) > 10) {
                hasDragged = true;
                setSuppressClicks(true);
            }
            if (hasDragged) {
                e.preventDefault();
                slider.scrollLeft = startScroll - (x - startX) * 1.25;
            }
        });

        const endDrag = () => {
            if (!isDown) return;
            isDown = false;
            slider.classList.remove('is-dragging');
            if (hasDragged) {
                setSuppressClicks(false);
            }
            hasDragged = false;
            updateShortsSliderArrows(kind);
        };

        slider.addEventListener('mouseup', endDrag);
        slider.addEventListener('mouseleave', endDrag);
        if (typeof global.addEventListener === 'function') {
            global.addEventListener('mouseup', endDrag);
        }
    }

    async function refreshVisibleSections() {
        const tasks = [loadSection(activeTab)];
        if (SHORTS_SUBSECTIONS[activeTab]) {
            tasks.push(loadShortsSubsection(activeTab));
        }
        await Promise.all(tasks);
        updateAllEmptyBanner();
    }

    function updateAuthUI() {
        const guestEl = document.getElementById('library-guest-state');
        const emptyAllEl = document.getElementById('library-all-empty');
        const sectionsEl = document.getElementById('library-sections');
        const tabsEl = document.getElementById('library-tabs');
        const favTitleEl = document.getElementById('favorites-section-title');
        const readonlyBadgeEl = document.getElementById('public-readonly-badge');
        const favSectionEl = document.getElementById('section-favorites');
        const publicToken = getPublicShareTokenFromUrl();

        if (publicToken) {
            if (guestEl) guestEl.hidden = true;
            if (emptyAllEl) emptyAllEl.hidden = true;
            if (tabsEl) tabsEl.hidden = true;
            if (sectionsEl) {
                sectionsEl.hidden = false;
                if (sectionsEl.classList && typeof sectionsEl.classList.add === 'function') {
                    sectionsEl.classList.add('library-sections--single');
                }
            }
            if (favTitleEl) favTitleEl.textContent = 'Публичное избранное';
            if (readonlyBadgeEl) readonlyBadgeEl.hidden = false;

            Object.keys(SECTIONS).forEach((key) => {
                const secEl = document.getElementById(`section-${key}`);
                if (secEl) secEl.hidden = key !== 'favorites';
            });
            if (favSectionEl) favSectionEl.hidden = false;
            renderShortsSubsection('favorites');
            renderShareControls();
            loadPublicShareSection();
            return;
        }

        if (favTitleEl) favTitleEl.textContent = 'Избранное';
        if (readonlyBadgeEl) readonlyBadgeEl.hidden = true;
        applyTabSelection(activeTab);

        const authed = isAuthenticated();

        if (guestEl) guestEl.hidden = authed;
        if (sectionsEl) sectionsEl.hidden = !authed;
        if (tabsEl) tabsEl.hidden = !authed;
        if (emptyAllEl) emptyAllEl.hidden = true;

        if (authed) {
            loadShareStatus();
            refreshVisibleSections();
        } else {
            shareState = { enabled: false, token: null, share_url: null, loaded: false, busy: false, loadingLink: false };
            renderShareControls();
            Object.keys(SECTIONS).forEach((k) => {
                if (paginators[k]) paginators[k].reset();
                const grid = document.getElementById(`grid-${k}`);
                const footer = document.getElementById(`footer-${k}`);
                const secEl = document.getElementById(`section-${k}`);
                if (grid) grid.innerHTML = '';
                if (footer) footer.innerHTML = '';
                if (secEl) secEl.hidden = true;
            });
            Object.keys(SHORTS_SUBSECTIONS).forEach((kind) => {
                const key = SHORTS_SUBSECTIONS[kind].paginatorKey;
                if (paginators[key]) paginators[key].reset();
                renderShortsSubsection(kind);
            });
        }
    }

    function enableTrackDrag(track) {
        if (!track || track.dataset.dragInit === 'true') return;
        track.dataset.dragInit = 'true';
        track.setAttribute('tabindex', '0');

        let isDown = false;
        let hasDragged = false;
        let startX = 0;
        let scrollLeft = 0;

        const setCardsDragging = (dragging) => {
            track.querySelectorAll('.main__standart-card--item').forEach((card) => {
                card.classList.toggle('is-dragging', dragging);
                if (dragging) {
                    card.dataset.suppressClick = 'true';
                } else {
                    setTimeout(() => {
                        delete card.dataset.suppressClick;
                    }, 0);
                }
            });
        };

        track.addEventListener('mousedown', (e) => {
            if ((track.closest && track.closest('.library-sections--single')) || e.button !== 0) return;
            if (track.scrollWidth <= track.clientWidth + 2) return;
            if (e.target.closest('.main__card-btn--fav, .main__card-btn--watch-later, .main__card-btn--watch, .main__card-btn--remove-history')) {
                return;
            }
            isDown = true;
            hasDragged = false;
            track.classList.add('active');
            startX = e.pageX - track.offsetLeft;
            scrollLeft = track.scrollLeft;
        });

        track.addEventListener('mousemove', (e) => {
            if (!isDown) return;
            const x = e.pageX - track.offsetLeft;
            const delta = Math.abs(x - startX);
            if (delta > 14) {
                hasDragged = true;
                setCardsDragging(true);
            }
            if (hasDragged) {
                e.preventDefault();
                track.scrollLeft = scrollLeft - (x - startX) * 1.4;
            }
        });

        const stopDrag = () => {
            if (!isDown) return;
            isDown = false;
            track.classList.remove('active');
            if (hasDragged) {
                setCardsDragging(false);
            } else {
                track.querySelectorAll('.main__standart-card--item').forEach((card) => {
                    card.classList.remove('is-dragging');
                    delete card.dataset.suppressClick;
                });
            }
            hasDragged = false;
        };

        track.addEventListener('mouseup', stopDrag);
        track.addEventListener('mouseleave', stopDrag);
        if (typeof global.addEventListener === 'function') {
            global.addEventListener('mouseup', stopDrag);
            global.addEventListener('blur', stopDrag);
            global.addEventListener('dragend', stopDrag);
        }
    }

    function setupAsideAndHeader() {
        const wrapper = document.querySelector('.wrapper');
        const arrowAside = document.querySelector('.aside__top-arrow');
        const openAsideBtn = document.getElementById('btn-open-aside');
        const asideLogo = document.querySelector('.aside__top-logo');
        const header = document.querySelector('.header');

        try {
            const isAsideCollapsed = global.localStorage && global.localStorage.getItem(ASIDE_COLLAPSED_KEY) === 'true';
            if (isAsideCollapsed && wrapper && wrapper.classList && !wrapper.classList.contains('wrapper--aside-collapsed')) {
                wrapper.classList.add('wrapper--aside-collapsed');
            }
        } catch (_) {}

        const getY = () => Math.max(
            global.scrollY || 0,
            (document.scrollingElement && document.scrollingElement.scrollTop) || 0,
            (document.body && document.body.scrollTop) || 0,
            0
        );

        const HEADER_H = 80;
        let lastY = getY();

        const setHeaderHidden = (hide) => {
            if (!header || !header.classList) return;
            if (header.classList.contains('header--hidden') === hide) return;
            if (header.style) header.style.transitionDelay = '0s';
            header.classList.toggle('header--hidden', hide);
        };

        const resetHeaderDelay = () => {
            if (!header || !header.classList) return;
            header.classList.remove('header--hidden');
            if (header.style) header.style.transitionDelay = '';
            lastY = getY();
        };

        if (header && typeof header.addEventListener === 'function') {
            header.addEventListener('transitionend', () => {
                if (header.style) header.style.transitionDelay = '';
            });
        }

        if (asideLogo) {
            asideLogo.addEventListener('click', () => {
                navigatePage('index.html');
            });
        }

        if (arrowAside && wrapper) {
            arrowAside.addEventListener('click', (e) => {
                e.preventDefault();
                resetHeaderDelay();
                wrapper.classList.add('wrapper--aside-collapsed');
                try {
                    global.localStorage && global.localStorage.setItem(ASIDE_COLLAPSED_KEY, 'true');
                } catch (_) {}
            });
        }

        if (openAsideBtn && wrapper) {
            openAsideBtn.addEventListener('click', (e) => {
                e.preventDefault();
                resetHeaderDelay();
                wrapper.classList.remove('wrapper--aside-collapsed');
                try {
                    global.localStorage && global.localStorage.setItem(ASIDE_COLLAPSED_KEY, 'false');
                } catch (_) {}
            });
        }

        if (header && typeof global.addEventListener === 'function') {
            global.addEventListener('scroll', () => {
                const y = getY();
                const isMobile = typeof global.innerWidth === 'number' && global.innerWidth <= 767;
                const asideCollapsed = Boolean(
                    wrapper && wrapper.classList && wrapper.classList.contains('wrapper--aside-collapsed')
                );
                if (!isMobile && !asideCollapsed) {
                    setHeaderHidden(false);
                    lastY = y;
                    return;
                }
                if (y <= HEADER_H) setHeaderHidden(false);
                else if (y > lastY) setHeaderHidden(true);
                else if (y < lastY) setHeaderHidden(false);
                lastY = y;
            }, { passive: true, capture: true });
        }
    }

    function navigatePage(url) {
        if (global.BochflixNav && typeof global.BochflixNav.go === 'function') {
            global.BochflixNav.go(url);
        } else {
            global.location.href = url;
        }
    }

    function setupNavigation() {
        setupAsideAndHeader();

        document.querySelectorAll('[data-lib-nav="home"]').forEach((el) => {
            el.addEventListener('click', (e) => {
                e.preventDefault();
                navigatePage('index.html');
            });
        });

        document.querySelectorAll('[data-lib-nav="popular"]').forEach((el) => {
            el.addEventListener('click', (e) => {
                e.preventDefault();
                navigatePage('catalog.html?genre=popular');
            });
        });

        document.querySelectorAll('[data-lib-nav="catalog"]').forEach((el) => {
            el.addEventListener('click', (e) => {
                e.preventDefault();
                navigatePage('catalog.html');
            });
        });

        document.querySelectorAll('[data-lib-nav="shorts"]').forEach((el) => {
            el.style.cursor = 'pointer';
            el.addEventListener('click', (e) => {
                e.preventDefault();
                navigatePage('shorts.html');
            });
        });

        document.querySelectorAll('[data-lib-tab]').forEach((el) => {
            el.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopImmediatePropagation();
                const tab = normalizeTab(el.getAttribute('data-lib-tab') || DEFAULT_TAB);
                if (tab === 'favorites' && !isAuthenticated()) {
                    if (global.BochflixAuth && typeof global.BochflixAuth.requireAuth === 'function') {
                        global.BochflixAuth.requireAuth(() => {
                            if (getPublicShareTokenFromUrl()) {
                                navigatePage('library.html#favorites');
                            } else {
                                selectTab('favorites');
                            }
                        }, {
                            mode: 'register',
                            triggerEl: el,
                        });
                        return;
                    }
                }
                if (getPublicShareTokenFromUrl()) {
                    navigatePage(`library.html#${tab}`);
                    return;
                }
                selectTab(tab);
            });
        });

        document.querySelectorAll('.library-tab').forEach((btn) => {
            btn.addEventListener('click', () => {
                selectTab(normalizeTab(btn.getAttribute('data-tab') || DEFAULT_TAB));
            });
        });

        document.querySelectorAll('.main__standart-card--track').forEach(enableTrackDrag);

        const clearBtn = document.getElementById('btn-clear-history');
        if (clearBtn) {
            clearBtn.addEventListener('click', handleClearHistory);
        }

        setupShortsSliderControls('favorites');
        setupShortsSliderControls('history');

        const loginBtn = document.getElementById('btn-library-login');
        if (loginBtn) {
            loginBtn.addEventListener('click', () => {
                if (global.BochflixAuth && typeof global.BochflixAuth.showAuthPrompt === 'function') {
                    global.BochflixAuth.showAuthPrompt({ mode: 'login' });
                }
            });
        }
    }

    async function init() {
        setupNavigation();
        applyTabSelection(resolveActiveTabFromHash());

        if (global.BochflixAuth && typeof global.BochflixAuth.init === 'function') {
            await global.BochflixAuth.init();
        }
        if (global.BochflixUserData && typeof global.BochflixUserData.init === 'function') {
            await global.BochflixUserData.init();
        }

        updateAuthUI();

        document.addEventListener('bochflix:auth-change', () => {
            if (getPublicShareTokenFromUrl()) return;
            Object.keys(SECTIONS).forEach((k) => {
                if (paginators[k]) paginators[k].reset();
            });
            Object.keys(SHORTS_SUBSECTIONS).forEach((kind) => {
                const key = SHORTS_SUBSECTIONS[kind].paginatorKey;
                if (paginators[key]) paginators[key].reset();
            });
            updateAuthUI();
        });

        document.addEventListener('bochflix:user-lists-updated', () => {
            if (getPublicShareTokenFromUrl() || !isAuthenticated()) return;
            if (paginators.favorites && paginators.favorites.state.loadedOnce && global.BochflixUserData) {
                const prevItems = paginators.favorites.state.items;
                const nextItems = prevItems.filter((it) => global.BochflixUserData.isFavorite(it.id));
                if (nextItems.length !== prevItems.length) {
                    paginators.favorites.state.items = nextItems;
                    renderSection('favorites');
                }
            }
            if (paginators['watch-later'] && paginators['watch-later'].state.loadedOnce && global.BochflixUserData) {
                const prevItems = paginators['watch-later'].state.items;
                const nextItems = prevItems.filter((it) => global.BochflixUserData.isWatchLater(it.id));
                if (nextItems.length !== prevItems.length) {
                    paginators['watch-later'].state.items = nextItems;
                    renderSection('watch-later');
                }
            }
        });

        global.addEventListener('hashchange', () => {
            if (getPublicShareTokenFromUrl()) return;
            applyTabSelection(resolveActiveTabFromHash(), true);
            if (isAuthenticated()) {
                refreshVisibleSections();
            }
        });
    }

    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', init);
        } else {
            init();
        }
    }

    global.BochflixLibraryPage = {
        clampLimit,
        formatTime,
        createSectionPaginator,
        reloadSection,
        selectTab,
    };
})(window);

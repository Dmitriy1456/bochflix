/**
 * ==============================================================================
 * BOCHFLIX — ИНТЕРАКТИВНЫЙ ПОИСК В ВЕРХНЕМ И БОКОВОМ МЕНЮ (header-search.js)
 * ==============================================================================
 * 1. Верхнее меню (.header):
 *    - Бесшовно привязывает геометрию строки поиска к координатам нажатой лупы.
 *    - На ПК и планшете ширина поиска симметрично отцентрирована, а на смартфоне —
 *      почти во всю ширину экрана.
 * 2. Боковое меню (.aside__search):
 *    - При фокусе или вводе правая основная область контента затемняется и блюрится
 *      (.aside-search-backdrop), блокируя прокрутку, клики и шорткаты основной страницы.
 *    - Справа от боковой панели появляется блок результатов (.aside-search__panel)
 *      в едином монотонном стиле с миниатюрами постеров 2:3 и переходом на карточку.
 * 3. Подключён к бэкенду GET /api/movies/search (каскадный поиск + раскладка +
 *    транслитерация + опечатки).
 */

(function (global) {
    'use strict';

    const DEFAULT_POSTER = '../IMAGES/error_items/error_items-img/bochflix-test-img-2.jpg';
    const DEBOUNCE_MS = 160;
    const LOADING_DELAY_MS = 180;
    const CACHE_TTL_MS = 30000;
    const CACHE_MAX = 60;
    const SEARCH_LIMIT = 8;
    const ASIDE_SEARCH_LIMIT = 12;
    const resultCache = new Map();

    function createCloseIconSvg(className) {
        const svgNS = 'http://www.w3.org/2000/svg';
        const svg = document.createElementNS(svgNS, 'svg');
        svg.setAttribute('class', className);
        svg.setAttribute('viewBox', '0 0 24 24');
        svg.setAttribute('fill', 'none');
        svg.setAttribute('stroke', 'currentColor');
        svg.setAttribute('stroke-width', '2.4');
        svg.setAttribute('stroke-linecap', 'round');
        svg.setAttribute('aria-hidden', 'true');
        const path = document.createElementNS(svgNS, 'path');
        path.setAttribute('d', 'M6 6L18 18M18 6L6 18');
        svg.appendChild(path);
        return svg;
    }

    function getApiBaseUrl() {
        if (global.BOCHFLIX_API_URL) {
            return String(global.BOCHFLIX_API_URL).replace(/\/+$/, '');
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

    function resolveAssetUrl(url) {
        if (!url) return '';
        const raw = String(url).trim();
        if (!raw) return '';
        if (/^(https?:)?\/\//i.test(raw) || raw.startsWith('data:') || raw.startsWith('..')) {
            return raw;
        }
        const cleanPath = raw.startsWith('/') ? raw : `/${raw}`;
        const base = getApiBaseUrl();
        return base ? `${base}${cleanPath}` : cleanPath;
    }

    function normalizeMatchStr(str) {
        return String(str || '').toLowerCase().replace(/ё/g, 'е');
    }

    function appendHighlightedText(parentEl, rawText, highlightQuery) {
        const textStr = String(rawText || '');
        if (!textStr) return;

        const normText = normalizeMatchStr(textStr);
        const normQuery = normalizeMatchStr(highlightQuery).trim();
        if (!normQuery || normText.length !== textStr.length) {
            parentEl.appendChild(document.createTextNode(textStr));
            return;
        }

        let matchStart = normText.indexOf(normQuery);
        let matchLen = normQuery.length;

        if (matchStart === -1) {
            const words = normQuery.split(/\s+/).filter((w) => w.length >= 2);
            for (let i = 0; i < words.length; i += 1) {
                const idx = normText.indexOf(words[i]);
                if (idx !== -1) {
                    matchStart = idx;
                    matchLen = words[i].length;
                    break;
                }
            }
        }

        if (matchStart === -1 || matchLen <= 0) {
            parentEl.appendChild(document.createTextNode(textStr));
            return;
        }

        if (matchStart > 0) {
            parentEl.appendChild(document.createTextNode(textStr.slice(0, matchStart)));
        }
        const mark = document.createElement('mark');
        mark.className = 'header-search__highlight';
        mark.textContent = textStr.slice(matchStart, matchStart + matchLen);
        parentEl.appendChild(mark);
        if (matchStart + matchLen < textStr.length) {
            parentEl.appendChild(document.createTextNode(textStr.slice(matchStart + matchLen)));
        }
    }

    function clearElementChildren(el) {
        if (!el) return;
        while (el.firstChild) {
            el.removeChild(el.firstChild);
        }
    }

    function renderStatusInto(targetEl, message, { onShow } = {}) {
        if (!targetEl) return;
        clearElementChildren(targetEl);
        const statusEl = document.createElement('div');
        statusEl.className = 'header-search__status';
        statusEl.textContent = message;
        targetEl.appendChild(statusEl);
        if (typeof onShow === 'function') {
            onShow();
        }
    }

    function renderSearchResultsInto(targetEl, data, rawQuery, { onItemClick, onShow } = {}) {
        if (!targetEl) return;
        clearElementChildren(targetEl);

        const items = Array.isArray(data && data.items) ? data.items : [];
        if (items.length === 0) {
            renderStatusInto(targetEl, 'Ничего не найдено', { onShow });
            return;
        }

        if (data && data.corrected_query && data.match_type && data.match_type !== 'direct') {
            const hintEl = document.createElement('div');
            hintEl.className = 'header-search__hint';
            const prefix = data.match_type === 'fuzzy'
                ? 'Похожие результаты для '
                : 'Показаны результаты для ';
            hintEl.appendChild(document.createTextNode(prefix));
            const querySpan = document.createElement('span');
            querySpan.className = 'header-search__hint-query';
            querySpan.textContent = `«${data.corrected_query}»`;
            hintEl.appendChild(querySpan);
            targetEl.appendChild(hintEl);
        }

        const listEl = document.createElement('div');
        listEl.className = 'header-search__list';

        const highlightTerm = String((data && data.corrected_query) || rawQuery || '').trim();

        items.forEach((item) => {
            if (!item) return;
            const ident = item.id !== undefined && item.id !== null ? item.id : item.pnr;
            if (ident === undefined || ident === null || ident === '') return;

            const link = document.createElement('a');
            link.className = 'header-search__item';
            link.setAttribute('role', 'option');
            link.setAttribute('aria-selected', 'false');
            link.href = `information.html?id=${encodeURIComponent(String(ident))}`;

            const thumbWrap = document.createElement('div');
            thumbWrap.className = 'header-search__thumb-wrap';
            const thumbImg = document.createElement('img');
            thumbImg.className = 'header-search__thumb';
            thumbImg.alt = '';
            thumbImg.setAttribute('aria-hidden', 'true');
            thumbImg.loading = 'lazy';
            thumbImg.decoding = 'async';
            thumbImg.src = resolveAssetUrl(item.poster_url) || DEFAULT_POSTER;
            thumbImg.addEventListener('error', () => {
                if (thumbImg.dataset.fallbackApplied === '1') return;
                thumbImg.dataset.fallbackApplied = '1';
                thumbImg.src = DEFAULT_POSTER;
            });
            thumbWrap.appendChild(thumbImg);
            link.appendChild(thumbWrap);

            const mainEl = document.createElement('div');
            mainEl.className = 'header-search__item-main';

            const titleEl = document.createElement('div');
            titleEl.className = 'header-search__item-title';
            appendHighlightedText(titleEl, item.title || '', highlightTerm);
            mainEl.appendChild(titleEl);

            const origTitle = item.original_title ? String(item.original_title).trim() : '';
            const mainTitle = item.title ? String(item.title).trim() : '';
            if (origTitle && origTitle.toLowerCase() !== mainTitle.toLowerCase()) {
                const origEl = document.createElement('div');
                origEl.className = 'header-search__item-orig';
                appendHighlightedText(origEl, origTitle, highlightTerm);
                mainEl.appendChild(origEl);
            }

            const metaEl = document.createElement('div');
            metaEl.className = 'header-search__item-meta';

            const badgeEl = document.createElement('span');
            badgeEl.className = item.is_series
                ? 'header-search__badge header-search__badge--series'
                : 'header-search__badge';
            badgeEl.textContent = item.is_series ? 'Сериал' : 'Фильм';
            metaEl.appendChild(badgeEl);

            if (item.year !== undefined && item.year !== null && item.year !== '') {
                const yearEl = document.createElement('span');
                yearEl.className = 'header-search__year';
                yearEl.textContent = String(item.year);
                metaEl.appendChild(yearEl);
            }

            link.appendChild(mainEl);
            link.appendChild(metaEl);

            if (typeof onItemClick === 'function') {
                link.addEventListener('click', onItemClick);
            }

            listEl.appendChild(link);
        });

        targetEl.appendChild(listEl);
        if (typeof onShow === 'function') {
            onShow();
        }
    }

    function renderAsideStatusInto(targetEl, message, { onShow } = {}) {
        if (!targetEl) return;
        clearElementChildren(targetEl);
        const statusEl = document.createElement('div');
        statusEl.className = 'aside-search__status';
        statusEl.textContent = message;
        targetEl.appendChild(statusEl);
        if (typeof onShow === 'function') {
            onShow();
        }
    }

    function renderAsideCardsInto(targetEl, data, rawQuery, { onItemClick, onShow } = {}) {
        if (!targetEl) return;
        clearElementChildren(targetEl);

        const items = Array.isArray(data && data.items) ? data.items : [];
        if (items.length === 0) {
            renderAsideStatusInto(targetEl, 'Ничего не найдено', { onShow });
            return;
        }

        if (data && data.corrected_query && data.match_type && data.match_type !== 'direct') {
            const hintEl = document.createElement('div');
            hintEl.className = 'aside-search__hint';
            const prefix = data.match_type === 'fuzzy'
                ? 'Похожие результаты для '
                : 'Показаны результаты для ';
            hintEl.appendChild(document.createTextNode(prefix));
            const querySpan = document.createElement('span');
            querySpan.className = 'header-search__hint-query';
            querySpan.textContent = `«${data.corrected_query}»`;
            hintEl.appendChild(querySpan);
            targetEl.appendChild(hintEl);
        }

        const gridEl = document.createElement('div');
        gridEl.className = 'aside-search__grid';

        const highlightTerm = String((data && data.corrected_query) || rawQuery || '').trim();

        items.forEach((item) => {
            if (!item) return;
            const ident = item.id !== undefined && item.id !== null ? item.id : item.pnr;
            if (ident === undefined || ident === null || ident === '') return;

            const card = document.createElement('a');
            card.className = 'aside-search__card';
            card.setAttribute('role', 'option');
            card.setAttribute('aria-selected', 'false');
            card.href = `information.html?id=${encodeURIComponent(String(ident))}`;

            const posterWrap = document.createElement('div');
            posterWrap.className = 'aside-search__card-poster';

            const posterImg = document.createElement('img');
            posterImg.className = 'aside-search__card-img';
            posterImg.alt = item.title ? String(item.title) : '';
            posterImg.loading = 'lazy';
            posterImg.decoding = 'async';
            posterImg.src = resolveAssetUrl(item.poster_url) || DEFAULT_POSTER;
            posterImg.addEventListener('error', () => {
                if (posterImg.dataset.fallbackApplied === '1') return;
                posterImg.dataset.fallbackApplied = '1';
                posterImg.src = DEFAULT_POSTER;
            });
            posterWrap.appendChild(posterImg);

            const badgeEl = document.createElement('span');
            badgeEl.className = item.is_series
                ? 'aside-search__card-badge aside-search__card-badge--series'
                : 'aside-search__card-badge';
            badgeEl.textContent = item.is_series ? 'Сериал' : 'Фильм';
            posterWrap.appendChild(badgeEl);

            if (item.year !== undefined && item.year !== null && item.year !== '') {
                const yearEl = document.createElement('span');
                yearEl.className = 'aside-search__card-year';
                yearEl.textContent = String(item.year);
                posterWrap.appendChild(yearEl);
            }

            const infoEl = document.createElement('div');
            infoEl.className = 'aside-search__card-info';

            const titleEl = document.createElement('div');
            titleEl.className = 'aside-search__card-title';
            appendHighlightedText(titleEl, item.title || '', highlightTerm);
            infoEl.appendChild(titleEl);

            const origTitle = item.original_title ? String(item.original_title).trim() : '';
            const mainTitle = item.title ? String(item.title).trim() : '';
            if (origTitle && origTitle.toLowerCase() !== mainTitle.toLowerCase()) {
                const origEl = document.createElement('div');
                origEl.className = 'aside-search__card-orig';
                appendHighlightedText(origEl, origTitle, highlightTerm);
                infoEl.appendChild(origEl);
            }

            card.appendChild(posterWrap);
            card.appendChild(infoEl);

            if (typeof onItemClick === 'function') {
                card.addEventListener('click', onItemClick);
            }

            gridEl.appendChild(card);
        });

        targetEl.appendChild(gridEl);
        if (typeof onShow === 'function') {
            onShow();
        }
    }

    function moveActiveOption(containerEl, currentIdx, delta, selector = '.header-search__item') {
        if (!containerEl) return -1;
        const items = Array.from(containerEl.querySelectorAll(selector));
        if (items.length === 0) return -1;

        let nextIdx = currentIdx + delta;
        if (nextIdx < 0) nextIdx = items.length - 1;
        if (nextIdx >= items.length) nextIdx = 0;

        items.forEach((el, idx) => {
            const isCurr = idx === nextIdx;
            el.classList.toggle('is-active', isCurr);
            el.setAttribute('aria-selected', isCurr ? 'true' : 'false');
        });

        if (items[nextIdx] && typeof items[nextIdx].scrollIntoView === 'function') {
            items[nextIdx].scrollIntoView({ block: 'nearest' });
        }
        return nextIdx;
    }

    async function fetchMoviesSearch(trimmed, signal, limit = SEARCH_LIMIT) {
        const cacheKey = `${limit}:${trimmed.toLowerCase()}`;
        const cached = resultCache.get(cacheKey);
        if (cached && (Date.now() - cached.ts) < CACHE_TTL_MS) {
            return cached.data;
        }

        const url = `${getApiBaseUrl()}/api/movies/search?q=${encodeURIComponent(trimmed)}&limit=${limit}`;
        const resp = await fetch(url, {
            method: 'GET',
            headers: { Accept: 'application/json' },
            signal,
        });

        if (!resp.ok) {
            throw new Error(`HTTP ${resp.status}`);
        }

        const data = await resp.json();
        if (resultCache.size >= CACHE_MAX) {
            const oldestKey = resultCache.keys().next().value;
            if (oldestKey !== undefined) {
                resultCache.delete(oldestKey);
            }
        }
        resultCache.set(cacheKey, { ts: Date.now(), data });
        return data;
    }

    function initHeaderSearch() {
        const header = document.querySelector('.header');
        if (!header) return;

        const triggers = Array.from(
            header.querySelectorAll('.header__center-item-img, #header-search--mobile, .header__right-icon--mobile')
        );
        if (triggers.length === 0) return;

        // Затемняющая подложка в корне body (выше .wrapper, aside и aside--mobile)
        let backdrop = document.querySelector('.header-search-backdrop');
        if (!backdrop) {
            backdrop = document.createElement('div');
            backdrop.className = 'header-search-backdrop';
            backdrop.setAttribute('aria-hidden', 'true');
            document.body.appendChild(backdrop);
        }

        // Разметка .header-search в корне body (строго поверх затемнения)
        let container = document.querySelector('.header-search');
        if (!container) {
            container = document.createElement('div');
            container.className = 'header-search';
            container.setAttribute('role', 'search');
            container.setAttribute('aria-hidden', 'true');
            container.innerHTML =
                '<div class="header-search__stage">' +
                '  <button type="button" class="header-search__back" aria-label="Закрыть поиск">' +
                '    <img src="../IMAGES/icons/arrow.svg" alt="" class="header-search__back-icon">' +
                '  </button>' +
                '  <div class="header-search__field">' +
                '    <input type="search" class="header-search__input" placeholder="Поиск фильмов и сериалов..." autocomplete="off" spellcheck="false" enterkeyhint="search" aria-label="Поиск фильмов и сериалов">' +
                '    <button type="button" class="header-search__clear" aria-label="Очистить запрос">&times;</button>' +
                '    <img src="../IMAGES/icons/lupa_w.svg" alt="" class="header-search__icon" aria-hidden="true">' +
                '  </div>' +
                '  <div class="header-search__dropdown" role="listbox" aria-label="Результаты поиска" hidden></div>' +
                '</div>';
            document.body.appendChild(container);
        } else if (container.parentElement !== document.body) {
            document.body.appendChild(container);
        }

        const backBtn = container.querySelector('.header-search__back');
        const field = container.querySelector('.header-search__field');
        const input = container.querySelector('.header-search__input');
        const clearBtn = container.querySelector('.header-search__clear');
        if (clearBtn && !clearBtn.querySelector('svg')) {
            clearElementChildren(clearBtn);
            clearBtn.appendChild(createCloseIconSvg('header-search__clear-icon'));
        }
        const dropdown = container.querySelector('.header-search__dropdown');

        let isOpen = false;
        let lastTrigger = null;
        let debounceTimer = null;
        let loadingTimer = null;
        let abortController = null;
        let requestSeq = 0;
        let activeIndex = -1;

        function getVisibleTrigger(preferred) {
            if (preferred) {
                const r = preferred.getBoundingClientRect();
                if (r.width > 0 && r.height > 0) return preferred;
            }
            return (
                triggers.find((el) => {
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                }) || triggers[0]
            );
        }

        /**
         * Вычисляет точные CSS-переменные от положения нажатой иконки лупы:
         * - Лупа внутри .header-search__field ложится пиксель-в-пиксель поверх исходной.
         * - На ПК/планшете окно симметрично отцентрировано.
         * - На смартфоне — почти всю ширину экрана.
         */
        function syncGeometryFromTrigger(triggerEl) {
            const anchor = getVisibleTrigger(triggerEl);
            if (!anchor) return null;

            const iconRect = anchor.getBoundingClientRect();
            if (iconRect.width <= 0 || iconRect.height <= 0) return anchor;

            const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
            const isMobile = vw <= 767;
            const stageHeight = isMobile ? 42 : 48;
            const iconSize = Math.round(iconRect.width * 100) / 100;
            const iconPadRight = isMobile ? 12 : 14;

            // Правый край строки поиска ставим так, чтобы .header-search__icon (right: iconPadRight)
            // совпала по горизонтали с нажатой лупой с точностью до долей пикселя
            const stageRight = Math.min(vw - 6, iconRect.right + iconPadRight);

            // На смартфоне — почти во всю ширину экрана;
            // на ПК и планшете растягиваем длину влево симметрично правому краю (vw - stageRight),
            // чтобы окно поиска стояло строго по центру экрана, а сама лупа не сдвигалась ни на пиксель.
            let stageLeft = 12;
            if (!isMobile) {
                const symmetricLeft = vw - stageRight;
                stageLeft = Math.max(16, Math.min(symmetricLeft, stageRight - stageHeight - 160));
            }

            const stageWidth = Math.max(stageHeight + 120, stageRight - stageLeft);
            const stageTop = Math.max(4, iconRect.top + iconRect.height / 2 - stageHeight / 2);
            const collapsedWidth = Math.round((iconSize + iconPadRight * 2) * 100) / 100;

            container.style.setProperty('--search-stage-left', `${Math.round(stageLeft * 100) / 100}px`);
            container.style.setProperty('--search-stage-top', `${Math.round(stageTop * 100) / 100}px`);
            container.style.setProperty('--search-stage-width', `${Math.round(stageWidth * 100) / 100}px`);
            container.style.setProperty('--search-stage-height', `${stageHeight}px`);
            container.style.setProperty('--search-icon-size', `${iconSize}px`);
            container.style.setProperty('--search-icon-pad-right', `${iconPadRight}px`);
            container.style.setProperty('--search-collapsed-w', `${collapsedWidth}px`);

            return anchor;
        }

        function syncHasValue() {
            if (!field || !input) return;
            field.classList.toggle('has-value', input.value.length > 0);
        }

        function clearAnchorMarkers() {
            triggers.forEach((el) => el.classList.remove('is-search-anchor'));
        }

        function cancelPendingSearch() {
            if (debounceTimer !== null) {
                clearTimeout(debounceTimer);
                debounceTimer = null;
            }
            if (loadingTimer !== null) {
                clearTimeout(loadingTimer);
                loadingTimer = null;
            }
            if (abortController) {
                abortController.abort();
                abortController = null;
            }
        }

        function hideDropdown() {
            activeIndex = -1;
            if (!dropdown) return;
            dropdown.classList.remove('is-visible');
            dropdown.hidden = true;
            clearElementChildren(dropdown);
        }

        function showDropdown() {
            if (!dropdown) return;
            dropdown.hidden = false;
            void dropdown.offsetHeight;
            dropdown.classList.add('is-visible');
        }

        function renderStatus(message) {
            activeIndex = -1;
            renderStatusInto(dropdown, message, { onShow: showDropdown });
        }

        function renderResults(data, rawQuery) {
            activeIndex = -1;
            renderSearchResultsInto(dropdown, data, rawQuery, {
                onShow: showDropdown,
                onItemClick: () => {
                    document.body.classList.remove('is-header-search-open');
                },
            });
        }

        async function executeSearch(rawQuery) {
            const trimmed = String(rawQuery || '').trim();
            if (!trimmed) {
                cancelPendingSearch();
                hideDropdown();
                return;
            }

            const cacheKey = `${SEARCH_LIMIT}:${trimmed.toLowerCase()}`;
            const cached = resultCache.get(cacheKey);
            if (cached && (Date.now() - cached.ts) < CACHE_TTL_MS) {
                cancelPendingSearch();
                if (isOpen) {
                    renderResults(cached.data, trimmed);
                }
                return;
            }

            cancelPendingSearch();
            const controller = new AbortController();
            abortController = controller;
            requestSeq += 1;
            const seq = requestSeq;

            loadingTimer = setTimeout(() => {
                loadingTimer = null;
                if (!isOpen || seq !== requestSeq) return;
                if (dropdown && (dropdown.hidden || !dropdown.classList.contains('is-visible'))) {
                    renderStatus('Поиск...');
                }
            }, LOADING_DELAY_MS);

            try {
                const data = await fetchMoviesSearch(trimmed, controller.signal);
                if (loadingTimer !== null) {
                    clearTimeout(loadingTimer);
                    loadingTimer = null;
                }
                if (seq !== requestSeq || !isOpen) return;
                renderResults(data, trimmed);
            } catch (err) {
                if (loadingTimer !== null) {
                    clearTimeout(loadingTimer);
                    loadingTimer = null;
                }
                if (err && err.name === 'AbortError') return;
                if (seq !== requestSeq || !isOpen) return;
                renderStatus('Не удалось выполнить поиск');
            } finally {
                if (abortController === controller) {
                    abortController = null;
                }
            }
        }

        function scheduleSearch() {
            if (!input) return;
            const trimmed = input.value.trim();
            if (debounceTimer !== null) {
                clearTimeout(debounceTimer);
                debounceTimer = null;
            }
            if (!trimmed) {
                cancelPendingSearch();
                hideDropdown();
                return;
            }
            debounceTimer = setTimeout(() => {
                debounceTimer = null;
                executeSearch(input.value);
            }, DEBOUNCE_MS);
        }

        function openSearch(triggerEl) {
            if (isOpen) {
                if (input) input.focus({ preventScroll: true });
                return;
            }
            isOpen = true;

            const anchor = syncGeometryFromTrigger(triggerEl);
            lastTrigger = anchor || triggerEl || null;
            clearAnchorMarkers();
            if (anchor) {
                anchor.classList.add('is-search-anchor');
            }

            // Фиксируем начальную сжатую ширину строго на месте лупы до запуска transition
            if (field) {
                void field.offsetWidth;
            }

            header.classList.remove('header--hidden');
            header.classList.add('header--search-open');
            container.classList.add('is-open');
            backdrop.classList.add('is-open');
            backdrop.setAttribute('aria-hidden', 'false');
            container.setAttribute('aria-hidden', 'false');
            document.body.classList.add('is-header-search-open');

            syncHasValue();

            // Синхронный фокус в обработчике клика гарантирует открытие клавиатуры на iOS/Android
            if (input) {
                try {
                    input.focus({ preventScroll: true });
                } catch (_) {
                    input.focus();
                }
                if (input.value.trim()) {
                    executeSearch(input.value);
                }
            }

            document.dispatchEvent(new CustomEvent('bochflix:header-search-open'));
        }

        function closeSearch({ restoreFocus = false } = {}) {
            if (!isOpen) return;
            isOpen = false;

            cancelPendingSearch();

            header.classList.remove('header--search-open');
            container.classList.remove('is-open');
            backdrop.classList.remove('is-open');
            backdrop.setAttribute('aria-hidden', 'true');
            container.setAttribute('aria-hidden', 'true');
            document.body.classList.remove('is-header-search-open');

            hideDropdown();

            if (input && document.activeElement === input) {
                input.blur();
            }

            if (restoreFocus && lastTrigger && typeof lastTrigger.focus === 'function') {
                lastTrigger.focus();
            }

            document.dispatchEvent(new CustomEvent('bochflix:header-search-close'));
        }

        // Открытие по клику на иконку лупы (ПК, планшет, смартфон)
        triggers.forEach((trigger) => {
            trigger.setAttribute('role', 'button');
            trigger.setAttribute('tabindex', '0');
            if (!trigger.getAttribute('aria-label')) {
                trigger.setAttribute('aria-label', 'Открыть поиск');
            }
            trigger.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                openSearch(trigger);
            });
            trigger.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    openSearch(trigger);
                }
            });
        });

        // При изменении размера окна пересчитываем привязку к лупе и ширине меню
        window.addEventListener('resize', () => {
            if (!isOpen) return;
            syncGeometryFromTrigger(lastTrigger);
        }, { passive: true });

        // Закрытие по стрелке «Назад»
        if (backBtn) {
            backBtn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                closeSearch({ restoreFocus: false });
            });
        }

        // Закрытие по клику на затемнённый фон
        backdrop.addEventListener('click', (e) => {
            e.preventDefault();
            closeSearch({ restoreFocus: false });
        });

        // Закрытие по клику по пустой области оверлея вокруг строки поиска
        container.addEventListener('click', (e) => {
            if (!isOpen) return;
            if (!e.target.closest('.header-search__stage')) {
                closeSearch({ restoreFocus: false });
            }
        });

        // Закрытие по Escape
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && isOpen) {
                e.preventDefault();
                closeSearch({ restoreFocus: false });
            }
        });

        // При открытии бокового поиска закрываем верхний, если он был открыт
        document.addEventListener('bochflix:aside-search-open', () => {
            closeSearch({ restoreFocus: false });
        });

        // Поле ввода, клавиатурная навигация и кнопка очистки
        if (input) {
            input.addEventListener('input', () => {
                syncHasValue();
                scheduleSearch();
            });
            input.addEventListener('keydown', (e) => {
                if (e.key === 'ArrowDown') {
                    e.preventDefault();
                    activeIndex = moveActiveOption(dropdown, activeIndex, 1);
                    return;
                }
                if (e.key === 'ArrowUp') {
                    e.preventDefault();
                    activeIndex = moveActiveOption(dropdown, activeIndex, -1);
                    return;
                }
                if (e.key === 'Enter') {
                    e.preventDefault();
                    const items = dropdown ? Array.from(dropdown.querySelectorAll('.header-search__item')) : [];
                    if (items.length > 0 && dropdown && !dropdown.hidden) {
                        const target = items[activeIndex >= 0 ? activeIndex : 0];
                        if (target) {
                            target.click();
                            return;
                        }
                    }
                    const trimmed = input.value.trim();
                    if (trimmed && debounceTimer !== null) {
                        clearTimeout(debounceTimer);
                        debounceTimer = null;
                        executeSearch(input.value);
                    }
                }
            });
        }

        if (clearBtn && input) {
            clearBtn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                input.value = '';
                syncHasValue();
                cancelPendingSearch();
                hideDropdown();
                input.focus({ preventScroll: true });
            });
        }

        // Публичный API виджета верхнего поиска
        global.BochflixHeaderSearch = {
            open: openSearch,
            close: closeSearch,
            search: executeSearch,
            isOpen: () => isOpen,
            getInput: () => input,
            getDropdown: () => dropdown,
        };
    }

    function initAsideSearch() {
        const aside = document.querySelector('.aside');
        const searchWrap = aside ? aside.querySelector('.aside__search') : null;
        const asideInput = searchWrap ? searchWrap.querySelector('.aside__search-input') : null;
        if (!aside || !searchWrap || !asideInput) return;

        asideInput.setAttribute('autocomplete', 'off');
        asideInput.setAttribute('spellcheck', 'false');
        asideInput.setAttribute('enterkeyhint', 'search');

        let clearBtn = searchWrap.querySelector('.aside-search__clear');
        if (!clearBtn) {
            clearBtn = document.createElement('button');
            clearBtn.type = 'button';
            clearBtn.className = 'aside-search__clear';
            clearBtn.setAttribute('aria-label', 'Очистить запрос');
            clearBtn.appendChild(createCloseIconSvg('aside-search__clear-icon'));
            searchWrap.appendChild(clearBtn);
        } else if (!clearBtn.querySelector('svg')) {
            clearElementChildren(clearBtn);
            clearBtn.appendChild(createCloseIconSvg('aside-search__clear-icon'));
        }

        let backdrop = document.querySelector('.aside-search-backdrop');
        if (!backdrop) {
            backdrop = document.createElement('div');
            backdrop.className = 'aside-search-backdrop';
            backdrop.setAttribute('aria-hidden', 'true');
            document.body.appendChild(backdrop);
        }

        let panel = document.querySelector('.aside-search__panel');
        if (!panel) {
            panel = document.createElement('div');
            panel.className = 'aside-search__panel';
            panel.setAttribute('role', 'listbox');
            panel.setAttribute('aria-label', 'Результаты поиска');
            panel.hidden = true;
            document.body.appendChild(panel);
        }

        let isOpen = false;
        let debounceTimer = null;
        let loadingTimer = null;
        let abortController = null;
        let requestSeq = 0;
        let activeIndex = -1;

        function syncHasValue() {
            searchWrap.classList.toggle('has-value', asideInput.value.length > 0);
        }

        function isAsideVisible() {
            const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
            if (vw <= 767) return false;
            const wrapper = document.querySelector('.wrapper');
            if (wrapper && wrapper.classList.contains('wrapper--aside-collapsed')) return false;
            return aside.getBoundingClientRect().width > 50;
        }

        function syncAsideGeometry() {
            const asideRect = aside.getBoundingClientRect();
            const wrapRect = searchWrap.getBoundingClientRect();
            const asideRight = Math.max(0, Math.round(asideRect.right));
            const vh = window.innerHeight || document.documentElement.clientHeight || 800;
            const panelTop = Math.max(12, Math.min(Math.round(wrapRect.top), vh - 220));

            backdrop.style.setProperty('--aside-search-left', `${asideRight}px`);
            panel.style.setProperty('--aside-search-left', `${asideRight}px`);
            panel.style.setProperty('--aside-search-top', `${panelTop}px`);
        }

        function cancelPendingSearch() {
            if (debounceTimer !== null) {
                clearTimeout(debounceTimer);
                debounceTimer = null;
            }
            if (loadingTimer !== null) {
                clearTimeout(loadingTimer);
                loadingTimer = null;
            }
            if (abortController) {
                abortController.abort();
                abortController = null;
            }
        }

        function hidePanel() {
            activeIndex = -1;
            panel.classList.remove('is-visible');
            panel.hidden = true;
            clearElementChildren(panel);
        }

        function showPanel() {
            panel.hidden = false;
            void panel.offsetHeight;
            panel.classList.add('is-visible');
        }

        function renderStatus(message) {
            activeIndex = -1;
            renderAsideStatusInto(panel, message, { onShow: showPanel });
        }

        function renderResults(data, rawQuery) {
            activeIndex = -1;
            renderAsideCardsInto(panel, data, rawQuery, {
                onShow: showPanel,
                onItemClick: () => {
                    document.documentElement.classList.remove('is-aside-search-open');
                    document.body.classList.remove('is-aside-search-open');
                },
            });
        }

        async function executeAsideSearch(rawQuery) {
            const trimmed = String(rawQuery || '').trim();
            if (!trimmed) {
                cancelPendingSearch();
                hidePanel();
                return;
            }

            const cacheKey = `${ASIDE_SEARCH_LIMIT}:${trimmed.toLowerCase()}`;
            const cached = resultCache.get(cacheKey);
            if (cached && (Date.now() - cached.ts) < CACHE_TTL_MS) {
                cancelPendingSearch();
                if (isOpen) {
                    renderResults(cached.data, trimmed);
                }
                return;
            }

            cancelPendingSearch();
            const controller = new AbortController();
            abortController = controller;
            requestSeq += 1;
            const seq = requestSeq;

            loadingTimer = setTimeout(() => {
                loadingTimer = null;
                if (!isOpen || seq !== requestSeq) return;
                if (panel.hidden || !panel.classList.contains('is-visible')) {
                    renderStatus('Поиск...');
                }
            }, LOADING_DELAY_MS);

            try {
                const data = await fetchMoviesSearch(trimmed, controller.signal, ASIDE_SEARCH_LIMIT);
                if (loadingTimer !== null) {
                    clearTimeout(loadingTimer);
                    loadingTimer = null;
                }
                if (seq !== requestSeq || !isOpen) return;
                renderResults(data, trimmed);
            } catch (err) {
                if (loadingTimer !== null) {
                    clearTimeout(loadingTimer);
                    loadingTimer = null;
                }
                if (err && err.name === 'AbortError') return;
                if (seq !== requestSeq || !isOpen) return;
                renderStatus('Не удалось выполнить поиск');
            } finally {
                if (abortController === controller) {
                    abortController = null;
                }
            }
        }

        function openAsideSearch() {
            if (!isAsideVisible()) return;
            syncAsideGeometry();

            if (!isOpen) {
                isOpen = true;
                searchWrap.classList.add('is-search-active');
                backdrop.classList.add('is-open');
                backdrop.setAttribute('aria-hidden', 'false');
                document.documentElement.classList.add('is-aside-search-open');
                document.body.classList.add('is-aside-search-open');
                document.dispatchEvent(new CustomEvent('bochflix:aside-search-open'));
            }

            syncHasValue();
            if (asideInput.value.trim()) {
                executeAsideSearch(asideInput.value);
            }
        }

        function closeAsideSearch({ blurInput = true } = {}) {
            if (!isOpen) return;
            isOpen = false;

            cancelPendingSearch();
            hidePanel();

            searchWrap.classList.remove('is-search-active');
            backdrop.classList.remove('is-open');
            backdrop.setAttribute('aria-hidden', 'true');
            document.documentElement.classList.remove('is-aside-search-open');
            document.body.classList.remove('is-aside-search-open');

            if (blurInput && document.activeElement === asideInput) {
                asideInput.blur();
            }

            document.dispatchEvent(new CustomEvent('bochflix:aside-search-close'));
        }

        function scheduleAsideSearch() {
            const trimmed = asideInput.value.trim();
            if (debounceTimer !== null) {
                clearTimeout(debounceTimer);
                debounceTimer = null;
            }
            if (!trimmed) {
                cancelPendingSearch();
                hidePanel();
                return;
            }
            debounceTimer = setTimeout(() => {
                debounceTimer = null;
                executeAsideSearch(asideInput.value);
            }, DEBOUNCE_MS);
        }

        // Блокируем прокрутку основной страницы колесом мыши и касаниями (кроме списка результатов)
        const blockOutsideScroll = (e) => {
            if (!isOpen) return;
            if (e.target && typeof e.target.closest === 'function' && e.target.closest('.aside-search__panel')) {
                return;
            }
            e.preventDefault();
            e.stopPropagation();
        };
        window.addEventListener('wheel', blockOutsideScroll, { passive: false, capture: true });
        window.addEventListener('touchmove', blockOutsideScroll, { passive: false, capture: true });

        // События поля ввода в боковом меню
        asideInput.addEventListener('focus', () => {
            openAsideSearch();
        });
        asideInput.addEventListener('click', () => {
            openAsideSearch();
        });
        asideInput.addEventListener('input', () => {
            syncHasValue();
            if (!isOpen) {
                openAsideSearch();
            }
            scheduleAsideSearch();
        });
        asideInput.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                e.preventDefault();
                e.stopPropagation();
                closeAsideSearch({ blurInput: true });
                return;
            }
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                e.stopPropagation();
                activeIndex = moveActiveOption(panel, activeIndex, 1, '.aside-search__card');
                return;
            }
            if (e.key === 'ArrowUp') {
                e.preventDefault();
                e.stopPropagation();
                activeIndex = moveActiveOption(panel, activeIndex, -1, '.aside-search__card');
                return;
            }
            if (e.key === 'Enter') {
                e.preventDefault();
                e.stopPropagation();
                const items = Array.from(panel.querySelectorAll('.aside-search__card'));
                if (items.length > 0 && !panel.hidden) {
                    const target = items[activeIndex >= 0 ? activeIndex : 0];
                    if (target) {
                        target.click();
                        return;
                    }
                }
                const trimmed = asideInput.value.trim();
                if (trimmed) {
                    if (debounceTimer !== null) {
                        clearTimeout(debounceTimer);
                        debounceTimer = null;
                    }
                    if (!isOpen) openAsideSearch();
                    executeAsideSearch(asideInput.value);
                }
                return;
            }
            // Не пропускаем горячие клавиши страницы (например Shorts), пока пользователь печатает
            e.stopPropagation();
        });

        // Документный перехват клавиш при открытом боковом поиске
        document.addEventListener('keydown', (e) => {
            if (!isOpen) return;
            if (e.key === 'Escape') {
                e.preventDefault();
                e.stopPropagation();
                closeAsideSearch({ blurInput: true });
                return;
            }
            if (e.target === asideInput) return;

            if (e.key === 'ArrowDown') {
                e.preventDefault();
                e.stopPropagation();
                activeIndex = moveActiveOption(panel, activeIndex, 1, '.aside-search__card');
                return;
            }
            if (e.key === 'ArrowUp') {
                e.preventDefault();
                e.stopPropagation();
                activeIndex = moveActiveOption(panel, activeIndex, -1, '.aside-search__card');
                return;
            }
            if (e.key === ' ' || e.code === 'Space' || e.key === 'PageUp' || e.key === 'PageDown') {
                e.preventDefault();
                e.stopPropagation();
            }
        }, true);

        // Кнопка очистки бокового поля поиска
        clearBtn.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            asideInput.value = '';
            syncHasValue();
            cancelPendingSearch();
            hidePanel();
            asideInput.focus({ preventScroll: true });
        });

        // Закрытие по клику на затемнённо-размытую правую область
        const handleBackdropClose = (e) => {
            e.preventDefault();
            e.stopPropagation();
            closeAsideSearch({ blurInput: true });
        };
        backdrop.addEventListener('mousedown', handleBackdropClose);
        backdrop.addEventListener('click', handleBackdropClose);

        // Клик по пустому размытому пространству внутри области карточек тоже закрывает поиск
        panel.addEventListener('click', (e) => {
            if (!isOpen) return;
            const target = e.target;
            if (
                target &&
                typeof target.closest === 'function' &&
                (target.closest('.aside-search__card') ||
                    target.closest('.aside-search__hint') ||
                    target.closest('.aside-search__status'))
            ) {
                return;
            }
            e.preventDefault();
            closeAsideSearch({ blurInput: true });
        });

        // Выход из режима поиска при клике вне поля и панели результатов (например по пункту бокового меню)
        document.addEventListener('mousedown', (e) => {
            if (!isOpen) return;
            const target = e.target;
            if (
                target &&
                typeof target.closest === 'function' &&
                (target.closest('.aside__search') ||
                    target.closest('.aside-search__panel') ||
                    target.closest('.aside-search-backdrop'))
            ) {
                return;
            }
            closeAsideSearch({ blurInput: true });
        });

        // Сворачивание боковой панели закрывает поиск
        const asideCollapseBtn = aside.querySelector('.aside__top-arrow');
        if (asideCollapseBtn) {
            asideCollapseBtn.addEventListener('click', () => {
                closeAsideSearch({ blurInput: true });
            });
        }

        // Обновляем геометрию или закрываем на мобильном брейкпоинте
        window.addEventListener('resize', () => {
            if (!isOpen) return;
            if (!isAsideVisible()) {
                closeAsideSearch({ blurInput: true });
            } else {
                syncAsideGeometry();
            }
        }, { passive: true });

        // При открытии верхнего поиска закрываем боковой
        document.addEventListener('bochflix:header-search-open', () => {
            closeAsideSearch({ blurInput: true });
        });

        syncHasValue();

        global.BochflixAsideSearch = {
            open: openAsideSearch,
            close: closeAsideSearch,
            search: executeAsideSearch,
            isOpen: () => isOpen,
            getInput: () => asideInput,
            getPanel: () => panel,
        };
    }

    function initAllSearchWidgets() {
        initHeaderSearch();
        initAsideSearch();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initAllSearchWidgets);
    } else {
        initAllSearchWidgets();
    }
})(window);

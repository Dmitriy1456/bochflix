/**
 * ==============================================================================
 * BOCHFLIX — SMOOTH MOBILE NAVIGATION & PAGE TRANSITIONS
 * ==============================================================================
 * Обеспечивает плавные анимации:
 * - скользящую подсвеченную подложку (.aside--mobile-pill) и пружинистый отклик
 *   нижнего мобильного меню (.aside--mobile);
 * - плавные переходы между страницами как через нативный @view-transition,
 *   так и через универсальный GPU-фоллбэк (.bf-nav-leaving / .bf-nav-entering);
 * - единую геометрию активного состояния на index, catalog, library и information.
 */
(function (global) {
    'use strict';

    const STORAGE_KEY = 'bf_nav_tx_v1';
    const STORAGE_TTL_MS = 2500;
    const LEAVE_DURATION_MS = 155;
    const ENTER_CLEANUP_MS = 380;

    let isInIframe = false;
    try {
        isInIframe = global.self !== global.top;
    } catch (_) {
        isInIframe = true;
    }

    const supportsNativeViewTransitions = typeof global.onpageswap !== 'undefined';

    let navLock = false;
    let navLockTimer = null;
    let initialized = false;

    function isReducedMotion() {
        try {
            return Boolean(global.matchMedia && global.matchMedia('(prefers-reduced-motion: reduce)').matches);
        } catch (_) {
            return false;
        }
    }

    function readTxRecord() {
        try {
            const raw = global.sessionStorage ? global.sessionStorage.getItem(STORAGE_KEY) : null;
            if (!raw) return null;
            global.sessionStorage.removeItem(STORAGE_KEY);
            const parsed = JSON.parse(raw);
            if (!parsed || typeof parsed.ts !== 'number') return null;
            if (Date.now() - parsed.ts > STORAGE_TTL_MS) return null;
            return parsed;
        } catch (_) {
            return null;
        }
    }

    function writeTxRecord(record) {
        try {
            if (!global.sessionStorage) return;
            global.sessionStorage.setItem(STORAGE_KEY, JSON.stringify({
                prevIdx: typeof record.prevIdx === 'number' ? record.prevIdx : -1,
                targetIdx: typeof record.targetIdx === 'number' ? record.targetIdx : -1,
                dir: record.dir || 'fade',
                ts: Date.now(),
            }));
        } catch (_) {
            // sessionStorage недоступен (приватный режим и т.п.)
        }
    }

    function resolveUrl(url) {
        try {
            return new URL(url, global.location.href);
        } catch (_) {
            return null;
        }
    }

    function getPageName(pathname) {
        const clean = String(pathname || '').split('?')[0].split('#')[0];
        const parts = clean.split('/').filter(Boolean);
        if (parts.length === 0) return 'index.html';
        return parts[parts.length - 1].toLowerCase();
    }

    function getTabIndexForLocation(loc) {
        if (!loc) return -1;
        const page = getPageName(loc.pathname);
        if (page === 'index.html' || page === '') return 0;
        if (page === 'catalog.html') return 1;
        if (page === 'shorts.html') return 2;
        if (page === 'library.html' || page === 'favorites.html') {
            return 3;
        }
        return -1;
    }

    function getCurrentTabIndex() {
        const nav = document.querySelector('.aside--mobile');
        if (nav) {
            const items = Array.from(nav.querySelectorAll('.aside-item--mobile'));
            const activeIdx = items.findIndex((el) => el.classList.contains('is-active'));
            if (activeIdx >= 0) return activeIdx;
        }
        return getTabIndexForLocation(global.location);
    }

    function computeDirection(prevIdx, targetIdx) {
        if (prevIdx >= 0 && targetIdx >= 0 && prevIdx !== targetIdx) {
            return targetIdx > prevIdx ? 'forward' : 'backward';
        }
        return 'fade';
    }

    function setDirectionClass(dir) {
        const root = document.documentElement;
        if (!root || !root.classList) return;
        root.classList.remove('bf-vt-dir-forward', 'bf-vt-dir-backward', 'bf-vt-dir-fade');
        if (dir === 'forward') root.classList.add('bf-vt-dir-forward');
        else if (dir === 'backward') root.classList.add('bf-vt-dir-backward');
        else root.classList.add('bf-vt-dir-fade');
    }

    function clearTransitionClasses() {
        const root = document.documentElement;
        if (!root || !root.classList) return;
        root.classList.remove('bf-nav-leaving', 'bf-nav-entering');
    }

    function triggerPop(item) {
        if (!item || isReducedMotion()) return;
        item.classList.remove('is-popping');
        void item.offsetWidth;
        item.classList.add('is-popping');
        global.setTimeout(() => item.classList.remove('is-popping'), 420);
    }

    function syncActiveItemByPage() {
        const nav = document.querySelector('.aside--mobile');
        if (!nav) return -1;
        const items = Array.from(nav.querySelectorAll('.aside-item--mobile'));
        if (items.length === 0) return -1;

        const page = getPageName(global.location ? global.location.pathname : '');
        if (page === 'library.html' || page === 'favorites.html') {
            items.forEach((el, idx) => {
                el.classList.toggle('is-active', idx === 3);
            });
            return 3;
        }

        const pageIdx = getTabIndexForLocation(global.location);
        items.forEach((el, idx) => {
            el.classList.toggle('is-active', idx === pageIdx);
        });
        return pageIdx;
    }

    function syncPill(animate) {
        if (!animate) return;
        const nav = document.querySelector('.aside--mobile');
        if (!nav) return;
        const idx = getCurrentTabIndex();
        const items = nav.querySelectorAll('.aside-item--mobile');
        if (idx >= 0 && items[idx]) {
            triggerPop(items[idx]);
        }
    }

    function go(url, opts) {
        if (!url) return;
        const options = opts || {};
        const parsed = resolveUrl(url);
        if (!parsed) {
            global.location.href = url;
            return;
        }

        // Внешняя ссылка или загрузка — без перехвата
        if (parsed.origin !== global.location.origin) {
            global.location.href = parsed.href;
            return;
        }

        // Если это переход на ту же самую страницу (например «Главная» когда уже на Главной)
        const samePath = getPageName(parsed.pathname) === getPageName(global.location.pathname);
        const sameSearch = parsed.search === global.location.search;
        const sameHash = (parsed.hash || '') === (global.location.hash || '');
        if (samePath && sameSearch && sameHash) {
            const behavior = isReducedMotion() ? 'auto' : 'smooth';
            if (typeof global.scrollTo === 'function') {
                global.scrollTo({ top: 0, behavior });
            }
            if (typeof document !== 'undefined') {
                const headerEl = typeof document.querySelector === 'function' ? document.querySelector('.header') : null;
                if (headerEl && headerEl.classList) {
                    headerEl.classList.remove('header--hidden');
                }
                [document.scrollingElement, document.documentElement, document.body].forEach((el) => {
                    if (!el || !el.scrollTop || el.scrollTop <= 0) return;
                    if (typeof el.scrollTo === 'function') {
                        el.scrollTo({ top: 0, behavior });
                    } else {
                        el.scrollTop = 0;
                    }
                });
            }
            const curIdx = getCurrentTabIndex();
            const nav = document.querySelector('.aside--mobile');
            if (nav && curIdx >= 0) {
                const items = nav.querySelectorAll('.aside-item--mobile');
                if (items[curIdx]) triggerPop(items[curIdx]);
            }
            return;
        }

        if (navLock) return;

        const prevIdx = typeof options.fromIndex === 'number' ? options.fromIndex : getCurrentTabIndex();
        const targetIdx = typeof options.toIndex === 'number' ? options.toIndex : getTabIndexForLocation(parsed);
        const dir = options.dir || computeDirection(prevIdx, targetIdx);

        writeTxRecord({ prevIdx, targetIdx, dir });
        setDirectionClass(dir);

        // Сразу визуально активируем выбранную вкладку с лёгкой пружинкой иконки
        const nav = document.querySelector('.aside--mobile');
        if (nav && targetIdx >= 0) {
            const items = Array.from(nav.querySelectorAll('.aside-item--mobile'));
            if (items[targetIdx]) {
                items.forEach((el, i) => el.classList.toggle('is-active', i === targetIdx));
                triggerPop(items[targetIdx]);
            }
        }

        if (isReducedMotion() || supportsNativeViewTransitions || options.instant) {
            navLock = false;
            global.location.href = parsed.href;
            return;
        }

        // Фоллбэк для браузеров без @view-transition: плавный выход контента, панель остаётся на месте
        navLock = true;
        if (navLockTimer) global.clearTimeout(navLockTimer);
        navLockTimer = global.setTimeout(() => { navLock = false; }, LEAVE_DURATION_MS + 250);
        document.documentElement.classList.remove('bf-nav-entering');
        document.documentElement.classList.add('bf-nav-leaving');
        global.setTimeout(() => {
            navLock = false;
            global.location.href = parsed.href;
        }, LEAVE_DURATION_MS);
    }

    function bindMobileInteractions() {
        const nav = document.querySelector('.aside--mobile');
        if (!nav) return;

        // Тактильный spring-отклик при касании/нажатии любой кнопки нижней панели
        nav.addEventListener('pointerdown', (e) => {
            const item = e.target.closest('.aside-item--mobile');
            if (!item) return;
            item.classList.add('is-tapping');
        }, { passive: true });

        const releaseTap = () => {
            nav.querySelectorAll('.aside-item--mobile.is-tapping').forEach((el) => {
                el.classList.remove('is-tapping');
            });
        };
        nav.addEventListener('pointerup', releaseTap, { passive: true });
        nav.addEventListener('pointercancel', releaseTap, { passive: true });
        nav.addEventListener('pointerleave', releaseTap, { passive: true });

        // Пружинка иконки для модальных/локальных кнопок (Профиль, активный Shorts, Избранное для гостя)
        nav.addEventListener('click', (e) => {
            const item = e.target.closest('.aside-item--mobile');
            if (!item) return;
            const isGuestFavorites = item.classList.contains('aside__favorires--mobile')
                && global.BochflixAuth
                && typeof global.BochflixAuth.isAuthenticated === 'function'
                && !global.BochflixAuth.isAuthenticated();
            const isSameShortsPage = item.classList.contains('aside__shorts--mobile')
                && getPageName(global.location ? global.location.pathname : '') === 'shorts.html';
            if (
                item.classList.contains('aside__profile--mobile')
                || isSameShortsPage
                || isGuestFavorites
            ) {
                triggerPop(item);
            }
        });
    }

    function bindAnchorInterception() {
        document.addEventListener('click', (e) => {
            if (e.defaultPrevented) return;
            if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
            const anchor = e.target.closest('a[href]');
            if (!anchor) return;
            if (anchor.hasAttribute('download') || anchor.getAttribute('data-no-transition') !== null) return;
            const targetAttr = (anchor.getAttribute('target') || '').trim().toLowerCase();
            if (targetAttr && targetAttr !== '_self') return;

            const rawHref = (anchor.getAttribute('href') || '').trim();
            if (!rawHref || rawHref.startsWith('#') || rawHref.startsWith('javascript:') || rawHref.startsWith('mailto:') || rawHref.startsWith('tel:')) {
                return;
            }

            const resolved = resolveUrl(rawHref);
            if (!resolved || resolved.origin !== global.location.origin) return;

            e.preventDefault();
            go(resolved.href);
        });
    }

    function applyIncomingTransition() {
        const tx = readTxRecord();
        const activeIdx = syncActiveItemByPage();
        const nav = document.querySelector('.aside--mobile');

        if (tx) {
            setDirectionClass(tx.dir || computeDirection(tx.prevIdx, activeIdx));
            if (nav && activeIdx >= 0 && tx.prevIdx !== activeIdx) {
                const items = nav.querySelectorAll('.aside-item--mobile');
                if (items[activeIdx]) triggerPop(items[activeIdx]);
            }
        } else {
            setDirectionClass('fade');
        }

        // Если нет нативного ViewTransition — включаем плавный CSS-вход контента
        if (!supportsNativeViewTransitions && !isReducedMotion()) {
            const root = document.documentElement;
            root.classList.add('bf-nav-entering');
            global.setTimeout(() => {
                root.classList.remove('bf-nav-entering');
            }, ENTER_CLEANUP_MS);
        }
    }

    function init() {
        if (isInIframe || initialized) return;
        initialized = true;

        applyIncomingTransition();
        bindMobileInteractions();
        bindAnchorInterception();

        // Нативный Cross-Document View Transitions: синхронизируем направление при перехвате
        if (typeof global.addEventListener === 'function') {
            global.addEventListener('pageswap', (e) => {
                if (!e || !e.viewTransition) return;
                try {
                    const dest = e.activation && e.activation.entry && e.activation.entry.url
                        ? resolveUrl(e.activation.entry.url)
                        : null;
                    const prevIdx = getCurrentTabIndex();
                    const nextIdx = dest ? getTabIndexForLocation(dest) : -1;
                    const dir = computeDirection(prevIdx, nextIdx);
                    setDirectionClass(dir);
                    writeTxRecord({ prevIdx, targetIdx: nextIdx, dir });
                } catch (_) {
                    // ignore
                }
            });

            global.addEventListener('pageshow', () => {
                navLock = false;
                clearTransitionClasses();
                syncActiveItemByPage();
            });
        }
    }

    global.BochflixNav = {
        go,
        syncPill,
        getCurrentTabIndex,
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init, { once: true });
    } else {
        init();
    }
})(window);

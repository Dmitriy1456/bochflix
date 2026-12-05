/**
 * ==============================================================================
 * BOCHFLIX — USER DATA CLIENT (user-data.js)
 * ==============================================================================
 * - Серверная синхронизация Избранного и «Смотреть позже» через /api/user/*.
 * - Загрузка /favorites/ids и /watch-later/ids после initAuth() только для авторизованных.
 * - Оптимистичное переключение с защитой от двойного клика и откатом при ошибке.
 * - Для гостя клик по «Избранное» / «Смотреть позже» открывает форму входа.
 * - Одноразовый перенос legacy localStorage (bochflix_favorites, bochflix_watch_progress)
 *   при первом входе через POST /api/user/import (не больше 1 попытки на сессию страницы).
 */
(function (global) {
    'use strict';

    const LEGACY_FAVORITES_KEY = 'bochflix_favorites';
    const LEGACY_PROGRESS_KEY = 'bochflix_watch_progress';
    const PNR_RE = /^[0-9BCDFGHJKLMNPQRSTVWXYZ]{6}$/;

    const favoriteIds = new Set();
    const watchLaterIds = new Set();
    const inFlightOps = new Set();

    let idsLoaded = false;
    let loadPromise = null;
    let importAttemptedThisSession = false;
    let toastTimer = null;

    function isAuthenticated() {
        return Boolean(
            global.BochflixAuth
            && typeof global.BochflixAuth.isAuthenticated === 'function'
            && global.BochflixAuth.isAuthenticated()
        );
    }

    function showNotice(message) {
        if (!message || typeof document === 'undefined' || !document.body) return;
        const playerToast = document.getElementById('player-toast');
        if (playerToast) {
            playerToast.textContent = message;
            playerToast.classList.add('is-visible');
            clearTimeout(toastTimer);
            toastTimer = setTimeout(() => playerToast.classList.remove('is-visible'), 2500);
            return;
        }
        let toast = document.getElementById('bf-user-toast');
        if (!toast) {
            toast = document.createElement('div');
            toast.id = 'bf-user-toast';
            toast.setAttribute('role', 'status');
            toast.setAttribute('aria-live', 'polite');
            toast.style.cssText = [
                'position:fixed',
                'bottom:24px',
                'left:50%',
                'transform:translateX(-50%) translateY(16px)',
                'background:rgba(20,20,24,0.92)',
                'backdrop-filter:blur(12px)',
                '-webkit-backdrop-filter:blur(12px)',
                'color:#fff',
                'border:1px solid rgba(255,255,255,0.18)',
                'border-radius:12px',
                'padding:10px 18px',
                'font-size:0.92rem',
                'font-weight:600',
                'z-index:10050',
                'opacity:0',
                'pointer-events:none',
                'transition:opacity 0.2s ease, transform 0.2s ease',
            ].join(';');
            document.body.appendChild(toast);
        }
        toast.textContent = message;
        toast.style.opacity = '1';
        toast.style.transform = 'translateX(-50%) translateY(0)';
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => {
            toast.style.opacity = '0';
            toast.style.transform = 'translateX(-50%) translateY(16px)';
        }, 2600);
    }

    function parseLegacyLocalData() {
        if (!global.localStorage) return null;
        let rawFav = null;
        let rawProg = null;
        try {
            rawFav = global.localStorage.getItem(LEGACY_FAVORITES_KEY);
            rawProg = global.localStorage.getItem(LEGACY_PROGRESS_KEY);
        } catch (_) {
            return null;
        }
        if (rawFav === null && rawProg === null) {
            return null;
        }

        const favorites = [];
        const historyByKey = new Map();

        if (rawFav) {
            try {
                const parsedFav = JSON.parse(rawFav);
                if (Array.isArray(parsedFav)) {
                    for (let i = 0; i < parsedFav.length && favorites.length < 500; i += 1) {
                        const item = parsedFav[i];
                        if (typeof item === 'number' && Number.isInteger(item) && item >= 1) {
                            favorites.push(item);
                        } else if (typeof item === 'string') {
                            const s = item.trim();
                            if (/^\d+$/.test(s)) {
                                const num = parseInt(s, 10);
                                if (num >= 1) favorites.push(num);
                            } else if (PNR_RE.test(s.toUpperCase())) {
                                favorites.push({ pnr: s.toUpperCase() });
                            }
                        }
                    }
                }
            } catch (_) {}
        }

        if (rawProg) {
            try {
                const parsedProg = JSON.parse(rawProg);
                if (parsedProg && typeof parsedProg === 'object' && !Array.isArray(parsedProg)) {
                    const keys = Object.keys(parsedProg);
                    for (let i = 0; i < keys.length; i += 1) {
                        const key = keys[i];
                        if (!key || key.endsWith('_trailer')) continue;
                        const entry = parsedProg[key];
                        if (!entry || typeof entry !== 'object') continue;
                        const pos = Math.floor(Number(entry.time));
                        if (!Number.isFinite(pos) || pos < 0) continue;

                        const updatedAt = Number(entry.updatedAt) || 0;
                        let refKey = null;
                        let itemObj = null;

                        if (/^\d+$/.test(key)) {
                            const mid = parseInt(key, 10);
                            if (mid >= 1) {
                                refKey = `id:${mid}`;
                                itemObj = { movie_id: mid, position: pos, updatedAt };
                            }
                        } else {
                            const basePnr = key.split('_')[0].trim().toUpperCase();
                            if (PNR_RE.test(basePnr)) {
                                refKey = `pnr:${basePnr}`;
                                itemObj = { pnr: basePnr, position: pos, updatedAt };
                            }
                        }

                        if (refKey && itemObj) {
                            const prev = historyByKey.get(refKey);
                            if (!prev || itemObj.updatedAt >= prev.updatedAt) {
                                historyByKey.set(refKey, itemObj);
                            }
                        }
                    }
                }
            } catch (_) {}
        }

        const history = Array.from(historyByKey.values())
            .sort((a, b) => b.updatedAt - a.updatedAt)
            .slice(0, 200)
            .map((item) => (
                item.movie_id !== undefined
                    ? { movie_id: item.movie_id, position: item.position }
                    : { pnr: item.pnr, position: item.position }
            ));

        if (favorites.length === 0 && history.length === 0) {
            return null;
        }

        return { favorites, watch_later: [], history };
    }

    function clearLegacyLocalData() {
        try {
            if (global.localStorage) {
                global.localStorage.removeItem(LEGACY_FAVORITES_KEY);
                global.localStorage.removeItem(LEGACY_PROGRESS_KEY);
            }
        } catch (_) {}
    }

    async function maybeImportLegacyData() {
        if (importAttemptedThisSession || !isAuthenticated()) return;
        const payload = parseLegacyLocalData();
        if (!payload) {
            // Локальных данных для переноса нет — никаких запросов к /api/user/import не делаем
            return;
        }

        importAttemptedThisSession = true;
        try {
            const res = await global.BochflixAuth.apiFetch('/api/user/import', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    Accept: 'application/json',
                },
                body: JSON.stringify(payload),
            });
            if (res && res.ok) {
                clearLegacyLocalData();
            }
        } catch (_) {
            // При ошибке ключи в localStorage не удаляются; повтор не выполняется в этой сессии страницы
        }
    }

    async function fetchIds(endpoint) {
        const res = await global.BochflixAuth.apiFetch(endpoint, {
            method: 'GET',
            headers: { Accept: 'application/json' },
        });
        if (!res || !res.ok) return [];
        const data = await res.json().catch(() => null);
        return data && Array.isArray(data.ids) ? data.ids : [];
    }

    async function loadUserLists() {
        if (!isAuthenticated()) {
            favoriteIds.clear();
            watchLaterIds.clear();
            idsLoaded = false;
            syncAllButtons();
            return;
        }
        if (loadPromise) return loadPromise;

        loadPromise = (async () => {
            try {
                await maybeImportLegacyData();
                if (!isAuthenticated()) return;
                const [favList, wlList] = await Promise.all([
                    fetchIds('/api/user/favorites/ids'),
                    fetchIds('/api/user/watch-later/ids'),
                ]);
                favoriteIds.clear();
                favList.forEach((id) => {
                    const n = Number(id);
                    if (Number.isInteger(n) && n >= 1) favoriteIds.add(n);
                });
                watchLaterIds.clear();
                wlList.forEach((id) => {
                    const n = Number(id);
                    if (Number.isInteger(n) && n >= 1) watchLaterIds.add(n);
                });
                idsLoaded = true;
            } catch (_) {
                // Ошибка сети — оставляем текущее состояние в памяти
            } finally {
                loadPromise = null;
                syncAllButtons();
            }
        })();

        return loadPromise;
    }

    function applyButtonState(btn, kind, isActive) {
        if (!btn) return;
        if (kind === 'favorites') {
            btn.classList.toggle('is-favorite', isActive);
            btn.setAttribute('aria-pressed', String(isActive));
            const icon = btn.querySelector('img');
            if (icon) {
                icon.src = isActive ? '../IMAGES/icons/favorites.svg' : '../IMAGES/icons/favorites_line.svg';
                if (btn.classList.contains('main__top-btn--favorites') || btn.classList.contains('main__top--mobile-favorites')) {
                    icon.style.opacity = isActive ? '1' : '0.6';
                }
            }
            if (btn.classList.contains('main__top-btn--favorites') || btn.classList.contains('main__top--mobile-favorites')) {
                btn.style.borderColor = isActive ? '#ffffff' : '';
                btn.style.color = isActive ? '#ffffff' : '';
            } else {
                btn.title = isActive ? 'Удалить из избранного' : 'Добавить в избранное';
            }
        } else {
            btn.classList.toggle('is-watch-later', isActive);
            btn.setAttribute('aria-pressed', String(isActive));
            const icon = btn.querySelector('img');
            if (icon) {
                icon.src = isActive ? '../IMAGES/icons/watch-later.svg' : '../IMAGES/icons/watch-later_line.svg';
                if (btn.classList.contains('main__top-btn--watch-later') || btn.classList.contains('main__top--mobile-watch-later')) {
                    icon.style.opacity = isActive ? '1' : '0.6';
                }
            }
            if (btn.classList.contains('main__top-btn--watch-later') || btn.classList.contains('main__top--mobile-watch-later')) {
                btn.style.borderColor = isActive ? '#ffffff' : '';
                btn.style.color = isActive ? '#ffffff' : '';
            } else {
                btn.title = isActive ? 'Убрать из «Смотреть позже»' : 'Смотреть позже';
            }
        }
    }

    function syncMovieButtons(movieId) {
        if (typeof document === 'undefined') return;
        const idNum = Number(movieId);
        if (!Number.isInteger(idNum) || idNum < 1) return;

        const isFav = favoriteIds.has(idNum);
        const isWl = watchLaterIds.has(idNum);

        document.querySelectorAll(`.bochflix-card-item[data-id="${idNum}"] .main__card-btn--fav`).forEach((btn) => {
            applyButtonState(btn, 'favorites', isFav);
        });
        document.querySelectorAll(`.bochflix-card-item[data-id="${idNum}"] .main__card-btn--watch-later`).forEach((btn) => {
            applyButtonState(btn, 'watch_later', isWl);
        });

        document.querySelectorAll(`[data-movie-id="${idNum}"]`).forEach((el) => {
            if (el.matches('#btn-favorite, .main__top-btn--favorites, .main__top--mobile-favorites')) {
                applyButtonState(el, 'favorites', isFav);
            } else if (el.matches('#btn-watch-later, .main__top-btn--watch-later, .main__top--mobile-watch-later')) {
                applyButtonState(el, 'watch_later', isWl);
            }
        });
    }

    function syncAllButtons(options) {
        if (typeof document === 'undefined') return;
        const emitEvent = !(options && options.emitEvent === false);
        document.querySelectorAll('.bochflix-card-item[data-id]').forEach((card) => {
            const idNum = Number(card.getAttribute('data-id'));
            if (!Number.isInteger(idNum) || idNum < 1) return;
            const favBtn = card.querySelector('.main__card-btn--fav');
            const wlBtn = card.querySelector('.main__card-btn--watch-later');
            if (favBtn) applyButtonState(favBtn, 'favorites', favoriteIds.has(idNum));
            if (wlBtn) applyButtonState(wlBtn, 'watch_later', watchLaterIds.has(idNum));
        });

        document.querySelectorAll('[data-movie-id]').forEach((el) => {
            const idNum = Number(el.getAttribute('data-movie-id'));
            if (!Number.isInteger(idNum) || idNum < 1) return;
            if (el.matches('#btn-favorite, .main__top-btn--favorites, .main__top--mobile-favorites')) {
                applyButtonState(el, 'favorites', favoriteIds.has(idNum));
            } else if (el.matches('#btn-watch-later, .main__top-btn--watch-later, .main__top--mobile-watch-later')) {
                applyButtonState(el, 'watch_later', watchLaterIds.has(idNum));
            }
        });

        if (emitEvent) {
            try {
                document.dispatchEvent(new CustomEvent('bochflix:user-lists-updated', {
                    detail: {
                        loaded: idsLoaded,
                        favorites: Array.from(favoriteIds),
                        watchLater: Array.from(watchLaterIds),
                    },
                }));
            } catch (_) {}
        }
    }

    async function setListItem(listKind, movieId, desiredActive, buttonEl) {
        const idNum = Number(movieId);
        if (!Number.isInteger(idNum) || idNum < 1) {
            return { changed: false, active: false };
        }

        const opKey = `${listKind}:${idNum}`;
        if (inFlightOps.has(opKey)) {
            return { changed: false, active: (listKind === 'favorites' ? favoriteIds : watchLaterIds).has(idNum) };
        }

        const targetSet = listKind === 'favorites' ? favoriteIds : watchLaterIds;
        const prevActive = targetSet.has(idNum);
        const nextActive = typeof desiredActive === 'boolean' ? desiredActive : !prevActive;
        if (prevActive === nextActive) {
            syncMovieButtons(idNum);
            return { changed: false, active: prevActive };
        }

        inFlightOps.add(opKey);
        if (buttonEl) {
            buttonEl.disabled = true;
            buttonEl.setAttribute('aria-busy', 'true');
        }

        // Оптимистичное обновление
        if (nextActive) targetSet.add(idNum);
        else targetSet.delete(idNum);
        syncMovieButtons(idNum);

        const basePath = listKind === 'favorites' ? '/api/user/favorites' : '/api/user/watch-later';
        try {
            const res = await global.BochflixAuth.apiFetch(`${basePath}/${encodeURIComponent(idNum)}`, {
                method: nextActive ? 'PUT' : 'DELETE',
                headers: { Accept: 'application/json' },
            });
            if (!res || !res.ok) {
                // Откат при ошибке
                if (prevActive) targetSet.add(idNum);
                else targetSet.delete(idNum);
                syncMovieButtons(idNum);

                const errData = res ? await res.json().catch(() => null) : null;
                const code = errData && errData.detail && errData.detail.code;
                if (code === 'limit_reached') {
                    showNotice('Достигнут лимит списка (максимум 500 фильмов).');
                } else if (!res || res.status >= 500) {
                    showNotice('Не удалось сохранить изменение. Попробуйте позже.');
                }
                return { changed: false, active: prevActive };
            }

            syncAllButtons();
            return { changed: true, active: nextActive };
        } catch (_) {
            if (prevActive) targetSet.add(idNum);
            else targetSet.delete(idNum);
            syncMovieButtons(idNum);
            showNotice('Нет связи с сервером. Изменение отменено.');
            return { changed: false, active: prevActive };
        } finally {
            inFlightOps.delete(opKey);
            if (buttonEl) {
                buttonEl.disabled = false;
                buttonEl.removeAttribute('aria-busy');
            }
        }
    }

    async function toggleListItem(listKind, movieId, buttonEl) {
        const idNum = Number(movieId);
        if (!Number.isInteger(idNum) || idNum < 1) {
            return { changed: false, active: false };
        }

        if (!isAuthenticated()) {
            if (global.BochflixAuth && typeof global.BochflixAuth.showAuthPrompt === 'function') {
                global.BochflixAuth.showAuthPrompt({
                    mode: 'login',
                    onSuccess: async () => {
                        await loadUserLists();
                        const targetSet = listKind === 'favorites' ? favoriteIds : watchLaterIds;
                        if (!targetSet.has(idNum)) {
                            await setListItem(listKind, idNum, true, buttonEl);
                        }
                    },
                });
            }
            return { changed: false, active: false };
        }

        return setListItem(listKind, idNum, null, buttonEl);
    }

    function navigatePage(url) {
        if (global.BochflixNav && typeof global.BochflixNav.go === 'function') {
            global.BochflixNav.go(url);
        } else {
            global.location.href = url;
        }
    }

    function openFavoritesSection(triggerEl) {
        const goFavorites = () => {
            if (global.BochflixLibraryPage && typeof global.BochflixLibraryPage.selectTab === 'function') {
                global.BochflixLibraryPage.selectTab('favorites');
            } else {
                navigatePage('library.html#favorites');
            }
        };

        if (global.BochflixAuth && typeof global.BochflixAuth.requireAuth === 'function') {
            const authState = typeof global.BochflixAuth.getState === 'function'
                ? global.BochflixAuth.getState()
                : null;
            if (authState && authState.authenticated) {
                goFavorites();
            } else {
                global.BochflixAuth.requireAuth(goFavorites, {
                    mode: 'register',
                    triggerEl: triggerEl || undefined,
                });
            }
            return;
        }

        goFavorites();
    }

    function setupLibraryNavigation() {
        if (typeof document === 'undefined') return;
        document.querySelectorAll('.aside-item, .header__center-item, .header__left-item').forEach((el) => {
            if (el.hasAttribute('hidden')) el.removeAttribute('hidden');
            const textEl = el.querySelector('.aside__item-text') || el;
            const label = textEl ? textEl.textContent.trim().toLowerCase() : '';
            if (label === 'избранное') {
                el.style.cursor = 'pointer';
                el.addEventListener('click', (e) => {
                    e.preventDefault();
                    if (el.hasAttribute('data-lib-tab') && global.BochflixLibraryPage) return;
                    openFavoritesSection(el);
                });
            } else if (label === 'смотреть позже') {
                el.style.cursor = 'pointer';
                el.addEventListener('click', (e) => {
                    e.preventDefault();
                    if (global.BochflixLibraryPage && typeof global.BochflixLibraryPage.selectTab === 'function') {
                        global.BochflixLibraryPage.selectTab('watch-later');
                    } else {
                        navigatePage('library.html#watch-later');
                    }
                });
            } else if (label === 'продолжить просмотр') {
                el.style.cursor = 'pointer';
                el.addEventListener('click', (e) => {
                    e.preventDefault();
                    if (global.BochflixLibraryPage && typeof global.BochflixLibraryPage.selectTab === 'function') {
                        global.BochflixLibraryPage.selectTab('continue');
                    } else {
                        navigatePage('library.html#continue');
                    }
                });
            }
        });

        document.querySelectorAll('.aside__favorires--mobile, [data-nav="favorites"]').forEach((el) => {
            if (el.hasAttribute('hidden')) el.removeAttribute('hidden');
            el.style.cursor = 'pointer';
            el.addEventListener('click', (e) => {
                e.preventDefault();
                if (el.hasAttribute('data-lib-tab') && global.BochflixLibraryPage) return;
                openFavoritesSection(el);
            });
        });
    }

    let syncScheduled = false;
    function scheduleSyncAll() {
        if (syncScheduled) return;
        syncScheduled = true;
        const run = () => {
            syncScheduled = false;
            syncAllButtons({ emitEvent: false });
        };
        if (typeof global.requestAnimationFrame === 'function') {
            global.requestAnimationFrame(run);
        } else {
            setTimeout(run, 16);
        }
    }

    async function init() {
        setupLibraryNavigation();
        if (global.BochflixAuth && typeof global.BochflixAuth.init === 'function') {
            await global.BochflixAuth.init();
        }
        await loadUserLists();
    }

    if (typeof document !== 'undefined') {
        document.addEventListener('bochflix:auth-change', (event) => {
            const detail = event && event.detail ? event.detail : null;
            if (detail && detail.authenticated) {
                loadUserLists();
            } else {
                favoriteIds.clear();
                watchLaterIds.clear();
                idsLoaded = false;
                syncAllButtons();
            }
        });

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', () => {
                init();
                if (document.body && typeof MutationObserver === 'function') {
                    const obs = new MutationObserver(() => scheduleSyncAll());
                    obs.observe(document.body, { childList: true, subtree: true });
                }
            });
        } else {
            init();
            if (document.body && typeof MutationObserver === 'function') {
                const obs = new MutationObserver(() => scheduleSyncAll());
                obs.observe(document.body, { childList: true, subtree: true });
            }
        }
    }

    global.BochflixUserData = {
        init,
        reload: loadUserLists,
        isFavorite: (movieId) => favoriteIds.has(Number(movieId)),
        isWatchLater: (movieId) => watchLaterIds.has(Number(movieId)),
        toggleFavorite: (movieId, btn) => toggleListItem('favorites', movieId, btn),
        toggleWatchLater: (movieId, btn) => toggleListItem('watch_later', movieId, btn),
        syncAllButtons,
        syncMovieButtons,
        showNotice,
        _internal: {
            parseLegacyLocalData,
            maybeImportLegacyData,
            inFlightOps,
        },
    };
})(window);

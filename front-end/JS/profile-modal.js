/**
 * ==============================================================================
 * BOCHFLIX — PROFILE MODAL & AVATAR MANAGER (profile-modal.js)
 * ==============================================================================
 * - Компактное модальное окно профиля с размытием заднего фона в стиле Kino ID.
 * - Заменяет иконку профиля в шапке и навигации на буквы логина с настраиваемым
 *   фоном (случайный фон при первом входе + выбор пресета или своего цвета).
 * - Скрывает кнопку «Войти» после авторизации и возвращает её после выхода.
 * - Поддерживает функции «Выйти» и «Выйти на всех устройствах».
 */
(function (global) {
    'use strict';

    const BG_STORAGE_KEY = 'bochflix_profile_bg_v1';

    const AVATAR_PRESETS = [
        { id: 'obsidian', label: 'Графит', bg: 'linear-gradient(135deg, #2d2d35 0%, #141418 100%)', light: false },
        { id: 'crimson', label: 'Рубин', bg: 'linear-gradient(135deg, #e11d48 0%, #881337 100%)', light: false },
        { id: 'sunset', label: 'Закат', bg: 'linear-gradient(135deg, #f97316 0%, #db2777 100%)', light: false },
        { id: 'amber', label: 'Янтарь', bg: 'linear-gradient(135deg, #f59e0b 0%, #b45309 100%)', light: false },
        { id: 'emerald', label: 'Изумруд', bg: 'linear-gradient(135deg, #10b981 0%, #065f46 100%)', light: false },
        { id: 'cyan', label: 'Неон', bg: 'linear-gradient(135deg, #06b6d4 0%, #0e7490 100%)', light: false },
        { id: 'cobalt', label: 'Кобальт', bg: 'linear-gradient(135deg, #3b82f6 0%, #1d4ed8 100%)', light: false },
        { id: 'indigo', label: 'Индиго', bg: 'linear-gradient(135deg, #6366f1 0%, #3730a3 100%)', light: false },
        { id: 'violet', label: 'Аметист', bg: 'linear-gradient(135deg, #a855f7 0%, #6b21a8 100%)', light: false },
    ];

    const MODAL_TEMPLATE = `
        <div class="profile-modal" id="profileModal" role="dialog" aria-modal="true" aria-label="Профиль BOCHFLIX ID" aria-hidden="true" hidden>
            <div class="profile-modal__backdrop" data-profile-close></div>
            <div class="profile-card" tabindex="-1">
                <div class="profile-card__top">
                    <div class="profile-card__brand" aria-hidden="true">
                        <img src="../IMAGES/logos/bochflix-id_icon.png" alt="BOCHFLIX ID" class="profile-card__brand-logo">
                    </div>
                    <img src="../IMAGES/icons/arrow.svg" alt="Закрыть" class="profile-card__close" id="profileModalClose" role="button" tabindex="0" aria-label="Закрыть окно профиля">
                </div>

                <div class="profile-card__hero">
                    <div class="profile-card__avatar" id="profileCardAvatar" aria-hidden="true">
                        <span class="profile-card__avatar-letters" id="profileCardLetters">ID</span>
                    </div>
                    <div class="profile-card__identity">
                        <div class="profile-card__name" id="profileCardName">Пользователь</div>
                        <div class="profile-card__badge">
                            <span class="profile-card__badge-dot" aria-hidden="true"></span>
                            <span id="profileCardStatus">BOCHFLIX ID · Активен</span>
                        </div>
                    </div>
                </div>

                <div class="profile-bg-panel" aria-label="Выбор фона аватара">
                    <div class="profile-bg-panel__head">
                        <span class="profile-bg-panel__label">Фон профиля</span>
                        <button type="button" class="profile-bg-panel__random" id="profileRandomBgBtn" title="Выбрать случайный фон">
                            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                                <polyline points="16 3 21 3 21 8"/>
                                <line x1="4" y1="20" x2="21" y2="3"/>
                                <polyline points="21 16 21 21 16 21"/>
                                <line x1="15" y1="15" x2="21" y2="21"/>
                                <line x1="4" y1="4" x2="9" y2="9"/>
                            </svg>
                            <span>Случайный</span>
                        </button>
                    </div>
                    <div class="profile-bg-swatches" id="profileBgSwatches"></div>
                </div>

                <div class="profile-card__line" aria-hidden="true"></div>

                <div class="profile-card__actions">
                    <a href="profile.html" class="profile-card__btn profile-card__btn--cabinet" id="profileModalCabinetLink">
                        <span class="profile-card__btn-text" id="profileModalCabinetText">Открыть профиль</span>
                    </a>
                    <button type="button" class="profile-card__btn profile-card__btn--primary" id="profileModalLogoutBtn">
                        <span class="profile-card__btn-text">Выйти</span>
                        <span class="profile-card__btn-icon" aria-hidden="true">
                            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round">
                                <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/>
                                <polyline points="16 17 21 12 16 7"/>
                                <line x1="21" y1="12" x2="9" y2="12"/>
                            </svg>
                        </span>
                    </button>
                    <button type="button" class="profile-card__btn profile-card__btn--secondary" id="profileModalLogoutAllBtn">
                        <span class="profile-card__btn-text">Выйти на всех устройствах</span>
                    </button>
                </div>
            </div>
        </div>
    `;

    let closeTimer = null;
    let lastTriggerEl = null;
    let pointerDownOnCard = false;
    let isLoggingOut = false;
    let currentUsername = '';

    function getUserKey(username) {
        return String(username || '').trim().toLowerCase() || '_default';
    }

    function computeInitials(username) {
        const raw = String(username || '').trim();
        if (!raw) return 'ID';
        const parts = raw.split(/[\s._-]+/).filter(Boolean);
        if (parts.length >= 2) {
            const first = Array.from(parts[0])[0] || '';
            const second = Array.from(parts[1])[0] || '';
            const combined = `${first}${second}`.toUpperCase();
            if (combined) return combined;
        }
        const chars = Array.from(raw.replace(/[^a-zA-Zа-яА-ЯёЁ0-9]/g, ''));
        if (chars.length >= 2) {
            return `${chars[0]}${chars[1]}`.toUpperCase();
        }
        if (chars.length === 1) {
            return chars[0].toUpperCase();
        }
        const fallback = Array.from(raw).slice(0, 2).join('').toUpperCase();
        return fallback || 'ID';
    }

    function readBgMap() {
        try {
            if (!global.localStorage) return {};
            const raw = global.localStorage.getItem(BG_STORAGE_KEY);
            if (!raw) return {};
            const parsed = JSON.parse(raw);
            return parsed && typeof parsed === 'object' ? parsed : {};
        } catch (_) {
            return {};
        }
    }

    function writeBgMap(map) {
        try {
            if (global.localStorage) {
                global.localStorage.setItem(BG_STORAGE_KEY, JSON.stringify(map));
            }
        } catch (_) {}
    }

    function isHexLight(hex) {
        const clean = String(hex || '').replace('#', '');
        if (!/^[0-9a-fA-F]{6}$/.test(clean)) return false;
        const r = parseInt(clean.slice(0, 2), 16);
        const g = parseInt(clean.slice(2, 4), 16);
        const b = parseInt(clean.slice(4, 6), 16);
        const luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
        return luminance > 0.68;
    }

    function findPresetById(id) {
        for (let i = 0; i < AVATAR_PRESETS.length; i += 1) {
            if (AVATAR_PRESETS[i].id === id) return AVATAR_PRESETS[i];
        }
        return null;
    }

    function resolveAvatarStyle(username) {
        const key = getUserKey(username);
        const map = readBgMap();
        let entry = map[key];

        if (!entry || (entry.type !== 'preset' && entry.type !== 'custom')) {
            const randomPreset = AVATAR_PRESETS[Math.floor(Math.random() * AVATAR_PRESETS.length)];
            entry = { type: 'preset', id: randomPreset.id };
            map[key] = entry;
            writeBgMap(map);
        }

        if (entry.type === 'custom' && /^#[0-9a-fA-F]{6}$/.test(String(entry.color || ''))) {
            const light = isHexLight(entry.color);
            return {
                background: entry.color,
                textColor: light ? '#0b0b0d' : '#ffffff',
                isLight: light,
                selection: entry,
            };
        }

        const preset = findPresetById(entry.id) || AVATAR_PRESETS[0];
        return {
            background: preset.bg,
            textColor: preset.light ? '#0b0b0d' : '#ffffff',
            isLight: Boolean(preset.light),
            selection: { type: 'preset', id: preset.id },
        };
    }

    function setAvatarPreset(username, presetId) {
        const preset = findPresetById(presetId);
        if (!preset) return;
        const map = readBgMap();
        map[getUserKey(username)] = { type: 'preset', id: preset.id };
        writeBgMap(map);
        refreshAllAvatars(username);
    }

    function setAvatarCustomColor(username, hexColor) {
        const color = String(hexColor || '').trim();
        if (!/^#[0-9a-fA-F]{6}$/.test(color)) return;
        const map = readBgMap();
        map[getUserKey(username)] = { type: 'custom', color };
        writeBgMap(map);
        refreshAllAvatars(username);
    }

    function randomizeAvatarBackground(username) {
        const current = resolveAvatarStyle(username);
        const pool = AVATAR_PRESETS.filter(
            (p) => !(current.selection.type === 'preset' && current.selection.id === p.id)
        );
        const next = pool[Math.floor(Math.random() * pool.length)] || AVATAR_PRESETS[0];
        setAvatarPreset(username, next.id);
    }

    function applyAvatarBadge(el, background, textColor, isLight) {
        if (!el) return;
        el.style.background = background;
        el.style.color = textColor;
        el.classList.toggle('is-light-bg', Boolean(isLight));
    }

    function syncNavigationAvatars(authState) {
        const state = authState || (global.BochflixAuth && global.BochflixAuth.getState ? global.BochflixAuth.getState() : null);
        const isAuth = Boolean(state && state.authenticated && state.username);
        const username = isAuth ? String(state.username) : '';
        const initials = isAuth ? computeInitials(username) : '';
        const style = isAuth ? resolveAvatarStyle(username) : null;

        // 1. Шапка (.header__right-profile)
        document.querySelectorAll('.header__right-profile').forEach((profileBtn) => {
            let initialsEl = profileBtn.querySelector('.bf-avatar-initials');
            if (isAuth) {
                if (!initialsEl) {
                    initialsEl = document.createElement('span');
                    initialsEl.className = 'bf-avatar-initials';
                    initialsEl.setAttribute('aria-hidden', 'true');
                    profileBtn.appendChild(initialsEl);
                }
                initialsEl.textContent = initials;
                profileBtn.classList.add('is-auth-avatar');
                applyAvatarBadge(profileBtn, style.background, style.textColor, style.isLight);
                profileBtn.setAttribute('title', `Профиль: ${username}`);
                profileBtn.setAttribute('aria-label', `Открыть профиль ${username}`);
            } else {
                profileBtn.classList.remove('is-auth-avatar', 'is-light-bg');
                profileBtn.style.removeProperty('background');
                profileBtn.style.removeProperty('color');
                profileBtn.removeAttribute('title');
                profileBtn.removeAttribute('aria-label');
                if (initialsEl) {
                    initialsEl.remove();
                }
            }
        });

        // 2. Нижняя мобильная панель (.aside__profile--mobile)
        document.querySelectorAll('.aside__profile--mobile').forEach((mobileBtn) => {
            let mobileAvatar = mobileBtn.querySelector('.bf-mobile-avatar');
            if (isAuth) {
                if (!mobileAvatar) {
                    mobileAvatar = document.createElement('span');
                    mobileAvatar.className = 'bf-mobile-avatar';
                    mobileAvatar.setAttribute('aria-hidden', 'true');
                    mobileBtn.insertBefore(mobileAvatar, mobileBtn.firstChild);
                }
                mobileAvatar.textContent = initials;
                mobileBtn.classList.add('is-auth-avatar');
                applyAvatarBadge(mobileAvatar, style.background, style.textColor, style.isLight);
            } else {
                mobileBtn.classList.remove('is-auth-avatar');
                if (mobileAvatar) {
                    mobileAvatar.remove();
                }
            }
        });

        // 3. Боковое меню ("Мой профиль")
        document.querySelectorAll('.aside-item').forEach((item) => {
            const textEl = item.querySelector('.aside__item-text');
            if (!textEl || textEl.textContent.trim().toLowerCase() !== 'мой профиль') return;

            let asideAvatar = item.querySelector('.bf-aside-avatar');
            if (isAuth) {
                if (!asideAvatar) {
                    asideAvatar = document.createElement('span');
                    asideAvatar.className = 'bf-aside-avatar';
                    asideAvatar.setAttribute('aria-hidden', 'true');
                    item.insertBefore(asideAvatar, item.firstChild);
                }
                asideAvatar.textContent = initials;
                item.classList.add('is-auth-avatar');
                applyAvatarBadge(asideAvatar, style.background, style.textColor, style.isLight);
            } else {
                item.classList.remove('is-auth-avatar');
                if (asideAvatar) {
                    asideAvatar.remove();
                }
            }
        });
    }

    function ensureModalElement() {
        let modal = document.getElementById('profileModal');
        if (!modal && document.body) {
            const container = document.createElement('div');
            container.innerHTML = MODAL_TEMPLATE.trim();
            modal = container.firstElementChild;
            document.body.appendChild(modal);
        }
        return modal;
    }

    function renderSwatches(modal, username) {
        const container = modal.querySelector('#profileBgSwatches');
        if (!container) return;

        const style = resolveAvatarStyle(username);
        const activeSelection = style.selection;

        if (container.dataset.rendered !== 'true') {
            container.dataset.rendered = 'true';
            container.innerHTML = '';

            AVATAR_PRESETS.forEach((preset) => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'profile-bg-swatch';
                btn.dataset.presetId = preset.id;
                btn.style.background = preset.bg;
                btn.setAttribute('aria-label', `Фон: ${preset.label}`);
                btn.setAttribute('title', preset.label);
                btn.addEventListener('click', () => {
                    if (!currentUsername) return;
                    setAvatarPreset(currentUsername, preset.id);
                });
                container.appendChild(btn);
            });

            const customWrap = document.createElement('label');
            customWrap.className = 'profile-bg-swatch profile-bg-swatch--custom';
            customWrap.setAttribute('title', 'Свой цвет');
            customWrap.innerHTML = `
                <span class="profile-bg-swatch__custom-inner" aria-hidden="true">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round">
                        <line x1="12" y1="5" x2="12" y2="19"/>
                        <line x1="5" y1="12" x2="19" y2="12"/>
                    </svg>
                </span>
                <input type="color" class="profile-bg-swatch__native" id="profileCustomColorInput" aria-label="Выбрать свой цвет фона">
            `.trim();
            const colorInput = customWrap.querySelector('#profileCustomColorInput');
            if (colorInput) {
                colorInput.addEventListener('input', (event) => {
                    if (!currentUsername) return;
                    setAvatarCustomColor(currentUsername, event.target.value);
                });
                colorInput.addEventListener('change', (event) => {
                    if (!currentUsername) return;
                    setAvatarCustomColor(currentUsername, event.target.value);
                });
            }
            container.appendChild(customWrap);
        }

        container.querySelectorAll('.profile-bg-swatch[data-preset-id]').forEach((btn) => {
            const isActive = activeSelection.type === 'preset' && activeSelection.id === btn.dataset.presetId;
            btn.classList.toggle('is-active', isActive);
            btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
        });

        const customWrap = container.querySelector('.profile-bg-swatch--custom');
        const customInput = container.querySelector('#profileCustomColorInput');
        if (customWrap) {
            const isCustom = activeSelection.type === 'custom';
            customWrap.classList.toggle('is-active', isCustom);
            if (isCustom && customInput && customInput.value.toLowerCase() !== String(activeSelection.color).toLowerCase()) {
                customInput.value = activeSelection.color;
            }
        }
    }

    function updateModalContent(modal, authState) {
        if (!modal) return;
        const username = String((authState && authState.username) || currentUsername || 'Пользователь');
        currentUsername = username;

        const initials = computeInitials(username);
        const style = resolveAvatarStyle(username);

        const avatarEl = modal.querySelector('#profileCardAvatar');
        const lettersEl = modal.querySelector('#profileCardLetters');
        const nameEl = modal.querySelector('#profileCardName');
        const statusEl = modal.querySelector('#profileCardStatus');
        const cabinetLink = modal.querySelector('#profileModalCabinetLink');
        const cabinetText = modal.querySelector('#profileModalCabinetText');
        const isAdmin = Boolean(authState && authState.role === 'Admin');

        if (lettersEl) lettersEl.textContent = initials;
        if (nameEl) nameEl.textContent = username;
        if (statusEl) {
            statusEl.textContent = isAdmin ? 'BOCHFLIX ID · Администратор' : 'BOCHFLIX ID · Активен';
        }
        if (cabinetLink && cabinetText) {
            cabinetLink.classList.toggle('is-admin', isAdmin);
            cabinetText.textContent = isAdmin ? 'Профиль и Админ-панель' : 'Открыть профиль';
        }
        if (avatarEl) {
            applyAvatarBadge(avatarEl, style.background, style.textColor, style.isLight);
        }

        renderSwatches(modal, username);
    }

    function refreshAllAvatars(username) {
        const state = global.BochflixAuth && global.BochflixAuth.getState ? global.BochflixAuth.getState() : null;
        const activeState = state && state.authenticated ? state : { authenticated: Boolean(username), username };
        syncNavigationAvatars(activeState);
        const modal = document.getElementById('profileModal');
        if (modal && !modal.hasAttribute('hidden')) {
            updateModalContent(modal, activeState);
        }
    }

    function lockScroll() {
        const scrollbarWidth = Math.max(0, global.innerWidth - document.documentElement.clientWidth);
        document.body.style.setProperty('--profile-scrollbar-comp', `${scrollbarWidth}px`);
        document.documentElement.classList.add('profile-modal-open');
        document.body.classList.add('profile-modal-open');
    }

    function unlockScroll() {
        document.documentElement.classList.remove('profile-modal-open');
        document.body.classList.remove('profile-modal-open');
        document.body.style.removeProperty('--profile-scrollbar-comp');
    }

    function isModalOpen(modal) {
        return Boolean(modal && modal.classList.contains('is-open'));
    }

    function finishClose(modal) {
        if (!modal || isModalOpen(modal)) return;
        if (closeTimer) {
            clearTimeout(closeTimer);
            closeTimer = null;
        }
        modal.classList.remove('is-closing');
        modal.setAttribute('hidden', '');
    }

    function getFocusableElements(card) {
        if (!card) return [];
        return Array.from(
            card.querySelectorAll(
                'a[href], button:not(:disabled), input:not(:disabled), [tabindex]:not([tabindex="-1"])'
            )
        ).filter((el) => el.offsetParent !== null || getComputedStyle(el).position === 'fixed');
    }

    function setLogoutLoading(modal, loading) {
        isLoggingOut = Boolean(loading);
        if (!modal) return;
        modal.querySelectorAll('#profileModalLogoutBtn, #profileModalLogoutAllBtn').forEach((btn) => {
            btn.disabled = isLoggingOut;
            btn.classList.toggle('is-loading', isLoggingOut);
        });
    }

    function bindModalEvents(modal) {
        if (!modal || modal.dataset.profileInitialized === 'true') return;
        modal.dataset.profileInitialized = 'true';

        const card = modal.querySelector('.profile-card');
        const closeBtn = modal.querySelector('#profileModalClose');
        const randomBtn = modal.querySelector('#profileRandomBgBtn');
        const logoutBtn = modal.querySelector('#profileModalLogoutBtn');
        const logoutAllBtn = modal.querySelector('#profileModalLogoutAllBtn');

        if (card) {
            card.addEventListener('transitionend', (event) => {
                if (event.target !== card || event.propertyName !== 'transform') return;
                if (modal.classList.contains('is-closing') && !isModalOpen(modal)) {
                    finishClose(modal);
                }
            });
        }

        if (closeBtn) {
            closeBtn.addEventListener('click', (event) => {
                event.preventDefault();
                event.stopPropagation();
                closeProfileModal();
            });
            closeBtn.addEventListener('keydown', (event) => {
                if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    closeProfileModal();
                }
            });
        }

        modal.addEventListener('pointerdown', (event) => {
            pointerDownOnCard = Boolean(event.target.closest('.profile-card'));
        });

        modal.addEventListener('click', (event) => {
            const clickedOutside = !event.target.closest('.profile-card');
            const shouldClose = isModalOpen(modal) && !pointerDownOnCard && clickedOutside;
            pointerDownOnCard = false;
            if (shouldClose) {
                closeProfileModal();
            }
        });

        if (randomBtn) {
            randomBtn.addEventListener('click', () => {
                if (!currentUsername) return;
                randomizeAvatarBackground(currentUsername);
            });
        }

        if (logoutBtn) {
            logoutBtn.addEventListener('click', async () => {
                if (isLoggingOut) return;
                setLogoutLoading(modal, true);
                try {
                    if (global.BochflixAuth && typeof global.BochflixAuth.logout === 'function') {
                        await global.BochflixAuth.logout();
                    }
                } finally {
                    setLogoutLoading(modal, false);
                    closeProfileModal();
                }
            });
        }

        if (logoutAllBtn) {
            logoutAllBtn.addEventListener('click', async () => {
                if (isLoggingOut) return;
                setLogoutLoading(modal, true);
                try {
                    if (global.BochflixAuth && typeof global.BochflixAuth.logoutAll === 'function') {
                        await global.BochflixAuth.logoutAll();
                    }
                } finally {
                    setLogoutLoading(modal, false);
                    closeProfileModal();
                }
            });
        }

        document.addEventListener('keydown', (event) => {
            if (!isModalOpen(modal)) return;

            if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                closeProfileModal();
                return;
            }

            if (event.key === 'Tab') {
                const focusables = getFocusableElements(card);
                if (focusables.length === 0) return;

                const first = focusables[0];
                const last = focusables[focusables.length - 1];
                if (event.shiftKey && (document.activeElement === first || document.activeElement === card)) {
                    event.preventDefault();
                    last.focus();
                } else if (!event.shiftKey && document.activeElement === last) {
                    event.preventDefault();
                    first.focus();
                }
            }
        });
    }

    function openProfileModal(authState, triggerEl) {
        const state = authState || (global.BochflixAuth && global.BochflixAuth.getState ? global.BochflixAuth.getState() : null);
        if (!state || !state.authenticated || !state.username) return;

        const modal = ensureModalElement();
        if (!modal) return;
        bindModalEvents(modal);

        updateModalContent(modal, state);

        if (isModalOpen(modal)) return;

        if (closeTimer) {
            clearTimeout(closeTimer);
            closeTimer = null;
        }

        // На всякий случай закрываем окно входа, если оно было открыто
        if (global.BochflixAuthModal && typeof global.BochflixAuthModal.close === 'function') {
            const authModalEl = document.getElementById('authModal');
            if (authModalEl && authModalEl.classList.contains('is-open')) {
                global.BochflixAuthModal.close();
            }
        }

        lastTriggerEl = triggerEl || document.activeElement;
        const card = modal.querySelector('.profile-card');
        if (card) card.scrollTop = 0;

        modal.classList.remove('is-closing');
        modal.removeAttribute('hidden');
        modal.setAttribute('aria-hidden', 'false');
        lockScroll();

        void modal.offsetWidth;
        modal.classList.add('is-open');

        requestAnimationFrame(() => {
            if (isModalOpen(modal) && card) {
                card.focus({ preventScroll: true });
            }
        });
    }

    function closeProfileModal() {
        const modal = document.getElementById('profileModal');
        if (!modal || (!isModalOpen(modal) && modal.hasAttribute('hidden'))) return;

        if (closeTimer) {
            clearTimeout(closeTimer);
            closeTimer = null;
        }

        modal.classList.remove('is-open');
        modal.classList.add('is-closing');
        modal.setAttribute('aria-hidden', 'true');
        unlockScroll();

        if (lastTriggerEl && typeof lastTriggerEl.focus === 'function' && !modal.contains(lastTriggerEl)) {
            try {
                lastTriggerEl.focus({ preventScroll: true });
            } catch (_) {}
        }
        lastTriggerEl = null;

        const reducedMotion = global.matchMedia && global.matchMedia('(prefers-reduced-motion: reduce)').matches;
        closeTimer = setTimeout(() => finishClose(modal), reducedMotion ? 20 : 420);
    }

    document.addEventListener('bochflix:auth-change', (event) => {
        const detail = event && event.detail ? event.detail : null;
        syncNavigationAvatars(detail);
        if (!detail || !detail.authenticated) {
            closeProfileModal();
        }
    });

    global.addEventListener('storage', (event) => {
        if (event && event.key === BG_STORAGE_KEY) {
            const state = global.BochflixAuth && global.BochflixAuth.getState ? global.BochflixAuth.getState() : null;
            if (state && state.authenticated) {
                refreshAllAvatars(state.username);
            }
        }
    });

    function initProfileModal() {
        if (global.BochflixAuth && typeof global.BochflixAuth.getState === 'function') {
            syncNavigationAvatars(global.BochflixAuth.getState());
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initProfileModal);
    } else {
        initProfileModal();
    }

    global.BochflixProfileModal = {
        open: openProfileModal,
        close: closeProfileModal,
        syncNav: syncNavigationAvatars,
        getInitials: computeInitials,
        getAvatarStyle: resolveAvatarStyle,
        setPreset: setAvatarPreset,
        setCustomColor: setAvatarCustomColor,
        randomizeBg: randomizeAvatarBackground,
    };
})(window);

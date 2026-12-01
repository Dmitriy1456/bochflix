/**
 * ==============================================================================
 * BOCHFLIX — COOKIE CONSENT BANNER (cookie-banner.js)
 * ==============================================================================
 * Плашка уведомления об использовании cookie-файлов:
 * - Появляется при посещении сайта, пока пользователь не нажмёт «ОК, хорошо».
 * - После нажатия «ОК, хорошо» сохраняет согласие в localStorage и cookie,
 *   плавно скрывается и больше не появляется (синхронизируется между вкладками).
 * - Не отображается внутри фонового iframe (PiP в movie.html).
 */
(function (global) {
    'use strict';

    const STORAGE_KEY = 'bochflix_cookie_consent_v1';
    const COOKIE_NAME = 'bochflix_cookie_consent';
    const SHOW_DELAY_MS = 450;

    const BANNER_TEMPLATE = `
        <aside class="cookie-banner" id="cookieBanner" role="region" aria-label="Уведомление об использовании cookie" aria-hidden="true" hidden>
            <div class="cookie-banner__card">
                <div class="cookie-banner__body">
                    <div class="cookie-banner__icon-box" aria-hidden="true">
                        <svg class="cookie-banner__icon" viewBox="0 0 64 64" fill="none" xmlns="http://www.w3.org/2000/svg">
                            <path
                                d="M35.8 10.5A7.4 7.4 0 0 0 43.2 21.6A7.4 7.4 0 0 0 53.8 29.8A23 23 0 1 1 35.8 10.5Z"
                                fill="currentColor"
                                fill-opacity="0.08"
                                stroke="currentColor"
                                stroke-width="3.2"
                                stroke-linecap="round"
                                stroke-linejoin="round"
                            />
                            <circle cx="22.5" cy="21.5" r="2.7" fill="currentColor"/>
                            <circle cx="17.5" cy="34.5" r="2.1" fill="currentColor"/>
                            <circle cx="31.5" cy="32" r="2.9" fill="currentColor"/>
                            <circle cx="24.5" cy="45" r="2.5" fill="currentColor"/>
                            <circle cx="40.5" cy="42.5" r="2.4" fill="currentColor"/>
                            <circle cx="43.5" cy="32.5" r="1.7" fill="currentColor"/>
                            <circle cx="48.5" cy="15.5" r="2.0" fill="currentColor"/>
                            <circle cx="55.5" cy="21.5" r="1.3" fill="currentColor"/>
                        </svg>
                    </div>
                    <div class="cookie-banner__content">
                        <div class="cookie-banner__title">Этот сайт использует cookie для хранения данных</div>
                        <p class="cookie-banner__text">
                            Продолжая использовать сайт выдаете согласие на работу с этими данными.
                        </p>
                    </div>
                </div>
                <div class="cookie-banner__line" aria-hidden="true"></div>
                <button type="button" class="cookie-banner__btn" id="cookieAcceptBtn">
                    <span class="cookie-banner__btn-text">Хорошо, принимаю</span>
                    <span class="cookie-banner__btn-check" aria-hidden="true">
                        <svg viewBox="0 0 24 24" fill="none">
                            <path d="M5 12.5L9.8 17.2L19 7" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>
                        </svg>
                    </span>
                </button>
            </div>
        </aside>
    `;

    let showTimer = null;
    let closeTimer = null;

    function isInsideIframe() {
        try {
            return global.self !== global.top;
        } catch (_) {
            return true;
        }
    }

    function readCookieConsent() {
        try {
            const cookies = document.cookie ? document.cookie.split(';') : [];
            for (let i = 0; i < cookies.length; i += 1) {
                const pair = cookies[i].trim();
                if (pair.startsWith(`${COOKIE_NAME}=`)) {
                    return pair.slice(COOKIE_NAME.length + 1) === '1';
                }
            }
        } catch (_) {}
        return false;
    }

    function hasConsent() {
        try {
            if (global.localStorage && global.localStorage.getItem(STORAGE_KEY) === 'accepted') {
                return true;
            }
        } catch (_) {}
        return readCookieConsent();
    }

    function persistConsent() {
        try {
            if (global.localStorage) {
                global.localStorage.setItem(STORAGE_KEY, 'accepted');
            }
        } catch (_) {}
        try {
            const maxAge = 60 * 60 * 24 * 365;
            const secureAttr = global.location && global.location.protocol === 'https:' ? '; Secure' : '';
            document.cookie = `${COOKIE_NAME}=1; path=/; max-age=${maxAge}; SameSite=Lax${secureAttr}`;
        } catch (_) {}
    }

    function clearConsent() {
        try {
            if (global.localStorage) {
                global.localStorage.removeItem(STORAGE_KEY);
            }
        } catch (_) {}
        try {
            document.cookie = `${COOKIE_NAME}=; path=/; max-age=0; SameSite=Lax`;
        } catch (_) {}
    }

    function ensureBannerElement() {
        let banner = document.getElementById('cookieBanner');
        if (!banner && document.body) {
            const container = document.createElement('div');
            container.innerHTML = BANNER_TEMPLATE.trim();
            banner = container.firstElementChild;
            document.body.appendChild(banner);
        }
        return banner;
    }

    function finishHide(banner) {
        if (!banner) return;
        if (closeTimer) {
            clearTimeout(closeTimer);
            closeTimer = null;
        }
        banner.classList.remove('is-closing');
        banner.setAttribute('hidden', '');
        banner.setAttribute('aria-hidden', 'true');
    }

    function hideBanner() {
        if (showTimer) {
            clearTimeout(showTimer);
            showTimer = null;
        }
        const banner = document.getElementById('cookieBanner');
        if (!banner || banner.hasAttribute('hidden')) return;

        const card = banner.querySelector('.cookie-banner__card');
        banner.classList.remove('is-visible');
        banner.classList.add('is-closing');
        banner.setAttribute('aria-hidden', 'true');

        if (card) {
            const onEnd = (event) => {
                if (event.target !== card || event.propertyName !== 'transform') return;
                card.removeEventListener('transitionend', onEnd);
                finishHide(banner);
            };
            card.addEventListener('transitionend', onEnd);
        }

        const reducedMotion = global.matchMedia && global.matchMedia('(prefers-reduced-motion: reduce)').matches;
        closeTimer = setTimeout(() => finishHide(banner), reducedMotion ? 20 : 420);
    }

    function showBanner() {
        if (isInsideIframe() || hasConsent()) return;

        const banner = ensureBannerElement();
        if (!banner) return;

        bindBannerEvents(banner);

        if (closeTimer) {
            clearTimeout(closeTimer);
            closeTimer = null;
        }

        banner.classList.remove('is-closing');
        banner.removeAttribute('hidden');
        banner.setAttribute('aria-hidden', 'false');

        void banner.offsetWidth;
        banner.classList.add('is-visible');
    }

    function acceptConsent() {
        persistConsent();
        hideBanner();
    }

    function bindBannerEvents(banner) {
        if (!banner || banner.dataset.cookieInitialized === 'true') return;
        banner.dataset.cookieInitialized = 'true';

        const acceptBtn = banner.querySelector('#cookieAcceptBtn');
        if (acceptBtn) {
            acceptBtn.addEventListener('click', (event) => {
                event.preventDefault();
                acceptConsent();
            });
        }
    }

    function initCookieBanner() {
        if (isInsideIframe() || hasConsent()) return;

        const reducedMotion = global.matchMedia && global.matchMedia('(prefers-reduced-motion: reduce)').matches;
        showTimer = setTimeout(showBanner, reducedMotion ? 0 : SHOW_DELAY_MS);
    }

    global.addEventListener('storage', (event) => {
        if (event.key === STORAGE_KEY && event.newValue === 'accepted') {
            hideBanner();
        }
    });

    global.BochflixCookieBanner = {
        hasConsent,
        accept: acceptConsent,
        show: () => {
            if (!hasConsent()) showBanner();
        },
        reset: () => {
            clearConsent();
            showBanner();
        },
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initCookieBanner);
    } else {
        initCookieBanner();
    }
})(window);

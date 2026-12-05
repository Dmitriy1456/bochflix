/**
 * ==============================================================================
 * BOCHFLIX — KINO ID AUTH MODAL (auth-modal.js)
 * ==============================================================================
 *
 * Глобальное модальное окно авторизации/регистрации (.profile из Project_28):
 * - Открывается по клику на кнопку «Вход» (.header__right-button),
 *   иконку профиля в шапке (.header__right-profile), мобильную кнопку профиля
 *   (.aside__profile--mobile) и пункт «Мой профиль» в боковом меню.
 * - Закрывается по стрелке выхода (.profile__header--img), клавише Escape
 *   и клику за пределами карточки .profile (по оверлею с 3px блюром).
 * - Блокирует прокрутку страницы на время открытия и плавно анимирует появление/скрытие.
 * - Отправляет отменяемое событие auth:submit при валидном сабмите формы
 *   (фактическую авторизацию выполняет auth-client.js через /auth/login и /auth/registration),
 *   блокируя повторную отправку #submitBtn, сохраняя обработку .is-error / fieldShake
 *   и сбрасывая форму после успешного ответа и плавного закрытия.
 */

(function () {
    'use strict';

    const MODAL_TEMPLATE = `
        <div class="auth-modal" id="authModal" role="dialog" aria-modal="true" aria-label="Авторизация BOCHFLIX ID" aria-hidden="true" hidden>
            <div class="auth-modal__backdrop" data-auth-close></div>
            <div class="profile" data-mode="register" tabindex="-1">
                <div class="profile__header">
                    <img src="../IMAGES/icons/arrow.svg" alt="Закрыть" class="profile__header--img profile-icon" role="button" tabindex="0" aria-label="Закрыть окно авторизации">
                </div>

                <div class="profile__title">
                    <div class="profile__title--logo">
                        <img src="../IMAGES/logos/bochflix-id_icon.png" alt="BOCHFLIX ID" class="profile__title--img">
                    </div>
                </div>

                <form class="profile__main" id="authForm" novalidate>
                    <div class="profile__field">
                        <div class="input-box">
                            <span class="input-box__icon" aria-hidden="true">
                                <img src="../IMAGES/icons/account_line.svg" alt="" class="input-box__img">
                            </span>
                            <input type="text" id="loginInput" name="login" class="profile__main--input" placeholder="Логин" autocomplete="username" required>
                        </div>
                    </div>

                    <div class="profile__field">
                        <div class="input-box input-box--password">
                            <span class="input-box__icon input-box__icon--lock" aria-hidden="true">
                                <svg class="lock-svg" viewBox="0 0 1600 1600" fill="none">
                                    <path class="lock-shackle" pathLength="100" d="M475 690V415C475 235 555 188 800 188C1045 188 1125 235 1125 415V690" stroke="currentColor" stroke-width="138" stroke-linecap="round" stroke-linejoin="round"/>
                                    <rect class="lock-body" x="210" y="690" width="1180" height="788" rx="130" stroke="currentColor" stroke-width="138" stroke-linecap="round" stroke-linejoin="round"/>
                                    <path class="lock-keyhole" d="M800 975V1195" stroke="currentColor" stroke-width="145" stroke-linecap="round"/>
                                </svg>
                            </span>
                            <input type="password" id="passwordInput" name="password" class="profile__main--input" placeholder="Пароль" autocomplete="new-password" required>
                        </div>
                    </div>

                    <div class="profile__field profile__field--confirm" id="confirmField">
                        <div class="profile__field--inner">
                            <div class="input-box input-box--password">
                                <span class="input-box__icon input-box__icon--lock" aria-hidden="true">
                                    <svg class="lock-svg" viewBox="0 0 1600 1600" fill="none">
                                        <path class="lock-shackle" pathLength="100" d="M475 690V415C475 235 555 188 800 188C1045 188 1125 235 1125 415V690" stroke="currentColor" stroke-width="138" stroke-linecap="round" stroke-linejoin="round"/>
                                        <rect class="lock-body" x="210" y="690" width="1180" height="788" rx="130" stroke="currentColor" stroke-width="138" stroke-linecap="round" stroke-linejoin="round"/>
                                        <path class="lock-keyhole" d="M800 975V1195" stroke="currentColor" stroke-width="145" stroke-linecap="round"/>
                                    </svg>
                                </span>
                                <input type="password" id="confirmPasswordInput" name="confirmPassword" class="profile__main--input" placeholder="Повторите пароль" autocomplete="new-password" required>
                            </div>
                        </div>
                    </div>

                    <label class="password-toggle" for="showPasswordCheckbox">
                        <input type="checkbox" id="showPasswordCheckbox" class="password-toggle__native">
                        <span class="password-toggle__box" aria-hidden="true">
                            <svg class="password-toggle__check" viewBox="0 0 24 24" fill="none">
                                <path d="M5 12.5L9.8 17.2L19 7" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>
                            </svg>
                        </span>
                        <span class="password-toggle__text">Показать пароль</span>
                    </label>

                    <button type="submit" class="profile__main--btn" id="submitBtn">
                        <span class="btn-text" id="submitBtnText">Создать аккаунт</span>
                        <span class="btn-account" aria-hidden="true">
                            <svg class="btn-account__svg btn-account__svg--outline" viewBox="0 0 1600 1600" preserveAspectRatio="xMidYMid meet">
                                <defs>
                                    <mask id="accountLineMask" maskUnits="userSpaceOnUse" x="0" y="0" width="1600" height="1600">
                                        <rect x="0" y="0" width="1600" height="1600" fill="#000000"/>
                                        <path class="account-part account-part--head" pathLength="100" d="M800 794C665 760 604 668 604 490C604 265 655 188 800 188C945 188 996 265 996 490C996 668 935 760 800 794" fill="none" stroke="#ffffff" stroke-width="220" stroke-linecap="round" stroke-linejoin="round"/>
                                        <path class="account-part account-part--body" pathLength="100" d="M800 977C1070 977 1320 1070 1435 1210C1468 1250 1472 1300 1472 1418C1472 1462 1450 1479 1405 1479H195C150 1479 128 1462 128 1418C128 1300 132 1250 165 1210C280 1070 530 977 800 977" fill="none" stroke="#ffffff" stroke-width="240" stroke-linecap="round" stroke-linejoin="round"/>
                                    </mask>
                                </defs>
                                <g mask="url(#accountLineMask)">
                                    <g transform="translate(0.000000,1600.000000) scale(0.100000,-0.100000)" fill="#000000" stroke="none">
                                        <path d="M7685 14808 c-82 -4 -186 -12 -230 -17 -44 -6 -127 -15 -185 -21 -58 -7 -139 -18 -181 -26 -42 -8 -88 -14 -103 -14 -15 0 -55 -6 -89 -14 -34 -8 -107 -24 -162 -36 -145 -32 -301 -75 -450 -125 -176 -59 -269 -98 -500 -205 -22 -11 -69 -32 -105 -48 -137 -61 -245 -166 -316 -306 -33 -63 -78 -214 -109 -361 -7 -33 -17 -80 -23 -105 -10 -42 -40 -200 -62 -330 -16 -94 -38 -251 -50 -350 -5 -52 -15 -133 -20 -180 -26 -229 -43 -597 -44 -945 -1 -315 7 -647 18 -760 2 -16 6 -73 10 -125 21 -293 83 -730 152 -1075 91 -452 121 -530 272 -700 217 -245 531 -541 781 -735 250 -194 311 -239 526 -383 383 -257 907 -543 1037 -566 83 -14 213 -14 296 0 88 16 417 182 737 374 290 173 673 445 932 660 231 192 492 443 675 650 151 170 181 248 272 700 69 345 131 782 152 1075 4 52 8 109 10 125 11 113 19 445 18 760 -1 348 -18 716 -44 945 -5 47 -15 128 -20 180 -12 99 -34 256 -50 350 -22 130 -52 288 -62 330 -6 25 -16 72 -23 105 -30 141 -76 298 -105 356 -134 265 -433 444 -1040 622 -103 30 -280 74 -335 82 -22 3 -69 12 -105 20 -188 38 -248 46 -665 85 -140 14 -614 18 -810 8z m890 -1401 c72 -8 146 -18 165 -21 19 -3 80 -13 135 -21 153 -24 376 -80 506 -126 l57 -21 20 -111 c21 -113 36 -208 46 -283 27 -205 37 -297 51 -479 47 -598 31 -1233 -44 -1798 -17 -123 -48 -307 -83 -492 l-33 -170 -105 -105 c-151 -151 -338 -313 -527 -458 -192 -148 -726 -492 -763 -492 -37 0 -571 344 -763 492 -189 145 -376 307 -527 458 l-105 105 -33 170 c-97 505 -137 872 -150 1357 -15 591 24 1160 118 1696 11 62 17 75 39 86 39 20 255 92 346 115 181 45 496 94 715 111 173 13 781 4 935 -13z"/>
                                        <path d="M7545 6913 c-173 -4 -662 -33 -745 -43 -41 -5 -115 -11 -165 -15 -93 -6 -224 -19 -355 -35 -41 -5 -118 -14 -170 -20 -52 -6 -122 -15 -155 -20 -33 -5 -96 -14 -140 -20 -94 -14 -289 -46 -360 -59 -27 -6 -88 -17 -135 -25 -127 -23 -323 -63 -425 -86 -49 -11 -117 -27 -150 -34 -398 -91 -1001 -273 -1350 -409 -208 -81 -348 -138 -429 -176 -23 -11 -88 -41 -146 -67 -385 -175 -847 -455 -1157 -702 -181 -144 -230 -188 -403 -362 -210 -211 -391 -433 -487 -598 -15 -26 -44 -73 -65 -105 -37 -58 -68 -139 -89 -232 -8 -35 -14 -444 -21 -1345 -5 -712 -9 -1336 -10 -1385 -3 -187 90 -378 241 -499 89 -72 186 -121 279 -142 73 -17 413 -18 6892 -18 6479 0 6819 1 6892 18 296 67 524 348 520 641 -1 49 -5 673 -10 1385 -7 901 -13 1310 -21 1345 -21 93 -52 174 -89 232 -21 32 -50 79 -65 105 -96 165 -277 387 -487 598 -173 174 -222 218 -403 362 -310 247 -772 527 -1157 702 -58 26 -123 56 -146 67 -81 38 -221 95 -429 176 -349 136 -952 318 -1350 409 -33 7 -100 23 -150 34 -102 23 -298 63 -425 86 -47 8 -107 19 -135 25 -71 13 -266 45 -360 59 -44 6 -107 15 -140 20 -33 5 -103 14 -155 20 -52 6 -129 15 -170 20 -125 15 -260 29 -350 35 -47 3 -123 10 -170 15 -278 32 -1204 56 -1655 43z m825 -1368 c228 -6 866 -41 900 -50 8 -2 69 -9 135 -15 66 -6 152 -15 190 -20 39 -5 106 -14 150 -20 201 -26 382 -53 515 -76 231 -40 240 -42 345 -65 55 -11 127 -27 160 -34 160 -33 346 -78 500 -121 94 -25 193 -53 220 -60 148 -41 538 -172 635 -214 25 -11 68 -28 95 -39 351 -133 741 -332 1035 -527 309 -206 595 -467 748 -684 l32 -46 0 -574 c0 -316 0 -698 0 -847 l0 -273 -6030 0 -6030 0 0 273 c0 149 0 531 0 847 l0 574 32 46 c115 164 322 367 563 554 286 222 793 495 1220 657 28 11 70 28 95 39 97 42 487 173 635 214 28 7 126 35 220 60 154 43 340 88 500 121 33 7 105 23 160 34 105 23 114 25 345 65 133 23 314 50 513 76 42 5 112 15 155 20 42 6 123 15 180 20 56 6 146 14 200 20 269 26 1088 62 1257 54 44 -2 190 -6 325 -9z"/>
                                    </g>
                                </g>
                            </svg>
                            <svg class="btn-account__svg btn-account__svg--filled" viewBox="0 0 1600 1600" preserveAspectRatio="xMidYMid meet">
                                <g transform="translate(0.000000,1600.000000) scale(0.100000,-0.100000)">
                                    <path class="account-fill-part account-fill-part--head" pathLength="100" vector-effect="non-scaling-stroke" d="M7685 14808 c-82 -4 -186 -12 -230 -17 -44 -6 -127 -15 -185 -21 -58 -7 -139 -18 -181 -26 -42 -8 -88 -14 -103 -14 -15 0 -55 -6 -89 -14 -34 -8 -107 -24 -162 -36 -145 -32 -301 -75 -450 -125 -176 -59 -269 -98 -500 -205 -22 -11 -69 -32 -105 -48 -137 -61 -245 -166 -316 -306 -33 -63 -78 -214 -109 -361 -7 -33 -17 -80 -23 -105 -10 -42 -40 -200 -62 -330 -16 -94 -38 -251 -50 -350 -5 -52 -15 -133 -20 -180 -26 -229 -43 -597 -44 -945 -1 -315 7 -647 18 -760 2 -16 6 -73 10 -125 21 -293 83 -730 152 -1075 91 -452 121 -530 272 -700 217 -245 531 -541 781 -735 250 -194 311 -239 526 -383 383 -257 907 -543 1037 -566 83 -14 213 -14 296 0 88 16 417 182 737 374 290 173 673 445 932 660 231 192 492 443 675 650 151 170 181 248 272 700 69 345 131 782 152 1075 4 52 8 109 10 125 11 113 19 445 18 760 -1 348 -18 716 -44 945 -5 47 -15 128 -20 180 -12 99 -34 256 -50 350 -22 130 -52 288 -62 330 -6 25 -16 72 -23 105 -30 141 -76 298 -105 356 -134 265 -433 444 -1040 622 -103 30 -280 74 -335 82 -22 3 -69 12 -105 20 -188 38 -248 46 -665 85 -140 14 -614 18 -810 8z"/>
                                    <path class="account-fill-part account-fill-part--body" pathLength="100" vector-effect="non-scaling-stroke" d="M7545 6913 c-173 -4 -662 -33 -745 -43 -41 -5 -115 -11 -165 -15 -93 -6 -224 -19 -355 -35 -41 -5 -118 -14 -170 -20 -52 -6 -122 -15 -155 -20 -33 -5 -96 -14 -140 -20 -94 -14 -289 -46 -360 -59 -27 -6 -88 -17 -135 -25 -127 -23 -323 -63 -425 -86 -49 -11 -117 -27 -150 -34 -398 -91 -1001 -273 -1350 -409 -208 -81 -348 -138 -429 -176 -23 -11 -88 -41 -146 -67 -385 -175 -847 -455 -1157 -702 -181 -144 -230 -188 -403 -362 -210 -211 -391 -433 -487 -598 -15 -26 -44 -73 -65 -105 -37 -58 -68 -139 -89 -232 -8 -35 -14 -444 -21 -1345 -5 -712 -9 -1336 -10 -1385 -3 -187 90 -378 241 -499 89 -72 186 -121 279 -142 73 -17 413 -18 6892 -18 6479 0 6819 1 6892 18 296 67 524 348 520 641 -1 49 -5 673 -10 1385 -7 901 -13 1310 -21 1345 -21 93 -52 174 -89 232 -21 32 -50 79 -65 105 -96 165 -277 387 -487 598 -173 174 -222 218 -403 362 -310 247 -772 527 -1157 702 -58 26 -123 56 -146 67 -81 38 -221 95 -429 176 -349 136 -952 318 -1350 409 -33 7 -100 23 -150 34 -102 23 -298 63 -425 86 -47 8 -107 19 -135 25 -71 13 -266 45 -360 59 -44 6 -107 15 -140 20 -33 5 -103 14 -155 20 -52 6 -129 15 -170 20 -125 15 -260 29 -350 35 -47 3 -123 10 -170 15 -278 32 -1204 56 -1655 43z"/>
                                </g>
                            </svg>
                        </span>
                    </button>
                </form>

                <div class="profile__line"></div>

                <div class="profile__footer">
                    <span id="footerQuestion">Ранее создавали аккаунт на сайте?</span><br>
                    <span id="link" role="button" tabindex="0">Войдите</span> <span id="footerSuffix">в профиль для продолжения использования.</span>
                </div>
            </div>
        </div>
    `;

    function ensureModalElement() {
        let modal = document.getElementById('authModal');
        if (!modal) {
            const container = document.createElement('div');
            container.innerHTML = MODAL_TEMPLATE.trim();
            modal = container.firstElementChild;
            document.body.appendChild(modal);
        }
        return modal;
    }

    function findAuthTrigger(target) {
        if (!target || typeof target.closest !== 'function') return null;

        const direct = target.closest(
            '[data-auth-trigger], .header__right-button, .header__right-profile, .aside__profile--mobile'
        );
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

    function initAuthModal() {
        const modal = ensureModalElement();
        if (!modal || modal.dataset.authInitialized === 'true') return;
        modal.dataset.authInitialized = 'true';

        const profile = modal.querySelector('.profile');
        const closeBtn = modal.querySelector('.profile__header--img');
        const authForm = modal.querySelector('#authForm');
        const modeLink = modal.querySelector('#link');

        const loginInput = modal.querySelector('#loginInput');
        const passwordInput = modal.querySelector('#passwordInput');
        const confirmField = modal.querySelector('#confirmField');
        const confirmPasswordInput = modal.querySelector('#confirmPasswordInput');

        const showPasswordCheckbox = modal.querySelector('#showPasswordCheckbox');
        const submitBtn = modal.querySelector('#submitBtn');
        const submitBtnText = modal.querySelector('#submitBtnText');
        const footerQuestion = modal.querySelector('#footerQuestion');
        const footerSuffix = modal.querySelector('#footerSuffix');

        let isLoginMode = false;
        let closeTimer = null;
        let pendingResetOnClose = false;
        let lastTriggerEl = null;
        let pointerDownOnCard = false;

        function setAuthMode(loginMode) {
            isLoginMode = Boolean(loginMode);

            profile.classList.toggle('is-login', isLoginMode);
            profile.dataset.mode = isLoginMode ? 'login' : 'register';

            confirmField.classList.toggle('is-hidden', isLoginMode);
            confirmPasswordInput.disabled = isLoginMode;
            passwordInput.autocomplete = isLoginMode ? 'current-password' : 'new-password';

            if (isLoginMode) {
                confirmPasswordInput.closest('.input-box')?.classList.remove('is-error');
            }

            submitBtnText.textContent = isLoginMode ? 'Войти' : 'Создать аккаунт';
            footerQuestion.textContent = isLoginMode
                ? 'Впервые на нашем сайте?'
                : 'Ранее создавали аккаунт на сайте?';
            modeLink.textContent = isLoginMode ? 'Создайте аккаунт' : 'Войдите';
            footerSuffix.textContent = isLoginMode
                ? 'для продолжения использования.'
                : 'в профиль для продолжения использования.';
        }

        function toggleAuthMode() {
            setAuthMode(!isLoginMode);
        }

        function updatePasswordVisibility(isVisible) {
            const type = isVisible ? 'text' : 'password';
            passwordInput.type = type;
            confirmPasswordInput.type = type;
            profile.classList.toggle('is-password-visible', isVisible);
        }

        function clearInputError(input) {
            input?.closest('.input-box')?.classList.remove('is-error');
        }

        function clearAllErrors() {
            [loginInput, passwordInput, confirmPasswordInput].forEach(clearInputError);
        }

        function triggerError(input) {
            const box = input?.closest('.input-box');
            if (!box) return;
            box.classList.remove('is-error');
            void box.offsetWidth;
            box.classList.add('is-error');
        }

        function resetAuthFormState() {
            authForm.reset();
            clearAllErrors();
            showPasswordCheckbox.checked = false;
            updatePasswordVisibility(false);
            setAuthMode(false);
            profile.scrollTop = 0;
        }

        function lockScroll() {
            const scrollbarWidth = Math.max(0, window.innerWidth - document.documentElement.clientWidth);
            document.body.style.setProperty('--auth-scrollbar-comp', `${scrollbarWidth}px`);
            document.documentElement.classList.add('auth-modal-open');
            document.body.classList.add('auth-modal-open');
        }

        function unlockScroll() {
            document.documentElement.classList.remove('auth-modal-open');
            document.body.classList.remove('auth-modal-open');
            document.body.style.removeProperty('--auth-scrollbar-comp');
        }

        function isModalOpen() {
            return modal.classList.contains('is-open');
        }

        function finishClose() {
            if (isModalOpen()) return;
            if (closeTimer) {
                clearTimeout(closeTimer);
                closeTimer = null;
            }
            modal.classList.remove('is-closing');
            modal.setAttribute('hidden', '');
            if (pendingResetOnClose) {
                resetAuthFormState();
                pendingResetOnClose = false;
            }
        }

        function openAuthModal(triggerEl) {
            if (isModalOpen()) return;

            if (closeTimer) {
                clearTimeout(closeTimer);
                closeTimer = null;
            }

            if (pendingResetOnClose) {
                resetAuthFormState();
                pendingResetOnClose = false;
            } else {
                clearAllErrors();
            }

            lastTriggerEl = triggerEl || document.activeElement;
            profile.scrollTop = 0;

            modal.classList.remove('is-closing');
            modal.removeAttribute('hidden');
            modal.setAttribute('aria-hidden', 'false');
            lockScroll();

            // Фиксируем стартовые стили до запуска CSS-перехода
            void modal.offsetWidth;
            modal.classList.add('is-open');

            const isDesktopFinePointer = window.matchMedia('(hover: hover) and (pointer: fine)').matches;
            requestAnimationFrame(() => {
                if (!isModalOpen()) return;
                if (isDesktopFinePointer && loginInput) {
                    loginInput.focus({ preventScroll: true });
                } else if (profile) {
                    profile.focus({ preventScroll: true });
                }
            });
        }

        function closeAuthModal({ resetOnClose = false } = {}) {
            if (!isModalOpen() && modal.hasAttribute('hidden')) return;

            pendingResetOnClose = pendingResetOnClose || resetOnClose;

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
                } catch (_) { }
            }
            lastTriggerEl = null;

            const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
            closeTimer = setTimeout(finishClose, reducedMotion ? 20 : 420);
        }

        function getFocusableElements() {
            return Array.from(
                profile.querySelectorAll(
                    'a[href], button:not(:disabled), input:not(:disabled), [tabindex]:not([tabindex="-1"])'
                )
            ).filter((el) => {
                if (el.closest('.profile__field--confirm.is-hidden')) return false;
                return el.offsetParent !== null || getComputedStyle(el).position === 'fixed';
            });
        }

        // Инициализация стартового режима формы
        setAuthMode(false);
        updatePasswordVisibility(false);

        // Завершение анимации закрытия по transitionend
        profile.addEventListener('transitionend', (event) => {
            if (event.target !== profile || event.propertyName !== 'transform') return;
            if (modal.classList.contains('is-closing') && !isModalOpen()) {
                finishClose();
            }
        });

        // Триггеры открытия на странице (делегирование)
        document.addEventListener('click', (event) => {
            const trigger = findAuthTrigger(event.target);
            if (!trigger) return;
            event.preventDefault();
            event.stopPropagation();
            openAuthModal(trigger);
        });

        // Закрытие: стрелка выхода
        if (closeBtn) {
            closeBtn.addEventListener('click', (event) => {
                event.preventDefault();
                event.stopPropagation();
                closeAuthModal();
            });
            closeBtn.addEventListener('keydown', (event) => {
                if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    closeAuthModal();
                }
            });
        }

        // Закрытие: клик в любое свободное место за пределами .profile (по оверлею)
        modal.addEventListener('pointerdown', (event) => {
            pointerDownOnCard = Boolean(event.target.closest('.profile'));
        });

        modal.addEventListener('click', (event) => {
            const clickedOutside = !event.target.closest('.profile');
            const shouldClose = isModalOpen() && !pointerDownOnCard && clickedOutside;
            pointerDownOnCard = false;
            if (shouldClose) {
                closeAuthModal();
            }
        });

        // Закрытие: клавиша Escape + удержание фокуса внутри модалки (Tab)
        document.addEventListener('keydown', (event) => {
            if (!isModalOpen()) return;

            if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                closeAuthModal();
                return;
            }

            if (event.key === 'Tab') {
                const focusables = getFocusableElements();
                if (focusables.length === 0) return;

                const first = focusables[0];
                const last = focusables[focusables.length - 1];

                if (event.shiftKey && (document.activeElement === first || document.activeElement === profile)) {
                    event.preventDefault();
                    last.focus();
                } else if (!event.shiftKey && document.activeElement === last) {
                    event.preventDefault();
                    first.focus();
                }
            }
        });

        // Переключение режима «Регистрация» <-> «Вход»
        modeLink.addEventListener('click', toggleAuthMode);
        modeLink.addEventListener('keydown', (event) => {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                toggleAuthMode();
            }
        });

        // Переключение видимости пароля (анимация замка)
        showPasswordCheckbox.addEventListener('change', () => {
            updatePasswordVisibility(showPasswordCheckbox.checked);
        });

        // Сброс ошибки поля при вводе
        [loginInput, passwordInput, confirmPasswordInput].forEach((input) => {
            input.addEventListener('input', () => {
                clearInputError(input);
            });
        });

        // Валидация формы и диспатч кастомного события auth:submit
        authForm.addEventListener('submit', (event) => {
            event.preventDefault();
            if (submitBtn.disabled) return;

            let hasError = false;
            const login = loginInput.value.trim();
            const password = passwordInput.value;

            if (!login) {
                triggerError(loginInput);
                hasError = true;
            }

            if (!password) {
                triggerError(passwordInput);
                hasError = true;
            }

            if (!isLoginMode && (!confirmPasswordInput.value || confirmPasswordInput.value !== password)) {
                triggerError(confirmPasswordInput);
                hasError = true;
            }

            if (hasError) return;

            profile.dispatchEvent(new CustomEvent('auth:submit', {
                bubbles: true,
                cancelable: true,
                detail: {
                    mode: isLoginMode ? 'login' : 'register',
                    login,
                    password,
                },
            }));
        });

        window.BochflixAuthModal = {
            open: (mode) => {
                if (mode === 'login') setAuthMode(true);
                else if (mode === 'register') setAuthMode(false);
                openAuthModal();
            },
            close: () => closeAuthModal(),
            setMode: (mode) => setAuthMode(mode === 'login'),
            reset: resetAuthFormState,
        };
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initAuthModal);
    } else {
        initAuthModal();
    }
})();

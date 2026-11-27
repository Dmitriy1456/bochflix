/**
 * ============================================================================
 * BOCHFLIX — DYNAMIC ANIMATED EPISODE NUMBERS (dynamic-font.js)
 * ============================================================================
 * Полностью изолированный модуль:
 * - Отслеживает появление карточек .main__episode-card в #series-episodes-section
 *   через MutationObserver (без изменения information.js).
 * - Строит для каждой цифры:
 *   1) HTML-слой .df-digit-glass с backdrop-filter: blur(...), обрезанный через
 *      CSS mask-image строго по контуру самой цифры (без плашек вокруг);
 *   2) SVG-слой с белой прорисовкой, вспышкой, полым белым бордером (через
 *      SVG <mask>) и слоем повторной прорисовки контура при наведении.
 */

(function () {
    'use strict';

    const SVG_NS = 'http://www.w3.org/2000/svg';
    let maskUidCounter = 0;

    // Точные SVG-контуры цифр 0–9 из заготовки dinamic_font.html (viewBox="0 0 180 120")
    const DIGIT_PATHS = {
        '0': 'M 103.6 16 C 138.4 16, 157.9 34.5, 150 60 C 142.1 85.5, 111.2 104, 76.4 104 C 41.6 104, 22.1 85.5, 30 60 C 37.9 34.5, 68.8 16, 103.6 16',
        '1': 'M 76 18 L 114 18 L 88 102 L 32 102 L 146 102',
        '2': 'M 40 44 C 43 23, 72 16, 104 16 C 138 16, 156 26, 152 44 C 148 62, 118 71, 78 80 C 48 87, 34 92, 26 102 L 150 102',
        '3': 'M 44 18 L 148 18 L 74 52 C 112 46, 154 54, 150 75 C 146 95, 116 104, 82 104 C 46 104, 28 92, 30 74',
        '4': 'M 60 18 L 44 68 L 148 68 L 128 68 L 144 18 L 117.1 102',
        '5': 'M 142 18 L 64 18 L 52.5 55 C 74 47, 102 45, 120 48 C 146 52, 156 64, 150 79 C 144 96, 116 104, 82 104 C 46 104, 28 92, 30 74',
        '6': 'M 116 17 C 72 18, 38 35, 29 64 C 21 89, 46 104, 86 104 C 126 104, 154 90, 152 72 C 150 55, 124 49, 92 50 C 58 51, 36 58, 29 70',
        '7': 'M 42 18 L 152 18 C 122 40, 76 58, 62 102',
        '8': 'M 105 16 C 72 16, 54 25, 56 38 C 58 49, 75 54, 92 55 C 126 57, 152 66, 148 81 C 144 97, 118 104, 84 104 C 46 104, 26 93, 30 78 C 34 62, 62 56, 92 55 C 122 54, 146 46, 146 33 C 146 21, 130 16, 105 16',
        '9': 'M 150 47 C 138 62, 114 70, 84 70 C 46 70, 26 59, 30 43 C 34 26, 62 16, 100 16 C 136 16, 156 28, 150 47 C 145 64, 128 84, 104 103',
    };

    const GLASS_MASK_CACHE = {};

    /**
     * Формирует SVG data-URI маску для CSS mask-image, чтобы backdrop-filter: blur()
     * размывал фон строго внутри контура самой цифры.
     */
    function getGlassMaskUrl(digitChar) {
        if (GLASS_MASK_CACHE[digitChar]) {
            return GLASS_MASK_CACHE[digitChar];
        }
        const pathData = DIGIT_PATHS[digitChar];
        if (!pathData) return '';

        const svgStr =
            `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 120">` +
            `<path d="${pathData}" fill="none" stroke="white" stroke-width="18" ` +
            `stroke-linecap="butt" stroke-linejoin="miter" stroke-miterlimit="2.4"/>` +
            `</svg>`;
        const url = `url("data:image/svg+xml,${encodeURIComponent(svgStr)}")`;
        GLASS_MASK_CACHE[digitChar] = url;
        return url;
    }

    /**
     * Создаёт SVG <mask>, вырезающую внутреннюю часть толстой линии (14.4),
     * чтобы от stroke остался только тонкий полый контур (бордер) по краю стекла.
     */
    function createHollowBorderMask(maskId, pathData, innerWidth) {
        const mask = document.createElementNS(SVG_NS, 'mask');
        mask.setAttribute('id', maskId);
        mask.setAttribute('maskUnits', 'userSpaceOnUse');
        mask.setAttribute('x', '-20');
        mask.setAttribute('y', '-20');
        mask.setAttribute('width', '220');
        mask.setAttribute('height', '160');

        const bg = document.createElementNS(SVG_NS, 'rect');
        bg.setAttribute('x', '-20');
        bg.setAttribute('y', '-20');
        bg.setAttribute('width', '220');
        bg.setAttribute('height', '160');
        bg.setAttribute('fill', 'white');

        const cutout = document.createElementNS(SVG_NS, 'path');
        cutout.setAttribute('d', pathData);
        cutout.setAttribute('fill', 'none');
        cutout.setAttribute('stroke', 'black');
        cutout.setAttribute('stroke-width', String(innerWidth));
        cutout.setAttribute('stroke-linecap', 'butt');
        cutout.setAttribute('stroke-linejoin', 'miter');
        cutout.setAttribute('stroke-miterlimit', '2.4');

        mask.appendChild(bg);
        mask.appendChild(cutout);
        return mask;
    }

    /**
     * Создаёт одну цифру: слой матового стекла (.df-digit-glass) + SVG-контуры.
     */
    function createDigitElement(digitChar) {
        const pathData = DIGIT_PATHS[digitChar];
        if (!pathData) return null;

        const item = document.createElement('div');
        item.className = `df-digit-item df-digit-${digitChar}`;

        // 1. Слой матового стекла, строго обрезанный по форме цифры
        const glass = document.createElement('div');
        glass.className = 'df-digit-glass';
        const maskUrl = getGlassMaskUrl(digitChar);
        glass.style.maskImage = maskUrl;
        glass.style.webkitMaskImage = maskUrl;

        // 2. SVG-слой с прорисовкой, полым бордером и hover-перерисовкой
        const svg = document.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('class', 'df-digit-svg');
        svg.setAttribute('viewBox', '0 0 180 120');
        svg.setAttribute('role', 'img');
        svg.setAttribute('aria-label', digitChar);

        const defs = document.createElementNS(SVG_NS, 'defs');
        const maskId = `df-ring-mask-${++maskUidCounter}`;
        defs.appendChild(createHollowBorderMask(maskId, pathData, 14.6));
        svg.appendChild(defs);

        // Слой начальной белой прорисовки и вспышки
        const drawPath = document.createElementNS(SVG_NS, 'path');
        drawPath.setAttribute('class', 'df-digit-path df-digit-path--draw');
        drawPath.setAttribute('pathLength', '1000');
        drawPath.setAttribute('d', pathData);

        // Слой постоянного тонкого белого бордера вокруг матового стекла
        const borderPath = document.createElementNS(SVG_NS, 'path');
        borderPath.setAttribute('class', 'df-digit-path df-digit-path--border');
        borderPath.setAttribute('pathLength', '1000');
        borderPath.setAttribute('d', pathData);
        borderPath.setAttribute('mask', `url(#${maskId})`);

        // Слой повторной объёмной прорисовки контура при наведении на карточку
        const hoverPath = document.createElementNS(SVG_NS, 'path');
        hoverPath.setAttribute('class', 'df-digit-path df-digit-path--hover');
        hoverPath.setAttribute('pathLength', '1000');
        hoverPath.setAttribute('d', pathData);
        hoverPath.setAttribute('mask', `url(#${maskId})`);

        drawPath.addEventListener('animationend', () => {
            item.classList.add('is-settled');
        });

        svg.appendChild(drawPath);
        svg.appendChild(borderPath);
        svg.appendChild(hoverPath);

        item.appendChild(glass);
        item.appendChild(svg);
        return item;
    }

    /**
     * Создаёт контейнер номера серии (поддерживает 1, 2, ..., 10, 11 и т.д.).
     */
    function createNumberContainer(episodeNumber) {
        const digits = String(episodeNumber).replace(/\D/g, '').split('');
        if (digits.length === 0) return null;

        const numberWrap = document.createElement('div');
        numberWrap.className = 'df-episode-number';
        if (digits.length > 1) {
            numberWrap.classList.add('df-episode-number--multi');
        }
        numberWrap.setAttribute('aria-hidden', 'true');

        digits.forEach((ch) => {
            const glyph = createDigitElement(ch);
            if (glyph) numberWrap.appendChild(glyph);
        });

        return numberWrap;
    }

    /**
     * Запускает каскадную анимацию прорисовки цифр в треке.
     */
    function triggerTrackAnimation(track) {
        if (!track || track.dataset.dfAnimated === 'true') return;
        track.dataset.dfAnimated = 'true';

        const digitItems = Array.from(track.querySelectorAll('.df-digit-item'));
        if (digitItems.length === 0) return;

        digitItems.forEach((el) => {
            el.classList.remove('is-animating', 'is-settled');
        });
        void track.offsetWidth;

        digitItems.forEach((el, idx) => {
            el.style.setProperty('--df-delay', `calc(var(--df-stagger-step) * ${idx})`);
            el.classList.add('is-animating');
        });
    }

    let visibilityObserver = null;

    function getVisibilityObserver() {
        if (visibilityObserver || typeof IntersectionObserver === 'undefined') {
            return visibilityObserver;
        }
        visibilityObserver = new IntersectionObserver(
            (entries, observer) => {
                entries.forEach((entry) => {
                    if (entry.isIntersecting) {
                        triggerTrackAnimation(entry.target);
                        observer.unobserve(entry.target);
                    }
                });
            },
            { threshold: 0.12 }
        );
        return visibilityObserver;
    }

    /**
     * Встраивает анимированные номера прямо в левый угол .main__episode-preview.
     */
    function enhanceEpisodesSection(section) {
        if (!section) return;

        const tracks = section.querySelectorAll('.main__episodes-track');
        if (tracks.length === 0) return;

        tracks.forEach((track) => {
            const cards = Array.from(track.querySelectorAll('.main__episode-card'));
            let addedAny = false;

            cards.forEach((card, index) => {
                const preview = card.querySelector('.main__episode-preview');
                if (!preview || preview.querySelector('.df-episode-number')) {
                    return;
                }

                const epRaw = card.getAttribute('data-episode');
                const epNum = epRaw && /^\d+$/.test(epRaw.trim()) ? Number(epRaw.trim()) : index + 1;
                const numberEl = createNumberContainer(epNum);
                if (!numberEl) return;

                card.dataset.dfEnhanced = 'true';
                preview.appendChild(numberEl);
                addedAny = true;
            });

            if (addedAny || track.dataset.dfAnimated !== 'true') {
                const observer = getVisibilityObserver();
                if (observer) {
                    observer.observe(track);
                } else {
                    triggerTrackAnimation(track);
                }
            }
        });
    }

    function initDynamicFont() {
        const episodesSection = document.getElementById('series-episodes-section');
        if (!episodesSection) return;

        enhanceEpisodesSection(episodesSection);

        const mutationObserver = new MutationObserver(() => {
            enhanceEpisodesSection(episodesSection);
        });

        mutationObserver.observe(episodesSection, {
            childList: true,
            subtree: true,
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initDynamicFont);
    } else {
        initDynamicFont();
    }
})();

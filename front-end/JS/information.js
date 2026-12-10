/**
 * ==============================================================================
 * BOCHFLIX — INFORMATION PAGE SCRIPT (information.js)
 * ==============================================================================
 * 
 * Логика страницы детальной информации о фильме (information.html):
 * 1. Извлечение ID или PNR фильма из параметров строки запроса (?id=... или ?pnr=...).
 * 2. Асинхронная загрузка данных фильма из базы через API (/api/movies/{id|pnr}).
 * 3. Наполнение DOM: динамический баннер (приоритет 16:9 формата), логотип или
 *    текстовое название акцентным шрифтом, плашки метаданных (рейтинг, год,
 *    длительность, качество), описание, жанры и развернутый сюжет.
 * 4. Плавное скрытие и появление Header при скролле (единый стиль с главной страницей).
 * 5. Прямая работа кнопки «Смотреть» (мгновенный переход к видеофайлу).
 * 6. Воспроизведение трейлера во встроенном модальном окне при нажатии на «Трейлер».
 * 7. Навигация назад (стрелки), логотип (на главную) и сохранение в избранное.
 * 8. Отображение адаптивного экрана ошибки при потере соединения с сервером / интернетом.
 */

(function () {
    'use strict';

    // ==========================================================================
    // 1. КОНФИГУРАЦИЯ И СЕТЕВЫЕ УТИЛИТЫ
    // ==========================================================================

    const CONFIG = {
        DEFAULT_BANNER: '../IMAGES/error_items/error_items-img/bochflix-test-img.webp',
        DEFAULT_POSTER: '../IMAGES/error_items/error_items-img/bochflix-test-img-2.jpg',
    };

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
        if (/^(https?:)?\/\//i.test(url) || url.startsWith('data:') || url.startsWith('..')) {
            return url;
        }
        const cleanPath = url.startsWith('/') ? url : `/${url}`;
        const base = getApiBaseUrl();
        if (!base) {
            return cleanPath;
        }
        return `${base}${cleanPath}`;
    }

    /**
     * Формирует URL для страницы видеопроигрывателя movie.html (фильмы, серии сериалов и трейлеры).
     */
    function buildPlayerUrl(movie, { season = null, episode = null, startSec = null, isTrailer = false } = {}) {
        const ident = movie && (movie.id || movie.pnr);
        if (!ident) {
            return (movie && movie.movie_page_url && movie.movie_page_url.endsWith('.mp4'))
                ? resolveUrl(movie.movie_page_url)
                : resolveUrl(`/movie/video/${movie ? movie.pnr : ''}.mp4`);
        }
        const params = new URLSearchParams();
        params.set('id', String(ident));
        if (isTrailer) {
            params.set('type', 'trailer');
        } else {
            if (season !== null && season !== undefined && episode !== null && episode !== undefined) {
                params.set('season', String(season));
                params.set('episode', String(episode));
            }
            const tSec = Math.floor(Number(startSec));
            if (Number.isFinite(tSec) && tSec > 0) {
                params.set('t', String(tSec));
            }
        }
        return `movie.html?${params.toString()}`;
    }

    function getFirstSeriesEpisode(movie) {
        if (!movie || typeof movie !== 'object') return null;
        const list = [];
        if (Array.isArray(movie.episodes)) {
            movie.episodes.forEach((ep) => {
                if (!ep) return;
                const season = Number(ep.season) || 1;
                const episode = Number(ep.episode);
                if (Number.isInteger(season) && season >= 1 && Number.isInteger(episode) && episode >= 1) {
                    list.push({ season, episode });
                }
            });
        }
        if (Array.isArray(movie.seasons)) {
            movie.seasons.forEach((sg) => {
                if (!sg || !Array.isArray(sg.episodes)) return;
                sg.episodes.forEach((ep) => {
                    if (!ep) return;
                    const season = Number(ep.season || sg.season) || 1;
                    const episode = Number(ep.episode);
                    if (Number.isInteger(season) && season >= 1 && Number.isInteger(episode) && episode >= 1) {
                        list.push({ season, episode });
                    }
                });
            });
        }
        if (list.length === 0) return null;
        list.sort((a, b) => (a.season - b.season) || (a.episode - b.episode));
        return list[0];
    }

    function findLastUnfinishedEpisode(progressData, movie) {
        if (!progressData || typeof progressData !== 'object') return null;

        const epKeys = new Set();
        if (movie && Array.isArray(movie.episodes)) {
            movie.episodes.forEach((ep) => {
                if (!ep) return;
                epKeys.add(`${Number(ep.season) || 1}:${Number(ep.episode)}`);
            });
        }
        if (movie && Array.isArray(movie.seasons)) {
            movie.seasons.forEach((sg) => {
                if (!sg || !Array.isArray(sg.episodes)) return;
                sg.episodes.forEach((ep) => {
                    if (!ep) return;
                    epKeys.add(`${Number(ep.season || sg.season) || 1}:${Number(ep.episode)}`);
                });
            });
        }

        const rawList = (Array.isArray(progressData.episodes) && progressData.episodes.length > 0)
            ? progressData.episodes
            : [progressData];

        const candidates = [];
        for (const row of rawList) {
            if (!row || row.finished !== false) continue;
            const season = Number(row.season);
            const episode = Number(row.episode);
            const pos = Math.floor(Number(row.position));
            if (!Number.isInteger(season) || season < 1 || !Number.isInteger(episode) || episode < 1) {
                continue;
            }
            if (!Number.isFinite(pos) || pos <= 0) {
                continue;
            }
            if (epKeys.size > 0 && !epKeys.has(`${season}:${episode}`)) {
                continue;
            }
            candidates.push({
                season,
                episode,
                position: pos,
                updated_at: row.updated_at || null,
            });
        }

        if (candidates.length === 0) return null;
        candidates.sort((a, b) => {
            const tsCmp = String(b.updated_at || '').localeCompare(String(a.updated_at || ''));
            if (tsCmp !== 0) return tsCmp;
            if (b.season !== a.season) return b.season - a.season;
            return b.episode - a.episode;
        });
        return candidates[0];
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

    // ==========================================================================
    // 2. ОБРАБОТКА ОШИБОК: ПЕРЕНАПРАВЛЕНИЕ НА ГЛАВНУЮ С ОШИБКОЙ 404
    // ==========================================================================

    function redirectToHome404() {
        try {
            sessionStorage.setItem('bochflix_show_404', 'true');
        } catch (_) { }
        window.location.href = 'index.html?error=404';
    }

    // ==========================================================================
    // 3. ПОВЕДЕНИЕ ШАПКИ (HEADER) ПРИ СКРОЛЛЕ
    // ==========================================================================

    function setupHeaderScroll() {
        const header = document.querySelector('.header');
        if (!header) return;

        const HEADER_H = 80;
        let lastY = 0;

        const getY = () => Math.max(
            window.scrollY,
            document.scrollingElement ? document.scrollingElement.scrollTop : 0,
            document.body.scrollTop,
            0
        );

        const setHidden = (hide) => {
            if (header.classList.contains('header--hidden') === hide) return;
            header.style.transitionDelay = '0s';
            header.classList.toggle('header--hidden', hide);
        };

        header.addEventListener('transitionend', () => {
            header.style.transitionDelay = '';
        });

        window.addEventListener('scroll', () => {
            const y = getY();

            if (y <= HEADER_H) setHidden(false);
            else if (y > lastY) setHidden(true);
            else if (y < lastY) setHidden(false);

            lastY = y;
        }, { passive: true, capture: true });
    }

    // ==========================================================================
    // 4. ПОЛУЧЕНИЕ ИДЕНТИФИКАТОРА ФИЛЬМА И ЗАГРУЗКА ДАННЫХ
    // ==========================================================================

    function getMovieIdentifier() {
        const params = new URLSearchParams(window.location.search);
        return params.get('id') || params.get('pnr') || params.get('movie_id') || null;
    }

    async function fetchMovieDetails(identifier) {
        const baseUrl = getApiBaseUrl();

        // 1. Если передан конкретный ID или PNR фильма
        if (identifier) {
            const response = await fetch(`${baseUrl}/api/movies/${encodeURIComponent(identifier)}`, {
                headers: { 'Accept': 'application/json' },
            });

            // Если от сервера приходит ответ 400-й серии (включая 404 Not Found)
            if (response.status >= 400 && response.status < 500) {
                console.warn(`[Information] Ответ сервера 400-й серии: HTTP ${response.status}`);
                const err = new Error(`HTTP_${response.status}`);
                err.status = response.status;
                throw err;
            }

            if (!response.ok) {
                const err = new Error(`HTTP_${response.status}`);
                err.status = response.status;
                throw err;
            }

            return await response.json();
        }

        // 2. Если идентификатор не передан — пробуем загрузить первый фильм из каталога
        const listRes = await fetch(`${baseUrl}/api/movies?limit=1`, {
            headers: { 'Accept': 'application/json' },
        });

        if (listRes.status >= 400 && listRes.status < 500) {
            console.warn(`[Information] Fallback запрос вернул ответ 400-й серии: HTTP ${listRes.status}`);
            const err = new Error(`HTTP_${listRes.status}`);
            err.status = listRes.status;
            throw err;
        }

        if (!listRes.ok) {
            const err = new Error(`HTTP_${listRes.status}`);
            err.status = listRes.status;
            throw err;
        }

        const list = await listRes.json();
        if (Array.isArray(list) && list.length > 0) {
            return list[0];
        }

        // Если список пуст — фиксируем ошибку 404
        const notFoundErr = new Error('HTTP_404');
        notFoundErr.status = 404;
        throw notFoundErr;
    }

    // ==========================================================================
    // 5. РЕНДЕРИНГ ДАННЫХ В DOM
    // ==========================================================================

    function renderMovie(movie) {
        if (!movie) return;

        // 1. Обновляем заголовок вкладки браузера
        document.title = `${movie.title} — BOCHFLIX`;

        // 2. Фоновое изображение главного баннера (.main__top)
        // Только для мобильных устройств (<= 767px) отображаем постер 6:5 (banner_mobile_url, mobile_poster),
        // для экранов больше 767px — постер 16:9 (banner_desktop_url, banner, backdrop)
        const mainTop = document.querySelector('.main__top');
        if (mainTop) {
            // Кадр/баннер формата 6:5 (мобильный)
            const image6x5 = [
                movie.banner_mobile_url,
                movie.mobile_poster
            ].find(url => typeof url === 'string' && url.trim() !== '' && url !== 'null' && url !== 'undefined');

            // Кадр/баннер формата 16:9 (десктопный)
            const image16x9 = [
                movie.banner_desktop_url,
                movie.banner,
                movie.backdrop_16_9,
                movie.backdrop_url,
                movie.backdrop,
                movie.horizontal_poster,
                movie.wide_poster
            ].find(url => typeof url === 'string' && url.trim() !== '' && url !== 'null' && url !== 'undefined');

            // Запасной вариант (fallback) картинок другого формата, привязанных к фильму
            const fallbackOther = [
                movie.poster_url,
                movie.poster,
                movie.image_url,
                movie.image,
                movie.thumbnail,
                movie.thumbnail_url
            ].find(url => typeof url === 'string' && url.trim() !== '' && url !== 'null' && url !== 'undefined');

            const url6x5 = image6x5 ? resolveUrl(image6x5.trim()) : null;
            const url16x9 = image16x9 ? resolveUrl(image16x9.trim()) : null;
            const fallbackUrl = fallbackOther ? resolveUrl(fallbackOther.trim()) : CONFIG.DEFAULT_BANNER;

            // Очищаем предыдущие слушатели при повторном вызове
            if (typeof mainTop._bochflixBannerCleanup === 'function') {
                mainTop._bochflixBannerCleanup();
            }

            const mql = window.matchMedia('(max-width: 767px)');
            let activeUrl = null;

            function applyBanner() {
                const isMobile = window.innerWidth <= 767;
                // На мобильных (<= 767px): приоритет 6:5 -> fallback 16:9 -> fallback любой другой
                // На десктопе (> 767px): приоритет 16:9 -> fallback 6:5 -> fallback любой другой
                const targetUrl = isMobile
                    ? (url6x5 || url16x9 || fallbackUrl)
                    : (url16x9 || url6x5 || fallbackUrl);

                if (targetUrl && targetUrl !== activeUrl) {
                    activeUrl = targetUrl;
                    mainTop.style.backgroundImage = `url("${targetUrl}")`;

                    // Проверяем доступность выбранного изображения, при ошибке переключаемся на альтернативу
                    const testImg = new Image();
                    testImg.onerror = function () {
                        console.warn('[Information] Выбранное фоновое изображение недоступно, переключаемся на fallback:', targetUrl);
                        const altUrl = isMobile
                            ? (url16x9 || fallbackUrl)
                            : (url6x5 || fallbackUrl);
                        if (altUrl && altUrl !== targetUrl) {
                            activeUrl = altUrl;
                            mainTop.style.backgroundImage = `url("${altUrl}")`;
                        }
                    };
                    testImg.src = targetUrl;
                }
            }

            applyBanner();

            const onViewportChange = () => applyBanner();
            if (typeof mql.addEventListener === 'function') {
                mql.addEventListener('change', onViewportChange);
            } else if (typeof mql.addListener === 'function') {
                mql.addListener(onViewportChange);
            }
            window.addEventListener('resize', onViewportChange, { passive: true });

            mainTop._bochflixBannerCleanup = function () {
                if (typeof mql.removeEventListener === 'function') {
                    mql.removeEventListener('change', onViewportChange);
                } else if (typeof mql.removeListener === 'function') {
                    mql.removeListener(onViewportChange);
                }
                window.removeEventListener('resize', onViewportChange);
            };
        }

        // 3. Логотип или заголовок фильма (.main__top-data--logo)
        const logoContainer = document.querySelector('.main__top-data--logo');
        if (logoContainer) {
            const hasLogo = movie.logo_url &&
                typeof movie.logo_url === 'string' &&
                movie.logo_url.trim() !== '' &&
                movie.logo_url.trim() !== 'null' &&
                movie.logo_url.trim() !== 'undefined';

            if (hasLogo) {
                const logoImg = document.createElement('img');
                logoImg.src = resolveUrl(movie.logo_url.trim());
                logoImg.alt = movie.title || 'Логотип фильма';
                logoImg.className = 'main__top-data--logo-img';

                // Если изображение логотипа не загрузилось (битый URL или 404) — fallback на текстовое название
                logoImg.onerror = function () {
                    console.warn('[Information] Не удалось загрузить картинку логотипа. Выводим текст названия.');
                    this.remove();
                    if (!logoContainer.querySelector('.main__top-data--logo-text')) {
                        const textTitle = document.createElement('div');
                        textTitle.className = 'main__top-data--logo-text';
                        textTitle.textContent = movie.title || '';
                        logoContainer.appendChild(textTitle);
                    }
                };

                logoContainer.replaceChildren(logoImg);
            } else {
                // Логотипа нет — выводим текстом название фильма акцентным шрифтом Namu
                const textTitle = document.createElement('div');
                textTitle.className = 'main__top-data--logo-text';
                textTitle.textContent = movie.title || '';
                logoContainer.replaceChildren(textTitle);
            }
        }

        // 4. Метаданные (рейтинг, год, длительность, качество)
        const ratingNum = movie.rating != null ? Number(movie.rating) : 10.0;
        const ratingStr = Number.isFinite(ratingNum) ? ratingNum.toFixed(1) : '10.0';
        const ratingToneClass =
            !Number.isFinite(ratingNum) || ratingNum >= 7.0
                ? 'rating--high'
                : ratingNum >= 5.0
                    ? 'rating--medium'
                    : 'rating--low';
        const createImdbLogoSvg = () => {
            const svgNs = 'http://www.w3.org/2000/svg';
            const svg = document.createElementNS(svgNs, 'svg');
            svg.setAttribute('viewBox', '0 0 56 22');
            svg.setAttribute('class', 'rating-source-logo');
            svg.setAttribute('aria-hidden', 'true');

            const textEl = document.createElementNS(svgNs, 'text');
            textEl.setAttribute('x', '28');
            textEl.setAttribute('y', '11.5');
            textEl.setAttribute('text-anchor', 'middle');
            textEl.setAttribute('dominant-baseline', 'central');
            textEl.setAttribute('fill', 'currentColor');
            textEl.setAttribute('font-family', "Impact, 'Arial Black', 'Helvetica Neue', Arial, sans-serif");
            textEl.setAttribute('font-size', '20');
            textEl.setAttribute('font-weight', '900');
            textEl.setAttribute('letter-spacing', '-0.4');
            textEl.textContent = 'IMDb';

            svg.appendChild(textEl);
            return svg;
        };
        const renderRatingPill = (el) => {
            if (!el) return;
            el.classList.remove('rating--high', 'rating--medium', 'rating--low');
            el.classList.add(ratingToneClass);
            el.setAttribute('title', 'Рейтинг IMDb');

            const scoreSpan = document.createElement('span');
            scoreSpan.className = 'rating-value';
            scoreSpan.textContent = ratingStr;
            el.replaceChildren(createImdbLogoSvg(), scoreSpan);
        };
        const yearStr = movie.year ? String(movie.year) : '2024';
        const durationStr = movie.duration || '2 ч';
        const qualityStr = movie.quality || 'FHD';

        // Десктопные плашки
        const dRating = document.querySelector('.main__top-data--info .main__info--rating');
        const dYear = document.querySelector('.main__top-data--info .main__info--year');
        const dDuration = document.querySelector('.main__top-data--info .main__info--duration');
        const dQuality = document.querySelector('.main__top-data--info .main__info--quality');
        renderRatingPill(dRating);
        if (dYear) dYear.textContent = yearStr;
        if (dDuration) dDuration.textContent = durationStr;
        if (dQuality) dQuality.textContent = qualityStr;

        // Мобильные плашки
        const mRating = document.querySelector('.main__data--mobile .main__info--rating');
        const mYear = document.querySelector('.main__data--mobile .main__info--year');
        const mDuration = document.querySelector('.main__data--mobile .main__info--duration');
        const mQuality = document.querySelector('.main__data--mobile .main__info--quality');
        renderRatingPill(mRating);
        if (mYear) mYear.textContent = yearStr;
        if (mDuration) mDuration.textContent = durationStr;
        if (mQuality) mQuality.textContent = qualityStr;

        // 5. Краткое описание в шапке баннера
        const topDesc = document.querySelector('.main__top-data--description');
        if (topDesc) {
            topDesc.textContent = movie.description || '';
        }

        // 6. Блок подробной информации внизу (.main__description)
        const isSeries = Boolean(movie.is_series);
        const typeBadge = document.getElementById('info-type-badge');
        if (typeBadge) {
            typeBadge.textContent = isSeries ? 'О сериале' : 'О фильме';
        }

        const descItems = document.querySelectorAll('.main__description--item');
        // Описание
        if (descItems[0]) {
            const descText = descItems[0].querySelector('.main__description--text');
            if (descText) descText.textContent = movie.description || 'Описание отсутствует.';
        }

        function formatGenreCount(count) {
            const mod10 = count % 10;
            const mod100 = count % 100;
            if (mod10 === 1 && mod100 !== 11) return `${count} жанр`;
            if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return `${count} жанра`;
            return `${count} жанров`;
        }

        function createGenrePill(label, href) {
            const a = document.createElement('a');
            a.href = href;
            a.className = 'main__description--genre-link info-genre-pill';

            const text = document.createElement('span');
            text.className = 'info-genre-pill__label';
            text.textContent = label;

            const arrow = document.createElement('span');
            arrow.className = 'info-genre-pill__arrow';
            arrow.setAttribute('aria-hidden', 'true');
            arrow.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.7" stroke-linecap="round" stroke-linejoin="round"><line x1="4.5" y1="12" x2="19.5" y2="12"></line><polyline points="12.5 5 19.5 12 12.5 19"></polyline></svg>';

            a.append(text, arrow);
            a.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                window.location.href = href;
            });
            return a;
        }

        // Жанры (кликабельные плашки в стиле Kino ID)
        if (descItems[1]) {
            const genresText = descItems[1].querySelector('.main__description--text');
            if (genresText) {
                genresText.replaceChildren();
                const categoryList = Array.isArray(movie.categories) && movie.categories.length > 0
                    ? movie.categories
                    : (Array.isArray(movie.category_names) ? movie.category_names.map(name => ({ name, title: name, slug: name })) : []);

                const genreItems = [];
                if (categoryList.length > 0) {
                    categoryList.forEach((catItem) => {
                        const name = typeof catItem === 'string' ? catItem : (catItem.title || catItem.name);
                        const slugOrId = typeof catItem === 'string' ? catItem : (catItem.slug || catItem.id || name);
                        if (name) {
                            genreItems.push({
                                label: name,
                                href: `catalog.html?genre=${encodeURIComponent(slugOrId)}`,
                            });
                        }
                    });
                } else if (movie.categories_str) {
                    movie.categories_str
                        .split(',')
                        .map(s => s.trim())
                        .filter(Boolean)
                        .forEach((rawItem) => {
                            genreItems.push({
                                label: rawItem,
                                href: `catalog.html?genre=${encodeURIComponent(rawItem)}`,
                            });
                        });
                }

                if (genreItems.length === 0) {
                    genreItems.push({
                        label: isSeries ? 'Сериалы' : 'Фильмы',
                        href: 'catalog.html',
                    });
                }

                genreItems.forEach(({ label, href }) => {
                    genresText.appendChild(createGenrePill(label, href));
                });

                const genresCountBadge = document.getElementById('info-genres-count');
                if (genresCountBadge) {
                    genresCountBadge.textContent = formatGenreCount(genreItems.length);
                }
            }
        }

        // Сюжет (#plot-text) с аккуратным разбиением на абзацы и подзаголовки
        const plotEl = document.querySelector('#plot-text .main__description--text');
        if (plotEl) {
            const rawPlot = movie.plot || movie.description || (
                isSeries ? 'Сюжет сериала скоро будет дополнен.' : 'Сюжет фильма скоро будет дополнен.'
            );
            const lines = String(rawPlot)
                .split(/\r?\n/)
                .map(line => line.trim())
                .filter(Boolean);

            const fragment = document.createDocumentFragment();
            lines.forEach((line, idx) => {
                const isSubheading =
                    idx + 1 < lines.length &&
                    line.length <= 65 &&
                    !/[.!?,:;…»"']$/.test(line) &&
                    lines[idx + 1].length > line.length;

                const el = document.createElement(isSubheading ? 'h3' : 'p');
                el.className = isSubheading ? 'info-plot__subheading' : 'info-plot__paragraph';
                el.textContent = line;
                fragment.appendChild(el);
            });
            plotEl.replaceChildren(fragment);
        }

        // 7. Настройка кнопок «Смотреть» и блока серий для сериалов
        const mainEl = document.querySelector('.main');
        const watchDesktop = document.querySelector('.main__top-btn--watch');
        const watchMobile = document.querySelector('.main__top--mobile-play');

        if (isSeries) {
            if (mainEl) {
                mainEl.classList.add('is-series-page');
                mainEl.classList.remove('has-series-resume');
            }
            if (watchDesktop) watchDesktop.style.display = '';
            if (watchMobile) watchMobile.style.display = '';
            renderSeriesEpisodes(movie);
            setupSeriesResumeButton(movie);
        } else {
            if (mainEl) {
                mainEl.classList.remove('is-series-page');
                mainEl.classList.remove('has-series-resume');
            }
            const episodesSection = document.getElementById('series-episodes-section');
            if (episodesSection) {
                episodesSection.style.display = 'none';
                episodesSection.innerHTML = '';
            }

            const videoPlayUrl = buildPlayerUrl(movie);

            function onWatchClick(e) {
                e.preventDefault();
                e.stopPropagation();
                window.location.href = videoPlayUrl;
            }

            if (watchDesktop) watchDesktop.addEventListener('click', onWatchClick);
            if (watchMobile) watchMobile.addEventListener('click', onWatchClick);
        }

        // 8. Настройка кнопок «Трейлер»
        const trailerUrl = movie.trailer || movie.trailer_url ? resolveUrl(movie.trailer || movie.trailer_url) : null;
        const trailerDesktop = document.querySelector('.main__top-btn--trailer');
        const trailerMobile = document.querySelector('.main__top--mobile-trailer');

        function onTrailerClick(e) {
            e.preventDefault();
            e.stopPropagation();
            if (trailerUrl) {
                const isExternalEmbed = /youtube\.com|youtu\.be|vimeo\.com/i.test(trailerUrl);
                if (isExternalEmbed) {
                    openTrailerModal(trailerUrl, movie.title);
                } else {
                    window.location.href = buildPlayerUrl(movie, { isTrailer: true });
                }
            } else {
                alert('Трейлер для данного фильма пока не загружен.');
            }
        }

        if (trailerDesktop) trailerDesktop.addEventListener('click', onTrailerClick);
        if (trailerMobile) trailerMobile.addEventListener('click', onTrailerClick);

        // 9. Настройка кнопок «Избранное»
        setupFavorites(movie);
    }

    // ==========================================================================
    // 5.1. РЕНДЕРИНГ СЕЗОНОВ И СЕРИЙ СЕРИАЛА
    // ==========================================================================

    const SEASON_ORDINALS = [
        '', 'Первый', 'Второй', 'Третий', 'Четвёртый', 'Пятый',
        'Шестой', 'Седьмой', 'Восьмой', 'Девятый', 'Десятый',
        'Одиннадцатый', 'Двенадцатый', 'Тринадцатый', 'Четырнадцатый', 'Пятнадцатый'
    ];

    function formatSeasonHeading(seasonNum) {
        const n = Number(seasonNum);
        if (n >= 1 && n < SEASON_ORDINALS.length) {
            return `${SEASON_ORDINALS[n]} сезон`;
        }
        return `${n} сезон`;
    }

    function enableEpisodesTrackDrag(track) {
        if (!track || track.dataset.dragEnabled) return;
        track.dataset.dragEnabled = 'true';
        track.setAttribute('tabindex', '0');

        let isDown = false;
        let hasDragged = false;
        let startX = 0;
        let scrollLeft = 0;

        const setCardsDragging = (isDragging) => {
            track.querySelectorAll('.main__episode-card').forEach((card) => {
                card.classList.toggle('is-dragging', isDragging);
            });
        };

        track.addEventListener('mousedown', (e) => {
            if (e.button !== 0) return;
            isDown = true;
            hasDragged = false;
            track.classList.add('active');
            startX = e.pageX - track.offsetLeft;
            scrollLeft = track.scrollLeft;
        });

        track.addEventListener('mousemove', (e) => {
            if (!isDown) return;
            const x = e.pageX - track.offsetLeft;
            if (Math.abs(x - startX) > 6) {
                hasDragged = true;
                setCardsDragging(true);
            }
            e.preventDefault();
            const walk = (x - startX) * 1.4;
            track.scrollLeft = scrollLeft - walk;
        });

        const stopDragging = () => {
            if (!isDown) return;
            isDown = false;
            track.classList.remove('active');
            if (hasDragged) {
                setTimeout(() => setCardsDragging(false), 50);
            } else {
                setCardsDragging(false);
            }
        };

        track.addEventListener('mouseup', stopDragging);
        track.addEventListener('mouseleave', stopDragging);

        track.addEventListener('keydown', (e) => {
            const step = 300;
            if (e.key === 'ArrowRight') {
                e.preventDefault();
                track.scrollBy({ left: step, behavior: 'smooth' });
            } else if (e.key === 'ArrowLeft') {
                e.preventDefault();
                track.scrollBy({ left: -step, behavior: 'smooth' });
            }
        });
    }

    function renderSeriesEpisodes(movie) {
        const container = document.getElementById('series-episodes-section');
        if (!container) return;

        // Группируем серии по сезонам (из movie.seasons или movie.episodes)
        let seasons = [];
        if (Array.isArray(movie.seasons) && movie.seasons.length > 0) {
            seasons = movie.seasons;
        } else if (Array.isArray(movie.episodes) && movie.episodes.length > 0) {
            const map = new Map();
            movie.episodes.forEach((ep) => {
                const sNum = Number(ep.season) || 1;
                if (!map.has(sNum)) map.set(sNum, []);
                map.get(sNum).push(ep);
            });
            seasons = Array.from(map.keys())
                .sort((a, b) => a - b)
                .map((sNum) => ({
                    season: sNum,
                    episodes: map.get(sNum).sort((a, b) => (Number(a.episode) || 0) - (Number(b.episode) || 0)),
                }));
        }

        container.innerHTML = '';
        container.style.display = 'flex';

        if (seasons.length === 0) {
            container.innerHTML = '<div class="main__episodes-empty">Серии для этого сериала скоро появятся.</div>';
            return;
        }

        const isMultiSeason = seasons.length >= 2;

        seasons.forEach((seasonGroup) => {
            const seasonEl = document.createElement('div');
            seasonEl.className = 'main__episodes-season';
            seasonEl.setAttribute('data-season', String(seasonGroup.season));

            // Сценарий Б (2+ сезонов): выводим крупный заголовок сезона
            // Сценарий А (1 сезон): заголовок сезона не выводится
            if (isMultiSeason) {
                const heading = document.createElement('div');
                heading.className = 'main__episodes-season--title';
                heading.textContent = formatSeasonHeading(seasonGroup.season);
                seasonEl.appendChild(heading);
            }

            const track = document.createElement('div');
            track.className = 'main__episodes-track';

            (seasonGroup.episodes || []).forEach((ep) => {
                const videoUrl = resolveUrl(ep.video_url || `/movie/video/${movie.pnr}_s${String(ep.season).padStart(2, '0')}e${String(ep.episode).padStart(2, '0')}.mp4`);
                const previewSrc = `${videoUrl}#t=15`;
                const episodePlayUrl = buildPlayerUrl(movie, { season: ep.season, episode: ep.episode });

                // Подпись под карточкой:
                // 1 сезон -> «1 серия»
                // 2+ сезонов -> «1 сезон, 1 серия»
                const captionText = isMultiSeason
                    ? `${ep.season} сезон, ${ep.episode} серия<br>${ep.title}`
                    : `${ep.episode} серия<br>${ep.title}`;

                const card = document.createElement('a');
                card.href = episodePlayUrl;
                card.className = 'main__episode-card';
                card.setAttribute('data-season', String(ep.season));
                card.setAttribute('data-episode', String(ep.episode));

                const durationBadge = ep.duration
                    ? `<div class="main__episode-duration">${escapeHtml(ep.duration)}</div>`
                    : '';

                card.innerHTML = `
                    <div class="main__episode-preview">
                        <video class="main__episode-video" src="${escapeHtml(previewSrc)}" preload="metadata" muted playsinline></video>
                        <div class="main__episode-play-badge">
                            <img src="../IMAGES/icons/play_icon.svg" alt="Смотреть" loading="lazy">
                        </div>
                        ${durationBadge}
                    </div>
                    <div class="main__episode-caption">${captionText}</div>
                `;

                // Принудительно декодируем видимый кадр из видеофайла серии и пропускаем чёрный фейд в начале
                const videoEl = card.querySelector('.main__episode-video');
                const fallbackPoster = resolveEpisodePreviewPoster(movie, ep);
                if (videoEl && fallbackPoster) {
                    setupEpisodeVideoPreview(videoEl, fallbackPoster);
                }

                card.addEventListener('click', (e) => {
                    if (card.classList.contains('is-dragging')) {
                        e.preventDefault();
                        e.stopPropagation();
                        return;
                    }
                    e.preventDefault();
                    e.stopPropagation();
                    window.location.href = episodePlayUrl;
                });

                track.appendChild(card);
            });

            enableEpisodesTrackDrag(track);
            seasonEl.appendChild(track);
            container.appendChild(seasonEl);
        });
    }

    function resolveEpisodePreviewPoster(movie, ep) {
        // Всегда используем только 16:9-источники для превью серий на любых устройствах и ориентациях (6:5 исключён).
        const candidates = [
            ep && ep.preview_url,
            ep && ep.thumbnail_url,
            movie && movie.banner_desktop_url,
            movie && movie.banner,
            movie && movie.backdrop_16_9,
            movie && movie.backdrop_url,
            movie && movie.backdrop,
            movie && movie.horizontal_poster,
            movie && movie.wide_poster,
        ];
        const raw = candidates.find((val) => typeof val === 'string' && val.trim().length > 0);
        return raw ? resolveUrl(raw.trim()) : CONFIG.DEFAULT_BANNER;
    }

    function isVideoFrameDark(videoEl) {
        try {
            if (!videoEl.videoWidth || !videoEl.videoHeight) return false;
            const canvas = document.createElement('canvas');
            canvas.width = 32;
            canvas.height = 18;
            const ctx = canvas.getContext('2d', { willReadFrequently: true });
            if (!ctx) return false;
            ctx.drawImage(videoEl, 0, 0, canvas.width, canvas.height);
            const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
            let sum = 0;
            const pixels = data.length / 4;
            for (let i = 0; i < data.length; i += 4) {
                sum += (data[i] * 0.299 + data[i + 1] * 0.587 + data[i + 2] * 0.114);
            }
            return (sum / pixels) < 14;
        } catch (_) {
            return false;
        }
    }

    function setupEpisodeVideoPreview(videoEl, posterUrl) {
        if (!videoEl) return;

        // Устанавливаем картинку-обложку
        if (posterUrl) {
            videoEl.poster = posterUrl;
        }

        // Отключаем предзагрузку самого видео, чтобы страница грузилась мгновенно
        videoEl.preload = 'none';
    }


    // ==========================================================================
    // 6. МОДАЛЬНОЕ ОКНО ТРЕЙЛЕРА
    // ==========================================================================

    function openTrailerModal(videoSrc, title) {
        let modal = document.getElementById('bochflix-trailer-modal');
        if (!modal) {
            modal = document.createElement('div');
            modal.id = 'bochflix-trailer-modal';
            modal.innerHTML = `
                <div class="trailer-modal-backdrop"></div>
                <div class="trailer-modal-content">
                    <button type="button" class="trailer-modal-close" aria-label="Закрыть">&times;</button>
                    <video class="trailer-modal-video" controls autoplay playsinline></video>
                </div>
            `;
            document.body.appendChild(modal);

            modal.querySelector('.trailer-modal-close').addEventListener('click', closeTrailerModal);
            modal.querySelector('.trailer-modal-backdrop').addEventListener('click', closeTrailerModal);
            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape' && modal.classList.contains('is-open')) {
                    closeTrailerModal();
                }
            });
        }

        const video = modal.querySelector('.trailer-modal-video');
        video.src = videoSrc;
        video.currentTime = 0;
        modal.classList.add('is-open');
        document.body.style.overflow = 'hidden';
        video.play().catch(() => { });
    }

    function closeTrailerModal() {
        const modal = document.getElementById('bochflix-trailer-modal');
        if (!modal) return;
        const video = modal.querySelector('.trailer-modal-video');
        if (video) {
            video.pause();
            video.removeAttribute('src');
            video.load();
        }
        modal.classList.remove('is-open');
        document.body.style.overflow = '';
    }

    // ==========================================================================
    // 7. ИЗБРАННОЕ И НАВИГАЦИЯ
    // ==========================================================================

    let seriesResumeBound = false;
    let activeSeriesMovie = null;
    let currentSeriesResumeTarget = null;
    let seriesResumeReqSeq = 0;

    function setupSeriesResumeButton(movie) {
        activeSeriesMovie = movie || null;
        currentSeriesResumeTarget = null;
        const mainEl = document.querySelector('.main');
        const watchDesktop = document.querySelector('.main__top-btn--watch');
        const watchMobile = document.querySelector('.main__top--mobile-play');

        const setWatchLabel = (label) => {
            if (watchDesktop) {
                watchDesktop.style.display = '';
                watchDesktop.setAttribute('title', label);
                watchDesktop.setAttribute('aria-label', label);
                watchDesktop.innerHTML = `<img src="../IMAGES/icons/play_icon.svg" alt="${label}" id="poster-play-icon" class="icon-information"> ${label}`;
            }
            if (watchMobile) {
                watchMobile.style.display = '';
                watchMobile.setAttribute('title', label);
                watchMobile.setAttribute('aria-label', label);
                watchMobile.innerHTML = `<img src="../IMAGES/icons/play_icon.svg" alt="${label}" id="poster-play-icon" class="icon-information--mobile"> ${label}`;
            }
        };

        const applyResumeTarget = (target) => {
            currentSeriesResumeTarget = target || null;
            if (!target) {
                setWatchLabel('Смотреть');
                if (mainEl) mainEl.classList.remove('has-series-resume');
                return;
            }
            setWatchLabel('Продолжить');
            if (mainEl) mainEl.classList.add('has-series-resume');
        };

        // По умолчанию на странице сериала сразу показываем «Смотреть» в стиле фильмов
        setWatchLabel('Смотреть');

        const refreshSeriesResume = async () => {
            const reqId = ++seriesResumeReqSeq;
            const targetMovie = activeSeriesMovie;
            if (!targetMovie || !targetMovie.id || !targetMovie.is_series) {
                applyResumeTarget(null);
                return;
            }
            const auth = window.BochflixAuth;
            if (!auth || typeof auth.isAuthenticated !== 'function' || !auth.isAuthenticated()) {
                applyResumeTarget(null);
                return;
            }
            try {
                const res = await auth.apiFetch(`/api/user/progress/${encodeURIComponent(targetMovie.id)}`, {
                    method: 'GET',
                    headers: { Accept: 'application/json' },
                });
                if (reqId !== seriesResumeReqSeq || activeSeriesMovie !== targetMovie) return;
                if (!res || !res.ok) {
                    applyResumeTarget(null);
                    return;
                }
                const data = await res.json().catch(() => null);
                if (reqId !== seriesResumeReqSeq || activeSeriesMovie !== targetMovie) return;
                applyResumeTarget(findLastUnfinishedEpisode(data, targetMovie));
            } catch (_) {
                if (reqId === seriesResumeReqSeq) {
                    applyResumeTarget(null);
                }
            }
        };

        if (!seriesResumeBound) {
            seriesResumeBound = true;
            const onResumeClick = (e) => {
                if (!activeSeriesMovie || !activeSeriesMovie.is_series) {
                    return;
                }
                e.preventDefault();
                e.stopPropagation();
                if (currentSeriesResumeTarget) {
                    window.location.href = buildPlayerUrl(activeSeriesMovie, {
                        season: currentSeriesResumeTarget.season,
                        episode: currentSeriesResumeTarget.episode,
                        startSec: currentSeriesResumeTarget.position,
                    });
                    return;
                }
                const firstEp = getFirstSeriesEpisode(activeSeriesMovie);
                window.location.href = firstEp
                    ? buildPlayerUrl(activeSeriesMovie, { season: firstEp.season, episode: firstEp.episode })
                    : buildPlayerUrl(activeSeriesMovie);
            };
            if (watchDesktop) watchDesktop.addEventListener('click', onResumeClick);
            if (watchMobile) watchMobile.addEventListener('click', onResumeClick);
            document.addEventListener('bochflix:auth-change', refreshSeriesResume);
        }

        const initPromise = (window.BochflixAuth && typeof window.BochflixAuth.init === 'function')
            ? Promise.resolve(window.BochflixAuth.init()).catch(() => null)
            : Promise.resolve(null);
        initPromise.then(refreshSeriesResume);
    }

    function setupFavorites(movie) {
        const favDesktop = document.querySelector('.main__top-btn--favorites');
        const favMobile = document.querySelector('.main__top--mobile-favorites');
        const wlDesktop = document.querySelector('.main__top-btn--watch-later');
        const wlMobile = document.querySelector('.main__top--mobile-watch-later');
        const movieId = movie && movie.id ? Number(movie.id) : null;

        [favDesktop, favMobile].forEach((el) => {
            if (el && movieId) el.setAttribute('data-movie-id', String(movieId));
        });
        [wlDesktop, wlMobile].forEach((el) => {
            if (el && movieId) el.setAttribute('data-movie-id', String(movieId));
        });

        function updateVisual() {
            const isFav = Boolean(movieId && window.BochflixUserData && window.BochflixUserData.isFavorite(movieId));
            [favDesktop, favMobile].forEach((el) => {
                if (!el) return;
                el.classList.toggle('is-favorite', isFav);
                el.setAttribute('aria-pressed', String(isFav));
                el.style.borderColor = isFav ? '#ffffff' : '';
                el.style.color = isFav ? '#ffffff' : '';
                const icon = el.querySelector('img');
                if (icon) {
                    icon.src = isFav ? '../IMAGES/icons/favorites.svg' : '../IMAGES/icons/favorites_line.svg';
                    icon.style.opacity = isFav ? '1' : '0.6';
                }
            });

            const isWl = Boolean(movieId && window.BochflixUserData && window.BochflixUserData.isWatchLater(movieId));
            [wlDesktop, wlMobile].forEach((el) => {
                if (!el) return;
                el.classList.toggle('is-watch-later', isWl);
                el.setAttribute('aria-pressed', String(isWl));
                el.style.borderColor = isWl ? '#ffffff' : '';
                el.style.color = isWl ? '#ffffff' : '';
                const icon = el.querySelector('img');
                if (icon) {
                    icon.src = isWl ? '../IMAGES/icons/watch-later.svg' : '../IMAGES/icons/watch-later_line.svg';
                    icon.style.opacity = isWl ? '1' : '0.6';
                }
            });
        }

        updateVisual();

        function toggleFav(e) {
            e.preventDefault();
            e.stopPropagation();
            if (!movieId) return;
            if (window.BochflixUserData && typeof window.BochflixUserData.toggleFavorite === 'function') {
                window.BochflixUserData.toggleFavorite(movieId, e.currentTarget);
                return;
            }
            if (window.BochflixAuth && typeof window.BochflixAuth.requireAuth === 'function') {
                window.BochflixAuth.requireAuth(null, { mode: 'login' });
            }
        }

        function toggleWl(e) {
            e.preventDefault();
            e.stopPropagation();
            if (!movieId) return;
            if (window.BochflixUserData && typeof window.BochflixUserData.toggleWatchLater === 'function') {
                window.BochflixUserData.toggleWatchLater(movieId, e.currentTarget);
                return;
            }
            if (window.BochflixAuth && typeof window.BochflixAuth.requireAuth === 'function') {
                window.BochflixAuth.requireAuth(null, { mode: 'login' });
            }
        }

        if (favDesktop) favDesktop.addEventListener('click', toggleFav);
        if (favMobile) favMobile.addEventListener('click', toggleFav);
        if (wlDesktop) wlDesktop.addEventListener('click', toggleWl);
        if (wlMobile) wlMobile.addEventListener('click', toggleWl);

        document.addEventListener('bochflix:user-lists-updated', updateVisual);
    }

    function setupNavigation() {
        // Кнопка возврата (стрелка влево): линейный возврат строго на 1 шаг назад по истории переходов
        const backButtons = document.querySelectorAll('.header__left-button, .header__button--mobile');
        backButtons.forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.preventDefault();
                if (window.history.length > 1) {
                    window.history.back();
                } else {
                    window.location.href = 'index.html';
                }
            });
        });

        const goPage = (url) => {
            if (window.BochflixNav && typeof window.BochflixNav.go === 'function') {
                window.BochflixNav.go(url);
            } else {
                window.location.href = url;
            }
        };

        // Логотипы (переход на главную)
        const logoButtons = document.querySelectorAll('.header__left-logo, .header__logo--mobile, .aside__main--mobile');
        logoButtons.forEach(logo => {
            logo.addEventListener('click', (e) => {
                e.preventDefault();
                goPage('index.html');
            });
        });

        // Пункты Каталога и Кино-shorts
        const navItems = document.querySelectorAll('.header__left-item, .aside__catalog--mobile, .aside__shorts--mobile');
        navItems.forEach(item => {
            const label = item.textContent.trim().toLowerCase();
            if (label.includes('каталог') || item.classList.contains('aside__catalog--mobile')) {
                item.addEventListener('click', (e) => {
                    e.preventDefault();
                    goPage('catalog.html');
                });
            } else if (label.includes('shorts') || item.classList.contains('aside__shorts--mobile')) {
                item.style.cursor = 'pointer';
                item.addEventListener('click', (e) => {
                    e.preventDefault();
                    goPage('shorts.html');
                });
            }
        });
    }

    // ==========================================================================
    // 8. ИНИЦИАЛИЗАЦИЯ
    // ==========================================================================

    async function init() {
        setupNavigation();
        setupHeaderScroll();

        // 1. Таймаут загрузки контента: если грузится дольше 10 секунд — перенаправляем на главную с ошибкой 404
        let contentLoaded = false;
        const loadTimer = setTimeout(() => {
            if (!contentLoaded) {
                console.warn('[Information] Контент грузится дольше 10 секунд. Перенаправляем на главную с ошибкой 404.');
                redirectToHome404();
            }
        }, 10000);

        // 2. Отслеживание потери интернет-соединения
        window.addEventListener('offline', () => {
            clearTimeout(loadTimer);
            redirectToHome404();
        });

        if (!navigator.onLine) {
            clearTimeout(loadTimer);
            redirectToHome404();
            return;
        }

        // 3. Загрузка данных фильма
        const identifier = getMovieIdentifier();
        try {
            const movie = await fetchMovieDetails(identifier);
            if (movie) {
                contentLoaded = true;
                clearTimeout(loadTimer);
                renderMovie(movie);
                console.log(`[Information] Фильм '${movie.title}' [PNR: ${movie.pnr}] успешно загружен.`);
            } else {
                clearTimeout(loadTimer);
                redirectToHome404();
            }
        } catch (err) {
            console.warn('[Information] Ошибка при загрузке фильма на вкладке Информация (перенаправление на главную):', err.message);
            clearTimeout(loadTimer);
            redirectToHome404();
        }
    }

    window.BochflixInfoHelpers = {
        findLastUnfinishedEpisode,
        getFirstSeriesEpisode,
        resolveEpisodePreviewPoster,
        buildPlayerUrl,
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();

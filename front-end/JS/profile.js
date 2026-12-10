/**
 * ==============================================================================
 * BOCHFLIX — PROFILE & MINIMALIST ADMIN STUDIO CONTROLLER (profile.js)
 * ==============================================================================
 * - Плавное скрытие верхней шапки при скролле вниз на ПК и смартфонах.
 * - Минималистичный профиль BOCHFLIX ID (без лишних счётчиков и блоков).
 * - Поисково-ориентированная админ-панель: списки фильмов, категорий и Shorts
 *   не отрисовываются заранее и выводятся компактными строками строго по поиску.
 * - Поддержка описания при добавлении и редактировании Кино-Shorts.
 * - Раздел «Ошибки и хранилище» показывает только сбои и метрики media/.
 */
(function (global) {
    'use strict';

    const PNR_ALPHABET = '0123456789BCDFGHJKLMNPQRSTVWXYZ';
    const RESERVED_POPULAR_NAMES = new Set([
        'новое', 'популярное', 'новое и популярное', 'новое & популярное',
        'new', 'popular', 'new-popular', 'new_popular', 'novoe', 'populyarnoe',
    ]);
    const DEFAULT_POSTER = '../IMAGES/placeholders/placeholder_poster.webp';
    const DEFAULT_BANNER = '../IMAGES/placeholders/placeholder_desktop.webp';
    const DEFAULT_MOBILE_BANNER = '../IMAGES/placeholders/placeholder_mobile.webp';
    const DEFAULT_CAT_ICON = '../IMAGES/icons/bochflix_mini_icon.svg';
    const PAGE_SIZE = 15;

    const ICON_PRESETS = [
        { label: 'Bochflix', path: '../IMAGES/icons/bochflix_mini_icon.svg' },
        { label: 'Каталог', path: '../IMAGES/icons/catalog.svg' },
        { label: 'Огонь', path: '../IMAGES/icons/popular_line.svg' },
        { label: 'Shorts', path: '../IMAGES/icons/shorts_line.svg' },
        { label: 'Избранное', path: '../IMAGES/icons/favorites_line.svg' },
        { label: 'Часы', path: '../IMAGES/icons/watch-later_line.svg' },
        { label: 'Дом', path: '../IMAGES/icons/home.svg' },
        { label: 'Молния', path: '../IMAGES/icons/lighting_icon.svg' },
        { label: 'Трейлер', path: '../IMAGES/icons/trailer.svg' },
        { label: 'Меню', path: '../IMAGES/icons/aside-icon.svg' },
    ];

    const AVATAR_PRESETS = [
        { id: 'obsidian', label: 'Графит', bg: 'linear-gradient(135deg, #2d2d35 0%, #141418 100%)' },
        { id: 'crimson', label: 'Рубин', bg: 'linear-gradient(135deg, #e11d48 0%, #881337 100%)' },
        { id: 'sunset', label: 'Закат', bg: 'linear-gradient(135deg, #f97316 0%, #db2777 100%)' },
        { id: 'amber', label: 'Янтарь', bg: 'linear-gradient(135deg, #f59e0b 0%, #b45309 100%)' },
        { id: 'emerald', label: 'Изумруд', bg: 'linear-gradient(135deg, #10b981 0%, #065f46 100%)' },
        { id: 'cyan', label: 'Неон', bg: 'linear-gradient(135deg, #06b6d4 0%, #0e7490 100%)' },
        { id: 'cobalt', label: 'Кобальт', bg: 'linear-gradient(135deg, #3b82f6 0%, #1d4ed8 100%)' },
        { id: 'indigo', label: 'Индиго', bg: 'linear-gradient(135deg, #6366f1 0%, #3730a3 100%)' },
        { id: 'violet', label: 'Аметист', bg: 'linear-gradient(135deg, #a855f7 0%, #6b21a8 100%)' },
    ];

    const DEFAULT_UPLOAD_CHUNK_BYTES = 4 * 1024 * 1024;
    function getQueryRoleOverride() {
        try {
            const p = new URLSearchParams(global.location ? global.location.search : '').get('role');
            if (p && p.toLowerCase() === 'user') return 'User';
            if (p && p.toLowerCase() === 'admin') return 'Admin';
        } catch (_) {}
        return null;
    }

    const state = {
        role: getQueryRoleOverride() || 'User',
        realAuth: null,
        adminAuth: {
            eligible: false,
            elevated: false,
            expiresAtMs: 0,
            isActive: null,
            configured: false,
        },
        activeTab: getQueryRoleOverride() === 'Admin' ? 'admin-movies' : 'overview',
        categories: [],
        movies: [],
        shorts: [],
        errors: [],
        storage: null,
        loadingAdminData: false,
        moviesQuery: '',
        moviesTypeFilter: 'all',
        moviesSort: 'newest',
        moviesLimit: PAGE_SIZE,
        moviesServerSearch: null,
        categoriesQuery: '',
        categoriesSort: 'id_asc',
        shortsQuery: '',
        shortsStatusFilter: 'all',
        wizard: {
            step: 1,
            isSeries: false,
            pnr: '',
            videoFile: null,
            selectedCategories: [],
            catSearch: '',
            slotFiles: {},
            slotUrls: {},
            running: false,
        },
        editingCategoryId: null,
        editingCategoryIcon: DEFAULT_CAT_ICON,
        editingCategoryIconFile: null,
        editingCategoryMovieIds: [],
        editingMoviePnr: null,
        editingMovieCategories: [],
        editingMovieCatSearch: '',
        editingEpisodesPnr: null,
        newEpisodeFile: null,
        shortModalMode: 'create', // 'create' | 'edit'
        editingShortId: null,
        shortTargetMovieId: null,
        shortUploadFiles: [],
    };

    // ==========================================================================
    // УТИЛИТЫ
    // ==========================================================================

    function escapeHtml(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    // ==========================================================================
    // КАСКАДНЫЙ ПОИСК АДМИН-ПАНЕЛИ (ПРЯМОЙ + РАСКЛАДКА + ТРАНСЛИТ + НЕЧЁТКИЙ)
    // ==========================================================================

    const _EN_KB = "`qwertyuiop[]asdfghjkl;'zxcvbnm,.";
    const _RU_KB = 'ёйцукенгшщзхъфывапролджэячсмитьбю';
    const _EN_TO_RU_MAP = {};
    const _RU_TO_EN_MAP = {};
    for (let i = 0; i < _EN_KB.length; i += 1) {
        const en = _EN_KB[i];
        const ru = _RU_KB[i];
        _EN_TO_RU_MAP[en] = ru;
        _EN_TO_RU_MAP[en.toUpperCase()] = ru.toUpperCase();
        _RU_TO_EN_MAP[ru] = en;
        _RU_TO_EN_MAP[ru.toUpperCase()] = en.toUpperCase();
    }

    const _LAT_TO_CYR_RULES = [
        ['shch', 'щ'], ['sch', 'щ'], ['tsya', 'тся'], ['tsia', 'тся'],
        ['zh', 'ж'], ['kh', 'х'], ['ch', 'ч'], ['sh', 'ш'],
        ['yu', 'ю'], ['ju', 'ю'], ['ya', 'я'], ['ja', 'я'],
        ['yo', 'е'], ['jo', 'е'], ['ye', 'е'], ['je', 'е'],
        ['yi', 'ый'], ['yy', 'ый'], ['iy', 'ий'], ['ij', 'ий'],
        ['ey', 'ей'], ['ay', 'ай'], ['oy', 'ой'], ['uy', 'уй'],
        ['ts', 'ц'], ['tz', 'ц'], ['ph', 'ф'], ['ck', 'к'],
    ];

    const _LAT_TO_CYR_SINGLE = {
        a: 'а', b: 'б', v: 'в', w: 'в', g: 'г', d: 'д', e: 'е', z: 'з',
        i: 'и', j: 'й', k: 'к', l: 'л', m: 'м', n: 'н', o: 'о', p: 'п',
        r: 'р', s: 'с', t: 'т', u: 'у', f: 'ф', h: 'х', c: 'к', q: 'к',
        y: 'ы', x: 'кс',
    };

    function normalizeSearchText(raw) {
        if (!raw) return '';
        return String(raw)
            .trim()
            .toLowerCase()
            .replace(/ё/g, 'е')
            .replace(/[^a-z0-9а-я_\s]/gi, ' ')
            .replace(/_+/g, ' ')
            .replace(/\s+/g, ' ')
            .trim();
    }

    function switchKeyboardLayout(raw) {
        const s = String(raw || '').trim();
        if (!s) return null;
        const latMatches = s.match(/[a-zA-Z]/g) || [];
        const cyrMatches = s.match(/[а-яА-ЯёЁ]/g) || [];
        let mapObj = _EN_TO_RU_MAP;
        if (cyrMatches.length > 0 && latMatches.length === 0) {
            mapObj = _RU_TO_EN_MAP;
        } else if (latMatches.length > 0 && cyrMatches.length > 0 && cyrMatches.length > latMatches.length) {
            mapObj = _RU_TO_EN_MAP;
        }
        const swapped = Array.from(s).map((ch) => mapObj[ch] || ch).join('');
        const converted = normalizeSearchText(swapped);
        const origNorm = normalizeSearchText(s);
        if (!converted || converted === origNorm) return null;
        return converted;
    }

    function transliterateLatToCyr(raw) {
        const base = normalizeSearchText(raw);
        if (!base || !/[a-z]/.test(base)) return null;
        let out = '';
        let i = 0;
        const n = base.length;
        while (i < n) {
            const ch = base[i];
            if (ch < 'a' || ch > 'z') {
                out += ch;
                i += 1;
                continue;
            }
            let matchedRule = false;
            for (let r = 0; r < _LAT_TO_CYR_RULES.length; r += 1) {
                const [latSeq, cyrSeq] = _LAT_TO_CYR_RULES[r];
                if (base.startsWith(latSeq, i)) {
                    out += cyrSeq;
                    i += latSeq.length;
                    matchedRule = true;
                    break;
                }
            }
            if (matchedRule) continue;

            if (i + 1 < n && base[i + 1] === 'i' && (ch === 'a' || ch === 'e' || ch === 'o' || ch === 'u')) {
                const boundary = i + 2 === n || base[i + 2] === ' ';
                if (boundary) {
                    out += `${_LAT_TO_CYR_SINGLE[ch]}й`;
                    i += 2;
                    continue;
                }
            }
            if (ch === 'c' && i + 1 < n && (base[i + 1] === 'e' || base[i + 1] === 'i' || base[i + 1] === 'y')) {
                out += 'ц';
            } else {
                out += _LAT_TO_CYR_SINGLE[ch] || ch;
            }
            i += 1;
        }
        const result = normalizeSearchText(out);
        if (!result || result === base) return null;
        return result;
    }

    function rankSearchField(fieldNorm, qNorm, qWords) {
        if (!fieldNorm || !qNorm) return null;
        if (fieldNorm === qNorm) return 0;
        if (fieldNorm.startsWith(qNorm)) return 1;
        if (fieldNorm.includes(` ${qNorm}`)) return 2;
        if (fieldNorm.includes(qNorm)) return 3;
        if (qWords.length >= 2 && qWords.every((w) => fieldNorm.includes(w))) return 4;
        return null;
    }

    function damerauLevenshtein(a, b, maxDist) {
        if (a === b) return 0;
        const lenA = a.length;
        const lenB = b.length;
        if (Math.abs(lenA - lenB) > maxDist) return maxDist + 1;
        let prev2 = null;
        let prev1 = Array.from({ length: lenB + 1 }, (_, j) => j);
        for (let i = 1; i <= lenA; i += 1) {
            const curr = new Array(lenB + 1);
            curr[0] = i;
            let rowMin = i;
            const ca = a[i - 1];
            for (let j = 1; j <= lenB; j += 1) {
                const cb = b[j - 1];
                const cost = ca === cb ? 0 : 1;
                let val = Math.min(prev1[j] + 1, curr[j - 1] + 1, prev1[j - 1] + cost);
                if (prev2 && i > 1 && j > 1 && ca === b[j - 2] && a[i - 2] === cb) {
                    const trans = prev2[j - 2] + 1;
                    if (trans < val) val = trans;
                }
                curr[j] = val;
                if (val < rowMin) rowMin = val;
            }
            if (rowMin > maxDist) return maxDist + 1;
            prev2 = prev1;
            prev1 = curr;
        }
        return prev1[lenB];
    }

    function maxAllowedFuzzyDist(len) {
        if (len < 3) return 0;
        if (len <= 5) return 1;
        if (len <= 10) return 2;
        return 3;
    }

    function fuzzyScoreField(fieldNorm, qNorm) {
        if (!fieldNorm || !qNorm) return null;
        const strip = (s) => s.replace(/[ьъ]/g, '');
        const qClean = strip(qNorm);
        const fClean = strip(fieldNorm);
        if (!qClean || !fClean) return null;

        if (fClean.includes(qClean)) {
            return [0, fClean.startsWith(qClean) ? 0 : 1];
        }
        const qCompact = qClean.replace(/ /g, '');
        const fCompact = fClean.replace(/ /g, '');
        if (qCompact.length >= 4 && fCompact.includes(qCompact)) {
            return [0, fCompact.startsWith(qCompact) ? 0 : 1];
        }

        const maxDist = maxAllowedFuzzyDist(qClean.length);
        if (maxDist === 0) return null;

        let best = null;
        const consider = (dist, pen) => {
            if (dist <= maxDist) {
                if (!best || dist < best[0] || (dist === best[0] && pen < best[1])) {
                    best = [dist, pen];
                }
            }
        };

        consider(damerauLevenshtein(qClean, fClean, maxDist), 0);
        if (fClean.length > qClean.length) {
            [0, 1, -1].forEach((delta) => {
                const cut = qClean.length + delta;
                if (cut >= 3) consider(damerauLevenshtein(qClean, fClean.slice(0, cut), maxDist), 1);
            });
        }

        const qWords = qClean.split(' ').filter(Boolean);
        const fWords = fClean.split(' ').filter(Boolean);
        if (qWords.length === 1) {
            const qw = qWords[0];
            const wMax = maxAllowedFuzzyDist(qw.length);
            if (wMax > 0) {
                fWords.forEach((fw, idx) => {
                    const d = damerauLevenshtein(qw, fw, wMax);
                    if (d <= wMax) consider(d, idx === 0 ? 1 : 2);
                    else if (fw.length > qw.length && qw.length >= 4) {
                        const dp = damerauLevenshtein(qw, fw.slice(0, qw.length), wMax);
                        if (dp <= wMax) consider(dp, 2);
                    }
                });
            }
        } else if (qWords.length <= fWords.length) {
            const win = qWords.length;
            for (let start = 0; start <= fWords.length - win; start += 1) {
                const chunk = fWords.slice(start, start + win).join(' ');
                consider(damerauLevenshtein(qClean, chunk, maxDist), start === 0 ? 1 : 2);
            }
        }
        return best;
    }

    function smartCascadeSearch(records, rawQuery, getFieldsFn) {
        const cleanRaw = String(rawQuery || '').trim();
        const qNorm = normalizeSearchText(cleanRaw);
        if (!qNorm) {
            return { items: records.slice(), correctedQuery: null, matchType: 'none', highlightTerm: '' };
        }

        const indexed = records.map((rec, idx) => ({
            idx,
            rec,
            fields: (getFieldsFn(rec) || []).map((v) => normalizeSearchText(v)).filter(Boolean),
        }));

        const runDirect = (candNorm) => {
            const words = candNorm.split(' ').filter(Boolean);
            const scored = [];
            for (let i = 0; i < indexed.length; i += 1) {
                const entry = indexed[i];
                let best = null;
                for (let fIdx = 0; fIdx < entry.fields.length; fIdx += 1) {
                    const r = rankSearchField(entry.fields[fIdx], candNorm, words);
                    if (r === null) continue;
                    if (!best || r < best[0] || (r === best[0] && fIdx < best[1])) {
                        best = [r, fIdx];
                    }
                }
                if (best) scored.push([best[0], best[1], entry.idx, entry.rec]);
            }
            scored.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
            return scored.map((x) => x[3]);
        };

        const directHits = runDirect(qNorm);
        if (directHits.length > 0) {
            return { items: directHits, correctedQuery: null, matchType: 'direct', highlightTerm: cleanRaw };
        }

        const layoutQ = switchKeyboardLayout(cleanRaw);
        if (layoutQ) {
            const layoutHits = runDirect(layoutQ);
            if (layoutHits.length > 0) {
                return { items: layoutHits, correctedQuery: layoutQ, matchType: 'layout', highlightTerm: layoutQ };
            }
        }

        const translitQ = transliterateLatToCyr(cleanRaw);
        if (translitQ && translitQ !== layoutQ) {
            const translitHits = runDirect(translitQ);
            if (translitHits.length > 0) {
                return { items: translitHits, correctedQuery: translitQ, matchType: 'translit', highlightTerm: translitQ };
            }
        }

        const fuzzyCands = [[qNorm, qNorm]];
        if (translitQ) fuzzyCands.push([translitQ, translitQ]);
        if (layoutQ) fuzzyCands.push([layoutQ, layoutQ]);
        const validFuzzy = fuzzyCands.filter((pair) => pair[1].length >= 3);

        if (validFuzzy.length > 0) {
            const scoredMap = new Map();
            validFuzzy.forEach(([labelQ, qCand], qPrio) => {
                for (let i = 0; i < indexed.length; i += 1) {
                    const entry = indexed[i];
                    for (let fIdx = 0; fIdx < entry.fields.length; fIdx += 1) {
                        const score = fuzzyScoreField(entry.fields[fIdx], qCand);
                        if (!score) continue;
                        const [dist, pen] = score;
                        const prev = scoredMap.get(entry.idx);
                        const better = !prev
                            || dist < prev.dist
                            || (dist === prev.dist && (pen < prev.pen || (pen === prev.pen && (qPrio < prev.qPrio || (qPrio === prev.qPrio && fIdx < prev.fIdx)))));
                        if (better) {
                            scoredMap.set(entry.idx, { dist, pen, qPrio, fIdx, labelQ, rec: entry.rec });
                        }
                    }
                }
            });
            if (scoredMap.size > 0) {
                const ordered = Array.from(scoredMap.values()).sort(
                    (a, b) => a.dist - b.dist || a.pen - b.pen || a.qPrio - b.qPrio || a.fIdx - b.fIdx
                );
                const corrected = ordered[0].labelQ;
                return {
                    items: ordered.map((x) => x.rec),
                    correctedQuery: corrected,
                    matchType: 'fuzzy',
                    highlightTerm: corrected,
                };
            }
        }

        return { items: [], correctedQuery: null, matchType: 'none', highlightTerm: cleanRaw };
    }

    function highlightSearchMatch(rawText, queryTerm) {
        const text = String(rawText == null ? '' : rawText);
        if (!text) return '';
        const normText = text.toLowerCase().replace(/ё/g, 'е');
        const normQuery = String(queryTerm || '').trim().toLowerCase().replace(/ё/g, 'е');
        if (!normQuery || normText.length !== text.length) {
            return escapeHtml(text);
        }

        let start = normText.indexOf(normQuery);
        let len = normQuery.length;
        if (start === -1) {
            const words = normQuery.split(/\s+/).filter((w) => w.length >= 2);
            for (let i = 0; i < words.length; i += 1) {
                const idx = normText.indexOf(words[i]);
                if (idx !== -1) {
                    start = idx;
                    len = words[i].length;
                    break;
                }
            }
        }
        if (start === -1 || len <= 0) {
            return escapeHtml(text);
        }
        return (
            escapeHtml(text.slice(0, start))
            + `<mark class="bf-search-highlight">${escapeHtml(text.slice(start, start + len))}</mark>`
            + escapeHtml(text.slice(start + len))
        );
    }

    function renderSearchHintHtml(matchType, correctedQuery) {
        if (!correctedQuery || !matchType || matchType === 'direct' || matchType === 'none') return '';
        const prefix = matchType === 'fuzzy' ? 'Похожие результаты для ' : 'Показаны результаты для ';
        return `<div class="bf-search-hint">${prefix}<span class="bf-search-hint__query">«${escapeHtml(correctedQuery)}»</span></div>`;
    }

    function resolveMediaUrl(url, fallback) {
        if (!url) return fallback || '';
        const s = String(url).trim();
        if (!s || s.startsWith('NULL')) return fallback || '';
        if (/^(https?:|blob:|data:)/i.test(s) || s.startsWith('../')) return s;
        if (s.startsWith('/images/')) return `../IMAGES/${s.slice('/images/'.length)}`;
        return s;
    }

    function generatePnr() {
        const existing = new Set(state.movies.map((m) => String(m.pnr || '').toUpperCase()));
        for (let attempt = 0; attempt < 50; attempt += 1) {
            let out = '';
            for (let i = 0; i < 6; i += 1) {
                out += PNR_ALPHABET[Math.floor(Math.random() * PNR_ALPHABET.length)];
            }
            if (!existing.has(out)) return out;
        }
        return 'B7X9K2';
    }

    function isValidPnr(value) {
        const s = String(value || '').trim().toUpperCase();
        if (s.length !== 6) return false;
        for (let i = 0; i < s.length; i += 1) {
            if (!PNR_ALPHABET.includes(s[i])) return false;
        }
        return true;
    }

    function slugify(text) {
        const map = {
            а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'yo', ж: 'zh', з: 'z',
            и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r',
            с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'ts', ч: 'ch', ш: 'sh', щ: 'sch',
            ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
        };
        const out = Array.from(String(text || '').trim().toLowerCase()).map((ch) => {
            if (Object.prototype.hasOwnProperty.call(map, ch)) return map[ch];
            if (/[a-z0-9]/.test(ch)) return ch;
            if (ch === ' ' || ch === '-' || ch === '_') return '-';
            return '';
        }).join('');
        return out.replace(/-+/g, '-').replace(/^-|-$/g, '') || 'category';
    }

    function formatBytes(bytes) {
        if (!Number.isFinite(bytes) || bytes <= 0) return '0 Б';
        const units = ['Б', 'КБ', 'МБ', 'ГБ'];
        let val = bytes;
        let idx = 0;
        while (val >= 1024 && idx < units.length - 1) {
            val /= 1024;
            idx += 1;
        }
        return `${val.toFixed(idx >= 2 ? 1 : 0)} ${units[idx]}`;
    }

    function formatDurationSeconds(seconds) {
        if (!Number.isFinite(seconds) || seconds <= 0) return '45 мин';
        const totalMin = Math.max(1, Math.round(seconds / 60));
        const h = Math.floor(totalMin / 60);
        const m = totalMin % 60;
        if (h > 0) return m > 0 ? `${h} ч ${m} мин` : `${h} ч`;
        return `${m} мин`;
    }

    function mapResolutionToLabel(width, height) {
        if (!width || !height) return 'FHD';
        const eff = width > height ? Math.max(height, Math.round((width * 9) / 16)) : height;
        if (eff <= 360) return '360p';
        if (eff <= 480) return '480p';
        if (eff <= 720) return 'HD';
        if (eff <= 1080) return 'FHD';
        if (eff <= 1440) return '2K';
        return '4K';
    }

    function showToast(message, type) {
        const stack = document.getElementById('bfToastStack');
        if (!stack) return;
        const el = document.createElement('div');
        el.className = `bf-toast bf-toast--${type || 'ok'}`;
        el.textContent = message;
        stack.appendChild(el);
        setTimeout(() => {
            el.style.opacity = '0';
            el.style.transform = 'translateY(-6px)';
            el.style.transition = 'opacity 0.22s ease, transform 0.22s ease';
            setTimeout(() => el.remove(), 240);
        }, 3800);
    }

    function showFieldError(id, msg) {
        const el = document.getElementById(id);
        if (!el) return;
        if (msg) {
            el.textContent = msg;
            el.hidden = false;
        } else {
            el.textContent = '';
            el.hidden = true;
        }
    }

    let adminSessionTimerId = null;

    function buildApiUrl(path) {
        if (global.BOCHFLIX_AUTH_URL) {
            return String(global.BOCHFLIX_AUTH_URL).replace(/\/+$/, '') + path;
        }
        if (global.location && global.location.protocol && global.location.protocol.startsWith('http')) {
            if (['8080', '80', '443', '8000', ''].includes(global.location.port)) {
                return path;
            }
            return `http://${global.location.hostname || '127.0.0.1'}:8000${path}`;
        }
        return `http://127.0.0.1:8000${path}`;
    }

    function extractApiError(payload, fallback) {
        if (!payload) return fallback || 'Ошибка сервера';
        const d = payload.detail;
        if (typeof d === 'string') return d;
        if (d && typeof d === 'object') {
            const msg = d.message || fallback || 'Ошибка сервера';
            return d.code ? `[${d.code}] ${msg}` : msg;
        }
        return payload.message || fallback || 'Ошибка сервера';
    }

    function normalizeMovie(m) {
        return Object.assign({}, m, {
            category_ids: Array.isArray(m.category_ids) ? m.category_ids.slice() : [],
            episodes: Array.isArray(m.episodes) ? m.episodes.slice() : [],
        });
    }

    function normalizeShort(s) {
        const sid = s.id != null ? s.id : s.shorts_id;
        let status = 'ok';
        if (s.video_status === 'fragmented') status = 'needs_remux';
        else if (s.video_status === 'missing' || s.video_status === 'error') status = 'missing';
        return {
            shorts_id: sid,
            id: sid,
            movie_id: s.movie_id,
            pnr: s.pnr || '',
            title: s.movie_title || s.title || 'Без названия',
            original_title: s.original_title || '',
            poster_url: s.poster_url || null,
            path: s.shorts_path || s.path || '',
            description: s.description || '',
            status,
            file_size: Number(s.file_size || 0),
        };
    }

    async function adminApiFetch(path, options, _retried) {
        const opts = Object.assign({ credentials: 'include' }, options || {});
        const resp = await fetch(buildApiUrl(path), opts);
        if (resp.status === 401 && !_retried) {
            const errPayload = await resp.clone().json().catch(() => ({}));
            const code = errPayload && errPayload.detail && errPayload.detail.code;
            if (code === 'admin_elevation_required' || code === 'admin_token_invalid') {
                handleAdminSessionExpired('expired');
                throw Object.assign(new Error('Админ-сессия не активна или истекла.'), { status: 401, payload: errPayload });
            }
            try {
                const refResp = await fetch(buildApiUrl('/auth/refresh'), {
                    method: 'POST',
                    credentials: 'include',
                });
                if (refResp.ok) {
                    return adminApiFetch(path, options, true);
                }
            } catch (_) {}
        }
        if (resp.status === 403) {
            const errPayload = await resp.clone().json().catch(() => ({}));
            const code = errPayload && errPayload.detail && errPayload.detail.code;
            if (code === 'admin_deactivated') {
                state.adminAuth.isActive = 'deactivated';
                handleAdminSessionExpired('deactivated');
            }
        }
        return resp;
    }

    async function adminJsonRequest(path, options) {
        const resp = await adminApiFetch(path, options);
        const payload = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            const err = new Error(extractApiError(payload, `HTTP ${resp.status}`));
            err.status = resp.status;
            err.payload = payload;
            err.detail = (payload && payload.detail) || {};
            throw err;
        }
        return payload;
    }

    async function uploadFileChunked(role, file, opts) {
        const cfg = opts || {};
        const initPayload = await adminJsonRequest('/admin/api/uploads/init', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                role,
                filename: file.name || `${role}.bin`,
                total_size: file.size,
                chunk_size: DEFAULT_UPLOAD_CHUNK_BYTES,
                pnr: cfg.pnr || undefined,
            }),
        });

        const uploadId = initPayload.upload_id;
        const chunkSize = initPayload.chunk_size || DEFAULT_UPLOAD_CHUNK_BYTES;
        const totalChunks = initPayload.total_chunks || Math.max(1, Math.ceil(file.size / chunkSize));

        for (let idx = 0; idx < totalChunks; idx += 1) {
            const start = idx * chunkSize;
            const end = Math.min(file.size, start + chunkSize);
            const slice = file.slice(start, end);
            await adminJsonRequest(`/admin/api/uploads/${encodeURIComponent(uploadId)}/chunk/${idx}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/octet-stream' },
                body: slice,
            });
            if (typeof cfg.onProgress === 'function') {
                cfg.onProgress(Math.round(((idx + 1) / totalChunks) * 100));
            }
        }

        await adminJsonRequest(`/admin/api/uploads/${encodeURIComponent(uploadId)}/complete`, {
            method: 'POST',
        });
        return uploadId;
    }

    async function loadAdminDashboardData() {
        if (!state.adminAuth.elevated) return;
        if (state.loadingAdminData) return;
        state.loadingAdminData = true;
        try {
            const [catsRes, moviesRes, shortsRes, sysRes] = await Promise.all([
                adminJsonRequest('/admin/api/categories'),
                adminJsonRequest('/admin/api/movies?limit=500'),
                adminJsonRequest('/admin/api/shorts'),
                adminJsonRequest('/admin/api/system/overview'),
            ]);
            state.categories = Array.isArray(catsRes.items) ? catsRes.items : [];
            state.movies = Array.isArray(moviesRes.items) ? moviesRes.items.map(normalizeMovie) : [];
            state.shorts = Array.isArray(shortsRes.items) ? shortsRes.items.map(normalizeShort) : [];
            state.errors = Array.isArray(sysRes.errors) ? sysRes.errors : [];
            state.storage = sysRes.storage || null;
            renderAllAdmin();
        } catch (err) {
            if (err && err.status !== 401) {
                showToast(err.message || 'Не удалось загрузить данные админ-панели.', 'err');
            }
        } finally {
            state.loadingAdminData = false;
        }
    }

    function clearAdminTimer() {
        if (adminSessionTimerId !== null) {
            clearInterval(adminSessionTimerId);
            adminSessionTimerId = null;
        }
        const timerEl = document.getElementById('heroAdminTimer');
        if (timerEl) {
            timerEl.hidden = true;
            timerEl.textContent = '';
        }
    }

    function updateAdminControlsUI() {
        const btnElevate = document.getElementById('btnOpenAdminElevate');
        const btnExit = document.getElementById('btnExitAdminSession');
        const isRealEligibleAdmin = Boolean(
            !getQueryRoleOverride()
            && state.realAuth
            && state.realAuth.authenticated
            && state.realAuth.role === 'Admin'
        );
        if (!isRealEligibleAdmin) {
            if (btnElevate) btnElevate.hidden = true;
            if (btnExit) btnExit.hidden = true;
            clearAdminTimer();
            return;
        }
        if (state.adminAuth.elevated) {
            if (btnElevate) btnElevate.hidden = true;
            if (btnExit) btnExit.hidden = false;
        } else {
            if (btnElevate) btnElevate.hidden = false;
            if (btnExit) btnExit.hidden = true;
            clearAdminTimer();
        }
    }

    function startAdminTimer(expiresInSec) {
        clearAdminTimer();
        const ttl = Math.max(0, Number(expiresInSec) || 0);
        if (!ttl) return;
        state.adminAuth.expiresAtMs = Date.now() + ttl * 1000;
        const timerEl = document.getElementById('heroAdminTimer');

        const tick = () => {
            const remSec = Math.max(0, Math.ceil((state.adminAuth.expiresAtMs - Date.now()) / 1000));
            if (remSec <= 0) {
                handleAdminSessionExpired('expired');
                return;
            }
            if (timerEl) {
                const mm = String(Math.floor(remSec / 60)).padStart(2, '0');
                const ss = String(remSec % 60).padStart(2, '0');
                timerEl.textContent = `Админ-сессия: ${mm}:${ss}`;
                timerEl.hidden = false;
            }
        };
        tick();
        adminSessionTimerId = setInterval(tick, 1000);
    }

    async function logoutAdminSessionQuiet() {
        try {
            await fetch(buildApiUrl('/admin/auth/logout'), {
                method: 'POST',
                credentials: 'include',
            });
        } catch (_) {}
    }

    function handleAdminSessionExpired(reason) {
        clearAdminTimer();
        state.adminAuth.elevated = false;
        state.adminAuth.expiresAtMs = 0;
        if (reason === 'expired') {
            logoutAdminSessionQuiet();
        }
        if (!getQueryRoleOverride()) {
            state.role = 'User';
            state.activeTab = 'overview';
        }
        syncProfileHero();
        updateAdminControlsUI();
        if (reason === 'expired') {
            showToast('Админ-сессия истекла (1 час). Переключено в обычный режим.', 'warn');
        } else if (reason === 'logout') {
            showToast('Вы вышли из админ-сессии. Аккаунт в обычном режиме.', 'ok');
        }
    }

    async function checkAdminAuthStatus() {
        if (getQueryRoleOverride()) {
            updateAdminControlsUI();
            return;
        }
        if (!state.realAuth || !state.realAuth.authenticated || state.realAuth.role !== 'Admin') {
            clearAdminTimer();
            state.adminAuth = { eligible: false, elevated: false, expiresAtMs: 0, isActive: null, configured: false };
            updateAdminControlsUI();
            return;
        }
        try {
            const resp = await fetch(buildApiUrl('/admin/auth/status'), {
                method: 'GET',
                credentials: 'include',
            });
            if (!resp.ok) {
                state.adminAuth.elevated = false;
                state.role = 'User';
                syncProfileHero();
                updateAdminControlsUI();
                return;
            }
            const data = await resp.json();
            state.adminAuth = {
                eligible: Boolean(data.eligible),
                elevated: Boolean(data.elevated),
                expiresAtMs: data.elevated ? Date.now() + Number(data.expires_in || 0) * 1000 : 0,
                isActive: data.is_active || null,
                configured: Boolean(data.configured),
            };
            if (state.adminAuth.elevated) {
                state.role = 'Admin';
                syncProfileHero();
                startAdminTimer(data.expires_in);
                loadAdminDashboardData();
            } else {
                state.role = 'User';
                state.activeTab = 'overview';
                syncProfileHero();
            }
            updateAdminControlsUI();
        } catch (_) {
            state.role = 'User';
            syncProfileHero();
            updateAdminControlsUI();
        }
    }

    // ==========================================================================
    // ПЛАВНОЕ СКРЫТИЕ ВЕРХНЕЙ ШАПКИ ПРИ СКРОЛЛЕ ВНИЗ (ПК И ТЕЛЕФОН)
    // ==========================================================================

    function setupHeaderScrollAndAside() {
        const wrapper = document.querySelector('.wrapper');
        const arrowAside = document.getElementById('btn-close-aside');
        const openAside = document.getElementById('btn-open-aside');
        const header = document.querySelector('.header');
        const HEADER_H = 80;

        const getY = () => Math.max(
            global.scrollY || 0,
            document.scrollingElement ? document.scrollingElement.scrollTop : 0,
            document.body ? document.body.scrollTop : 0,
            0
        );
        let lastY = getY();

        const setHidden = (hide) => {
            if (!header) return;
            if (header.classList.contains('header--hidden') === hide) return;
            header.style.transitionDelay = '0s';
            header.classList.toggle('header--hidden', hide);
        };

        const resetHeaderDelay = () => {
            if (!header) return;
            header.classList.remove('header--hidden');
            header.style.transitionDelay = '';
            lastY = getY();
        };

        if (arrowAside && wrapper) {
            arrowAside.addEventListener('click', (e) => {
                e.preventDefault();
                resetHeaderDelay();
                wrapper.classList.add('wrapper--aside-collapsed');
                try { localStorage.setItem('bochflix_aside_collapsed', 'true'); } catch (_) {}
            });
        }

        if (openAside && wrapper) {
            openAside.addEventListener('click', (e) => {
                e.preventDefault();
                resetHeaderDelay();
                wrapper.classList.remove('wrapper--aside-collapsed');
                try { localStorage.setItem('bochflix_aside_collapsed', 'false'); } catch (_) {}
            });
        }

        if (!header) return;

        header.addEventListener('transitionend', () => {
            header.style.transitionDelay = '';
        });

        global.addEventListener('scroll', () => {
            const y = getY();
            const isMobile = typeof global.innerWidth === 'number' && global.innerWidth <= 767;
            const asideCollapsed = Boolean(wrapper && wrapper.classList.contains('wrapper--aside-collapsed'));

            if (!isMobile && !asideCollapsed) {
                setHidden(false);
                lastY = y;
                return;
            }

            if (y <= HEADER_H) setHidden(false);
            else if (y > lastY + 2) setHidden(true);
            else if (y < lastY - 2) setHidden(false);

            lastY = y;
        }, { passive: true, capture: true });
    }

    // ==========================================================================
    // МОДАЛЬНЫЕ ОКНА
    // ==========================================================================

    function openModal(id) {
        const modal = document.getElementById(id);
        if (!modal) return;
        modal.hidden = false;
        modal.classList.add('is-open');
        document.documentElement.classList.add('bf-modal-open');
        document.body.classList.add('bf-modal-open');
        const dialog = modal.querySelector('.bf-modal__dialog, .bf-remove-card');
        if (dialog) requestAnimationFrame(() => dialog.focus({ preventScroll: true }));
    }

    function closeModal(modalOrId) {
        const modal = typeof modalOrId === 'string' ? document.getElementById(modalOrId) : modalOrId;
        if (!modal) return;
        modal.classList.remove('is-open');
        modal.hidden = true;
        const anyOpen = Array.from(document.querySelectorAll('.bf-modal')).some((m) => !m.hidden);
        if (!anyOpen) {
            document.documentElement.classList.remove('bf-modal-open');
            document.body.classList.remove('bf-modal-open');
        }
    }

    function bindModalDismiss() {
        document.querySelectorAll('.bf-modal').forEach((modal) => {
            modal.addEventListener('click', (event) => {
                if (event.target.closest('[data-modal-close]')) {
                    closeModal(modal);
                }
            });
        });

        document.addEventListener('keydown', (event) => {
            if (event.key !== 'Escape') return;
            const openSelectMenus = Array.from(document.querySelectorAll('.bf-cselect__menu:not([hidden])'));
            if (openSelectMenus.length > 0) {
                if (closeAllCustomSelects) closeAllCustomSelects();
                return;
            }
            const openModals = Array.from(document.querySelectorAll('.bf-modal:not([hidden])'));
            if (openModals.length > 0) {
                closeModal(openModals[openModals.length - 1]);
            }
        });
    }

    let closeAllCustomSelects = null;

    /**
     * Replaces native <select class="bf-select"> rendering with a custom aligned dropdown
     * while keeping <select>.value and 'change' events 100% compatible.
     */
    function enhanceSelectControls() {
        const nativeDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
        const activeInstances = [];

        const closeAll = (exceptMenu) => {
            activeInstances.forEach((inst) => {
                if (inst.menu !== exceptMenu && !inst.menu.hidden) {
                    inst.menu.hidden = true;
                    inst.trigger.setAttribute('aria-expanded', 'false');
                }
            });
        };
        closeAllCustomSelects = () => closeAll(null);

        document.querySelectorAll('select.bf-select').forEach((sel) => {
            if (sel.dataset.bfEnhanced === '1') return;
            sel.dataset.bfEnhanced = '1';

            const wrap = document.createElement('div');
            wrap.className = 'bf-cselect';
            if (sel.classList.contains('bf-select--full')) {
                wrap.classList.add('bf-cselect--full');
            }

            sel.parentNode.insertBefore(wrap, sel);
            wrap.appendChild(sel);
            sel.classList.add('bf-select--sr');
            sel.tabIndex = -1;
            sel.setAttribute('aria-hidden', 'true');

            const trigger = document.createElement('button');
            trigger.type = 'button';
            trigger.className = 'bf-cselect__trigger';
            trigger.setAttribute('aria-haspopup', 'listbox');
            trigger.setAttribute('aria-expanded', 'false');
            const ariaLabel = sel.getAttribute('aria-label');
            if (ariaLabel) trigger.setAttribute('aria-label', ariaLabel);

            const labelEl = document.createElement('span');
            labelEl.className = 'bf-cselect__label';
            trigger.appendChild(labelEl);
            trigger.insertAdjacentHTML('beforeend',
                '<svg class="bf-cselect__arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>');
            wrap.appendChild(trigger);

            const menu = document.createElement('div');
            menu.className = 'bf-cselect__menu';
            menu.setAttribute('role', 'listbox');
            menu.hidden = true;
            document.body.appendChild(menu);

            const syncUI = () => {
                const selectedOpt = sel.options[sel.selectedIndex] || sel.options[0];
                labelEl.textContent = selectedOpt ? selectedOpt.textContent : '';
                menu.innerHTML = Array.from(sel.options).map((opt) => {
                    const active = opt.value === sel.value;
                    return `<button type="button" class="bf-cselect__option ${active ? 'is-selected' : ''}" role="option" aria-selected="${active ? 'true' : 'false'}" data-value="${escapeHtml(opt.value)}"><span>${escapeHtml(opt.textContent)}</span></button>`;
                }).join('');
            };

            if (nativeDesc && nativeDesc.get && nativeDesc.set) {
                Object.defineProperty(sel, 'value', {
                    configurable: true,
                    get() { return nativeDesc.get.call(sel); },
                    set(val) {
                        nativeDesc.set.call(sel, val);
                        syncUI();
                    },
                });
            }

            sel.addEventListener('change', syncUI);

            const positionMenu = () => {
                const rect = trigger.getBoundingClientRect();
                const viewportH = global.innerHeight || document.documentElement.clientHeight || 800;
                const spaceBelow = viewportH - rect.bottom - 12;
                const spaceAbove = rect.top - 12;
                const width = Math.max(rect.width, 168);
                menu.style.minWidth = `${Math.round(width)}px`;
                menu.style.maxWidth = `${Math.max(Math.round(width), 280)}px`;
                const left = Math.min(Math.max(8, rect.left), Math.max(8, (global.innerWidth || 1200) - width - 8));
                menu.style.left = `${Math.round(left)}px`;

                if (spaceBelow < 180 && spaceAbove > spaceBelow) {
                    menu.style.top = 'auto';
                    menu.style.bottom = `${Math.round(viewportH - rect.top + 6)}px`;
                    menu.style.maxHeight = `${Math.max(120, Math.min(280, Math.round(spaceAbove)))}px`;
                } else {
                    menu.style.bottom = 'auto';
                    menu.style.top = `${Math.round(rect.bottom + 6)}px`;
                    menu.style.maxHeight = `${Math.max(120, Math.min(280, Math.round(spaceBelow)))}px`;
                }
            };

            trigger.addEventListener('click', (e) => {
                e.stopPropagation();
                const willOpen = menu.hidden;
                closeAll(willOpen ? menu : null);
                if (willOpen) {
                    syncUI();
                    positionMenu();
                    menu.hidden = false;
                    trigger.setAttribute('aria-expanded', 'true');
                } else {
                    menu.hidden = true;
                    trigger.setAttribute('aria-expanded', 'false');
                }
            });

            menu.addEventListener('click', (e) => {
                const optBtn = e.target.closest('.bf-cselect__option');
                if (!optBtn) return;
                e.stopPropagation();
                const nextVal = optBtn.dataset.value;
                if (nativeDesc && nativeDesc.set) {
                    nativeDesc.set.call(sel, nextVal);
                } else {
                    sel.value = nextVal;
                }
                syncUI();
                closeAll(null);
                sel.dispatchEvent(new Event('change', { bubbles: true }));
            });

            syncUI();
            activeInstances.push({ sel, wrap, trigger, menu });
        });

        document.addEventListener('click', (e) => {
            if (!e.target.closest('.bf-cselect') && !e.target.closest('.bf-cselect__menu')) {
                closeAll(null);
            }
        });
        global.addEventListener('resize', () => closeAll(null));
        document.addEventListener('scroll', (e) => {
            if (e.target && e.target.closest && e.target.closest('.bf-cselect__menu')) return;
            closeAll(null);
        }, { passive: true, capture: true });
    }

    // ==========================================================================
    // ПРОФИЛЬ И РОЛИ
    // ==========================================================================

    function getActiveUsername() {
        if (state.realAuth && state.realAuth.authenticated && state.realAuth.username) {
            return state.realAuth.username;
        }
        return state.role === 'Admin' ? 'Dima_Admin' : 'Dima';
    }

    function syncProfileHero() {
        const username = getActiveUsername();
        const isAdmin = state.role === 'Admin';
        const pm = global.BochflixProfileModal;
        const initials = pm && pm.getInitials ? pm.getInitials(username) : username.slice(0, 2).toUpperCase();
        const style = pm && pm.getAvatarStyle
            ? pm.getAvatarStyle(username)
            : { background: AVATAR_PRESETS[7].bg, textColor: '#ffffff', isLight: false, selection: { type: 'preset', id: 'indigo' } };

        const avatarEl = document.getElementById('heroAvatar');
        const lettersEl = document.getElementById('heroAvatarLetters');
        const nameEl = document.getElementById('heroUsername');
        const roleBadge = document.getElementById('heroRoleBadge');
        const roleTextEl = document.getElementById('heroRoleText');

        if (lettersEl) lettersEl.textContent = initials;
        if (nameEl) nameEl.textContent = username;
        if (avatarEl) {
            avatarEl.style.background = style.background;
            avatarEl.style.color = style.textColor;
        }
        if (roleBadge) {
            roleBadge.hidden = false;
            roleBadge.classList.toggle('bf-role-badge--user', !isAdmin);
        }
        if (roleTextEl) {
            roleTextEl.textContent = isAdmin ? 'Администратор' : 'Пользователь';
        }

        // Для обычного пользователя админская полоса вкладок скрыта полностью (остаётся чистый профиль)
        document.querySelectorAll('[data-admin-only]').forEach((el) => {
            if (el.classList.contains('bf-panel')) {
                el.hidden = !isAdmin || el.dataset.panel !== state.activeTab;
            } else {
                el.hidden = !isAdmin;
            }
        });

        setActiveTab(isAdmin ? state.activeTab : 'overview');
        renderAvatarSwatches(username, style.selection);
    }

    function renderAvatarSwatches(username, selection) {
        const wrap = document.getElementById('profilePageSwatches');
        if (!wrap) return;
        wrap.innerHTML = '';

        AVATAR_PRESETS.forEach((preset) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'profile-bg-swatch';
            btn.style.background = preset.bg;
            btn.title = preset.label;
            btn.setAttribute('aria-label', `Фон: ${preset.label}`);
            const isActive = selection && selection.type === 'preset' && selection.id === preset.id;
            btn.classList.toggle('is-active', isActive);
            btn.addEventListener('click', () => {
                if (global.BochflixProfileModal && global.BochflixProfileModal.setPreset) {
                    global.BochflixProfileModal.setPreset(username, preset.id);
                }
                syncProfileHero();
            });
            wrap.appendChild(btn);
        });

        const customWrap = document.createElement('label');
        customWrap.className = 'profile-bg-swatch profile-bg-swatch--custom';
        customWrap.title = 'Свой цвет';
        if (selection && selection.type === 'custom') customWrap.classList.add('is-active');
        customWrap.innerHTML = `
            <span class="profile-bg-swatch__custom-inner" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round">
                    <line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>
                </svg>
            </span>
            <input type="color" class="profile-bg-swatch__native" aria-label="Свой цвет аватара">
        `;
        const colorInput = customWrap.querySelector('input[type="color"]');
        if (colorInput) {
            if (selection && selection.type === 'custom' && selection.color) {
                colorInput.value = selection.color;
            }
            colorInput.addEventListener('input', (e) => {
                if (global.BochflixProfileModal && global.BochflixProfileModal.setCustomColor) {
                    global.BochflixProfileModal.setCustomColor(username, e.target.value);
                }
                syncProfileHero();
            });
        }
        wrap.appendChild(customWrap);
    }

    function setActiveTab(tabName) {
        if (state.role !== 'Admin') tabName = 'overview';
        state.activeTab = tabName;

        document.querySelectorAll('#workspaceTabs .bf-tab').forEach((btn) => {
            const active = btn.dataset.tab === tabName;
            btn.classList.toggle('is-active', active);
            btn.setAttribute('aria-selected', active ? 'true' : 'false');
        });

        document.querySelectorAll('.bf-panel[data-panel]').forEach((panel) => {
            const isAdminPanel = panel.hasAttribute('data-admin-only');
            panel.hidden = !(panel.dataset.panel === tabName && (!isAdminPanel || state.role === 'Admin'));
        });
    }

    // ==========================================================================
    // ПОИСКОВО-ОРИЕНТИРОВАННЫЙ РЕНДЕРИНГ СТРОК (БЕЗ КАРТОЧЕК И БЕЗ ЛИШНИХ ЗАПРОСОВ)
    // ==========================================================================

    let adminMovieSearchTimer = null;
    let adminMovieSearchAbort = null;

    function scheduleAdminMovieSearch() {
        if (adminMovieSearchTimer !== null) {
            clearTimeout(adminMovieSearchTimer);
            adminMovieSearchTimer = null;
        }
        if (adminMovieSearchAbort) {
            try { adminMovieSearchAbort.abort(); } catch (_) {}
            adminMovieSearchAbort = null;
        }
        const q = state.moviesQuery.trim();
        const typeFilter = state.moviesTypeFilter;
        if (!q || !state.adminAuth.elevated) {
            state.moviesServerSearch = null;
            return;
        }

        adminMovieSearchTimer = setTimeout(async () => {
            adminMovieSearchAbort = new AbortController();
            try {
                const qs = new URLSearchParams({ q, type: typeFilter, limit: '200' });
                const payload = await adminJsonRequest(`/admin/api/movies?${qs.toString()}`, {
                    signal: adminMovieSearchAbort.signal,
                });
                if (state.moviesQuery.trim() !== q || state.moviesTypeFilter !== typeFilter) return;
                state.moviesServerSearch = {
                    query: q,
                    type: typeFilter,
                    items: Array.isArray(payload.items) ? payload.items.map(normalizeMovie) : [],
                    correctedQuery: payload.corrected_query || null,
                    matchType: payload.match_type || 'none',
                };
                renderMoviesSearchRows();
            } catch (err) {
                if (err && err.name === 'AbortError') return;
            }
        }, 180);
    }

    function renderMoviesSearchRows() {
        const promptEl = document.getElementById('adminMoviesPrompt');
        const rowsEl = document.getElementById('adminMoviesRows');
        const emptyEl = document.getElementById('adminMoviesEmpty');
        const moreWrap = document.getElementById('adminMoviesMoreWrap');
        if (!promptEl || !rowsEl || !emptyEl || !moreWrap) return;

        const q = state.moviesQuery.trim();
        const hasCriteria = q.length > 0 || state.moviesTypeFilter !== 'all';

        if (!hasCriteria) {
            promptEl.hidden = false;
            rowsEl.hidden = true;
            emptyEl.hidden = true;
            moreWrap.hidden = true;
            return;
        }

        promptEl.hidden = true;

        const typeFiltered = state.movies.filter((m) => {
            if (state.moviesTypeFilter === 'movie' && m.is_series) return false;
            if (state.moviesTypeFilter === 'series' && !m.is_series) return false;
            return true;
        });

        let items = typeFiltered;
        let correctedQuery = null;
        let matchType = 'none';
        let highlightTerm = '';

        if (q) {
            const srv = state.moviesServerSearch;
            if (srv && srv.query === q && srv.type === state.moviesTypeFilter) {
                items = srv.items;
                correctedQuery = srv.correctedQuery;
                matchType = srv.matchType;
                highlightTerm = correctedQuery || q;
            } else {
                const localRes = smartCascadeSearch(
                    typeFiltered,
                    q,
                    (m) => [m.title, m.original_title, m.pnr, m.imdb_id]
                );
                items = localRes.items;
                correctedQuery = localRes.correctedQuery;
                matchType = localRes.matchType;
                highlightTerm = localRes.highlightTerm;
            }
        }

        if (!q || state.moviesSort !== 'newest') {
            items = items.slice().sort((a, b) => {
                if (state.moviesSort === 'title_asc') return a.title.localeCompare(b.title, 'ru');
                if (state.moviesSort === 'year_desc') return (b.year || 0) - (a.year || 0);
                if (state.moviesSort === 'rating_desc') return (b.rating || 0) - (a.rating || 0);
                return (b.id || 0) - (a.id || 0);
            });
        }

        if (items.length === 0) {
            rowsEl.hidden = true;
            moreWrap.hidden = true;
            emptyEl.hidden = false;
            return;
        }

        emptyEl.hidden = true;
        rowsEl.hidden = false;

        const visible = items.slice(0, state.moviesLimit);
        moreWrap.hidden = items.length <= state.moviesLimit;

        const hintHtml = q ? renderSearchHintHtml(matchType, correctedQuery) : '';
        rowsEl.innerHTML = hintHtml + visible.map((m) => {
            const poster = resolveMediaUrl(m.poster_url, DEFAULT_POSTER);
            const epCount = (m.episodes || []).length;
            const kindLabel = m.is_series ? `Сериал (${epCount} сер.)` : 'Фильм';
            const titleHtml = highlightTerm ? highlightSearchMatch(m.title, highlightTerm) : escapeHtml(m.title);
            const subParts = [
                m.original_title
                    ? (highlightTerm ? highlightSearchMatch(m.original_title, highlightTerm) : escapeHtml(m.original_title))
                    : null,
                highlightTerm ? highlightSearchMatch(m.pnr, highlightTerm) : escapeHtml(m.pnr),
                escapeHtml(kindLabel),
                m.year ? escapeHtml(String(m.year)) : null,
                m.quality ? escapeHtml(m.quality) : null,
                m.rating != null ? `★ ${escapeHtml(Number(m.rating).toFixed(1))}` : null,
            ].filter(Boolean).join(' · ');

            return `
                <div class="bf-search-row" data-pnr="${escapeHtml(m.pnr)}">
                    <div class="bf-search-row__left">
                        <img src="${escapeHtml(poster)}" alt="" class="bf-search-row__thumb" loading="lazy" onerror="this.src='${DEFAULT_POSTER}'">
                        <div class="bf-search-row__main">
                            <div class="bf-search-row__title-line">
                                <span class="bf-search-row__title">${titleHtml}</span>
                            </div>
                            <div class="bf-search-row__sub">${subParts}</div>
                        </div>
                    </div>
                    <div class="bf-search-row__actions">
                        <button type="button" class="bf-btn bf-btn--secondary bf-btn--sm" data-action="edit-movie" data-pnr="${escapeHtml(m.pnr)}">Править</button>
                        ${m.is_series ? `<button type="button" class="bf-btn bf-btn--secondary bf-btn--sm" data-action="manage-episodes" data-pnr="${escapeHtml(m.pnr)}">Серии</button>` : ''}
                        <button type="button" class="bf-btn bf-btn--danger bf-btn--sm" data-action="delete-movie" data-pnr="${escapeHtml(m.pnr)}">Удалить</button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function countMoviesInCategory(catId) {
        let n = 0;
        state.movies.forEach((m) => {
            if ((m.category_ids || []).includes(catId)) n += 1;
        });
        return n;
    }

    function renderCategoriesSearchRows() {
        const rowsEl = document.getElementById('adminCategoriesRows');
        const emptyEl = document.getElementById('adminCategoriesEmpty');
        if (!rowsEl || !emptyEl) return;

        const q = state.categoriesQuery.trim();
        let items = state.categories.slice();
        let correctedQuery = null;
        let matchType = 'none';
        let highlightTerm = '';

        if (q) {
            const res = smartCascadeSearch(state.categories, q, (c) => [c.name, c.slug]);
            items = res.items;
            correctedQuery = res.correctedQuery;
            matchType = res.matchType;
            highlightTerm = res.highlightTerm;
        }

        if (!q || state.categoriesSort !== 'id_asc') {
            items = items.slice().sort((a, b) => {
                if (state.categoriesSort === 'name_asc') return a.name.localeCompare(b.name, 'ru');
                if (state.categoriesSort === 'count_desc') return countMoviesInCategory(b.id) - countMoviesInCategory(a.id);
                return a.id - b.id;
            });
        }

        if (items.length === 0) {
            rowsEl.hidden = true;
            emptyEl.hidden = false;
            return;
        }

        emptyEl.hidden = true;
        rowsEl.hidden = false;

        const hintHtml = q ? renderSearchHintHtml(matchType, correctedQuery) : '';
        rowsEl.innerHTML = hintHtml + items.map((cat) => {
            const cnt = countMoviesInCategory(cat.id);
            const iconSrc = resolveMediaUrl(cat.icon_url || cat.icon_path, DEFAULT_CAT_ICON);
            const nameHtml = highlightTerm ? highlightSearchMatch(cat.name, highlightTerm) : escapeHtml(cat.name);
            const slugHtml = highlightTerm ? highlightSearchMatch(cat.slug, highlightTerm) : escapeHtml(cat.slug);
            return `
                <div class="bf-search-row bf-search-row--category" data-cat-id="${cat.id}">
                    <span class="bf-badge bf-cat-count-corner ${cnt > 0 ? 'bf-badge--ok' : 'bf-badge--warn'}" title="Количество фильмов">${cnt}</span>
                    <div class="bf-search-row__left">
                        <img src="${escapeHtml(iconSrc)}" alt="" class="bf-search-row__thumb bf-search-row__thumb--icon" onerror="this.src='${DEFAULT_CAT_ICON}'">
                        <div class="bf-search-row__main">
                            <div class="bf-search-row__title-line">
                                <span class="bf-search-row__title">${nameHtml}</span>
                            </div>
                            <div class="bf-search-row__sub">ID: ${cat.id} · slug: ${slugHtml}</div>
                        </div>
                    </div>
                    <div class="bf-search-row__actions">
                        <button type="button" class="bf-btn bf-btn--secondary bf-btn--sm" data-action="edit-category" data-cat-id="${cat.id}">Редактировать</button>
                        <button type="button" class="bf-btn bf-btn--ghost bf-btn--sm" data-action="add-movie-to-cat" data-cat-id="${cat.id}">+ Фильм</button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderShortsSearchRows() {
        const promptEl = document.getElementById('adminShortsPrompt');
        const rowsEl = document.getElementById('adminShortsRows');
        const emptyEl = document.getElementById('adminShortsEmpty');
        if (!promptEl || !rowsEl || !emptyEl) return;

        const q = state.shortsQuery.trim();
        const hasCriteria = q.length > 0 || state.shortsStatusFilter !== 'all';

        if (!hasCriteria) {
            promptEl.hidden = false;
            rowsEl.hidden = true;
            emptyEl.hidden = true;
            return;
        }

        promptEl.hidden = true;

        const statusFiltered = state.shorts.filter((s) => (
            state.shortsStatusFilter === 'all' || s.status === state.shortsStatusFilter
        ));

        let items = statusFiltered;
        let correctedQuery = null;
        let matchType = 'none';
        let highlightTerm = '';

        if (q) {
            const res = smartCascadeSearch(
                statusFiltered,
                q,
                (s) => [s.title, s.original_title, s.pnr, s.description, s.path]
            );
            items = res.items;
            correctedQuery = res.correctedQuery;
            matchType = res.matchType;
            highlightTerm = res.highlightTerm;
        }

        if (items.length === 0) {
            rowsEl.hidden = true;
            emptyEl.hidden = false;
            return;
        }

        emptyEl.hidden = true;
        rowsEl.hidden = false;

        const hintHtml = q ? renderSearchHintHtml(matchType, correctedQuery) : '';
        rowsEl.innerHTML = hintHtml + items.map((s) => {
            const movie = state.movies.find((m) => m.id === s.movie_id);
            const poster = resolveMediaUrl(movie && movie.poster_url, DEFAULT_POSTER);
            const badge = s.status === 'ok'
                ? '<span class="bf-badge bf-badge--ok">OK</span>'
                : s.status === 'needs_remux'
                    ? '<span class="bf-badge bf-badge--warn">Нужен remux</span>'
                    : '<span class="bf-badge bf-badge--err">Отсутствует</span>';
            const titleHtml = highlightTerm ? highlightSearchMatch(s.title, highlightTerm) : escapeHtml(s.title);
            const pnrHtml = highlightTerm ? highlightSearchMatch(s.pnr, highlightTerm) : escapeHtml(s.pnr);
            const descHtml = s.description
                ? (highlightTerm ? highlightSearchMatch(s.description, highlightTerm) : escapeHtml(s.description))
                : 'Без описания';

            return `
                <div class="bf-search-row" data-short-id="${s.shorts_id}">
                    <div class="bf-search-row__left">
                        <img src="${escapeHtml(poster)}" alt="" class="bf-search-row__thumb bf-search-row__thumb--short" onerror="this.src='${DEFAULT_POSTER}'">
                        <div class="bf-search-row__main">
                            <div class="bf-search-row__title-line">
                                <span class="bf-search-row__title">#${s.shorts_id} · ${titleHtml} [${pnrHtml}]</span>
                                ${badge}
                            </div>
                            <div class="bf-search-row__sub">${descHtml} · <code>${escapeHtml(s.path)}</code></div>
                        </div>
                    </div>
                    <div class="bf-search-row__actions">
                        <button type="button" class="bf-btn bf-btn--secondary bf-btn--sm" data-action="edit-short" data-short-id="${s.shorts_id}">Описание</button>
                        ${s.status === 'needs_remux' ? `<button type="button" class="bf-btn bf-btn--secondary bf-btn--sm" data-action="remux-short" data-short-id="${s.shorts_id}">Remux</button>` : ''}
                        <button type="button" class="bf-btn bf-btn--danger bf-btn--sm" data-action="delete-short" data-short-id="${s.shorts_id}">Удалить</button>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderErrorsAndStorage() {
        const listEl = document.getElementById('adminErrorsList');
        const badgeEl = document.getElementById('errorsCountBadge');

        if (state.storage) {
            const total = Math.max(1, Number(state.storage.total_bytes) || 0);
            const applyRow = (sizeId, barId, bytes) => {
                const val = Number(bytes) || 0;
                const sEl = document.getElementById(sizeId);
                const bEl = document.getElementById(barId);
                if (sEl) sEl.textContent = formatBytes(val);
                if (bEl) {
                    const pct = val > 0 ? Math.max(2, Math.min(100, Math.round((val / total) * 100))) : 0;
                    bEl.style.width = `${pct}%`;
                }
            };
            applyRow('storageMoviesSize', 'storageMoviesBar', state.storage.movies_bytes);
            applyRow('storageTrailersSize', 'storageTrailersBar', state.storage.trailers_bytes);
            applyRow('storageShortsSize', 'storageShortsBar', state.storage.shorts_bytes);
            applyRow('storageImagesSize', 'storageImagesBar', state.storage.images_bytes);
        }

        if (!listEl) return;

        const allErrors = (state.errors || []).map((err, idx) => {
            let actionLabel = '';
            if (err.code === 'ERR_OMDB_SYNC') actionLabel = 'Повторить OMDb';
            else if (err.code === 'ERR_FRAGMENTED_MP4') actionLabel = 'Перепаковать (faststart)';
            else if (err.code === 'ERR_MISSING_ICON') actionLabel = 'Исправить иконки';
            else if (err.target_type === 'movie' || err.target_type === 'series') actionLabel = 'Открыть в редакторе';
            return Object.assign({ id: `${err.code}_${err.target_id || idx}` }, err, { actionLabel });
        });

        if (badgeEl) {
            badgeEl.textContent = String(allErrors.length);
            badgeEl.className = `bf-badge ${allErrors.length > 0 ? 'bf-badge--err' : 'bf-badge--ok'}`;
        }

        if (allErrors.length === 0) {
            listEl.innerHTML = '<div class="bf-errors-empty">Ошибок не обнаружено — все медиафайлы и таблицы в норме.</div>';
            return;
        }

        listEl.innerHTML = allErrors.map((err) => `
            <div class="bf-error-item">
                <div class="bf-error-item__head">
                    <span class="bf-error-item__title">${escapeHtml(err.title)}</span>
                    <span class="bf-badge bf-badge--err">${escapeHtml(err.code)}</span>
                </div>
                <div class="bf-error-item__msg">${escapeHtml(err.message)}</div>
                ${err.actionLabel ? `
                    <div class="bf-btn-group">
                        <button type="button" class="bf-btn bf-btn--secondary bf-btn--sm"
                                data-action="resolve-error"
                                data-err-code="${escapeHtml(err.code)}"
                                data-err-type="${escapeHtml(err.target_type || '')}"
                                data-err-target="${escapeHtml(err.target_id || '')}">
                            ${escapeHtml(err.actionLabel)}
                        </button>
                    </div>
                ` : ''}
            </div>
        `).join('');
    }

    function renderAllAdmin() {
        renderMoviesSearchRows();
        renderCategoriesSearchRows();
        renderShortsSearchRows();
        renderErrorsAndStorage();
    }

    // ==========================================================================
    // МАСТЕР ДОБАВЛЕНИЯ ФИЛЬМА / СЕРИАЛА (4 ШАГА)
    // ==========================================================================

    function openAddMovieWizard(preselectedCatId) {
        state.wizard = {
            step: 1,
            isSeries: false,
            pnr: generatePnr(),
            videoFile: null,
            selectedCategories: preselectedCatId ? [Number(preselectedCatId)] : [state.categories[0] ? state.categories[0].id : 1],
            catSearch: '',
            slotFiles: {},
            slotUrls: {},
            running: false,
        };

        document.getElementById('wizPnrInput').value = state.wizard.pnr;
        ['wizTitle', 'wizOriginalTitle', 'wizDescription', 'wizPlot', 'wizDuration', 'wizEpTitle', 'wizImdbQuery', 'wizYear', 'wizRating',
            'wizCategorySearch', 'urlWizPoster', 'urlWizDesktop', 'urlWizMobile', 'urlWizLogo', 'urlWizTrailer'].forEach((id) => {
            const el = document.getElementById(id);
            if (el) el.value = '';
        });
        document.getElementById('wizEpSeason').value = '1';
        document.getElementById('wizEpNumber').value = '1';
        document.getElementById('wizQuality').value = 'FHD';
        document.getElementById('wizCategoryTag').value = 'new_popular';
        document.getElementById('wizRatingManual').checked = false;
        document.getElementById('wizParsedVideoCard').hidden = true;
        document.getElementById('wizOmdbResults').hidden = true;
        document.getElementById('wizErrorRecovery').hidden = true;

        document.getElementById('prevWizPoster').src = DEFAULT_POSTER;
        document.getElementById('prevWizDesktop').src = DEFAULT_BANNER;
        document.getElementById('prevWizMobile').src = DEFAULT_MOBILE_BANNER;
        const logoPrev = document.getElementById('prevWizLogo');
        logoPrev.src = '../IMAGES/logos/kino-logo.png';
        logoPrev.classList.add('is-placeholder');

        ['errWizPnr', 'errWizVideo', 'errWizTitle', 'errWizDescription', 'errWizCategories',
            'errSlotPoster', 'errSlotDesktop', 'errSlotMobile', 'errSlotLogo', 'errSlotTrailer'].forEach((id) => showFieldError(id, ''));

        resetWizardPipelineUI();
        setWizardContentType(false);
        updateWizardMediaPaths();
        renderWizardCategoriesPicker();
        goToWizardStep(1);
        openModal('adminMovieWizardModal');
    }

    function setWizardContentType(isSeries) {
        state.wizard.isSeries = Boolean(isSeries);
        document.querySelectorAll('[data-content-type]').forEach((btn) => {
            btn.classList.toggle('is-active', (btn.dataset.contentType === 'series') === state.wizard.isSeries);
        });
        document.getElementById('wizSeriesFields').hidden = !state.wizard.isSeries;
        document.getElementById('wizVideoLabel').textContent = state.wizard.isSeries
            ? 'Видеофайл первой серии сериала'
            : 'Исходный видеофайл фильма';
    }

    function updateWizardMediaPaths() {
        const pnr = (document.getElementById('wizPnrInput').value || state.wizard.pnr || 'PNR').trim().toUpperCase();
        document.getElementById('pathWizPoster').textContent = `/media/posters/${pnr}_poster.webp`;
        document.getElementById('pathWizDesktop').textContent = `/media/banners/${pnr}_desktop.webp`;
        document.getElementById('pathWizMobile').textContent = `/media/banners/${pnr}_mobile.webp`;
        document.getElementById('pathWizLogo').textContent = (state.wizard.slotFiles.logo || document.getElementById('urlWizLogo').value)
            ? `/media/logos/${pnr}_logo.webp`
            : 'Текстовый заголовок';
        document.getElementById('pathWizTrailer').textContent = `/media/trailers/${pnr}_trailer.mp4`;
    }

    /** Renders a selected-items pill row and a searchable list of categories. */
    function renderCategoryListPicker(selectedIds, searchQuery, selectedEl, listEl) {
        if (selectedEl) {
            const selectedCats = selectedIds
                .map((id) => state.categories.find((c) => c.id === id))
                .filter(Boolean);
            selectedEl.innerHTML = selectedCats.length > 0
                ? selectedCats.map((c) => {
                    const icon = resolveMediaUrl(c.icon_url || c.icon_path, DEFAULT_CAT_ICON);
                    return `
                        <button type="button" class="bf-selected-pill" data-remove-cat="${c.id}">
                            <img src="${escapeHtml(icon)}" alt="" onerror="this.src='${DEFAULT_CAT_ICON}'">
                            <span>${escapeHtml(c.name)}</span>
                            <span class="bf-selected-pill__x" aria-hidden="true">&times;</span>
                        </button>
                    `;
                }).join('')
                : '<span class="bf-selected-strip__empty">Ничего не выбрано — выберите категории из списка ниже</span>';
        }

        if (listEl) {
            const q = String(searchQuery || '').trim();
            const searchRes = q
                ? smartCascadeSearch(state.categories, q, (c) => [c.name, c.slug])
                : { items: state.categories, correctedQuery: null, matchType: 'none', highlightTerm: '' };
            const filtered = searchRes.items;
            const hintHtml = q ? renderSearchHintHtml(searchRes.matchType, searchRes.correctedQuery) : '';
            listEl.innerHTML = filtered.length > 0
                ? hintHtml + filtered.map((c) => {
                    const selected = selectedIds.includes(c.id);
                    const icon = resolveMediaUrl(c.icon_url || c.icon_path, DEFAULT_CAT_ICON);
                    const nameHtml = searchRes.highlightTerm ? highlightSearchMatch(c.name, searchRes.highlightTerm) : escapeHtml(c.name);
                    const slugHtml = searchRes.highlightTerm ? highlightSearchMatch(c.slug, searchRes.highlightTerm) : escapeHtml(c.slug);
                    return `
                        <button type="button" class="bf-list-picker__row ${selected ? 'is-selected' : ''}"
                            role="option" aria-selected="${selected ? 'true' : 'false'}" data-pick-cat="${c.id}">
                            <span class="bf-list-picker__left">
                                <img src="${escapeHtml(icon)}" alt="" onerror="this.src='${DEFAULT_CAT_ICON}'">
                                <span>${nameHtml}</span>
                                <span class="bf-list-picker__slug">(${slugHtml})</span>
                            </span>
                            <span class="bf-list-picker__state">${selected ? '✓ Выбрано' : '+ Добавить'}</span>
                        </button>
                    `;
                }).join('')
                : '<div class="bf-hint">Категории по запросу не найдены.</div>';
        }
    }

    function renderWizardCategoriesPicker() {
        renderCategoryListPicker(
            state.wizard.selectedCategories,
            state.wizard.catSearch,
            document.getElementById('wizSelectedCategories'),
            document.getElementById('wizCategoryList')
        );
    }

    function renderEditCategoriesPicker() {
        renderCategoryListPicker(
            state.editingMovieCategories,
            state.editingMovieCatSearch,
            document.getElementById('editSelectedCategories'),
            document.getElementById('editCategoryList')
        );
    }

    function handleWizardVideoSelected(file) {
        showFieldError('errWizVideo', '');
        if (!file) return;
        const allowed = ['.mp4', '.mkv', '.mov', '.webm', '.avi', '.m4v'];
        const ext = file.name.includes('.') ? file.name.slice(file.name.lastIndexOf('.')).toLowerCase() : '';
        if (!allowed.includes(ext)) {
            showFieldError('errWizVideo', `Неподдерживаемый формат «${ext || 'неизвестно'}». Разрешены: MP4, MKV, MOV, WebM, AVI.`);
            return;
        }
        if (file.size === 0) {
            showFieldError('errWizVideo', 'Выбран пустой файл (0 байт).');
            return;
        }

        state.wizard.videoFile = file;
        const card = document.getElementById('wizParsedVideoCard');
        const nameEl = document.getElementById('wizVideoFileName');
        const metaEl = document.getElementById('wizVideoFileMeta');
        card.hidden = false;
        nameEl.textContent = file.name;
        metaEl.textContent = `${formatBytes(file.size)} · чтение метаданных...`;

        const titleInput = document.getElementById('wizTitle');
        if (titleInput && !titleInput.value.trim()) {
            const stem = file.name.replace(/\.[^.]+$/, '').replace(/[._]+/g, ' ').trim();
            titleInput.value = stem.charAt(0).toUpperCase() + stem.slice(1);
        }

        const probeVideo = document.createElement('video');
        probeVideo.preload = 'metadata';
        const objectUrl = URL.createObjectURL(file);
        probeVideo.onloadedmetadata = () => {
            const dur = formatDurationSeconds(probeVideo.duration);
            const qual = mapResolutionToLabel(probeVideo.videoWidth, probeVideo.videoHeight);
            metaEl.textContent = `${formatBytes(file.size)} · ${probeVideo.videoWidth}×${probeVideo.videoHeight} · ${dur} (${qual})`;
            document.getElementById('wizDuration').value = dur;
            document.getElementById('wizQuality').value = qual;
            URL.revokeObjectURL(objectUrl);
        };
        probeVideo.onerror = () => {
            metaEl.textContent = `${formatBytes(file.size)} · метаданные будут извлечены на сервере`;
            if (!document.getElementById('wizDuration').value) {
                document.getElementById('wizDuration').value = state.wizard.isSeries ? '45 мин' : '1 ч 50 мин';
            }
            URL.revokeObjectURL(objectUrl);
        };
        probeVideo.src = objectUrl;
    }

    function validateWizardStep(step) {
        if (step === 1) {
            const pnrVal = document.getElementById('wizPnrInput').value.trim().toUpperCase();
            if (!isValidPnr(pnrVal)) {
                showFieldError('errWizPnr', 'PNR должен состоять ровно из 6 символов (0–9 и согласные BCDFGHJKLMNPQRSTVWXYZ).');
                return false;
            }
            if (state.movies.some((m) => m.pnr.toUpperCase() === pnrVal)) {
                showFieldError('errWizPnr', `PNR «${pnrVal}» уже существует.`);
                return false;
            }
            state.wizard.pnr = pnrVal;
            showFieldError('errWizPnr', '');
            return true;
        }
        if (step === 3) {
            let ok = true;
            const title = document.getElementById('wizTitle').value.trim();
            const desc = document.getElementById('wizDescription').value.trim();
            if (!title) { showFieldError('errWizTitle', 'Введите название.'); ok = false; } else showFieldError('errWizTitle', '');
            if (!desc) { showFieldError('errWizDescription', 'Заполните описание.'); ok = false; } else showFieldError('errWizDescription', '');
            if (state.wizard.selectedCategories.length === 0) {
                showFieldError('errWizCategories', 'Выберите хотя бы одну категорию.');
                ok = false;
            } else {
                showFieldError('errWizCategories', '');
            }
            return ok;
        }
        return true;
    }

    function renderWizardSummary() {
        const pnr = state.wizard.pnr;
        const title = document.getElementById('wizTitle').value.trim() || 'Без названия';
        const desc = document.getElementById('wizDescription').value.trim();
        const duration = document.getElementById('wizDuration').value.trim() || (state.wizard.isSeries ? '45 мин' : '1 ч 50 мин');
        const quality = document.getElementById('wizQuality').value || 'FHD';
        const year = document.getElementById('wizYear').value.trim();
        const rating = document.getElementById('wizRating').value.trim();
        const catsMap = {};
        state.categories.forEach((c) => { catsMap[c.id] = c.name; });
        const catNames = state.wizard.selectedCategories.map((id) => catsMap[id]).filter(Boolean).join(', ');
        const epSeason = Number(document.getElementById('wizEpSeason').value) || 1;
        const epNum = Number(document.getElementById('wizEpNumber').value) || 1;
        const videoUrl = state.wizard.isSeries
            ? `/movie/video/${pnr}_s${String(epSeason).padStart(2, '0')}e${String(epNum).padStart(2, '0')}.mp4`
            : `/movie/video/${pnr}.mp4`;

        document.getElementById('sumPosterImg').src = document.getElementById('prevWizPoster').src || DEFAULT_POSTER;
        document.getElementById('sumPnrBadge').textContent = pnr;
        document.getElementById('sumQualityBadge').textContent = quality;
        document.getElementById('sumTitle').textContent = title;
        document.getElementById('sumDesc').textContent = desc;

        const rows = [
            ['Тип', state.wizard.isSeries ? `Сериал (S${String(epSeason).padStart(2, '0')}E${String(epNum).padStart(2, '0')})` : 'Фильм'],
            ['Категории', catNames || '—'],
            ['Длит. · Качество', `${duration} · ${quality}`],
            ['Год · Рейтинг', `${year || '—'} · ${rating ? '★ ' + rating : '—'}`],
            ['Видео (Nginx)', videoUrl],
        ];
        document.getElementById('sumMetaList').innerHTML = rows.map(([k, v]) => `
            <div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>
        `).join('');
    }

    function goToWizardStep(step) {
        state.wizard.step = step;
        updateWizardMediaPaths();
        document.querySelectorAll('.bf-wizard-step').forEach((pane) => {
            pane.hidden = Number(pane.dataset.wizardStep) !== step;
        });
        document.querySelectorAll('#wizardStepper .bf-stepper__item').forEach((li) => {
            const idx = Number(li.dataset.stepIndicator);
            li.classList.toggle('is-active', idx === step);
            li.classList.toggle('is-done', idx < step);
        });
        document.getElementById('btnWizPrev').hidden = step === 1;
        document.getElementById('btnWizNext').hidden = step === 4;
        document.getElementById('btnWizSubmit').hidden = step !== 4;
        if (step === 4) renderWizardSummary();
    }

    function resetWizardPipelineUI() {
        document.querySelectorAll('#wizPipelineSteps .bf-pipeline-step').forEach((li) => {
            li.classList.remove('is-running', 'is-done', 'is-error');
            const st = li.querySelector('.bf-pipe-status');
            if (st) st.textContent = 'Ожидает';
        });
        document.getElementById('wizErrorRecovery').hidden = true;
    }

    async function runWizardPipeline() {
        if (state.wizard.running) return;
        state.wizard.running = true;
        const submitBtn = document.getElementById('btnWizSubmit');
        submitBtn.disabled = true;
        resetWizardPipelineUI();

        const setPipeState = (key, cls, label) => {
            const row = document.querySelector(`#wizPipelineSteps .bf-pipeline-step[data-pipe="${key}"]`);
            if (!row) return;
            row.classList.remove('is-running', 'is-done', 'is-error');
            if (cls) row.classList.add(cls);
            const st = row.querySelector('.bf-pipe-status');
            if (st) st.textContent = label;
        };

        const pnr = (document.getElementById('wizPnrInput').value || state.wizard.pnr || '').trim().toUpperCase();
        const epSeason = Number(document.getElementById('wizEpSeason').value) || 1;
        const epNum = Number(document.getElementById('wizEpNumber').value) || 1;
        const epTitle = document.getElementById('wizEpTitle').value.trim() || null;
        const duration = document.getElementById('wizDuration').value.trim() || null;
        const quality = document.getElementById('wizQuality').value || '1080p';
        const imdbRaw = document.getElementById('wizImdbQuery').value.trim();
        const imdbMatch = imdbRaw.match(/tt\d{6,12}/i);

        let activeStage = 'upload';
        try {
            const movieUploads = {};
            let firstEpisodeUploadId = null;

            const queue = [];
            if (state.wizard.videoFile) {
                queue.push({
                    role: 'video',
                    slotKey: state.wizard.isSeries ? '_episode' : 'video',
                    file: state.wizard.videoFile,
                });
            }
            const slotToRole = {
                poster: 'poster',
                desktop: 'desktop',
                mobile: 'mobile',
                logo: 'logo',
                trailer: 'trailer',
            };
            Object.entries(state.wizard.slotFiles || {}).forEach(([slot, file]) => {
                const mapped = slotToRole[slot];
                if (file && mapped) {
                    queue.push({ role: mapped, slotKey: mapped, file });
                }
            });

            if (queue.length > 0) {
                setPipeState('upload', 'is-running', `0 / ${queue.length}`);
                for (let idx = 0; idx < queue.length; idx += 1) {
                    const item = queue[idx];
                    const uid = await uploadFileChunked(item.role, item.file, {
                        pnr,
                        onProgress: (pct) => setPipeState('upload', 'is-running', `${idx + 1}/${queue.length} (${pct}%)`),
                    });
                    if (item.slotKey === '_episode') {
                        firstEpisodeUploadId = uid;
                    } else {
                        movieUploads[item.slotKey] = uid;
                    }
                }
                setPipeState('upload', 'is-done', 'Загружено');
            } else {
                setPipeState('upload', 'is-done', 'Пропущено');
            }

            activeStage = 'video';
            setPipeState('video', 'is-running', 'Обработка...');
            setPipeState('images', 'is-running', 'Конвертация...');
            setPipeState('db', 'is-running', 'Сохранение...');

            const createdMovie = await adminJsonRequest('/admin/api/movies', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    pnr,
                    title: document.getElementById('wizTitle').value.trim(),
                    original_title: document.getElementById('wizOriginalTitle').value.trim() || null,
                    description: document.getElementById('wizDescription').value.trim() || null,
                    plot: document.getElementById('wizPlot').value.trim() || null,
                    year: document.getElementById('wizYear').value ? Number(document.getElementById('wizYear').value) : null,
                    rating: document.getElementById('wizRating').value ? Number(document.getElementById('wizRating').value) : null,
                    imdb_id: imdbMatch ? imdbMatch[0].toLowerCase() : null,
                    quality,
                    duration,
                    is_series: Boolean(state.wizard.isSeries),
                    category_tag: document.getElementById('wizCategoryTag').value || 'none',
                    category_ids: state.wizard.selectedCategories.slice(),
                    uploads: movieUploads,
                }),
            });

            if (state.wizard.isSeries && firstEpisodeUploadId) {
                await adminJsonRequest(`/admin/api/movies/${encodeURIComponent(createdMovie.pnr)}/episodes`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        season: epSeason,
                        episode: epNum,
                        title: epTitle,
                        duration,
                        quality,
                        upload_id: firstEpisodeUploadId,
                    }),
                });
            }

            setPipeState('video', 'is-done', 'Готово');
            setPipeState('images', 'is-done', 'WebP OK');
            setPipeState('db', 'is-done', 'Сохранено');

            state.moviesQuery = createdMovie.title;
            const searchInput = document.getElementById('adminMovieSearch');
            if (searchInput) searchInput.value = createdMovie.title;

            await loadAdminDashboardData();
            closeModal('adminMovieWizardModal');
            showToast(`«${createdMovie.title}» [${createdMovie.pnr}] добавлен в каталог.`, 'ok');
        } catch (err) {
            const detail = (err && err.detail) || {};
            const stage = detail.stage === 'image' ? 'images' : detail.stage === 'database' ? 'db' : detail.stage === 'upload' ? 'upload' : activeStage;
            setPipeState(stage, 'is-error', detail.code || 'Ошибка');
            const errBox = document.getElementById('wizErrorRecovery');
            if (errBox) {
                const msgEl = errBox.querySelector('.bf-error-recovery__msg') || errBox.querySelector('p');
                if (msgEl) msgEl.textContent = err.message || 'Ошибка обработки медиафайла.';
                errBox.hidden = false;
                requestAnimationFrame(() => errBox.scrollIntoView({ behavior: 'smooth', block: 'nearest' }));
            }
            showToast(err.message || 'Ошибка сохранения контента.', 'err');
        } finally {
            state.wizard.running = false;
            submitBtn.disabled = false;
        }
    }

    // ==========================================================================
    // КАТЕГОРИЯ + ПОИСКОВОЕ ДОБАВЛЕНИЕ ФИЛЬМОВ
    // ==========================================================================

    function openCategoryModal(catId) {
        const cat = catId != null ? state.categories.find((c) => c.id === Number(catId)) : null;
        state.editingCategoryId = cat ? cat.id : null;
        state.editingCategoryIconFile = null;
        state.editingCategoryMovieIds = cat
            ? state.movies.filter((m) => (m.category_ids || []).includes(cat.id)).map((m) => m.id)
            : [];

        document.getElementById('catModalTitle').textContent = cat ? `Категория: ${cat.name}` : 'Новая категория';
        document.getElementById('catNameInput').value = cat ? cat.name : '';
        document.getElementById('catSlugInput').value = cat ? cat.slug : '';
        document.getElementById('catMoviesSearch').value = '';
        const catFileEl = document.getElementById('catIconFileInput');
        if (catFileEl) catFileEl.value = '';
        document.getElementById('btnDeleteCategory').hidden = !cat;
        showFieldError('errCatName', '');
        showFieldError('errCatIcon', '');

        state.editingCategoryIcon = cat ? resolveMediaUrl(cat.icon_url || cat.icon_path, DEFAULT_CAT_ICON) : DEFAULT_CAT_ICON;
        updateCategoryIconPreview();
        renderCategoryIconPresets();
        renderCategoryMovieSearchResults('');
        renderCategoryAssignedMovies();
        openModal('adminCategoryModal');
    }

    function updateCategoryIconPreview() {
        const img = document.getElementById('catIconPreview');
        const label = document.getElementById('catIconPathLabel');
        if (img) img.src = state.editingCategoryIcon || DEFAULT_CAT_ICON;
        if (label) {
            label.textContent = state.editingCategoryIcon === DEFAULT_CAT_ICON
                ? 'Дефолтная иконка'
                : state.editingCategoryIcon.startsWith('blob:')
                    ? 'Загруженный файл'
                    : state.editingCategoryIcon;
        }
    }

    function renderCategoryIconPresets() {
        const wrap = document.getElementById('catIconPresets');
        if (!wrap) return;
        wrap.innerHTML = ICON_PRESETS.map((p) => `
            <button type="button" class="bf-icon-preset-btn ${state.editingCategoryIcon === p.path ? 'is-active' : ''}"
                    data-icon-preset="${escapeHtml(p.path)}" title="${escapeHtml(p.label)}">
                <img src="${escapeHtml(p.path)}" alt="${escapeHtml(p.label)}">
            </button>
        `).join('');
    }

    function renderCategoryMovieSearchResults(query) {
        const wrap = document.getElementById('catMovieSearchResults');
        if (!wrap) return;
        const q = String(query || '').trim();
        if (!q) {
            wrap.hidden = true;
            wrap.innerHTML = '';
            return;
        }
        const searchRes = smartCascadeSearch(state.movies, q, (m) => [m.title, m.original_title, m.pnr, m.imdb_id]);
        const matches = searchRes.items.slice(0, 8);
        wrap.hidden = false;
        if (matches.length === 0) {
            wrap.innerHTML = '<div class="bf-hint">Фильмы не найдены</div>';
            return;
        }
        const hintHtml = renderSearchHintHtml(searchRes.matchType, searchRes.correctedQuery);
        wrap.innerHTML = hintHtml + matches.map((m) => {
            const added = state.editingCategoryMovieIds.includes(m.id);
            const poster = resolveMediaUrl(m.poster_url, DEFAULT_POSTER);
            const titleHtml = highlightSearchMatch(m.title, searchRes.highlightTerm);
            const subParts = [
                m.original_title ? highlightSearchMatch(m.original_title, searchRes.highlightTerm) : null,
                highlightSearchMatch(m.pnr, searchRes.highlightTerm),
                m.is_series ? 'Сериал' : 'Фильм',
            ].filter(Boolean).join(' · ');
            return `
                <div class="bf-search-row">
                    <div class="bf-search-row__left">
                        <img src="${escapeHtml(poster)}" alt="" class="bf-search-row__thumb" onerror="this.src='${DEFAULT_POSTER}'">
                        <div class="bf-search-row__main">
                            <div class="bf-search-row__title">${titleHtml}</div>
                            <div class="bf-search-row__sub">${subParts}</div>
                        </div>
                    </div>
                    <button type="button" class="bf-btn ${added ? 'bf-btn--ghost' : 'bf-btn--secondary'} bf-btn--sm"
                            data-cat-toggle-movie="${m.id}">
                        ${added ? 'Убрать' : '+ Добавить'}
                    </button>
                </div>
            `;
        }).join('');
    }

    function renderCategoryAssignedMovies() {
        const wrap = document.getElementById('catAssignedList');
        const countEl = document.getElementById('catAssignedCount');
        if (!wrap || !countEl) return;

        const assigned = state.movies.filter((m) => state.editingCategoryMovieIds.includes(m.id));
        countEl.textContent = String(assigned.length);

        if (assigned.length === 0) {
            wrap.innerHTML = '<div class="bf-hint">Пока нет привязанных фильмов — найдите их через строку поиска выше.</div>';
            return;
        }
        wrap.innerHTML = assigned.map((m) => `
            <div class="bf-search-row">
                <div class="bf-search-row__left">
                    <img src="${escapeHtml(resolveMediaUrl(m.poster_url, DEFAULT_POSTER))}" alt="" class="bf-search-row__thumb" onerror="this.src='${DEFAULT_POSTER}'">
                    <div class="bf-search-row__main">
                        <div class="bf-search-row__title">${escapeHtml(m.title)}</div>
                        <div class="bf-search-row__sub">${escapeHtml(m.pnr)}</div>
                    </div>
                </div>
                <button type="button" class="bf-btn bf-btn--ghost bf-btn--sm" data-cat-toggle-movie="${m.id}">Убрать</button>
            </div>
        `).join('');
    }

    async function saveCategoryFromModal() {
        const name = document.getElementById('catNameInput').value.trim();
        let slug = document.getElementById('catSlugInput').value.trim().toLowerCase().replace(/[^a-z0-9_-]/g, '');

        if (!name) {
            showFieldError('errCatName', 'Название категории обязательно.');
            return;
        }
        if (RESERVED_POPULAR_NAMES.has(name.toLowerCase())) {
            showFieldError('errCatName', '«Новое и популярное» — системный статус фильма, его нельзя создавать как категорию.');
            return;
        }
        const dup = state.categories.find(
            (c) => c.id !== state.editingCategoryId && c.name.trim().toLowerCase() === name.toLowerCase()
        );
        if (dup) {
            showFieldError('errCatName', `Категория «${dup.name}» уже существует.`);
            return;
        }
        showFieldError('errCatName', '');
        if (!slug) slug = slugify(name);

        const saveBtn = document.getElementById('btnSaveCategory');
        if (saveBtn) saveBtn.disabled = true;

        try {
            let uploadId = null;
            if (state.editingCategoryIconFile) {
                uploadId = await uploadFileChunked('icon', state.editingCategoryIconFile);
            }

            let presetIconPath;
            let clearIcon = false;
            if (!uploadId) {
                if (state.editingCategoryIcon === DEFAULT_CAT_ICON) {
                    clearIcon = true;
                } else if (state.editingCategoryIcon && state.editingCategoryIcon.includes('/IMAGES/icons/')) {
                    presetIconPath = `/images/icons/${state.editingCategoryIcon.split('/IMAGES/icons/').pop()}`;
                } else if (state.editingCategoryIcon && state.editingCategoryIcon.startsWith('/images/icons/')) {
                    presetIconPath = state.editingCategoryIcon;
                }
            }

            const selectedSet = new Set(state.editingCategoryMovieIds);
            const moviePnrs = state.movies.filter((m) => selectedSet.has(m.id)).map((m) => m.pnr);

            if (state.editingCategoryId != null) {
                await adminJsonRequest(`/admin/api/categories/${state.editingCategoryId}`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        name,
                        slug,
                        upload_id: uploadId || undefined,
                        icon_path: presetIconPath || undefined,
                        clear_icon: clearIcon,
                        movie_pnrs: moviePnrs,
                    }),
                });
            } else {
                await adminJsonRequest('/admin/api/categories', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        name,
                        slug,
                        upload_id: uploadId || undefined,
                        icon_path: presetIconPath || undefined,
                        movie_pnrs: moviePnrs,
                    }),
                });
            }

            state.categoriesQuery = name;
            const catSearch = document.getElementById('adminCategorySearch');
            if (catSearch) catSearch.value = name;

            await loadAdminDashboardData();
            closeModal('adminCategoryModal');
            showToast(`Категория «${name}» сохранена.`, 'ok');
        } catch (err) {
            showFieldError('errCatName', err.message || 'Не удалось сохранить категорию.');
        } finally {
            if (saveBtn) saveBtn.disabled = false;
        }
    }

    // ==========================================================================
    // МОДАЛКА КИНО-SHORTS (С ОПИСАНИЕМ)
    // ==========================================================================

    function openShortModal(shortToEdit) {
        state.shortModalMode = shortToEdit ? 'edit' : 'create';
        state.editingShortId = shortToEdit ? shortToEdit.shorts_id : null;
        state.shortTargetMovieId = shortToEdit ? shortToEdit.movie_id : null;
        state.shortUploadFiles = [];

        document.getElementById('shortModalTitle').textContent = shortToEdit
            ? `Редактировать Shorts #${shortToEdit.shorts_id}`
            : 'Добавить Кино-Shorts';
        document.getElementById('shortMovieSearchInput').value = '';
        document.getElementById('shortMovieSearchResults').hidden = true;
        document.getElementById('shortDescriptionInput').value = shortToEdit ? (shortToEdit.description || '') : '';
        document.getElementById('shortUploadFieldGroup').hidden = Boolean(shortToEdit);
        showFieldError('errShortMovie', '');
        showFieldError('shortsUploadError', '');

        renderSelectedShortMovie();
        renderShortPendingQueue();
        openModal('adminShortModal');
    }

    function renderSelectedShortMovie() {
        const box = document.getElementById('shortSelectedMovieBox');
        if (!box) return;
        const movie = state.movies.find((m) => m.id === state.shortTargetMovieId);
        if (!movie) {
            box.hidden = true;
            box.innerHTML = '';
            return;
        }
        const nextSeq = state.shorts.filter((s) => s.movie_id === movie.id).length + 1;
        box.hidden = false;
        box.innerHTML = `
            <div>
                <strong>${escapeHtml(movie.title)}</strong> <code>${escapeHtml(movie.pnr)}</code>
                ${state.shortModalMode === 'create' ? `<div class="bf-hint">Следующий файл: <code>/media/shorts/${movie.id}_${nextSeq}.mp4</code></div>` : ''}
            </div>
            ${state.shortModalMode === 'create' ? '<button type="button" class="bf-btn bf-btn--ghost bf-btn--sm" id="btnClearShortMovie">Сменить</button>' : ''}
        `;
        document.getElementById('btnClearShortMovie')?.addEventListener('click', () => {
            state.shortTargetMovieId = null;
            renderSelectedShortMovie();
        });
    }

    function renderShortMovieSearchResults(query) {
        const wrap = document.getElementById('shortMovieSearchResults');
        if (!wrap) return;
        const q = String(query || '').trim();
        if (!q) {
            wrap.hidden = true;
            wrap.innerHTML = '';
            return;
        }
        const searchRes = smartCascadeSearch(state.movies, q, (m) => [m.title, m.original_title, m.pnr, m.imdb_id]);
        const matches = searchRes.items.slice(0, 6);
        wrap.hidden = false;
        if (matches.length === 0) {
            wrap.innerHTML = '<div class="bf-hint">Фильм не найден</div>';
            return;
        }
        const hintHtml = renderSearchHintHtml(searchRes.matchType, searchRes.correctedQuery);
        wrap.innerHTML = hintHtml + matches.map((m) => {
            const titleHtml = highlightSearchMatch(m.title, searchRes.highlightTerm);
            const subParts = [
                m.original_title ? highlightSearchMatch(m.original_title, searchRes.highlightTerm) : null,
                highlightSearchMatch(m.pnr, searchRes.highlightTerm),
            ].filter(Boolean).join(' · ');
            return `
                <div class="bf-search-row">
                    <div class="bf-search-row__left">
                        <img src="${escapeHtml(resolveMediaUrl(m.poster_url, DEFAULT_POSTER))}" alt="" class="bf-search-row__thumb" onerror="this.src='${DEFAULT_POSTER}'">
                        <div class="bf-search-row__main">
                            <div class="bf-search-row__title">${titleHtml}</div>
                            <div class="bf-search-row__sub">${subParts}</div>
                        </div>
                    </div>
                    <button type="button" class="bf-btn bf-btn--secondary bf-btn--sm" data-pick-short-movie="${m.id}">Выбрать</button>
                </div>
            `;
        }).join('');
    }

    function renderShortPendingQueue() {
        const wrap = document.getElementById('shortsPendingQueue');
        if (!wrap) return;
        wrap.hidden = state.shortUploadFiles.length === 0;
        wrap.innerHTML = state.shortUploadFiles.map((f, idx) => `
            <div class="bf-queue-item">
                <span><strong>${escapeHtml(f.name)}</strong> · ${formatBytes(f.size)}</span>
                <button type="button" class="bf-btn bf-btn--ghost bf-btn--sm" data-remove-sq="${idx}">Убрать</button>
            </div>
        `).join('');
    }

    // ==========================================================================
    // РЕДАКТИРОВАНИЕ ФИЛЬМА И СЕРИЙ
    // ==========================================================================

    function openEditMovieModal(pnr, initialSubtab) {
        const movie = state.movies.find((m) => m.pnr === pnr);
        if (!movie) return;
        state.editingMoviePnr = movie.pnr;

        document.getElementById('editMovieModalTitle').textContent = movie.title;
        document.getElementById('editMovieModalSub').textContent = `PNR: ${movie.pnr} · ${movie.is_series ? 'Сериал' : 'Фильм'}`;
        document.getElementById('editTitle').value = movie.title || '';
        document.getElementById('editOriginalTitle').value = movie.original_title || '';
        document.getElementById('editDescription').value = movie.description || '';
        document.getElementById('editPlot').value = movie.plot || '';
        document.getElementById('editYear').value = movie.year != null ? String(movie.year) : '';
        document.getElementById('editDuration').value = movie.duration || '';
        document.getElementById('editQuality').value = movie.quality || 'FHD';
        document.getElementById('editCategoryTag').value = movie.category_tag || 'none';
        document.getElementById('editImdbId').value = movie.imdb_id || '';
        document.getElementById('editRating').value = movie.rating != null ? String(movie.rating) : '';
        document.getElementById('editRatingManual').checked = Boolean(movie.rating_manual);
        document.getElementById('editDeleteDiskFiles').checked = false;

        state.editingMovieCategories = (movie.category_ids || []).slice();
        state.editingMovieCatSearch = '';
        const editCatSearchEl = document.getElementById('editCategorySearch');
        if (editCatSearchEl) editCatSearchEl.value = '';
        renderEditCategoriesPicker();

        const mediaSlots = [
            { key: 'poster', label: 'Постер (2:3 · WebP)', path: movie.poster_url, accept: 'image/*' },
            { key: 'desktop', label: 'Баннер Desktop (16:9)', path: movie.banner, accept: 'image/*' },
            { key: 'mobile', label: 'Баннер Mobile (1.2:1)', path: movie.mobile_poster, accept: 'image/*' },
            { key: 'logo', label: 'Логотип названия', path: movie.logo_url, accept: 'image/*' },
            { key: 'trailer', label: 'Трейлер (MP4)', path: movie.trailer, accept: 'video/*' },
        ];
        if (!movie.is_series) {
            mediaSlots.push({ key: 'video', label: 'Основной видеофайл (MP4)', path: movie.movie_page_url, accept: 'video/*' });
        }
        document.getElementById('editMediaSlotsList').innerHTML = mediaSlots.map((slot) => `
            <div class="bf-edit-media-row">
                <div class="bf-edit-media-row__left">
                    ${slot.accept === 'image/*'
                        ? `<img src="${escapeHtml(resolveMediaUrl(slot.path, DEFAULT_POSTER))}" alt="" class="bf-edit-media-row__thumb" onerror="this.src='${DEFAULT_POSTER}'">`
                        : '<div class="bf-edit-media-row__thumb" style="display:flex;align-items:center;justify-content:center;font-size:0.72rem;color:rgba(255,255,255,0.6)">MP4</div>'
                    }
                    <div style="min-width:0">
                        <div class="bf-media-slot__title">${escapeHtml(slot.label)}</div>
                        <div class="bf-media-slot__path">${escapeHtml(slot.path || '— не задан —')}</div>
                    </div>
                </div>
                <label class="bf-btn bf-btn--secondary bf-btn--sm bf-file-btn">
                    <span>Заменить</span>
                    <input type="file" accept="${slot.accept}" data-replace-media="${slot.key}" hidden>
                </label>
            </div>
        `).join('');

        setEditMovieSubtab(initialSubtab || 'meta');
        openModal('adminEditMovieModal');
    }

    function setEditMovieSubtab(tab) {
        document.querySelectorAll('#adminEditMovieModal [data-edit-tab]').forEach((btn) => {
            btn.classList.toggle('is-active', btn.dataset.editTab === tab);
        });
        document.querySelectorAll('#adminEditMovieModal [data-edit-pane]').forEach((pane) => {
            pane.hidden = pane.dataset.editPane !== tab;
        });
        document.getElementById('editMovieFooter').hidden = tab === 'danger';
    }

    function openEpisodesModal(pnr) {
        const movie = state.movies.find((m) => m.pnr === pnr);
        if (!movie || !movie.is_series) return;
        state.editingEpisodesPnr = movie.pnr;
        state.newEpisodeFile = null;

        document.getElementById('episodesModalTitle').textContent = `Серии: ${movie.title}`;
        document.getElementById('episodesModalSub').textContent = `PNR: ${movie.pnr} · ${(movie.episodes || []).length} сер.`;
        showFieldError('errNewEpisode', '');
        document.getElementById('epDropzoneTitle').textContent = 'Выберите видеофайл серии';
        document.getElementById('newEpTitle').value = '';

        const sorted = (movie.episodes || []).slice().sort((a, b) => (a.season - b.season) || (a.episode - b.episode));
        const last = sorted[sorted.length - 1];
        document.getElementById('newEpSeason').value = last ? String(last.season) : '1';
        document.getElementById('newEpNumber').value = last ? String(last.episode + 1) : '1';
        updateEpisodePathPreview();
        renderEpisodesList(movie);
        openModal('adminEpisodesModal');
    }

    function updateEpisodePathPreview() {
        const pnr = state.editingEpisodesPnr || 'PNR';
        const s = Math.max(1, Number(document.getElementById('newEpSeason').value) || 1);
        const e = Math.max(1, Number(document.getElementById('newEpNumber').value) || 1);
        document.getElementById('epTargetPathPreview').textContent =
            `/movie/video/${pnr}_s${String(s).padStart(2, '0')}e${String(e).padStart(2, '0')}.mp4`;
    }

    function renderEpisodesList(movie) {
        const list = document.getElementById('adminEpisodesList');
        const eps = (movie.episodes || []).slice().sort((a, b) => (a.season - b.season) || (a.episode - b.episode));
        if (eps.length === 0) {
            list.innerHTML = '<div class="bf-hint">Серии ещё не загружены.</div>';
            return;
        }
        list.innerHTML = eps.map((ep) => `
            <div class="bf-ep-row">
                <span class="bf-ep-row__code">S${String(ep.season).padStart(2, '0')}E${String(ep.episode).padStart(2, '0')}</span>
                <div class="bf-ep-row__info">
                    <div class="bf-ep-row__title">${escapeHtml(ep.title || `Серия ${ep.episode}`)}</div>
                    <div class="bf-ep-row__meta">${escapeHtml(ep.duration)} · ${escapeHtml(ep.quality)} · <code>${escapeHtml(ep.video_url)}</code></div>
                </div>
                <button type="button" class="bf-btn bf-btn--danger bf-btn--sm" data-action="delete-episode" data-ep-id="${ep.id}">Удалить</button>
            </div>
        `).join('');
    }

    // ==========================================================================
    // СОБЫТИЯ
    // ==========================================================================

    function bindEvents() {
        setupHeaderScrollAndAside();
        enhanceSelectControls();
        bindModalDismiss();

        document.querySelectorAll('#workspaceTabs .bf-tab').forEach((btn) => {
            btn.addEventListener('click', () => setActiveTab(btn.dataset.tab));
        });

        document.getElementById('btnProfileRandomBg')?.addEventListener('click', () => {
            const username = getActiveUsername();
            if (global.BochflixProfileModal && global.BochflixProfileModal.randomizeBg) {
                global.BochflixProfileModal.randomizeBg(username);
            }
            syncProfileHero();
        });

        const setPassModalVisibility = (visible) => {
            const card = document.querySelector('#changePasswordModal .bf-remove-card');
            if (card) card.classList.toggle('is-password-visible', visible);
            ['curPassInput', 'newPassInput', 'confirmPassInput'].forEach((id) => {
                const el = document.getElementById(id);
                if (el) el.type = visible ? 'text' : 'password';
            });
        };

        const openPassModal = () => {
            ['curPassInput', 'newPassInput', 'confirmPassInput'].forEach((id) => {
                const el = document.getElementById(id);
                if (el) {
                    el.value = '';
                    el.closest('.input-box')?.classList.remove('is-error');
                }
            });
            const showCheck = document.getElementById('showChangePassCheckbox');
            if (showCheck) showCheck.checked = false;
            setPassModalVisibility(false);
            showFieldError('errChangePassword', '');
            openModal('changePasswordModal');
        };
        document.getElementById('btnOpenChangePassword')?.addEventListener('click', openPassModal);
        document.getElementById('btnSecurityChangePass')?.addEventListener('click', openPassModal);

        document.getElementById('showChangePassCheckbox')?.addEventListener('change', (e) => {
            setPassModalVisibility(e.target.checked);
        });

        document.getElementById('changePasswordForm')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const curEl = document.getElementById('curPassInput');
            const nextEl = document.getElementById('newPassInput');
            const confEl = document.getElementById('confirmPassInput');
            [curEl, nextEl, confEl].forEach((el) => el?.closest('.input-box')?.classList.remove('is-error'));

            const cur = curEl.value;
            const next = nextEl.value;
            const conf = confEl.value;
            if (!cur) {
                curEl.closest('.input-box')?.classList.add('is-error');
                showFieldError('errChangePassword', 'Введите текущий пароль.');
                return;
            }
            if (next.length < 8 || next.length > 128) {
                nextEl.closest('.input-box')?.classList.add('is-error');
                showFieldError('errChangePassword', 'Новый пароль: от 8 до 128 символов.');
                return;
            }
            if (next !== conf) {
                confEl.closest('.input-box')?.classList.add('is-error');
                showFieldError('errChangePassword', 'Пароли не совпадают.');
                return;
            }
            showFieldError('errChangePassword', '');

            const submitBtn = e.target.querySelector('button[type="submit"]');
            if (submitBtn) submitBtn.disabled = true;
            try {
                const resp = await fetch(buildApiUrl('/auth/change-password'), {
                    method: 'POST',
                    credentials: 'include',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ current_password: cur, new_password: next }),
                });
                const payload = await resp.json().catch(() => ({}));
                if (!resp.ok) {
                    const detail = (payload && payload.detail) || {};
                    if (detail.code === 'invalid_current_password') {
                        curEl.closest('.input-box')?.classList.add('is-error');
                    } else if (detail.code === 'same_password') {
                        nextEl.closest('.input-box')?.classList.add('is-error');
                    }
                    showFieldError('errChangePassword', extractApiError(payload, 'Не удалось изменить пароль.'));
                    return;
                }
                if (state.adminAuth.elevated) {
                    handleAdminSessionExpired('password_changed');
                }
                closeModal('changePasswordModal');
                showToast('Пароль успешно обновлён, остальные сессии завершены.', 'ok');
            } catch (_) {
                showFieldError('errChangePassword', 'Ошибка соединения с сервером.');
            } finally {
                if (submitBtn) submitBtn.disabled = false;
            }
        });

        const redirectToHome = () => {
            if (global.location && typeof global.location.replace === 'function') {
                global.location.replace('index.html');
            } else if (global.location) {
                global.location.href = 'index.html';
            }
        };

        document.getElementById('btnProfileLogout')?.addEventListener('click', async () => {
            await logoutAdminSessionQuiet();
            if (global.BochflixAuth && global.BochflixAuth.isAuthenticated && global.BochflixAuth.isAuthenticated()) {
                await global.BochflixAuth.logout();
            }
            clearAdminTimer();
            redirectToHome();
        });

        document.getElementById('btnProfileLogoutAll')?.addEventListener('click', async () => {
            await logoutAdminSessionQuiet();
            if (global.BochflixAuth && global.BochflixAuth.isAuthenticated && global.BochflixAuth.isAuthenticated()) {
                await global.BochflixAuth.logoutAll();
            }
            clearAdminTimer();
            redirectToHome();
        });

        // Модалка входа в админ-сессию (2-й уровень JWT)
        const setAdminElevateVisibility = (visible) => {
            const card = document.querySelector('#adminElevateModal .bf-remove-card');
            if (card) card.classList.toggle('is-password-visible', visible);
            const inp = document.getElementById('adminElevatePasswordInput');
            if (inp) inp.type = visible ? 'text' : 'password';
        };

        document.getElementById('btnOpenAdminElevate')?.addEventListener('click', () => {
            const inp = document.getElementById('adminElevatePasswordInput');
            if (inp) {
                inp.value = '';
                inp.closest('.input-box')?.classList.remove('is-error');
            }
            const cb = document.getElementById('showAdminElevatePassCheckbox');
            if (cb) cb.checked = false;
            setAdminElevateVisibility(false);
            if (state.adminAuth.isActive === 'deactivated') {
                showFieldError('errAdminElevate', 'Доступ деактивирован. Требуется активация и смена пароля на сервере.');
            } else if (!state.adminAuth.configured) {
                showFieldError('errAdminElevate', 'Админ-пароль не настроен на сервере (scripts/manage_admin.py init).');
            } else {
                showFieldError('errAdminElevate', '');
            }
            openModal('adminElevateModal');
        });

        document.getElementById('showAdminElevatePassCheckbox')?.addEventListener('change', (e) => {
            setAdminElevateVisibility(e.target.checked);
        });

        document.getElementById('btnExitAdminSession')?.addEventListener('click', async () => {
            await logoutAdminSessionQuiet();
            handleAdminSessionExpired('logout');
        });

        document.getElementById('adminElevateForm')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const inp = document.getElementById('adminElevatePasswordInput');
            const submitBtn = document.getElementById('btnSubmitAdminElevate');
            const box = inp ? inp.closest('.input-box') : null;
            if (box) box.classList.remove('is-error');

            const pwd = inp ? inp.value : '';
            if (!pwd) {
                if (box) box.classList.add('is-error');
                showFieldError('errAdminElevate', 'Введите пароль администратора.');
                return;
            }

            if (submitBtn) submitBtn.disabled = true;
            try {
                const resp = await fetch(buildApiUrl('/admin/auth/elevate'), {
                    method: 'POST',
                    credentials: 'include',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ admin_password: pwd }),
                });
                const payload = await resp.json().catch(() => ({}));
                if (resp.ok && payload.elevated) {
                    state.adminAuth.elevated = true;
                    state.adminAuth.isActive = 'activated';
                    state.adminAuth.configured = true;
                    state.role = 'Admin';
                    state.activeTab = 'admin-movies';
                    showFieldError('errAdminElevate', '');
                    closeModal('adminElevateModal');
                    syncProfileHero();
                    startAdminTimer(payload.expires_in);
                    updateAdminControlsUI();
                    loadAdminDashboardData();
                    showToast('Админ-сессия открыта на 1 час.', 'ok');
                    return;
                }

                if (box) box.classList.add('is-error');
                const detail = (payload && payload.detail) || {};
                const code = detail.code;
                if (code === 'admin_deactivated') {
                    state.adminAuth.isActive = 'deactivated';
                    showFieldError('errAdminElevate', 'Доступ деактивирован после 3 неудачных попыток. Активируйте позицию и смените пароль на сервере.');
                } else if (code === 'invalid_admin_password') {
                    const rem = Number(detail.attempts_remaining);
                    showFieldError('errAdminElevate', `Неверный пароль администратора. Осталось попыток: ${Number.isFinite(rem) ? rem : 0}.`);
                } else if (code === 'rate_limited') {
                    showFieldError('errAdminElevate', 'Слишком много попыток. Попробуйте немного позже.');
                } else if (code === 'admin_not_configured') {
                    showFieldError('errAdminElevate', 'Админ-пароль не создан на сервере (scripts/manage_admin.py init).');
                } else {
                    showFieldError('errAdminElevate', detail.message || 'Не удалось войти в админ-панель.');
                }
            } catch (_) {
                showFieldError('errAdminElevate', 'Нет связи с сервером.');
            } finally {
                if (submitBtn) submitBtn.disabled = false;
            }
        });

        // Поиск фильмов и сериалов (каскадный поиск + серверная догрузка)
        document.getElementById('adminMovieSearch')?.addEventListener('input', (e) => {
            state.moviesQuery = e.target.value;
            state.moviesLimit = PAGE_SIZE;
            state.moviesServerSearch = null;
            renderMoviesSearchRows();
            scheduleAdminMovieSearch();
        });
        document.getElementById('filterMovieType')?.addEventListener('change', (e) => {
            state.moviesTypeFilter = e.target.value;
            state.moviesLimit = PAGE_SIZE;
            state.moviesServerSearch = null;
            renderMoviesSearchRows();
            scheduleAdminMovieSearch();
        });
        document.getElementById('sortMoviesSelect')?.addEventListener('change', (e) => {
            state.moviesSort = e.target.value;
            renderMoviesSearchRows();
        });
        document.getElementById('btnMoviesLoadMore')?.addEventListener('click', () => {
            state.moviesLimit += PAGE_SIZE;
            renderMoviesSearchRows();
        });

        // Поиск категорий (строго по поиску)
        document.getElementById('adminCategorySearch')?.addEventListener('input', (e) => {
            state.categoriesQuery = e.target.value;
            renderCategoriesSearchRows();
        });
        document.getElementById('sortCategoriesSelect')?.addEventListener('change', (e) => {
            state.categoriesSort = e.target.value;
            renderCategoriesSearchRows();
        });

        // Поиск Shorts (строго по поиску)
        document.getElementById('adminShortsSearch')?.addEventListener('input', (e) => {
            state.shortsQuery = e.target.value;
            renderShortsSearchRows();
        });
        document.getElementById('filterShortsStatus')?.addEventListener('change', (e) => {
            state.shortsStatusFilter = e.target.value;
            renderShortsSearchRows();
        });

        document.getElementById('btnOpenAddMovieWizard')?.addEventListener('click', () => openAddMovieWizard());
        document.getElementById('btnOpenNewCategory')?.addEventListener('click', () => openCategoryModal(null));
        document.getElementById('btnOpenAddShortModal')?.addEventListener('click', () => openShortModal(null));

        // Делегирование кликов по строкам и ошибкам
        document.addEventListener('click', async (event) => {
            const btn = event.target.closest('[data-action]');
            if (!btn) return;
            const action = btn.dataset.action;

            if (action === 'edit-movie') openEditMovieModal(btn.dataset.pnr, 'meta');
            else if (action === 'delete-movie') openEditMovieModal(btn.dataset.pnr, 'danger');
            else if (action === 'manage-episodes') openEpisodesModal(btn.dataset.pnr);
            else if (action === 'edit-category') openCategoryModal(Number(btn.dataset.catId));
            else if (action === 'add-movie-to-cat') openAddMovieWizard(Number(btn.dataset.catId));
            else if (action === 'edit-short') {
                const s = state.shorts.find((x) => x.shorts_id === Number(btn.dataset.shortId));
                if (s) openShortModal(s);
            } else if (action === 'remux-short') {
                const sid = Number(btn.dataset.shortId);
                btn.disabled = true;
                try {
                    await adminJsonRequest(`/admin/api/shorts/${sid}/remux`, { method: 'POST' });
                    await loadAdminDashboardData();
                    showToast(`Шортс #${sid} перепакован в монолитный MP4.`, 'ok');
                } catch (err) {
                    showToast(err.message || 'Ошибка перепаковки Shorts.', 'err');
                } finally {
                    btn.disabled = false;
                }
            } else if (action === 'delete-short') {
                const sid = Number(btn.dataset.shortId);
                btn.disabled = true;
                try {
                    await adminJsonRequest(`/admin/api/shorts/${sid}`, { method: 'DELETE' });
                    await loadAdminDashboardData();
                    showToast(`Шортс #${sid} удалён.`, 'warn');
                } catch (err) {
                    showToast(err.message || 'Не удалось удалить Shorts.', 'err');
                } finally {
                    btn.disabled = false;
                }
            } else if (action === 'delete-episode') {
                const epId = Number(btn.dataset.epId);
                const pnr = state.editingEpisodesPnr;
                if (!pnr) return;
                btn.disabled = true;
                try {
                    await adminJsonRequest(`/admin/api/movies/${encodeURIComponent(pnr)}/episodes/${epId}`, { method: 'DELETE' });
                    await loadAdminDashboardData();
                    const updatedMovie = state.movies.find((m) => m.pnr === pnr);
                    if (updatedMovie) renderEpisodesList(updatedMovie);
                    showToast('Серия удалена.', 'warn');
                } catch (err) {
                    showToast(err.message || 'Не удалось удалить серию.', 'err');
                } finally {
                    btn.disabled = false;
                }
            } else if (action === 'resolve-error') {
                const code = btn.dataset.errCode;
                const targetType = btn.dataset.errType;
                const targetId = btn.dataset.errTarget;
                btn.disabled = true;
                try {
                    if (code === 'ERR_OMDB_SYNC' && targetId) {
                        await adminJsonRequest(`/admin/api/movies/${encodeURIComponent(targetId)}/sync-rating`, { method: 'POST' });
                        showToast(`Рейтинг [${targetId}] синхронизирован с OMDb.`, 'ok');
                    } else if (code === 'ERR_FRAGMENTED_MP4') {
                        if (targetType === 'short' && targetId) {
                            await adminJsonRequest(`/admin/api/shorts/${encodeURIComponent(targetId)}/remux`, { method: 'POST' });
                        } else {
                            await adminJsonRequest('/admin/api/system/scan-mp4', {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ auto_remux: true }),
                            });
                        }
                        showToast('MP4 перепакован в монолитный faststart формат.', 'ok');
                    } else if (code === 'ERR_MISSING_ICON') {
                        await adminJsonRequest('/admin/api/system/fix-icons', { method: 'POST' });
                        showToast('Пути иконок категорий нормализованы.', 'ok');
                    } else if ((targetType === 'movie' || targetType === 'series') && targetId) {
                        if (code === 'WARN_EMPTY_SERIES') openEpisodesModal(targetId);
                        else openEditMovieModal(targetId, 'media');
                        return;
                    }
                    await loadAdminDashboardData();
                } catch (err) {
                    showToast(err.message || 'Не удалось исправить ошибку.', 'err');
                } finally {
                    btn.disabled = false;
                }
            }
        });

        // События мастера добавления фильма
        document.querySelectorAll('[data-content-type]').forEach((btn) => {
            btn.addEventListener('click', () => setWizardContentType(btn.dataset.contentType === 'series'));
        });
        document.getElementById('btnRegeneratePnr')?.addEventListener('click', () => {
            state.wizard.pnr = generatePnr();
            document.getElementById('wizPnrInput').value = state.wizard.pnr;
            showFieldError('errWizPnr', '');
            updateWizardMediaPaths();
        });
        document.getElementById('wizPnrInput')?.addEventListener('input', (e) => {
            e.target.value = e.target.value.toUpperCase();
            updateWizardMediaPaths();
        });

        const wizDrop = document.getElementById('wizVideoDropzone');
        const wizInput = document.getElementById('wizVideoInput');
        if (wizDrop && wizInput) {
            wizDrop.addEventListener('click', () => wizInput.click());
            wizDrop.addEventListener('dragover', (e) => { e.preventDefault(); wizDrop.classList.add('is-dragover'); });
            wizDrop.addEventListener('dragleave', () => wizDrop.classList.remove('is-dragover'));
            wizDrop.addEventListener('drop', (e) => {
                e.preventDefault();
                wizDrop.classList.remove('is-dragover');
                if (e.dataTransfer && e.dataTransfer.files[0]) handleWizardVideoSelected(e.dataTransfer.files[0]);
            });
            wizInput.addEventListener('change', (e) => {
                if (e.target.files[0]) handleWizardVideoSelected(e.target.files[0]);
            });
        }
        document.getElementById('btnRemoveWizVideo')?.addEventListener('click', () => {
            state.wizard.videoFile = null;
            document.getElementById('wizParsedVideoCard').hidden = true;
            if (wizInput) wizInput.value = '';
        });

        document.querySelectorAll('[data-slot-file]').forEach((input) => {
            input.addEventListener('change', (e) => {
                const slot = input.dataset.slotFile;
                const file = e.target.files[0];
                if (!file) return;
                const errId = `errSlot${slot.charAt(0).toUpperCase() + slot.slice(1)}`;
                if (file.size === 0) { showFieldError(errId, 'Файл пустой.'); return; }
                showFieldError(errId, '');
                state.wizard.slotFiles[slot] = file;
                if (slot !== 'trailer') {
                    const objUrl = URL.createObjectURL(file);
                    state.wizard.slotUrls[slot] = objUrl;
                    const prevImg = document.getElementById(`prevWiz${slot.charAt(0).toUpperCase() + slot.slice(1)}`);
                    if (prevImg) { prevImg.src = objUrl; prevImg.classList.remove('is-placeholder'); }
                }
                updateWizardMediaPaths();
            });
        });

        const bindCategoryListEvents = (searchId, listId, selectedId, getState, renderFn, onChange) => {
            document.getElementById(searchId)?.addEventListener('input', (e) => {
                getState().setSearch(e.target.value);
                renderFn();
            });
            const toggleId = (cid) => {
                const list = getState().getIds();
                if (list.includes(cid)) {
                    getState().setIds(list.filter((x) => x !== cid));
                } else {
                    getState().setIds([...list, cid]);
                }
                renderFn();
                if (onChange) onChange();
            };
            document.getElementById(listId)?.addEventListener('click', (e) => {
                const row = e.target.closest('[data-pick-cat]');
                if (row) toggleId(Number(row.dataset.pickCat));
            });
            document.getElementById(selectedId)?.addEventListener('click', (e) => {
                const pill = e.target.closest('[data-remove-cat]');
                if (!pill) return;
                const cid = Number(pill.dataset.removeCat);
                getState().setIds(getState().getIds().filter((x) => x !== cid));
                renderFn();
                if (onChange) onChange();
            });
        };

        bindCategoryListEvents(
            'wizCategorySearch',
            'wizCategoryList',
            'wizSelectedCategories',
            () => ({
                getIds: () => state.wizard.selectedCategories,
                setIds: (ids) => { state.wizard.selectedCategories = ids; },
                setSearch: (q) => { state.wizard.catSearch = q; },
            }),
            renderWizardCategoriesPicker,
            () => showFieldError('errWizCategories', '')
        );

        document.getElementById('btnWizInlineNewCat')?.addEventListener('click', () => {
            document.getElementById('wizInlineCatForm').hidden = false;
            document.getElementById('wizInlineCatName').focus();
        });
        document.getElementById('btnWizInlineCatCancel')?.addEventListener('click', () => {
            document.getElementById('wizInlineCatForm').hidden = true;
            document.getElementById('wizInlineCatName').value = '';
        });
        document.getElementById('btnWizInlineCatSave')?.addEventListener('click', async () => {
            const name = document.getElementById('wizInlineCatName').value.trim();
            if (!name) return;
            if (RESERVED_POPULAR_NAMES.has(name.toLowerCase())) {
                showFieldError('errWizCategories', '«Новое и популярное» настраивается статусом фильма.');
                return;
            }
            let cat = state.categories.find((c) => c.name.toLowerCase() === name.toLowerCase());
            if (!cat) {
                try {
                    cat = await adminJsonRequest('/admin/api/categories', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ name, slug: slugify(name) }),
                    });
                    state.categories.push(cat);
                } catch (err) {
                    showFieldError('errWizCategories', err.message || 'Не удалось создать категорию.');
                    return;
                }
            }
            if (!state.wizard.selectedCategories.includes(cat.id)) state.wizard.selectedCategories.push(cat.id);
            document.getElementById('wizInlineCatName').value = '';
            document.getElementById('wizInlineCatForm').hidden = true;
            renderWizardCategoriesPicker();
            renderAllAdmin();
        });

        document.getElementById('btnWizOmdbSearch')?.addEventListener('click', async () => {
            const q = document.getElementById('wizImdbQuery').value.trim() || document.getElementById('wizOriginalTitle').value.trim() || document.getElementById('wizTitle').value.trim();
            const out = document.getElementById('wizOmdbResults');
            if (!q) { showToast('Введите IMDb ID или название для поиска.', 'warn'); return; }
            const yearVal = document.getElementById('wizYear').value.trim();
            const qs = new URLSearchParams({ q });
            if (yearVal && /^\d{4}$/.test(yearVal)) qs.set('year', yearVal);
            try {
                const payload = await adminJsonRequest(`/admin/api/omdb/search?${qs.toString()}`);
                const candidates = Array.isArray(payload.results) ? payload.results : [];
                if (candidates.length === 0) {
                    out.hidden = false;
                    out.innerHTML = `<div class="bf-hint">${escapeHtml(payload.error || 'Совпадений в OMDb не найдено.')}</div>`;
                    return;
                }
                out.hidden = false;
                out.innerHTML = candidates.map((c) => `
                    <button type="button" class="bf-omdb-item" data-omdb-pick='${escapeHtml(JSON.stringify(c))}'>
                        <span><strong>${escapeHtml(c.title || '')}</strong> ${c.year ? `(${c.year})` : ''}</span>
                        <span><code>${escapeHtml(c.imdb_id || '')}</code>${c.rating != null ? ` · ★ ${c.rating}` : ''}</span>
                    </button>
                `).join('');
            } catch (err) {
                showToast(err.message || 'Ошибка запроса OMDb.', 'err');
            }
        });
        document.getElementById('wizOmdbResults')?.addEventListener('click', (e) => {
            const item = e.target.closest('[data-omdb-pick]');
            if (!item) return;
            const c = JSON.parse(item.dataset.omdbPick);
            document.getElementById('wizImdbQuery').value = c.imdb_id || '';
            if (c.year) document.getElementById('wizYear').value = String(c.year);
            if (c.rating != null) document.getElementById('wizRating').value = String(c.rating);
            if (c.plot && !document.getElementById('wizPlot').value.trim()) {
                document.getElementById('wizPlot').value = c.plot;
            }
            document.getElementById('wizOmdbResults').hidden = true;
        });

        document.getElementById('btnWizPrev')?.addEventListener('click', () => {
            if (state.wizard.step > 1) goToWizardStep(state.wizard.step - 1);
        });
        document.getElementById('btnWizNext')?.addEventListener('click', () => {
            if (validateWizardStep(state.wizard.step)) goToWizardStep(Math.min(4, state.wizard.step + 1));
        });
        document.getElementById('btnWizSubmit')?.addEventListener('click', runWizardPipeline);
        document.getElementById('btnWizRetryPipeline')?.addEventListener('click', () => {
            runWizardPipeline();
        });
        document.getElementById('btnWizGoFixVideo')?.addEventListener('click', () => {
            goToWizardStep(1);
        });

        // Модалка категории
        document.getElementById('catNameInput')?.addEventListener('input', (e) => {
            if (state.editingCategoryId == null) document.getElementById('catSlugInput').value = slugify(e.target.value);
        });
        document.getElementById('catIconPresets')?.addEventListener('click', (e) => {
            const btn = e.target.closest('[data-icon-preset]');
            if (!btn) return;
            state.editingCategoryIconFile = null;
            state.editingCategoryIcon = btn.dataset.iconPreset;
            updateCategoryIconPreview();
            renderCategoryIconPresets();
        });
        document.getElementById('btnCatIconDefault')?.addEventListener('click', () => {
            state.editingCategoryIconFile = null;
            state.editingCategoryIcon = DEFAULT_CAT_ICON;
            updateCategoryIconPreview();
            renderCategoryIconPresets();
        });
        document.getElementById('catIconFileInput')?.addEventListener('change', (e) => {
            const file = e.target.files[0];
            if (!file) return;
            if (file.size > 4 * 1024 * 1024) { showFieldError('errCatIcon', 'Иконка > 4 МБ.'); return; }
            showFieldError('errCatIcon', '');
            state.editingCategoryIconFile = file;
            state.editingCategoryIcon = URL.createObjectURL(file);
            updateCategoryIconPreview();
            renderCategoryIconPresets();
        });
        document.getElementById('catMoviesSearch')?.addEventListener('input', (e) => {
            renderCategoryMovieSearchResults(e.target.value);
        });
        document.getElementById('adminCategoryModal')?.addEventListener('click', (e) => {
            const btn = e.target.closest('[data-cat-toggle-movie]');
            if (!btn) return;
            const mid = Number(btn.dataset.catToggleMovie);
            if (state.editingCategoryMovieIds.includes(mid)) {
                state.editingCategoryMovieIds = state.editingCategoryMovieIds.filter((x) => x !== mid);
            } else {
                state.editingCategoryMovieIds.push(mid);
            }
            renderCategoryMovieSearchResults(document.getElementById('catMoviesSearch').value);
            renderCategoryAssignedMovies();
        });
        document.getElementById('btnSaveCategory')?.addEventListener('click', saveCategoryFromModal);
        document.getElementById('btnDeleteCategory')?.addEventListener('click', async () => {
            if (state.editingCategoryId == null) return;
            const delId = state.editingCategoryId;
            try {
                await adminJsonRequest(`/admin/api/categories/${delId}`, { method: 'DELETE' });
                await loadAdminDashboardData();
                closeModal('adminCategoryModal');
                showToast('Категория удалена.', 'warn');
            } catch (err) {
                showFieldError('errCatName', err.message || 'Не удалось удалить категорию.');
            }
        });

        // Модалка Кино-Shorts (с описанием)
        document.getElementById('shortMovieSearchInput')?.addEventListener('input', (e) => {
            renderShortMovieSearchResults(e.target.value);
        });
        document.getElementById('shortMovieSearchResults')?.addEventListener('click', (e) => {
            const btn = e.target.closest('[data-pick-short-movie]');
            if (!btn) return;
            state.shortTargetMovieId = Number(btn.dataset.pickShortMovie);
            document.getElementById('shortMovieSearchInput').value = '';
            document.getElementById('shortMovieSearchResults').hidden = true;
            showFieldError('errShortMovie', '');
            renderSelectedShortMovie();
        });
        const shortsDrop = document.getElementById('shortsDropzone');
        const shortsInput = document.getElementById('shortsFileInput');
        const addShortFiles = (files) => {
            showFieldError('shortsUploadError', '');
            Array.from(files || []).forEach((f) => {
                const ext = f.name.includes('.') ? f.name.slice(f.name.lastIndexOf('.')).toLowerCase() : '';
                if (!['.mp4', '.webm', '.mov', '.mkv'].includes(ext)) {
                    showFieldError('shortsUploadError', `Формат «${f.name}» не поддерживается.`);
                } else if (f.size === 0) {
                    showFieldError('shortsUploadError', `Файл «${f.name}» пустой.`);
                } else {
                    state.shortUploadFiles.push(f);
                }
            });
            renderShortPendingQueue();
        };
        if (shortsDrop && shortsInput) {
            shortsDrop.addEventListener('click', () => shortsInput.click());
            shortsDrop.addEventListener('dragover', (e) => { e.preventDefault(); shortsDrop.classList.add('is-dragover'); });
            shortsDrop.addEventListener('dragleave', () => shortsDrop.classList.remove('is-dragover'));
            shortsDrop.addEventListener('drop', (e) => {
                e.preventDefault();
                shortsDrop.classList.remove('is-dragover');
                addShortFiles(e.dataTransfer.files);
            });
            shortsInput.addEventListener('change', (e) => addShortFiles(e.target.files));
        }
        document.getElementById('shortsPendingQueue')?.addEventListener('click', (e) => {
            const btn = e.target.closest('[data-remove-sq]');
            if (!btn) return;
            state.shortUploadFiles.splice(Number(btn.dataset.removeSq), 1);
            renderShortPendingQueue();
        });
        document.getElementById('btnSubmitShortModal')?.addEventListener('click', async () => {
            const submitBtn = document.getElementById('btnSubmitShortModal');
            const desc = document.getElementById('shortDescriptionInput').value.trim();
            showFieldError('shortsUploadError', '');

            if (state.shortModalMode === 'edit') {
                const sid = state.editingShortId;
                if (submitBtn) submitBtn.disabled = true;
                try {
                    await adminJsonRequest(`/admin/api/shorts/${sid}`, {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ description: desc }),
                    });
                    await loadAdminDashboardData();
                    closeModal('adminShortModal');
                    showToast(`Описание Shorts #${sid} обновлено.`, 'ok');
                } catch (err) {
                    showFieldError('shortsUploadError', err.message || 'Ошибка сохранения описания.');
                } finally {
                    if (submitBtn) submitBtn.disabled = false;
                }
                return;
            }

            const movie = state.movies.find((m) => m.id === state.shortTargetMovieId);
            if (!movie) {
                showFieldError('errShortMovie', 'Найдите и выберите фильм для привязки Shorts.');
                return;
            }
            if (state.shortUploadFiles.length === 0) {
                showFieldError('shortsUploadError', 'Выберите хотя бы один видеофайл.');
                return;
            }

            if (submitBtn) submitBtn.disabled = true;
            let addedCount = 0;
            try {
                for (let i = 0; i < state.shortUploadFiles.length; i += 1) {
                    const f = state.shortUploadFiles[i];
                    const uploadId = await uploadFileChunked('short', f, { pnr: movie.pnr });
                    await adminJsonRequest('/admin/api/shorts', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            movie_pnr: movie.pnr,
                            movie_id: movie.id,
                            description: desc,
                            upload_id: uploadId,
                        }),
                    });
                    addedCount += 1;
                }
                state.shortsQuery = movie.pnr;
                const ssInput = document.getElementById('adminShortsSearch');
                if (ssInput) ssInput.value = movie.pnr;
                await loadAdminDashboardData();
                closeModal('adminShortModal');
                showToast(`Добавлено Shorts: ${addedCount} шт.`, 'ok');
            } catch (err) {
                showFieldError('shortsUploadError', err.message || 'Ошибка загрузки видео Shorts.');
            } finally {
                if (submitBtn) submitBtn.disabled = false;
            }
        });

        // Модалка редактирования фильма
        document.querySelectorAll('#adminEditMovieModal [data-edit-tab]').forEach((btn) => {
            btn.addEventListener('click', () => setEditMovieSubtab(btn.dataset.editTab));
        });
        bindCategoryListEvents(
            'editCategorySearch',
            'editCategoryList',
            'editSelectedCategories',
            () => ({
                getIds: () => state.editingMovieCategories,
                setIds: (ids) => { state.editingMovieCategories = ids; },
                setSearch: (q) => { state.editingMovieCatSearch = q; },
            }),
            renderEditCategoriesPicker
        );
        document.getElementById('editMediaSlotsList')?.addEventListener('change', async (e) => {
            const input = e.target.closest('[data-replace-media]');
            if (!input || !input.files[0]) return;
            const file = input.files[0];
            const slot = input.dataset.replaceMedia;
            const pnr = state.editingMoviePnr;
            if (!pnr) return;

            input.disabled = true;
            try {
                const uploadId = await uploadFileChunked(slot, file, { pnr });
                await adminJsonRequest(`/admin/api/movies/${encodeURIComponent(pnr)}/media/${encodeURIComponent(slot)}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ upload_id: uploadId }),
                });
                await loadAdminDashboardData();
                openEditMovieModal(pnr, 'media');
                showToast(`Медиафайл «${file.name}» обработан и сохранён.`, 'ok');
            } catch (err) {
                showToast(err.message || 'Ошибка обработки медиафайла.', 'err');
            } finally {
                input.disabled = false;
            }
        });
        document.getElementById('btnSaveMovieEdits')?.addEventListener('click', async () => {
            const pnr = state.editingMoviePnr;
            if (!pnr) return;
            const saveBtn = document.getElementById('btnSaveMovieEdits');
            if (saveBtn) saveBtn.disabled = true;
            try {
                const updated = await adminJsonRequest(`/admin/api/movies/${encodeURIComponent(pnr)}`, {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        title: document.getElementById('editTitle').value.trim(),
                        original_title: document.getElementById('editOriginalTitle').value.trim() || null,
                        description: document.getElementById('editDescription').value.trim() || null,
                        plot: document.getElementById('editPlot').value.trim() || null,
                        year: document.getElementById('editYear').value ? Number(document.getElementById('editYear').value) : null,
                        duration: document.getElementById('editDuration').value.trim() || null,
                        quality: document.getElementById('editQuality').value || null,
                        category_tag: document.getElementById('editCategoryTag').value || 'none',
                        imdb_id: document.getElementById('editImdbId').value.trim() || null,
                        rating: document.getElementById('editRating').value ? Number(document.getElementById('editRating').value) : null,
                        rating_manual: document.getElementById('editRatingManual').checked,
                        category_ids: state.editingMovieCategories.slice(),
                    }),
                });
                await loadAdminDashboardData();
                closeModal('adminEditMovieModal');
                showToast(`«${updated.title}» сохранён.`, 'ok');
            } catch (err) {
                showToast(err.message || 'Не удалось сохранить изменения.', 'err');
            } finally {
                if (saveBtn) saveBtn.disabled = false;
            }
        });
        document.getElementById('btnConfirmDeleteMovie')?.addEventListener('click', async () => {
            const pnr = state.editingMoviePnr;
            const movie = state.movies.find((m) => m.pnr === pnr);
            if (!pnr) return;
            const delBtn = document.getElementById('btnConfirmDeleteMovie');
            if (delBtn) delBtn.disabled = true;
            try {
                await adminJsonRequest(`/admin/api/movies/${encodeURIComponent(pnr)}`, { method: 'DELETE' });
                await loadAdminDashboardData();
                closeModal('adminEditMovieModal');
                showToast(`«${movie ? movie.title : pnr}» удалён вместе с файлами.`, 'warn');
            } catch (err) {
                showToast(err.message || 'Ошибка удаления контента.', 'err');
            } finally {
                if (delBtn) delBtn.disabled = false;
            }
        });

        // Серии сериала
        ['newEpSeason', 'newEpNumber'].forEach((id) => {
            document.getElementById(id)?.addEventListener('input', updateEpisodePathPreview);
        });
        const epDrop = document.getElementById('epVideoDropzone');
        const epInput = document.getElementById('epVideoInput');
        if (epDrop && epInput) {
            epDrop.addEventListener('click', () => epInput.click());
            epInput.addEventListener('change', (e) => {
                const file = e.target.files[0];
                if (!file) return;
                state.newEpisodeFile = file;
                document.getElementById('epDropzoneTitle').textContent = `${file.name} (${formatBytes(file.size)})`;
                showFieldError('errNewEpisode', '');
            });
        }
        document.getElementById('btnAddEpisodeSubmit')?.addEventListener('click', async () => {
            const pnr = state.editingEpisodesPnr;
            const movie = state.movies.find((m) => m.pnr === pnr);
            if (!movie) return;
            const season = Number(document.getElementById('newEpSeason').value);
            const episode = Number(document.getElementById('newEpNumber').value);
            if (!Number.isInteger(season) || season < 1 || !Number.isInteger(episode) || episode < 1) {
                showFieldError('errNewEpisode', 'Номера сезона и серии должны быть >= 1.');
                return;
            }
            if ((movie.episodes || []).some((e) => e.season === season && e.episode === episode)) {
                showFieldError('errNewEpisode', `S${String(season).padStart(2, '0')}E${String(episode).padStart(2, '0')} уже существует.`);
                return;
            }
            if (!state.newEpisodeFile) {
                showFieldError('errNewEpisode', 'Выберите видеофайл серии.');
                return;
            }
            showFieldError('errNewEpisode', '');
            const addBtn = document.getElementById('btnAddEpisodeSubmit');
            if (addBtn) addBtn.disabled = true;
            try {
                const uploadId = await uploadFileChunked('video', state.newEpisodeFile, { pnr });
                await adminJsonRequest(`/admin/api/movies/${encodeURIComponent(pnr)}/episodes`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        season,
                        episode,
                        title: document.getElementById('newEpTitle').value.trim() || `Эпизод ${episode}`,
                        upload_id: uploadId,
                    }),
                });
                state.newEpisodeFile = null;
                if (epInput) epInput.value = '';
                document.getElementById('newEpNumber').value = String(episode + 1);
                document.getElementById('newEpTitle').value = '';
                document.getElementById('epDropzoneTitle').textContent = 'Выберите видеофайл серии';
                updateEpisodePathPreview();
                await loadAdminDashboardData();
                const updatedMovie = state.movies.find((m) => m.pnr === pnr);
                if (updatedMovie) renderEpisodesList(updatedMovie);
                showToast(`Серия S${String(season).padStart(2, '0')}E${String(episode).padStart(2, '0')} загружена.`, 'ok');
            } catch (err) {
                showFieldError('errNewEpisode', err.message || 'Ошибка загрузки серии.');
            } finally {
                if (addBtn) addBtn.disabled = false;
            }
        });

        // Хранилище и диагностика
        document.getElementById('btnScanMp4Storage')?.addEventListener('click', async () => {
            try {
                const res = await adminJsonRequest('/admin/api/system/scan-mp4', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ auto_remux: false }),
                });
                await loadAdminDashboardData();
                const fragCount = (res.fragmented || []).length;
                const missCount = (res.missing || []).length;
                if (fragCount === 0 && missCount === 0) {
                    showToast(`Проверено MP4: ${res.scanned} шт. Все монолитные (faststart OK).`, 'ok');
                } else {
                    showToast(`Проверено ${res.scanned}: фрагментированных ${fragCount}, отсутствует ${missCount}.`, 'warn');
                }
            } catch (err) {
                showToast(err.message || 'Ошибка сканирования MP4.', 'err');
            }
        });
        document.getElementById('btnRunDbCheck')?.addEventListener('click', async () => {
            try {
                const res = await adminJsonRequest('/admin/api/system/check-db', { method: 'POST' });
                if (res.ok) {
                    showToast('Целостность cinema.db, users.db и admin.db подтверждена (OK).', 'ok');
                } else {
                    showToast(`Найдены проблемы в БД (битых связей: ${(res.broken_links || []).length}).`, 'warn');
                }
            } catch (err) {
                showToast(err.message || 'Ошибка проверки БД.', 'err');
            }
        });
        document.getElementById('btnFixIconsStorage')?.addEventListener('click', async () => {
            try {
                const res = await adminJsonRequest('/admin/api/system/fix-icons', { method: 'POST' });
                await loadAdminDashboardData();
                showToast(`Проверено иконок: ${res.checked}, обновлено: ${res.updated}.`, 'ok');
            } catch (err) {
                showToast(err.message || 'Ошибка проверки иконок.', 'err');
            }
        });
    }

    function syncWithAuth(authDetail) {
        const wasAuthenticated = Boolean(state.realAuth && state.realAuth.authenticated);
        state.realAuth = authDetail;
        const override = getQueryRoleOverride();
        if (!override) {
            if (wasAuthenticated && (!authDetail || !authDetail.authenticated)) {
                clearAdminTimer();
                if (global.location && typeof global.location.replace === 'function') {
                    global.location.replace('index.html');
                } else if (global.location) {
                    global.location.href = 'index.html';
                }
                return;
            }
            if (authDetail && authDetail.authenticated && authDetail.role === 'Admin') {
                state.role = state.adminAuth.elevated ? 'Admin' : 'User';
                syncProfileHero();
                checkAdminAuthStatus();
                return;
            }
            state.role = 'User';
            clearAdminTimer();
            state.adminAuth = { eligible: false, elevated: false, expiresAtMs: 0, isActive: null, configured: false };
        }
        syncProfileHero();
        updateAdminControlsUI();
    }

    document.addEventListener('bochflix:auth-change', (e) => {
        syncWithAuth(e && e.detail ? e.detail : null);
    });

    function init() {
        bindEvents();
        renderAllAdmin();
        if (global.BochflixAuth && global.BochflixAuth.getState) {
            syncWithAuth(global.BochflixAuth.getState());
        } else {
            syncProfileHero();
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})(window);

"""
Модуль быстрого каскадного поиска фильмов и сериалов для Bochflix (SQLite + Python).

Особенности:
- Полная поддержка кириллицы (в обход ASCII-ограничения SQLite LOWER/LIKE без ICU),
  включая унификацию `ё` -> `е` и очистку пунктуации.
- Поиск сразу по русскому (`title_search`) и оригинальному (`original_title_search`) названиям
  через покрывающие индексы SQLite (без чтения тяжёлых TEXT-полей `description`/`plot`).
- 4-ступенчатый каскад с ранним выходом:
    1. `direct`   — прямое совпадение по русскому/оригинальному названию (или точному PNR);
    2. `layout`   — исправление ошибочной раскладки клавиатуры (QWERTY <-> ЙЦУКЕН);
    3. `translit` — фонетическая транслитерация русского названия, введённого латиницей;
    4. `fuzzy`    — допуск 1-3 опечаток (Damerau-Levenshtein) при длине запроса >= 3.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple, TypeVar

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.utils.pnr import is_valid_pnr

# Разделители, которые заменяются на пробел при нормализации поискового текста
_NON_ALNUM_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_UNDERSCORE_RE = re.compile(r"_+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_HAS_LATIN_RE = re.compile(r"[a-zA-Z]")
_HAS_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")

# Таблицы двустороннего переключения раскладки QWERTY <-> ЙЦУКЕН (включая знаки препинания)
_EN_LAYOUT = "`qwertyuiop[]asdfghjkl;'zxcvbnm,."
_RU_LAYOUT = "ёйцукенгшщзхъфывапролджэячсмитьбю"
_EN_TO_RU_TRANS = str.maketrans(_EN_LAYOUT + _EN_LAYOUT.upper(), _RU_LAYOUT + _RU_LAYOUT.upper())
_RU_TO_EN_TRANS = str.maketrans(_RU_LAYOUT + _RU_LAYOUT.upper(), _EN_LAYOUT + _EN_LAYOUT.upper())

# Правила фонетической транслитерации Latin -> Cyrillic (от длинных диграфов к коротким)
_LAT_TO_CYR_RULES: Tuple[Tuple[str, str], ...] = (
    ("shch", "щ"),
    ("sch", "щ"),
    ("tsya", "тся"),
    ("tsia", "тся"),
    ("zh", "ж"),
    ("kh", "х"),
    ("ch", "ч"),
    ("sh", "ш"),
    ("yu", "ю"),
    ("ju", "ю"),
    ("ya", "я"),
    ("ja", "я"),
    ("yo", "е"),
    ("jo", "е"),
    ("ye", "е"),
    ("je", "е"),
    ("yi", "ый"),
    ("yy", "ый"),
    ("iy", "ий"),
    ("ij", "ий"),
    ("ey", "ей"),
    ("ay", "ай"),
    ("oy", "ой"),
    ("uy", "уй"),
    ("ts", "ц"),
    ("tz", "ц"),
    ("ph", "ф"),
    ("ck", "к"),
)

_LAT_TO_CYR_SINGLE: Dict[str, str] = {
    "a": "а",
    "b": "б",
    "v": "в",
    "w": "в",
    "g": "г",
    "d": "д",
    "e": "е",
    "z": "з",
    "i": "и",
    "j": "й",
    "k": "к",
    "l": "л",
    "m": "м",
    "n": "н",
    "o": "о",
    "p": "п",
    "r": "р",
    "s": "с",
    "t": "т",
    "u": "у",
    "f": "ф",
    "h": "х",
    "c": "к",
    "q": "к",
    "y": "ы",
    "x": "кс",
}


@dataclass(frozen=True)
class SearchRow:
    """Компактная проекция записи из покрывающего индекса таблицы movies."""

    id: int
    pnr: str
    title: str
    original_title: Optional[str]
    title_search: str
    original_title_search: str
    is_series: bool
    year: Optional[int]
    poster_url: Optional[str] = None


@dataclass(frozen=True)
class SearchResult:
    """Структурированный результат каскадного поиска."""

    query: str
    corrected_query: Optional[str]
    match_type: str  # "direct" | "layout" | "translit" | "fuzzy" | "none"
    items: List[SearchRow]


def normalize_search_text(raw: Optional[str]) -> str:
    """
    Приводит строку к каноническому поисковому виду:
    - casefold (корректный нижний регистр для кириллицы и латиницы),
    - `ё` -> `е`,
    - замена пунктуации и подчёркиваний на пробелы,
    - схлопывание пробелов.
    """
    if not raw:
        return ""
    s = str(raw).strip().casefold().replace("ё", "е")
    s = _NON_ALNUM_RE.sub(" ", s)
    s = _UNDERSCORE_RE.sub(" ", s)
    s = _MULTI_SPACE_RE.sub(" ", s).strip()
    return s


def _strip_soft_hard_signs(text_norm: str) -> str:
    """Удаляет мягкий и твёрдый знаки для устойчивого сопоставления с транслитом."""
    return text_norm.replace("ь", "").replace("ъ", "")


def switch_keyboard_layout(raw: str) -> Optional[str]:
    """
    Переключает раскладку QWERTY <-> ЙЦУКЕН.
    Возвращает нормализованный вариант в противоположной раскладке или None,
    если строка не меняется.
    """
    s = (raw or "").strip()
    if not s:
        return None

    has_lat = bool(_HAS_LATIN_RE.search(s))
    has_cyr = bool(_HAS_CYRILLIC_RE.search(s))

    # Если есть латиница (или символы QWERTY вроде [ ] ; ' , . `) без кириллицы -> переводим в кириллицу
    if has_lat and not has_cyr:
        converted = normalize_search_text(s.translate(_EN_TO_RU_TRANS))
    elif has_cyr and not has_lat:
        converted = normalize_search_text(s.translate(_RU_TO_EN_TRANS))
    elif has_lat and has_cyr:
        # Смешанный ввод (например, забыл переключить раскладку в середине слова)
        lat_count = len(_HAS_LATIN_RE.findall(s))
        cyr_count = len(_HAS_CYRILLIC_RE.findall(s))
        if lat_count >= cyr_count:
            converted = normalize_search_text(s.translate(_EN_TO_RU_TRANS))
        else:
            converted = normalize_search_text(s.translate(_RU_TO_EN_TRANS))
    else:
        # Только знаки препинания (например, ",." -> "бю")
        converted = normalize_search_text(s.translate(_EN_TO_RU_TRANS))

    orig_norm = normalize_search_text(s)
    if not converted or converted == orig_norm:
        return None
    return converted


def transliterate_lat_to_cyr(raw: str) -> Optional[str]:
    """
    Фонетическая транслитерация русского текста, набранного латинскими буквами
    (например: `glavnyi geroi` -> `главный герой`, `marsianin` -> `марсианин`,
    `kvest vizhna` -> `квест вижна`).
    """
    base = normalize_search_text(raw)
    if not base or not _HAS_LATIN_RE.search(base):
        return None

    out: List[str] = []
    i = 0
    n = len(base)
    while i < n:
        ch = base[i]
        # Пробелы, цифры и уже кириллические символы оставляем как есть
        if not ("a" <= ch <= "z"):
            out.append(ch)
            i += 1
            continue

        matched_rule = False
        for lat_seq, cyr_seq in _LAT_TO_CYR_RULES:
            seq_len = len(lat_seq)
            if base.startswith(lat_seq, i):
                out.append(cyr_seq)
                i += seq_len
                matched_rule = True
                break
        if matched_rule:
            continue

        # Дифтонги на конце слова: geroi -> герой, samurai -> самурай, muzei -> музей
        if i + 1 < n and base[i + 1] == "i" and ch in ("a", "e", "o", "u"):
            next_is_boundary = (i + 2 == n) or (base[i + 2] == " ")
            if next_is_boundary:
                out.append(_LAT_TO_CYR_SINGLE[ch] + "й")
                i += 2
                continue

        # Контекстное правило для `c`: перед e/i/y часто читается как «ц», иначе «к»
        if ch == "c" and i + 1 < n and base[i + 1] in ("e", "i", "y"):
            out.append("ц")
        else:
            out.append(_LAT_TO_CYR_SINGLE.get(ch, ch))
        i += 1

    result = normalize_search_text("".join(out))
    if not result or result == base:
        return None
    return result


def _upper_bound_prefix(prefix: str) -> str:
    """
    Возвращает верхнюю границу для B-tree range-seek по `col >= prefix AND col < upper`.
    Исключает любые проблемы экранирования спецсимволов LIKE/GLOB.
    """
    return prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _rank_match_against_field(field: str, q: str, q_words: Optional[Sequence[str]] = None) -> Optional[int]:
    """
    Вычисляет ранг релевантности совпадения (меньше — лучше):
      0 — точное совпадение;
      1 — начинается с запроса (префикс названия);
      2 — начинается слово внутри названия (`' ' + q`);
      3 — вхождение подстроки внутри слова;
      4 — все слова многословного запроса присутствуют в названии (в любом порядке / с пропуском союзов);
      None — нет совпадения.
    """
    if not field or not q:
        return None
    if field == q:
        return 0
    if field.startswith(q):
        return 1
    if f" {q}" in field:
        return 2
    if q in field:
        return 3
    if q_words and len(q_words) >= 2 and all(w in field for w in q_words):
        return 4
    return None


def _row_from_tuple(t: Sequence) -> SearchRow:
    return SearchRow(
        id=int(t[0]),
        pnr=str(t[1]),
        title=str(t[2]),
        original_title=str(t[3]) if t[3] else None,
        title_search=str(t[4] or ""),
        original_title_search=str(t[5] or ""),
        is_series=bool(t[6]),
        year=int(t[7]) if t[7] is not None else None,
        poster_url=str(t[8]) if len(t) > 8 and t[8] else None,
    )


def _query_direct_sql(
    db: Session,
    q_norm: str,
    *,
    limit: int,
    is_series: Optional[bool],
    allow_pnr: bool = False,
    raw_query: str = "",
) -> List[SearchRow]:
    """
    Быстрый двухфазный поиск по покрывающим индексам `title_search` и `original_title_search`:
      Фаза 1: O(log N) B-tree range-seek по префиксу.
      Фаза 2: скан покрывающего индекса через INSTR (только если нужно добрать результаты
              или проверить совпадения по словам в середине названия).
    """
    if not q_norm:
        return []

    params: Dict[str, object] = {
        "q": q_norm,
        "q_hi": _upper_bound_prefix(q_norm),
        "fetch_limit": max(limit * 3, 25),
    }
    series_clause = ""
    if is_series is not None:
        series_clause = " AND is_series = :is_series"
        params["is_series"] = 1 if is_series else 0

    q_words = [w for w in q_norm.split() if w]
    candidates: Dict[int, Tuple[int, int, SearchRow]] = {}

    def _register_rows(rows: Sequence[Sequence], *, boost_rank: Optional[int] = None) -> None:
        for raw_row in rows:
            row = _row_from_tuple(raw_row)
            r_ru = _rank_match_against_field(row.title_search, q_norm, q_words)
            r_en = _rank_match_against_field(row.original_title_search, q_norm, q_words)
            ranks = [r for r in (r_ru, r_en, boost_rank) if r is not None]
            if not ranks:
                continue
            best_rank = min(ranks)
            # Небольшое предпочтение основному (русскому) совпадению при равном ранге
            lang_tie = 0 if (r_ru is not None and r_ru == best_rank) else 1
            prev = candidates.get(row.id)
            if prev is None or (best_rank, lang_tie) < (prev[0], prev[1]):
                candidates[row.id] = (best_rank, lang_tie, row)

    # Опциональное точное совпадение по 6-символьному PNR (использует существующий индекс ix_movies_pnr_upper)
    if allow_pnr:
        clean_pnr = raw_query.strip().upper()
        if is_valid_pnr(clean_pnr):
            pnr_sql = text(
                "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
                f"FROM movies WHERE UPPER(pnr) = :pnr{series_clause} LIMIT 1"
            )
            pnr_rows = db.execute(pnr_sql, {**params, "pnr": clean_pnr}).fetchall()
            _register_rows(pnr_rows, boost_rank=0)

    # Фаза 1: префиксный B-tree range-seek по title_search и original_title_search
    prefix_ru_sql = text(
        "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
        "FROM movies "
        f"WHERE title_search >= :q AND title_search < :q_hi{series_clause} "
        "ORDER BY title_search LIMIT :fetch_limit"
    )
    prefix_en_sql = text(
        "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
        "FROM movies "
        f"WHERE original_title_search >= :q AND original_title_search < :q_hi{series_clause} "
        "ORDER BY original_title_search LIMIT :fetch_limit"
    )
    _register_rows(db.execute(prefix_ru_sql, params).fetchall())
    _register_rows(db.execute(prefix_en_sql, params).fetchall())

    # Фаза 2: добор по вхождению слов/подстрок через покрывающий индекс (если кандидатов меньше limit)
    if len(candidates) < limit:
        sub_ru_sql = text(
            "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
            "FROM movies "
            f"WHERE INSTR(title_search, :q) > 0{series_clause} "
            "ORDER BY title_search LIMIT :fetch_limit"
        )
        sub_en_sql = text(
            "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
            "FROM movies "
            f"WHERE INSTR(original_title_search, :q) > 0{series_clause} "
            "ORDER BY original_title_search LIMIT :fetch_limit"
        )
        _register_rows(db.execute(sub_ru_sql, params).fetchall())
        _register_rows(db.execute(sub_en_sql, params).fetchall())

    # Фаза 2б: многословный запрос с пропуском союзов или другим порядком слов (например «лило стич», «герой главный»)
    if len(candidates) < limit and len(q_words) >= 2:
        token_params = dict(params)
        ru_conds = []
        en_conds = []
        for idx, tok in enumerate(q_words[:6]):
            pname = f"tok_{idx}"
            token_params[pname] = tok
            ru_conds.append(f"INSTR(title_search, :{pname}) > 0")
            en_conds.append(f"INSTR(original_title_search, :{pname}) > 0")
        multi_ru_sql = text(
            "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
            "FROM movies "
            f"WHERE ({' AND '.join(ru_conds)}){series_clause} "
            "ORDER BY title_search LIMIT :fetch_limit"
        )
        multi_en_sql = text(
            "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
            "FROM movies "
            f"WHERE ({' AND '.join(en_conds)}){series_clause} "
            "ORDER BY original_title_search LIMIT :fetch_limit"
        )
        _register_rows(db.execute(multi_ru_sql, token_params).fetchall())
        _register_rows(db.execute(multi_en_sql, token_params).fetchall())

    ordered = sorted(
        candidates.values(),
        key=lambda item: (item[0], item[1], len(item[2].title_search), -item[2].id),
    )
    return [item[2] for item in ordered[:limit]]


def _damerau_levenshtein(a: str, b: str, max_dist: int) -> int:
    """
    Ограниченное расстояние Дамерау-Левенштейна (учитывает вставки, удаления,
    замены и перестановку соседних букв — частая опечатка при наборе).
    Возвращает число > max_dist при раннем отсечении.
    """
    len_a, len_b = len(a), len(b)
    if abs(len_a - len_b) > max_dist:
        return max_dist + 1
    if a == b:
        return 0
    if len_a == 0:
        return len_b
    if len_b == 0:
        return len_a

    prev2: Optional[List[int]] = None
    prev1 = list(range(len_b + 1))

    for i in range(1, len_a + 1):
        curr = [i] + [0] * len_b
        row_min = i
        ca = a[i - 1]
        for j in range(1, len_b + 1):
            cost = 0 if ca == b[j - 1] else 1
            val = min(
                prev1[j] + 1,      # удаление
                curr[j - 1] + 1,   # вставка
                prev1[j - 1] + cost,  # замена
            )
            if (
                prev2 is not None
                and i > 1
                and j > 1
                and ca == b[j - 2]
                and a[i - 2] == b[j - 1]
            ):
                trans = prev2[j - 2] + 1
                if trans < val:
                    val = trans
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev2 = prev1
        prev1 = curr

    return prev1[len_b]


def _max_allowed_distance(length: int) -> int:
    if length < 3:
        return 0
    if length <= 5:
        return 1
    if length <= 10:
        return 2
    return 3


def _fuzzy_score_field(field: str, q: str) -> Optional[Tuple[int, int]]:
    """
    Оценивает нечёткое совпадение запроса `q` со строкой `field` (полностью, по префиксу
    или по отдельным словам названия). Возвращает `(distance, scope_penalty)` либо None.
    """
    if not field or not q:
        return None

    q_clean = _strip_soft_hard_signs(q)
    f_clean = _strip_soft_hard_signs(field)
    if not q_clean or not f_clean:
        return None

    # Точное вхождение после снятия ь/ъ (частый случай при транслите вроде `prigotovitsya`)
    if q_clean in f_clean:
        return (0, 0 if f_clean.startswith(q_clean) else 1)

    # Совпадение без учёта пробелов (например `vision quest` <-> `VisionQuest`)
    q_compact = q_clean.replace(" ", "")
    f_compact = f_clean.replace(" ", "")
    if len(q_compact) >= 4 and q_compact in f_compact:
        return (0, 0 if f_compact.startswith(q_compact) else 1)

    max_dist = _max_allowed_distance(len(q_clean))
    if max_dist == 0:
        return None

    best: Optional[Tuple[int, int]] = None

    def _consider(dist: int, penalty: int) -> None:
        nonlocal best
        if dist <= max_dist:
            cand = (dist, penalty)
            if best is None or cand < best:
                best = cand

    # 1. Сравнение со всей строкой названия
    _consider(_damerau_levenshtein(q_clean, f_clean, max_dist), 0)

    # 2. Сравнение с префиксом названия (если пользователь ввёл часть названия с опечаткой)
    if len(f_clean) > len(q_clean):
        for delta in (0, 1, -1):
            cut = len(q_clean) + delta
            if cut >= 3:
                _consider(_damerau_levenshtein(q_clean, f_clean[:cut], max_dist), 1)

    # 3. Сравнение по словам (или скользящему окну слов для многословного запроса)
    q_words = q_clean.split()
    f_words = f_clean.split()
    if len(q_words) == 1:
        qw = q_words[0]
        w_max = _max_allowed_distance(len(qw))
        if w_max > 0:
            for idx, fw in enumerate(f_words):
                d = _damerau_levenshtein(qw, fw, w_max)
                if d <= w_max:
                    _consider(d, 1 if idx == 0 else 2)
                elif len(fw) > len(qw) >= 4:
                    d_pref = _damerau_levenshtein(qw, fw[: len(qw)], w_max)
                    if d_pref <= w_max:
                        _consider(d_pref, 2)
    elif len(q_words) <= len(f_words):
        win = len(q_words)
        for start in range(len(f_words) - win + 1):
            chunk = " ".join(f_words[start : start + win])
            _consider(_damerau_levenshtein(q_clean, chunk, max_dist), 1 if start == 0 else 2)

    return best


def _query_fuzzy_fallback(
    db: Session,
    candidate_queries: Sequence[Tuple[str, str]],
    *,
    limit: int,
    is_series: Optional[bool],
) -> Tuple[Optional[str], List[SearchRow]]:
    """
    Шаг 4 каскада: нечёткий поиск по лёгкой проекции (из покрывающего индекса)
    по набору нормализованных вариантов запроса `(label_query, q_norm)`.
    """
    valid_queries = [(label, q) for label, q in candidate_queries if len(q) >= 3]
    if not valid_queries:
        return None, []

    params: Dict[str, object] = {}
    series_clause = ""
    if is_series is not None:
        series_clause = " WHERE is_series = :is_series"
        params["is_series"] = 1 if is_series else 0

    sql = text(
        "SELECT id, pnr, title, original_title, title_search, original_title_search, is_series, year, poster_url "
        f"FROM movies{series_clause} "
        "ORDER BY title_search"
    )
    rows = [_row_from_tuple(r) for r in db.execute(sql, params).fetchall()]
    if not rows:
        return None, []

    scored: Dict[int, Tuple[int, int, int, str, SearchRow]] = {}
    for q_priority, (label_q, q_norm) in enumerate(valid_queries):
        for row in rows:
            s_ru = _fuzzy_score_field(row.title_search, q_norm)
            s_en = _fuzzy_score_field(row.original_title_search, q_norm)
            scores = [s for s in (s_ru, s_en) if s is not None]
            if not scores:
                continue
            best_dist, scope_pen = min(scores)
            key = (best_dist, scope_pen, q_priority, label_q, row)
            prev = scored.get(row.id)
            if prev is None or (key[0], key[1], key[2]) < (prev[0], prev[1], prev[2]):
                scored[row.id] = key

    if not scored:
        return None, []

    ordered = sorted(scored.values(), key=lambda x: (x[0], x[1], x[2], -x[4].id))[:limit]
    best_label = ordered[0][3]
    return best_label, [x[4] for x in ordered]


def search_movies_cascade(
    db: Session,
    raw_query: str,
    *,
    limit: int = 10,
    is_series: Optional[bool] = None,
) -> SearchResult:
    """
    Выполняет каскадный поиск по фильмам и сериалам с ранним выходом:
      1. Direct (русское + оригинальное английское название + точный PNR).
      2. Layout (QWERTY <-> ЙЦУКЕН).
      3. Translit (фонетический латинский ввод русского названия).
      4. Fuzzy (1-3 опечатки + транслит без ь/ъ).
    """
    clean_raw = (raw_query or "").strip()
    q_norm = normalize_search_text(clean_raw)
    if not q_norm:
        return SearchResult(query=clean_raw, corrected_query=None, match_type="none", items=[])

    # Шаг 1: Прямой поиск (если англоязычный фильм введён по-английски — сразу сработает здесь!)
    direct_hits = _query_direct_sql(
        db,
        q_norm,
        limit=limit,
        is_series=is_series,
        allow_pnr=True,
        raw_query=clean_raw,
    )
    if direct_hits:
        return SearchResult(
            query=clean_raw,
            corrected_query=None,
            match_type="direct",
            items=direct_hits,
        )

    # Шаг 2: Ошибка раскладки клавиатуры (например, `ukfdysq` -> `главный`, `акуу пгн` -> `free guy`)
    layout_q = switch_keyboard_layout(clean_raw)
    if layout_q:
        layout_hits = _query_direct_sql(db, layout_q, limit=limit, is_series=is_series)
        if layout_hits:
            return SearchResult(
                query=clean_raw,
                corrected_query=layout_q,
                match_type="layout",
                items=layout_hits,
            )

    # Шаг 3: Фонетическая транслитерация русского названия латиницей (например, `marsianin` -> `марсианин`)
    translit_q = transliterate_lat_to_cyr(clean_raw)
    if translit_q and translit_q != layout_q:
        translit_hits = _query_direct_sql(db, translit_q, limit=limit, is_series=is_series)
        if translit_hits:
            return SearchResult(
                query=clean_raw,
                corrected_query=translit_q,
                match_type="translit",
                items=translit_hits,
            )

    # Шаг 4: Нечёткий поиск (опечатки и спорный транслит вроде `prigotovitsya` / `аладиин` / `glavnij`)
    fuzzy_candidates: List[Tuple[str, str]] = [(q_norm, q_norm)]
    if translit_q:
        fuzzy_candidates.append((translit_q, translit_q))
    if layout_q:
        fuzzy_candidates.append((layout_q, layout_q))

    best_label, fuzzy_hits = _query_fuzzy_fallback(
        db,
        fuzzy_candidates,
        limit=limit,
        is_series=is_series,
    )
    if fuzzy_hits:
        corrected = best_label if best_label and best_label != q_norm else fuzzy_hits[0].title
        return SearchResult(
            query=clean_raw,
            corrected_query=corrected,
            match_type="fuzzy",
            items=fuzzy_hits,
        )

    return SearchResult(query=clean_raw, corrected_query=None, match_type="none", items=[])


_T = TypeVar("_T")


def cascade_search_records(
    records: Sequence[_T],
    raw_query: str,
    fields_fn: Callable[[_T], Sequence[Optional[str]]],
) -> Tuple[List[_T], Optional[str], str]:
    """
    Универсальный 4-ступенчатый каскадный поиск по произвольной коллекции объектов:
      1. direct   — нормализованное совпадение по полям;
      2. layout   — исправление раскладки QWERTY <-> ЙЦУКЕН;
      3. translit — фонетическая транслитерация Latin -> Cyrillic;
      4. fuzzy    — нечёткое сопоставление (1-3 опечатки).
    Возвращает `(matched_records, corrected_query, match_type)`.
    """
    clean_raw = (raw_query or "").strip()
    q_norm = normalize_search_text(clean_raw)
    if not q_norm:
        return list(records), None, "none"

    indexed_fields: List[Tuple[int, _T, List[str]]] = []
    for idx, rec in enumerate(records):
        norm_vals = [normalize_search_text(v) for v in fields_fn(rec) if v]
        indexed_fields.append((idx, rec, [val for val in norm_vals if val]))

    def _run_direct(query_norm: str) -> List[_T]:
        words = [w for w in query_norm.split() if w]
        scored: List[Tuple[int, int, int, _T]] = []
        for idx, rec, fvals in indexed_fields:
            best: Optional[Tuple[int, int]] = None
            for f_idx, fval in enumerate(fvals):
                rank = _rank_match_against_field(fval, query_norm, words)
                if rank is None:
                    continue
                cand = (rank, f_idx)
                if best is None or cand < best:
                    best = cand
            if best is not None:
                scored.append((best[0], best[1], idx, rec))
        scored.sort(key=lambda item: (item[0], item[1], item[2]))
        return [item[3] for item in scored]

    # Шаг 1: Прямой поиск
    direct_hits = _run_direct(q_norm)
    if direct_hits:
        return direct_hits, None, "direct"

    # Шаг 2: Раскладка QWERTY <-> ЙЦУКЕН
    layout_q = switch_keyboard_layout(clean_raw)
    if layout_q:
        layout_hits = _run_direct(layout_q)
        if layout_hits:
            return layout_hits, layout_q, "layout"

    # Шаг 3: Транслит Latin -> Cyrillic
    translit_q = transliterate_lat_to_cyr(clean_raw)
    if translit_q and translit_q != layout_q:
        translit_hits = _run_direct(translit_q)
        if translit_hits:
            return translit_hits, translit_q, "translit"

    # Шаг 4: Нечёткий поиск (Damerau-Levenshtein)
    candidates: List[Tuple[str, str]] = [(q_norm, q_norm)]
    if translit_q:
        candidates.append((translit_q, translit_q))
    if layout_q:
        candidates.append((layout_q, layout_q))
    valid_candidates = [(label, q) for label, q in candidates if len(q) >= 3]

    if valid_candidates:
        fuzzy_scored: Dict[int, Tuple[int, int, int, int, str, _T]] = {}
        for q_prio, (label_q, q_cand) in enumerate(valid_candidates):
            for idx, rec, fvals in indexed_fields:
                for f_idx, fval in enumerate(fvals):
                    score = _fuzzy_score_field(fval, q_cand)
                    if score is None:
                        continue
                    dist, pen = score
                    cand_key = (dist, pen, q_prio, f_idx, label_q, rec)
                    prev = fuzzy_scored.get(idx)
                    if prev is None or cand_key[:4] < prev[:4]:
                        fuzzy_scored[idx] = cand_key

        if fuzzy_scored:
            ordered = sorted(fuzzy_scored.values(), key=lambda x: (x[0], x[1], x[2], x[3]))
            best_label = ordered[0][4]
            return [x[5] for x in ordered], best_label, "fuzzy"

    return [], None, "none"

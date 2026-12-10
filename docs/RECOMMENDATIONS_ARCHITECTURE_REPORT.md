# Отчёт о работе и архитектуре системы рекомендаций Bochflix

**Дата актуализации:** 5 декабря 2026  
**Статус:** внедрена, инициализирована (`data/recommendations.db`), покрыта автотестами (`117/117 passed`)  
**Сопутствующий документ:** [Bochflix_Recommendations_Textbook.pdf](./Bochflix_Recommendations_Textbook.pdf) (12-страничный иллюстрированный учебник)

---

## 1. Резюме проекта и цели интеграции

В онлайн-кинотеатр **Bochflix** внедрена модульная гибридная рекомендательная система `recommendations/` (корневой пакет наравне с `auth/` и `user_data/`), без тяжёлых внешних ML-зависимостей (чистый Python + SQLAlchemy + ленивый импорт FastAPI в HTTP-слое).

**Ключевые архитектурные цели:**
1. **Точечный охват (2 витрины)**: персонализация применяется строго на **Hero Banner** (главный промо-слайдер, `is_hero_banner = True`) и на секции **«Новое и популярное» → «Для вас»**. Все остальные жанровые ленты и каталог (`/api/categories`, `/api/catalog/categories`, `/api/movies?category_slug=...`) работают без изменений.
2. **Полная изоляция баз данных**: таблицы рекомендаций (7 таблиц) вынесены в отдельную SQLite БД `data/recommendations.db` (режим `WAL`). Каталог `data/cinema.db` (строго 3 таблицы: `categories`, `episodes`, `movies`) и база пользователей `data/users.db` открываются **только на чтение** (`PRAGMA query_only = ON`). SQL `JOIN` между базами отсутствуют.
3. **Разделение «Гость vs Авторизованный пользователь»**:
   - **Гость** → единый общий гостевой профиль (`guest`, стратегия `cold_start`, глобальный кэш `global_ttl = 3600 с`), заголовок секции **«Новое и популярное»**.
   - **Авторизованный пользователь** → строковый UUID (`Users.UID`), два целевых `POST`-запроса (`POST /api/recommendations/hero-banners` и `POST /api/recommendations/for-you`), возвращающие упорядоченные `ids` и `pnrs` без раскрытия raw `UID`; заголовок секции динамически меняется на **«Для вас»**.
4. **Трёхэтапный сбор пользовательских сигналов (A · B · C)** с уважением к cookie-согласию (`BochflixCookieBanner.hasConsent()`) и полной анонимностью гостевых хитов.
5. **Учёт актуального года выпуска из OMDb** (`movies.year`, обновляется воркером `_rating_sync_worker` раз в 24 ч при ежечасной проверке) с мягким fallback на дату добавления `rec_content_meta.added_at`.

---

## 2. Общая архитектура системы

```mermaid
flowchart LR
    subgraph Client["1. Браузер (Frontend)"]
        FL["frontend_loader.js / catalog.js<br/>credentials: 'include'"]
        RT["rec-tracker.js<br/>Этап B (EARLY_EXIT) + Этап C"]
        SC["script.js / movie.js<br/>трейлеры и плеер"]
        CB["cookie-banner.js<br/>hasConsent()"]
        CB -.-> RT
        SC --> RT
    end

    subgraph Proxy["2. Nginx (:8080)"]
        NC["GET /api/banners<br/>catalog_api_cache 30s"]
        NR["/api/(v1/)?recommendations/*<br/>rec_limit 60r/m · no cache · Cookie"]
        NA["/api/user/* · /api/movies"]
    end

    subgraph App["3. FastAPI (:8000)"]
        MR["backend/routes/movies.py<br/>guest rank_candidates"]
        UD["user_data/router.py<br/>Этап B: emit_* hooks"]
        RR["recommendations/router.py<br/>POST hero-banners / for-you<br/>POST events / guest-hits · admin/*"]
        RS["RecommendationService<br/>TTLCache + Snapshot + Ranker"]
        SH["RecommendationScheduler<br/>раз в 10 мин (to_thread)"]
        MR --> RS
        UD --> RS
        RR --> RS
        SH --> RS
    end

    subgraph Storage["4. Изолированные БД SQLite (WAL)"]
        CDB[("data/cinema.db<br/>movies · categories · episodes")]
        UDB[("data/users.db<br/>Users · History · Favorites · Watch_Later")]
        RDB[("data/recommendations.db<br/>7 таблиц rec_* + user_genre_interests")]
    end

    FL -->|"Гость: GET /api/banners"| NC --> MR
    FL -->|"Юзер: 2× POST (IDs/PNRs)"| NR --> RR
    RT -->|"POST /events (auth)<br/>POST /guest-hits (anon)"| NR
    FL --> NA --> MR
    UD -->|"R/W"| UDB
    RS -->|"read-only (query_only=ON)"| CDB
    RS -->|"Этап A: read-only sync"| UDB
    RS -->|"R/W (WAL)"| RDB
```

---

## 3. Структура и объём кодовой базы

| Файл | Строк | Назначение |
|---|---:|---|
| `recommendations/__init__.py` | 15 | Публичные экспорты: `setup_recommendations`, `RecommendationService`, `get_service`, `configure_service` |
| `recommendations/__main__.py` | 3 | Точка входа `python -m recommendations` |
| `recommendations/db.py` | 113 | Фабрики SQLite-сессий: `recommendations.db` (R/W, `WAL`) и `cinema.db` (R/O, `query_only=ON`) |
| `recommendations/schema.py` | 118 | DDL 7 изолированных таблиц (`user_id TEXT`, `source_key`, `rec_guest_hits`) |
| `recommendations/config.py` | 176 | `RecommendationConfig`, загрузка `REC_*` и `REC_WEIGHT_*` из окружения |
| `recommendations/events.py` | 88 | 11 типов событий, веса, `GUEST_ALLOWED_EVENTS`, нормализация ≥ 90 % |
| `recommendations/repository.py` | 750 | Весь параметризованный SQL; разделение `catalog_session` и `rec_session`; `ESCAPE '\'` |
| `recommendations/snapshot.py` | 150 | Снимок каталога (`year`, `is_hero_banner`, `is_series`, `duration_sec`) и векторов пользователей |
| `recommendations/vectors.py` | 45 | `SparseVector` с предпосчитанной L2-нормой, `cosine()`, `minmax_normalize()` |
| `recommendations/pipeline.py` | 404 | 5 генераторов кандидатов, `LinearRanker`, `recency_score` (OMDb `year`), мягкий `rank_pool()` |
| `recommendations/strategy.py` | 182 | `StrategySelector`, `ColdStartStrategy`, `HybridStrategy`, `PersonalStrategy` |
| `recommendations/profile.py` | 107 | Пакетная обработка `rec_events` → `user_genre_interests`, `rec_user_item_scores`, `rec_user_state` |
| `recommendations/users_sync.py` | 329 | **Этап A**: read-only идемпотентный импорт из `data/users.db` (с учётом серий сериалов) |
| `recommendations/hooks.py` | 371 | **Этап B**: fail-safe sync (`record_*`) и async (`emit_*`) хуки для `user_data/router.py` |
| `recommendations/synthetic.py` | 167 | Генератор синтетических профилей `synth_000001..` по 3 жанровым кластерам |
| `recommendations/cache.py` | 75 | Потокобезопасный LRU `TTLCache` с точечной инвалидацией по `user_id` |
| `recommendations/scheduler.py` | 44 | Фоновый `asyncio`-планировщик (`initial_delay=5 с`, `interval=600 с`, `asyncio.to_thread`) |
| `recommendations/service.py` | 1026 | Фасад `RecommendationService`: `recommend_hero_banners`, `recommend_for_you`, `rank_candidates`, fallback |
| `recommendations/router.py` | 564 | FastAPI-роутеры (`core`, `admin`, `legacy`) с JWT, CSRF `Origin`, `require_admin`, без утечки `UID` |
| `recommendations/integration.py` | 86 | `setup_recommendations(app)`: регистрация маршрутов и обёртка `lifespan` |
| `recommendations/cli.py` | 158 | CLI: `init`, `sync-users`, `seed`, `refresh`, `matrix`, `demo`, `clear` |
| `recommendations/util.py` | 42 | UTC ISO-время и безопасное разбиение `IN (...)` на чанки по 450–500 элементов |
| `front-end/JS/rec-tracker.js` | 752 | **Этапы B + C**: автономный клиентский трекер + `fetchHeroBanners()` / `fetchForYou()` |
| `tests/test_recommendations.py` | 1306 | 23 автотеста (ядро, безопасность с `auth/`, e2e `backend.main:app`, `jsc` JS-тест, dry-run БД) |

**Итого по новому модулю:** 5 013 строк Python (`recommendations/`) + 752 строки JS + 1 306 строк тестов = **7 071 строка**.  
**Точечные правки в основном проекте (13 файлов):** `backend/main.py` (+3), `backend/routes/movies.py` (+42/-4), `user_data/router.py` (+32/-3), `deploy/nginx.conf` (+28), `.env.example` (+9), `front-end/HTML/{index,catalog,information,movie}.html` (+4), `front-end/JS/{frontend_loader,catalog,script,movie}.js`.

---

## 4. Схема базы данных `data/recommendations.db`

| Таблица | Первичный ключ | Назначение |
|---|---|---|
| `rec_events` | `id` (AUTOINCREMENT) | Сырые события авторизованных юзеров (`user_id TEXT`, `content_id`, `event_type`, `processed`, `synthetic`, `source_key TEXT UNIQUE WHERE NOT NULL`) |
| `user_genre_interests` | `(user_id, genre_id)` | Нормализованная матрица заинтересованности в жанрах (`score >= 0.0`) |
| `rec_user_item_scores` | `(user_id, content_id)` | Агрегированный сигнал «пользователь — фильм» (`score`, `completed`, `last_event_at`) |
| `rec_user_state` | `user_id` | Счётчик сильных положительных действий `positive_actions` (вход `StrategySelector`) |
| `rec_content_meta` | `content_id` | Вспомогательные метаданные (`added_at` fallback, `age_rating`, `series_id`, `season`, `episode`) |
| `rec_item_stats` | `content_id` | Популярность `popularity_30d` (`rec_events` + анонимные `rec_guest_hits`) |
| `rec_guest_hits` | `(content_id, hit_date, event_type)` | **Этап C**: строго анонимные дневные счётчики интереса гостей (`hits >= 0`, без PII) |

---

## 5. Модель событий, математика и стратегии

### 5.1. Таблица весов событий (переопределяется `REC_WEIGHT_<EVENT>`)

| Категория | Событие | Вес | Учёт в `positive_actions` | Доступно гостю (`guest-hits`) |
|---|---|---:|:---:|:---:|
| Сильное позитивное | `FAVORITE_ADDED` | `+3.0` | Да | Нет |
| Сильное позитивное | `COMPLETED` (≥ 90 %) | `+2.0` | Да | Нет |
| Сильное позитивное | `WATCH_LATER_ADDED` | `+2.0` | Да | Нет |
| Сильное позитивное | `SHORT_SAVED` | `+2.0` | Да | Нет |
| Сильное позитивное | `ACTIVE_VIEW` | `+1.0` | Да | Нет |
| Мягкое позитивное (этап C) | `TRAILER_VIEW` (≥ 10 с) | `+0.5` | Нет | **Да** |
| Мягкое позитивное (этап C) | `DETAIL_VIEW` (≥ 5 с) | `+0.3` | Нет | **Да** |
| Мягкое позитивное (этап C) | `BANNER_CLICK` | `+0.2` | Нет | **Да** |
| Негативное / откат | `EARLY_EXIT` | `-1.0` | Нет (пол `0.0`) | Нет |
| Негативное / откат | `WATCH_LATER_REMOVED` | `-1.0` | Нет (пол `0.0`) | Нет |
| Негативное / откат | `FAVORITE_REMOVED` | `-1.5` | Нет (пол `0.0`) | Нет |

### 5.2. Формулы ранжирования

- **Косинусное сходство** между вектором пользователя $\mathbf{u}$ и бинарным вектором жанров фильма $\mathbf{v}_i$ (без форматных категорий `movies`, `series`, `error_category`):
  $$\mathrm{Sim}_{\text{genre}}(u, i) = \frac{\mathbf{u} \cdot \mathbf{v}_i}{\|\mathbf{u}\|_2 \, \|\mathbf{v}_i\|_2} \in [0, 1]$$
- **Свежесть с учётом OMDb `movies.year`** (`recency_year_weight = 0.5`, $\tau_d = 60$ дн., $\tau_y = 5$ лет):
  $$\mathrm{Recency}(i) = \begin{cases} 0.5 \cdot e^{-\Delta\text{days}/60} + 0.5 \cdot e^{-\max(0, Y_{\text{now}} - Y_i)/5}, & \text{если } Y_i \neq \text{NULL} \\ e^{-\Delta\text{days}/60}, & \text{если } Y_i = \text{NULL} \end{cases}$$
- **Линейный ранжировщик (`PersonalStrategy`)**:
  $$\mathrm{Score}(u, i) = 0.45 \cdot \mathrm{Sim}_{\text{genre}} + 0.25 \cdot \mathrm{ItemPop} + 0.15 \cdot \mathrm{Recency} + 0.15 \cdot \mathrm{CollabScore}$$
- **Единый гостевой / Cold-Start скор**:
  $$\mathrm{Score}_{\text{cold}}(i) = 0.50 \cdot \mathrm{ItemPop} + 0.30 \cdot \frac{\mathrm{rating}_i}{10} + 0.20 \cdot \min\big(1,\ \mathrm{Recency}(i) + 0.35 \cdot \mathbb{I}[\text{tag} \in \{\text{new}, \text{new\_popular}\}]\big)$$
- **Гибридный скор (`HybridStrategy`, 5–9 действий)**:
  $$\mathrm{Score}_{\text{hybrid}}(u, i) = 0.5 \cdot \mathrm{Score}(u, i) + 0.5 \cdot \mathrm{Score}_{\text{cold}}(i)$$
- **Мягкий штраф просмотренного (`rank_pool`)**: фильмы с `completed = 1` **не удаляются** (чтобы витрины из 7 фильмов не опустели), а умножаются на `watched_penalty = 0.3` и получают `reason = "watched_fallback"`.

---

## 6. Три этапа отслеживания пользователей

1. **Этап A — пассивная синхронизация (`recommendations/users_sync.py`)**:
   - Читает `data/users.db` с `PRAGMA query_only = ON` (`Favorites_Link`, `Watch_Later`, `History`, `Episode_History`).
   - Идемпотентность обеспечивается уникальным `source_key` (`fav:`, `wl:`, `hist_done:`, `hist_act:`, `ep_act:`).
   - Для сериалов завершённая серия даёт `ACTIVE_VIEW`, а `COMPLETED` выставляется только когда число завершённых серий `>= COUNT(*)` в таблице `episodes`.
2. **Этап B — real-time серверные хуки + `EARLY_EXIT` (`recommendations/hooks.py` + `user_data/router.py` + `movie.js`)**:
   - Изменения избранного, «смотреть позже» и прогресса немедленно записываются в `rec_events` через `asyncio.to_thread` под `try/except` (сбой рекомендаций никогда не ломает `user_data`).
   - `EARLY_EXIT` принимается только при выполнении **всех** условий: `!was_finished`, `session_start_pos < 15 с`, реальное время просмотра (без перемоток, `0 < dt <= 5 с`) в диапазоне `10..120 с` и `< 10 %` длительности фильма.
3. **Этап C — мягкие сигналы и анонимные гостевые хиты (`front-end/JS/rec-tracker.js` + `rec_guest_hits`)**:
   - Проверяет согласие `BochflixCookieBanner.hasConsent()` перед отправкой.
   - Дедупликация в рамках сессии (`sessionStorage`, ключ `bochflix_rec_sent_v1`, лимит 300 записей).
   - `DETAIL_VIEW` (≥ 5 с видимой вкладки `information.html`), `TRAILER_VIEW` (≥ 10 с воспроизведения трейлера в слайдере или плеере), `BANNER_CLICK` (`keepalive: true`).
   - Для гостей используется отдельный `POST /api/recommendations/guest-hits` с `credentials: 'omit'` — сохраняется только суточный агрегат `hits`.

---

## 7. Безопасность и адаптация под стандарты Bochflix

- **Убран небезопасный `X-User-Id`**: по умолчанию используется `auth.dependencies.get_optional_uid` (httpOnly cookie `access_token` или Bearer JWT). Поддельный `X-User-Id` полностью игнорируется.
- **Скрытие `UID`**: ни один пользовательский ответ (`RecommendationIdsOut`, `RecommendationsOut`) не содержит строковый UUID — возвращается только `profile_type: "guest" | "user"`.
- **CSRF-защита**: `auth.dependencies.verify_csrf_origin` на всех `POST` и `DELETE` эндпоинтах.
- **Защита `/admin/*`**: удалён небезопасный обход по `127.0.0.1` (за Nginx все запросы приходят с loopback). Требуется роль `Admin` в таблице `Users` (`auth.dependencies.require_admin`) либо совпадение `X-Admin-Token` с `REC_ADMIN_TOKEN` через `hmac.compare_digest`.
- **Nginx (`deploy/nginx.conf`)**: выделенная зона `rec_limit` (`60r/m`, `burst=20`, `client_max_body_size 32k`), проброс `Cookie`, без `proxy_cache`.
- **HTTP-кэш**: `Cache-Control: private, no-store` для авторизованных и `public, max-age=60` для единого гостевого профиля (`Vary: Cookie, Authorization`).

---

## 8. Живые метрики после внедрения (обезличенные)

*Срез `data/cinema.db` и `data/recommendations.db` на 5 декабря 2026 (UUID пользователей обезличены):*

- **Каталог (`cinema.db`)**: 7 фильмов/сериалов (все 7 `is_hero_banner = 1`, 6 `new_popular`, 1 `new`, 1 сериал с 8 сериями). У 6 из 7 заполнен `year` из OMDb (`2015..2026`), у 1 (`K2JFC7`) — `NULL` (работает fallback на `added_at`).
- **Жанровая матрица**: 6 содержательных жанров (`Мультфильмы`, `Боевики`, `Фантастика`, `Драмы`, `Груз 200`, `Приключения`); форматные категории (`Bochflix`, `Фильмы`, `Сериалы`) исключены.
- **Собранные события (`rec_events`)**: **46 записей** (45 синхронизированы из `users.db` + 1 живой `DETAIL_VIEW` с фронтенда):
  - `ACTIVE_VIEW`: 24 · `FAVORITE_ADDED`: 12 · `WATCH_LATER_ADDED`: 9 · `DETAIL_VIEW`: 1.
- **Распределение 8 активных профилей по стратегиям**:
  - `personal` (≥ 10 действий): **1** пользователь (`17` действий);
  - `hybrid` (5–9 действий): **3** пользователя (`7`, `6`, `6` действий);
  - `cold_start` (< 5 действий): **4** пользователя (`3`, `3`, `2`, `1` действий).

---

## 9. Итоги тестирования и исправленные дефекты

| Проверка | Инструмент | Результат |
|---|---|---|
| Все автотесты проекта (`tests/`, `auth/tests/`) | `pytest -q` | **117 passed, 0 failed, 0 skipped** (`4.41 s`) |
| Клиентский трекер `rec-tracker.js` | JavaScriptCore (`jsc`) | **PASSED** (consent, dedup, guest `omit`, seek-фильтр, `EARLY_EXIT`, `TRAILER_VIEW`, `DETAIL_VIEW`) |
| Синтаксис 5 JS-файлов (`rec-tracker`, `frontend_loader`, `catalog`, `script`, `movie`) | `jsc checkSyntax()` | **5 / 5 `SYNTAX_OK`** |
| Конфигурация Nginx | `nginx -t` | **`syntax is ok` / `test is successful`** |
| Целостность БД после тестов | `sqlite3` | 0 тестового мусора в `recommendations.db`; в `cinema.db` строго 3 таблицы |

**Дефекты, выявленные и устранённые до завершения:**
1. В `rec-tracker.js` (`postJsonKeepalive`) добавлен fallback на `fetch` при отсутствии `Request` и `navigator.sendBeacon`.
2. В `frontend_loader.js` исправлен вызов `BochflixUserData.syncUI()` → `syncAllButtons()` и добавлены отсутствовавшие селекторы `POPULAR_SECTION` / `CARD_TITLE`.
3. В `router.py` убран deprecation warning `HTTP_422_UNPROCESSABLE_ENTITY` → `HTTP_422_UNPROCESSABLE_CONTENT`.
4. В `hooks.py` добавлена проверка `_matches_active_database()`, исключившая запись тестовых данных `test_user_data.py` в рабочую `data/recommendations.db`.

---

## 10. Рекомендации по эксплуатации

1. **Перезагрузка Nginx** для активации `rec_limit`: `nginx -s reload` (или `./scripts/restart_servers.sh`).
2. **Обновление кэша браузера** (`Cmd+Shift+R`), так как для `/JS/` задан `max-age=86400`.
3. **Полезные CLI-команды** (из корня репозитория):
   ```bash
   .venv/bin/python -m recommendations sync-users   # повторный идемпотентный импорт из users.db
   .venv/bin/python -m recommendations refresh      # принудительный пересчёт и прогрев кэша
   .venv/bin/python -m recommendations matrix       # просмотр матрицы интересов
   .venv/bin/python -m recommendations seed --users 50  # генерация синтетиков для CF
   .venv/bin/python -m recommendations clear        # безопасное удаление только synth_*
   ```

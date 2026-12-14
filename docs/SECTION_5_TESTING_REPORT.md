# Раздел 5. Тестирование — отчёт, сценарии, тест-кейсы, нагрузочные замеры и трассируемость

**Студенты:** Бочкарёв Дмитрий (ИБ-125), Попов Иван (ИСБ-125)  
**Проект:** «Онлайн-кинотеатр» (программная реализация **Bochflix**)

Документ фиксирует результаты этапа 5 («Тестирование»): состав автоматических unit- и end-to-end тестов, инструкции по запуску, описание тестовых сценариев по сквозным потокам **`С-01 … С-13`** (и `С-14` для админ-панели ADR-03), структурированный реестр тест-кейсов `TC-01 … TC-20`, результаты нагрузочного тестирования против порогов **`НФТ-7.1`** и проверки безопасности (`НФТ-7.4`), сводку покрытия кода, обновлённую **42-строчную таблицу трассируемости требований (`ФТ-01 … ФТ-36`, `НФТ-7.1 … НФТ-7.6`)** со столбцом «Тест / тест-кейс» и журнал использования LLM.

---

## 1. Стратегия тестирования и состав тестовых наборов

Тестирование построено по двухуровневой модели с чётким разделением быстрых изолированных проверок для CI и сквозных проверок против уже запущенного окружения:

| Уровень | Расположение | Объём | Зависимость от поднятого сервера | Время прогона | Назначение |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **Unit / компонентные** | `auth/tests/` (2 файла), `tests/` (9 файлов) | **169 тестов** (`PASSED`) | Не требуется (in-memory / временные SQLite БД, моки OMDb) | **8.68 с** | Проверка бизнес-логики, расчётов, валидации, граничных значений, безопасности, миграций и API-контрактов |
| **End-to-End (E2E)** | `e2e/test_e2e_flows.py` (отдельный набор, не входит в сборку приложения) | **12 тестов** (`PASSED`) | Запускается против уже поднятого окружения (`BOCHFLIX_BASE_URL` / `--base-url`) | **2.00 с** | Сквозные пользовательские пути через Nginx + FastAPI + 4 SQLite БД и контроль доступа |
| **Нагрузочные и resilience** | `e2e/load_test.py` (отдельный CLI-инструмент) | **4 сценария** (123+ запросов) | Запускается против уже поднятого окружения (`BOCHFLIX_BASE_URL` / `--base-url`) | **~6 с** | Проверка порогов `НФТ-7.1` (`<= 3 с` главная, `<= 2 с` каталог/поиск), устойчивости SQLite WAL и защит (`413`, `429`) |

Разделение наборов закреплено в `pytest.ini` (`testpaths = tests auth/tests`, `norecursedirs = e2e ...`): запуск `.venv/bin/pytest` выполняет только изолированные unit-тесты без поднятого приложения, а E2E-набор запускается отдельной командой против локального стенда или контура Staging.

### 1.1. Состав unit-тестов по модулям (`169 passed`)

| Файл тестов | Тестов | Проверяемая функциональность |
| :--- | :---: | :--- |
| `auth/tests/test_auth.py` | 17 | Регистрация, NFKC/кириллица, Argon2id, HttpOnly cookies, ротация refresh-токенов, reuse-detection, `logout-all`, CSRF Origin, `require_admin` по БД |
| `auth/tests/test_admin_auth.py` | 8 | Схема `admin.db`, 2FA elevation (1 ч), подмена админ-токена, блокировка `deactivated` после 3 ошибок, CLI-реактивация, blacklist JTI |
| `tests/test_backend.py` | 30 | PNR-коды, `category_ids` и отказоустойчивый парсер, каталог, сериалы/эпизоды, метаданные MP4, баннеры, `manage_db.py`, защита мутирующих `/api/*` |
| `tests/test_user_data.py` | 32 | Прогресс фильмов/серий (порог 90%), история, Избранное/Смотреть позже (лимиты 500/1000), импорт `localStorage`, шеринг по токену, изоляция, UI/Nginx |
| `tests/test_recommendations.py` | 24 | SparseVector/косинусное сходство, нормализация, линейный ранжер, стратегии (холодный старт/гибрид/персональная), планировщик, синхронизация `users.db`, legacy-роуты (`personal`, `trending`, `similar`, `next`), безопасность |
| `tests/test_shorts.py` | 17 | Миграции и ограничения `Shorts`, детерминизм ленты, реакции и клампинг баллов `[-2, 2]`, транзакции, лимит 500, симлинки, история шортсов |
| `tests/test_search.py` | 11 | Нормализация текста (`ё→е`), раскладка, транслитерация, нечёткий поиск, каскадный поиск, покрывающие индексы SQLite, граничные запросы |
| `tests/test_security_resilience.py` | 9 | Границы схем, лимит длины пароля до Argon2, лимит конкурентности Argon2 (`503`), `MaxBodySizeMiddleware` (`413`), brute-force, `SQLite locked -> 503`, Nginx hardening, JS retry/logout |
| `tests/test_rating_sync.py` | 8 | Извлечение `imdb_id`, парсинг года, санитизация ответов OMDb API (с моками сети), идемпотентность фонового обновления |
| `tests/test_admin_api.py` | 7 | Права доступа `/admin/api/*`, смена пароля с отзывом сессий, чанковая загрузка и блокировка небезопасного SVG, CRUD контента/шортов, диагностика, OMDb |
| `tests/test_android_instrument.py` | 6 | Аутентификация Android-маршрутов, мобильный профиль, защищённый видеостриминг `/movie/video/*`, асинхронная конкурентность |

---

## 2. Инструкция по запуску всех видов тестов

### 2.1. Запуск unit-тестов (одной командой, без развернутого приложения)

```bash
# Полный прогон всех 169 unit- и компонентных тестов
.venv/bin/pytest -v

# Проверка качества кода линтером Ruff
.venv/bin/ruff check .
```

### 2.2. Запуск end-to-end тестов (против уже поднятого окружения)

Адрес системы передаётся снаружи через переменную `BOCHFLIX_BASE_URL` (или `BASE_URL`) либо флаг `--base-url`. Тот же набор используется локально и на контуре Staging.

```bash
# 1. Предварительно поднять локальный стенд (Nginx :8080 + FastAPI :8000)
./server.sh start -d && ./server.sh status

# 2. Запустить E2E-набор против локального стенда (через переменную окружения)
BOCHFLIX_BASE_URL=http://127.0.0.1:8080 .venv/bin/pytest e2e/ -v

# Аналогичный запуск против Staging (этап внедрения) через CLI-флаг
.venv/bin/pytest e2e/ -v --base-url=https://staging.bochflix.example.com
```

### 2.3. Запуск нагрузочного тестирования и остановка стенда

```bash
# Базовое нагрузочное и resilience-тестирование (4 сценария L1-L4)
BOCHFLIX_BASE_URL=http://127.0.0.1:8080 .venv/bin/python e2e/load_test.py

# Остановка локального стенда после проверки
./server.sh stop
```

---

## 3. Описание тестовых сценариев (согласовано с `С-01 … С-13` этапов 2–3 и `С-14` ADR-03)

Сценарии напрямую опираются на 13 сквозных сценариев аналитики и архитектуры (`С-01 … С-13`, разд. 7.3 этапа 3) плюс сценарий веб-администрирования (`С-14`, UC-20 / ADR-03):

### С-01 / С-02. Регистрация, вход, ротация JWT и выход (`Ф-01, Ф-02 / UC-01, UC-02`, обязательная)
- **Предусловия:** Уникальный логин (3–32 симв.) и пароль (8–128 симв.) отсутствуют в `data/users.db`.
- **Основной поток:** (1) `POST /auth/registration` → `200/201` (`server_answer: true`, хеш Argon2id). (2) `POST /auth/login` → `200`, установка HttpOnly cookie `access_token` и `refresh_token`. (3) `GET /auth/me` → `200` без раскрытия `UID`. (4) `POST /auth/refresh` → ротация пары токенов (`О-13`). (5) `POST /auth/logout-all` → инкремент `User_Session_Version`. **Ожидаемый результат:** После `logout-all` запрос `GET /auth/me` немедленно возвращает `401`.
- **Альтернативные потоки:** Кириллический логин с NFKC-нормализацией; обновление токена в grace-периоде; смена пароля (`POST /auth/change-password`) с отзывом прочих сессий.
- **Исключительные ситуации:** (а) Дубликат логина без учёта регистра → `409 Conflict`. (б) Неверный пароль → `401` (единое сообщение `ФТ-04`). (в) Reuse-атака старым `refresh_token` → отзыв всего семейства (`401`). (г) Перебор `/auth/login` → `429 Too Many Requests` (`О-12`).

### С-03 / С-05. Главная страница (гость), каталог, категории и пагинация (`Ф-03..Ф-05 / UC-03..UC-06`, обязательная)
- **Предусловия:** Стенд запущен, в `data/cinema.db` есть категории и фильмы с 6-символьным `pnr`.
- **Основной поток:** (1) Гость открывает `/` → редирект `302` на `/HTML/index.html`. (2) `GET /api/banners`, `GET /api/catalog/categories`, `GET /api/categories?limit=5`, `GET /api/movies?limit=20&offset=0`. **Ожидаемый результат:** `200 OK`, отображаются промо-баннеры, непустые категории, сетка карточек и динамическая порционная подгрузка (`ФТ-06`, `ФТ-09`, `ФТ-36`).
- **Альтернативные потоки:** Обращение по алиасу совместимости `/api/v1/movies` и `/api/v1/banners`; фильтрация по `category_id`, `category_slug`, `category_tag`, `is_popular`.
- **Исключительные ситуации:** (а) Повреждённый `category_ids` (`"1,bad,,999"`) в БД → отказоустойчивый парсер `category_parser.py` отбрасывает некорректные токены без `500`. (б) Запрос за границами пагинации → корректный пустой список или `422`.

### С-04. Каскадный поиск по каталогу (`Ф-06 / UC-07`, обязательная)
- **Предусловия:** В `data/cinema.db` заполнены нормализованные колонки `title_search` и `original_title_search` с покрывающим индексом `ix_movies_search_cover`.
- **Основной поток:** Клиент отправляет `GET /api/movies/search?q=<префикс>` (debounce на фронтенде, `О-8`). **Ожидаемый результат:** `200 OK`, релевантные карточки за `< 2 с` (`НФТ-7.1`, факт `p95 = 24.19 мс`).
- **Альтернативные потоки:** Поиск по оригинальному названию, с `ё`/`е`, ошибочной раскладкой клавиатуры, латинской транслитерацией или опечаткой.
- **Исключительные ситуации:** (а) Несуществующая фраза → `200 OK`, `items: []`, уведомление «Ничего не найдено» (`ФТ-11`). (б) SQLi-строка (`' OR '1'='1' --`) → безопасный параметризованный поиск, `items: []`, без `500`.

### С-06 / С-07. Карточка фильма/сериала, видеоплеер, Range-стриминг и прогресс (`Ф-07..Ф-11 / UC-08..UC-10, UC-17`, обязательная + Ж)
- **Предусловия:** Пользователь авторизован, в каталоге есть фильм (с известной `duration_sec`) и сериал с эпизодами (`episodes`).
- **Основной поток:** (1) `GET /api/movies/{pnr}` возвращает карточку, сезоны и серии (`ФТ-12`, `ФТ-13`). (2) Запрос `/movie/video/<file>.mp4` с `Range: bytes=0-65535` проходит `auth_request /_auth_check` и отдаёт `206 Partial Content` (`О-1`, `ФТ-15`, `ФТ-16`). (3) Плеер сохраняет позицию `POST /api/user/progress` (`О-7`, `ФТ-19/ФТ-25`) и при `>= 90%` выставляет `finished = true` (`О-9`), а `GET /api/recommendations/next` (в сервисе `svc.next_content`) предлагает следующий контент без автозапуска (`О-10`, `ФТ-21/ФТ-33`).
- **Альтернативные потоки:** Полноэкранный режим (`ФТ-18`), PiP, Ambient Mode, 2x ускорение; сохранение прогресса конкретной серии `(season, episode)` в `Episode_History`; повторная отправка той же позиции не вызывает лишнюю запись в SQLite.
- **Исключительные ситуации:** (а) Гость на `/movie/video/*` → `401` (`О-1`). (б) Обход через `/media/video/*` → `404`. (в) `position > duration_sec` → `400 Bad Request`. (г) Path traversal (`..%2F..%2F.env`) → `400`/`403`/`404` без утечки.

### С-08 / С-09 / С-10. Избранное, история, «Продолжить просмотр», публикация и импорт (`Ф-12..Ф-14 / UC-11..UC-14`, обязательная + Ж)
- **Предусловия:** Авторизованный пользователь и минимум 1 фильм в каталоге.
- **Основной поток:** (1) `PUT/DELETE /api/user/favorites/{id}` и `/watch-later/{id}` (`ФТ-22`). (2) `GET /api/user/history` и `GET /api/user/progress/{id}` обеспечивают «Историю» и «Продолжить просмотр» (`ФТ-20`, `ФТ-23`, `ФТ-24`). (3) `POST /api/user/share/enable` создаёт публичную ссылку (`О-4`, `ФТ-26`); гость читает `GET /api/public/favorites/{token}` без раскрытия `UID`/логина; `POST /api/user/import` переносит списки без дубликатов (`ФТ-27`). (4) `POST /api/user/share/disable` отзывает ссылку (`404`).
- **Альтернативные потоки:** `POST /api/user/share/regenerate` аннулирует прежний токен; удаление одной записи истории или полная очистка `DELETE /api/user/history`.
- **Исключительные ситуации:** (а) Превышение лимитов 500/1000 → контролируемый отказ. (б) Попытка другого пользователя прочитать чужие списки → полная изоляция (IDOR невозможен). (в) Мутация с чужим `Origin` → `403` CSRF.

### С-11. Персональные и гостевые рекомендации (`Ф-15, Ф-16 / UC-15, UC-18`, желательная)
- **Предусловия:** Инициализирована `data/recommendations.db`, каталог содержит фильмы и категории.
- **Основной поток:** (1) Гость отправляет `POST /api/recommendations/guest-hits` (`item_id`, `event="DETAIL_VIEW"`) → `202 Accepted`. (2) Авторизованный пользователь вызывает `POST /api/recommendations/hero-banners` и `POST /api/recommendations/for-you` (а также алиас `/api/v1/recommendations/for-you`). **Ожидаемый результат:** `200 OK`, упорядоченные `ids` и `pnrs` без раскрытия `UID`, кэширование `personal_ttl=600 с` (10 мин) и `global_ttl=3600 с` (1 ч) по `НФТ-7.1`.
- **Альтернативные потоки:** Переключение `cold_start -> hybrid -> personalized`; сервисные методы `personal`, `trending`, `similar`, `next_content` (`ФТ-14/31`, `ФТ-28..30`, `ФТ-33`) и инкрементальная передача событий `POST /api/recommendations/events` (`ФТ-34`).
- **Исключительные ситуации:** Недопустимый `event` или отсутствие `item_id`/`pnr` → `422`; попытка подмены `X-User-Id` игнорируется (идентификация только по JWT); при сбое ранжирования срабатывает graceful degradation (`_fallback_trending`).

### С-12. Короткие вертикальные видео Кино-shorts (`Ф-17 / UC-16`, желательная)
- **Предусловия:** В `data/cinema.db` есть записи `Shorts`, пользователь авторизован.
- **Основной поток:** (1) `GET /api/shorts/feed` выдаёт детерминированную ленту с привязкой к фильму (`movie_id`). (2) `PUT /api/user/shorts/{id}/reaction` (`reaction=1`) и `PUT /api/user/shorts/{id}/save` обновляют баллы фильма (`Movie_Points`, клампинг `[-2, 2]`) и влияют на рекомендации (`ФТ-32`, `ФТ-35`).
- **Альтернативные потоки:** Гостевой просмотр ленты; независимая очистка `DELETE /api/user/shorts/history`.
- **Исключительные ситуации:** Гость на reaction/save → `401`; путь с симлинком за пределы `media/shorts/` отклоняется. *(Примечание по `О-11`: комментарии к шортам в v1 не реализованы согласно разд. 8 дизайн-документа.)*

### С-13. Потеря соединения, 401/503 и устойчивость (`Ф-18 / UC-19`, `НФТ-7.3`, `НФТ-7.6`, обязательная)
- **Предусловия:** Клиент выполняет запросы к API; моделируются сетевой сбой, истечение `access_token` (`401`), блокировка SQLite (`locked`) или перегрузка Argon2.
- **Основной поток:** (1) При `401` клиентский `auth-client.js` выполняет тихое обновление через `POST /auth/refresh` без потери позиции плеера (`О-13`, `НФТ-7.6`) и ограничивает число повторов. (2) При сбое соединения отображается `error.html` / UI-баннер, сбой отдельных полок (рекомендаций) не ломает страницу (`НФТ-7.3`). (3) При блокировке SQLite FastAPI возвращает `503 Service Unavailable` с `Retry-After: 1` вместо `500`.
- **Исключительные ситуации:** Межвкладочный `logout-all` синхронно сбрасывает состояние клиента; перегрузка пула Argon2 возвращает `503` без блокировки `/auth/me`.

### С-14. Веб-админ-панель Admin Studio, 2FA и чанковая загрузка (`UC-20`, ADR-03, доп. + безопасность)
- **Предусловия:** Пользователь с `Role='Admin'` в `users.db` и настроенной записью в `data/admin.db`.
- **Основной поток:** (1) `POST /admin/auth/elevate` по админ-паролю → 1-часовой `admin_access_token`. (2) Чанковая загрузка медиа (`/admin/api/uploads/{init,chunk,complete}`). (3) CRUD фильмов/сериалов/эпизодов/категорий/шортов, OMDb-синхронизация и диагностика (`/admin/api/system/{overview,fix-icons,scan-mp4,check-db}`).
- **Альтернативные потоки:** `POST /admin/auth/logout` завершает только админ-сессию, оставляя обычную сессию активной.
- **Исключительные ситуации:** (а) `Role='User'` на `/admin/*` и мутациях `/api/*` → `403`. (б) `Role='Admin'` без elevated-токена или подмена чужого токена → `403`. (в) 3 неверных админ-пароля → `is_active='deactivated'` до CLI-сброса. (г) SVG со `<script>` → отклонён.

---

## 4. Структурированный реестр тест-кейсов (ручная и регрессионная проверка)

| ID | Функция / сценарий | Поток | Предусловия и шаги | Ожидаемый результат | Автотест и статус |
| :-: | :--- | :---: | :--- | :--- | :--- |
| **TC-01** | Витрина и HTML-страницы (`С-03`) | Осн. | Открыть `/` и 7 страниц `/HTML/{index,catalog,information,movie,library,shorts,profile}.html` | Редирект `/` → `/HTML/index.html`, все 7 страниц возвращают `200` и HTML | `e2e::test_e2e_availability_and_frontend_pages` — **PASSED** |
| **TC-02** | Каталог, PNR и `/api/v1` (`С-03`, `С-05`) | Осн./Альт. | `GET /api/banners`, `/api/catalog/categories`, `/api/movies/{pnr}` и `/api/v1/movies/{pnr}` | `200 OK`, 6-символьный PNR, список `category_ids`, паритет `/api/v1` | `e2e::test_e2e_catalog_browsing_banners_and_movie_detail` — **PASSED** |
| **TC-03** | Битый `category_ids` (`С-05`, ADR-02) | Искл. | Записать в БД строку `"1,bad,,999"` и запросить каталог | Нет `500`; `category_parser.py` возвращает только валидные ID | `tests/test_backend.py::test_fault_tolerance_corrupted_category_ids` — **PASSED** |
| **TC-04** | Сериалы и эпизоды (`С-07`) | Осн. | Запросить карточку сериала с эпизодами и структурой сезонов | Эпизоды отсортированы по `(season, episode)`, уникальность соблюдена | `tests/test_backend.py::test_series_episodes_api_and_frontend` — **PASSED** |
| **TC-05** | Прогресс и порог `>= 90%` (`С-06`, `С-09`) | Осн. | `POST /api/user/progress` на 20 с, затем `>= 90%` длительности фильма | Позиция в `History`; при `>= 90%` выставлено `finished=true` | `tests/test_user_data.py::test_progress_upsert_*` + `e2e` — **PASSED** |
| **TC-06** | Переполнение позиции (`С-06`) | Искл. | `POST /api/user/progress` с `position = 10_000_000` (`> duration_sec`) | `400 Bad Request`, запись в БД не повреждена | `e2e::test_e2e_user_library_favorites_watch_later_and_progress` — **PASSED** |
| **TC-07** | Защита видео и Traversal (`С-06`, `О-1`) | Искл. | Гость → `/movie/video/*` и `/media/video/*`; юзер → `/movie/video/..%2F..%2F.env` | Гость: `401` и `404`; traversal: `400/403/404`, `.env` не раскрыт | `e2e::test_e2e_security_guest_blocked...`, `...path_traversal` — **PASSED** |
| **TC-08** | Цикл JWT и `logout-all` (`С-01`, `С-02`) | Осн. | `registration` → `login` → `/auth/me` → `/auth/refresh` → `/auth/logout-all` → `/auth/me` | HttpOnly cookies, нет `UID`; после `logout-all` → `401` | `e2e::test_e2e_auth_registration_login_refresh_and_logout_all` — **PASSED** |
| **TC-09** | Дубликат и неверный пароль (`С-01`, `С-02`) | Искл. | Повторная регистрация тем же логином; вход с неверным паролем | Дубликат → `409 Conflict`; неверный пароль → `401` | `auth/tests/test_auth.py::test_registration_and_duplicate_conflict` + `e2e` — **PASSED** |
| **TC-10** | Reuse-атака refresh (`С-02`, `С-13`) | Искл. | Повторно отправить уже ротированный `refresh_token` | Отзыв всего семейства токенов, возврат `401` | `auth/tests/test_auth.py::test_refresh_rotation_grace_and_reuse_detection` — **PASSED** |
| **TC-11** | Библиотека, лимиты 500/1000, импорт (`С-08`, `С-09`) | Осн./Альт. | `PUT/DELETE` favorites и watch-later, `POST /api/user/import`, проверка лимита 500 | Идемпотентность, пагинация, контроль лимитов 500/1000 | `tests/test_user_data.py::test_limits_500_and_1000` + `e2e` — **PASSED** |
| **TC-12** | Публичный шеринг и PII (`С-10`, `О-4`) | Осн./Искл. | `share/enable` → гость читает `/api/public/favorites/{token}` → `share/disable` → повтор | Гость видит карточки без `UID`/логина; после `disable` → `404` | `e2e::test_e2e_public_favorites_sharing_and_privacy` — **PASSED** |
| **TC-13** | Изоляция IDOR и CSRF (`С-08`, `НФТ-7.4`) | Искл. | User 2 читает списки после добавления User 1; мутация с чужим `Origin` | User 2 не видит данных User 1; чужой `Origin` → `403` CSRF | `e2e::test_e2e_security_user_isolation_and_csrf_origin_rejection` — **PASSED** |
| **TC-14** | Каскадный поиск и SQLi (`С-04`) | Осн./Искл. | `GET /api/movies/search` по префиксу, пустой фразе и `' OR '1'='1' --` | Префикс находит фильм; пустой и SQLi → `200` и `items: []` | `e2e::test_e2e_cascade_search_and_sqli_safety` + `test_search.py` — **PASSED** |
| **TC-15** | Рекомендации и `/api/v1` (`С-11`) | Осн./Альт. | `POST /guest-hits` (`DETAIL_VIEW`), `/hero-banners`, `/for-you` и `/api/v1/recommendations/for-you` | `202` на хит; `200` с `ids`/`pnrs` без `UID` на обеих версиях | `e2e::test_e2e_recommendations_guest_and_authenticated` + `test_recommendations.py` — **PASSED** |
| **TC-16** | Кино-shorts и баллы (`С-12`) | Осн./Альт. | `GET /api/shorts/feed`, `PUT/DELETE` reaction и save, `GET /api/movies/{id}/points` | Детерминированная лента, корректный расчёт `Movie_Points` | `e2e::test_e2e_shorts_feed_reactions_and_save` + `test_shorts.py` — **PASSED** |
| **TC-17** | 2FA-блокировка админа (`С-14`, ADR-03) | Искл. | `Role='Admin'` 3 раза вводит неверный админ-пароль на `/admin/auth/elevate` | Статус `is_active='deactivated'`, вход закрыт до CLI-реактивации | `auth/tests/test_admin_auth.py::test_three_failed_attempts_deactivate...` — **PASSED** |
| **TC-18** | Эскалация прав и `/api/*` (`С-14`, `НФТ-7.4`) | Искл. | `Role='User'` → `/admin/*`, `POST /api/categories`, `DELETE /api/movies/{pnr}` | Все попытки отклонены с `403 Forbidden` | `e2e::test_e2e_security_regular_user_blocked...` + `test_backend.py` — **PASSED** |
| **TC-19** | Чанки и вредный SVG (`С-14`, ADR-03) | Осн./Искл. | Загрузка чанками через `/admin/api/uploads/*`; загрузка SVG со `<script>` | Валидный файл собран атомарно; SVG со скриптом отклонён | `tests/test_admin_api.py::test_chunked_upload_unsafe_svg...` — **PASSED** |
| **TC-20** | Лимит тела 413, WAL 503 и ретраи (`С-13`) | Искл. | JSON 70 КБ на `/auth/login`; имитация `SQLite locked`; тест `auth-client.js` | `413` до парсинга; `503 Retry-After: 1`; конечные ретраи JS | `e2e::test_e2e_security_payload_limit_413...` + `test_security_resilience.py` — **PASSED** |

---

## 5. Результаты проверки производительности (`НФТ-7.1`) и безопасности (`НФТ-7.4`)

### 5.1. Нагрузочное тестирование и сверка с порогами `НФТ-7.1` (`e2e/load_test.py`)

Замеры выполнены против запущенной связки **Nginx (`:8080`) + FastAPI/Uvicorn (`:8000`) + 4 SQLite БД (WAL)** по адресу `BOCHFLIX_BASE_URL=http://127.0.0.1:8080` с пулом HTTP/1.1 keep-alive соединений.

| Сценарий нагрузки | Потоки / req | RPS | Успех `2xx` / `5xx` | Коды ответа | `p50` / `p95` / `max` (мс) | Порог `НФТ-7.1` из дизайн-документа |
| :--- | :---: | :---: | :---: | :--- | :---: | :--- |
| **L1:** Каталог, баннеры и карточки (`GET /api/banners`, `/catalog/categories`, `/movies*`) | 10 / 40 | **614.1** | 40 / **0** | `200: 40` | **8.65 / 49.94 / 52.44** | Главная `<= 3000 мс`, каталог `<= 2000 мс` — **выполнено (запас > 40x)** |
| **L2:** Каскадный поиск (`GET /api/movies/search`) | 10 / 40 | **1039.1** | 40 / **0** | `200: 40` | **4.75 / 24.19 / 26.99** | Поиск `<= 2000 мс` — **выполнено (запас > 80x)** |
| **L3:** Авторизованный поток (`/auth/me`, `/favorites/ids`, `POST /for-you`, запись `/progress` WAL) | 8 / 28 | **54.5** | 28 / **0** | `200: 28` | **4.03 / 332.28 / 505.07** | Без блокировок SQLite WAL и `5xx` — **выполнено (`0` ошибок)** |
| **L4:** Стресс-проверка защит (`/auth/login` burst + тело 70 КБ) | 6 / 15 | **105.4** | 0 / **0** | `401: 8`, `429: 7`; 70 КБ → **`413`** | **66.61 / 134.34 / 134.70** | `О-12` / `НФТ-7.4`: отсечка флуда (`429`) и больших тел (`413`) — **подтверждено** |

Дополнительно подтверждены требования `НФТ-7.1` по кэшированию (`personal_ttl = 600 с` = 10 мин, `global_ttl = 3600 с` = 1 ч в `recommendations/config.py`) и порционной подгрузке каталога (`limit`/`offset`).

### 5.2. Проверка контроля доступа и типовых векторов атак (`НФТ-7.4`)

| № | Вектор проверки безопасности | Моделируемое действие | Фактический результат | Подтверждающие тесты |
| :-: | :--- | :--- | :--- | :--- |
| 1 | Доступ гостя к приватным API и медиа (`О-1`) | `GET /auth/me`, `/api/user/*`, `/admin/*`, `/movie/video/*` без cookie | **`401 Unauthorized`** (fail-closed `auth_request /_auth_check`) | `e2e::test_e2e_security_guest_blocked...`, `test_user_data.py` |
| 2 | Обход защиты видео через статику | `GET /media/video/test.mp4` | **`404 Not Found`** и в Nginx, и в FastAPI | `e2e::test_e2e_security_guest_blocked...`, `test_android_instrument.py` |
| 3 | Вертикальная эскалация (`User -> Admin`) | `Role='User'` на `/admin/*`, `POST /api/categories`, `DELETE /api/movies/{pnr}` | **`403 Forbidden`** (проверка роли по БД + `require_admin_elevated`) | `e2e::test_e2e_security_regular_user_blocked...`, `test_backend.py` |
| 4 | Обход 2FA админа / подмена токена | `Role='Admin'` без `admin_access_token` или с чужим токеном | **`403 Forbidden`**, привязка `sub` к текущему UID | `auth/tests/test_admin_auth.py` |
| 5 | Горизонтальная изоляция (IDOR) и PII | User 2 читает списки после User 1; гость открывает публичный share | Полная изоляция по `UID`; в публичном ответе нет `UID`/`Login`/`Password` | `e2e::test_e2e_security_user_isolation...`, `test_e2e_public_favorites...` |
| 6 | CSRF с внешнего домена | `PUT /api/user/favorites/{id}` с `Origin: https://evil-attacker.example.com` | **`403 Forbidden`** (`verify_csrf_origin`) | `e2e::test_e2e_security_user_isolation...`, `test_auth.py` |
| 7 | Brute Force (`О-12`) | 3 неверных админ-пароля; 15 параллельных `/auth/login` | Админ → `is_active='deactivated'`; burst → **`429 Too Many Requests`** | `test_admin_auth.py`, `test_security_resilience.py`, `load_test.py` (L4) |
| 8 | DoS на RAM и CPU (Argon2id) | Тело 70 КБ на `/auth/login`; перегрузка пула Argon2 | **`413 Payload Too Large`** до парсинга; пул Argon2 → `503` без зависания `/auth/me` | `e2e::test_e2e_security_payload_limit_413...`, `test_security_resilience.py` |
| 9 | SQLi, Path Traversal, Symlink, SVG XSS | `' OR '1'='1' --` в поиске; `..%2F..%2F.env`; симлинки; SVG со `<script>` | SQLi → `200 []`; traversal/симлинки/SVG отклонены (`400`/`403`/`404`) | `e2e::test_e2e_cascade_search...`, `test_shorts.py`, `test_admin_api.py` |

### 5.3. Выявленные дефекты, наблюдения и принятые меры

1. **Закрытие мутирующих маршрутов каталога (риск №1 этапа 3 — исправлено и закреплено тестами):** открытые `POST /api/categories`, `POST/DELETE /api/movies*`, `/episodes*` закрыты через `require_admin_elevated` + `verify_csrf_origin`, добавлены регрессионные тесты `test_catalog_mutating_routes_require_elevated_admin` и `test_e2e_security_regular_user_blocked_from_admin_and_catalog_mutations`.
2. **Окно 15-секундного кэширования `public_fav_cache` в Nginx:** живой E2E-прогон подтвердил, что после `POST /api/user/share/disable` прежний URL может до 15 с обслуживаться из кэша (`proxy_cache_valid 200 15s`); зафиксировано как осознанный компромисс, а в E2E добавлена проверка немедленной инвалидации на бэкенде по новому cache-key (`?limit=5` → `404`).
3. **Строгая валидация позиции прогресса (`position <= duration_sec`):** E2E-прогон на 60-секундном клипе подтвердил отказ `400 Bad Request` при переполнении позиции — добавлен граничный тест `TC-06` (`10_000_000` → `400`).
4. **Подтверждение боевых лимитов Nginx (`api_limit = 30r/s`, `burst=40`):** первый E2E-шторм (>80 req/s) подтвердил работу защиты `429`. Боевые лимиты сохранены, а в функциональный транспорт E2E добавлен `_PacedTransport`.

---

## 6. Сводка покрытия тестами и обоснование непокрытых участков

### 6.1. Фактическое многопоточное покрытие кода бэкенда (169 unit-тестов)

| Пакет бэкенда | Покрыто строк | Всего строк | Покрытие | Ключевые показатели по файлам |
| :--- | :---: | :---: | :---: | :--- |
| **`user_data/`** | 1 962 | 2 222 | **88.3%** | `models.py` 100%, `shorts_models.py` 100%, `android_instrument.py` 93.2%, `db.py` 89.0%, `router.py` 88.7% |
| **`auth/`** | 1 433 | 1 667 | **86.0%** | `cookies.py` 100%, `models.py` 92.5%, `admin_router.py` 91.2%, `dependencies.py` 88.6%, `security.py` 87.8% |
| **`recommendations/`** | 2 199 | 2 560 | **85.9%** | `strategy.py` 100%, `profile.py` 98.2%, `scheduler.py` 97.0%, `pipeline.py` 96.5%, `vectors.py` 96.4% |
| **`backend/`** | 2 870 | 3 716 | **77.2%** | `config.py` 96.2%, `pnr.py` 92.3%, `schemas.py` 89.5%, `category_parser.py` 87.8%, `search_engine.py` 84.3% |
| **ИТОГО бэкенд** | **8 464** | **10 165** | **83.3%** | **169/169 unit PASSED (8.68 с)** + **12/12 E2E PASSED (2.00 с)** + **4/4 нагрузочных сценария (`0` × `5xx`)** |

### 6.2. Непокрытые или частично покрытые участки и причины

| Непокрытый / частично покрытый участок | Статус | Обоснование причины |
| :--- | :--- | :--- |
| `recommendations/cli.py`, `__main__.py` (0%) и интерактивное меню `manage_db.py` | Не покрыто автотестами | Интерактивные CLI-циклы `input()`/`print()` имеют низкую критичность и не входят в HTTP-контур; вся их бизнес-логика (MP4, WebP, remux, рекомендации) покрыта unit-тестами. |
| Fallback-ветки `video_meta.py` (63.1%) и редкие миграции `database.py` (65.7%) | Частично покрыто | Резервные платформенные декодеры (при отсутствии `ffprobe`) и одноразовые миграции устаревших версий схем проверяются вручную на целевых файлах. |
| Визуальный DOM/CSS-рендеринг `front-end/` (без Playwright/Selenium) | Частично покрыто | Тяжёлый headless-браузер избыточен для учебного Vanilla JS проекта; JS-контракты проверены в `tests/test_user_data.py` и `tests/test_backend.py`, а все 7 HTML-страниц проверены E2E (`TC-01`). |
| Email/SMTP (`О-2`), комментарии к шортам (`О-11`), комбинированные фильтры/сортировки (`ФТ-07`, `ФТ-08`), активный TLS (`НФТ-7.4`) | Не применимо / частично | Зафиксированы в отчёте этапа 4 как осознанные ограничения учебного локального стенда (нет домена/SSL/SMTP) или отложенные желательные функции (комбинированные фильтры и комментарии v1). |

---

## 7. Обновлённая таблица трассируемости требований (все 42 строки `ФТ-01 … ФТ-36`, `НФТ-7.1 … НФТ-7.6`)

Таблица сохраняет все 42 требования, приоритеты (`М` / `Ж`), функции/UC и сценарии из раздела 12 отчёта этапа 3 и дополнена столбцом **«Тест / тест-кейс»** без единой необъяснённой пустой ячейки.

| Требование (Этапы 2–3) | Пр. | Функция / UC | Сценарии | Фактический статус | Тест / тест-кейс |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **ФТ-01** Вход по e-mail/логину и паролю | М | Ф-02 / UC-02 | С-02 | Реал. (по `Login`, без SMTP) | `auth/tests/test_auth.py::test_login_cookie_attributes_and_response_body`, `test_wrong_password_and_unknown_user_dummy_check`; `e2e::test_e2e_auth_registration_login_refresh_and_logout_all`; **TC-08, TC-09** *(email/SMTP не применим — см. разд. 6.2)* |
| **ФТ-02** Регистрация с проверкой данных | М | Ф-01 / UC-01 | С-01 | Реал. (по `Login`, без SMTP) | `auth/tests/test_auth.py::test_registration_and_duplicate_conflict`, `test_registration_validation_errors`, `test_cyrillic_login_and_nfkc`; `e2e::test_e2e_auth_...`; **TC-08, TC-09** |
| **ФТ-03** Гостевой режим | М | Ф-03 / UC-03 | С-03 | Реал. | `e2e::test_e2e_catalog_browsing_banners_and_movie_detail`, `e2e::test_e2e_security_guest_blocked_from_protected_resources`; `tests/test_recommendations.py::test_unified_guest_profile_and_no_uid_leak`; **TC-01, TC-02, TC-07** |
| **ФТ-04** Отображение ошибок авторизации | М | Ф-02 / UC-02 | С-01, С-02 | Реал. | `auth/tests/test_auth.py::test_registration_validation_errors`, `test_wrong_password_and_unknown_user_dummy_check`; `tests/test_backend.py::test_auth_stub_endpoints_disabled_and_frontend_integration`; **TC-09** |
| **ФТ-05** Хранение пароля в виде хэша | М | Ф-01, Ф-02 | С-01 | Реал. (Argon2id) | `auth/tests/test_auth.py::test_registration_and_duplicate_conflict`; `tests/test_security_resilience.py::test_password_length_checked_before_argon2`; **TC-08** |
| **ФТ-06** Сетка карточек | М | Ф-05 / UC-05 | С-05 | Реал. | `tests/test_backend.py::test_catalog_categories_endpoint_and_empty_filtering`, `test_multiple_categories_filtering`; `e2e::test_e2e_catalog_browsing...`; **TC-02** |
| **ФТ-07** Фильтрация | Ж | Ф-05 / UC-06 | С-05 | Частично | Базовая фильтрация по категориям/тегам: `tests/test_backend.py::test_multiple_categories_filtering`, `test_popular_and_new_movies`, `test_popular_genre_catalog_query`; комбинированные фильтры (год/рейтинг) отложены (см. разд. 6.2) |
| **ФТ-08** Сортировка | Ж | Ф-05 / UC-06 | С-05 | Частично | Сортировка по популярности/новизне и релевантности поиска: `tests/test_backend.py::test_popular_and_new_movies`, `tests/test_recommendations.py::test_linear_ranker_formula_and_vector_helpers`; произвольная пользовательская сортировка в каталоге отложена |
| **ФТ-09** Динамическая загрузка частями | М | Ф-05 / UC-05 | С-05 | Реал. | `tests/test_backend.py::test_paginated_categories_filters_empty_categories`, `test_catalog_genre_pagination_within_backend_limit`; `tests/test_user_data.py::test_js_favorites_pagination_stopper`; **TC-02** |
| **ФТ-10** Поиск с задержкой | М | Ф-06 / UC-07 | С-04 | Реал. | `tests/test_search.py` (все 11 тестов, вкл. `test_frontend_header_search_wired_to_api`, `test_covering_index_used_by_sqlite_planner`); `e2e::test_e2e_cascade_search_and_sqli_safety`; `e2e/load_test.py` (L2); **TC-14** |
| **ФТ-11** Уведомление об отсутствии результатов | М | Ф-05, Ф-06 | С-04, С-05 | Реал. | `e2e::test_e2e_cascade_search_and_sqli_safety` (пустой ответ `items: []`); `tests/test_search.py::test_frontend_header_search_wired_to_api`; **TC-14** |
| **ФТ-12** Карточка фильма | М | Ф-07 / UC-08 | С-06 | Реал. | `tests/test_backend.py::test_information_page_navigation_and_details`, `test_movie_creation_with_target_columns`; `e2e::test_e2e_catalog_browsing...`; **TC-02, TC-03** |
| **ФТ-13** Карточка сериала | М | Ф-08 / UC-08 | С-07 | Реал. | `tests/test_backend.py::test_series_episodes_api_and_frontend`; `tests/test_user_data.py::test_series_episode_progress_and_resume_summary`; **TC-04** |
| **ФТ-14** Блок похожего контента | Ж | Ф-07, Ф-15 | С-11 | Реал. (RecSys API/legacy) | `tests/test_recommendations.py::test_http_legacy_routes_when_explicitly_enabled` (`/similar/{id}`), `test_linear_ranker_formula_and_vector_helpers` *(вывод отдельного блока на UI отложен в пользу витрин `hero-banners` и `for-you`)* |
| **ФТ-15** Запуск и остановка воспроизведения | М | Ф-09 / UC-09 | С-06 | Реал. | `tests/test_backend.py::test_video_streaming_and_trailer_display`; `tests/test_android_instrument.py::test_android_protected_video_streaming_and_logout_all`; `e2e::test_e2e_availability_and_frontend_pages` (`movie.html`); **TC-01, TC-07** |
| **ФТ-16** Перемотка | Ж | Ф-09 / UC-09 | С-06 (альт.) | Реал. | `tests/test_backend.py::test_manage_db_video_remux_integration`, `test_video_streaming_and_trailer_display` (faststart MP4 + Nginx `ngx_http_mp4_module` Range 206) |
| **ФТ-17** Текущая позиция и длительность | М | Ф-09 / UC-09 | С-06 | Реал. | `tests/test_backend.py::test_format_duration`, `test_video_metadata_mp4_parser_and_fallback`; `tests/test_user_data.py::test_js_progress_tracker_behavior`; **TC-05** |
| **ФТ-18** Полноэкранный режим | Ж | Ф-09 / UC-09 | С-06 (альт.) | Реал. (UI `movie.js`) | Реализован через Fullscreen API в `front-end/JS/movie.js` (`btnFullscreen`, `requestFullscreen`); автотест браузерного Fullscreen API не применим без headless-браузера, проверяется вручную по сценарию **С-06** |
| **ФТ-19** Автосохранение позиции | Ж | Ф-10 / UC-10 | С-06 | Реал. | `tests/test_user_data.py::test_progress_upsert_validation_finished_and_no_equal_write`, `test_js_progress_tracker_behavior`, `test_js_progress_tracker_episode_support`; `e2e::test_e2e_user_library...`; **TC-05, TC-06** |
| **ФТ-20** Восстановление позиции | Ж | Ф-10 / UC-10 | С-06, С-09 | Реал. | `tests/test_user_data.py::test_progress_upsert_validation_finished_and_no_equal_write`, `test_series_episode_progress_and_resume_summary`; `e2e::test_e2e_user_library...` (`GET /api/user/progress/{id}`); **TC-05** |
| **ФТ-21** Предложение следующей серии | Ж | Ф-11 / UC-17 | С-07 | Реал. (RecSys API/legacy) | `tests/test_recommendations.py::test_http_legacy_routes_when_explicitly_enabled` (`GET /next` без автозапуска, `О-10`), `test_stage_a_users_db_sync_idempotent_and_series_aware` |
| **ФТ-22** Избранное | М | Ф-12 / UC-11 | С-08 | Реал. | `tests/test_user_data.py::test_favorites_watch_later_idempotent_and_pagination_limit`, `test_limits_500_and_1000`, `test_js_user_data_import_and_toggles`; `e2e::test_e2e_user_library...`; **TC-11** |
| **ФТ-23** История просмотров | Ж | Ф-13 / UC-12 | С-09 | Реал. | `tests/test_user_data.py::test_history_delete_single_and_clear`, `test_progress_upsert_validation_finished_and_no_equal_write`; `e2e::test_e2e_user_library...`; **TC-05, TC-11** |
| **ФТ-24** Раздел «Продолжить просмотр» | Ж | Ф-13 / UC-12 | С-09 | Реал. | `tests/test_user_data.py::test_series_episode_progress_and_resume_summary`, `test_js_library_hides_empty_sections_on_all_tab`; `e2e::test_e2e_user_library...`; **TC-05** |
| **ФТ-25** Сохранение позиции (дубль ФТ-19, `О-14`) | Ж | Ф-10 / UC-10 | С-06 | Реал. | Как **ФТ-19**: `tests/test_user_data.py::test_progress_upsert_validation_finished_and_no_equal_write`; `e2e::test_e2e_user_library...`; **TC-05, TC-06** |
| **ФТ-26** Публикация каталога избранного по ссылке | Ж | Ф-14 / UC-13 | С-10 | Реал. | `tests/test_user_data.py::test_favorites_share_lifecycle_and_privacy`, `test_share_widget_web_share_api_and_bochflix_id_logo`; `e2e::test_e2e_public_favorites_sharing_and_privacy`; **TC-12** |
| **ФТ-27** Добавление из опубликованного каталога | Ж | Ф-14 / UC-14 | С-10 | Реал. | `tests/test_user_data.py::test_js_favorites_public_share_mode`, `test_import_validation_limits_duplicates_and_idempotency`; `e2e::test_e2e_user_library...` (`POST /api/user/import`); **TC-11, TC-12** |
| **ФТ-28** Полка «Рекомендуем вам» («Для вас») | Ж | Ф-15 / UC-15 | С-11 | Реал. | `tests/test_recommendations.py::test_personal_hero_banners_for_you_and_watched_penalty`, `test_main_app_end_to_end_user_data_hooks_and_post_recommendations`; `e2e::test_e2e_recommendations_guest_and_authenticated`; **TC-15** |
| **ФТ-29** «Потому что вы смотрели…» | Ж | Ф-15 / UC-15 | С-11 | Реал. (RecSys API/legacy) | `tests/test_recommendations.py::test_http_legacy_routes_when_explicitly_enabled`, `test_strategy_selector_and_graceful_degradation` |
| **ФТ-30** «Тренды / Популярное сейчас» для гостей | Ж | Ф-04, Ф-15 | С-03, С-11 | Реал. | `tests/test_recommendations.py::test_unified_guest_profile_and_no_uid_leak`, `test_stage_c_guest_hits_boost_popularity_and_purge`; `e2e::test_e2e_recommendations_guest_and_authenticated`; **TC-15** |
| **ФТ-31** Блок «Похожие» (дубль ФТ-14, `О-14`) | Ж | Ф-07, Ф-15 | С-11 | Реал. (RecSys API/legacy) | Как **ФТ-14**: `tests/test_recommendations.py::test_http_legacy_routes_when_explicitly_enabled` (`/similar/{id}`) |
| **ФТ-32** Рекомендации по коротким видео | Ж | Ф-15, Ф-17 | С-11, С-12 | Реал. | `tests/test_recommendations.py::test_shorts_points_hooks_and_stage_a_sync_end_to_end`; `tests/test_shorts.py::test_stage3a_all_examples_rules_and_clamping`; **TC-16** |
| **ФТ-33** Следующий фильм при прогрессе `>= 90%` | Ж | Ф-11 / UC-17 | С-07 | Реал. (RecSys API/legacy) | `tests/test_recommendations.py::test_http_legacy_routes_when_explicitly_enabled` (`/next`), `test_all_event_weights_and_soft_signal_threshold` |
| **ФТ-34** Передача событий рекомендательной системе | Ж | Ф-16 / UC-18 | С-06, С-08 | Реал. | `tests/test_recommendations.py::test_ingest_validation_dedup_and_normalization`, `test_stage_b_hooks_sync_async_guards_and_failsafe`, `test_frontend_rec_tracker_js_behavior`; `e2e::test_e2e_recommendations...`; **TC-15** |
| **ФТ-35** Короткие вертикальные видео | Ж | Ф-17 / UC-16 | С-12 | Реал. (без комментариев `О-11`) | `tests/test_shorts.py` (все 17 тестов); `e2e::test_e2e_shorts_feed_reactions_and_save`; **TC-16** *(комментарии отнесены к дальнейшему развитию по разд. 8 дизайн-документа)* |
| **ФТ-36** Главная страница с подборками | М | Ф-04 / UC-04 | С-03 | Реал. | `tests/test_backend.py::test_banners_endpoint`, `test_hero_banner_component_and_responsive_styles`; `e2e::test_e2e_availability_and_frontend_pages`, `test_e2e_catalog_browsing...`; **TC-01, TC-02** |
| **НФТ-7.1** Производительность и кэширование | М | Ф-04..06, Ф-15 | С-03..С-05 | Реал. | `e2e/load_test.py` (L1: `p95=49.94 мс <= 3000 мс`, L2: `p95=24.19 мс <= 2000 мс`, L3: `0` × `5xx`); `tests/test_recommendations.py::test_config_env_overrides_and_event_weights` (TTL 10 мин / 1 ч); `tests/test_user_data.py::test_static_optimization_webp_pipeline_fonts_and_nginx_cache` |
| **НФТ-7.2** Адаптивность и совместимость (от 360 px) | М | Ф-09 (правила) | Ф-04..Ф-09 | Реал. | `tests/test_backend.py::test_hero_banner_component_and_responsive_styles`; `tests/test_user_data.py::test_mobile_nav_and_page_transitions`, `test_adaptive_slider_banner_loading_desktop_and_mobile`, `test_desktop_tablet_aside_and_header_active_state_and_home_scroll` + ручная проверка на 360 px |
| **НФТ-7.3** Надёжность и обработка ошибок | М | Ф-18 / UC-19 | С-13 | Реал. | `tests/test_security_resilience.py::test_sqlite_locked_returns_503_not_500`, `test_js_client_finite_retries_and_cross_tab_logout`; `tests/test_recommendations.py::test_strategy_selector_and_graceful_degradation`; `tests/test_backend.py::test_fault_tolerance_corrupted_category_ids`; **TC-03, TC-20** |
| **НФТ-7.4** Безопасность | М | Ф-01, Ф-02 | С-01, С-02 | Реал. (TLS в шаблоне) | `auth/tests/test_auth.py` (17), `auth/tests/test_admin_auth.py` (8), `tests/test_security_resilience.py` (9), `e2e::test_e2e_security_*` (4), `e2e/load_test.py` (L4: `413`/`429`); **TC-07, TC-13, TC-17..TC-20** *(живой HTTPS без домена не применим — шаблон `nginx.tls.conf.example`)* |
| **НФТ-7.5** Архитектура и сопровождаемость | М | не повед. | — | Реал. | Изоляция 4 БД и модулей: `tests/test_recommendations.py::test_separate_db_keeps_catalog_strictly_readonly_and_untouched`; 169 unit + 12 E2E тестов (`83.3%` покрытие бэкенда) + `ruff check .` (`All checks passed!`) |
| **НФТ-7.6** Условия эксплуатации (просмотр без повторной авторизации, `О-13`) | М | Ф-02, Ф-10, Ф-18 | С-06 (искл.) | Реал. | `auth/tests/test_auth.py::test_refresh_rotation_grace_and_reuse_detection`; `tests/test_security_resilience.py::test_js_client_finite_retries_and_cross_tab_logout`; `e2e::test_e2e_auth_registration_login_refresh_and_logout_all`; **TC-08, TC-10** |

---

## 8. Журнал использования LLM за этап 5

| № | Задача / запрос к LLM | Что получено | Проверка, доработка и решение |
| :-: | :--- | :--- | :--- |
| 1 | Аудит существующих 169 unit-тестов (`tests/`, `auth/tests/`) и замер многопоточного покрытия кода по пакетам | Скрипт замера покрытия через `sys.settrace` + `threading.settrace`, сводка по 4 пакетам (итого 83.3%) | Первичный замер через `trace.Trace` занизил покрытие потоков FastAPI (~46.7%) — метод переработан на многопоточный `threading.settrace`, получены точные цифры по каждому файлу. |
| 2 | Проектирование отдельного набора E2E-тестов (`e2e/`) с внешним адресом `BOCHFLIX_BASE_URL` и изоляцией от `pytest` unit-набора | `pytest.ini`, `e2e/conftest.py`, `e2e/test_e2e_flows.py` (12 тестов), `e2e/README.md` | После первого живого прогона против Nginx `:8080` доработаны проверка `Location`, граничный тест `position > duration_sec` (`400`), обход 15-сек. `public_fav_cache`, событие `DETAIL_VIEW` и `_PacedTransport` под `api_limit` (`30r/s`) — итого `12/12 PASSED` за `2.00 с`. |
| 3 | Разработка воспроизводимого нагрузочного и resilience-скрипта `e2e/load_test.py` (4 сценария L1–L4) | Скрипт конкурентных замеров (`ThreadPoolExecutor` + `httpx`) с расчётом `RPS`, `p50/p95/p99` и проверкой `413`/`429` | Первая версия открывала новый клиент на запрос и ловила задержку IPv6-fallback на `localhost` (~500 мс). Переработано на пул HTTP/1.1 keep-alive и запуск на `127.0.0.1:8080` — получены чистые метрики (`p50 = 4.03–8.65 мс`, `0` × `5xx`). |
| 4 | Сверка с дизайн-документом и отчётом этапа 3 (47 стр.): перенос всех 42 строк трассируемости (`ФТ-01…ФТ-36`, `НФТ-7.1…НФТ-7.6`), сценариев `С-01…С-13` и порогов `НФТ-7.1` в отчёт этапа 5 (MD/DOCX/PDF) | Обновлённые `docs/SECTION_5_TESTING_REPORT.md`, `docs/Bochflix_Section_5_Testing_Report.docx`, `docs/Бочкарёв_Попов_Этап_5_Тестирование.pdf` | Все 42 строки трассируемости, имена автотестов, пороги `НФТ-7.1` и результаты прогонов сверены с реальной кодовой базой; PDF проверен визуально постранично. |

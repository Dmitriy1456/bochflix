# 🎬 Bochflix

**Bochflix** — локальный и сетевой веб-кинохостинг с адаптивным интерфейсом, потоковым вещанием фильмов, сериалов и коротких вертикальных видео (Кино-shorts) через Nginx (`ngx_http_mp4_module`, `Range`-запросы, `auth_request`), REST API на **FastAPI**, двухуровневой **JWT-авторизацией**, персональной **библиотекой пользователя**, **системой рекомендаций**, **админ-панелью** и CLI-утилитой управления медиатекой.

## Commit от 10.12.26 -- Защита API и Nginx, обновление README, документация Раздела 4 и журнал LLM

![commit_logo](screenshots/scrn_1012.png)

> [!TIP]
> Полностью обновлено описание репозитория в `README.md` (убраны устаревшие разделы и добавлена актуальная архитектура проекта), а также закрыты критические уязвимости: все мутирующие маршруты каталога (`/api/categories`, `/api/movies*`, `/api/movies/{pnr}/episodes*`) защищены 1-часовым админ-JWT (`require_admin_elevated`) и проверкой `verify_csrf_origin`, а для Nginx подготовлен шаблон с TLS/HTTPS (`deploy/nginx.tls.conf.example`: редирект `80 -> 443`, `TLSv1.2/1.3`, HSTS и заголовки безопасности) без изменения локального HTTP-стенда. Добавлен конфиг линтера `ruff.toml`, оформлена документация этапа 4 (`docs/SECTION_4_DEVELOPMENT_REPORT.md`) с журналом использования LLM и обоснованием отказа от ряда ранее заявленных функциональных, нефункциональных и желательных требований, а весь набор из **169 автотестов** (`pytest`) обновлён и успешно проходит.

## Commit от 05.12.26 -- Библиотека пользователя, синхронизация прогресса, шеринг избранного и оптимизация

![commit_logo](screenshots/scrn_0512.png)

> [!TIP]
> Внедрён серверный модуль пользовательских данных (`user_data/`: прогресс просмотра фильмов и отдельных серий сериалов в `History` / `Episode_History` с автоотметкой завершения при >= 90%, история просмотра, списки «Избранное» и «Смотреть позже» с лимитами 500/1000, одноразовый импорт данных из `localStorage` через `POST /api/user/import`, а также публичный шеринг избранного по токену `/api/user/share*` и `/api/public/favorites/{token}` без раскрытия UID/логина). На фронтенде добавлена страница библиотеки (`library.html`, `favorites.html`, `library.js`, `library.css`) с 4 разделами, виджетом шеринга (Web Share API + Open Graph обложка `bochflix-share-og.png`), клиентской синхронизацией списков (`user-data.js`), трекером прогресса плеера (`progress-tracker.js` с `keepalive`/`sendBeacon`), плавными мобильными переходами (`mobile-nav-transitions.js`), шрифтом `Impact` и доработками UI на всех страницах. Усилена авторизация (`User_Session_Version` для мгновенного `logout-all` в памяти с 0 SQLite I/O и same-origin CSRF для приватных LAN IP), добавлена автоматическая WebP-оптимизация изображений в `manage_db.py`, кэширование публичных API и статики в `deploy/nginx.conf` (`proxy_cache catalog_api_cache`, `proxy_cache public_fav_cache`, `open_file_cache`), а набор автотестов расширен до 94 тестов (`tests/test_user_data.py`).

## Commit от 02.12.26 -- JWT-авторизация, IMDb-рейтинги, защита API и чистка репозитория

![commit_logo](screenshots/scrn_0212.png)

> [!TIP]
> Реализована полноценная система авторизации (`auth/`: JWT HS256 с ротацией ключей, Argon2, HttpOnly refresh-cookie, rate-limiting и отдельная БД `users.db`), фронтенд-модули профиля, входа, cookie-баннера и фоновой анимации (`auth-client.js`, `auth-modal.js`, `profile-modal.js`, `cookie-banner.js`, `dot-wave-bg.js`), автосинхронизация рейтингов IMDb через OMDb API (`rating_sync.py`), middleware ограничения размера тела запроса (`MaxBodySizeMiddleware`), обработка блокировок SQLite, расширенные тесты безопасности и очистка репозитория от мусора.

## Commit от 27.11.26 -- добавление сериалов и видеопроигрывателя

![commit_logo](screenshots/scrn_2711.png)

> [!TIP]
> В проект внедрён изолированный видеопроигрыватель (`movie.html`, `movie.js`, `movie.css`) с адаптивным стримингом через Nginx (`Range`-запросы и оптимизация MP4 в монолитный faststart), поддержкой PiP, Ambient Mode, ускорением 2x и сохранением прогресса просмотра, а также добавлена полноценная система сериалов: флаг `is_series`, таблица `episodes` с привязкой к сезонам и сериям, соответствующие Pydantic-схемы и REST API эндпоинты для создания и удаления эпизодов.

---

## 📸 Скриншоты интерфейса

| Главная страница и промо-слайдер | Каталог фильмов и категории |
| :---: | :---: |
| ![Главная страница](screenshots/home.png) | ![Каталог](screenshots/catalog.png) |

| Страница фильма и плеер | Swagger UI (REST API) |
| :---: | :---: |
| ![Страница фильма](screenshots/movie_info.png) | ![Swagger API](screenshots/swagger.png) |

---

## 🏗 Схема структуры проекта

### Архитектура взаимодействия сервисов

```mermaid
flowchart LR
    Client["Браузер / Mobile"] -->|"HTTP :8080"| Nginx["Nginx (deploy/nginx.conf + cache + auth_request)"]
    Nginx -->|"Статика HTML/CSS/JS/FONTS/IMAGES"| Frontend["front-end/"]
    Nginx -->|"Прокси /api/*, /auth/*, /admin/*"| FastAPI["FastAPI + Uvicorn (:8000)"]
    Nginx -->|"auth_request /_auth_check + sendfile + mp4"| Media["media/ (video, posters, banners, logos, trailers, shorts)"]
    FastAPI -->|"SQLAlchemy 2.0"| CinemaDB[("data/cinema.db")]
    FastAPI -->|"sqlite3 WAL + FK"| UsersDB[("data/users.db")]
    FastAPI -->|"sqlite3 WAL"| AdminDB[("data/admin.db")]
    FastAPI -->|"sqlite3 WAL"| RecDB[("data/recommendations.db")]
```

### Дерево каталогов

```text
bochflix/
├── auth/                           # Модуль авторизации (JWT HS256, Argon2id, HttpOnly cookie, 2FA админа, rate-limit)
│   ├── config.py                   # Настройки auth, admin, user_data и лимитов запросов
│   ├── cookies.py                  # Установка и очистка HttpOnly access/refresh/admin cookie
│   ├── db.py                       # Работа с Users, Refresh_Tokens, Access_Blacklist, User_Session_Version
│   ├── admin_db.py                 # Изолированная БД второго уровня админ-авторизации (admin.db)
│   ├── dependencies.py             # Проверка JWT, blacklist, session version, elevated admin и CSRF Origin
│   ├── models.py                   # Pydantic-модели запросов и ответов авторизации
│   ├── rate_limit.py               # Token-bucket rate limiter для auth- и admin-эндпоинтов
│   ├── router.py                   # /auth/registration, login, refresh, logout, logout-all, me, check
│   ├── admin_router.py             # /admin/auth/status, elevate, logout, check
│   └── security.py                 # Хеширование Argon2id и подпись/проверка JWT
├── backend/                        # Основной бэкенд медиатеки и админ-API (FastAPI)
│   ├── main.py                     # Точка входа FastAPI, MaxBodySizeMiddleware, CORS, статика в dev, /health
│   ├── config.py                   # Настройки Pydantic BaseSettings (.env, пути, CORS, OMDb)
│   ├── database.py                 # Подключение SQLAlchemy, авто-миграции, seed_default_data
│   ├── models.py                   # ORM-модели Category, Movie и Episode
│   ├── schemas.py                  # Pydantic-схемы и транслитерация slugify
│   ├── routes/
│   │   ├── movies.py               # REST API каталога: категории, фильмы, сериалы/эпизоды, поиск, баннеры
│   │   └── admin.py                # REST API админ-панели: чанковая загрузка медиа, CRUD контента, шорты, система
│   └── utils/                      # pnr.py, category_parser.py, rating_sync.py, video_meta.py
├── user_data/                      # Библиотека пользователя, Кино-shorts и публичный шеринг
│   ├── db.py, models.py, router.py # Прогресс, история, Избранное, Смотреть позже, импорт, share
│   ├── shorts_*.py                 # Лента Кино-shorts, реакции (лайк/дизлайк) и сохранения
│   └── android_instrument.py       # Безопасная отдача видеопотока при прямом обращении к FastAPI
├── recommendations/                # Модуль персональных и популярных рекомендаций
│   ├── pipeline.py, service.py     # Сбор сигналов, расчёт профилей интересов, ранжирование и кэш
│   ├── hooks.py, scheduler.py      # Инкрементальные обновления при событиях и фоновый пересчёт
│   ├── repository.py, users_sync.py# Работа с data/recommendations.db и синхронизация с users.db
│   └── router.py                   # /api/v1/recommendations/*
├── db/                             # SQL-схемы и скрипты миграций БД
├── docs/                           # Технические отчёты и документация (вкл. SECTION_4_DEVELOPMENT_REPORT.md)
├── scripts/                        # Служебные скрипты (remux_to_monolithic.py, manage_admin.py и др.)
├── front-end/                      # Клиентская часть (HTML5, CSS3, Vanilla JS)
│   ├── HTML/                       # index.html, catalog.html, information.html, movie.html, library.html, shorts.html, profile.html, favorites.html, error.html
│   ├── JS/                         # Модули каталога, поиска, плеера, шортов, библиотеки, авторизации и админки
│   ├── STYLES/                     # Таблицы стилей и адаптивные правила
│   ├── IMAGES/                     # SVG-иконки, логотипы, OG-обложка и fallback-изображения
│   └── FONTS/                      # Локальные шрифты (NAMU-Pro, Impact)
├── deploy/
│   ├── nginx.conf                  # Активная конфигурация Nginx (:8080): кэш, rate-limit, auth_request, MP4-стриминг
│   ├── nginx.tls.conf.example      # Подготовленный шаблон конфигурации Nginx с TLS/HTTPS (для продакшн-деплоя)
│   └── snippets/cors.conf          # Включаемые CORS-заголовки для медиа-локаций
├── data/                           # Локальные базы SQLite и резервные копии (не отслеживаются в Git)
├── media/                          # Медиахранилище (video/, posters/, banners/, logos/, trailers/, shorts/, icons/)
├── tests/                          # Автотесты (169 тестов pytest)
├── manage_db.py                    # Интерактивная CLI-утилита наполнения БД, WebP-оптимизации и проверки faststart MP4
├── ruff.toml                       # Конфигурация линтера и форматтера Ruff
├── run_server.py                   # Запуск Uvicorn-сервера
├── server.sh                       # Скрипт управления сервисами (start, stop, restart, status)
├── requirements.txt                # Фиксированный список Python-зависимостей
└── .env.example                    # Шаблон переменных окружения
```

---

## ⚙️ Стек, базы данных и API

### Технологический стек
- **FastAPI** + **Uvicorn** — асинхронный REST API и автодокументация OpenAPI/Swagger (`/docs`, `/redoc`).
- **SQLAlchemy 2.0** + **SQLite (WAL)** — 4 разделённые БД по доменам ответственности:
  - `data/cinema.db` — медиатека (`categories`, `movies`, `episodes`; уникальный 6-символьный `pnr`, `category_ids` с отказоустойчивым парсером `category_parser.py`).
  - `data/users.db` — аккаунты (`Users`), ротация сессий (`Refresh_Tokens`, `Access_Blacklist`, `User_Session_Version`), прогресс и история (`History`, `Episode_History` с автозавершением при `>= 90%`), списки (`Favorites_Link`, `Watch_Later`), шеринг и шорты.
  - `data/admin.db` — изолированное хранилище паролей 2-го уровня и блокировок попыток для админ-доступа (`ADMIN_SESSION_EXPIRE_MINUTES=60`).
  - `data/recommendations.db` — профили интересов пользователей, события и предрасчитанные подборки.
- **Безопасность**: JWT `HS256` (с ротацией `JWT_SECRET_KEY_PREVIOUS`), Argon2id, HttpOnly cookie, token-bucket rate limiter, `MaxBodySizeMiddleware` (`413`), обработка блокировок SQLite (`503 Retry-After: 1`), проверка CSRF `Origin` и защита мутирующих маршрутов каталога через 1-часовой админ-JWT (`require_admin_elevated`).
- **Медиа и Nginx**: `ngx_http_mp4_module`, `Accept-Ranges: bytes`, `proxy_cache`, `auth_request /_auth_check` (fail-closed), OpenCV / Mutagen / ISO-MP4 парсер, `cwebp`, OMDb API.

### Основные группы эндпоинтов API

| Модуль | Префикс | Назначение |
| :--- | :--- | :--- |
| **Система** | `/`, `/health` | Статус сервиса и ссылки на разделы API |
| **Медиатека** | `/api`, `/api/v1` | Категории (`/catalog/categories`, `/categories`), фильмы и сериалы (`/movies`, `/movies/{id_or_pnr}`), поиск (`/movies/search`), баннеры (`/banners`). Мутирующие маршруты (`POST`/`DELETE`) требуют 1-часовой `admin_access_token` и `verify_csrf_origin` |
| **Авторизация** | `/auth` | `registration`, `login`, `refresh`, `logout`, `logout-all`, `me`, внутренний `check` для Nginx |
| **Админ-авторизация** | `/admin/auth` | `status`, `elevate` (выдача 1-часового админ-JWT), `logout`, `check` |
| **Админ-панель** | `/admin/api` | Чанковая загрузка медиа (`/uploads/*`), CRUD фильмов/сериалов/эпизодов/категорий/шортов, OMDb-рейтинги, диагностика БД и MP4 |
| **Библиотека** | `/api/user` | Прогресс (`/progress`), история (`/history`), Избранное (`/favorites`), Смотреть позже (`/watch-later`), импорт из `localStorage` (`/import`), публичный шеринг (`/share*`) |
| **Шеринг и шорты** | `/api/public`, `/api/shorts`, `/api/user/shorts` | Публичное избранное (`/favorites/{token}`), лента Кино-shorts (`/feed`), реакции (`/reaction`), сохранения (`/save`) |
| **Рекомендации** | `/api/v1/recommendations` | Персональные подборки, баннеры, пользовательские и гостевые события, пересчёт матрицы |

---

## 📋 Процесс разработки, отклонения и журнал LLM

### Стандарты разработки (Раздел 4)
- **Ветвление и коммиты**: основная ветка `main`; для новых крупных фич и исправлений используются отдельные ветки (`feature/<name>`, `fix/<name>`) и последовательные тематические коммиты.
- **Конфигурация и статический анализ**: зависимости зафиксированы в `requirements.txt`, переменные окружения — в `.env.example`, правила линтера и форматтера — в `ruff.toml`.
- **Тестирование**: 169 автоматических тестов (`pytest`) во временных и in-memory БД без изменения основной медиатеки `data/cinema.db`.

### Обоснование нереализованных требований и отклонений от архитектуры

Подробный разбор приведён в [`docs/SECTION_4_DEVELOPMENT_REPORT.md`](docs/SECTION_4_DEVELOPMENT_REPORT.md). Краткая сводка:

| Пункт | Статус | Краткое обоснование |
| :--- | :--- | :--- |
| **Регистрация/вход по email** | Не реализовано (вход по логину) | Нет финансирования, публичного домена и оплаченного хостинга для настройки SMTP-сервера и отправки писем; реализован вход по уникальному `Login` + Argon2id. |
| **TLS/HTTPS в активном Nginx** | Подготовлено на бумаге | Локальный стенд работает без публичного домена (`deploy/nginx.conf` на `:8080`); полная TLS-конфигурация вынесена в шаблон `deploy/nginx.tls.conf.example`. |
| **Расширенная фильтрация каталога** | Частично (желательная функция) | Реализованы фильтрация по категориям, `category_tag` и поиск `/api/movies/search`; сложные фильтры (год, диапазон рейтинга) отложены в пользу обязательных модулей и безопасности. |
| **Отсутствие M2M-таблицы в `cinema.db`** | Осознанное отклонение | Связи хранятся в `movies.category_ids` с отказоустойчивым парсером `category_parser.py`, что упрощает запросы и CLI-управление. |
| **4 раздельные SQLite БД** | Осознанное отклонение | Разделение `cinema.db`, `users.db`, `admin.db` и `recommendations.db` снижает блокировки записи SQLite и изолирует админ-данные. |

### Журнал использования LLM (кратко)

Полный журнал приведён в [`docs/SECTION_4_DEVELOPMENT_REPORT.md`](docs/SECTION_4_DEVELOPMENT_REPORT.md). LLM применялись итеративно для генерации и отладки модулей (`movie.html/js`, `auth/`, `user_data/`, `recommendations/`, `shorts`, `deploy/nginx.conf`, `deploy/nginx.tls.conf.example`, защита мутирующих маршрутов каталога, `ruff.toml` и документация); каждый результат проверялся запуском локального сервера и полным прогоном автотестов (`169 passed`).

---

## 🚀 Быстрый запуск и тестирование

```bash
# 1. Скопировать шаблон переменных окружения и задать секреты (JWT_SECRET_KEY, ADMIN_JWT_SECRET_KEY, ADMIN_UID_PEPPER)
cp .env.example .env

# 2. Создать виртуальное окружение и установить зависимости
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 3. Запустить Nginx (:8080) и FastAPI (:8000)
./server.sh start

# 4. Открыть в браузере
# Сайт:       http://localhost:8080
# Каталог:    http://localhost:8080/HTML/catalog.html
# Шорты:      http://localhost:8080/HTML/shorts.html
# Админ/Профиль: http://localhost:8080/HTML/profile.html
# Swagger UI: http://127.0.0.1:8000/docs

# 5. Запуск полного набора автотестов (169 тестов)
.venv/bin/pytest -q

# 6. CLI-управление медиатекой и проверка faststart MP4
.venv/bin/python manage_db.py
.venv/bin/python scripts/remux_to_monolithic.py --check-only
```

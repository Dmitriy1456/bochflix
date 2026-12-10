# Архитектурный отчёт: Улучшение профиля BOCHFLIX ID и внедрение веб-админки (замена `manage_db.py`)

**Дата:** 10 декабря 2026  
**Статус:** Фронтенд-вёрстка и интерактивный прототип готовы (`front-end/HTML/profile.html`, `front-end/STYLES/profile.css`, `front-end/JS/profile.js`); бэкенд спроектирован к поэтапному внедрению.

---

## 1. Резюме и цели проекта

Цель проекта — превратить компактное модальное окно профиля (`profile-modal.js`) в полноценный личный кабинет **BOCHFLIX ID** и встроить в него защищённую панель **Admin Studio** (видна только пользователям с ролью `Role = 'Admin'` в `data/users.db`), полностью дублирующую и расширяющую консольную утилиту `manage_db.py`.

**Что закрывает новое решение:**
1. **Для всех пользователей (`User` и `Admin`)**:
   - Расширенная карточка профиля, синхронизация оформления аватара между устройствами, счётчики библиотеки, вкусовой профиль жанров (из `recommendations.db`), статус публичной ссылки (`BOCHFLIX Share`), смена пароля и управление активными сессиями.
2. **Для администраторов (`Admin`)**:
   - Визуальные **виджеты фильмов и сериалов** + табличный режим, фильтры, быстрый просмотр и редактирование.
   - **Управление категориями**: создание, переименование, смена/загрузка иконки и **удобное добавление/удаление фильмов внутри категории**.
   - **Веб-мастер загрузки контента** (полный эквивалент `manage_db.py`): PNR, загрузка видео, автопарсинг длительности/разрешения, автоматическая перепаковка `fMP4 → монолитный faststart MP4` (или транскодинг H.264/AAC), автоконвертация графики в WebP по пресетам, привязка OMDb/IMDb, догрузка серий сериалов и пакетная выгрузка Кино-Shorts.
   - **Отказоустойчивая обработка ошибок**: валидация до записи, атомарный откат БД и временных файлов при любом сбое, структурированные коды ошибок и кнопка повтора без потери заполненной формы.

---

## 2. Критический аудит текущего бэкенда (что нужно учесть до старта)

Анализ текущей кодовой базы выявил **5 важных ограничений и рисков**, которые необходимо закрыть при реализации бэкенда:

| # | Область | Текущее состояние в проекте | Проблема при работе веб-админки |
|---|---|---|---|
| 1 | **Авторизация каталога** (`backend/routes/movies.py`) | `POST /api/categories`, `POST /api/movies`, `DELETE /api/movies/{pnr}`, `POST /api/movies/{pnr}/episodes` **не защищены** `require_admin` и `verify_csrf_origin` (в отличие от `user_data/shorts_router.py`). | Любой гость может менять/удалять фильмы и создавать категории. |
| 2 | **Лимиты тела запроса** (`backend/main.py` + `deploy/nginx.conf`) | В Nginx `client_max_body_size 1m` и `proxy_read_timeout 15s`. В FastAPI `MaxBodySizeMiddleware` буферизует **весь** `POST/PUT` в RAM до `API_MAX_BODY_BYTES = 1 МБ`. | Загрузка видеофильма 2–6 ГБ одним `multipart/form-data` запросом мгновенно упадёт с `413 Payload Too Large`, `504 Timeout` или OOM. |
| 3 | **Блокирующая конвертация** (`manage_db.py`, `scripts/remux_to_monolithic.py`) | Перепаковка/перекодирование PyAV и `to_webp.sh` выполняются синхронно. Скрипт `to_webp.sh` лежит вне репозитория (`~/to_webp.sh`). | HTTP-запрос зависнет на десятки секунд/минут, GIL заблокирует выдачу API зрителям, а зависимость от `~/to_webp.sh` непереносима. |
| 4 | **Грязные пути иконок и отсутствие Admin-пользователя** | В `data/cinema.db` найдены битые `icon_path` вида `NULL/Users/dmitriy/...`; в `data/users.db` у всех 15 пользователей сейчас `Role = 'User'`. | Нужен серверный нормализатор/валидатор путей и безопасная CLI-команда назначения `Admin`. |
| 5 | **Рассинхронизация кэшей** | Nginx кэширует `/api/banners` и `/api/catalog/categories` на 30 с (`catalog_api_cache`), а `recommendations/service.py` держит in-memory `Snapshot` каталога. | После добавления фильма через админку он может не сразу появиться на главной или в ленте рекомендаций. |

---

## 3. Общая архитектура бэкенда

```mermaid
flowchart LR
    subgraph UI["Frontend (profile.html + profile.js)"]
        UP["Личный кабинет<br/>BOCHFLIX ID"]
        WIZ["Мастер загрузки<br/>Чанки по 4-8 МБ + SSE"]
        ADM["Admin Studio<br/>Виджеты · Категории · Shorts"]
    end

    subgraph NGX["Nginx (:8080)"]
        N_UP["/api/admin/uploads/*<br/>max 16m · buffering off · 60s"]
        N_SSE["/api/admin/jobs/*/events<br/>SSE · buffering off"]
        N_API["/api/admin/* · /api/user/profile<br/>no-store · no cache"]
    end

    subgraph APP["FastAPI (:8000)"]
        AUTH["auth/dependencies.py<br/>require_admin (DB check)<br/>verify_csrf_origin"]
        AR["backend/routes/admin.py<br/>REST + Chunked Upload + SSE"]
        PR["user_data/profile_router.py<br/>Profile + Preferences + Password"]
        MP["backend/services/media_pipeline.py<br/>Единое ядро для Web и manage_db.py"]
        JW["AdminJobWorker<br/>ProcessPool / Subprocess"]
    end

    subgraph DATA["Хранилище и БД (SQLite WAL)"]
        STG[("media/.staging/&lt;upload_id&gt;/<br/>Временные чанки и артефакты")]
        MED[("media/{video,posters,banners,<br/>logos,trailers,shorts,icons}/")]
        CDB[("data/cinema.db")]
        UDB[("data/users.db")]
        ADB[("data/admin_jobs.db<br/>jobs + uploads + audit_log")]
    end

    WIZ --> N_UP --> AUTH --> AR --> STG
    WIZ -. "SSE прогресс/ошибки" .-> N_SSE --> AR
    ADM --> N_API --> AUTH --> AR
    UP --> N_API --> PR
    AR --> JW --> MP
    MP -->|"1. Convert & Verify"| STG
    MP -->|"2. Atomic os.replace()"| MED
    JW -->|"3. Commit / Rollback"| CDB
    JW --> ADB
    PR --> UDB
```

---

## 4. Единое сервисное ядро (убираем дублирование с `manage_db.py`)

Вместо копирования 1700 строк `manage_db.py` в FastAPI рекомендуется вынести всю бизнес-логику в переиспользуемый пакет **`backend/services/`**, а сам `manage_db.py` оставить тонкой CLI-обёрткой поверх него:

| Модуль | Ответственность |
|---|---|
| `backend/services/media_pipeline.py` | Проверка magic bytes, извлечение метаданных (`video_meta.py`), инспекция потоков и `ensure_monolithic_mp4` (`remux_to_monolithic.py`), **чистый Python/Pillow + `cwebp` оптимизатор WebP** (без зависимости от `~/to_webp.sh`), санитайзер SVG-иконок. |
| `backend/services/upload_manager.py` | Инициализация чанковой загрузки, проверка свободного места на диске (`shutil.disk_usage`), потоковая запись чанков в `media/.staging/<upload_id>/`, сборка и контроль SHA-256, фоновая очистка брошенных загрузок по TTL (6 ч). |
| `backend/services/admin_jobs.py` | SQLite-очередь задач (`data/admin_jobs.db`, режим `WAL`), воркер в отдельном процессе (`ProcessPoolExecutor(max_workers=2)` или subprocess), стриминг событий прогресса в SSE, повтор (`retry`) и отмена задач. |
| `backend/services/catalog_admin.py` | Транзакционные операции над `cinema.db`: создание/редактирование/удаление фильмов, серий, категорий, массовая привязка фильмов к категории (`PUT /categories/{id}/movies`), нормализация битых путей иконок, очистка диска и инвалидация кэшей. |
| `backend/services/audit.py` | Запись журнала действий администратора (`admin_audit_log`) без логирования паролей, токенов и API-ключей. |

---

## 5. Потоковая загрузка больших файлов (Chunked Resumable Upload)

Чтобы загрузка фильмов весом 2–10 ГБ работала стабильно, не роняла FastAPI по памяти и не ослабляла защиту от DDoS на остальных маршрутах:

1. **Протокол загрузки в 3 этапа:**
   - `POST /api/admin/uploads/init` — тело `{ "role": "video|poster|desktop|mobile|logo|trailer|short|icon", "filename": "movie.mkv", "total_size": 2684354560, "chunk_size": 4194304, "pnr": "K2JFC7" }`.
     - Сервер проверяет расширение, лимит размера по роли (например, видео ≤ 15 ГБ, изображение ≤ 15 МБ, иконка ≤ 2 МБ) и свободное место на диске (`free >= total_size * 2.5 + 1 ГБ` — запас под remux/transcode!).
     - Возвращает `{ "upload_id": "upl_...", "chunk_size": 4194304, "total_chunks": 640 }`.
   - `PUT /api/admin/uploads/{upload_id}/chunk/{chunk_index}` — бинарный `application/octet-stream` (4–8 МБ) + опциональный заголовок `X-Chunk-SHA256`.
     - Записывается на диск сразу в `media/.staging/<upload_id>/part_<index>` (или `pwrite` по смещению `chunk_index * chunk_size` в предвыделенный `raw.bin` — тогда даже сборка в конце не нужна!).
   - `GET /api/admin/uploads/{upload_id}` — возвращает список принятых чанков (позволяет фронтенду **докачать с места обрыва Wi-Fi**!).
   - `POST /api/admin/uploads/{upload_id}/complete` — проверяет, что все чанки получены, проверяет magic bytes и запускает быстрый `extract_video_metadata` (возвращает фронтенду реальные `width`, `height`, `duration_formatted`, `quality_label`, `is_fragmented`, `needs_transcode` прямо на Шаге 1 мастера!).
2. **Правки в `MaxBodySizeMiddleware` (`backend/main.py`):**
   - Для маршрута `PUT /api/admin/uploads/{id}/chunk/{idx}` **не буферизовать** тело целиком в списке `chunks` в RAM — передавать поток в обработчик напрямую с проверкой `Content-Length <= 16 MiB` и подсчётом байт на лету при записи в файл.
3. **Правки в `deploy/nginx.conf`:**
   - Отдельный `location ^~ /api/admin/uploads/` с `client_max_body_size 16m;`, `proxy_request_buffering off;`, `proxy_read_timeout 60s;`, `limit_req zone=admin_upload_limit` (с высоким burst для параллельной отправки 2–3 чанков).
   - Отдельный `location ~ ^/api/admin/jobs/[^/]+/events$` с `proxy_buffering off; proxy_cache off; proxy_read_timeout 300s;` для SSE.

---

## 6. Конвейер конвертации форматов и безопасность медиа

### 6.1. Видео (фильмы, серии, трейлеры, Кино-Shorts)
1. **Проверка подлинности файла (до конвертации):**
   - Проверка расширений (`.mp4, .mkv, .mov, .webm, .avi, .m4v`) + проверка контейнера через `av.open()` / `ffprobe` (отсекает переименованные текстовые/бинарные файлы и файлы без видеопотока).
2. **Трёхступенчатая нормализация (уже реализована в `scripts/remux_to_monolithic.py`, переносим в `media_pipeline.py`):**
   - **Быстрый путь (0% потерь, мгновенно):** уже `.mp4` с `H.264/HEVC + AAC/MP3`, `not is_fragmented` и `has_faststart` → атомарный перенос `os.replace()`.
   - **Stream-copy Remux (0% потерь, ~200–400 МБ/с):** фрагментированный `fMP4` (`moof`), `moov` в конце, или `.mkv`/`.mov` с совместимыми кодеками → `remux_file_to_monolithic(..., movflags=faststart)`.
   - **Fallback Transcode (фоновый процесс, прогресс в SSE):** `VP9/WebM`, `AV1`, `AVI`, `Opus`, `DTS` или сбой stream-copy → `libx264 (yuv420p, crf=20, preset=medium) + aac (128k)` с `movflags=+faststart`. (Опционально: использовать аппаратный `h264_videotoolbox` на macOS с fallback на `libx264` для ускорения в 4–6×!).
3. **Пост-валидация:** повторная проверка `is_fragmented_mp4(result)` (строго `not is_frag and has_faststart`) + проверка ненулевого размера и читаемости длительности.

### 6.2. Изображения и иконки категорий
1. **Пресеты WebP (1-в-1 с `manage_db.py` + `to_webp.sh`):**
   - `poster` (`media/posters/<PNR>_poster.webp`): ширина ≤ 480 px (только уменьшение), `quality=80`, `ImageOps.exif_transpose()`, очистка EXIF.
   - `logo` (`media/logos/<PNR>_logo.webp`): ширина ≤ 500 px, сохранение альфа-канала RGBA (`quality=82`, `alpha_q=90`).
   - `desktop` (`media/banners/<PNR>_desktop.webp`) и `mobile` (`media/banners/<PNR>_mobile.webp`): исходное разрешение, `quality=100`.
   - Использовать системный `cwebp` при наличии, с автоматическим fallback на `Pillow` (уже установлен в `requirements.txt`!).
2. **Защита от XSS при загрузке `.svg` иконок категорий:**
   - SVG — это XML-документ, способный выполнять JS (`<script>`, `onload=`, `javascript:`, `<foreignObject>`).
   - При загрузке `.svg` прогонять через строгий allowlist-санитайзер (`xml.etree.ElementTree` / `defusedxml`: разрешены только геометрические теги `svg, g, path, circle, rect, line, polyline, polygon, defs, linearGradient, stop`, запрещены все `on*` атрибуты и внешние URL). При нарушении возвращать `422 ERR_UNSAFE_SVG`.
   - Защита от Path Traversal: имена итоговых файлов генерируются **строго на сервере** из валидированного `pnr` / `slug` / `movie_id` (`<PNR>_poster.webp`, `{movie_id}_{N}.mp4`), пользовательское имя файла никогда не попадает в `Path`.

---

## 7. Корректная обработка ошибок и атомарность (Two-Phase Commit)

### 7.1. Двухфазная публикация без «мусора» на диске и битых записей в БД
1. **Фаза 1 (Staging):** все загруженные и сконвертированные файлы лежат исключительно в `media/.staging/<job_id>/`. Основная БД `cinema.db` и боевая папка `media/` на этом этапе **не меняются**.
2. **Фаза 2 (Commit):**
   - Открывается транзакция SQLite (`BEGIN IMMEDIATE` / SQLAlchemy session).
   - Если обновляется существующий фильм — старые файлы временно переименовываются в `.<name>.bak`.
   - Новые файлы переносятся атомарным `os.replace()` в `media/{video,posters,banners,logos,trailers}/`.
   - Выполняется `db.commit()`.
   - **Если `db.commit()` упал** (например, гонка на дубликат `PNR` или `S01E01`): новые файлы удаляются, `.bak` возвращаются на место, транзакция откатывается.
   - **Если всё успешно**: `.bak` и `media/.staging/<job_id>/` удаляются, сбрасываются кэши.

### 7.2. Единый формат ошибок API (согласован с `auth/` и `user_data/`)
```json
{
  "detail": {
    "code": "ERR_MP4_REMUX_FAILED",
    "stage": "video_remux",
    "message": "Не удалось перепаковать видео в монолитный faststart MP4. Запись в БД отменена.",
    "retryable": true,
    "rolled_back": true,
    "trace_id": "adm_9f41c8e2",
    "tech_details": "pyav: Invalid data found when processing input (moov atom not found)"
  }
}
```

### 7.3. Таксономия ошибок

| HTTP | Код ошибки | Этап | Поведение бэкенда и UI |
|---|---|---|---|
| `400` | `ERR_INVALID_PNR` / `ERR_RESERVED_CATEGORY` | Валидация | Подсветка поля; БД не затрагивается. |
| `400` | `ERR_EMPTY_FILE` / `ERR_CHUNK_CHECKSUM` | Загрузка чанка | Повтор отправки одного чанка (до 3 попыток с backoff). |
| `409` | `ERR_DUPLICATE_PNR` / `ERR_DUPLICATE_EPISODE` / `ERR_DUPLICATE_CATEGORY` | Валидация / БД | Предложение сгенерировать новый PNR или указать следующий номер серии. |
| `413` | `ERR_FILE_TOO_LARGE` | Init / Nginx | Мгновенный отказ до передачи файла с указанием лимита. |
| `415` | `ERR_UNSUPPORTED_FORMAT` | Init / Magic bytes | Отклонение файла; подсказка поддерживаемых форматов. |
| `422` | `ERR_NO_VIDEO_STREAM` / `ERR_CORRUPT_CONTAINER` / `ERR_UNSAFE_SVG` | Конвертация | Очистка staging; карточка ошибки с кнопкой «Заменить файл». |
| `422` | `ERR_MP4_REMUX_FAILED` | Remux | Автоматический fallback на транскодинг H.264/AAC; при его сбое — откат и карточка с кнопкой «Повторить». |
| `500` | `ERR_TRANSCODE_TIMEOUT` | Transcode | Убийство зависшего воркера по таймауту (например 30 мин), очистка `.tmp`. |
| `503` | `ERR_DB_BUSY` | SQLite WAL | Заголовок `Retry-After: 1`, автоматический клиентский retry. |
| `507` | `ERR_DISK_LOW_SPACE` | Pre-check | Отказ до начала загрузки с показом свободного места на диске. |
| *Warning* | `WARN_OMDB_UNAVAILABLE` | OMDb API | **Не блокирует** сохранение фильма! Сохраняет `imdb_id`, пишет причину в `rating_last_error`, фоновый воркер обновит позже. |

---

## 8. Спецификация REST API

### 8.1. Улучшение профиля пользователя (`user_data/profile_router.py` + `auth/router.py`)
Все маршруты требуют `Depends(get_current_uid)`, изменяющие — `Depends(verify_csrf_origin)`, заголовок ответа `Cache-Control: no-store`.

| Метод и путь | Назначение |
|---|---|
| `GET /api/user/profile` | Агрегированная сводка кабинета: `username`, `role`, `expires_in`, счётчики (`favorites`, `watch_later`, `continue`, `history`, `saved_shorts`), `share_enabled`, `avatar_pref` (цвет/пресет из БД), топ-5 жанров вкусового профиля (read-only запрос в `recommendations`), число активных устройств (`Refresh_Tokens` активных семейств). |
| `PUT /api/user/profile/preferences` | Сохранение настроек аватара (`{ "avatar_bg": { "type": "preset", "id": "indigo" } }`) в таблице `User_Preferences` (`users.db`) для синхронизации между ПК и телефоном. |
| `POST /auth/change-password` | Смена пароля: проверка текущего через Argon2id (с защитой rate-limit и семафором `run_password_op`), валидация нового (8–128 симв.), `bump_user_session_version`, отзыв чужих refresh-семейств, перевыпуск cookie для текущей сессии. |
| `GET /auth/sessions` · `DELETE /auth/sessions/{family_id}` | Список активных семейств refresh-токенов (дата создания, текущая ли сессия) и отзыв конкретного устройства. |

### 8.2. Админ-панель (`backend/routes/admin.py`, префикс `/api/admin`)
Все маршруты защищены `Depends(require_admin)` (проверка `Role == 'Admin'` в `data/users.db`) + `Depends(verify_csrf_origin)` + `Cache-Control: no-store` + запись в `admin_audit_log`.

| Группа | Метод и путь | Назначение (эквивалент в `manage_db.py`) |
|---|---|---|
| **Загрузки** | `POST /api/admin/uploads/init` | Инициализация чанковой загрузки + проверка свободного места |
| | `PUT /api/admin/uploads/{id}/chunk/{idx}` | Потоковая запись чанка 4–8 МБ на диск |
| | `GET /api/admin/uploads/{id}` | Статус загруженных чанков (для докачки) |
| | `POST /api/admin/uploads/{id}/complete` | Финализация загрузки + автопарсинг видеометаданных |
| | `DELETE /api/admin/uploads/{id}` | Отмена и удаление временных файлов |
| **Фильмы** | `GET /api/admin/movies` | Полный список фильмов/сериалов (включая без категорий), с `episodes_count`, `shorts_count`, `rating_last_error` (#3, #5) |
| | `POST /api/admin/movies/generate-pnr` | Генерация свободного 6-значного PNR (#1) |
| | `POST /api/admin/movies` | Создание фильма/сериала из `upload_id` или URL → возвращает `202 Accepted` + `job_id` (#1) |
| | `PATCH /api/admin/movies/{pnr}` | Редактирование метаданных, категорий, `is_hero_banner`, `category_tag`, IMDb |
| | `PUT /api/admin/movies/{pnr}/media` | Точечная замена постера / баннеров / логотипа / трейлера / видео → `job_id` (#6) |
| | `DELETE /api/admin/movies/{pnr}?delete_files=bool` | Удаление фильма, очистка серий/шортсов/баллов и опционально файлов с диска (#7) |
| **Серии** | `GET /api/admin/movies/{pnr}/episodes` | Список серий сериала по сезонам |
| | `POST /api/admin/movies/{pnr}/episodes` | Добавление новой серии (`upload_id` → remux MP4 → `episodes`) (#2) |
| | `DELETE /api/admin/movies/{pnr}/episodes/{ep_id}?delete_file=bool` | Удаление серии |
| **Категории** | `GET /api/admin/categories` | Все категории (включая пустые), счётчики, список `movie_ids`, флаг битой иконки (#4) |
| | `POST /api/admin/categories` | Создание категории с дедупликацией (кириллица), авто-slug и иконкой |
| | `PATCH /api/admin/categories/{id}` | Переименование, смена `slug`, загрузка/сброс иконки (#8) |
| | `PUT /api/admin/categories/{id}/movies` | **Массовое добавление/удаление фильмов в категории** (`{ "movie_ids": [...] }`) |
| | `DELETE /api/admin/categories/{id}` | Удаление категории с очисткой её ID из `movies.category_ids` |
| **Shorts** | `GET /api/admin/shorts` | Все шортсы + живой статус файла (`ok / fmp4 / moov_end / missing`) (#12) |
| | `POST /api/admin/shorts/upload` | Пакетная привязка `upload_ids` к фильму по PNR + конвертация в `{movie_id}_{N}.mp4` (#11) |
| | `POST /api/admin/shorts/remux-all` | Массовая перепаковка всех fMP4 / `moov` в конце |
| | `DELETE /api/admin/shorts/{id}?delete_file=bool` | Удаление шортса + очистка реакций/сохранений/баллов + файл (#12) |
| **OMDb** | `GET /api/admin/omdb/search?q=...&is_series=...` | Прокси-поиск в OMDb API (без раскрытия `OMDB_API_KEY` фронтенду!) (#10) |
| | `GET /api/admin/omdb/lookup/{imdb_id}` | Запрос рейтинга и года по `tt...` |
| | `POST /api/admin/ratings/sync` | Запуск синхронизации устаревших / всех / одного PNR (#10) |
| **Задачи и система** | `GET /api/admin/jobs` · `GET /api/admin/jobs/{id}` | Список и статус фоновых задач конвертации |
| | `GET /api/admin/jobs/{id}/events` | SSE-поток прогресса по этапам (`upload → video → images → db`) |
| | `POST /api/admin/jobs/{id}/retry` | Повторный запуск упавшей задачи (например с принудительным транскодингом) |
| | `GET /api/admin/system/health` | Целостность БД, статистика `media/`, список битых иконок и не-faststart MP4 (#9) |
| | `POST /api/admin/system/fix-icons` | Одноразовая очистка битых `icon_path` (`NULL/Users/...`) в `cinema.db` |
| | `POST /api/admin/system/scan-mp4` | Запуск `scan_and_convert_media` в фоне |

---

## 9. Изменения в схемах БД и миграции

1. **`data/users.db`** (миграция через `db/schema.sql` + `auth/db.py`):
   - Новая таблица `User_Preferences (UID TEXT PRIMARY KEY, Avatar_Bg_JSON TEXT, Updated_At TEXT, FOREIGN KEY (UID) REFERENCES Users(UID) ON DELETE CASCADE)` — синхронизирует оформление аватара между устройствами.
   - Инструмент назначения администратора: добавить команду `python manage_db.py set-role <login> <Admin|User>` (проверяет логин, обновляет `Users.Role`, вызывает `bump_user_session_version`).
2. **`data/admin_jobs.db`** (новая изолированная SQLite WAL-база — сохраняем чистоту `cinema.db`!):
   - `admin_uploads` (`upload_id, admin_uid, role, filename, total_size, chunk_size, received_chunks_json, status, expires_at, created_at`).
   - `admin_jobs` (`job_id, admin_uid, kind, status, stage, progress_pct, target_pnr, payload_json, result_json, error_code, error_message, error_tech, created_at, updated_at`).
   - `admin_audit_log` (`id, ts, admin_uid, action, target_type, target_id, client_ip, outcome, meta_json`).
3. **`data/cinema.db`**:
   - Изменений в структуре таблиц `movies`, `categories`, `episodes`, `Shorts` **не требуется** — вся схема уже поддерживает все поля мастера!
   - Закрыть старые открытые мутации в `backend/routes/movies.py` (`POST /categories`, `POST /movies`, `DELETE /movies/{pnr}`, `POST /movies/{pnr}/episodes`), повесив `Depends(require_admin)` и `Depends(verify_csrf_origin)` (с корректным обновлением `tests/test_backend.py`).

---

## 10. Инвалидация кэшей после админских действий

После успешного коммита любой админской мутации бэкенд должен вызывать единый хук `on_catalog_mutated(event)`:
1. **Рекомендации:** вызов обновления `Snapshot` и сброс `TTLCache` в `recommendations/service.py`, чтобы новый фильм или изменение `is_hero_banner` / `category_ids` мгновенно отражались в Hero Banner и секции «Для вас».
2. **Шортсы:** вызов `invalidate_shorts_feed_cache(auth_cfg)` при добавлении/удалении шортсов или удалении фильма со шортсами.
3. **Nginx `catalog_api_cache`:** сократить `proxy_cache_valid 200` для `/api/banners` и `/api/catalog/categories` до `5s–10s` (либо добавить версионный query-параметр/ETag), чтобы админ видел изменения на главной без долгого ожидания.

---

## 11. План поэтапного внедрения бэкенда

| Этап | Задачи | Критерий готовности (DoD) |
|---|---|---|
| **Этап 1. Безопасность и Профиль** | Закрыть `POST/DELETE` в `movies.py` через `require_admin` + CSRF; добавить `set-role` в `manage_db.py`; реализовать `GET /api/user/profile`, `PUT /api/user/profile/preferences`, `POST /auth/change-password`. | Гость и `User` получают `401/403` на все админ-ручки; профиль на `profile.html` питается живыми данными и синхронизирует цвет аватара. |
| **Этап 2. Категории и CRUD метаданных** | Создать `backend/routes/admin.py` и `catalog_admin.py`: CRUD категорий + `PUT /categories/{id}/movies`, загрузка/санитизация иконок, `PATCH/DELETE` фильмов, OMDb прокси и синхронизация рейтингов. | Все операции над категориями, фильмами и рейтингами работают без перезапуска сервера; битые пути `NULL/Users/...` исправлены. |
| **Этап 3. Chunked Upload + Media Pipeline** | Вынести конвертацию видео и WebP в `media_pipeline.py` (Pillow + `cwebp` + PyAV); реализовать `upload_manager.py`, `admin_jobs.db`, фоновый воркер, SSE-стриминг прогресса и правки в `MaxBodySizeMiddleware` + `deploy/nginx.conf`. | Загрузка фильма 2+ ГБ с обрывом и докачкой, автоматический remux/transcode, WebP-конвертация и атомарный откат при подсунутом битом файле. |
| **Этап 4. Серии, Кино-Shorts и Диагностика** | Подключить загрузку серий (`POST /admin/movies/{pnr}/episodes`), пакетную выгрузку/remux шортсов и системную диагностику (`health`, `scan-mp4`, `audit_log`). | Полный 100% паритет с `manage_db.py`; покрытие pytest (права доступа, CSRF, откат при сбоях, path traversal, SVG XSS, chunk resume). |

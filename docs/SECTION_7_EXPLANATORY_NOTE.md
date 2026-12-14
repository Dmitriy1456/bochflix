# Пояснительная записка — Информационная система «Онлайн-кинотеатр» (Bochflix)

**Этап 7. Итоговое документирование (релиз `v1.1.7`)**  
**Авторы:** Бочкарёв Дмитрий (ИБ-125), Попов Иван (ИСБ-125)  
**Репозиторий:** `https://github.com/Dmitriy1456/bochflix`  
**PDF-версия:** `docs/Бочкарёв_Попов_Этап_7_Пояснительная_записка.pdf`  
**Связанные документы комплекта:**
- Руководство конечного пользователя: `docs/Бочкарёв_Попов_Этап_7_Руководство_пользователя.pdf` (`docs/SECTION_7_USER_GUIDE.md`)
- Руководство администратора и эксплуатация: `docs/Бочкарёв_Попов_Этап_7_Руководство_администратора.pdf` (`docs/SECTION_7_ADMIN_GUIDE.md`)

---

## 1. Введение

### 1.1. Постановка проблемы
Пользователям локальных и сетевых медиатек требуется удобный инструмент для быстрого поиска, просмотра и систематизации фильмов, сериалов и коротких ознакомительных роликов с сохранением личного контекста (избранного, истории, позиции остановки) на разных устройствах — без зависимости от закрытых коммерческих облаков и платных подписок.

### 1.2. Цель и задачи проекта
- **Основная цель:** создать адаптивную веб-информационную систему «Онлайн-кинотеатр» (**Bochflix**), объединяющую клиентский интерфейс (ПК, планшеты, смартфоны от 360 px) с серверным REST API и медиашлюзом для каталогизации, поиска, защищённого потокового просмотра видео и персональных функций зрителя.
- **Дополнительная цель:** реализовать автономную модульную рекомендательную систему без тяжёлых внешних ML-зависимостей, формирующую персонализированную выдачу по истории, избранному, жанровым предпочтениям и сигналам «Кино-shorts».

Все **42 исходных требования** (21 обязательное `М` + 21 желательное `Ж`) прослежены без потерь от аналитики до документации в итоговой таблице трассируемости (**Приложение А**): выполнено **21/21 обязательных требований (100%)** (с инфраструктурными оговорками локального стенда по SMTP и TLS) и **19 полностью + 2 частично** из 21 желательного требования.

---

## 2. Обзор аналогов и обоснование актуальности

Проведено сопоставление с пятью репрезентативными коммерческими платформами (**Netflix**, **Иви**, **Кинопоиск**, **Okko**, **FLEX**). В отличие от закрытых коммерческих сервисов с проприетарными CDN/DRM, **Bochflix** решает задачу полностью воспроизводимого **self-hosted онлайн-кинотеатра** с открытой и контролируемой архитектурой: разделением бизнес-логики API (FastAPI) и zero-copy раздачи видео (Nginx), 4 изолированными SQLite WAL БД, двухуровневой защитой веб-админ-панели Admin Studio, встроенной лентой коротких видео «Кино-shorts», публичным шерингом избранного без PII и прозрачным гибридным рекомендательным конвейером.

---

## 3. Итоговые функциональные и нефункциональные требования

- **Функциональные требования (`ФТ-01 … ФТ-36`, 15 М + 21 Ж):** авторизация BOCHFLIX ID по логину + Argon2id + HttpOnly JWT (`ФТ-01..05`), главная, каталог, пагинация и каскадный поиск с debounce 400 мс (`ФТ-06..11, 36`; комбинированные фильтры `ФТ-07` и пользовательская сортировка `ФТ-08` реализованы частично), карточки фильмов и сериалов с сезонами/сериями (`ФТ-12..14`), встроенный HTML5-плеер с Range 206, полным экраном, PiP, Ambient Mode, 2×, автосохранением каждые 10 с и порогом 90% (`ФТ-15..21, 25`), серверная библиотека («Избранное» 500, «Смотреть позже» 1000, «История», «Продолжить просмотр») и публичный шеринг **BOCHFLIX share** (`ФТ-22..24, 26..27`), гибридные рекомендации и вертикальная лента «Кино-shorts» без комментариев в v1 по `О-11` (`ФТ-28..35`). Сверх ФТ реализована веб-админ-панель **Admin Studio** (`UC-20` / `С-14` / `ADR-03`).
- **Нефункциональные требования (`НФТ-7.1 … НФТ-7.6`, 6 М):** производительность подтверждена с запасом 40–80× (`p95` каталога `49.94 мс <= 3000/2000 мс`, поиска `24.19 мс <= 2000 мс`, `TTLCache` 10 мин / 1 ч); адаптив от 360 px; устойчивость (`SQLite locked -> 503`, fallback рекомендаций, отказоустойчивый парсер категорий); безопасность (Argon2id, HttpOnly JWT, fail-closed `auth_request`, CSRF Origin, `413`/`429`, 2FA `admin.db`, шаблон `nginx.tls.conf.example`); сопровождаемость (83.3% покрытие, Ruff 0 ошибок, Forgejo CI/CD); непрерывный просмотр без повторного входа (тихий refresh `access 10 мин / refresh 3 дня`).

---

## 4. Аналитическая часть

Определены 3 роли (**Гость**, **Авторизованный пользователь**, **Администратор**), 18 функций (`Ф-01…Ф-18`), 20 прецедентов (`UC-01…UC-20`), 14 сквозных сценариев (`С-01…С-14`) и 16 проектных решений (`О-1…О-16`). Ключевые диаграммы поведения (`UCD`, `SD`, `ST 7.1 / 7.2 / 7.4`) актуализированы и включены в PDF-версию Пояснительной записки (рис. 1–3) со ссылками на полный отчёт этапов 2–3.

---

## 5. Архитектурная часть и актуализация ADR-01 … ADR-04

Выбран **модульный слоистый монолит** (FastAPI + Uvicorn ASGI) за шлюзом **Nginx** (`sendfile`, `ngx_http_mp4_module`, `auth_request /_auth_check`, кэш, rate-limit) с клиентом **Vanilla JS MPA** (10 страниц, 19 JS-модулей) и **4 изолированными БД SQLite WAL (26 таблиц)**:
- **ADR-01:** `data/cinema.db` (4 табл.), `data/users.db` (13 табл., `FK=ON`), `data/admin.db` (2 табл., `chmod 0600`, `uid_hmac`), `data/recommendations.db` (7 табл.; `cinema.db` и `users.db` читаются с `PRAGMA query_only = ON`).
- **ADR-02:** `movies.category_ids` + `backend/utils/category_parser.py` вместо M2M-таблицы `movie_categories`.
- **ADR-03:** Веб-админ-панель **Admin Studio** (`/admin/api/*`, чанковая загрузка до 16 МБ) + 2FA-повышение прав (1-часовой токен, блокировка после 3 ошибок, сброс через `scripts/manage_admin.py`).
- **ADR-04:** Основные маршруты `/api/*`, `/auth/*`, `/admin/*`, `/api/user/*`, `/api/public/*`, `/api/shorts/*`, `/api/recommendations/*` + алиасы `/api/v1/*` для каталога и рекомендаций; проверка медиа через `auth_request /_auth_check -> /auth/check`.

---

## 6. Процесс разработки

Разработка велась итеративно по **GitHub Flow** и **Conventional Commits** в 6 крупных приращениях (от `e79b547` до `68494ea` и CI/CD-релизов `v1.1.5`–`v1.1.7`). Все отклонения от исходного плана (вход по логину без SMTP, TLS в шаблоне, частичная реализация желательных `ФТ-07`/`ФТ-08`, отсутствие комментариев к шортсам в v1 и расширение веб-админ-панелью + 4 БД) документально обоснованы.

---

## 7. Тестирование и обеспечение качества

- **Unit / компонентные тесты (`pytest`):** **169 тестов PASSED** за 8.68 с; многопоточное покрытие бэкенда **83.3%** (`8 464 / 10 165` строк: `user_data/` 88.3%, `auth/` 86.0%, `recommendations/` 85.9%, `backend/` 77.2%).
- **End-to-End (`e2e/test_e2e_flows.py`):** **12/12 PASSED** за 2.00 с против живого окружения.
- **Нагрузочные тесты (`e2e/load_test.py`):** L1 каталог `614.1 RPS`, `p95 = 49.94 мс`; L2 поиск `1039.1 RPS`, `p95 = 24.19 мс`; L3 авторизованный поток с записью WAL `54.5 RPS`, `0 × 5xx`; L4 burst `/auth/login` → `429`, 70 КБ → `413`.
- **Безопасность (`НФТ-7.4`):** проверено 9 векторов атак; закрыты мутирующие маршруты `/api/*`, зафиксирована зависимость `av>=12.0.0`, подтверждена валидация `position <= duration_sec`.

---

## 8. Внедрение, CI/CD, мониторинг и поддержка

Развёрнут локальный 4-шаговый CI/CD-конвейер (**Forgejo 17.0.3 + Forgejo Runner v13.3.0**, `.forgejo/workflows/ci-cd.yml`) с двумя изолированными контурами вне Git (`~/.bochflix-deploy/`): **Staging (`:18080 -> :18000`)** и **Production (`:28080 -> :28000`)**. Единый артефакт `bochflix-<ver>.tar.gz` + `SHA-256` (строго без `e2e/`, `tests/`, `.env`, `*.db`), онлайн-бэкапы WAL, атомарные симлинки `current`/`previous`, автооткат и ручной откат за `< 2 с`. На живом Forgejo подтверждены зелёный релиз Run `#5` (`v1.1.5-7fdd3ea`), блокировка дефекта Nginx на Staging до Production в Run `#6` (`v1.1.6-24d9582`) и зелёный фикс Run `#7` (`v1.1.7-3d6acd2`). 4-слойный мониторинг (`/health`, `/metrics?format=prom`, Nginx `bochflix_obs`, `deploy/monitor.py`) подтвердил показатели Production: `p50 = 0.60 мс`, `p95 = 30.15 мс`, `5xx = 0%`, `alerts = []`.

---

## 9. Заключение, ограничения и направления развития

Поставленные цели достигнуты и подтверждены 100% заполнением итоговой 42-строчной таблицы трассируемости и 21/21 обязательными требованиями.

**Ограничения текущей версии (`v1.1.7`):** однопоточная запись SQLite и локальный in-memory кэш (1 воркер Uvicorn); локальный HTTP-стенд без публичного домена/TLS/SMTP; монолитный MP4 без адаптивного HLS/DASH и DRM; линейный перебор кандидатов в RecSys; отложенные желательные UI-фильтры (`ФТ-07/08`), блок «Похожие» на карточке и комментарии к Shorts; отсутствие Playwright-тестов в CI.

**Направления развития:** (P1) активация `nginx.tls.conf.example` + Let's Encrypt + SMTP, миграция на PostgreSQL + Redis; (P2) HLS/DASH ABR-транскодирование, комбинированные фильтры/сортировки и Android-клиент по спецификации `docs/INSTRUCTIONS_FOR_AI_ANDROID.md`; (P3) ANN-индекс в RecSys, дашборды Prometheus + Grafana и визуальные UI-тесты.

---

## Приложение А. Итоговая таблица трассируемости требований (42 строки)

| Требование | Пр. | Функция / UC и сценарии | Актуальные компоненты архитектуры | Статус | Тест / тест-кейс | Раздел документации |
| :--- | :-: | :--- | :--- | :--- | :--- | :--- |
| **ФТ-01** Вход по e-mail/логину и паролю | М | Ф-02 / UC-02 (UCD; SD 5.1; ST 7.1; С-02) | auth/router.py, security.py, cookies.py, auth-client.js, auth-modal.js | Реал. (по Login, без SMTP) | test_auth.py (login/dummy); e2e::auth_...; TC-08, TC-09 | **ПЗ разд. 3.1, 4.2, 5.4, 6.4; РП разд. 4.2** |
| **ФТ-02** Регистрация с проверкой данных | М | Ф-01 / UC-01 (UCD; AD 6.1; ST 7.1; С-01) | auth/router.py, models.py (NFKC), db.py, auth-modal.js | Реал. (по Login, без SMTP) | test_auth.py (reg/dup/NFKC); e2e::auth_...; TC-08, TC-09 | **ПЗ разд. 3.1, 4.2, 6.4; РП разд. 4.2** |
| **ФТ-03** Гостевой режим | М | Ф-03 / UC-03 (UCD; ST 7.1; С-03) | auth/dependencies.py, nginx.conf (/_auth_check), ColdStartStrategy | Реал. | e2e::catalog_..., security_guest_blocked; test_recommendations.py; TC-01, TC-02, TC-07 | **ПЗ разд. 4.1, 5.4; РП разд. 3, 4.1** |
| **ФТ-04** Отображение ошибок авторизации | М | Ф-02 / UC-02 (SD 5.1; AD 6.1; С-01, С-02) | auth/router.py, auth/models.py, auth-modal.js | Реал. | test_auth.py (validation/wrong_pw); test_backend.py; TC-09 | **ПЗ разд. 3.1, 7.3; РП разд. 4.2, 5** |
| **ФТ-05** Хранение пароля в виде хэша | М | Ф-01, Ф-02 (SD 5.1; AD 6.1; С-01) | auth/security.py (Argon2id), Users.Password, admin.db | Реал. (Argon2id) | test_auth.py (reg); test_security_resilience.py (pw len); TC-08 | **ПЗ разд. 3.2, 5.2, 7.3; РА разд. 2.2** |
| **ФТ-06** Сетка карточек каталога | М | Ф-05 / UC-05 (UCD; SD 5.3; С-05) | backend/routes/movies.py, schemas.py, catalog.html/js | Реал. | test_backend.py (catalog_categories/multi); e2e::catalog_...; TC-02 | **ПЗ разд. 3.1, 5.4; РП разд. 4.3** |
| **ФТ-07** Фильтрация каталога | Ж | Ф-05 / UC-06 (UCD; SD 5.3; С-05) | routes/movies.py (category_id/slug/tag, is_popular), catalog.js | Частично (категории/теги) | test_backend.py (multi_categories, popular_genre); комб. фильтры отложены | **ПЗ разд. 3.1, 6.4, 9.2; РП разд. 4.3** |
| **ФТ-08** Сортировка каталога | Ж | Ф-05 / UC-06 (UCD; SD 5.3; С-05) | routes/movies.py (новизна/популярность), search_engine.py, LinearRanker | Частично (базовая) | test_backend.py (popular_and_new); test_recommendations.py (ranker) | **ПЗ разд. 3.1, 6.4, 9.2; РП разд. 4.3** |
| **ФТ-09** Динамическая загрузка частями | М | Ф-05 / UC-05 (UCD; SD 5.3; С-05) | routes/movies.py (limit/offset), frontend_loader.js, catalog.js | Реал. | test_backend.py (paginated_categories/genre); test_user_data.py; TC-02 | **ПЗ разд. 3.2, 5.4, 7.2; РП разд. 4.1, 4.3** |
| **ФТ-10** Поиск по названию с задержкой | М | Ф-06 / UC-07 (UCD; SD 5.3; С-04) | backend/utils/search_engine.py, ix_movies_search_cover, header-search.js | Реал. | test_search.py (11 тестов); e2e::cascade_search; load_test L2; TC-14 | **ПЗ разд. 3.1, 4.2, 7.2; РП разд. 4.3** |
| **ФТ-11** Уведомление об отсутствии результатов | М | Ф-05, Ф-06 (SD 5.3; С-04, С-05) | routes/movies.py (/search), header-search.js, catalog.js | Реал. | e2e::cascade_search (items: []); test_search.py; TC-14 | **ПЗ разд. 3.1, 4.2; РП разд. 4.3, 5** |
| **ФТ-12** Карточка фильма | М | Ф-07 / UC-08 (UCD; С-06) | routes/movies.py (/movies/{id_or_pnr}), category_parser.py, information.html/js | Реал. | test_backend.py (information/creation); e2e::catalog_...; TC-02, TC-03 | **ПЗ разд. 3.1, 5.3; РП разд. 4.4** |
| **ФТ-13** Карточка сериала (сезоны и серии) | М | Ф-08 / UC-08 (UCD; С-07) | models.py (Episode), routes/movies.py, information.html/js | Реал. | test_backend.py (series_episodes); test_user_data.py (episode_progress); TC-04 | **ПЗ разд. 3.1, 5.3, 6.2; РП разд. 4.4** |
| **ФТ-14** Блок похожего контента | Ж | Ф-07, Ф-15 (SD 5.4; С-11) | recommendations/router.py (/similar/{id}), ItemToItemGenerator | Реал. (RecSys API/legacy) | test_recommendations.py (legacy_routes /similar, linear_ranker) | **ПЗ разд. 3.1, 5.5, 9.2; РП разд. 4.9** |
| **ФТ-15** Запуск и остановка воспроизведения | М | Ф-09 / UC-09 (SD 5.2; ST 7.3; С-06) | nginx.conf (mp4 + /_auth_check), android_instrument.py, movie.html/js | Реал. | test_backend.py (video_streaming); test_android_instrument.py; e2e; TC-01, TC-07 | **ПЗ разд. 4.2, 5.2; РП разд. 4.5** |
| **ФТ-16** Перемотка видео | Ж | Ф-09 / UC-09 (С-06 (альт.)) | nginx.conf (ngx_http_mp4_module, Range 206), remux_to_monolithic.py, movie.js | Реал. | test_backend.py (video_remux, video_streaming Range 206); TC-07 | **ПЗ разд. 5.2, 6.2; РП разд. 4.5; РА разд. 4.2** |
| **ФТ-17** Текущая позиция и длительность | М | Ф-09 / UC-09 (SD 5.2; С-06) | backend/utils/video_meta.py, movie.js, progress-tracker.js | Реал. | test_backend.py (format_duration, video_meta); test_user_data.py; TC-05 | **ПЗ разд. 5.2, 6.2; РП разд. 4.5** |
| **ФТ-18** Полноэкранный режим | Ж | Ф-09 / UC-09 (С-06 (альт.)) | front-end/JS/movie.js (Fullscreen API, клавиша F/А) | Реал. (UI movie.js) | Реализация в movie.js; ручная проверка в браузере по С-06 (см. ПЗ 7.1) | **ПЗ разд. 7.1; РП разд. 4.5** |
| **ФТ-19** Автосохранение позиции просмотра | Ж | Ф-10 / UC-10 (SD 5.2; ST 7.2; С-06) | user_data/router.py (/progress), History, Episode_History, progress-tracker.js | Реал. | test_user_data.py (progress_upsert, js_progress_tracker); e2e; TC-05, TC-06 | **ПЗ разд. 4.2, 5.3; РП разд. 4.5, 4.6** |
| **ФТ-20** Восстановление позиции просмотра | Ж | Ф-10 / UC-10 (SD 5.2; ST 7.2; С-06, С-09) | user_data/router.py (GET /progress/{id}), progress-tracker.js, movie.js | Реал. | test_user_data.py (progress_upsert, series_resume); e2e; TC-05 | **ПЗ разд. 4.2, 5.3; РП разд. 4.5, 4.6** |
| **ФТ-21** Предложение следующей серии | Ж | Ф-11 / UC-17 (AD 6.3; SD 5.2; С-07) | recommendations/service.py (next_content, О-10), movie.js (панель «Серии») | Реал. (RecSys API + UI) | test_recommendations.py (legacy /next, stage_a_users_db_sync) | **ПЗ разд. 4.2, 5.5; РП разд. 4.4, 4.5** |
| **ФТ-22** Избранное (серверное) | М | Ф-12 / UC-11 (UCD; AD 6.2; С-08) | user_data/router.py (/favorites), Users.Favorites (лимит 500), user-data.js, library.html | Реал. | test_user_data.py (favorites, limits_500_1000, js_toggles); e2e; TC-11 | **ПЗ разд. 3.1, 5.3; РП разд. 4.6** |
| **ФТ-23** История просмотров | Ж | Ф-13 / UC-12 (UCD; ST 7.2; С-09) | user_data/router.py (/history), History, library.html/js | Реал. | test_user_data.py (history_delete_single_and_clear, progress); e2e; TC-05, TC-11 | **ПЗ разд. 4.2, 5.3; РП разд. 4.6** |
| **ФТ-24** Раздел «Продолжить просмотр» | Ж | Ф-13 / UC-12 (ST 7.2; С-09) | user_data/router.py, History (finished=0), Episode_History, library.html/js | Реал. | test_user_data.py (series_resume, js_library_sections); e2e; TC-05 | **ПЗ разд. 4.2, 5.3; РП разд. 4.6** |
| **ФТ-25** Сохранение позиции (дубль ФТ-19, О-14) | Ж | Ф-10 / UC-10 (как ФТ-19; С-06) | Единая реализация с ФТ-19: user_data/router.py + progress-tracker.js | Реал. | Как ФТ-19: test_user_data.py (progress_upsert); e2e; TC-05, TC-06 | **ПЗ разд. 4.3 (О-14), 5.3; РП разд. 4.5** |
| **ФТ-26** Публикация каталога избранного по ссылке | Ж | Ф-14 / UC-13 (SD 5.5; ST 7.4; С-10) | user_data/router.py (/share*, /public/favorites/{tok}), Favorites_Link, library.js | Реал. | test_user_data.py (share_lifecycle, share_widget); e2e::public_favorites; TC-12 | **ПЗ разд. 4.2, 5.3, 7.4; РП разд. 4.7** |
| **ФТ-27** Добавление из опубликованного каталога | Ж | Ф-14 / UC-14 (SD 5.5; С-10) | user_data/router.py (POST /api/user/import), library.js (public mode) | Реал. | test_user_data.py (js_public_share_mode, import_validation); e2e; TC-11, TC-12 | **ПЗ разд. 4.2, 5.3; РП разд. 4.7** |
| **ФТ-28** Полка «Рекомендуем вам» («Для вас») | Ж | Ф-15 / UC-15 (SD 5.4; AD 6.4; С-11) | recommendations/router.py (POST /for-you, /hero-banners), Personal/HybridStrategy, frontend_loader.js | Реал. | test_recommendations.py (personal_hero_for_you, main_app_e2e); e2e; TC-15 | **ПЗ разд. 5.5; РП разд. 4.1, 4.9** |
| **ФТ-29** «Потому что вы смотрели…» | Ж | Ф-15 / UC-15 (SD 5.4; AD 6.4; С-11) | recommendations/pipeline.py (ItemToItemGenerator), strategy.py | Реал. (RecSys API/legacy) | test_recommendations.py (legacy_routes, strategy_selector) | **ПЗ разд. 5.5; РП разд. 4.9** |
| **ФТ-30** «Тренды / Популярное сейчас» для гостей | Ж | Ф-04, Ф-15 (SD 5.4; AD 6.4; С-03, С-11) | ColdStartStrategy, rec_guest_hits, TrendingGenerator, frontend_loader.js | Реал. | test_recommendations.py (guest_profile, stage_c_guest_hits); e2e; TC-15 | **ПЗ разд. 5.5; РП разд. 4.1, 4.9** |
| **ФТ-31** Блок «Похожие» (дубль ФТ-14, О-14) | Ж | Ф-07, Ф-15 (как ФТ-14; С-11) | Единая реализация с ФТ-14: recommendations/router.py (/similar/{id}) | Реал. (RecSys API/legacy) | Как ФТ-14: test_recommendations.py (legacy_routes /similar) | **ПЗ разд. 4.3 (О-14), 5.5; РП разд. 4.9** |
| **ФТ-32** Рекомендации по коротким видео | Ж | Ф-15, Ф-17 (С-11, С-12) | Shorts_Points, Movie_Points [-2,2], recommendations/hooks.py, users_sync.py | Реал. | test_recommendations.py (shorts_points_hooks); test_shorts.py (clamping); TC-16 | **ПЗ разд. 5.3, 5.5; РП разд. 4.8, 4.9** |
| **ФТ-33** Следующий фильм при прогрессе ≥ 90% | Ж | Ф-11 / UC-17 (AD 6.3; SD 5.2; С-07) | recommendations/service.py (/next), events.py (COMPLETED ≥ 90%) | Реал. (RecSys API/legacy) | test_recommendations.py (legacy /next, event_weights) | **ПЗ разд. 4.2, 5.5; РП разд. 4.5** |
| **ФТ-34** Передача событий рекомендательной системе | Ж | Ф-16 / UC-18 (SD 5.2; AD 6.2, 6.3; С-06, С-08) | recommendations/router.py (/events, /guest-hits), hooks.py, rec-tracker.js | Реал. | test_recommendations.py (ingest, stage_b_hooks, rec_tracker); e2e; TC-15 | **ПЗ разд. 5.5; РП разд. 4.9** |
| **ФТ-35** Короткие вертикальные видео (Кино-shorts) | Ж | Ф-17 / UC-16 (UCD; С-12) | user_data/shorts_router.py, shorts_db.py, Shorts, shorts.html, shorts_loader.js | Реал. (без коммент. О-11) | test_shorts.py (17 тестов); e2e::shorts_feed_...; TC-16 | **ПЗ разд. 3.1, 5.3, 6.4; РП разд. 4.8; РА разд. 3.3** |
| **ФТ-36** Главная страница с подборками | М | Ф-04 / UC-04 (UCD; AD 6.4; С-03) | routes/movies.py (/banners, /catalog/categories), index.html, frontend_loader.js | Реал. | test_backend.py (banners, hero_banner); e2e::availability, catalog; TC-01, TC-02 | **ПЗ разд. 3.1, 5.4, 6.2; РП разд. 4.1** |
| **НФТ-7.1** Производительность и кэширование | М | Ф-04..06, Ф-15 (SD 5.3, 5.4; С-03..С-05) | TTLCache (10м/1ч), Snapshot, Nginx proxy_cache + sendfile, индексы SQLite | Реал. | load_test.py (L1 p95=49.94 мс, L2 p95=24.19 мс, 0×5xx); test_recommendations.py; test_user_data.py | **ПЗ разд. 3.2, 7.2, 8.3; РА разд. 5.2** |
| **НФТ-7.2** Адаптивность и совместимость (от 360 px) | М | Ф-09 (правила) (правила в Ф-04..Ф-09) | optimize.css, mobile-nav-transitions.js, mobile_poster, faststart MP4 | Реал. | test_backend.py (responsive); test_user_data.py (mobile_nav, adaptive_banner) + ручн. 360px | **ПЗ разд. 3.2, 6.2; РП разд. 2, 4.1** |
| **НФТ-7.3** Надёжность и обработка ошибок | М | Ф-18 / UC-19 (AD 6.5; ST 7.3; С-13) | SQLite locked→503, category_parser.py, _fallback_trending, error.html, rate-limit.html | Реал. | test_security_resilience.py (503, retries); test_recommendations.py (fallback); test_backend.py; TC-03, TC-20 | **ПЗ разд. 3.2, 7.3, 8.4; РП разд. 5; РА разд. 5.3** |
| **НФТ-7.4** Безопасность | М | Ф-01, Ф-02 (SD 5.1; ST 7.1; С-01, С-02, С-14) | Argon2id, JWT+HttpOnly, CSRF Origin, RateLimiter, MaxBodySize, admin.db 2FA, nginx.tls.conf.example | Реал. (TLS в шаблоне) | test_auth.py (17), test_admin_auth.py (8), test_security_resilience.py (9), e2e::security_* (4), L4; TC-07,13,17..20 | **ПЗ разд. 3.2, 5.6, 7.3, 8.2; РП разд. 4.10; РА разд. 2, 6** |
| **НФТ-7.5** Архитектура и сопровождаемость | М | не повед. (—) | 4 изолированные БД (ADR-01), модульный монолит, Git, Ruff, 169 unit + 12 E2E, CI/CD Forgejo | Реал. | test_recommendations.py (readonly_catalog); 169 unit (83.3% cov) + 12 E2E; ruff check . (0 err) | **ПЗ разд. 5.1..5.6, 6.1, 7.1, 8.1; РА разд. 1, 5** |
| **НФТ-7.6** Условия эксплуатации (просмотр без повторного входа, О-13) | М | Ф-02, Ф-10, Ф-18 (ST 7.1; С-06 (искл.); О-13) | JWT access 10м + refresh 3д (grace 10с), auth-client.js (тихий refresh + cross-tab logout) | Реал. | test_auth.py (rotation_grace_reuse); test_security_resilience.py (js_retries); e2e::auth; TC-08, TC-10 | **ПЗ разд. 3.2, 4.2, 5.2; РП разд. 4.5, 5** |

---

## Приложение Б. Реестр материалов этапов 1–7

- **Этап 1:** `docs/Дизан_Д_3_(02.10.26).pdf`
- **Этапы 2–3:** `docs/Попов_Бочкарёв_Этап_3_Архитектура.pdf`
- **Этап 4:** `docs/Бочкарёв_Попов_Этап_4_Разработка.pdf`, `docs/SECTION_4_DEVELOPMENT_REPORT.md`
- **Этап 5:** `docs/Бочкарёв_Попов_Этап_5_Тестирование.pdf`, `docs/SECTION_5_TESTING_REPORT.md`
- **Этап 6:** `docs/Бочкарёв_Попов_Этап_6_Внедрение.pdf`, `docs/SECTION_6_DEPLOYMENT_REPORT.md`, `docs/CI_CD_GUIDE_SIMPLE.md`
- **Тех. спецификации:** `docs/RECOMMENDATIONS_ARCHITECTURE_REPORT.md`, `docs/PROFILE_AND_ADMIN_BACKEND_REPORT.md`, `docs/Bochflix_Auth_JWT_Textbook.pdf`, `docs/Bochflix_Recommendations_Textbook.pdf`, `docs/INSTRUCTIONS_FOR_AI_ANDROID.md`
- **Этап 7:** `docs/Бочкарёв_Попов_Этап_7_Пояснительная_записка.pdf`, `docs/Бочкарёв_Попов_Этап_7_Руководство_пользователя.pdf`, `docs/Бочкарёв_Попов_Этап_7_Руководство_администратора.pdf` (и исходники `docs/SECTION_7_*.md`)

---

## Приложение В. Журнал использования LLM за этап 7

| № | Задача / запрос к LLM | Полученный результат | Что принято, переработано или уточнено самостоятельно и почему |
| :-: | :--- | :--- | :--- |
| 1 | Сводный аудит материалов этапов 1–6 и сверка с кодовой базой (`auth/config.py`, `front-end/`, `data/cinema.db`) | Единая карта фактических метрик, уточнение TTL (`10 мин / 3 дня`), точный подсчёт 42 требований (`21 М + 21 Ж`) | Принято и перепроверено программно по реальным файлам репозитория для исключения противоречий с кодом |
| 2 | Написание связной Пояснительной записки (9 разделов), анализ 5 аналогов, честные ограничения и завершение 42-строчной трассируемости столбцом «Раздел документации» | Текст Пояснительной записки, 6 SVG-диаграмм и заполненная 42-строчная матрица (Приложение А) | Переработано в целостное изложение без копипаста прошлых этапов; проверены ссылки во введении/заключении и номера разделов по всем 42 строкам |
| 3 | Снятие актуальных скриншотов живого интерфейса Bochflix (ПК, мобильный 390 px, поиск, сериал, плеер, библиотека, шортсы, профиль, Admin Studio) с бэкапом/восстановлением `data/` | Скрипты CDP и 11 актуальных скриншотов `screenshots/stage7_*.png` без изменения БД проекта | После тестового прогона исправлены URL healthcheck и поле `admin_password`, все кадры проверены визуально, пустой кадр удалён |
| 4 | Подготовка отдельного User Guide (простым языком) и отдельного Руководства администратора | Документы `SECTION_7_USER_GUIDE.md`, `SECTION_7_ADMIN_GUIDE.md` и их PDF-версии с иллюстрациями и таблицами ошибок | Из User Guide исключён технический жаргон (оставлены реальные кнопки и горячие клавиши из `movie.js`/`shorts_loader.js`), эксплуатация вынесена в отдельный документ |
| 5 | Вёрстка трёх итоговых PDF через Headless Chrome CDP и постраничная визуальная проверка | 3 PDF-документа в едином стиле с динамической нумерацией страниц | Проверены визуально постранично (переносы таблиц, SVG-диаграммы, читаемость и качество скриншотов) |

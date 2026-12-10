# Модуль рекомендаций Bochflix (`recommendations/`)

Изолированный корневой пакет (рядом с `auth/` и `user_data/`). Работает со **своей отдельной SQLite БД** `data/recommendations.db`; `data/cinema.db` и `data/users.db` открываются **строго read-only** (`PRAGMA query_only = ON`).

## Подключение к FastAPI (когда будет готово к включению)

```python
from recommendations import setup_recommendations
setup_recommendations(app)
```

Регистрирует роуты на `/api/recommendations/*` и `/api/v1/recommendations/*` и оборачивает `lifespan`: после `init_db()` создаёт таблицы в `data/recommendations.db` и запускает фоновый планировщик (`REC_SCHEDULER_ENABLED=0` отключает).

## Эндпоинты

### Целевые (включены по умолчанию)
| Метод | Путь | Назначение |
|---|---|---|
| `POST` | `/recommendations/hero-banners` | `ids` / `pnrs` фильмов для Hero Banner (`is_hero_banner = True`). Гость — единый общий профиль, авторизованный — персонально. |
| `POST` | `/recommendations/for-you` | `ids` / `pnrs` для секции **«Для вас»** (для гостя — **«Новое и популярное»** из единого профиля `guest`). |
| `POST` | `/recommendations/events` | События авторизованного пользователя (JWT cookie / Bearer + CSRF `Origin`). |
| `POST` | `/recommendations/guest-hits` | Этап C: строго анонимные дневные счётчики интереса гостей (`TRAILER_VIEW`, `DETAIL_VIEW`, `BANNER_CLICK`, без PII/IP/cookie). |

Raw `UID` пользователя в ответах **не возвращается** — только `profile_type: "guest" | "user"`.

### Админские (роль `Admin` из `auth.dependencies.require_admin` либо `X-Admin-Token` при заданном `REC_ADMIN_TOKEN`)
| Метод | Путь | Назначение |
|---|---|---|
| `POST` | `/recommendations/admin/refresh` | Принудительный пересчёт матрицы и кэша |
| `POST` | `/recommendations/admin/sync-users` | Этап A: read-only импорт из `data/users.db` |
| `POST` / `DELETE` | `/recommendations/admin/synthetic[/seed]` | Создать / удалить синтетических пользователей (`synth_*`) |
| `GET` | `/recommendations/admin/matrix`, `/admin/profile/{user_id}` | Матрица интересов `[user_id, жанры…]`, профиль и соседи |

Legacy-ручки (`/personal`, `/trending`, `/similar/{id}`, `/next`) отключены по умолчанию и включаются флагом `expose_legacy_routes=True`.

## Веса событий (`REC_WEIGHT_<EVENT>`)

| Событие | Вес | Учёт в `StrategySelector` |
|---|---|---|
| `FAVORITE_ADDED` | `+3.0` | Да |
| `COMPLETED` (≥ 90 %) | `+2.0` | Да |
| `WATCH_LATER_ADDED` | `+2.0` | Да |
| `SHORT_SAVED` | `+2.0` | Да |
| `ACTIVE_VIEW` | `+1.0` | Да |
| `TRAILER_VIEW` | `+0.5` | Нет (мягкий сигнал) |
| `DETAIL_VIEW` | `+0.3` | Нет (мягкий сигнал) |
| `BANNER_CLICK` | `+0.2` | Нет (мягкий сигнал) |
| `EARLY_EXIT` | `-1.0` | Нет (пол жанра `0.0`) |
| `WATCH_LATER_REMOVED` | `-1.0` | Нет (пол жанра `0.0`) |
| `FAVORITE_REMOVED` | `-1.5` | Нет (пол жанра `0.0`) |

## Три этапа отслеживания пользователей

- **Этап A (`recommendations/users_sync.py`)**: read-only идемпотентная синхронизация из `data/users.db` (`Favorites_Link`, `Watch_Later`, `History`, `Episode_History`). Для сериалов `COMPLETED` ставится только после просмотра всех серий из `episodes`.
- **Этап B (`recommendations/hooks.py`)**: неблокирующие sync/async-хуки (`emit_favorite_added`, `emit_favorite_removed`, `emit_watch_later_added`, `emit_watch_later_removed`, `emit_progress_saved`, `emit_early_exit`) для подключения в `user_data/router.py`. Отключаются `REC_HOOKS_ENABLED=0`.
- **Этап C (`front-end/JS/rec-tracker.js` + `rec_guest_hits`)**: автономный клиентский трекер `window.BochflixRecTracker` (уважает `BochflixCookieBanner.hasConsent()`, дедупликация в `sessionStorage`): `EARLY_EXIT` на закрытии плеера (`keepalive` / `sendBeacon`), `DETAIL_VIEW` (≥ 5с), `TRAILER_VIEW` (≥ 10с), `BANNER_CLICK`, и анонимные хиты гостей в `POST /api/recommendations/guest-hits`.

## CLI (из корня проекта)

```bash
python -m recommendations init
python -m recommendations sync-users
python -m recommendations seed --users 50
python -m recommendations refresh
python -m recommendations matrix --csv matrix.csv
python -m recommendations demo
python -m recommendations clear
```

## Таблицы в `data/recommendations.db`

`rec_events`, `user_genre_interests`, `rec_user_item_scores`, `rec_user_state`, `rec_content_meta`, `rec_item_stats`, `rec_guest_hits`.
- `user_id` — `TEXT` (совместим с UUID из `Users.UID`); синтетики имеют префикс `synth_` (`synth_000001`..).
- Год выпуска читается напрямую из `movies.year` (обновляется из OMDb), fallback — `rec_content_meta.added_at`.
- Форматные категории (`movies`, `series`, `error_category`) исключаются из жанровых векторов (`REC_IGNORED_GENRE_SLUGS`).
- Просмотренные фильмы в `hero-banners` и `for-you` не удаляются, а получают мягкий штраф `watched_penalty = 0.3`.

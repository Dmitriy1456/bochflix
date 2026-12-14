# Раздел 6. Внедрение и поддержка — CI/CD, контуры Staging/Production, мониторинг, откат и эксплуатация

**Студенты:** Бочкарёв Дмитрий (ИБ-125), Попов Иван (ИСБ-125)  
**Проект:** «Онлайн-кинотеатр» (программная реализация **Bochflix**)

Документ фиксирует результаты этапа 6 («Внедрение и поддержка»): настроенный локальный инструмент CI/CD (**Forgejo 17.0.3 + Forgejo Runner v13.3.0**), полностью автоматизированный 4-шаговый конвейер доставки (сборка и unit-тесты → выкладка на Staging → E2E и нагрузочные тесты на Staging → автоматическая доставка того же артефакта в Production), два изолированных контура (`Staging` и `Production`) с раздельными базами данных, секретами и логами, реальные скриншоты успешного и остановленного до Production прогонов, процедуры релиза, миграции и отката БД, систему мониторинга (метрики задержек `p50/p95`, доля ошибок `5xx`, Prometheus-экспорт, Nginx timing-логи), регламент поддержки на конкретном примере дефекта и журнал использования LLM.

---

## 1. Архитектура CI/CD-конвейера и контуров развёртывания

### 1.1. Состав и версии используемых технологий

| Компонент | Инструмент / версия | Назначение в контуре внедрения и поддержки |
| :--- | :--- | :--- |
| **CI/CD-платформа** | **Forgejo 17.0.3** (локальный сервер `http://127.0.0.1:3000`) | Хранение Git-репозитория `bochflix-ci/bochflix`, веб-интерфейс Actions, триггер пайплайна по `git push` в ветку `main` |
| **Исполнитель (Runner)** | **Forgejo Runner v13.3.0** (`bochflix-mac-runner`, `host` executor) | Автоматическое выполнение джобов `.forgejo/workflows/ci-cd.yml` без зависимости от облачных сервисов и Docker |
| **Конфигурация пайплайна** | `.forgejo/workflows/ci-cd.yml` (YAML, GitHub/Forgejo Actions) | Декларативное описание 4 последовательных стадий (`needs:`) и передачи имени версионированного артефакта |
| **Среда исполнения приложения** | Python 3.12+ / 3.14 (изолированные `venv`), FastAPI, Uvicorn | Исполнение бэкенда в независимых виртуальных окружениях для Staging (`:18000`) и Production (`:28000`) |
| **Веб-сервер / Reverse Proxy** | **Nginx** (отдельные master-процессы и конфиги на контур) | Раздача статики, Range-стриминг видео, `auth_request`, rate-limiting, проксирование `/health` и `/metrics`, структурированные timing-логи |
| **Базы данных и миграции** | **SQLite 3 (WAL mode)** — 4 изолированные БД на контур | `cinema.db`, `users.db`, `admin.db`, `recommendations.db`; онлайн-бэкап через `sqlite3.Connection.backup()` перед миграциями |
| **Линтинг и тестирование** | **Ruff**, **Pytest**, **httpx**, `e2e/test_e2e_flows.py`, `e2e/load_test.py` | Статический анализ, 169 unit-тестов (168 passed / 1 skipped в чистом CI), 12 E2E-тестов и 4 нагрузочных сценария |
| **Упаковка и деплой** | `deploy/package_release.py`, `deploy/init_environments.py`, `deploy/deploy_env.py`, `deploy/rollback_env.py`, `Dockerfile` | Воспроизводимый артефакт `bochflix-<ver>.tar.gz` + `SHA-256` (без `e2e/` и `tests/`), атомарное переключение симлинков `current`/`previous`, автооткат |
| **Наблюдаемость и мониторинг** | `backend/utils/metrics.py` (`/health`, `/metrics`, `?format=prom`), `deploy/monitor.py`, Nginx `bochflix_obs` | Контроль доступности, `db_ok`, числа запросов, доли `4xx/5xx`, скользящих задержек `p50/p95/max`, запись JSONL-телеметрии и алертов |

### 1.2. Четыре автоматических шага конвейера (`.forgejo/workflows/ci-cd.yml`)

Конвейер запускается **автоматически при каждом `git push` в ветку `main`** без ручного вмешательства на всём пути от коммита до Production:

| Шаг | Имя джоба в Forgejo | Зависимости (`needs`) | Что выполняется | Условие перехода дальше |
| :---: | :--- | :--- | :--- | :--- |
| **1** | `1. Build, Lint & Unit Tests` (`build-and-unit`) | — | Клонирование коммита, синхронизация CI `venv` по SHA-256 `requirements.txt`, `ruff check .`, запуск unit-тестов `pytest -q` с изолированными временными БД и эфемерными ключами (без поднятого сервера), сборка версионированного артефакта `bochflix-v1.1.<run>-<sha>.tar.gz` + `.sha256` + `.release.json` (строго без `e2e/` и `tests/`). | 0 ошибок Ruff, 0 падений unit-тестов, собран и подписан SHA-256 релизный архив |
| **2** | `2. Deploy to Staging` (`deploy-staging`) | `build-and-unit` | Проверка `SHA-256` артефакта, распаковка в `~/.bochflix-deploy/staging/releases/<ver>/`, синхронизация Staging `venv`, онлайн-бэкап SQLite WAL, идемпотентные миграции 4 БД, генерация и `nginx -t` конфига Staging, переключение симлинка `current` (сохраняя `previous`), перезапуск Uvicorn `:18000` + Nginx `:18080`, проверка `/health`. | `/health` на `:18080` вернул `status=ok`, `env=staging`, `version=<ver>`, `db_ok=true` (иначе автооткат) |
| **3** | `3. E2E & Load Tests on Staging` (`e2e-staging`) | `build-and-unit`, `deploy-staging` | Отдельное получение набора `e2e/` из репозитория (в поставляемом артефакте его нет), запуск `pytest e2e/ -v` и `python e2e/load_test.py` против живого контура `BOCHFLIX_BASE_URL=http://127.0.0.1:18080`. | Все 12 E2E-тестов `PASSED` и все 4 нагрузочных сценария без `5xx` и в рамках порогов `НФТ-7.1` |
| **4** | `4. Deploy to Production` (`deploy-production`) | `build-and-unit`, `deploy-staging`, `e2e-staging` | **Автоматическое (без ручного подтверждения)** продвижение **того же самого** проверенного артефакта `bochflix-<ver>.tar.gz` с повторной проверкой `SHA-256`, WAL-бэкапом Production БД, миграциями, переключением `current`/`previous`, перезапуском Uvicorn `:28000` + Nginx `:28080` и пострелизной проверкой `deploy/monitor.py`. | `/health` на `:28080` подтвердил `<ver>` и `deploy/monitor.py` вернул код `0` (оба контура `up: true`, 0 алертов) |

### 1.3. Изоляция контуров Staging и Production и управление секретами

Оба контура разворачиваются **вне Git-репозитория** в каталоге `~/.bochflix-deploy/` (создаётся скриптом `deploy/init_environments.py`) и полностью изолированы друг от друга по портам, процессам, базам данных, конфигурациям, секретам, кэшам Nginx и журналам:

| Параметр изоляции | Контур **Staging** | Контур **Production** |
| :--- | :--- | :--- |
| Корневая директория | `~/.bochflix-deploy/staging/` | `~/.bochflix-deploy/production/` |
| Внешний порт Nginx / внутренний Uvicorn | `http://127.0.0.1:18080` → `127.0.0.1:18000` | `http://127.0.0.1:28080` → `127.0.0.1:28000` |
| Базы данных (4 SQLite WAL) | `staging/data/{cinema,users,admin,recommendations}.db` | `production/data/{cinema,users,admin,recommendations}.db` |
| Файл конфигурации и секретов | `staging/.env` (`chmod 0600`, вне Git) | `production/.env` (`chmod 0600`, вне Git) |
| Секреты JWT / Admin / Pepper | Уникальные криптографические ключи Staging (`secrets.token_urlsafe`) | Независимые криптографические ключи Production |
| Релизы и атомарные симлинки | `staging/releases/<ver>/`, `current`, `previous` | `production/releases/<ver>/`, `current`, `previous` |
| Бэкапы БД и логи | `staging/backups/<ts>_<ver>/`, `staging/logs/*.log` | `production/backups/<ts>_<ver>/`, `production/logs/*.log` |
| Конфиг и PID-файлы Nginx/Uvicorn | `staging/run/{nginx.master.conf,site.conf,*.pid}` | `production/run/{nginx.master.conf,site.conf,*.pid}` |

> **Безопасность секретов:** Ни один реальный `.env`-файл, ключ подписи JWT (`JWT_SECRET_KEY`, `ADMIN_JWT_SECRET_KEY`, `ADMIN_UID_PEPPER`, `REC_ADMIN_TOKEN`) и API-токен Forgejo (`~/.bochflix-deploy/forgejo_ci_creds.env`, `chmod 0600`) не хранится в Git-репозитории (`.env` и `*.db` исключены через `.gitignore`, `.dockerignore` и `deploy/package_release.py`). В шаге 1 CI генерируются одноразовые эфемерные ключи в памяти на время прогона unit-тестов.

---

## 2. Практическая демонстрация работы CI/CD (скриншоты реальных прогонов)

На локальном сервере **Forgejo 17.0.3** (`http://127.0.0.1:3000/bochflix-ci/bochflix/actions`) проведена полная серия реальных прогонов пайплайна по событию `git push`:

### 2.1. Успешный 4-шаговый прогон до Production (Run #5, релиз `v1.1.5-7fdd3ea`)

После устранения стартовых проблем чистого CI-окружения (прогоны `#1…#4`) коммит `7fdd3ea2ee` прошёл все 4 этапа автоматически за **61 секунду** (`10s` → `14s` → `24s` → `13s`), доставив проверенный артефакт `bochflix-v1.1.5-7fdd3ea.tar.gz` сначала на Staging (`:18080`), а после успешных E2E и нагрузочных тестов — в Production (`:28080`):

![Успешный 4-шаговый прогон CI/CD в Forgejo 17.0.3 до Production](../screenshots/stage6_pipeline_success.png)

*Рис. 1. Веб-интерфейс Forgejo 17.0.3 (Actions): все 4 этапа прогона `#5` (`7fdd3ea2ee`) завершены успешно; на правой панели показаны шаги автоматического продвижения артефакта в Production (`:28080`) и пострелизного мониторинга.*

### 2.2. Остановка конвейера на ошибке до Production (Run #6, релиз `v1.1.6-24d9582`)

Для проверки защитного барьера Staging в коммите `24d95826f0` внесена реалистичная регрессия шлюза Nginx (`deploy/nginx.conf`: редирект корня `/` изменён с `/HTML/index.html` на несуществующий `/HTML/home.html`). Такой дефект не ловится статическим синтаксисом (`nginx -t` корректен), не ломает `/health` и проходит все 169 unit-тестов (FastAPI не обслуживает редирект корня Nginx).

Результат прогона `#6`:
- **Шаг 1 (`1. Build, Lint & Unit Tests`):** ✅ `SUCCESS` (11s) — собран артефакт `v1.1.6-24d9582`.
- **Шаг 2 (`2. Deploy to Staging`):** ✅ `SUCCESS` (2s) — релиз `v1.1.6-24d9582` выложен на Staging (`:18080`).
- **Шаг 3 (`3. E2E & Load Tests on Staging`):** ❌ `FAILURE` (3s) — E2E-фикстура `is_nginx_proxy` (`e2e/conftest.py:79`) обнаружила нарушение контракта редиректа `/ -> /HTML/index.html`, и тест `test_e2e_auth_registration_login_refresh_and_logout_all` (`e2e/test_e2e_flows.py:160`) упал с `AssertionError: assert 404 == 200` (`1 failed, 11 passed in 2.31s`).
- **Шаг 4 (`4. Deploy to Production`):** ⊘ `SKIPPED` (0s) — **доставка в Production автоматически заблокирована!**

Проверка живых контуров сразу после остановки прогона `#6` подтвердила полную защиту Production:

```json
// GET http://127.0.0.1:18080/health  (Staging принял дефектную версию для проверки)
{"status":"ok","env":"staging","version":"v1.1.6-24d9582","db_ok":true,"uptime_sec":8.8}

// GET http://127.0.0.1:28080/health  (Production НЕ ЗАТРОНУТ и продолжает работать на стабильной v1.1.5!)
{"status":"ok","env":"production","version":"v1.1.5-7fdd3ea","db_ok":true,"uptime_sec":93.6}
```

![Остановка CI/CD-конвейера на E2E-тестах Staging до Production](../screenshots/stage6_pipeline_failed_before_prod.png)

*Рис. 2. Веб-интерфейс Forgejo 17.0.3 (Actions): прогон `#6` (`24d95826f0`) прошёл сборку и выкладку на Staging, остановлен на шаге `3. E2E & Load Tests on Staging`; шаг `4. Deploy to Production` пропущен (`0s`).*

### 2.3. Полная история прогонов CI/CD (онбординг → релиз → блокировка → исправление)

После отката Staging на `v1.1.5-7fdd3ea` и пуша исправляющего коммита `3d6acd2f64` (`fix(nginx): restore root redirect to /HTML/index.html after E2E failure`) прогон `#7` прошёл все 4 этапа за **43 секунды** и доставил исправленный релиз `v1.1.7-3d6acd2` в оба контура:

![История прогонов Forgejo Actions: отладка CI, зелёный релиз #5, блок #6, фикс #7](../screenshots/stage6_actions_history.png)

*Рис. 3. История запусков рабочего потока `ci-cd.yml` в Forgejo 17.0.3: `#1…#4` — реальные дефекты чистого CI (отсутствующая зависимость `av` в `requirements.txt`, эфемерные ключи, изоляция БД), `#5` — первый зелёный релиз `v1.1.5-7fdd3ea`, `#6` — блокировка регрессии на Staging, `#7` — зелёная доставка исправления `v1.1.7-3d6acd2` в Production.*

---

## 3. Инструкция по локальному запуску CI/CD и обоих контуров

Все компоненты (Forgejo, Forgejo Runner, Staging, Production, мониторинг) поднимаются воспроизводимо локально одной командой без Docker и облачных аккаунтов:

```bash
# 1. Инициализировать и запустить Forgejo (:3000), Runner (host) и .env контуров
./deploy/setup_local_ci.sh start

# 2. Проверить статус Forgejo, Runner и обоих контуров (Staging :18080, Production :28080)
./deploy/setup_local_ci.sh status

# 3. Запустить конвейер вручную через git push в локальный Forgejo
#    (учётные данные лежат вне репозитория в ~/.bochflix-deploy/forgejo_ci_creds.env)
source ~/.bochflix-deploy/forgejo_ci_creds.env
git remote add forgejo "http://${FORGEJO_USER}:${FORGEJO_TOKEN}@127.0.0.1:3000/${FORGEJO_USER}/bochflix.git"
git push forgejo main

# 4. Открыть веб-интерфейс CI/CD в браузере
open http://127.0.0.1:3000/bochflix-ci/bochflix/actions

# 5. Разовый ручной прогон мониторинга и проверка метрик Prometheus
.venv/bin/python deploy/monitor.py
curl -s http://127.0.0.1:28080/health
curl -s "http://127.0.0.1:28080/metrics?format=prom"

# 6. Откат контура на предыдущую стабильную версию (или на конкретную версию --to)
.venv/bin/python deploy/rollback_env.py staging
.venv/bin/python deploy/rollback_env.py production --to v1.1.5-7fdd3ea

# 7. Корректная остановка всех локальных сервисов CI/CD и обоих контуров
./deploy/setup_local_ci.sh stop
```

> **Воспроизводимая контейнеризация (опционально):** для переноса на сервер с Docker/OCI в корне репозитория также подготовлены `Dockerfile` (базовый образ `python:3.12-slim`, встроенный `HEALTHCHECK` на `/health`, удаление `auth/tests`) и `.dockerignore` (исключающий `e2e/`, `tests/`, `.env`, `data/`, `docs/`, `screenshots/`).

---

## 4. Процедуры релиза, миграции БД и отката

### 4.1. Процедура сборки и релиза

1. **Единый неизменяемый артефакт (Build Once, Deploy Everywhere):** скрипт `deploy/package_release.py` формирует архив `bochflix-<version>.tar.gz` (203 файла, ~2.3 МБ), файл контрольной суммы `.sha256` и манифест `.release.json` в `~/.bochflix-deploy/artifacts/`. В коде упаковки стоят жёсткие `assert`-проверки, гарантирующие, что `e2e/`, `tests/`, `.env` и `*.db` **никогда** не попадают в поставляемый артефакт.
2. **Контроль целостности:** при деплое как в Staging, так и в Production скрипт `deploy/deploy_env.py` сверяет фактический `SHA-256` архива с `.sha256` (для релиза `v1.1.7-3d6acd2` — `456caedf70f1e71c18b5f4b552df768a11c82960df5df50987e46db65681d632`).
3. **Изоляция зависимостей:** виртуальное окружение контура (`<env>/venv`) обновляется только при изменении `SHA-256` файла `requirements.txt` (кэш-маркер `.requirements.sha256`), ускоряя повторный деплой с ~14 с до **2 секунд**.
4. **Атомарное переключение и автооткат:** релиз распаковывается в `<env>/releases/<version>/`, предыдущая цель симлинка `current` сохраняется в `previous`, после чего выполняется переключение `current -> releases/<version>`, проверка конфигурации `nginx -t`, перезапуск Uvicorn и Nginx и строгий `/health`-контроль (проверяются `status == "ok"`, `db_ok == true`, совпадение `env` и `version`). Если `/health` не отвечает за 20 с, `deploy_env.py` **автоматически откатывает** симлинк `current` обратно на `previous` и перезапускает прежний релиз.

### 4.2. Процедура миграции баз данных без потери данных

Bochflix использует 4 раздельные SQLite-базы в режиме `WAL` (`cinema.db`, `users.db`, `admin.db`, `recommendations.db`). Перед каждым применением миграций `deploy/deploy_env.py`:
1. Выполняет **консистентный онлайн-бэкап** всех существующих `.db`-файлов контура через нативный API `sqlite3.Connection.backup()` (безопасен при активном `WAL`, не требует остановки чтения) в директорию `~/.bochflix-deploy/<env>/backups/<YYYYMMDDTHHMMSSZ>_<version>/` (например, `20261212T224310Z_v1.1.5-7fdd3ea`, `20261212T224600Z_v1.1.7-3d6acd2`).
2. Запускает идемпотентную инициализацию и миграции схем (`init_db()`, `init_auth_db()`, `init_admin_db()`, `get_service().ensure_schema()`), которые добавляют новые таблицы, колонки и покрывающие индексы через `CREATE TABLE IF NOT EXISTS` / `ALTER TABLE ... ADD COLUMN` без удаления и перезаписи пользовательских данных.
3. При несовместимой схеме или сбое миграции деплой немедленно прерывается **до переключения симлинка `current`**, а при необходимости файлы БД восстанавливаются копированием из каталога последнего бэкапа `backups/<ts>_<ver>/`.

### 4.3. Процедура отката и реальный вывод демонстрации

Откат любого контура выполняется одной командой `deploy/rollback_env.py <staging|production> [--to <version>]`, которая переключает `current` на `previous` (или указанную версию в `releases/`), перезапускает Uvicorn и Nginx и валидирует `/health`.

**Фактический вывод практического отката Staging после обнаружения дефекта в Run #6 (`v1.1.6-24d9582` → `v1.1.5-7fdd3ea`):**

```text
$ ~/.bochflix-deploy/ci-venv/bin/python deploy/rollback_env.py staging
[=] Зависимости venv актуальны (SHA-256 requirements.txt совпадает).
[*] Остановлен Nginx (staging) (PID 77778)
[*] Остановлен Uvicorn (staging) (PID 77774)
nginx: the configuration file ~/.bochflix-deploy/staging/run/nginx.master.conf syntax is ok
nginx: configuration file ~/.bochflix-deploy/staging/run/nginx.master.conf test is successful
[+] Запущен контур staging: Nginx :18080 -> Uvicorn :18000
[ROLLBACK OK] Контур staging откачен на версию v1.1.5-7fdd3ea:
  {"status": "ok", "env": "staging", "version": "v1.1.5-7fdd3ea", "db_ok": true, "uptime_sec": 0.5}

$ curl -sI http://127.0.0.1:18080/ | grep -iE "^HTTP|^location"
HTTP/1.1 302 Moved Temporarily
Location: http://127.0.0.1:18080/HTML/index.html
```

Время полного отката составило **< 2 секунд** с немедленным восстановлением корректного редиректа `/ -> /HTML/index.html`.

---

## 5. Мониторинг, сбор метрик и действия при сбоях

Система наблюдаемости Bochflix выходит за рамки базовой проверки `/health` и включает четыре взаимодополняющих слоя:

1. **Эндпоинт состояния `GET /health`:** проверяет готовность процесса FastAPI, подключение к SQLite (`SELECT 1`, поле `db_ok`), активный контур (`env`), точную версию релиза (`version` из файла `RELEASE_VERSION`) и время работы (`uptime_sec`).
2. **Эндпоинт метрик `GET /metrics` и `GET /metrics?format=prom` (`backend/utils/metrics.py`):** ASGI-middleware `MetricsMiddleware` потокобезопасно собирает счётчик всех HTTP-запросов, распределение по кодам статуса (`4xx`, `5xx`), долю ошибок `error_rate_5xx_pct` и скользящие перцентили времени отклика (`p50`, `p95`, `max` на окне из последних 2000 запросов). Поддерживается выдача в JSON и в стандартном формате **Prometheus exposition format** (готово для подключения Prometheus + Grafana).
3. **Структурированные логи Nginx (`log_format bochflix_obs`):** каждый запрос в `<env>/logs/nginx_access.log` фиксирует контур, статус, общее время обработки и время ответа бэкенда (`env=production rt=0.001 urt=0.001`), а ошибки бэкенда пишутся в `<env>/logs/uvicorn.log` и `<env>/logs/nginx_error.log`.
4. **Активный пробер `deploy/monitor.py`:** опрашивает `/health` и `/metrics` обоих контуров, записывает временной ряд в `~/.bochflix-deploy/monitoring/metrics.jsonl`, автоматически вызывается на шаге 4 пайплайна и формирует алерты при нарушении порогов: `CONTOUR_DOWN`, `HEALTH_DEGRADED`, `HIGH_P95_LATENCY>500ms`, `HIGH_5XX_RATE>1.0%`.

### 5.1. Фактические метрики контуров после релиза `v1.1.7-3d6acd2`

| Метрика | Staging (`:18080`, после 12 E2E + 4 load) | Production (`:28080`, пострелизная проверка) | Порог алерта / SLA |
| :--- | :---: | :---: | :---: |
| Доступность (`up` / `db_ok`) | `true` / `true` | `true` / `true` | `false` → `CONTOUR_DOWN` / `HEALTH_DEGRADED` |
| Активная версия (`version`) | `v1.1.7-3d6acd2` | `v1.1.7-3d6acd2` | Расхождение после деплоя = инцидент |
| Время пробы `/health` (`health_probe_ms`) | **4.90 мс** | **1.08 мс** | < 1000 мс |
| Обработано запросов (`requests_total`) | **210** | **3** | Рост счётчика подтверждает трафик |
| Ошибки `5xx` (`errors_5xx` / доля) | **0** (`0.0%`) | **0** (`0.0%`) | `> 1.0%` → `HIGH_5XX_RATE` |
| Медианная задержка (`latency_p50_ms`) | **1.51 мс** | **0.60 мс** | ≤ 200 мс |
| 95-й перцентиль (`latency_p95_ms`) | **31.20 мс** | **30.15 мс** | `> 500 мс` → `HIGH_P95_LATENCY` (НФТ-7.1 ≤ 2000 мс) |
| Максимальная задержка (`latency_max_ms`) | **129.32 мс** | **33.43 мс** | НФТ-7.1 ≤ 3000 мс |
| Активные алерты (`alerts`) | `[]` (нет) | `[]` (нет) | Любой алерт → немедленный разбор |

**Пример экспорта Prometheus (`GET http://127.0.0.1:28080/metrics?format=prom`) и лога Nginx:**

```text
bochflix_uptime_seconds{env="production",version="v1.1.7-3d6acd2"} 0.4
bochflix_http_requests_total{env="production",version="v1.1.7-3d6acd2"} 3
bochflix_http_errors_5xx_total{env="production",version="v1.1.7-3d6acd2"} 0
bochflix_http_latency_p50_ms{env="production",version="v1.1.7-3d6acd2"} 0.6
bochflix_http_latency_p95_ms{env="production",version="v1.1.7-3d6acd2"} 30.15

# ~/.bochflix-deploy/production/logs/nginx_access.log
127.0.0.1 [13/Dec/2026:01:46:02 +0300] "GET /health HTTP/1.1" 200 91 env=production rt=0.001 urt=0.001
127.0.0.1 [13/Dec/2026:01:46:02 +0300] "GET /metrics?format=prom HTTP/1.1" 200 916 env=production rt=0.000 urt=0.001
```

### 5.2. Регламент действий при типовых сбоях

| Инцидент / сигнал мониторинга | Диагностика | Немедленные действия и восстановление |
| :--- | :--- | :--- |
| **`CONTOUR_DOWN` / `502 Bad Gateway`** | Проверить PID в `<env>/run/*.pid`, хвост `<env>/logs/uvicorn.log` и `nginx_error.log`, `nginx -t`. | При падении после релиза — выполнить `deploy/rollback_env.py <env>` (< 2 с); при падении процесса на стабильной версии — перезапустить текущий релиз через `deploy_env.py`. |
| **`HIGH_5XX_RATE > 1%`** | Выбрать строки `5xx` в `<env>/logs/nginx_access.log`, сопоставить с traceback в `uvicorn.log` и версией в `/health`. | Откатить контур на `previous` (`rollback_env.py`), завести дефект, воспроизвести новым тестом, провести исправление через полный CI/CD. |
| **`HIGH_P95_LATENCY > 500ms`** | Сравнить `rt` и `urt` в `nginx_access.log` (задержка в Nginx vs FastAPI/SQLite), проверить `SQLite database is locked` (`503`) и загрузку Argon2-пула. | Проверить долгие запросы и целостность индексов (`manage_db.py` / `check-db`), при необходимости снизить нагрузку rate-limit в Nginx, профилировать эндпоинт на Staging. |
| **`HEALTH_DEGRADED` (`db_ok: false`)** | Проверить доступность и целостность `PRAGMA integrity_check` для 4 БД в `<env>/data/`. | Остановить запись, восстановить повреждённый `.db` из последнего консистентного WAL-бэкапа `~/.bochflix-deploy/<env>/backups/<ts>_<ver>/`, повторно проверить `/health`. |
| **Сбой в шаге 1–3 CI/CD** | Открыть лог упавшего шага в Forgejo Actions (`http://127.0.0.1:3000/bochflix-ci/bochflix/actions`). | Production защищён автоматически; исправить причину в коде, при падении шага 3 — откатить Staging (`rollback_env.py staging`) и отправить фикс-коммит. |

---

## 6. Процесс поддержки и развития (на конкретных примерах)

### 6.1. Жизненный цикл обработки ошибки и внесения изменений

Любое изменение (исправление дефекта или новая функциональность) проходит единый регламентированный цикл:

1. **Фиксация обращения / инцидента:** регистрация дефекта с указанием версии (`GET /health`), контура, шагов воспроизведения, фрагментов логов (`nginx_access.log`, `uvicorn.log`) и уровня критичности (`P0/P1` — горячий откат + хотфикс, `P2/P3` — плановый релиз).
2. **Локализация и защита регрессионным тестом:** воспроизведение в локальном контуре / Staging, написание или проверка автотеста (unit или E2E), который падает до исправления и проходит после.
3. **Внесение исправления и прогон CI/CD:** коммит в соответствии с правилами Conventional Commits (`fix(<scope>): ...`) и `git push` в `main`. Конвейер Forgejo автоматически прогоняет Ruff, 169 unit-тестов, выкладку на Staging, 12 E2E и 4 нагрузочных теста.
4. **Автоматическая доставка в Production и верификация:** при зелёном Staging точный проверенный артефакт промоутится в Production с WAL-бэкапом БД; `deploy/monitor.py` подтверждает `up: true`, `0%` `5xx` и штатные `p50/p95`.
5. **Закрытие инцидента:** фиксация номера релиза и `SHA-256` артефакта в истории изменений.

### 6.2. Конкретный сквозной пример №1 (дефект конфигурации шлюза — Run #6 → Откат → Run #7)

- **Обнаружение:** при доставке изменения `24d95826f0` (`v1.1.6-24d9582`) шаг `3. E2E & Load Tests on Staging` зафиксировал нарушение контракта редиректа главной страницы (`Location: /HTML/home.html` вместо `/HTML/index.html`, падение `test_e2e_auth_registration_login_refresh_and_logout_all`, `1 failed, 11 passed`). Шаг `4. Deploy to Production` был автоматически пропущен; Production продолжил обслуживать пользователей на `v1.1.5-7fdd3ea` без простоя.
- **Оперативная стабилизация Staging:** выполнена команда `deploy/rollback_env.py staging`, за `< 2 с` вернувшая Staging на `v1.1.5-7fdd3ea` с подтверждением `HTTP 302 -> /HTML/index.html`.
- **Исправление и поставка:** оформлен фикс-коммит `3d6acd2f64` (`fix(nginx): restore root redirect to /HTML/index.html after E2E failure`). Автоматический прогон `#7` в Forgejo за **43 секунды** прошёл все 4 этапа (Ruff `All checks passed`, `168 passed, 1 skipped`, `12/12 E2E passed`, `0` ошибок `5xx` под нагрузкой) и доставил артефакт `bochflix-v1.1.7-3d6acd2.tar.gz` в Production.
- **Подтверждение мониторингом:** `deploy/monitor.py` зафиксировал оба контура на версии `v1.1.7-3d6acd2` (`up: true`, `errors_5xx: 0`, `p50 = 0.60 мс`, `p95 = 30.15 мс`, `alerts: []`).

### 6.3. Конкретный сквозной пример №2 (реальный дефект зависимостей — Run #1 → Run #2)

- **Обнаружение:** самый первый прогон пайплайна `#1` (`f8c4257d3e`) в чистом изолированном окружении CI выявил скрытый дефект локальной разработки: библиотека `av` (PyAV) присутствовала в локальном `.venv` разработчика, но не была задекларирована в `requirements.txt`, из-за чего тест `tests/test_backend.py` упал при запуске `scripts/remux_to_monolithic.py`.
- **Устранение:** зависимость `av>=12.0.0` добавлена в `requirements.txt` (коммит `56b450f7b5`), а в `.forgejo/workflows/ci-cd.yml` добавлен автоматический контроль хэша `requirements.txt` для пересборки `venv`. После этого чистая установка зависимостей стала полностью воспроизводимой на любой машине.

---

## 7. Журнал использования LLM за этап 6

| № | Дата | Задача, переданная LLM | Принято / доработано | Что проверено и доработано вручную / на живом стенде |
| :-: | :--- | :--- | :---: | :--- |
| 1 | 12.12.2026 | Выбор локального CI/CD без Docker на macOS arm64 и проектирование 4-шагового пайплайна | **Принято** | Проверено отсутствие Docker и несовместимость Java 26 с Jenkins LTS; выбран и установлен через Homebrew **Forgejo 17.0.3 + Forgejo Runner v13.3.0** (`host` executor). |
| 2 | 12.12.2026 | Реализация модуля наблюдаемости (`backend/utils/metrics.py`, `/health`, `/metrics`, `deploy/monitor.py`) | **Принято и проверено** | Проверены прогоном всех 169 unit-тестов и `ruff check .`; проверен реальный ответ `/metrics?format=prom` и запись телеметрии в `~/.bochflix-deploy/monitoring/metrics.jsonl`. |
| 3 | 12.12.2026 | Создание скриптов упаковки, деплоя, бэкапа WAL и отката (`deploy/package_release.py`, `deploy_env.py`, `rollback_env.py`, `init_environments.py`, `setup_local_ci.sh`, `.forgejo/workflows/ci-cd.yml`) | **Доработано по результатам CI** | Реальные прогоны `#1…#4` выявили 3 проблемы чистого окружения: отсутствие `av` в `requirements.txt`, отсутствие `.env` при чистом клоне и коллизию `data/users.db` в dry-run тесте; все 3 исправлены и подтверждены зелёным прогоном `#5`. |
| 4 | 13.12.2026 | Практическая демонстрация зелёного релиза (`#5`), блокировки регрессии на Staging (`#6`), отката Staging и доставки фикса (`#7`), съёмка скриншотов UI | **Проверено на живом Forgejo** | Проанализирован реальный лог `11.log.zst` падения `#6` (установлено точное место падения в `e2e/conftest.py:79` → `test_e2e_flows.py:160`), проверена неизменность Production `/health` (`v1.1.5-7fdd3ea`), выполнен откат Staging и визуально проверены все 3 скриншота. |
| 5 | 13.12.2026 | Оформление итогового отчёта этапа 6 в Markdown, DOCX и PDF со встроенными скриншотами | **Проверено визуально** | Выполнена сверка всех чисел, SHA-256, версий релизов и команд с фактическими логами прогонов `#5`, `#6`, `#7` и визуальная проверка всех страниц итогового PDF. |

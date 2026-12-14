# Руководство администратора и эксплуатационная инструкция — Онлайн-кинотеатр Bochflix

**Версия:** релиз `v1.1.7` (декабрь 2026 г.)  
**PDF-версия с иллюстрациями:** `docs/Бочкарёв_Попов_Этап_7_Руководство_администратора.pdf`  
**Аудитория:** администраторы контента, операторы развёртывания и разработчики, принимающие проект на сопровождение.

---

## 1. Воспроизводимая установка и запуск с нуля

### Системные требования
- macOS или Linux, Python 3.12+, Nginx (`ngx_http_mp4_module`), опционально `cwebp` и `ffmpeg`/`ffprobe`.

### Пошаговая установка (Dev-стенд)
```bash
git clone https://github.com/Dmitriy1456/bochflix.git && cd bochflix
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env && chmod 0600 .env
# Сгенерировать секреты >= 32 симв. (JWT_SECRET_KEY, ADMIN_JWT_SECRET_KEY, ADMIN_UID_PEPPER, REC_ADMIN_TOKEN)
.venv/bin/ruff check . && .venv/bin/pytest -q
./server.sh start -d && ./server.sh status
```

## 2. Назначение администратора и 2FA (`data/admin.db`)

Административный доступ требует `Role = 'Admin'` в `data/users.db` и отдельного пароля в `data/admin.db` (`chmod 0600`, привязка через `uid_hmac`).
```bash
.venv/bin/python -c "import sqlite3; c=sqlite3.connect('data/users.db'); c.execute("UPDATE Users SET Role='Admin' WHERE Login='admin_boss'"); c.commit()"
.venv/bin/python scripts/manage_admin.py init admin_boss
```
Доступные команды `scripts/manage_admin.py`: `init`, `status`, `change-password`, `deactivate`, `reactivate` (единственный способ разблокировки после 3 неверных попыток входа).

## 3. Веб-панель Admin Studio (`/HTML/profile.html`)

После нажатия **«Админ-панель»** и ввода отдельного пароля выдаётся 1-часовая сессия (`ADMIN_SESSION_EXPIRE_MINUTES=60`). Вкладки:
- **«Фильмы и сериалы»:** поиск по PNR/IMDb, мастер добавления с чанковой загрузкой до 16 МБ, управление сериями, синхронизация OMDb.
- **«Категории»:** CRUD категорий и безопасная загрузка SVG-иконок (фильтрация `<script>` и небезопасных атрибутов).
- **«Кино-Shorts»:** привязка коротких вертикальных роликов к фильмам.
- **«Ошибки и хранилище»:** контроль объёма `media/` и кнопки диагностики «Проверить MP4 (faststart)», «Проверить таблицы БД», «Исправить иконки».

## 4. Серверные CLI-утилиты

- **Медиатека (`manage_db.py`):** интерактивное меню или подкоманды `list`, `add`, `add-episode <PNR>`, `add-short <PNR> <files>`, `sync-ratings --force`, `show <PNR>`, `update <PNR>`, `delete <PNR>`, `categories`, `icon`, `init`.
- **MP4 faststart:** `.venv/bin/python scripts/remux_to_monolithic.py --check-only`.
- **Рекомендации:** `.venv/bin/python -m recommendations {init|sync-users|seed|refresh|matrix|demo|clear}`.

## 5. CI/CD Forgejo, мониторинг, бэкапы и откат

```bash
./deploy/setup_local_ci.sh start     # Поднять Forgejo (:3000), Runner и контуры Staging (:18080) / Prod (:28080)
./deploy/setup_local_ci.sh status    # Статус всех сервисов и пробер monitor.py
git push forgejo main                # Запуск автоматического 4-шагового пайплайна
.venv/bin/python deploy/monitor.py   # Проверка /health, /metrics, p50/p95, 5xx и запись в metrics.jsonl
.venv/bin/python deploy/rollback_env.py production --to v1.1.5-7fdd3ea   # Откат за < 2 с
```
Перед каждым деплоем `deploy/deploy_env.py` автоматически создаёт онлайн-бэкап 4 SQLite WAL БД через `sqlite3.Connection.backup()` в `~/.bochflix-deploy/<env>/backups/<ts>_<ver>/`.

## 6. Перевод в продакшн с HTTPS/TLS и ротация секретов

1. Активируйте готовый шаблон `deploy/nginx.tls.conf.example` с сертификатами Let's Encrypt (`80 -> 443`, `TLSv1.2/1.3`, HSTS).
2. Установите `COOKIE_SECURE=true` и актуальный `ALLOWED_ORIGINS` в `.env`.
3. Для ротации ключей без разлогина перенесите прежний `JWT_SECRET_KEY` в `JWT_SECRET_KEY_PREVIOUS` на срок `REFRESH_EXPIRE_DAYS` (3 дня).
4. Для контейнерного запуска используйте корневой `Dockerfile` + `.dockerignore` с внешними томами для `data/`, `media/` и `.env`.

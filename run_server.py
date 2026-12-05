#!/usr/bin/env python3
"""
Скрипт быстрого запуска FastAPI сервера Bochflix.
Использование:
    python run_server.py
"""

import sys
from pathlib import Path
import uvicorn

# Добавляем корень проекта в путь поиска модулей
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from backend.config import settings

if __name__ == "__main__":
    print(f"[*] Запуск сервера {settings.APP_NAME}...")
    print(f"[*] Адрес: http://{settings.HOST}:{settings.PORT}")
    print(f"[*] Документация Swagger: http://{settings.HOST}:{settings.PORT}/docs")
    print(f"[*] Для остановки нажмите Ctrl + C\n")

    run_kwargs = {
        "host": settings.HOST,
        "port": settings.PORT,
        "reload": settings.DEBUG,
        "proxy_headers": True,
        "forwarded_allow_ips": "127.0.0.1",
        "timeout_keep_alive": 30,
        "limit_concurrency": 200,
    }
    if settings.DEBUG:
        # При отсутствии watchfiles Uvicorn StatReload игнорирует includes/excludes,
        # но передаём их явно для watchfiles и ограниченных директорий перезагрузки.
        run_kwargs.update(
            {
                "reload_dirs": ["backend", "auth", "db", "user_data"],
                "reload_includes": ["*.py"],
                "reload_excludes": [
                    "*.db",
                    "*.db-*",
                    "*.bak*",
                    "*.log",
                    "media",
                    "media/*",
                    "data",
                    "data/*",
                    ".venv",
                    ".venv/*",
                    "backend/.venv",
                    "backend/.venv/*",
                ],
            }
        )

    uvicorn.run("backend.main:app", **run_kwargs)

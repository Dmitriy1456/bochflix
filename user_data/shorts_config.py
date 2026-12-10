"""Конфигурация модуля шортов (кэши, лимиты, шаблон шеринга и медиа-директория)."""

from __future__ import annotations

import os
from pathlib import Path

from auth.config import BASE_DIR, get_settings

DEFAULT_SHORTS_SHARE_PATH_TEMPLATE = "/shorts.html?id={id}"
SHORTS_FEED_CACHE_TTL_SEC = 45.0
SHORTS_COUNTS_CACHE_TTL_SEC = 12.0
MAX_COUNTS_CACHE_ENTRIES = 20_000
MAX_SAVED_SHORTS = 500
MAX_SHORTS_HISTORY = 500


def get_media_dir() -> Path:
    """Возвращает путь к корневому каталогу медиафайлов из окружения или по умолчанию."""
    get_settings()
    raw = (os.getenv("MEDIA_DIR") or "").strip()
    if not raw:
        return (BASE_DIR / "media").resolve()
    p = Path(raw).expanduser()
    return p.resolve() if p.is_absolute() else (BASE_DIR / p).resolve()


def get_shorts_share_path_template() -> str:
    """Возвращает шаблон пути шеринга шорта из настроек (не из заголовков запроса)."""
    get_settings()
    raw = (os.getenv("SHORTS_SHARE_PATH_TEMPLATE") or "").strip()
    return raw or DEFAULT_SHORTS_SHARE_PATH_TEMPLATE


def get_public_base_url() -> str:
    """Возвращает публичный базовый URL (если задан в настройках), без завершающего '/'."""
    get_settings()
    raw = (os.getenv("PUBLIC_BASE_URL") or "").strip()
    return raw.rstrip("/")


def build_short_share_url(shorts_id: int) -> str:
    """Формирует URL шеринга шорта строго из серверных настроек."""
    template = get_shorts_share_path_template()
    path = template.replace("{id}", str(int(shorts_id)))
    if not path.startswith("/"):
        path = f"/{path}"
    base = get_public_base_url()
    return f"{base}{path}" if base else path

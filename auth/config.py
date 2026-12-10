"""Настройки модуля авторизации через переменные окружения и .env."""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, List, Literal, Optional

from dotenv import load_dotenv
from fastapi import HTTPException, status
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

logger = logging.getLogger("cinema.auth.config")

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE_PATH = BASE_DIR / ".env"

_DEFAULT_ALLOWED_ORIGINS = [
    "http://localhost:8080",
    "http://127.0.0.1:8080",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://192.168.68.102:8000",
]


class AuthSettings(BaseSettings):
    """Конфигурация безопасности, JWT, cookie и БД авторизации."""

    JWT_SECRET_KEY: str = Field(..., description="Текущий секрет подписи JWT HS256 (>= 32 символов)")
    JWT_SECRET_KEY_PREVIOUS: Optional[str] = Field(
        default=None,
        description="Предыдущий секрет для ротации ключей без простоя",
    )

    ACCESS_EXPIRE_MINUTES: int = Field(default=10, gt=0)
    REFRESH_EXPIRE_DAYS: int = Field(default=3, gt=0)
    REFRESH_REUSE_GRACE_SECONDS: int = Field(default=10, ge=0)

    COOKIE_SECURE: bool = Field(default=False)
    COOKIE_SAMESITE: Literal["lax", "strict", "none"] = Field(default="lax")
    COOKIE_DOMAIN: Optional[str] = Field(default=None)
    AUTH_COOKIE_REFRESH_PATH: str = Field(default="/auth")

    ALLOWED_ORIGINS: Annotated[List[str], NoDecode] = Field(
        default_factory=lambda: list(_DEFAULT_ALLOWED_ORIGINS)
    )

    USERS_DB_PATH: Path = Field(default=BASE_DIR / "data" / "users.db")
    MOVIES_DB_PATH: Path = Field(default=BASE_DIR / "data" / "cinema.db")
    ADMIN_DB_PATH: Path = Field(default=BASE_DIR / "data" / "admin.db")

    ADMIN_JWT_SECRET_KEY: Optional[str] = Field(
        default=None,
        description="Отдельный секрет подписи HS256 для admin_access_token (>= 32 символов)",
    )
    ADMIN_UID_PEPPER: Optional[str] = Field(
        default=None,
        description="Отдельный секретный ключ HMAC-SHA256 для uid_hmac в admin.db (>= 32 символов)",
    )
    ADMIN_SESSION_EXPIRE_MINUTES: int = Field(default=60, gt=0)
    ADMIN_MAX_FAILED_ATTEMPTS: int = Field(default=3, ge=1, le=20)
    ADMIN_COOKIE_PATH: str = Field(default="/admin")
    ADMIN_ELEVATE_IP_LIMIT: int = Field(default=10, ge=1)

    AUTH_TEST_MODE: bool = Field(default=False)
    AUTH_TEST_UID: Optional[str] = Field(default=None)
    DEBUG: bool = Field(default=False)

    # Параметры защиты от перегрузки, brute-force и исчерпания ресурсов
    ARGON2_MAX_CONCURRENCY: int = Field(default=4, ge=1, le=32)
    ARGON2_ACQUIRE_TIMEOUT_SEC: float = Field(default=1.5, gt=0.0, le=30.0)
    AUTH_MAX_BODY_BYTES: int = Field(default=65536, ge=1024)
    API_MAX_BODY_BYTES: int = Field(default=1048576, ge=4096)

    LOGIN_FAIL_WINDOW_SEC: int = Field(default=300, ge=10)
    LOGIN_FAIL_PAIR_SOFT_THRESHOLD: int = Field(default=5, ge=1)
    LOGIN_FAIL_IP_LIMIT: int = Field(default=25, ge=1)
    LOGIN_FAIL_USER_COOLDOWN_THRESHOLD: int = Field(default=15, ge=1)

    REG_IP_PER_MINUTE_LIMIT: int = Field(default=10, ge=1)
    REG_IP_DAILY_LIMIT: int = Field(default=20, ge=1)
    REFRESH_INVALID_IP_LIMIT: int = Field(default=30, ge=1)
    MAX_ACTIVE_REFRESH_FAMILIES_PER_USER: int = Field(default=10, ge=1)
    CLEANUP_INTERVAL_SEC: int = Field(default=300, ge=10)

    TRUSTED_PROXY_IPS: Annotated[List[str], NoDecode] = Field(
        default_factory=lambda: ["127.0.0.1", "::1"]
    )
    SQLITE_BUSY_TIMEOUT_MS: int = Field(default=3000, ge=500, le=30000)
    LOG_ERROR_RATE_PER_SEC: float = Field(default=5.0, gt=0.0)
    LOG_ERROR_BURST: int = Field(default=10, ge=1)

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE_PATH),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("JWT_SECRET_KEY")
    @classmethod
    def validate_jwt_secret_key(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("JWT_SECRET_KEY must not be empty")
        if len(value) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters long")
        return value

    @field_validator("JWT_SECRET_KEY_PREVIOUS", mode="before")
    @classmethod
    def validate_previous_key(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        s = str(value)
        if not s.strip():
            return None
        if len(s) < 32:
            raise ValueError("JWT_SECRET_KEY_PREVIOUS must be at least 32 characters long")
        return s

    @field_validator("ADMIN_JWT_SECRET_KEY", "ADMIN_UID_PEPPER", mode="before")
    @classmethod
    def validate_optional_admin_secret(cls, value: Any, info) -> Optional[str]:
        if value is None:
            return None
        s = str(value)
        if not s.strip():
            return None
        if len(s) < 32:
            raise ValueError(f"{info.field_name} must be at least 32 characters long")
        return s

    @field_validator("ADMIN_COOKIE_PATH")
    @classmethod
    def validate_admin_cookie_path(cls, value: str) -> str:
        s = value.strip()
        if not s.startswith("/"):
            raise ValueError("ADMIN_COOKIE_PATH must start with '/'")
        return s

    @field_validator("COOKIE_SAMESITE", mode="before")
    @classmethod
    def normalize_samesite(cls, value: Any) -> str:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("COOKIE_DOMAIN", mode="before")
    @classmethod
    def normalize_cookie_domain(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        s = str(value).strip()
        return s or None

    @field_validator("AUTH_COOKIE_REFRESH_PATH")
    @classmethod
    def validate_refresh_path(cls, value: str) -> str:
        s = value.strip()
        if not s.startswith("/"):
            raise ValueError("AUTH_COOKIE_REFRESH_PATH must start with '/'")
        return s

    @field_validator("ALLOWED_ORIGINS", mode="before")
    @classmethod
    def parse_allowed_origins(cls, value: Any) -> List[str]:
        if value is None:
            return list(_DEFAULT_ALLOWED_ORIGINS)
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                import json

                items = json.loads(raw)
            else:
                items = [part.strip() for part in raw.split(",")]
        elif isinstance(value, (list, tuple, set)):
            items = [str(item).strip() for item in value]
        else:
            raise ValueError("ALLOWED_ORIGINS must be a list or comma-separated string")

        normalized: List[str] = []
        for item in items:
            if not item:
                continue
            if item == "*":
                raise ValueError("Wildcard '*' is forbidden in ALLOWED_ORIGINS with credentials")
            clean = item.rstrip("/")
            if clean not in normalized:
                normalized.append(clean)
        return normalized

    @field_validator("USERS_DB_PATH", "MOVIES_DB_PATH", "ADMIN_DB_PATH", mode="before")
    @classmethod
    def resolve_db_path(cls, value: Any) -> Path:
        p = Path(str(value).strip()).expanduser()
        return p if p.is_absolute() else (BASE_DIR / p).resolve()

    @field_validator("AUTH_TEST_UID", mode="before")
    @classmethod
    def normalize_test_uid(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        s = str(value).strip()
        return s or None

    @field_validator("TRUSTED_PROXY_IPS", mode="before")
    @classmethod
    def parse_trusted_proxies(cls, value: Any) -> List[str]:
        if value is None:
            return ["127.0.0.1", "::1"]
        if isinstance(value, str):
            return [p.strip() for p in value.split(",") if p.strip()]
        if isinstance(value, (list, tuple, set)):
            return [str(p).strip() for p in value if str(p).strip()]
        return ["127.0.0.1", "::1"]

    @model_validator(mode="after")
    def validate_security_combinations(self) -> "AuthSettings":
        if self.AUTH_TEST_MODE and not self.DEBUG:
            raise ValueError("AUTH_TEST_MODE=true is forbidden when DEBUG=false")
        if self.AUTH_TEST_MODE and not self.AUTH_TEST_UID:
            raise ValueError("AUTH_TEST_UID must be specified when AUTH_TEST_MODE=true")
        if self.ADMIN_JWT_SECRET_KEY and self.ADMIN_JWT_SECRET_KEY == self.JWT_SECRET_KEY:
            raise ValueError("ADMIN_JWT_SECRET_KEY must differ from JWT_SECRET_KEY")
        if self.ADMIN_UID_PEPPER and (
            self.ADMIN_UID_PEPPER == self.JWT_SECRET_KEY
            or self.ADMIN_UID_PEPPER == self.ADMIN_JWT_SECRET_KEY
        ):
            raise ValueError("ADMIN_UID_PEPPER must differ from JWT signing keys")
        if self.COOKIE_SAMESITE == "none" and not self.COOKIE_SECURE:
            logger.warning("COOKIE_SAMESITE=none requires COOKIE_SECURE=true in modern browsers")
        return self

    def require_admin_jwt_secret(self) -> str:
        """Возвращает секрет подписи админ-JWT или 500, если он не задан в конфигурации."""
        if not self.ADMIN_JWT_SECRET_KEY:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "code": "admin_auth_misconfigured",
                    "message": "ADMIN_JWT_SECRET_KEY is not configured",
                },
            )
        return self.ADMIN_JWT_SECRET_KEY

    def require_admin_uid_pepper(self) -> str:
        """Возвращает перец HMAC-SHA256 для админ-БД или 500, если он не задан в конфигурации."""
        if not self.ADMIN_UID_PEPPER:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "code": "admin_auth_misconfigured",
                    "message": "ADMIN_UID_PEPPER is not configured",
                },
            )
        return self.ADMIN_UID_PEPPER


@lru_cache(maxsize=1)
def get_settings() -> AuthSettings:
    """Загружает .env через python-dotenv и возвращает кэшированный экземпляр настроек."""
    load_dotenv(ENV_FILE_PATH, override=False)
    return AuthSettings()


def reset_settings_cache() -> None:
    """Сбрасывает кэш настроек и связанные состояния лимитеров/соединений (используется в тестах)."""
    get_settings.cache_clear()
    try:
        from . import db as auth_db
        auth_db.reset_db_connections()
        auth_db.clear_blacklist_cache()
    except Exception:
        pass
    try:
        from . import admin_db
        admin_db.clear_admin_blacklist_cache()
    except Exception:
        pass
    try:
        from . import rate_limit as auth_rl
        auth_rl.reset_rate_limiters()
    except Exception:
        pass
    try:
        from . import dependencies as auth_deps
        auth_deps.reset_log_limiter()
    except Exception:
        pass


def validate_startup_settings() -> AuthSettings:
    """Проверяет настройки при старте и выводит предупреждения безопасности."""
    cfg = get_settings()
    if not cfg.DEBUG and not cfg.COOKIE_SECURE:
        logger.warning(
            "Security warning: COOKIE_SECURE=false while DEBUG=false; "
            "enable COOKIE_SECURE=true behind HTTPS"
        )
    if cfg.AUTH_TEST_MODE:
        logger.warning(
            "Security warning: AUTH_TEST_MODE=true is active; "
            "JWT verification is bypassed"
        )
    return cfg


def __getattr__(name: str) -> Any:
    if name == "settings":
        return get_settings()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

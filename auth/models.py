"""Pydantic-модели запросов, ответов и ошибок модуля авторизации."""

from __future__ import annotations

from typing import Optional
import unicodedata
from pydantic import BaseModel, ConfigDict, Field, field_validator


def _normalize_and_validate_username(raw: str, min_len: int, max_len: int) -> str:
    if not isinstance(raw, str):
        raise ValueError("Username must be a string")
    normalized = unicodedata.normalize("NFKC", raw.strip())
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in normalized):
        raise ValueError("Username contains forbidden control characters")
    if len(normalized) < min_len or len(normalized) > max_len:
        raise ValueError(f"Username length must be between {min_len} and {max_len} characters")
    return normalized


class RegistrationRequest(BaseModel):
    """Запрос регистрации: логин 3-32 символа после strip и NFKC, пароль 8-128 символов."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., description="Логин пользователя")
    password: str = Field(..., min_length=8, max_length=128, description="Пароль")

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        return _normalize_and_validate_username(value, min_len=3, max_len=32)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Password contains invalid null byte")
        return value


class LoginRequest(BaseModel):
    """Запрос входа в систему."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., description="Логин пользователя")
    password: str = Field(..., min_length=1, max_length=128, description="Пароль")

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        return _normalize_and_validate_username(value, min_len=1, max_len=64)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Password contains invalid null byte")
        return value


class RegistResponse(BaseModel):
    """Ответ регистрации (совместим со старым проектом)."""

    server_answer: bool


class LoginResponse(BaseModel):
    """Ответ успешного входа (токены передаются только в httpOnly cookie)."""

    username: str
    role: str
    expires_in: int
    message: str = "Login successful"


class RefreshResponse(BaseModel):
    """Ответ обновления токенов."""

    expires_in: int


class LogoutResponse(BaseModel):
    """Ответ выхода из аккаунта."""

    message: str = "Logout successful"


class MeResponse(BaseModel):
    """Профиль текущего авторизованного пользователя без UID."""

    username: str
    role: str
    expires_in: int = Field(ge=0)


class ErrorDetail(BaseModel):
    """Структурированное описание ошибки API."""

    code: str
    message: str


class AdminElevateRequest(BaseModel):
    """Запрос повышения прав до админ-сессии по отдельному админ-паролю."""

    model_config = ConfigDict(extra="forbid")

    admin_password: str = Field(..., min_length=1, max_length=128, description="Админ-пароль")

    @field_validator("admin_password")
    @classmethod
    def validate_admin_password(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Password contains invalid null byte")
        return value


class AdminStatusResponse(BaseModel):
    """Текущее состояние 2-го уровня админ-авторизации."""

    eligible: bool
    elevated: bool
    expires_in: int = Field(default=0, ge=0)
    is_active: Optional[str] = None
    configured: bool = False


class AdminElevateResponse(BaseModel):
    """Ответ успешного входа в 1-часовую админ-сессию."""

    elevated: bool
    expires_in: int = Field(ge=0)


class AdminLogoutResponse(BaseModel):
    """Ответ завершения админ-сессии без выхода из обычного аккаунта."""

    message: str = "Admin session closed"


class ChangePasswordRequest(BaseModel):
    """Запрос смены пароля текущего авторизованного пользователя."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(..., min_length=1, max_length=128, description="Текущий пароль")
    new_password: str = Field(..., min_length=8, max_length=128, description="Новый пароль")

    @field_validator("current_password", "new_password")
    @classmethod
    def reject_null_byte(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Password contains invalid null byte")
        return value


class ChangePasswordResponse(BaseModel):
    """Ответ успешной смены пароля с обновлением текущей сессии."""

    message: str = "Password updated"
    expires_in: int = Field(ge=0)

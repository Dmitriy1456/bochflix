"""Pydantic-модели запросов, ответов и ошибок модуля авторизации."""

from __future__ import annotations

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

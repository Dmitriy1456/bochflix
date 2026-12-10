"""Криптографические примитивы: Argon2id, SHA-256 для refresh-токенов, PyJWT HS256."""

from __future__ import annotations

import asyncio
import atexit
from concurrent.futures import ThreadPoolExecutor
import hashlib
import secrets
import threading
import weakref
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Tuple, TypeVar

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import HTTPException, status

from .config import AuthSettings

T = TypeVar("T")

MAX_PASSWORD_LENGTH = 128

_PASSWORD_HASHER = PasswordHasher(type=Type.ID)
_DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash("timing-attack-mitigation-dummy-secret")

_REQUIRED_ACCESS_CLAIMS = ["exp", "sub", "jti", "iat", "type"]
ADMIN_TOKEN_AUDIENCE = "bochflix-admin"
_REQUIRED_ADMIN_CLAIMS = ["exp", "sub", "jti", "iat", "type", "aud", "role", "u_ver", "a_ver"]

_executor_lock = threading.Lock()
_argon2_executor: ThreadPoolExecutor | None = None
_argon2_executor_workers: int = 0

_loop_semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Tuple[asyncio.Semaphore, int]]" = (
    weakref.WeakKeyDictionary()
)


def _get_argon2_executor(max_workers: int) -> ThreadPoolExecutor:
    global _argon2_executor, _argon2_executor_workers
    with _executor_lock:
        if _argon2_executor is None or _argon2_executor_workers != max_workers:
            if _argon2_executor is not None:
                _argon2_executor.shutdown(wait=False)
            _argon2_executor = ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix="auth-argon2",
            )
            _argon2_executor_workers = max_workers
        return _argon2_executor


def _shutdown_argon2_executor() -> None:
    global _argon2_executor
    with _executor_lock:
        if _argon2_executor is not None:
            _argon2_executor.shutdown(wait=False)
            _argon2_executor = None


atexit.register(_shutdown_argon2_executor)


def _get_loop_semaphore(max_concurrency: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    entry = _loop_semaphores.get(loop)
    if entry is None or entry[1] != max_concurrency:
        sem = asyncio.Semaphore(max_concurrency)
        _loop_semaphores[loop] = (sem, max_concurrency)
        return sem
    return entry[0]


async def run_password_op(
    fn: Callable[..., T],
    *args: Any,
    settings: AuthSettings,
) -> T:
    """Ограничивает число одновременных Argon2id-операций и таймаут ожидания очереди."""
    sem = _get_loop_semaphore(settings.ARGON2_MAX_CONCURRENCY)
    try:
        await asyncio.wait_for(sem.acquire(), timeout=settings.ARGON2_ACQUIRE_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "server_busy",
                "message": "Authentication service is busy, please retry shortly",
            },
            headers={"Retry-After": "2"},
        )
    try:
        loop = asyncio.get_running_loop()
        executor = _get_argon2_executor(settings.ARGON2_MAX_CONCURRENCY)
        return await loop.run_in_executor(executor, fn, *args)
    finally:
        sem.release()


def _ensure_password_len(password: str) -> None:
    if not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password length must not exceed {MAX_PASSWORD_LENGTH} characters")


def hash_password(password: str) -> str:
    """Хэширует пароль алгоритмом Argon2id (с проверкой максимальной длины до хэширования)."""
    _ensure_password_len(password)
    return _PASSWORD_HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Проверяет пароль по Argon2id хэшу в постоянное время (ограничивает длину до хэширования)."""
    if not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        return bool(_PASSWORD_HASHER.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_dummy_password(password: str) -> None:
    """Выполняет фиктивную проверку хэша при отсутствии логина в БД."""
    verify_password(_DUMMY_PASSWORD_HASH, password)


def needs_password_rehash(password_hash: str) -> bool:
    """Проверяет, требуется ли обновление параметров Argon2id хэша."""
    try:
        return _PASSWORD_HASHER.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def generate_refresh_token() -> str:
    """Генерирует криптостойкий непрозрачный refresh-токен."""
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    """Вычисляет SHA-256 хэш refresh-токена для хранения в БД."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_access_token(
    uid: str,
    role: str,
    settings: AuthSettings,
    session_version: int = 0,
) -> str:
    """Создаёт JWT access-токен HS256 с подписью текущим ключом."""
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=settings.ACCESS_EXPIRE_MINUTES)
    payload = {
        "sub": uid,
        "role": role,
        "ver": int(session_version),
        "exp": int(expire.timestamp()),
        "iat": int(now.timestamp()),
        "jti": secrets.token_urlsafe(16),
        "type": "access",
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm="HS256")


def _decode_with_key(token: str, key: str) -> Dict[str, Any]:
    return jwt.decode(
        token,
        key,
        algorithms=["HS256"],
        options={"require": _REQUIRED_ACCESS_CLAIMS},
    )


def decode_access_token(token: str, settings: AuthSettings) -> Dict[str, Any]:
    """Декодирует и валидирует JWT access-токен.

    Сначала проверяет подпись текущим JWT_SECRET_KEY, при ошибке подписи и наличии
    JWT_SECRET_KEY_PREVIOUS — предыдущим ключом. Требует exp, sub, jti, iat и type='access'.
    """
    try:
        payload = _decode_with_key(token, settings.JWT_SECRET_KEY)
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_expired", "message": "Access token has expired"},
        )
    except jwt.InvalidSignatureError:
        if not settings.JWT_SECRET_KEY_PREVIOUS:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "token_invalid", "message": "Invalid access token"},
            )
        try:
            payload = _decode_with_key(token, settings.JWT_SECRET_KEY_PREVIOUS)
        except jwt.ExpiredSignatureError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "token_expired", "message": "Access token has expired"},
            )
        except jwt.InvalidTokenError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "token_invalid", "message": "Invalid access token"},
            )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_invalid", "message": "Invalid access token"},
        )

    sub = payload.get("sub")
    jti = payload.get("jti")
    token_type = payload.get("type")
    if (
        token_type != "access"
        or not isinstance(sub, str)
        or not sub
        or not isinstance(jti, str)
        or not jti
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_invalid", "message": "Invalid access token payload"},
        )

    return payload


def create_admin_access_token(
    uid: str,
    settings: AuthSettings,
    user_session_version: int = 0,
    admin_session_version: int = 0,
) -> str:
    """Создаёт 1-часовой JWT 2-го уровня для админ-панели (без refresh-токена)."""
    secret = settings.require_admin_jwt_secret()
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=settings.ADMIN_SESSION_EXPIRE_MINUTES)
    payload = {
        "sub": uid,
        "role": "Admin",
        "type": "admin_access",
        "aud": ADMIN_TOKEN_AUDIENCE,
        "u_ver": int(user_session_version),
        "a_ver": int(admin_session_version),
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
        "jti": secrets.token_urlsafe(16),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def decode_admin_access_token(token: str, settings: AuthSettings) -> Dict[str, Any]:
    """Декодирует и валидирует JWT 2-го уровня (admin_access_token)."""
    secret = settings.require_admin_jwt_secret()
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience=ADMIN_TOKEN_AUDIENCE,
            options={"require": _REQUIRED_ADMIN_CLAIMS},
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "admin_elevation_required",
                "message": "Admin session expired or invalid",
            },
        )

    sub = payload.get("sub")
    jti = payload.get("jti")
    if (
        payload.get("type") != "admin_access"
        or payload.get("role") != "Admin"
        or not isinstance(sub, str)
        or not sub
        or not isinstance(jti, str)
        or not jti
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "admin_elevation_required",
                "message": "Invalid admin session token",
            },
        )

    return payload

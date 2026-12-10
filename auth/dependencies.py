"""FastAPI зависимости авторизации, CSRF-проверки Origin и ролей."""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from collections import OrderedDict
from typing import Optional
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .admin_db import (
    compute_admin_uid_hmac,
    get_admin_credentials,
    is_admin_jti_blacklisted,
)
from .config import AuthSettings, get_settings
from .cookies import ACCESS_COOKIE_NAME, ADMIN_ACCESS_COOKIE_NAME
from .db import (
    get_cached_user_session_version,
    get_user_by_uid,
    is_jti_blacklisted,
    to_utc_iso,
    utc_now,
)
from .security import decode_access_token, decode_admin_access_token

logger = logging.getLogger("cinema.auth.dependencies")
bearer_scheme = HTTPBearer(auto_error=False)

_MAX_LOG_BUCKETS = 512
_MAX_ACCESS_TOKEN_CHARS = 4096

_log_lock = threading.Lock()
_log_buckets: OrderedDict[str, list] = OrderedDict()


def reset_log_limiter() -> None:
    """Сбрасывает ограничитель частоты логов ошибок (используется в тестах)."""
    with _log_lock:
        _log_buckets.clear()


def _should_log_auth_error(key: str, rate_per_sec: float, burst: int) -> tuple[bool, int]:
    now = time.monotonic()
    with _log_lock:
        bucket = _log_buckets.get(key)
        if bucket is None:
            bucket = [float(burst), now, 0]  # [tokens, last_ts, suppressed]
            _log_buckets[key] = bucket
        else:
            _log_buckets.move_to_end(key)

        tokens, last_ts, suppressed = bucket
        tokens = min(float(burst), tokens + (now - last_ts) * rate_per_sec)
        bucket[1] = now

        if tokens >= 1.0:
            bucket[0] = tokens - 1.0
            bucket[2] = 0
            while len(_log_buckets) > _MAX_LOG_BUCKETS:
                _log_buckets.popitem(last=False)
            return True, suppressed

        bucket[0] = tokens
        bucket[2] = suppressed + 1
        while len(_log_buckets) > _MAX_LOG_BUCKETS:
            _log_buckets.popitem(last=False)
        return False, 0


def log_auth_error(
    request: Request,
    code: str,
    uid: Optional[str] = None,
) -> None:
    """Логирует отказ авторизации с ограничением частоты и без секретов."""
    try:
        settings = get_settings()
        rate = settings.LOG_ERROR_RATE_PER_SEC
        burst = settings.LOG_ERROR_BURST
    except Exception:
        rate, burst = 5.0, 10

    key = f"{request.url.path}|{code}"
    allowed, suppressed = _should_log_auth_error(key, rate, burst)
    if not allowed:
        return

    logger.warning(
        "auth_error ts=%s uid=%s endpoint=%s method=%s code=%s suppressed=%d",
        to_utc_iso(utc_now()),
        uid or "-",
        request.url.path,
        request.method,
        code,
        suppressed,
    )


def extract_access_token(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = None,
) -> Optional[str]:
    """Извлекает access-токен сначала из httpOnly cookie, затем из заголовка Bearer."""
    cookie_token = request.cookies.get(ACCESS_COOKIE_NAME)
    if cookie_token:
        return cookie_token
    if credentials and credentials.credentials:
        return credentials.credentials
    return None


def _is_same_private_lan_origin(request: Request, normalized_origin: str) -> bool:
    """Разрешает same-origin запрос с приватного LAN/loopback IP, совпадающего с Host (например при смене Wi-Fi IP)."""
    host_header = (request.headers.get("host") or "").strip().lower()
    if not host_header:
        return False
    try:
        parsed_origin = urlsplit(normalized_origin)
        parsed_host = urlsplit(f"{parsed_origin.scheme}://{host_header}")
    except ValueError:
        return False
    if parsed_origin.scheme not in ("http", "https"):
        return False
    origin_host = (parsed_origin.hostname or "").lower()
    req_host = (parsed_host.hostname or "").lower()
    if not origin_host or origin_host != req_host or parsed_origin.port != parsed_host.port:
        return False
    if origin_host == "localhost":
        return True
    try:
        ip_obj = ipaddress.ip_address(origin_host)
        return ip_obj.is_private or ip_obj.is_loopback
    except ValueError:
        return False


def verify_csrf_origin(request: Request) -> None:
    """Проверяет заголовок Origin для всех изменяющих (не-GET) запросов."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return

    origin = request.headers.get("origin")
    if origin is None:
        return

    settings = get_settings()
    normalized_origin = origin.strip().rstrip("/")
    if normalized_origin not in settings.ALLOWED_ORIGINS and not _is_same_private_lan_origin(
        request, normalized_origin
    ):
        log_auth_error(request, "csrf_failed")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "csrf_failed", "message": "Origin is not allowed"},
        )


async def get_current_uid(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> str:
    """Единственное место проверки access-токена и извлечения UID.

    При AUTH_TEST_MODE=true (только при DEBUG=true) возвращает AUTH_TEST_UID.
    Выполняется без синхронного ввода-вывода за счёт in-memory чёрного списка JTI.
    """
    settings = get_settings()

    if settings.AUTH_TEST_MODE:
        if not settings.DEBUG or not settings.AUTH_TEST_UID:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={"code": "auth_misconfigured", "message": "Invalid test mode configuration"},
            )
        request.state.access_token_exp = int(time.time()) + settings.ACCESS_EXPIRE_MINUTES * 60
        return settings.AUTH_TEST_UID

    token = extract_access_token(request, credentials)
    if not token:
        log_auth_error(request, "auth_required")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "auth_required", "message": "Authentication required"},
        )

    if len(token) > _MAX_ACCESS_TOKEN_CHARS:
        log_auth_error(request, "token_invalid")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_invalid", "message": "Invalid access token"},
        )

    try:
        payload = decode_access_token(token, settings)
    except HTTPException as exc:
        code = exc.detail["code"] if isinstance(exc.detail, dict) else "token_invalid"
        log_auth_error(request, code)
        raise

    uid = payload["sub"]
    jti = payload["jti"]

    if is_jti_blacklisted(settings, jti):
        log_auth_error(request, "token_revoked", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_revoked", "message": "Token has been revoked"},
        )

    token_ver = payload.get("ver", 0)
    if not isinstance(token_ver, int) or isinstance(token_ver, bool):
        token_ver = 0
    if token_ver < get_cached_user_session_version(settings, uid):
        log_auth_error(request, "token_revoked", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_revoked", "message": "Token has been revoked"},
        )

    request.state.access_token_exp = int(payload["exp"])
    return uid


async def get_optional_uid(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> Optional[str]:
    """Возвращает UID авторизованного пользователя или None для гостевого доступа."""
    try:
        return await get_current_uid(request=request, credentials=credentials)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            return None
        raise


def require_admin(
    request: Request,
    uid: str = Depends(get_current_uid),
) -> str:
    """Проверяет роль Admin по таблице Users в БД (не по claim в токене)."""
    settings = get_settings()
    user = get_user_by_uid(settings, uid)
    if user is None or user["Role"] != "Admin":
        log_auth_error(request, "forbidden", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "forbidden", "message": "Admin access required"},
        )
    return uid


def extract_admin_access_token(request: Request) -> Optional[str]:
    """Извлекает admin_access_token из httpOnly cookie или заголовка X-Admin-Token."""
    cookie_token = request.cookies.get(ADMIN_ACCESS_COOKIE_NAME)
    if cookie_token:
        return cookie_token
    header_token = (request.headers.get("x-admin-token") or "").strip()
    return header_token or None


def validate_admin_elevation(
    request: Request,
    uid: str,
    settings: AuthSettings,
) -> dict:
    """Проверяет 2-й уровень JWT (admin_access_token) и статус записи в data/admin.db."""
    token = extract_admin_access_token(request)
    if not token or len(token) > _MAX_ACCESS_TOKEN_CHARS:
        log_auth_error(request, "admin_elevation_required", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "admin_elevation_required",
                "message": "Admin password verification required",
            },
        )

    try:
        payload = decode_admin_access_token(token, settings)
    except HTTPException:
        log_auth_error(request, "admin_elevation_required", uid=uid)
        raise

    if payload.get("sub") != uid:
        log_auth_error(request, "admin_elevation_required", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "admin_elevation_required",
                "message": "Admin session belongs to another user",
            },
        )

    jti = payload["jti"]
    if is_admin_jti_blacklisted(settings, jti):
        log_auth_error(request, "admin_elevation_required", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "admin_elevation_required",
                "message": "Admin session has been revoked",
            },
        )

    u_ver = payload.get("u_ver", -1)
    if not isinstance(u_ver, int) or isinstance(u_ver, bool):
        u_ver = -1
    if u_ver < get_cached_user_session_version(settings, uid):
        log_auth_error(request, "admin_elevation_required", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "admin_elevation_required",
                "message": "Admin session invalidated by global logout",
            },
        )

    uid_hmac = compute_admin_uid_hmac(uid, settings)
    cred = get_admin_credentials(settings, uid_hmac)
    if cred is None:
        log_auth_error(request, "admin_not_configured", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "admin_not_configured",
                "message": "Admin credentials are not configured on server",
            },
        )

    if cred["is_active"] != "activated" or cred["password_reset_required"] != 0:
        log_auth_error(request, "admin_deactivated", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "admin_deactivated",
                "message": "Admin access is deactivated. Reactivate and change password via server CLI.",
            },
        )

    a_ver = payload.get("a_ver", -1)
    if not isinstance(a_ver, int) or isinstance(a_ver, bool):
        a_ver = -1
    if a_ver < int(cred["admin_session_version"]):
        log_auth_error(request, "admin_elevation_required", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "admin_elevation_required",
                "message": "Admin credentials updated, please re-authenticate",
            },
        )

    request.state.admin_token_exp = int(payload["exp"])
    return payload


def require_admin_elevated(
    request: Request,
    uid: str = Depends(require_admin),
) -> str:
    """Полная 2-уровневая проверка: актуальный access JWT + Role='Admin' + 1-часовой admin JWT."""
    validate_admin_elevation(request, uid, get_settings())
    return uid

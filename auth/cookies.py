"""Единые функции установки и очистки auth cookie с одинаковыми атрибутами."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import Response

from .config import AuthSettings

ACCESS_COOKIE_NAME = "access_token"
REFRESH_COOKIE_NAME = "refresh_token"
ADMIN_ACCESS_COOKIE_NAME = "admin_access_token"


def _common_cookie_params(
    settings: AuthSettings,
    path: str,
    samesite_override: Optional[str] = None,
) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "httponly": True,
        "secure": settings.COOKIE_SECURE,
        "samesite": samesite_override or settings.COOKIE_SAMESITE,
        "path": path,
    }
    if settings.COOKIE_DOMAIN:
        params["domain"] = settings.COOKIE_DOMAIN
    return params


def _admin_cookie_samesite(settings: AuthSettings) -> str:
    return "none" if settings.COOKIE_SAMESITE == "none" else "strict"


def set_auth_cookies(
    response: Response,
    access_token: str,
    refresh_token: Optional[str],
    settings: AuthSettings,
) -> None:
    """Устанавливает access_token (Path=/) и при передаче refresh_token (Path=AUTH_COOKIE_REFRESH_PATH)."""
    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=access_token,
        max_age=settings.ACCESS_EXPIRE_MINUTES * 60,
        **_common_cookie_params(settings, path="/"),
    )
    if refresh_token is not None:
        response.set_cookie(
            key=REFRESH_COOKIE_NAME,
            value=refresh_token,
            max_age=settings.REFRESH_EXPIRE_DAYS * 86400,
            **_common_cookie_params(settings, path=settings.AUTH_COOKIE_REFRESH_PATH),
        )


def clear_auth_cookies(response: Response, settings: AuthSettings) -> None:
    """Удаляет оба auth cookie с теми же параметрами, с которыми они выставлялись."""
    response.delete_cookie(
        key=ACCESS_COOKIE_NAME,
        **_common_cookie_params(settings, path="/"),
    )
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        **_common_cookie_params(settings, path=settings.AUTH_COOKIE_REFRESH_PATH),
    )


def set_admin_auth_cookie(
    response: Response,
    admin_token: str,
    settings: AuthSettings,
) -> None:
    """Устанавливает httpOnly cookie admin_access_token для админ-сессии (TTL 60 мин, без refresh)."""
    response.set_cookie(
        key=ADMIN_ACCESS_COOKIE_NAME,
        value=admin_token,
        max_age=settings.ADMIN_SESSION_EXPIRE_MINUTES * 60,
        **_common_cookie_params(
            settings,
            path=settings.ADMIN_COOKIE_PATH,
            samesite_override=_admin_cookie_samesite(settings),
        ),
    )


def clear_admin_auth_cookie(response: Response, settings: AuthSettings) -> None:
    """Удаляет admin_access_token cookie с теми же атрибутами."""
    response.delete_cookie(
        key=ADMIN_ACCESS_COOKIE_NAME,
        **_common_cookie_params(
            settings,
            path=settings.ADMIN_COOKIE_PATH,
            samesite_override=_admin_cookie_samesite(settings),
        ),
    )

"""Единые функции установки и очистки auth cookie с одинаковыми атрибутами."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import Response

from .config import AuthSettings

ACCESS_COOKIE_NAME = "access_token"
REFRESH_COOKIE_NAME = "refresh_token"


def _common_cookie_params(settings: AuthSettings, path: str) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "httponly": True,
        "secure": settings.COOKIE_SECURE,
        "samesite": settings.COOKIE_SAMESITE,
        "path": path,
    }
    if settings.COOKIE_DOMAIN:
        params["domain"] = settings.COOKIE_DOMAIN
    return params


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

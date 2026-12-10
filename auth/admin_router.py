"""FastAPI роутер 2-го уровня админ-авторизации (/admin/auth/*)."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from .admin_db import (
    blacklist_admin_jti,
    compute_admin_uid_hmac,
    get_admin_credentials,
    record_admin_failed_attempt,
    reset_admin_failed_attempts,
)
from .config import get_settings
from .cookies import (
    ADMIN_ACCESS_COOKIE_NAME,
    clear_admin_auth_cookie,
    set_admin_auth_cookie,
)
from .db import get_user_session_version, to_utc_iso
from .dependencies import (
    log_auth_error,
    require_admin,
    require_admin_elevated,
    validate_admin_elevation,
    verify_csrf_origin,
)
from .models import (
    AdminElevateRequest,
    AdminElevateResponse,
    AdminLogoutResponse,
    AdminStatusResponse,
)
from .rate_limit import check_admin_elevate_rate_limit
from .security import (
    create_admin_access_token,
    decode_admin_access_token,
    hash_password,
    needs_password_rehash,
    run_password_op,
    verify_dummy_password,
    verify_password,
)

logger = logging.getLogger("cinema.auth.admin")

router = APIRouter(tags=["Admin Auth"])


@router.get(
    "/status",
    response_model=AdminStatusResponse,
    summary="Проверка наличия и остатка TTL 1-часовой админ-сессии",
)
def admin_auth_status(
    request: Request,
    response: Response,
    uid: str = Depends(require_admin),
):
    """Доступно только пользователям с Users.Role == 'Admin'. Показывает, активен ли 2-й JWT."""
    settings = get_settings()
    response.headers["Cache-Control"] = "no-store"

    if not settings.ADMIN_UID_PEPPER or not settings.ADMIN_JWT_SECRET_KEY:
        return AdminStatusResponse(eligible=True, elevated=False, expires_in=0, is_active=None, configured=False)

    uid_hmac = compute_admin_uid_hmac(uid, settings)
    cred = get_admin_credentials(settings, uid_hmac)
    if cred is None:
        return AdminStatusResponse(eligible=True, elevated=False, expires_in=0, is_active=None, configured=False)

    elevated = False
    expires_in = 0
    if cred["is_active"] == "activated" and cred["password_reset_required"] == 0:
        try:
            payload = validate_admin_elevation(request, uid, settings)
            elevated = True
            expires_in = max(0, int(payload["exp"]) - int(time.time()))
        except HTTPException:
            elevated = False
            expires_in = 0

    return AdminStatusResponse(
        eligible=True,
        elevated=elevated,
        expires_in=expires_in,
        is_active=cred["is_active"],
        configured=True,
    )


@router.post(
    "/elevate",
    response_model=AdminElevateResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Вход в админ-сессию (1 час без refresh) по отдельному админ-паролю",
)
async def admin_auth_elevate(
    request: Request,
    response: Response,
    body: AdminElevateRequest,
    uid: str = Depends(require_admin),
):
    """Проверяет отдельный админ-пароль в admin.db; после 3 ошибок деактивирует позицию."""
    settings = get_settings()
    response.headers["Cache-Control"] = "no-store"
    check_admin_elevate_rate_limit(request, settings)

    uid_hmac = compute_admin_uid_hmac(uid, settings)
    cred = get_admin_credentials(settings, uid_hmac)
    if cred is None:
        await run_password_op(verify_dummy_password, body.admin_password, settings=settings)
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
        err_resp = JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "detail": {
                    "code": "admin_deactivated",
                    "message": "Admin access is deactivated. Reactivate and change password via server CLI.",
                    "attempts_remaining": 0,
                }
            },
            headers={"Cache-Control": "no-store"},
        )
        clear_admin_auth_cookie(err_resp, settings)
        return err_resp

    is_valid = await run_password_op(
        verify_password, cred["admin_password_hash"], body.admin_password, settings=settings
    )
    if not is_valid:
        attempts, deactivated_now = record_admin_failed_attempt(
            settings, uid_hmac, settings.ADMIN_MAX_FAILED_ATTEMPTS
        )
        if deactivated_now:
            log_auth_error(request, "admin_deactivated", uid=uid)
            logger.warning("admin_credentials_deactivated uid=%s attempts=%d", uid, attempts)
            err_resp = JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={
                    "detail": {
                        "code": "admin_deactivated",
                        "message": "Admin access deactivated after failed attempts. Reactivate and change password via server CLI.",
                        "attempts_remaining": 0,
                    }
                },
                headers={"Cache-Control": "no-store"},
            )
            clear_admin_auth_cookie(err_resp, settings)
            return err_resp

        log_auth_error(request, "invalid_admin_password", uid=uid)
        remaining = max(0, settings.ADMIN_MAX_FAILED_ATTEMPTS - attempts)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "invalid_admin_password",
                "message": "Invalid admin password",
                "attempts_remaining": remaining,
            },
            headers={"Cache-Control": "no-store"},
        )

    new_hash = None
    if needs_password_rehash(cred["admin_password_hash"]):
        new_hash = await run_password_op(hash_password, body.admin_password, settings=settings)
    reset_admin_failed_attempts(settings, uid_hmac, new_hash=new_hash)

    u_ver = get_user_session_version(settings, uid)
    a_ver = int(cred["admin_session_version"])
    token = create_admin_access_token(
        uid,
        settings,
        user_session_version=u_ver,
        admin_session_version=a_ver,
    )
    set_admin_auth_cookie(response, token, settings)
    logger.info("admin_session_elevated uid=%s", uid)
    return AdminElevateResponse(
        elevated=True,
        expires_in=settings.ADMIN_SESSION_EXPIRE_MINUTES * 60,
    )


@router.post(
    "/logout",
    response_model=AdminLogoutResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Выход из админ-сессии с сохранением обычной пользовательской сессии",
)
def admin_auth_logout(request: Request, response: Response):
    """Отзывает текущий 1-часовой admin_access_token и очищает cookie /admin."""
    settings = get_settings()
    response.headers["Cache-Control"] = "no-store"

    raw_admin = request.cookies.get(ADMIN_ACCESS_COOKIE_NAME)
    if raw_admin and len(raw_admin) <= 4096 and settings.ADMIN_JWT_SECRET_KEY:
        try:
            payload = decode_admin_access_token(raw_admin, settings)
            exp_dt = datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc)
            blacklist_admin_jti(settings, payload["jti"], to_utc_iso(exp_dt))
        except HTTPException:
            pass

    clear_admin_auth_cookie(response, settings)
    return AdminLogoutResponse(message="Admin session closed")


@router.get(
    "/verify",
    summary="Проверка активной 2-уровневой админ-сессии",
)
def admin_auth_verify(
    request: Request,
    response: Response,
    uid: str = Depends(require_admin_elevated),
):
    """Возвращает 200 только при валидных Level-1 (Role='Admin') и Level-2 (admin_access_token)."""
    response.headers["Cache-Control"] = "no-store"
    exp_ts = getattr(request.state, "admin_token_exp", None)
    expires_in = max(0, int(exp_ts) - int(time.time())) if exp_ts is not None else 0
    return {"elevated": True, "expires_in": expires_in}

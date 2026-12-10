"""FastAPI роутер авторизации: регистрация, вход, refresh, logout, me, check."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Callable

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials

from .admin_db import blacklist_admin_jti
from .config import AuthSettings, get_settings, validate_startup_settings
from .cookies import (
    ADMIN_ACCESS_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
    clear_admin_auth_cookie,
    clear_auth_cookies,
    set_auth_cookies,
)
from .db import (
    blacklist_access_jti,
    bump_user_session_version,
    cleanup_expired_tokens,
    create_user,
    from_utc_iso,
    get_refresh_token,
    get_user_auth_by_uid,
    get_user_by_login,
    get_user_by_uid,
    get_user_session_version,
    init_auth_db,
    is_refresh_family_terminated,
    maybe_cleanup_expired_tokens,
    prune_excess_user_refresh_families,
    revoke_all_user_refresh_tokens,
    revoke_refresh_family,
    revoke_refresh_token_by_hash,
    rotate_refresh_token,
    store_refresh_token,
    to_utc_iso,
    update_user_password_hash,
    utc_now,
)
from .dependencies import (
    bearer_scheme,
    extract_access_token,
    get_current_uid,
    log_auth_error,
    verify_csrf_origin,
)
from .models import (
    ChangePasswordRequest,
    ChangePasswordResponse,
    LoginRequest,
    LoginResponse,
    LogoutResponse,
    MeResponse,
    RefreshResponse,
    RegistResponse,
    RegistrationRequest,
)
from .rate_limit import (
    check_and_consume_registration_quota,
    check_login_allowed,
    check_refresh_invalid_allowed,
    get_client_ip,
    record_login_failure,
    record_login_success,
    record_refresh_invalid,
)
from .security import (
    create_access_token,
    decode_access_token,
    decode_admin_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    needs_password_rehash,
    run_password_op,
    verify_dummy_password,
    verify_password,
)

logger = logging.getLogger("cinema.auth.router")

_MAX_REFRESH_COOKIE_CHARS = 512


def _format_validation_message(exc: RequestValidationError) -> str:
    """Формирует безопасное сообщение об ошибке валидации без значений входных полей."""
    parts = []
    for err in exc.errors():
        loc = ".".join(str(item) for item in err.get("loc", []) if item != "body")
        msg = err.get("msg", "Invalid input")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) or "Validation error"


def _is_sqlite_lock_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


class AuthAPIRoute(APIRoute):
    """Локальный обработчик ошибок валидации и временных блокировок БД для роутов авторизации."""

    def get_route_handler(self) -> Callable:
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            try:
                return await original_route_handler(request)
            except RequestValidationError as exc:
                log_auth_error(request, "validation_error")
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content={
                        "detail": {
                            "code": "validation_error",
                            "message": _format_validation_message(exc),
                        }
                    },
                )
            except sqlite3.OperationalError as exc:
                if _is_sqlite_lock_error(exc):
                    log_auth_error(request, "db_busy")
                    return JSONResponse(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        content={
                            "detail": {
                                "code": "db_busy",
                                "message": "Database is temporarily busy, please retry",
                            }
                        },
                        headers={"Retry-After": "1"},
                    )
                raise

        return custom_route_handler


async def _periodic_cleanup_loop() -> None:
    """Фоновая периодическая очистка просроченных записей Refresh_Tokens и Access_Blacklist."""
    while True:
        try:
            settings = get_settings()
            interval = max(10, int(settings.CLEANUP_INTERVAL_SEC))
            await asyncio.sleep(interval)
            await asyncio.to_thread(maybe_cleanup_expired_tokens, settings)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("auth_periodic_cleanup_failed error=%s", type(exc).__name__)
            await asyncio.sleep(30)


@asynccontextmanager
async def auth_lifespan(app):
    """Инициализация настроек и БД авторизации при старте приложения + фоновая очистка."""
    settings = validate_startup_settings()
    init_auth_db(settings)
    cleanup_task = asyncio.create_task(_periodic_cleanup_loop())
    try:
        yield
    finally:
        cleanup_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cleanup_task


router = APIRouter(route_class=AuthAPIRoute, lifespan=auth_lifespan, tags=["Auth"])


def _refresh_invalid_response(
    request: Request,
    settings: AuthSettings,
    uid: str | None = None,
) -> JSONResponse:
    log_auth_error(request, "refresh_invalid", uid=uid)
    err_response = JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={
            "detail": {
                "code": "refresh_invalid",
                "message": "Invalid or expired refresh token",
            }
        },
    )
    clear_auth_cookies(err_response, settings)
    return err_response


def _evaluate_revoked_refresh(
    request: Request,
    response: Response,
    settings: AuthSettings,
    row,
    now: datetime,
    now_iso: str,
) -> RefreshResponse | JSONResponse:
    uid = row["uid"]
    family_id = row["family_id"]

    if not row["replaced_by"]:
        # Токен отозван при logout или отзыве семейства: семейство не трогаем
        return _refresh_invalid_response(request, settings, uid=uid)

    if is_refresh_family_terminated(settings, family_id):
        return _refresh_invalid_response(request, settings, uid=uid)

    revoked_at = from_utc_iso(row["revoked_at"])
    elapsed = (now - revoked_at).total_seconds()
    if elapsed <= settings.REFRESH_REUSE_GRACE_SECONDS:
        user = get_user_by_uid(settings, uid)
        if user is None:
            return _refresh_invalid_response(request, settings, uid=uid)
        access_token = create_access_token(user["UID"], user["Role"], settings)
        set_auth_cookies(response, access_token=access_token, refresh_token=None, settings=settings)
        return RefreshResponse(expires_in=settings.ACCESS_EXPIRE_MINUTES * 60)

    logger.warning(
        "refresh_reuse_detected ts=%s uid=%s family_id=%s",
        now_iso,
        uid,
        family_id,
    )
    revoke_refresh_family(settings, family_id, now_iso)
    return _refresh_invalid_response(request, settings, uid=uid)


@router.post(
    "/registration",
    response_model=RegistResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Регистрация нового пользователя",
)
async def registration(request: Request, payload: RegistrationRequest):
    """Создаёт учётную запись пользователя с ролью User и Argon2id хэшем."""
    settings = get_settings()
    client_ip = get_client_ip(request, settings)
    check_and_consume_registration_quota(client_ip, settings)

    password_hash = await run_password_op(hash_password, payload.password, settings=settings)
    uid = await asyncio.to_thread(create_user, settings, payload.username, password_hash)
    if uid is None:
        log_auth_error(request, "username_taken")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "username_taken", "message": "Username is already taken"},
        )
    logger.info("user_registered ts=%s uid=%s", to_utc_iso(utc_now()), uid)
    return RegistResponse(server_answer=True)


def _persist_login_refresh_session(
    settings: AuthSettings,
    refresh_hash: str,
    uid: str,
    family_id: str,
    refresh_expires_iso: str,
    now_iso: str,
) -> None:
    store_refresh_token(
        settings=settings,
        token_hash=refresh_hash,
        uid=uid,
        family_id=family_id,
        expires_at=refresh_expires_iso,
        created_at=now_iso,
    )
    prune_excess_user_refresh_families(
        settings=settings,
        uid=uid,
        now_iso=now_iso,
        max_families=settings.MAX_ACTIVE_REFRESH_FAMILIES_PER_USER,
    )


@router.post(
    "/login",
    response_model=LoginResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Вход пользователя и установка httpOnly cookie",
)
async def login(request: Request, response: Response, payload: LoginRequest):
    """Проверяет учётные данные с защитой от перебора и ограничением параллельных Argon2id."""
    settings = get_settings()
    client_ip = get_client_ip(request, settings)
    check_login_allowed(client_ip, payload.username, settings)

    user = await asyncio.to_thread(get_user_by_login, settings, payload.username)
    if user is None:
        await run_password_op(verify_dummy_password, payload.password, settings=settings)
        record_login_failure(client_ip, payload.username, settings)
        log_auth_error(request, "invalid_credentials")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "invalid_credentials", "message": "Invalid username or password"},
        )

    password_ok = await run_password_op(
        verify_password, user["Password"], payload.password, settings=settings
    )
    if not password_ok:
        record_login_failure(client_ip, payload.username, settings)
        log_auth_error(request, "invalid_credentials", uid=user["UID"])
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "invalid_credentials", "message": "Invalid username or password"},
        )

    record_login_success(client_ip, payload.username)

    if needs_password_rehash(user["Password"]):
        new_hash = await run_password_op(hash_password, payload.password, settings=settings)
        await asyncio.to_thread(update_user_password_hash, settings, user["UID"], new_hash)

    await asyncio.to_thread(maybe_cleanup_expired_tokens, settings)

    now = utc_now()
    now_iso = to_utc_iso(now)
    refresh_expires_iso = to_utc_iso(now + timedelta(days=settings.REFRESH_EXPIRE_DAYS))

    session_version = await asyncio.to_thread(get_user_session_version, settings, user["UID"])
    access_token = create_access_token(
        user["UID"], user["Role"], settings, session_version=session_version
    )
    refresh_token = generate_refresh_token()
    refresh_hash = hash_refresh_token(refresh_token)
    family_id = str(uuid.uuid4())

    await asyncio.to_thread(
        _persist_login_refresh_session,
        settings,
        refresh_hash,
        user["UID"],
        family_id,
        refresh_expires_iso,
        now_iso,
    )
    set_auth_cookies(response, access_token=access_token, refresh_token=refresh_token, settings=settings)

    logger.info("user_logged_in ts=%s uid=%s", now_iso, user["UID"])
    return LoginResponse(
        username=user["Login"],
        role=user["Role"],
        expires_in=settings.ACCESS_EXPIRE_MINUTES * 60,
        message="Login successful",
    )


@router.post(
    "/refresh",
    response_model=RefreshResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Ротация refresh-токена и обновление access cookie",
)
def refresh_tokens(request: Request, response: Response):
    """Обновляет access и refresh cookie с поддержкой grace-окна и защитой от повторного использования."""
    settings = get_settings()
    client_ip = get_client_ip(request, settings)
    check_refresh_invalid_allowed(client_ip, settings)

    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    if not raw_refresh or len(raw_refresh) > _MAX_REFRESH_COOKIE_CHARS:
        record_refresh_invalid(client_ip, settings)
        return _refresh_invalid_response(request, settings)

    token_hash = hash_refresh_token(raw_refresh)
    row = get_refresh_token(settings, token_hash)
    if row is None:
        record_refresh_invalid(client_ip, settings)
        return _refresh_invalid_response(request, settings)

    now = utc_now()
    now_iso = to_utc_iso(now)
    uid = row["uid"]

    if from_utc_iso(row["expires_at"]) <= now:
        record_refresh_invalid(client_ip, settings)
        return _refresh_invalid_response(request, settings, uid=uid)

    if row["revoked_at"] is not None:
        res = _evaluate_revoked_refresh(request, response, settings, row, now, now_iso)
        if isinstance(res, JSONResponse) and res.status_code == status.HTTP_401_UNAUTHORIZED:
            record_refresh_invalid(client_ip, settings)
        return res

    user = get_user_by_uid(settings, uid)
    if user is None:
        record_refresh_invalid(client_ip, settings)
        return _refresh_invalid_response(request, settings, uid=uid)

    new_refresh_token = generate_refresh_token()
    new_refresh_hash = hash_refresh_token(new_refresh_token)
    new_expires_iso = to_utc_iso(now + timedelta(days=settings.REFRESH_EXPIRE_DAYS))

    rotated = rotate_refresh_token(
        settings=settings,
        old_hash=token_hash,
        new_hash=new_refresh_hash,
        uid=uid,
        family_id=row["family_id"],
        expires_at=new_expires_iso,
        now_iso=now_iso,
    )

    if not rotated:
        # Параллельный запрос успел выполнить ротацию первым
        reread = get_refresh_token(settings, token_hash)
        if reread is None or reread["revoked_at"] is None:
            record_refresh_invalid(client_ip, settings)
            return _refresh_invalid_response(request, settings, uid=uid)
        res = _evaluate_revoked_refresh(request, response, settings, reread, now, now_iso)
        if isinstance(res, JSONResponse) and res.status_code == status.HTTP_401_UNAUTHORIZED:
            record_refresh_invalid(client_ip, settings)
        return res

    maybe_cleanup_expired_tokens(settings)

    session_version = get_user_session_version(settings, user["UID"])
    new_access_token = create_access_token(
        user["UID"], user["Role"], settings, session_version=session_version
    )
    set_auth_cookies(
        response,
        access_token=new_access_token,
        refresh_token=new_refresh_token,
        settings=settings,
    )
    return RefreshResponse(expires_in=settings.ACCESS_EXPIRE_MINUTES * 60)


@router.post(
    "/logout",
    response_model=LogoutResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Выход из аккаунта с отзывом токенов и очисткой cookie",
)
def logout(
    request: Request,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
):
    """Не требует активного access-токена: отзывает refresh, блокирует валидный jti access и очищает cookie."""
    settings = get_settings()
    now_iso = to_utc_iso(utc_now())

    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    if raw_refresh and len(raw_refresh) <= _MAX_REFRESH_COOKIE_CHARS:
        revoke_refresh_token_by_hash(settings, hash_refresh_token(raw_refresh), now_iso)

    access_role = None
    access_token = extract_access_token(request, credentials)
    if access_token and len(access_token) <= 4096:
        try:
            payload = decode_access_token(access_token, settings)
            access_role = payload.get("role")
            exp_dt = datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc)
            blacklist_access_jti(settings, payload["jti"], to_utc_iso(exp_dt))
        except HTTPException:
            pass

    clear_auth_cookies(response, settings)
    raw_admin = request.cookies.get(ADMIN_ACCESS_COOKIE_NAME)
    if raw_admin and len(raw_admin) <= 4096 and settings.ADMIN_JWT_SECRET_KEY:
        try:
            admin_payload = decode_admin_access_token(raw_admin, settings)
            admin_exp = datetime.fromtimestamp(int(admin_payload["exp"]), tz=timezone.utc)
            blacklist_admin_jti(settings, admin_payload["jti"], to_utc_iso(admin_exp))
        except HTTPException:
            pass
    if raw_admin is not None or access_role == "Admin":
        clear_admin_auth_cookie(response, settings)
    return LogoutResponse(message="Logout successful")


@router.post(
    "/logout-all",
    response_model=LogoutResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Выход со всех устройств",
)
def logout_all(
    request: Request,
    response: Response,
    uid: str = Depends(get_current_uid),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
):
    """Отзывает все refresh-токены текущего пользователя и очищает cookie."""
    settings = get_settings()
    now_iso = to_utc_iso(utc_now())
    revoke_all_user_refresh_tokens(settings, uid, now_iso)
    bump_user_session_version(settings, uid)

    access_token = extract_access_token(request, credentials)
    if access_token and len(access_token) <= 4096:
        try:
            payload = decode_access_token(access_token, settings)
            exp_dt = datetime.fromtimestamp(int(payload["exp"]), tz=timezone.utc)
            blacklist_access_jti(settings, payload["jti"], to_utc_iso(exp_dt))
        except HTTPException:
            pass

    clear_auth_cookies(response, settings)
    user_row = get_user_by_uid(settings, uid)
    if (user_row is not None and user_row["Role"] == "Admin") or (
        ADMIN_ACCESS_COOKIE_NAME in request.cookies
    ):
        clear_admin_auth_cookie(response, settings)
    logger.info("user_logged_out_all ts=%s uid=%s", now_iso, uid)
    return LogoutResponse(message="All sessions logged out")


@router.post(
    "/change-password",
    response_model=ChangePasswordResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Смена пароля с завершением остальных сессий",
)
async def change_password(
    request: Request,
    response: Response,
    body: ChangePasswordRequest,
    uid: str = Depends(get_current_uid),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
):
    """Проверяет текущий пароль, обновляет хэш, отзывает чужие сессии и перевыпускает cookie."""
    settings = get_settings()
    response.headers["Cache-Control"] = "no-store"

    user = await asyncio.to_thread(get_user_auth_by_uid, settings, uid)
    if user is None:
        log_auth_error(request, "token_invalid", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_invalid", "message": "User no longer exists"},
        )

    ok = await run_password_op(verify_password, user["Password"], body.current_password, settings=settings)
    if not ok:
        log_auth_error(request, "invalid_credentials", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "invalid_current_password", "message": "Неверный текущий пароль."},
        )

    if body.new_password == body.current_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "same_password", "message": "Новый пароль должен отличаться от текущего."},
        )

    new_hash = await run_password_op(hash_password, body.new_password, settings=settings)
    now_dt = utc_now()
    now_iso = to_utc_iso(now_dt)

    await asyncio.to_thread(update_user_password_hash, settings, uid, new_hash)
    await asyncio.to_thread(revoke_all_user_refresh_tokens, settings, uid, now_iso)
    new_ver = await asyncio.to_thread(bump_user_session_version, settings, uid)

    old_access = extract_access_token(request, credentials)
    if old_access and len(old_access) <= 4096:
        try:
            old_payload = decode_access_token(old_access, settings)
            exp_dt = datetime.fromtimestamp(int(old_payload["exp"]), tz=timezone.utc)
            blacklist_access_jti(settings, old_payload["jti"], to_utc_iso(exp_dt))
        except HTTPException:
            pass

    new_refresh = generate_refresh_token()
    refresh_expires_iso = to_utc_iso(now_dt + timedelta(days=settings.REFRESH_EXPIRE_DAYS))
    await asyncio.to_thread(
        _persist_login_refresh_session,
        settings,
        hash_refresh_token(new_refresh),
        uid,
        str(uuid.uuid4()),
        refresh_expires_iso,
        now_iso,
    )
    new_access = create_access_token(uid, user["Role"], settings, session_version=new_ver)
    set_auth_cookies(response, access_token=new_access, refresh_token=new_refresh, settings=settings)

    if user["Role"] == "Admin" or ADMIN_ACCESS_COOKIE_NAME in request.cookies:
        clear_admin_auth_cookie(response, settings)

    logger.info("user_password_changed ts=%s uid=%s", now_iso, uid)
    return ChangePasswordResponse(
        message="Password updated",
        expires_in=settings.ACCESS_EXPIRE_MINUTES * 60,
    )


@router.get(
    "/me",
    response_model=MeResponse,
    summary="Данные текущего пользователя",
)
def me(request: Request, uid: str = Depends(get_current_uid)):
    """Возвращает username, role и остаток TTL (expires_in) текущего пользователя; UID не отдаётся."""
    settings = get_settings()
    user = get_user_by_uid(settings, uid)
    if user is None:
        log_auth_error(request, "token_invalid", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "token_invalid", "message": "User no longer exists"},
        )
    exp_ts = getattr(request.state, "access_token_exp", None)
    expires_in = (
        max(0, int(exp_ts) - int(time.time()))
        if exp_ts is not None
        else settings.ACCESS_EXPIRE_MINUTES * 60
    )
    return MeResponse(username=user["Login"], role=user["Role"], expires_in=expires_in)


@router.get(
    "/check",
    status_code=status.HTTP_200_OK,
    summary="Проверка авторизации для Nginx auth_request",
)
async def auth_check(uid: str = Depends(get_current_uid)):
    """Возвращает 200 без тела при валидном access-токене, иначе 401 (без обращения к SQLite)."""
    return Response(status_code=status.HTTP_200_OK)

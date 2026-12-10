"""FastAPI роутер пользовательских данных (прогресс, история, избранное, смотреть позже, импорт)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Callable, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute

from auth.config import get_settings
from auth.dependencies import get_current_uid, verify_csrf_origin
from backend.config import settings as backend_settings
from recommendations.hooks import (
    emit_favorite_added,
    emit_favorite_removed,
    emit_progress_saved,
    emit_watch_later_added,
    emit_watch_later_removed,
)

from .db import (
    EpisodeNotFoundError,
    InvalidPositionError,
    ListLimitReachedError,
    MovieNotFoundError,
    UserNotFoundError,
    add_to_user_list,
    clear_history,
    delete_history_item,
    disable_share,
    enable_share,
    get_history_paginated,
    get_progress,
    get_public_favorites_by_token,
    get_share_status,
    get_user_list_ids,
    get_user_list_paginated,
    import_user_data,
    init_user_data_db,
    regenerate_share,
    remove_from_user_list,
    save_progress,
    to_utc_iso,
    utc_now,
)
from .models import (
    DeleteResponse,
    IdsResponse,
    ImportRequest,
    ImportResponse,
    ListActionResponse,
    PaginatedMoviesResponse,
    ProgressResponse,
    ProgressUpdateRequest,
    ShareStatusResponse,
)
from .android_instrument import (
    AndroidFilmItem,
    InvalidEpisodeQueryError,
    MobileProfileResponse,
    VideoFileNotFoundError,
    get_android_film_detail,
    get_android_films,
    get_mobile_profile,
    resolve_android_video_path,
)

logger = logging.getLogger("cinema.user_data.router")

_MAX_LOG_BUCKETS = 512
_log_lock = threading.Lock()
_log_buckets: OrderedDict[str, list] = OrderedDict()


def reset_user_data_log_limiter() -> None:
    """Сбрасывает счётчик ограничителя логов (для тестов)."""
    with _log_lock:
        _log_buckets.clear()


def _should_log_error(key: str, rate_per_sec: float, burst: int) -> tuple[bool, int]:
    now = time.monotonic()
    with _log_lock:
        bucket = _log_buckets.get(key)
        if bucket is None:
            bucket = [float(burst), now, 0]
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


def _sanitize_endpoint_path(path: str) -> str:
    if path.startswith("/api/public/favorites/"):
        return "/api/public/favorites/<redacted>"
    return path


def log_user_data_error(request: Request, code: str, uid: Optional[str] = None) -> None:
    """Логирует отказ с ограничением частоты, подсчётом подавленных и без секретов/токенов."""
    try:
        settings = get_settings()
        rate = settings.LOG_ERROR_RATE_PER_SEC
        burst = settings.LOG_ERROR_BURST
    except Exception:
        rate, burst = 5.0, 10

    safe_path = _sanitize_endpoint_path(request.url.path)
    key = f"{safe_path}|{code}"
    allowed, suppressed = _should_log_error(key, rate, burst)
    if not allowed:
        return

    logger.warning(
        "user_data_error ts=%s uid=%s endpoint=%s method=%s code=%s suppressed=%d",
        to_utc_iso(utc_now()),
        uid or "-",
        safe_path,
        request.method,
        code,
        suppressed,
    )


def _format_validation_message(exc: RequestValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(item) for item in err.get("loc", []) if item != "body")
        msg = err.get("msg", "Invalid input")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) or "Validation error"


def _is_sqlite_lock_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


class UserDataAPIRoute(APIRoute):
    """Единая обработка ошибок валидации (400) и блокировки SQLite (503) для user_data."""

    def get_route_handler(self) -> Callable:
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            try:
                return await original_route_handler(request)
            except RequestValidationError as exc:
                log_user_data_error(request, "validation_error")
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
                    log_user_data_error(request, "db_busy")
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


@asynccontextmanager
async def user_data_lifespan(app):
    """Идемпотентно применяет схему и индексы user_data при старте приложения."""
    await asyncio.to_thread(init_user_data_db)
    yield


router = APIRouter(route_class=UserDataAPIRoute, lifespan=user_data_lifespan, tags=["User Data"])
user_router = APIRouter(prefix="/user", route_class=UserDataAPIRoute, tags=["User Data"])


def _raise_user_not_found(request: Request, uid: str) -> None:
    log_user_data_error(request, "token_invalid", uid=uid)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"code": "token_invalid", "message": "User no longer exists"},
    )


# ==============================================================================
# ПРОГРЕСС И ИСТОРИЯ ПРОСМОТРА
# ==============================================================================

@user_router.get(
    "/progress/{movie_id}",
    response_model=ProgressResponse,
    summary="Получить сохранённую позицию просмотра фильма",
)
async def get_movie_progress(
    request: Request,
    movie_id: int = PathParam(..., ge=1),
    season: Optional[int] = Query(None, ge=1),
    episode: Optional[int] = Query(None, ge=1),
    uid: str = Depends(get_current_uid),
):
    if (season is None) != (episode is None):
        log_user_data_error(request, "validation_error", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "validation_error",
                "message": "Both season and episode must be provided together",
            },
        )
    settings = get_settings()
    return await asyncio.to_thread(get_progress, settings, uid, movie_id, season, episode)


@user_router.post(
    "/progress",
    response_model=ProgressResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Сохранить текущую позицию просмотра фильма (UPSERT)",
)
async def update_movie_progress(
    request: Request,
    payload: ProgressUpdateRequest,
    uid: str = Depends(get_current_uid),
):
    settings = get_settings()
    try:
        result = await asyncio.to_thread(
            save_progress,
            settings,
            uid,
            payload.movie_id,
            payload.position,
            payload.season,
            payload.episode,
        )
    except MovieNotFoundError:
        log_user_data_error(request, "movie_not_found", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "movie_not_found", "message": "Movie not found"},
        )
    except EpisodeNotFoundError:
        log_user_data_error(request, "episode_not_found", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "episode_not_found", "message": "Episode not found"},
        )
    except InvalidPositionError as exc:
        log_user_data_error(request, "validation_error", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "validation_error",
                "message": f"Position must be between 0 and {exc.max_position}",
            },
        )
    except UserNotFoundError:
        _raise_user_not_found(request, uid)

    await emit_progress_saved(
        uid,
        payload.movie_id,
        payload.position,
        finished=bool(result.get("finished")),
        is_series_episode=(payload.season is not None and payload.episode is not None),
    )
    return result


@user_router.get(
    "/history",
    response_model=PaginatedMoviesResponse,
    summary="История просмотра с пагинацией и сортировкой по Updated_At DESC",
)
async def list_history(
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0, le=100_000),
    unfinished_only: bool = Query(False),
    uid: str = Depends(get_current_uid),
):
    settings = get_settings()
    return await asyncio.to_thread(
        get_history_paginated,
        settings,
        uid,
        limit,
        offset,
        unfinished_only,
    )


@user_router.delete(
    "/history/{movie_id}",
    response_model=DeleteResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Удалить один фильм из истории просмотра",
)
async def remove_history_item(
    movie_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    settings = get_settings()
    deleted = await asyncio.to_thread(delete_history_item, settings, uid, movie_id)
    return DeleteResponse(deleted=deleted, deleted_count=1 if deleted else 0)


@user_router.delete(
    "/history",
    response_model=DeleteResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Полностью очистить историю просмотра пользователя",
)
async def clear_user_history(uid: str = Depends(get_current_uid)):
    settings = get_settings()
    count = await asyncio.to_thread(clear_history, settings, uid)
    return DeleteResponse(deleted=count > 0, deleted_count=count)


# ==============================================================================
# ИЗБРАННОЕ И «СМОТРЕТЬ ПОЗЖЕ» (ОБЩИЕ ХЕЛПЕРЫ)
# ==============================================================================

async def _handle_list_paginated(uid: str, list_kind: str, limit: int, offset: int) -> dict:
    settings = get_settings()
    return await asyncio.to_thread(get_user_list_paginated, settings, uid, list_kind, limit, offset)


async def _handle_list_ids(uid: str, list_kind: str) -> IdsResponse:
    settings = get_settings()
    ids = await asyncio.to_thread(get_user_list_ids, settings, uid, list_kind)
    return IdsResponse(ids=ids)


async def _handle_list_add(
    request: Request,
    uid: str,
    list_kind: str,
    movie_id: int,
) -> ListActionResponse:
    settings = get_settings()
    try:
        added = await asyncio.to_thread(add_to_user_list, settings, uid, list_kind, movie_id)
    except MovieNotFoundError:
        log_user_data_error(request, "movie_not_found", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "movie_not_found", "message": "Movie not found"},
        )
    except ListLimitReachedError as exc:
        log_user_data_error(request, "limit_reached", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "limit_reached",
                "message": f"Maximum limit of {exc.limit} items reached",
            },
        )
    except UserNotFoundError:
        _raise_user_not_found(request, uid)
    if added:
        if list_kind == "favorites":
            await emit_favorite_added(uid, movie_id)
        elif list_kind == "watch_later":
            await emit_watch_later_added(uid, movie_id)
    return ListActionResponse(movie_id=movie_id, active=True)


async def _handle_list_remove(uid: str, list_kind: str, movie_id: int) -> ListActionResponse:
    settings = get_settings()
    removed = await asyncio.to_thread(remove_from_user_list, settings, uid, list_kind, movie_id)
    if removed:
        if list_kind == "favorites":
            await emit_favorite_removed(uid, movie_id)
        elif list_kind == "watch_later":
            await emit_watch_later_removed(uid, movie_id)
    return ListActionResponse(movie_id=movie_id, active=False)


# --- Избранное ---

@user_router.get(
    "/favorites",
    response_model=PaginatedMoviesResponse,
    summary="Список избранных фильмов с пагинацией",
)
async def list_favorites(
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0, le=100_000),
    uid: str = Depends(get_current_uid),
):
    return await _handle_list_paginated(uid, "favorites", limit, offset)


@user_router.get(
    "/favorites/ids",
    response_model=IdsResponse,
    summary="Список ID всех избранных фильмов пользователя (до 500)",
)
async def list_favorite_ids(uid: str = Depends(get_current_uid)):
    return await _handle_list_ids(uid, "favorites")


@user_router.put(
    "/favorites/{movie_id}",
    response_model=ListActionResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Идемпотентное добавление фильма в избранное",
)
async def add_favorite(
    request: Request,
    movie_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    return await _handle_list_add(request, uid, "favorites", movie_id)


@user_router.delete(
    "/favorites/{movie_id}",
    response_model=ListActionResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Удаление фильма из избранного",
)
async def remove_favorite(
    movie_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    return await _handle_list_remove(uid, "favorites", movie_id)


# --- Смотреть позже ---

@user_router.get(
    "/watch-later",
    response_model=PaginatedMoviesResponse,
    summary="Список фильмов «Смотреть позже» с пагинацией",
)
async def list_watch_later(
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0, le=100_000),
    uid: str = Depends(get_current_uid),
):
    return await _handle_list_paginated(uid, "watch_later", limit, offset)


@user_router.get(
    "/watch-later/ids",
    response_model=IdsResponse,
    summary="Список ID всех фильмов «Смотреть позже» (до 500)",
)
async def list_watch_later_ids(uid: str = Depends(get_current_uid)):
    return await _handle_list_ids(uid, "watch_later")


@user_router.put(
    "/watch-later/{movie_id}",
    response_model=ListActionResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Идемпотентное добавление фильма в «Смотреть позже»",
)
async def add_watch_later(
    request: Request,
    movie_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    return await _handle_list_add(request, uid, "watch_later", movie_id)


@user_router.delete(
    "/watch-later/{movie_id}",
    response_model=ListActionResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Удаление фильма из «Смотреть позже»",
)
async def remove_watch_later(
    movie_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    return await _handle_list_remove(uid, "watch_later", movie_id)


# ==============================================================================
# ОДНОРАЗОВЫЙ ИМПОРТ ЛОКАЛЬНЫХ ДАННЫХ
# ==============================================================================

@user_router.post(
    "/import",
    response_model=ImportResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Одноразовый пакетный перенос локальных данных пользователя на сервер",
)
async def import_local_data(
    request: Request,
    payload: ImportRequest,
    uid: str = Depends(get_current_uid),
):
    settings = get_settings()
    try:
        return await asyncio.to_thread(
            import_user_data,
            settings,
            uid,
            payload.favorites,
            payload.watch_later,
            payload.history,
        )
    except UserNotFoundError:
        _raise_user_not_found(request, uid)


# ==============================================================================
# ПУБЛИЧНЫЙ ДОСТУП К «ИЗБРАННОМУ» ПО ССЫЛКЕ
# ==============================================================================

@user_router.get(
    "/share",
    response_model=ShareStatusResponse,
    summary="Получить статус публичной ссылки избранного",
)
async def read_share_status(
    request: Request,
    response: Response,
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        return await asyncio.to_thread(get_share_status, settings, uid)
    except UserNotFoundError:
        _raise_user_not_found(request, uid)


@user_router.post(
    "/share/enable",
    response_model=ShareStatusResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Включить публичный доступ по ссылке к избранному",
)
async def enable_favorites_share(
    request: Request,
    response: Response,
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        return await asyncio.to_thread(enable_share, settings, uid)
    except UserNotFoundError:
        _raise_user_not_found(request, uid)


@user_router.post(
    "/share/disable",
    response_model=ShareStatusResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Выключить публичный доступ по ссылке к избранному",
)
async def disable_favorites_share(
    request: Request,
    response: Response,
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        return await asyncio.to_thread(disable_share, settings, uid)
    except UserNotFoundError:
        _raise_user_not_found(request, uid)


@user_router.post(
    "/share/regenerate",
    response_model=ShareStatusResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Перевыпустить публичную ссылку избранного (аннулирует прежнюю)",
)
async def regenerate_favorites_share(
    request: Request,
    response: Response,
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        return await asyncio.to_thread(regenerate_share, settings, uid)
    except UserNotFoundError:
        _raise_user_not_found(request, uid)


public_router = APIRouter(prefix="/public", route_class=UserDataAPIRoute, tags=["Public Share"])


@public_router.get(
    "/favorites/{token}",
    response_model=PaginatedMoviesResponse,
    summary="Публичное чтение избранного по токену (без UID/логина)",
)
async def read_public_favorites(
    request: Request,
    response: Response,
    token: str = PathParam(..., min_length=1, max_length=128),
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0, le=100_000),
):
    settings = get_settings()
    result = await asyncio.to_thread(get_public_favorites_by_token, settings, token, limit, offset)
    if result is None:
        log_user_data_error(request, "share_not_found")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "share_not_found", "message": "Shared list not found"},
        )
    response.headers["Cache-Control"] = "public, max-age=15"
    return result


android_router = APIRouter(route_class=UserDataAPIRoute, tags=["Android Mobile"])


@android_router.get(
    "/mobile/profile",
    response_model=MobileProfileResponse,
    summary="Профиль пользователя для Android с идентификатором владельца загрузок",
)
async def read_mobile_profile(
    request: Request,
    response: Response,
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        return await get_mobile_profile(settings, uid)
    except UserNotFoundError:
        _raise_user_not_found(request, uid)


@android_router.get(
    "/films",
    response_model=List[AndroidFilmItem],
    summary="Каталог фильмов и серий для Android-приложения",
)
async def read_android_films(
    request: Request,
    response: Response,
    section: Optional[Literal["films", "series"]] = Query(default=None),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    return await get_android_films(settings, str(request.base_url), section)


@android_router.get(
    "/films/{film_id}",
    response_model=AndroidFilmItem,
    summary="Карточка фильма или серии для Android-приложения",
)
async def read_android_film_detail(
    request: Request,
    response: Response,
    film_id: int = PathParam(..., ge=1),
    season: Optional[int] = Query(default=None, ge=1),
    episode: Optional[int] = Query(default=None, ge=1),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        return await get_android_film_detail(
            settings,
            str(request.base_url),
            film_id,
            season,
            episode,
        )
    except InvalidEpisodeQueryError:
        log_user_data_error(request, "invalid_episode_query", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Укажите сезон и номер серии",
        )
    except MovieNotFoundError:
        log_user_data_error(request, "movie_not_found", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Фильм не найден",
        )
    except EpisodeNotFoundError:
        log_user_data_error(request, "episode_not_found", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Серия не найдена",
        )


@android_router.api_route(
    "/video/{file_path:path}",
    methods=["GET", "HEAD"],
    include_in_schema=False,
)
async def stream_android_video(
    request: Request,
    file_path: str,
    uid: str = Depends(get_current_uid),
):
    """Отдаёт защищённый видеофайл для Android (поддерживает HTTP Range и .mp4/.webm)."""
    try:
        target = await resolve_android_video_path(backend_settings.MEDIA_DIR, file_path)
    except VideoFileNotFoundError:
        log_user_data_error(request, "video_not_found", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Video not found",
        )
    return FileResponse(target, headers={"Cache-Control": "private, no-store"})


router.include_router(user_router)
router.include_router(public_router)
router.include_router(android_router)

from .shorts_router import shorts_router

router.include_router(shorts_router)

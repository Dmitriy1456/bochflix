"""FastAPI роутеры системы шортов и баллов фильма."""

from __future__ import annotations

import asyncio
from collections import deque
import threading
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query, Request, Response, status

from auth.config import get_settings
from auth.dependencies import get_current_uid, get_optional_uid, require_admin, verify_csrf_origin
from recommendations.hooks import (
    emit_short_reaction,
    emit_short_saved,
    emit_short_shared,
    emit_short_unsaved,
)

from .db import ListLimitReachedError, MovieNotFoundError, UserNotFoundError
from .models import IdsResponse
from .router import UserDataAPIRoute, _raise_user_not_found, log_user_data_error
from .shorts_db import (
    InvalidShortPathError,
    ShortFileNotFoundError,
    ShortNotFoundError,
    ShortPathExistsError,
    admin_create_short,
    admin_delete_short,
    apply_short_reaction,
    clear_shorts_history,
    get_movie_points,
    get_saved_short_ids,
    get_saved_shorts_paginated,
    get_short_by_id,
    get_shorts_feed,
    get_shorts_history_paginated,
    record_short_history,
    remove_short_history_item,
    save_short_with_movie_id,
    share_short_with_movie_id,
    unsave_short_with_movie_id,
)
from .shorts_models import (
    AdminShortCreateRequest,
    AdminShortDeleteResponse,
    MoviePointsResponse,
    SavedShortsPaginatedResponse,
    ShortCardResponse,
    ShortHistoryDeleteResponse,
    ShortHistoryRecordResponse,
    ShortReactionRequest,
    ShortReactionResponse,
    ShortSaveResponse,
    ShortShareResponse,
    ShortsFeedResponse,
    ShortsHistoryPaginatedResponse,
)

shorts_router = APIRouter(route_class=UserDataAPIRoute, tags=["Shorts"])

_FEED_RATE_WINDOW_SEC = 5.0
_FEED_RATE_MAX_REQ = 45
_FEED_RATE_BUCKETS: dict[str, deque[float]] = {}
_FEED_RATE_LOCK = threading.Lock()


def _extract_client_ip(request: Request) -> str:
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _enforce_shorts_feed_rate_limit(request: Request) -> None:
    """Анти-флуд ограничение на уровне FastAPI (защита от шторма перезагрузок при прямых запросах)."""
    client_ip = _extract_client_ip(request)
    if client_ip == "testclient":
        return

    now = time.monotonic()
    cutoff = now - _FEED_RATE_WINDOW_SEC
    with _FEED_RATE_LOCK:
        if len(_FEED_RATE_BUCKETS) > 2048:
            stale = [k for k, dq in _FEED_RATE_BUCKETS.items() if not dq or dq[-1] < cutoff]
            for k in stale:
                _FEED_RATE_BUCKETS.pop(k, None)

        bucket = _FEED_RATE_BUCKETS.setdefault(client_ip, deque())
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= _FEED_RATE_MAX_REQ:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "code": "rate_limited",
                    "message": "Too many feed requests, please wait a few seconds",
                },
                headers={"Retry-After": "3"},
            )
        bucket.append(now)


def _raise_short_not_found(request: Request, uid: Optional[str] = None) -> None:
    log_user_data_error(request, "short_not_found", uid=uid)
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"code": "short_not_found", "message": "Short not found"},
    )


# ==============================================================================
# ЭТАП 2: ПУБЛИЧНЫЕ РУЧКИ (get_optional_uid)
# ==============================================================================

@shorts_router.get(
    "/shorts/feed",
    response_model=ShortsFeedResponse,
    summary="Лента шортов с курсорной пагинацией и детерминированным seed",
)
async def read_shorts_feed(
    request: Request,
    response: Response,
    movie_id: Optional[int] = Query(None, ge=1, description="Приоритизировать шорты указанного фильма"),
    seed: Optional[int] = Query(None, ge=0, le=2_147_483_647, description="Seed детерминированного порядка"),
    cursor: int = Query(0, ge=0, le=10_000_000, description="Позиция в итоговом порядке"),
    limit: int = Query(10, ge=1, le=50, description="Размер страницы (1..50)"),
    uid: Optional[str] = Depends(get_optional_uid),
):
    _enforce_shorts_feed_rate_limit(request)
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    return await asyncio.to_thread(
        get_shorts_feed,
        settings,
        uid,
        movie_id,
        seed,
        cursor,
        limit,
    )


@shorts_router.get(
    "/shorts/{shorts_id}",
    response_model=ShortCardResponse,
    summary="Получение карточки одного шорта по ID",
)
async def read_short_detail(
    request: Request,
    response: Response,
    shorts_id: int = PathParam(..., ge=1),
    uid: Optional[str] = Depends(get_optional_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    card = await asyncio.to_thread(get_short_by_id, settings, shorts_id, uid)
    if card is None:
        _raise_short_not_found(request, uid=uid)
    return card


@shorts_router.get(
    "/movies/{movie_id}/points",
    response_model=MoviePointsResponse,
    summary="Получить публичный счёт фильма (баллы за реакции на его шорты)",
)
async def read_movie_points(
    request: Request,
    response: Response,
    movie_id: int = PathParam(..., ge=1),
    uid: Optional[str] = Depends(get_optional_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        points = await asyncio.to_thread(get_movie_points, settings, movie_id)
    except MovieNotFoundError:
        log_user_data_error(request, "movie_not_found", uid=uid)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "movie_not_found", "message": "Movie not found"},
        )
    return MoviePointsResponse(movie_id=movie_id, points=points)


# ==============================================================================
# ЭТАП 3 И 3A: РУЧКИ С АВТОРИЗАЦИЕЙ (get_current_uid + verify_csrf_origin)
# ==============================================================================

@shorts_router.get(
    "/user/shorts/saved",
    response_model=SavedShortsPaginatedResponse,
    summary="Список сохранённых шортов пользователя (added_at DESC)",
)
async def list_saved_shorts(
    response: Response,
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0, le=100_000),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    return await asyncio.to_thread(get_saved_shorts_paginated, settings, uid, limit, offset)


@shorts_router.get(
    "/user/shorts/saved/ids",
    response_model=IdsResponse,
    summary="Список ID всех сохранённых шортов пользователя (до 500)",
)
async def list_saved_short_ids(
    response: Response,
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    ids = await asyncio.to_thread(get_saved_short_ids, settings, uid)
    return IdsResponse(ids=ids)


@shorts_router.get(
    "/user/shorts/history",
    response_model=ShortsHistoryPaginatedResponse,
    summary="История просмотренных шортов пользователя (watched_at DESC)",
)
async def list_shorts_history(
    response: Response,
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0, le=100_000),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    return await asyncio.to_thread(get_shorts_history_paginated, settings, uid, limit, offset)


@shorts_router.delete(
    "/user/shorts/history",
    response_model=ShortHistoryDeleteResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Полностью очистить только историю просмотренных шортов (отдельно от фильмов)",
)
async def delete_all_shorts_history(
    response: Response,
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    removed = await asyncio.to_thread(clear_shorts_history, settings, uid)
    return ShortHistoryDeleteResponse(deleted=True, removed=removed)


@shorts_router.put(
    "/user/shorts/{shorts_id}/history",
    response_model=ShortHistoryRecordResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Записать просмотр шорта в историю пользователя",
)
async def upsert_short_history(
    request: Request,
    response: Response,
    shorts_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        watched_at = await asyncio.to_thread(record_short_history, settings, uid, shorts_id)
    except ShortNotFoundError:
        _raise_short_not_found(request, uid=uid)
    except UserNotFoundError:
        _raise_user_not_found(request, uid)
    return ShortHistoryRecordResponse(shorts_id=shorts_id, watched_at=watched_at)


@shorts_router.delete(
    "/user/shorts/{shorts_id}/history",
    response_model=ShortHistoryDeleteResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Удалить один шорт из истории просмотра",
)
async def delete_short_history_entry(
    response: Response,
    shorts_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    removed = await asyncio.to_thread(remove_short_history_item, settings, uid, shorts_id)
    return ShortHistoryDeleteResponse(deleted=True, removed=1 if removed else 0)


@shorts_router.put(
    "/user/shorts/{shorts_id}/reaction",
    response_model=ShortReactionResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Поставить или изменить реакцию на шорт (1 или -1) с пересчётом баллов фильма",
)
async def set_short_reaction(
    request: Request,
    response: Response,
    payload: ShortReactionRequest,
    shorts_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        result = await asyncio.to_thread(
            apply_short_reaction,
            settings,
            uid,
            shorts_id,
            int(payload.reaction),
            include_meta=True,
        )
    except ShortNotFoundError:
        _raise_short_not_found(request, uid=uid)
    except UserNotFoundError:
        _raise_user_not_found(request, uid)

    old_reaction = int(result.pop("_old_reaction", 0))
    if result["points_delta"] != 0:
        await emit_short_reaction(
            uid,
            int(result["movie_id"]),
            old_reaction,
            int(result["my_reaction"]),
            int(result["points_delta"]),
        )
    return result


@shorts_router.delete(
    "/user/shorts/{shorts_id}/reaction",
    response_model=ShortReactionResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Идемпотентно снять реакцию с шорта с пересчётом баллов фильма",
)
async def clear_short_reaction(
    request: Request,
    response: Response,
    shorts_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        result = await asyncio.to_thread(
            apply_short_reaction,
            settings,
            uid,
            shorts_id,
            0,
            include_meta=True,
        )
    except ShortNotFoundError:
        _raise_short_not_found(request, uid=uid)
    except UserNotFoundError:
        _raise_user_not_found(request, uid)

    old_reaction = int(result.pop("_old_reaction", 0))
    if result["points_delta"] != 0:
        await emit_short_reaction(
            uid,
            int(result["movie_id"]),
            old_reaction,
            int(result["my_reaction"]),
            int(result["points_delta"]),
        )
    return result


@shorts_router.put(
    "/user/shorts/{shorts_id}/save",
    response_model=ShortSaveResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Идемпотентно сохранить шорт (лимит 500)",
)
async def add_saved_short(
    request: Request,
    response: Response,
    shorts_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        added, movie_id = await asyncio.to_thread(save_short_with_movie_id, settings, uid, shorts_id)
    except ShortNotFoundError:
        _raise_short_not_found(request, uid=uid)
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
        await emit_short_saved(uid, movie_id)
    return ShortSaveResponse(shorts_id=shorts_id, is_saved=True)


@shorts_router.delete(
    "/user/shorts/{shorts_id}/save",
    response_model=ShortSaveResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Идемпотентно убрать шорт из сохранённых",
)
async def remove_saved_short(
    response: Response,
    shorts_id: int = PathParam(..., ge=1),
    uid: str = Depends(get_current_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    removed, movie_id = await asyncio.to_thread(unsave_short_with_movie_id, settings, uid, shorts_id)
    if removed and movie_id is not None:
        await emit_short_unsaved(uid, movie_id)
    return ShortSaveResponse(shorts_id=shorts_id, is_saved=False)


@shorts_router.post(
    "/user/shorts/{shorts_id}/share",
    response_model=ShortShareResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Сгенерировать ссылку на шорт (доступно без авторизации)",
)
async def share_short_link(
    request: Request,
    response: Response,
    shorts_id: int = PathParam(..., ge=1),
    uid: Optional[str] = Depends(get_optional_uid),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        url, movie_id = await asyncio.to_thread(share_short_with_movie_id, settings, shorts_id, uid)
    except ShortNotFoundError:
        _raise_short_not_found(request, uid=uid)
    await emit_short_shared(uid, movie_id)
    return ShortShareResponse(url=url)


# ==============================================================================
# ЭТАП 4: АДМИНИСТРИРОВАНИЕ ШОРТОВ (require_admin + verify_csrf_origin)
# ==============================================================================

@shorts_router.post(
    "/admin/shorts",
    response_model=ShortCardResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Зарегистрировать существующий видеофайл шорта за фильмом (только Admin)",
)
async def create_admin_short(
    request: Request,
    response: Response,
    payload: AdminShortCreateRequest,
    admin_uid: str = Depends(require_admin),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        return await asyncio.to_thread(
            admin_create_short,
            settings,
            int(payload.movie_id),
            payload.shorts_path,
            description=payload.description,
        )
    except InvalidShortPathError as exc:
        log_user_data_error(request, "validation_error", uid=admin_uid)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "validation_error", "message": str(exc)},
        )
    except ShortFileNotFoundError as exc:
        log_user_data_error(request, "short_file_not_found", uid=admin_uid)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "short_file_not_found", "message": str(exc)},
        )
    except MovieNotFoundError:
        log_user_data_error(request, "movie_not_found", uid=admin_uid)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "movie_not_found", "message": "Movie not found"},
        )
    except ShortPathExistsError:
        log_user_data_error(request, "short_path_exists", uid=admin_uid)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "short_path_exists", "message": "Short with this path already exists"},
        )


@shorts_router.delete(
    "/admin/shorts/{shorts_id}",
    response_model=AdminShortDeleteResponse,
    dependencies=[Depends(verify_csrf_origin)],
    summary="Удалить шорт и связанные реакции, сохранения и вклады (только Admin)",
)
async def delete_admin_short(
    request: Request,
    response: Response,
    shorts_id: int = PathParam(..., ge=1),
    admin_uid: str = Depends(require_admin),
):
    response.headers["Cache-Control"] = "no-store"
    settings = get_settings()
    try:
        return await asyncio.to_thread(admin_delete_short, settings, shorts_id)
    except ShortNotFoundError:
        _raise_short_not_found(request, uid=admin_uid)

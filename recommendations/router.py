"""
HTTP API модуля рекомендаций Bochflix.
Подключается на `/api/recommendations/*` и `/api/v1/recommendations/*`.

Стандарты безопасности (согласованы с `auth/` и `user_data/`):
  * Авторизация по умолчанию — `auth.dependencies.get_optional_uid` (httpOnly cookie JWT или Bearer).
    Заголовок `X-User-Id` по умолчанию НЕ принимается (в тестах можно подменить через `set_user_resolver`).
  * CSRF-проверка `Origin` (`auth.dependencies.verify_csrf_origin`) на всех `POST`/`DELETE` ручках.
  * Админские эндпоинты `/admin/*` защищены ролью `Admin` из БД (`auth.dependencies.require_admin`);
    допускается `X-Admin-Token` только при явно заданном `REC_ADMIN_TOKEN` (сравнение `hmac.compare_digest`).
    Обход по `127.0.0.1` удалён (небезопасно за Nginx).
  * Raw `UID` пользователя НЕ возвращается в пользовательских ответах (только `profile_type: "guest" | "user"`).
"""

from __future__ import annotations

import hmac
import inspect
import logging
import os
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Path as PathParam, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from .events import EventType
from .hooks import EARLY_EXIT_MAX_START_POS_SEC
from .service import RecommendationService, get_service

log = logging.getLogger("bochflix.recommendations.api")

HTTP_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)

_bearer_scheme = HTTPBearer(auto_error=False)
UserResolver = Callable[[Request], Union[Optional[str], Awaitable[Optional[str]]]]
_user_resolver: Optional[UserResolver] = None


def set_user_resolver(resolver: Optional[UserResolver]) -> None:
    """Позволяет подменить извлечение `user_id` (например, в изолированных тестах)."""
    global _user_resolver
    _user_resolver = resolver


# ----------------------------------------------------------------------------- схемы

class RecommendRequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: Optional[int] = Field(default=None, ge=1, le=50, description="Максимум возвращаемых фильмов")
    age_limit: Optional[int] = Field(default=None, ge=0, le=21, description="Возрастное ограничение пользователя")
    exclude_ids: List[int] = Field(default_factory=list, max_length=200, description="ID фильмов, которые нужно исключить")
    candidate_ids: Optional[List[int]] = Field(default=None, max_length=200, description="Опциональный пул ID для ранжирования")
    candidate_pnrs: Optional[List[str]] = Field(default=None, max_length=200, description="Опциональный пул PNR для ранжирования")

    @field_validator("exclude_ids", "candidate_ids")
    @classmethod
    def _validate_positive_ids(cls, value: Optional[List[int]]) -> Optional[List[int]]:
        if value is None:
            return None
        for item in value:
            if isinstance(item, bool) or item < 1:
                raise ValueError("ID фильма должен быть положительным целым числом")
        return value

    @field_validator("candidate_pnrs")
    @classmethod
    def _validate_pnrs(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        if value is None:
            return None
        cleaned: List[str] = []
        for raw in value:
            s = str(raw or "").strip().upper()
            if not s or len(s) > 16:
                raise ValueError("Некорректный формат PNR")
            cleaned.append(s)
        return cleaned


class ForYouRequestIn(RecommendRequestIn):
    only_popular_tag: Optional[bool] = Field(
        default=None,
        description="Ограничить пул тегами new/popular/new_popular (по умолчанию True для гостя, False для авторизованного)",
    )


class RankedIdOut(BaseModel):
    id: int
    pnr: str
    score: Optional[float] = None
    reason: Optional[str] = None


class RecommendationIdsOut(BaseModel):
    """Лёгкий ответ для `POST /hero-banners` и `POST /for-you` (без раскрытия raw UID)."""

    profile_type: str  # "guest" | "user"
    strategy: str
    section_key: str
    section_title: str
    positive_actions: int = 0
    degraded: bool = False
    cached: bool = False
    generated_at: str
    ids: List[int] = Field(default_factory=list)
    pnrs: List[str] = Field(default_factory=list)
    items: List[RankedIdOut] = Field(default_factory=list)


class EventIn(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    event: str = Field(
        validation_alias=AliasChoices("event", "event_type"),
        min_length=1,
        max_length=40,
        description="FAVORITE_ADDED | FAVORITE_REMOVED | WATCH_LATER_ADDED | WATCH_LATER_REMOVED | "
                    "COMPLETED | SHORT_SAVED | SHORT_UNSAVED | SHORT_LIKED | SHORT_UNLIKED | SHORT_DISLIKED | "
                    "SHORT_UNDISLIKED | SHORT_VIEW | SHORT_SHARED | SHORT_CLICK | ACTIVE_VIEW | TRAILER_VIEW | "
                    "DETAIL_VIEW | BANNER_CLICK | EARLY_EXIT",
    )
    item_id: Optional[int] = Field(
        default=None,
        ge=1,
        validation_alias=AliasChoices("item_id", "content_id", "movie_id"),
        description="ID фильма (movies.id)",
    )
    pnr: Optional[str] = Field(default=None, min_length=1, max_length=16, description="PNR фильма (альтернатива item_id)")
    progress_seconds: Optional[float] = Field(
        default=None,
        ge=0,
        le=86400,
        validation_alias=AliasChoices("progress_seconds", "watched_seconds"),
    )
    duration_seconds: Optional[float] = Field(default=None, ge=0, le=86400)
    completed: Optional[bool] = None
    session_start_pos: Optional[float] = Field(default=None, ge=0, le=86400)
    was_finished: Optional[bool] = None

    @model_validator(mode="after")
    def _ensure_target(self) -> "EventIn":
        if self.item_id is None and (not self.pnr or not self.pnr.strip()):
            raise ValueError("Необходимо указать item_id или pnr")
        if self.pnr is not None:
            self.pnr = self.pnr.strip().upper()
        return self


class GuestHitIn(BaseModel):
    """Этап C: строго анонимное событие гостя (без идентификаторов пользователя)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    event: str = Field(
        validation_alias=AliasChoices("event", "event_type"),
        min_length=1,
        max_length=40,
        description="TRAILER_VIEW | DETAIL_VIEW | BANNER_CLICK | SHORT_VIEW | SHORT_SHARED | SHORT_CLICK",
    )
    item_id: Optional[int] = Field(
        default=None,
        ge=1,
        validation_alias=AliasChoices("item_id", "content_id", "movie_id"),
        description="ID фильма (movies.id)",
    )
    pnr: Optional[str] = Field(default=None, min_length=1, max_length=16, description="PNR фильма")

    @model_validator(mode="after")
    def _ensure_target(self) -> "GuestHitIn":
        if self.item_id is None and (not self.pnr or not self.pnr.strip()):
            raise ValueError("Необходимо указать item_id или pnr")
        if self.pnr is not None:
            self.pnr = self.pnr.strip().upper()
        return self


class EventAck(BaseModel):
    status: str  # accepted | duplicate | skipped | dropped


class ItemOut(BaseModel):
    id: int
    pnr: str
    title: str
    poster_url: Optional[str] = None
    mobile_poster: Optional[str] = None
    banner: Optional[str] = None
    movie_page_url: Optional[str] = None
    duration: Optional[str] = None
    quality: Optional[str] = None
    rating: Optional[float] = None
    year: Optional[int] = None
    is_hero_banner: bool = False
    is_series: bool = False
    category_ids: List[int] = Field(default_factory=list)
    score: Optional[float] = None
    reason: Optional[str] = None


class ShelfOut(BaseModel):
    key: str
    title: str
    items: List[ItemOut]


class RecommendationsOut(BaseModel):
    """Ответ legacy-эндпоинтов (без раскрытия raw UID)."""

    profile_type: str  # "guest" | "user"
    strategy: str
    positive_actions: int = 0
    degraded: bool = False
    cached: bool = False
    generated_at: str
    shelves: List[ShelfOut]


class NextOut(BaseModel):
    kind: Optional[str] = None  # next_episode | recommended | null
    reason: str
    item: Optional[ItemOut] = None


# ----------------------------------------------------------------------------- зависимости безопасности

def verify_csrf_origin_dep(request: Request) -> None:
    """Делегирует проверку Origin для не-GET запросов в `auth.dependencies.verify_csrf_origin`."""
    from auth.dependencies import verify_csrf_origin

    verify_csrf_origin(request)


async def current_user_id(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> Optional[str]:
    """
    Возвращает строковый `UID` авторизованного пользователя или `None` для единого гостевого профиля.
    Заголовок `X-User-Id` игнорируется (подделка невозможна).
    """
    if _user_resolver is not None:
        resolved = _user_resolver(request)
        if inspect.isawaitable(resolved):
            resolved = await resolved
        if resolved is None:
            return None
        s = str(resolved).strip()
        return s or None

    from auth.dependencies import get_optional_uid

    uid = await get_optional_uid(request=request, credentials=credentials)
    if uid is None:
        return None
    s = str(uid).strip()
    return s or None


async def require_admin_access(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    x_admin_token: Optional[str] = Header(default=None),
) -> str:
    """
    Доступ к `/recommendations/admin/*`:
      1. Если задана `REC_ADMIN_TOKEN` и клиент передал `X-Admin-Token` — constant-time проверка.
      2. Иначе — стандартная проверка JWT + роли `Admin` в таблице `Users` (`auth.dependencies.require_admin`).
    """
    configured_token = (os.getenv("REC_ADMIN_TOKEN") or "").strip()
    if configured_token and x_admin_token is not None:
        if hmac.compare_digest(x_admin_token.strip(), configured_token):
            return "admin_token"
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "forbidden", "message": "Invalid X-Admin-Token"},
        )

    from auth.dependencies import get_current_uid, require_admin

    uid = await get_current_uid(request=request, credentials=credentials)
    return require_admin(request=request, uid=uid)


def AgeLimit():  # noqa: N802
    return Query(default=None, ge=0, le=21, description="Возрастное ограничение пользователя (например, 12, 16, 18)")


def _apply_rec_cache_headers(response: Response, result: Dict[str, Any], svc: RecommendationService) -> None:
    response.headers["Vary"] = "Cookie, Authorization"
    if result.get("profile_type") == "guest" and not result.get("degraded"):
        max_age = max(0, int(svc.cfg.guest_cache_max_age))
        response.headers["Cache-Control"] = f"public, max-age={max_age}"
    else:
        response.headers["Cache-Control"] = "private, no-store"


# ----------------------------------------------------------------------------- основные (целевые) эндпоинты

def _create_core_router() -> APIRouter:
    r = APIRouter(prefix="/recommendations", tags=["recommendations"])

    @r.post(
        "/hero-banners",
        response_model=RecommendationIdsOut,
        dependencies=[Depends(verify_csrf_origin_dep)],
        summary="ID/PNR фильмов для Hero Banner (гость — единый профиль, юзер — персонально)",
    )
    def post_hero_banners(
        response: Response,
        payload: Optional[RecommendRequestIn] = Body(default=None),
        user_id: Optional[str] = Depends(current_user_id),
        svc: RecommendationService = Depends(get_service),
    ):
        req = payload or RecommendRequestIn()
        result = svc.recommend_hero_banners(
            user_id,
            limit=req.limit,
            age_limit=req.age_limit,
            exclude_ids=req.exclude_ids,
            candidate_ids=req.candidate_ids,
            candidate_pnrs=req.candidate_pnrs,
        )
        _apply_rec_cache_headers(response, result, svc)
        return result

    @r.post(
        "/for-you",
        response_model=RecommendationIdsOut,
        dependencies=[Depends(verify_csrf_origin_dep)],
        summary="ID/PNR фильмов для секции «Для вас» (для гостя — «Новое и популярное»)",
    )
    def post_for_you(
        response: Response,
        payload: Optional[ForYouRequestIn] = Body(default=None),
        user_id: Optional[str] = Depends(current_user_id),
        svc: RecommendationService = Depends(get_service),
    ):
        req = payload or ForYouRequestIn()
        result = svc.recommend_for_you(
            user_id,
            limit=req.limit,
            age_limit=req.age_limit,
            only_popular_tag=req.only_popular_tag,
            exclude_ids=req.exclude_ids,
            candidate_ids=req.candidate_ids,
            candidate_pnrs=req.candidate_pnrs,
        )
        _apply_rec_cache_headers(response, result, svc)
        return result

    @r.post(
        "/events",
        response_model=EventAck,
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(verify_csrf_origin_dep)],
        summary="Приём события взаимодействия авторизованного пользователя (этапы B и C)",
    )
    def post_event(
        payload: EventIn,
        user_id: Optional[str] = Depends(current_user_id),
        svc: RecommendationService = Depends(get_service),
    ):
        if svc.cfg.is_guest(user_id):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "auth_required", "message": "Authentication required for user events"},
            )
        assert user_id is not None
        if svc.cfg.is_synthetic(user_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "forbidden", "message": "Reserved synthetic user identifier"},
            )

        # Дополнительная серверная защита от ложных EARLY_EXIT
        if payload.event.strip().upper() == EventType.EARLY_EXIT.value:
            if payload.was_finished:
                return EventAck(status="skipped")
            if payload.session_start_pos is not None and payload.session_start_pos >= EARLY_EXIT_MAX_START_POS_SEC:
                return EventAck(status="skipped")
            if payload.progress_seconds is not None:
                if (
                    payload.progress_seconds < svc.cfg.early_exit_min_seconds
                    or payload.progress_seconds > svc.cfg.early_exit_max_seconds
                ):
                    return EventAck(status="skipped")
                if (
                    payload.duration_seconds
                    and payload.duration_seconds > 0
                    and svc.cfg.early_exit_max_ratio > 0
                    and (payload.progress_seconds / payload.duration_seconds) >= svc.cfg.early_exit_max_ratio
                ):
                    return EventAck(status="skipped")

        try:
            content_id = svc.resolve_content_id(content_id=payload.item_id, pnr=payload.pnr)
            ack = svc.ingest_event(
                user_id,
                content_id,
                payload.event,
                progress_seconds=payload.progress_seconds,
                duration_seconds=payload.duration_seconds,
                completed=payload.completed,
            )
        except ValueError as exc:
            raise HTTPException(status_code=HTTP_422, detail=str(exc))
        except LookupError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
        except Exception:
            log.exception("Событие потеряно")
            ack = "dropped"
        return EventAck(status=ack)

    @r.post(
        "/guest-hits",
        response_model=EventAck,
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(verify_csrf_origin_dep)],
        summary="Анонимный агрегированный хит интереса гостя (этап C, без PII)",
    )
    def post_guest_hit(
        payload: GuestHitIn,
        svc: RecommendationService = Depends(get_service),
    ):
        try:
            content_id = svc.resolve_content_id(content_id=payload.item_id, pnr=payload.pnr)
            ack = svc.ingest_guest_hit(content_id, payload.event)
        except ValueError as exc:
            raise HTTPException(status_code=HTTP_422, detail=str(exc))
        except LookupError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
        except Exception:
            log.exception("Гостевой хит потерян")
            ack = "dropped"
        return EventAck(status=ack)

    return r


# ----------------------------------------------------------------------------- служебные (Admin)

def _create_admin_router() -> APIRouter:
    r = APIRouter(
        prefix="/recommendations/admin",
        tags=["recommendations-admin"],
        dependencies=[Depends(require_admin_access)],
    )

    @r.post("/refresh", dependencies=[Depends(verify_csrf_origin_dep)], summary="Принудительный пересчёт матрицы и кэша")
    def admin_refresh(
        sync_users: Optional[bool] = Query(default=None, description="Выполнить синхронизацию users.db перед пересчётом"),
        svc: RecommendationService = Depends(get_service),
    ) -> Dict[str, Any]:
        return svc.refresh(force=True, sync_users=sync_users)

    @r.post("/sync-users", dependencies=[Depends(verify_csrf_origin_dep)], summary="Синхронизировать события из users.db (этап A)")
    def admin_sync_users(
        refresh: bool = Query(default=False, description="Запустить пересчёт профилей после импорта"),
        svc: RecommendationService = Depends(get_service),
    ) -> Dict[str, Any]:
        out: Dict[str, Any] = {"sync": svc.sync_users_db()}
        if refresh:
            out["refresh"] = svc.refresh(force=True, sync_users=False)
        return out

    @r.post("/synthetic/seed", dependencies=[Depends(verify_csrf_origin_dep)], summary="Сгенерировать синтетических пользователей")
    def admin_seed(
        users: int = Query(default=50, ge=3, le=500),
        seed: int = Query(default=42),
        svc: RecommendationService = Depends(get_service),
    ) -> Dict[str, Any]:
        try:
            return svc.seed_synthetic(n_users=users, seed=seed)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    @r.delete("/synthetic", dependencies=[Depends(verify_csrf_origin_dep)], summary="Удалить синтетических пользователей")
    def admin_clear(svc: RecommendationService = Depends(get_service)) -> Dict[str, Any]:
        return svc.clear_synthetic()

    @r.get("/matrix", summary="Матрица заинтересованности [user_id, жанры...]")
    def admin_matrix(svc: RecommendationService = Depends(get_service)) -> Dict[str, Any]:
        return svc.export_matrix()

    @r.get("/profile/{user_id}", summary="Профиль пользователя (UUID или synth_*) и ближайшие соседи")
    def admin_profile(
        user_id: str = PathParam(..., min_length=1, max_length=64),
        svc: RecommendationService = Depends(get_service),
    ) -> Dict[str, Any]:
        return svc.user_profile(user_id)

    return r


# ----------------------------------------------------------------------------- legacy-эндпоинты (опционально)

def _create_legacy_router() -> APIRouter:
    r = APIRouter(prefix="/recommendations", tags=["recommendations-legacy"])

    @r.get("/personal", response_model=RecommendationsOut, summary="Персональные полки (legacy)")
    def get_personal(
        response: Response,
        user_id: Optional[str] = Depends(current_user_id),
        age_limit: Optional[int] = AgeLimit(),
        svc: RecommendationService = Depends(get_service),
    ):
        result = svc.personal(user_id, age_limit)
        _apply_rec_cache_headers(response, result, svc)
        return result

    @r.get("/trending", response_model=RecommendationsOut, summary="Тренды / Популярное сейчас (legacy)")
    def get_trending(
        limit: Optional[int] = Query(default=None, ge=1, le=50),
        age_limit: Optional[int] = AgeLimit(),
        svc: RecommendationService = Depends(get_service),
    ):
        return svc.trending(age_limit, limit)

    @r.get("/similar/{content_id}", response_model=RecommendationsOut, summary="Похожие фильмы и сериалы (legacy)")
    def get_similar(
        content_id: int = PathParam(..., ge=1),
        limit: Optional[int] = Query(default=None, ge=1, le=50),
        age_limit: Optional[int] = AgeLimit(),
        svc: RecommendationService = Depends(get_service),
    ):
        try:
            return svc.similar(content_id, age_limit, limit)
        except LookupError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    @r.get("/next", response_model=NextOut, summary="Следующий контент после просмотра (legacy)")
    def get_next(
        after: int = Query(..., ge=1, description="ID только что просмотренного фильма/серии"),
        progress: Optional[float] = Query(default=None, ge=0, le=100, description="Прогресс: доля 0..1 или проценты"),
        user_id: Optional[str] = Depends(current_user_id),
        age_limit: Optional[int] = AgeLimit(),
        svc: RecommendationService = Depends(get_service),
    ):
        try:
            return svc.next_content(after, user_id, progress, age_limit)
        except LookupError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    return r


def build_router(
    *,
    expose_admin_routes: bool = True,
    expose_legacy_routes: bool = False,
) -> APIRouter:
    """Собирает итоговый APIRouter модуля рекомендаций с нужным набором эндпоинтов."""
    combined = APIRouter()
    combined.include_router(_create_core_router())
    if expose_admin_routes:
        combined.include_router(_create_admin_router())
    if expose_legacy_routes:
        combined.include_router(_create_legacy_router())
    return combined


core_router = _create_core_router()
admin_router = _create_admin_router()
legacy_router = _create_legacy_router()
router = build_router(expose_admin_routes=True, expose_legacy_routes=False)

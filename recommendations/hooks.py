"""
Этап B: безопасные неблокирующие серверные хуки для подключения в `user_data/router.py`.

Все функции:
  * никогда не выбрасывают исключения наружу (сбой БД рекомендаций не ломает `user_data`);
  * автоматически отключаются при `REC_HOOKS_ENABLED=0` (или `cfg.hooks_enabled=False`);
  * имеют синхронный (`record_*`) и асинхронный (`emit_*`, через `asyncio.to_thread`) варианты;
  * игнорируют гостевые и синтетические ID.

Пример подключения на следующем шаге в `user_data/router.py`:
    from recommendations.hooks import (
        emit_favorite_added,
        emit_favorite_removed,
        emit_watch_later_added,
        emit_watch_later_removed,
        emit_progress_saved,
    )
    await emit_favorite_added(uid, movie_id)
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Optional, TYPE_CHECKING

from .events import COMPLETION_THRESHOLD, EventType, GUEST_ALLOWED_EVENTS
from .users_sync import is_active_watch

if TYPE_CHECKING:  # pragma: no cover
    from .service import RecommendationService

log = logging.getLogger("bochflix.recommendations.hooks")

EARLY_EXIT_MAX_START_POS_SEC = 15.0


def _env_hooks_enabled() -> Optional[bool]:
    raw = os.getenv("REC_HOOKS_ENABLED")
    if raw is None or raw.strip() == "":
        return None
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _matches_active_database(svc: "RecommendationService") -> bool:
    """
    Защита от загрязнения рабочей `data/recommendations.db` в изолированных тестах `user_data`,
    когда `MOVIES_DB_PATH` / `USERS_DB_PATH` перенаправлены на временный `tmp_path` без смены `REC_DB_PATH`.
    """
    if svc._catalog_db_path is None and svc._users_db_path is None:
        return True
    try:
        from auth.config import get_settings as get_auth_settings

        auth_cfg = get_auth_settings()
        if svc._catalog_db_path is not None:
            if Path(auth_cfg.MOVIES_DB_PATH).resolve() != svc._catalog_db_path:
                return False
        if svc._users_db_path is not None:
            if Path(auth_cfg.USERS_DB_PATH).resolve() != svc._users_db_path:
                return False
    except Exception:
        return True
    return True


def _resolve_service(service: Optional["RecommendationService"]) -> Optional["RecommendationService"]:
    if service is not None:
        return service
    env_flag = _env_hooks_enabled()
    if env_flag is False:
        return None
    try:
        from .service import get_service

        svc = get_service()
        if not _matches_active_database(svc):
            return None
        return svc
    except Exception:
        log.debug("Не удалось получить RecommendationService в хуке", exc_info=True)
        return None


def is_hooks_enabled(service: Optional["RecommendationService"] = None) -> bool:
    env_flag = _env_hooks_enabled()
    if env_flag is False:
        return False
    if service is not None:
        return bool(service.cfg.hooks_enabled)
    return True


def _safe_ingest(
    uid: Optional[str],
    movie_id: int,
    event_type: EventType,
    *,
    progress_seconds: Optional[float] = None,
    duration_seconds: Optional[float] = None,
    completed: Optional[bool] = None,
    service: Optional["RecommendationService"] = None,
) -> str:
    if not is_hooks_enabled(service):
        return "disabled"
    svc = _resolve_service(service)
    if svc is None or not svc.cfg.hooks_enabled:
        return "disabled"
    if svc.cfg.is_guest(uid) or svc.cfg.is_synthetic(uid):
        return "skipped"
    try:
        return svc.ingest_event(
            str(uid).strip(),
            int(movie_id),
            event_type.value,
            progress_seconds=progress_seconds,
            duration_seconds=duration_seconds,
            completed=completed,
        )
    except (LookupError, ValueError):
        return "skipped"
    except Exception:
        log.warning(
            "Хук рекомендаций потерял событие %s для movie_id=%s",
            event_type.value,
            movie_id,
            exc_info=True,
        )
        return "dropped"


# ----------------------------------------------------------------------------- синхронные хуки

def record_favorite_added(
    uid: Optional[str],
    movie_id: int,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    return _safe_ingest(uid, movie_id, EventType.FAVORITE_ADDED, service=service)


def record_favorite_removed(
    uid: Optional[str],
    movie_id: int,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    return _safe_ingest(uid, movie_id, EventType.FAVORITE_REMOVED, service=service)


def record_watch_later_added(
    uid: Optional[str],
    movie_id: int,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    return _safe_ingest(uid, movie_id, EventType.WATCH_LATER_ADDED, service=service)


def record_watch_later_removed(
    uid: Optional[str],
    movie_id: int,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    return _safe_ingest(uid, movie_id, EventType.WATCH_LATER_REMOVED, service=service)


def record_progress_saved(
    uid: Optional[str],
    movie_id: int,
    position_seconds: float,
    *,
    finished: Optional[bool] = None,
    duration_seconds: Optional[int] = None,
    is_series_episode: bool = False,
    all_episodes_finished: bool = False,
    service: Optional["RecommendationService"] = None,
) -> str:
    """
    Классифицирует сохранение прогресса из `POST /api/user/progress`:
      * фильм досмотрен (>= 90 % или `finished=True`) -> `COMPLETED` (+2.0);
      * сериал: завершённая серия -> `ACTIVE_VIEW` (+1.0), все серии -> `COMPLETED` (+2.0);
      * активный просмотр (`>= active_view_min_seconds` или `>= active_view_min_ratio`) -> `ACTIVE_VIEW`;
      * слишком короткая позиция -> `"skipped"`.
    """
    if not is_hooks_enabled(service):
        return "disabled"
    svc = _resolve_service(service)
    if svc is None or not svc.cfg.hooks_enabled:
        return "disabled"
    if svc.cfg.is_guest(uid) or svc.cfg.is_synthetic(uid):
        return "skipped"

    pos = max(0.0, float(position_seconds))
    dur = int(duration_seconds) if duration_seconds and duration_seconds > 0 else None
    is_done = bool(finished)
    if not is_done and dur is not None:
        is_done = (pos / float(dur)) >= COMPLETION_THRESHOLD

    if is_done:
        if is_series_episode and not all_episodes_finished:
            return _safe_ingest(
                uid,
                movie_id,
                EventType.ACTIVE_VIEW,
                progress_seconds=pos,
                duration_seconds=None,  # не повышаем серию до COMPLETED всего сериала
                completed=False,
                service=svc,
            )
        return _safe_ingest(
            uid,
            movie_id,
            EventType.COMPLETED,
            progress_seconds=pos,
            duration_seconds=float(dur) if dur else None,
            completed=True,
            service=svc,
        )

    if is_active_watch(pos, dur, svc.cfg):
        return _safe_ingest(
            uid,
            movie_id,
            EventType.ACTIVE_VIEW,
            progress_seconds=pos,
            duration_seconds=float(dur) if dur else None,
            completed=False,
            service=svc,
        )
    return "skipped"


def record_early_exit(
    uid: Optional[str],
    movie_id: int,
    watched_seconds: float,
    *,
    duration_seconds: Optional[int] = None,
    session_start_pos: float = 0.0,
    was_finished: bool = False,
    service: Optional["RecommendationService"] = None,
) -> str:
    """
    Записывает `EARLY_EXIT` (-1.0), только если:
      * фильм ранее не был досмотрен (`was_finished=False`);
      * просмотр начался с начала (`session_start_pos < 15` сек);
      * реально просмотрено `early_exit_min_seconds .. early_exit_max_seconds`
        и строго `< early_exit_max_ratio` от длительности.
    """
    if was_finished or float(session_start_pos) >= EARLY_EXIT_MAX_START_POS_SEC:
        return "skipped"
    if not is_hooks_enabled(service):
        return "disabled"
    svc = _resolve_service(service)
    if svc is None or not svc.cfg.hooks_enabled:
        return "disabled"
    if svc.cfg.is_guest(uid) or svc.cfg.is_synthetic(uid):
        return "skipped"

    watched = float(watched_seconds)
    cfg = svc.cfg
    if watched < cfg.early_exit_min_seconds or watched > cfg.early_exit_max_seconds:
        return "skipped"
    dur = int(duration_seconds) if duration_seconds and duration_seconds > 0 else None
    if dur is not None and cfg.early_exit_max_ratio > 0:
        if (watched / float(dur)) >= cfg.early_exit_max_ratio:
            return "skipped"
    return _safe_ingest(
        uid,
        movie_id,
        EventType.EARLY_EXIT,
        progress_seconds=watched,
        duration_seconds=float(dur) if dur else None,
        completed=False,
        service=svc,
    )


def record_short_saved(
    uid: Optional[str],
    movie_id: int,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    return _safe_ingest(uid, movie_id, EventType.SHORT_SAVED, service=service)


def record_short_unsaved(
    uid: Optional[str],
    movie_id: int,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    return _safe_ingest(uid, movie_id, EventType.SHORT_UNSAVED, service=service)


def record_short_reaction(
    uid: Optional[str],
    movie_id: int,
    old_reaction: int,
    new_reaction: int,
    points_delta: int,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    """
    Переводит изменение реакции на шорт (с ненулевым `points_delta`) в события рекомендаций:
      * 0 ->  1: SHORT_LIKED (+2.0)
      * 0 -> -1: SHORT_DISLIKED (-2.0)
      * 1 ->  0: SHORT_UNLIKED (-1.0)
      * -1 -> 0: SHORT_UNDISLIKED (+1.0)
      * 1 -> -1: SHORT_UNLIKED (-1.0) + SHORT_DISLIKED (-2.0)
      * -1 -> 1: SHORT_UNDISLIKED (+1.0) + SHORT_LIKED (+2.0)
    Повтор того же значения или упёртый в [-2, +2] переход (`points_delta == 0`) пропускается.
    """
    if int(points_delta) == 0 or int(old_reaction) == int(new_reaction):
        return "skipped"

    transition_map = {
        (0, 1): (EventType.SHORT_LIKED,),
        (0, -1): (EventType.SHORT_DISLIKED,),
        (1, 0): (EventType.SHORT_UNLIKED,),
        (-1, 0): (EventType.SHORT_UNDISLIKED,),
        (1, -1): (EventType.SHORT_UNLIKED, EventType.SHORT_DISLIKED),
        (-1, 1): (EventType.SHORT_UNDISLIKED, EventType.SHORT_LIKED),
    }
    events = transition_map.get((int(old_reaction), int(new_reaction)))
    if not events:
        return "skipped"

    statuses = [_safe_ingest(uid, movie_id, ev, service=service) for ev in events]
    if "accepted" in statuses:
        return "accepted"
    return statuses[-1]


def record_short_shared(
    uid: Optional[str],
    movie_id: int,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    """Шеринг шорта: авторизованному -> SHORT_SHARED в rec_events, гостю -> анонимный rec_guest_hits."""
    return record_soft_signal(uid, movie_id, EventType.SHORT_SHARED, service=service)


def record_soft_signal(
    uid: Optional[str],
    movie_id: int,
    event_type: EventType,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    """Этап C: для авторизованного -> `rec_events`, для гостя -> анонимный `rec_guest_hits`."""
    if not is_hooks_enabled(service):
        return "disabled"
    svc = _resolve_service(service)
    if svc is None or not svc.cfg.hooks_enabled:
        return "disabled"
    if svc.cfg.is_guest(uid):
        if event_type not in GUEST_ALLOWED_EVENTS:
            return "skipped"
        try:
            return svc.ingest_guest_hit(int(movie_id), event_type.value)
        except (LookupError, ValueError):
            return "skipped"
        except Exception:
            log.warning("Не удалось записать гостевой хит %s для movie_id=%s", event_type.value, movie_id, exc_info=True)
            return "dropped"
    return _safe_ingest(uid, movie_id, event_type, service=svc)


# ----------------------------------------------------------------------------- асинхронные хуки (для FastAPI)

async def emit_favorite_added(uid: Optional[str], movie_id: int, *, service: Optional["RecommendationService"] = None) -> str:
    return await asyncio.to_thread(record_favorite_added, uid, movie_id, service=service)


async def emit_favorite_removed(uid: Optional[str], movie_id: int, *, service: Optional["RecommendationService"] = None) -> str:
    return await asyncio.to_thread(record_favorite_removed, uid, movie_id, service=service)


async def emit_watch_later_added(uid: Optional[str], movie_id: int, *, service: Optional["RecommendationService"] = None) -> str:
    return await asyncio.to_thread(record_watch_later_added, uid, movie_id, service=service)


async def emit_watch_later_removed(uid: Optional[str], movie_id: int, *, service: Optional["RecommendationService"] = None) -> str:
    return await asyncio.to_thread(record_watch_later_removed, uid, movie_id, service=service)


async def emit_progress_saved(
    uid: Optional[str],
    movie_id: int,
    position_seconds: float,
    *,
    finished: Optional[bool] = None,
    duration_seconds: Optional[int] = None,
    is_series_episode: bool = False,
    all_episodes_finished: bool = False,
    service: Optional["RecommendationService"] = None,
) -> str:
    return await asyncio.to_thread(
        record_progress_saved,
        uid,
        movie_id,
        position_seconds,
        finished=finished,
        duration_seconds=duration_seconds,
        is_series_episode=is_series_episode,
        all_episodes_finished=all_episodes_finished,
        service=service,
    )


async def emit_short_saved(uid: Optional[str], movie_id: int, *, service: Optional["RecommendationService"] = None) -> str:
    return await asyncio.to_thread(record_short_saved, uid, movie_id, service=service)


async def emit_short_unsaved(uid: Optional[str], movie_id: int, *, service: Optional["RecommendationService"] = None) -> str:
    return await asyncio.to_thread(record_short_unsaved, uid, movie_id, service=service)


async def emit_short_reaction(
    uid: Optional[str],
    movie_id: int,
    old_reaction: int,
    new_reaction: int,
    points_delta: int,
    *,
    service: Optional["RecommendationService"] = None,
) -> str:
    return await asyncio.to_thread(
        record_short_reaction,
        uid,
        movie_id,
        old_reaction,
        new_reaction,
        points_delta,
        service=service,
    )


async def emit_short_shared(uid: Optional[str], movie_id: int, *, service: Optional["RecommendationService"] = None) -> str:
    return await asyncio.to_thread(record_short_shared, uid, movie_id, service=service)


async def emit_early_exit(
    uid: Optional[str],
    movie_id: int,
    watched_seconds: float,
    *,
    duration_seconds: Optional[int] = None,
    session_start_pos: float = 0.0,
    was_finished: bool = False,
    service: Optional["RecommendationService"] = None,
) -> str:
    return await asyncio.to_thread(
        record_early_exit,
        uid,
        movie_id,
        watched_seconds,
        duration_seconds=duration_seconds,
        session_start_pos=session_start_pos,
        was_finished=was_finished,
        service=service,
    )
